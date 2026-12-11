import os
from math import isfinite
from dataclasses import dataclass


@dataclass(frozen=True)
class Config:
    telegram_token: str
    telegram_chat_id: str
    quotex_ssid: str
    ws_url: str = "wss://ws2.qxbroker.com/socket.io/?EIO=3&transport=websocket"
    news_url: str = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
    database: str = "signals.sqlite3"
    base_amount: float = 1.0
    timezone: str = "Africa/Harare"
    is_demo: bool = True

    @classmethod
    def from_env(cls) -> "Config":
        required = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "QUOTEX_SSID")
        missing = [key for key in required if not os.getenv(key)]
        if missing:
            raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")
        amount = float(os.getenv("TRADE_AMOUNT", "1"))
        if not isfinite(amount) or amount <= 0:
            raise RuntimeError("TRADE_AMOUNT must be greater than zero")
        return cls(
            telegram_token=os.environ["TELEGRAM_BOT_TOKEN"],
            telegram_chat_id=os.environ["TELEGRAM_CHAT_ID"],
            quotex_ssid=os.environ["QUOTEX_SSID"],
            ws_url=os.getenv("QUOTEX_WS_URL", cls.ws_url),
            news_url=os.getenv("NEWS_CALENDAR_URL", cls.news_url),
            database=os.getenv("DATABASE_PATH", cls.database),
            base_amount=amount,
            timezone=os.getenv("TIMEZONE", cls.timezone),
            is_demo=os.getenv("QUOTEX_IS_DEMO", "true").lower() == "true",
        )
