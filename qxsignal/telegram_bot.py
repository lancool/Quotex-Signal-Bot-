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
from .storage import Store
from .strategy import PAIRS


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
        self.application.add_handler(CommandHandler("payout", self.payout))
        self.application.add_handler(CommandHandler("payouts", self.payouts))
        self.application.add_handler(CallbackQueryHandler(self.callback))
        self.application.add_handler(
            MessageHandler(filters.TEXT & ~filters.COMMAND, self.control_button)
        )
        self.timezone = ZoneInfo(config.timezone)
        self.scan_handler: Callable[[], Awaitable[str]] | None = None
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

    @staticmethod
    def _normalize_pair(value: str) -> str | None:
        normalized = value.upper().replace("/", "").replace("_", "").replace(" ", "")
        normalized = normalized.removesuffix("OTC")
        for pair in PAIRS:
            if normalized == pair.replace("/", "").replace(" OTC", ""):
                return pair
        return None

    async def payout(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.effective_message:
            return
        if len(context.args) != 2:
            await update.effective_message.reply_text(
                "Set a current payout with: /payout EURUSD_otc 85"
            )
            return
        pair = self._normalize_pair(context.args[0])
        if pair is None:
            await update.effective_message.reply_text(
                "Unknown pair. Supported OTC pairs: " + ", ".join(PAIRS)
            )
            return
        try:
            percentage = float(context.args[1].removesuffix("%"))
            if not 0 <= percentage <= 100:
                raise ValueError
        except ValueError:
            await update.effective_message.reply_text("Payout must be a number from 0 to 100.")
            return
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
        lines = [
            f"{pair}: {current[pair]:g}% (valid)"
            if pair in current
            else f"{pair}: not set or expired"
            for pair in PAIRS
        ]
        await update.effective_message.reply_text(
            "Manual payouts expire after 15 minutes:\n" + "\n".join(lines)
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
