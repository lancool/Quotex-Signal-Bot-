import asyncio
from datetime import datetime, timedelta
from typing import Awaitable, Callable
from zoneinfo import ZoneInfo

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from .config import Config
from .models import Signal
from .otcharts_feed import FeedError, PairOption
from .storage import Store


class TelegramBot:
    def __init__(self, config: Config, store: Store) -> None:
        self.config = config
        self.store = store
        self.application = Application.builder().token(config.telegram_token).build()
        self.application.add_handler(CommandHandler("start", self.start))
        self.application.add_handler(CommandHandler("status", self.status))
        self.application.add_handler(CommandHandler("stop", self.stop))
        self.application.add_handler(CommandHandler("resume", self.resume))
        self.application.add_handler(CommandHandler("scan", self.scan))
        self.application.add_handler(CommandHandler("pairs", self.pairs))
        self.application.add_handler(CommandHandler("select", self.select))
        self.application.add_handler(CommandHandler("payout", self.payout))
        self.application.add_handler(CommandHandler("payouts", self.payouts))
        self.application.add_handler(CommandHandler("usage", self.usage))
        self.application.add_handler(CallbackQueryHandler(self.callback))
        self.application.add_handler(
            MessageHandler(filters.TEXT & ~filters.COMMAND, self.control_button)
        )
        self.timezone = ZoneInfo(config.timezone)
        self.scan_handler: Callable[[], Awaitable[str]] | None = None
        self.pair_loader: Callable[[bool], Awaitable[list[PairOption]]] | None = None
        self.usage_loader: Callable[[], Awaitable[object]] | None = None
        self.pair_catalog_needs_refresh: Callable[[], bool] | None = None
        self.available_pairs: list[PairOption] = []
        self.scan_lock = asyncio.Lock()

    @staticmethod
    def _control_keyboard() -> ReplyKeyboardMarkup:
        return ReplyKeyboardMarkup(
            [["⏹ Stop signals"], ["▶️ Resume signals"]],
            resize_keyboard=True,
            is_persistent=True,
        )

    async def send_control_panel(self) -> None:
        message = (
            "Signals are currently paused."
            if not self.store.signals_enabled()
            else "Quotex OTC signal bot is online. Use these buttons to pause or resume."
        )
        await self.application.bot.send_message(
            chat_id=self.config.telegram_chat_id,
            text=message,
            reply_markup=self._control_keyboard(),
        )

    def set_scan_handler(self, handler: Callable[[], Awaitable[str]]) -> None:
        self.scan_handler = handler

    def set_pair_loader(
        self,
        loader: Callable[[bool], Awaitable[list[PairOption]]],
        usage_loader: Callable[[], Awaitable[object]],
        needs_refresh: Callable[[], bool],
    ) -> None:
        self.pair_loader = loader
        self.usage_loader = usage_loader
        self.pair_catalog_needs_refresh = needs_refresh

    async def _load_pair_options(self, refresh: bool = False) -> list[PairOption]:
        if self.pair_loader is None:
            raise FeedError("Pair catalogue is not ready")
        needs_request = refresh or (
            self.pair_catalog_needs_refresh()
            if self.pair_catalog_needs_refresh
            else True
        )
        if needs_request and self.usage_loader:
            usage = await self.usage_loader()
            if usage.remaining < 1:
                raise FeedError("OTCharts candle/API request quota is empty")
        self.available_pairs = await self.pair_loader(refresh)
        return self.available_pairs

    def _authorized(self, update: Update) -> bool:
        return bool(
            update.effective_chat
            and str(update.effective_chat.id) == self.config.telegram_chat_id
        )

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.message:
            return
        await update.message.reply_text(
            "Quotex OTC 5-minute signal bot is running in read-only mode. "
            "It never places trades. Use the buttons below to pause or resume signals.",
            reply_markup=self._control_keyboard(),
        )

    async def status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.message:
            return
        allowed, reason = self.store.can_signal(datetime.now(self.timezone))
        state = (
            "signals paused"
            if not self.store.signals_enabled()
            else "waiting for signal result"
            if self.store.has_pending_signal()
            else "ready" if allowed else reason.lower()
        )
        await update.message.reply_text(
            f"Bot status: {state}.", reply_markup=self._control_keyboard()
        )

    async def stop(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.effective_message:
            return
        self.store.set_signals_enabled(False)
        await update.effective_message.reply_text(
            "Signal searching and posting paused. Existing result buttons still work.",
            reply_markup=self._control_keyboard(),
        )

    def _find_pair_option(self, value: str) -> PairOption | None:
        normalized = value.upper().replace("/", "").replace("_", "").replace(" ", "")
        for option in self.available_pairs:
            if normalized in {
                option.symbol.upper().replace("/", "").replace("_", "").replace(" ", ""),
                option.label.upper().replace("/", "").replace("_", "").replace(" ", ""),
            }:
                return option
        return None

    async def pairs(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.effective_message:
            return
        refresh = bool(context.args and context.args[0].lower() == "refresh")
        try:
            options = await self._load_pair_options(refresh)
        except FeedError as error:
            await update.effective_message.reply_text(f"Could not load OTCharts pairs: {error}")
            return
        selected = {item["symbol"] for item in self.store.selected_pairs()}
        available = [option for option in options if option.is_open]
        if not available:
            await update.effective_message.reply_text(
                "OTCharts did not report any open Quotex forex OTC pairs."
            )
            return
        lines = [
            f"{index}. {option.label} ({option.symbol})"
            f"{' — selected' if option.symbol in selected else ''}"
            for index, option in enumerate(available, 1)
        ]
        await update.effective_message.reply_text(
            "Open forex OTC pairs in your OTCharts Quotex book:\n"
            + "\n".join(lines)
            + "\n\nChoose up to five with /select 1 2 3. "
            "Use /pairs refresh to refresh the provider list."
        )

    async def select(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.effective_message:
            return
        try:
            options = await self._load_pair_options()
        except FeedError as error:
            await update.effective_message.reply_text(f"Could not load OTCharts pairs: {error}")
            return
        available = [option for option in options if option.is_open]
        arguments = [
            part for arg in context.args for part in arg.split(",") if part.strip()
        ]
        if not arguments:
            await update.effective_message.reply_text(
                "Choose up to five pair numbers/symbols from /pairs, e.g. /select 1 2 3."
            )
            return
        chosen = []
        for argument in arguments:
            if argument.isdigit():
                index = int(argument) - 1
                option = available[index] if 0 <= index < len(available) else None
            else:
                option = self._find_pair_option(argument)
            if option is None or not option.is_open:
                await update.effective_message.reply_text(
                    f"'{argument}' is not an open pair in the current OTCharts list. Use /pairs."
                )
                return
            if option.symbol not in {item.symbol for item in chosen}:
                chosen.append(option)
        if len(chosen) > 5:
            await update.effective_message.reply_text("Choose no more than five pairs.")
            return
        selections = [
            {"label": option.label, "symbol": option.symbol} for option in chosen
        ]
        self.store.set_selected_pairs(selections)
        await update.effective_message.reply_text(
            "Selected pairs: " + ", ".join(option.label for option in chosen)
        )

    async def payout(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.effective_message:
            return
        if len(context.args) != 2:
            await update.effective_message.reply_text(
                "Set a current payout with: /payout EURUSD_otc 85"
            )
            return
        option = self._find_pair_option(context.args[0])
        selected = {item["symbol"]: item["label"] for item in self.store.selected_pairs()}
        if option is None or option.symbol not in selected:
            await update.effective_message.reply_text(
                "Choose a pair selected in /select and enter it as shown in /pairs."
            )
            return
        try:
            percentage = float(context.args[1].removesuffix("%"))
            if not 0 <= percentage <= 100:
                raise ValueError
        except ValueError:
            await update.effective_message.reply_text("Payout must be a number from 0 to 100.")
            return
        pair = selected[option.symbol]
        self.store.set_payout(pair, percentage, datetime.now(self.timezone))
        await update.effective_message.reply_text(
            f"Saved {pair} payout at {percentage:g}% for 15 minutes. "
            "Verify it against the current Quotex payout before scanning."
        )

    async def payouts(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.effective_message:
            return
        now = datetime.now(self.timezone)
        current = self.store.configured_payouts(now)
        selections = self.store.selected_pairs()
        lines = [
            f"{item['label']}: {current[item['label']]:g}% (valid)"
            if item["label"] in current
            else f"{item['label']}: not set or expired"
            for item in selections
        ]
        if not lines:
            lines = ["No pairs selected. Use /pairs, then /select."]
        await update.effective_message.reply_text(
            "Manual payouts expire after 15 minutes:\n" + "\n".join(lines)
        )

    async def usage(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.effective_message:
            return
        if self.usage_loader is None:
            await update.effective_message.reply_text("OTCharts quota information is unavailable.")
            return
        try:
            usage = await self.usage_loader()
        except FeedError as error:
            await update.effective_message.reply_text(f"Could not check OTCharts quota: {error}")
            return
        await update.effective_message.reply_text(
            f"OTCharts plan: {usage.plan_name or usage.plan}\n"
            f"Requests used: {usage.used}/{usage.quota} per {usage.per}\n"
            f"Requests remaining: {usage.remaining}"
        )

    async def scan(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.effective_message:
            return
        if not self.store.signals_enabled():
            await update.effective_message.reply_text("Signals are paused. Use Resume signals first.")
            return
        if self.scan_handler is None:
            await update.effective_message.reply_text("Scanner is not ready yet.")
            return
        if self.scan_lock.locked():
            await update.effective_message.reply_text("A scan is already running.")
            return
        async with self.scan_lock:
            await update.effective_message.reply_text(
                "Checking current closed 5-minute candles. Each eligible pair uses one API call."
            )
            result = await self.scan_handler()
            await update.effective_message.reply_text(result)

    async def resume(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.effective_message:
            return
        self.store.set_signals_enabled(True)
        await update.effective_message.reply_text(
            "Signal searching resumed.", reply_markup=self._control_keyboard()
        )

    async def control_button(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        if not self._authorized(update) or not update.effective_message:
            return
        text = update.effective_message.text
        if text == "⏹ Stop signals":
            await self.stop(update, context)
        elif text == "▶️ Resume signals":
            await self.resume(update, context)

    async def send_signal(self, signal: Signal) -> str:
        signal_id = self.store.register_signal(signal)
        local_time = signal.created_at.astimezone(self.timezone)
        expiry = local_time + timedelta(minutes=5)
        candle_time = datetime.fromtimestamp(signal.candle.timestamp, ZoneInfo("UTC"))
        direction_icon = "🟩" if signal.direction == "BUY" else "🟥"
        gale_line = (
            f"\n🔁 1️⃣ GALE -> {(expiry + timedelta(minutes=5)):%H:%M} | "
            f"${self.config.base_amount * 2:g}"
            if not signal.gale
            else "\n🔁 1️⃣ GALE SIGNAL (no further gale)"
        )
        message = (
            f"💹 {signal.pair} | {local_time:%H:%M} | {signal.direction} {direction_icon}\n\n"
            f"⏱️ EXPIRY: {expiry:%H:%M} (5 MIN){gale_line}\n\n"
            f"💯 SCORE {signal.score}/4 ¦ ADX {signal.adx:.1f} ¦ ATRx {signal.atr_ratio:.2f}\n"
            f"💵 PAYOUT {signal.payout:.0f}% (manual) ¦ "
            f"AMOUNT ${self.config.base_amount * (2 if signal.gale else 1):g}\n"
            f"Reason: {signal.reason}\n"
            f"🕯️ Last Closed 5M ({candle_time:%Y-%m-%d %H:%M:%S %Z}): "
            f"O={signal.candle.open:.5f} | C={signal.candle.close:.5f}"
        )
        keyboard = InlineKeyboardMarkup(
            [[InlineKeyboardButton("Next ➡️", callback_data=f"next:{signal_id}")]]
        )
        try:
            await self.application.bot.send_message(
                chat_id=self.config.telegram_chat_id, text=message, reply_markup=keyboard
            )
        except Exception:
            self.store.cancel_signal(signal_id)
            raise
        return signal_id

    async def send_no_signal(self, reason: str) -> None:
        await self.application.bot.send_message(
            chat_id=self.config.telegram_chat_id, text=f"NO SIGNAL - {reason}"
        )

    async def callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None:
            return
        if not self._authorized(update):
            await query.answer("Not authorized.", show_alert=True)
            return
        data = query.data or ""
        if data.startswith("next:"):
            signal_id = data.partition(":")[2]
            keyboard = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("Direct win ✅", callback_data=f"result:direct_win:{signal_id}"),
                        InlineKeyboardButton("Win with gale ✅", callback_data=f"result:win_gale:{signal_id}"),
                    ],
                    [InlineKeyboardButton("Loss ❌", callback_data=f"result:loss:{signal_id}")],
                ]
            )
            await query.answer()
            await query.edit_message_reply_markup(reply_markup=keyboard)
            return
        if not data.startswith("result:"):
            await query.answer()
            return
        _, result, signal_id = data.split(":", 2)
        try:
            _, is_win = self.store.report_result(
                signal_id, result, datetime.now(self.timezone)
            )
        except ValueError as error:
            await query.answer(str(error), show_alert=True)
            return
        await query.answer("Result saved.")
        outcome = "WIN ✅" if is_win else "LOSS ❌"
        await query.edit_message_text(
            text=f"{query.message.text}\n\nResult recorded: {outcome}",
            reply_markup=None,
        )
