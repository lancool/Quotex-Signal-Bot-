import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Iterator
from zoneinfo import ZoneInfo

from .models import Signal


class Store:
    def __init__(self, path: str, timezone_name: str) -> None:
        self.path = path
        self.timezone = ZoneInfo(timezone_name)
        with self._connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS signals (
                    id TEXT PRIMARY KEY,
                    pair TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    candle_time INTEGER NOT NULL,
                    gale INTEGER NOT NULL,
                    outcome TEXT,
                    result_at INTEGER
                );
                CREATE TABLE IF NOT EXISTS outcomes (
                    id INTEGER PRIMARY KEY,
                    signal_id TEXT NOT NULL UNIQUE,
                    day TEXT NOT NULL,
                    wins INTEGER NOT NULL,
                    losses INTEGER NOT NULL,
                    final_loss INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS payouts (
                    pair TEXT PRIMARY KEY,
                    percentage REAL NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                """
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def today(self, now: datetime | None = None) -> str:
        return (now or datetime.now(self.timezone)).astimezone(self.timezone).date().isoformat()

    def register_signal(self, signal: Signal) -> str:
        signal_id = uuid.uuid4().hex[:12]
        with self._connect() as db:
            db.execute(
                """INSERT INTO signals
                   (id, pair, direction, created_at, candle_time, gale)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    signal_id,
                    signal.pair,
                    signal.direction,
                    int(signal.created_at.timestamp()),
                    signal.candle.timestamp,
                    int(signal.gale),
                ),
            )
        return signal_id

    def cancel_signal(self, signal_id: str) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM signals WHERE id = ? AND outcome IS NULL", (signal_id,))

    def has_pending_signal(self) -> bool:
        with self._connect() as db:
            return db.execute(
                "SELECT 1 FROM signals WHERE outcome IS NULL LIMIT 1"
            ).fetchone() is not None

    def signals_enabled(self) -> bool:
        with self._connect() as db:
            row = db.execute(
                "SELECT value FROM state WHERE key = 'signals_enabled'"
            ).fetchone()
        return row is None or row["value"] == "1"

    def set_signals_enabled(self, enabled: bool) -> None:
        with self._connect() as db:
            self._set(db, "signals_enabled", "1" if enabled else "0")

    def selected_pairs(self) -> list[dict[str, str]]:
        with self._connect() as db:
            row = db.execute(
                "SELECT value FROM state WHERE key = 'selected_pairs'"
            ).fetchone()
        if row is None:
            return []
        selections = json.loads(row["value"])
        if not isinstance(selections, list):
            raise ValueError("Saved pair selection has invalid format")
        return [
            {"label": str(item["label"]), "symbol": str(item["symbol"])}
            for item in selections
        ]

    def set_selected_pairs(self, selections: list[dict[str, str]]) -> None:
        if len(selections) > 5:
            raise ValueError("You can select up to five pairs")
        symbols = [item["symbol"] for item in selections]
        if len(symbols) != len(set(symbols)):
            raise ValueError("Duplicate pairs are not allowed")
        value = json.dumps(selections, separators=(",", ":"))
        with self._connect() as db:
            self._set(db, "selected_pairs", value)

    def set_payout(self, pair: str, percentage: float, now: datetime) -> None:
        if not 0 <= percentage <= 100:
            raise ValueError("Payout must be between 0 and 100")
        with self._connect() as db:
            db.execute(
                """INSERT INTO payouts (pair, percentage, updated_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT(pair) DO UPDATE SET
                   percentage = excluded.percentage, updated_at = excluded.updated_at""",
                (pair, percentage, int(now.timestamp())),
            )

    def payout(self, pair: str, now: datetime, max_age_seconds: int = 900) -> float | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT percentage, updated_at FROM payouts WHERE pair = ?", (pair,)
            ).fetchone()
        age = int(now.timestamp()) - row["updated_at"] if row is not None else None
        if age is None or not 0 <= age <= max_age_seconds:
            return None
        return float(row["percentage"])

    def configured_payouts(self, now: datetime, max_age_seconds: int = 900) -> dict[str, float]:
        with self._connect() as db:
            rows = db.execute("SELECT pair, percentage, updated_at FROM payouts").fetchall()
        now_epoch = int(now.timestamp())
        return {
            row["pair"]: float(row["percentage"])
            for row in rows
            if 0 <= now_epoch - row["updated_at"] <= max_age_seconds
        }

    def last_scan_at(self) -> int | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT value FROM state WHERE key = 'last_manual_scan'"
            ).fetchone()
        return int(row["value"]) if row else None

    def record_scan_attempt(self, now: datetime) -> None:
        with self._connect() as db:
            self._set(db, "last_manual_scan", str(int(now.timestamp())))

    def last_signal_at(self, pair: str) -> int | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT MAX(created_at) AS value FROM signals WHERE pair = ?", (pair,)
            ).fetchone()
            return row["value"]

    def signal_count_today(self) -> int:
        local_now = datetime.now(self.timezone)
        midnight = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        start = midnight.timestamp()
        end = (midnight + timedelta(days=1)).timestamp()
        with self._connect() as db:
            return db.execute(
                "SELECT COUNT(*) FROM signals WHERE created_at >= ? AND created_at < ?",
                (int(start), int(end)),
            ).fetchone()[0]

    def _daily_results(self) -> tuple[int, int]:
        today = self.today()
        with self._connect() as db:
            row = db.execute(
                "SELECT COALESCE(SUM(wins), 0), COALESCE(SUM(losses), 0) "
                "FROM outcomes WHERE day = ?",
                (today,),
            ).fetchone()
            return int(row[0]), int(row[1])

    def can_signal(self, now: datetime) -> tuple[bool, str]:
        now_epoch = int(now.timestamp())
        with self._connect() as db:
            pause = db.execute(
                "SELECT value FROM state WHERE key = 'pause_until'"
            ).fetchone()
            if pause and int(pause["value"]) > now_epoch:
                return False, "Bot is paused"
            wins, losses = self._daily_results()
            if self.signal_count_today() >= 5:
                return False, "Daily signal limit reached"
            if wins >= 3:
                return False, "Daily win target reached"
            if losses >= 3:
                return False, "Daily loss limit reached"
        return True, ""

    def gale_pair(self) -> str | None:
        with self._connect() as db:
            row = db.execute("SELECT value FROM state WHERE key = 'gale_pair'").fetchone()
            return row["value"] if row and row["value"] else None

    def pair_blocked(self, pair: str, now: datetime) -> bool:
        with self._connect() as db:
            row = db.execute(
                "SELECT value FROM state WHERE key = ?", (f"pair_pause_{pair}",)
            ).fetchone()
        return bool(row and int(row["value"]) > int(now.timestamp()))

    def report_result(self, signal_id: str, result: str, now: datetime) -> tuple[str, bool]:
        if result not in ("direct_win", "win_gale", "loss"):
            raise ValueError("Unknown result")
        with self._connect() as db:
            signal = db.execute("SELECT * FROM signals WHERE id = ?", (signal_id,)).fetchone()
            if signal is None:
                raise ValueError("This signal is no longer available")
            if signal["outcome"] is not None:
                raise ValueError("A result has already been recorded for this signal")
            if result == "win_gale" and signal["gale"]:
                raise ValueError("A second gale is disabled")
            is_win = result in ("direct_win", "win_gale")
            wins = int(is_win)
            losses = int(result in ("win_gale", "loss"))
            final_loss = int(result == "loss")
            day = self.today(now)
            db.execute(
                "UPDATE signals SET outcome = ?, result_at = ? WHERE id = ?",
                (result, int(now.timestamp()), signal_id),
            )
            db.execute(
                "INSERT INTO outcomes (signal_id, day, wins, losses, final_loss) "
                "VALUES (?, ?, ?, ?, ?)",
                (signal_id, day, wins, losses, final_loss),
            )
            pair = signal["pair"]
            if result == "loss" and not signal["gale"]:
                self._set(db, "gale_pair", pair)
            elif result == "loss" and signal["gale"]:
                self._set(db, "gale_pair", "")
                self._set(db, f"pair_pause_{pair}", str(int(now.timestamp()) + 3600))
            else:
                self._set(db, "gale_pair", "")

            last_results = db.execute(
                "SELECT final_loss FROM outcomes ORDER BY id DESC LIMIT 2"
            ).fetchall()
            consecutive = len(last_results) == 2 and all(row[0] for row in last_results)
            day_losses = db.execute(
                "SELECT COALESCE(SUM(losses), 0) FROM outcomes WHERE day = ?", (day,)
            ).fetchone()[0]
            if consecutive or day_losses >= 3:
                self._set(db, "pause_until", str(int(now.timestamp()) + 3600))
            return pair, is_win

    @staticmethod
    def _set(db: sqlite3.Connection, key: str, value: str) -> None:
        db.execute(
            "INSERT INTO state (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def cooldown_active(self, pair: str, now: datetime) -> bool:
        last = self.last_signal_at(pair)
        return last is not None and int(now.timestamp()) - last < 600

    def has_candle_signal(self, pair: str, candle_time: int) -> bool:
        with self._connect() as db:
            return db.execute(
                "SELECT 1 FROM signals WHERE pair = ? AND candle_time = ? LIMIT 1",
                (pair, candle_time),
            ).fetchone() is not None
