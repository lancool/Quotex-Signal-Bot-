import asyncio
import logging
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .config import Config
from .models import Signal
from .news import NewsCalendar
from .otcharts_feed import FeedConfigurationError, OTChartsFeed
from .storage import Store
from .strategy import PAIRS, evaluate
from .telegram_bot import TelegramBot

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger("qxsignal")
_last_no_signal_bucket: int | None = None


async def notify_no_signal(bot: TelegramBot, reason: str, now: datetime) -> None:
    global _last_no_signal_bucket
    bucket = int(now.timestamp()) // 300
    if bucket != _last_no_signal_bucket:
        await bot.send_no_signal(reason)
        _last_no_signal_bucket = bucket


async def scan(
    feed: OTChartsFeed,
    bot: TelegramBot,
    store: Store,
    news: NewsCalendar,
    config: Config,
) -> None:
    timezone_info = ZoneInfo(config.timezone)
    now = datetime.now(timezone_info)
    if not store.signals_enabled():
        return
    feed.ensure_connected()
    allowed, _ = store.can_signal(now)
    if not allowed or store.has_pending_signal():
        return
    try:
        if await news.blocked(datetime.now(timezone.utc)):
            logger.info("Skipping scan during USD event blackout")
            await notify_no_signal(bot, "USD news blackout", now)
            return
    except Exception:
        logger.exception("News calendar unavailable; failing closed")
        await notify_no_signal(bot, "news calendar unavailable", now)
        return

    if time.monotonic() - feed.instruments_updated_at >= 300:
        await feed.refresh_instruments()

    forced_pair = store.gale_pair()
    candidates = []
    evaluations = []
    incomplete_feed = False
    for pair in PAIRS:
        if forced_pair and pair != forced_pair:
            continue
        if store.pair_blocked(pair, now) or store.cooldown_active(pair, now):
            continue
        payout, is_open = feed.payout_and_open(pair)
        if not is_open:
            continue
        if payout is None:
            incomplete_feed = True
            break
        if payout < 80:
            continue
        try:
            if not feed.pair_is_fresh(pair):
                incomplete_feed = True
                break
            candles = await feed.candles(pair)
        except Exception:
            logger.exception("Could not retrieve candles for %s", pair)
            incomplete_feed = True
            break
        if len(candles) < 70:
            incomplete_feed = True
            break
        current_epoch = int(time.time())
        candles = [candle for candle in candles if candle.timestamp + 300 <= current_epoch]
        if len(candles) < 70:
            incomplete_feed = True
            break
        last_candle = candles[-1]
        if current_epoch - (last_candle.timestamp + 300) > 60:
            incomplete_feed = True
            break
        evaluation = evaluate(candles)
        evaluations.append(evaluation)
        if evaluation.direction and evaluation.adx is not None and evaluation.atr_ratio is not None:
            candidates.append((pair, payout, candles[-1], evaluation))

    current_epoch = int(time.time())
    if any(current_epoch - (candidate[2].timestamp + 300) > 60 for candidate in candidates):
        incomplete_feed = True
    if incomplete_feed:
        await notify_no_signal(bot, "required OTCharts data unavailable", now)
        return
    if not candidates:
        reasons = {item.reason for item in evaluations}
        reason = (
            "SIDEWAYS" if reasons == {"NO SIGNAL - SIDEWAYS"}
            else "filters/data unavailable"
        )
        await notify_no_signal(bot, reason, now)
        return
    pair, payout, candle, evaluation = max(candidates, key=lambda item: item[3].adx or 0)
    if time.monotonic() - feed.instruments_updated_at >= 300:
        await feed.refresh_instruments()
    payout, is_open = feed.payout_and_open(pair)
    if not is_open or payout is None or payout < 80:
        await notify_no_signal(bot, "payout/market eligibility changed", now)
        return
    try:
        if await news.blocked(datetime.now(timezone.utc)):
            await notify_no_signal(bot, "USD news blackout", datetime.now(timezone_info))
            return
    except Exception:
        logger.exception("News calendar unavailable before send; failing closed")
        await notify_no_signal(
            bot, "news calendar unavailable", datetime.now(timezone_info)
        )
        return
    now = datetime.now(timezone_info)
    allowed, _ = store.can_signal(now)
    current_gale_pair = store.gale_pair()
    if (
        not allowed
        or not store.signals_enabled()
        or store.has_pending_signal()
        or store.cooldown_active(pair, now)
        or current_gale_pair != forced_pair
        or store.has_candle_signal(pair, candle.timestamp)
        or int(time.time()) - (candle.timestamp + 300) > 60
    ):
        return
    signal = Signal(
        pair=pair,
        direction=evaluation.direction or "",
        score=evaluation.score,
        adx=evaluation.adx or 0,
        atr_ratio=evaluation.atr_ratio or 0,
        payout=payout,
        candle=candle,
        created_at=now,
        gale=current_gale_pair == pair,
    )
    await bot.send_signal(signal)
    global _last_no_signal_bucket
    _last_no_signal_bucket = int(now.timestamp()) // 300


async def run() -> None:
    config = Config.from_env()
    store = Store(config.database, config.timezone)
    news = NewsCalendar(config.news_url)
    bot = TelegramBot(config, store)
    await bot.application.initialize()
    await bot.application.start()
    if bot.application.updater is None:
        raise RuntimeError("Telegram polling updater is unavailable")
    await bot.application.updater.start_polling()
    try:
        await bot.send_control_panel()
        logger.info("Telegram bot started; connecting to OTCharts Quotex OTC feed")
        while True:
            feed = OTChartsFeed(config.otcharts_api_key)
            try:
                await feed.connect()
                logger.info("Connected to OTCharts Quotex OTC market data")
                while True:
                    await scan(feed, bot, store, news, config)
                    await asyncio.sleep(20)
            except asyncio.CancelledError:
                raise
            except FeedConfigurationError:
                logger.exception("OTCharts feed configuration/plan rejected; signals disabled")
                if store.signals_enabled():
                    try:
                        await notify_no_signal(
                            bot,
                            "OTCharts API key/plan or pair access unavailable",
                            datetime.now(ZoneInfo(config.timezone)),
                        )
                    except Exception:
                        logger.exception("Could not send OTCharts feed status to Telegram")
                await asyncio.Event().wait()
            except Exception:
                logger.exception("OTCharts feed unavailable; no signals will be sent")
                if store.signals_enabled():
                    try:
                        await notify_no_signal(
                            bot, "OTCharts feed unavailable", datetime.now(ZoneInfo(config.timezone))
                        )
                    except Exception:
                        logger.exception("Could not send feed status to Telegram")
                await asyncio.sleep(30)
            finally:
                await feed.close()
    finally:
        await bot.application.updater.stop()
        await bot.application.stop()
        await bot.application.shutdown()


if __name__ == "__main__":
    asyncio.run(run())
