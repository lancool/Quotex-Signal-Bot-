import asyncio
import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .config import Config
from .models import Signal
from .news import NewsCalendar
from .otcharts_feed import FeedError, OTChartsFeed
from .storage import Store
from .strategy import evaluate
from .telegram_bot import TelegramBot

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger("qxsignal")
SCAN_COOLDOWN_SECONDS = 300


async def scan(
    feed: OTChartsFeed,
    bot: TelegramBot,
    store: Store,
    news: NewsCalendar,
    config: Config,
) -> str:
    timezone_info = ZoneInfo(config.timezone)
    now = datetime.now(timezone_info)
    if not store.signals_enabled():
        return "NO SIGNAL - signal searching is paused."
    allowed, reason = store.can_signal(now)
    if not allowed:
        return f"NO SIGNAL - {reason}."
    if store.has_pending_signal():
        return "NO SIGNAL - report the previous signal result first."

    last_scan = store.last_scan_at()
    if last_scan is not None and int(now.timestamp()) - last_scan < SCAN_COOLDOWN_SECONDS:
        wait_seconds = SCAN_COOLDOWN_SECONDS - (int(now.timestamp()) - last_scan)
        return f"Scan cooldown active; try again in {wait_seconds} seconds."

    selected_pairs = store.selected_pairs()
    if not selected_pairs:
        return "Select your pairs first: use /pairs, then /select 1 2 3."
    current_payouts = store.configured_payouts(now)
    payout_eligible_pairs = [
        item
        for item in selected_pairs
        if current_payouts.get(item["label"], 0) >= 80
    ]
    if not payout_eligible_pairs:
        return (
            "NO SIGNAL - no selected pair has a current payout at or above 80%. "
            "Set values with /payout EURUSD_otc 85, then check /payouts."
        )
    eligible_pairs = [
        item
        for item in payout_eligible_pairs
        if not store.pair_blocked(item["label"], now)
        and not store.cooldown_active(item["label"], now)
        and (not store.gale_pair() or store.gale_pair() == item["label"])
    ]
    if not eligible_pairs:
        return (
            "NO SIGNAL - no selected pair is eligible. Check payouts, cooldowns, "
            "and pair pauses with /payouts and /status."
        )

    try:
        if await news.blocked(datetime.now(timezone.utc)):
            return "NO SIGNAL - USD news blackout."
    except Exception:
        logger.exception("News calendar unavailable; failing closed")
        return "NO SIGNAL - news calendar unavailable."

    try:
        usage = await feed.usage()
    except FeedError as error:
        logger.warning("%s", error)
        return "NO SIGNAL - could not verify OTCharts API quota."
    symbols_request = feed.pair_options_need_refresh
    if symbols_request and usage.remaining < 1:
        return (
            f"NO SIGNAL - OTCharts quota has {usage.remaining} requests left; "
            "symbol discovery needs one request."
        )
    if not store.signals_enabled():
        return "Scan stopped; signal searching is paused."

    requests_attempted = int(symbols_request)
    if symbols_request:
        store.record_scan_attempt(now)
    try:
        options = await feed.available_pairs()
    except FeedError as error:
        logger.warning("%s", error)
        return "NO SIGNAL - OTCharts did not return its Quotex forex OTC list."
    available_by_symbol = {
        option.symbol: option for option in options if option.is_open
    }
    unavailable_pairs = [
        item["label"]
        for item in eligible_pairs
        if item["symbol"] not in available_by_symbol
    ]
    eligible_pairs = [
        item for item in eligible_pairs
        if item["symbol"] in available_by_symbol
    ]
    if not eligible_pairs:
        unavailable = ", ".join(unavailable_pairs) or "all configured pairs"
        return (
            f"NO SIGNAL - these selected pairs are not currently open in OTCharts: {unavailable}. "
            f"Symbol discovery used {requests_attempted} request."
        )

    try:
        usage = await feed.usage()
    except FeedError as error:
        logger.warning("%s", error)
        return "NO SIGNAL - could not verify OTCharts API quota."
    if usage.remaining < len(eligible_pairs):
        return (
            f"NO SIGNAL - OTCharts quota has {usage.remaining} requests left, "
            f"but this scan needs up to {len(eligible_pairs)} candle requests. "
            f"Symbol discovery used {requests_attempted} request."
        )

    if not store.signals_enabled():
        return "Scan stopped; signal searching is paused."
    if not symbols_request:
        store.record_scan_attempt(now)
    candidates = []
    for selected in eligible_pairs:
        pair = selected["label"]
        if not store.signals_enabled():
            return "Scan stopped; signal searching is paused."
        requests_attempted += 1
        try:
            candles = await feed.candles(selected["symbol"])
        except FeedError as error:
            logger.warning("%s", error)
            continue
        evaluation = evaluate(candles)
        if not evaluation.direction or evaluation.adx is None or evaluation.atr_ratio is None:
            continue
        candidates.append(
            (pair, current_payouts[pair], candles[-1], evaluation)
        )

    if not store.signals_enabled():
        return "Scan stopped; signal searching is paused."
    if not candidates:
        return (
            f"NO SIGNAL - no 4/4 setup. This scan used "
            f"{requests_attempted} OTCharts request(s)."
        )

    pair, payout, candle, evaluation = max(
        candidates, key=lambda item: item[3].adx or 0
    )
    now = datetime.now(timezone_info)
    allowed, reason = store.can_signal(now)
    current_gale_pair = store.gale_pair()
    if (
        not allowed
        or not store.signals_enabled()
        or store.has_pending_signal()
        or store.cooldown_active(pair, now)
        or current_gale_pair not in (None, pair)
        or store.has_candle_signal(pair, candle.timestamp)
        or int(now.timestamp()) - (candle.timestamp + 300) > 600
        or store.payout(pair, now) != payout
    ):
        return "NO SIGNAL - eligibility changed during the scan."
    try:
        if await news.blocked(datetime.now(timezone.utc)):
            return "NO SIGNAL - USD news blackout."
    except Exception:
        logger.exception("News calendar unavailable before sending; failing closed")
        return "NO SIGNAL - news calendar unavailable."
    if not store.signals_enabled():
        return "Scan stopped; signal searching is paused."

    signal = Signal(
        pair=pair,
        direction=evaluation.direction,
        score=evaluation.score,
        adx=evaluation.adx,
        atr_ratio=evaluation.atr_ratio,
        payout=payout,
        candle=candle,
        created_at=datetime.now(timezone_info),
        gale=current_gale_pair == pair,
    )
    await bot.send_signal(signal)
    return (
        f"Signal sent for {pair}. This scan used "
        f"{requests_attempted} OTCharts request(s)."
    )


async def run() -> None:
    config = Config.from_env()
    store = Store(config.database, config.timezone)
    news = NewsCalendar(config.news_url)
    feed = OTChartsFeed(config.otcharts_api_key)
    bot = TelegramBot(config, store)
    bot.set_scan_handler(lambda: scan(feed, bot, store, news, config))
    bot.set_pair_loader(
        feed.available_pairs,
        feed.usage,
        lambda: feed.pair_options_need_refresh,
    )

    await bot.application.initialize()
    await bot.application.start()
    if bot.application.updater is None:
        raise RuntimeError("Telegram polling updater is unavailable")
    await bot.application.updater.start_polling()
    logger.info("Telegram bot started in on-demand mode; no background scans")
    try:
        await bot.send_control_panel()
        await asyncio.Event().wait()
    finally:
        await bot.application.updater.stop()
        await bot.application.stop()
        await bot.application.shutdown()


if __name__ == "__main__":
    asyncio.run(run())
