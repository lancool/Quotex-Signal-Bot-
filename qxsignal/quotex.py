from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any

import websockets

from .models import Candle
from .strategy import PAIRS

PAIR_SYMBOLS = {pair: pair.replace("/", "") for pair in PAIRS}
logger = logging.getLogger(__name__)


def _ssid_value(raw: str) -> str:
    if raw.startswith("42"):
        try:
            payload = json.loads(raw[2:])
            if payload[0] == "authorization":
                return str(payload[1]["session"])
        except (ValueError, KeyError, IndexError, TypeError):
            pass
    match = re.search(r'"session"\s*:\s*"([^"]+)"', raw)
    return match.group(1) if match else raw.strip()


class QuotexFeed:
    """Best-effort, read-only client for the undocumented Quotex Socket.IO stream."""

    def __init__(self, ssid: str, ws_url: str, is_demo: bool = True) -> None:
        self.ssid = _ssid_value(ssid)
        self.ws_url = ws_url
        self.is_demo = is_demo
        self.websocket: Any = None
        self.reader: asyncio.Task | None = None
        self.events: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        self.instruments: list[Any] = []
        self.instruments_updated_at = 0.0
        self._request_id = int(time.time())

    async def connect(self) -> None:
        self.websocket = await websockets.connect(
            self.ws_url,
            origin="https://qxbroker.com",
            ping_interval=20,
            open_timeout=15,
            close_timeout=5,
        )
        handshake = await asyncio.wait_for(self.websocket.recv(), timeout=10)
        if not isinstance(handshake, str) or not handshake.startswith("0"):
            raise ConnectionError("Unexpected Quotex websocket handshake")
        await self.websocket.send("40")
        connected = await asyncio.wait_for(self.websocket.recv(), timeout=10)
        if connected != "40":
            raise ConnectionError("Quotex Socket.IO connection was not acknowledged")
        self.reader = asyncio.create_task(self._read_loop())
        await self._send_event(
            "authorization",
            {"session": self.ssid, "isDemo": 1 if self.is_demo else 0, "tournamentId": 0},
        )
        await self._wait_event("s_authorization", timeout=15)
        await self.refresh_instruments()

    async def refresh_instruments(self) -> None:
        await self._send_event("instruments/get")
        _, payload = await self._wait_event("instruments/list", timeout=15)
        if isinstance(payload, dict) and isinstance(payload.get("list"), list):
            self.instruments = payload["list"]
        elif isinstance(payload, list):
            self.instruments = payload
        else:
            raise ConnectionError("Quotex returned an unrecognized instruments list")
        self.instruments_updated_at = time.monotonic()

    async def close(self) -> None:
        if self.reader:
            if not self.reader.done():
                self.reader.cancel()
                try:
                    await self.reader
                except asyncio.CancelledError:
                    pass
            elif not self.reader.cancelled():
                error = self.reader.exception()
                if error:
                    logger.warning("Quotex websocket reader stopped: %s", error)
        if self.websocket:
            await self.websocket.close()

    def ensure_connected(self) -> None:
        if self.websocket is None or self.reader is None or self.reader.done():
            raise ConnectionError("Quotex websocket reader is not running")

    async def _read_loop(self) -> None:
        async for message in self.websocket:
            if message == "2":
                await self.websocket.send("3")
                continue
            if not isinstance(message, str) or not message.startswith("42"):
                continue
            try:
                payload = json.loads(message[2:])
            except ValueError:
                continue
            if isinstance(payload, list) and payload:
                await self.events.put((str(payload[0]), payload[1] if len(payload) > 1 else None))

    async def _send_event(self, name: str, data: Any = None) -> None:
        if self.websocket is None:
            raise ConnectionError("Quotex websocket is not connected")
        packet = f"42{json.dumps([name, data])}" if data is not None else f'42["{name}"]'
        await self.websocket.send(packet)

    async def _wait_event(self, expected: str, timeout: float) -> tuple[str, Any]:
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError(f"Timed out waiting for Quotex event {expected}")
            name, payload = await asyncio.wait_for(self.events.get(), timeout=remaining)
            if name == expected:
                return name, payload
            if name in ("authorization/error", "error"):
                raise ConnectionError(f"Quotex rejected the request: {payload}")

    def payout_and_open(self, pair: str) -> tuple[float | None, bool]:
        symbol = PAIR_SYMBOLS[pair]
        for row in self.instruments:
            if isinstance(row, dict):
                name = str(row.get("symbol", row.get("asset", "")))
                label = str(row.get("name", ""))
                if name.replace("/", "").upper() != symbol:
                    continue
                payout = row.get("payout_5m", row.get("payout"))
                opened = row.get("open", row.get("is_open", False))
            elif isinstance(row, list) and len(row) >= 18:
                name = str(row[1])
                label = str(row[2])
                if name.replace("/", "").upper() != symbol:
                    continue
                payout = row[-8]
                opened = row[14]
            else:
                continue
            if "otc" in f"{name} {label}".lower():
                return None, False
            try:
                value = float(payout)
            except (TypeError, ValueError):
                return None, False
            is_open = (
                opened.strip().lower() in ("1", "true", "open", "active")
                if isinstance(opened, str)
                else bool(opened)
            )
            return (value if 0 <= value <= 100 else None), is_open
        return None, False

    async def candles(self, pair: str) -> list[Candle]:
        symbol = PAIR_SYMBOLS[pair]
        self._request_id += 1
        request_id = self._request_id
        payload = {
            "asset": symbol,
            "index": request_id,
            "time": int(time.time()),
            "offset": 300 * 120,
            "period": 300,
        }
        await self._send_event("history/load", payload)
        deadline = asyncio.get_running_loop().time() + 12
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError(f"No 5-minute candles received for {pair}")
            name, data = await asyncio.wait_for(self.events.get(), timeout=remaining)
            if name not in ("history/load", "history/list/v2") or not isinstance(data, dict):
                continue
            if str(data.get("asset", "")).replace("/", "").upper() != symbol:
                continue
            raw_candles = data.get("candles") or data.get("data") or []
            result = []
            for item in raw_candles:
                try:
                    if isinstance(item, list) and len(item) >= 5:
                        timestamp, opening, closing, high, low = item[:5]
                    elif isinstance(item, dict):
                        timestamp = item["time"]
                        opening = item["open"]
                        closing = item["close"]
                        high = item["high"]
                        low = item["low"]
                    else:
                        continue
                    timestamp = int(float(timestamp))
                    if timestamp > 10**12:
                        timestamp //= 1000
                    result.append(Candle(timestamp, float(opening), float(high), float(low), float(closing)))
                except (KeyError, TypeError, ValueError):
                    continue
            return sorted({c.timestamp: c for c in result}.values(), key=lambda c: c.timestamp)
