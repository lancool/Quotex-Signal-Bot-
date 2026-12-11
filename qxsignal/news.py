from datetime import datetime, timedelta, timezone

import httpx

KEY_EVENTS = ("nonfarm", "nfp", "cpi", "fomc", "interest rate", "rate decision")


class NewsCalendar:
    def __init__(self, url: str) -> None:
        self.url = url
        self._events: list[datetime] = []
        self._updated_at: datetime | None = None

    async def blocked(self, now: datetime) -> bool:
        if self._updated_at is None or now - self._updated_at > timedelta(minutes=15):
            await self.refresh()
        return any(abs((event - now).total_seconds()) <= 30 * 60 for event in self._events)

    async def refresh(self) -> None:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(self.url)
            response.raise_for_status()
            payload = response.json()
        if not isinstance(payload, list):
            raise ValueError("News calendar returned an unexpected response")
        events = []
        for item in payload:
            if not isinstance(item, dict) or item.get("country") != "USD":
                continue
            title = str(item.get("title", "")).lower()
            if not any(term in title for term in KEY_EVENTS):
                continue
            raw_date = item.get("date")
            if not isinstance(raw_date, str):
                continue
            event_time = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
            if event_time.tzinfo is None:
                event_time = event_time.replace(tzinfo=timezone.utc)
            events.append(event_time.astimezone(timezone.utc))
        self._events = events
        self._updated_at = datetime.now(timezone.utc)
