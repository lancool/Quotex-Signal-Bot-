from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Candle:
    timestamp: int
    open: float
    high: float
    low: float
    close: float

    @property
    def range(self) -> float:
        return self.high - self.low


@dataclass(frozen=True)
class Signal:
    pair: str
    direction: str
    score: int
    adx: float
    atr_ratio: float
    payout: float
    candle: Candle
    created_at: datetime
    gale: bool = False
