# Quotex 5-minute Telegram signal bot

This worker reads Quotex market data through an **unofficial, undocumented** Socket.IO connection and sends eligible signals to one Telegram chat. It is read-only: it does not place or manage trades. The connection protocol can change or be rejected by Quotex, and an expired SSID stops data collection. The client uses a normal WebSocket connection; it does not attempt to bypass access controls.

The strategy is intentionally strict: the five allowed non-OTC FX pairs, 5-minute candles, 5-minute expiry, payout of at least 80%, ADX above 25, and all four signal checks must pass. It never signals crypto, stocks, commodities, gold, or OTC instruments. If any required data is absent or stale, it sends no trade signal. A USD calendar outage also blocks signals.

## Deploy on Render

Create a **Background Worker** from this repository using `render.yaml`, or set:

- Build command: `pip install -r requirements.txt`
- Start command: `python -m qxsignal`
- `TELEGRAM_BOT_TOKEN`: token from BotFather
- `TELEGRAM_CHAT_ID`: the one chat allowed to receive signals and report outcomes
- `QUOTEX_SSID`: your session ID, stored only as a Render secret environment variable

Optional variables are `QUOTEX_WS_URL`, `NEWS_CALENDAR_URL`, `DATABASE_PATH`, `TRADE_AMOUNT` (default `$1`), `TIMEZONE` (default `Africa/Harare`), and `QUOTEX_IS_DEMO` (default `true`). Keep the SSID private; never commit it or paste it into a public issue or log. Render must use a persistent disk mounted where `DATABASE_PATH` points if signal/result limits should survive worker restarts.

The economic calendar defaults to the Forex Factory weekly JSON feed. If the feed is unreachable or malformed, the bot fails closed and sends no signals. It blocks USD NFP, CPI, FOMC, and interest-rate events for 30 minutes before and after the event.

## Telegram workflow and limits

Each signal has a **Next** button. It opens the requested result choices: **Direct win**, **Win with gale**, or **Loss**. A reported initial loss queues at most one same-pair gale signal at 2x the configured amount, and only if a fresh 4/4 setup occurs; a gale loss blocks that pair for an hour. Two final losses in a row pause the bot for an hour, three losses or three wins stop signals for the day, and no more than five signals can be sent in a day. The 10-minute same-pair cooldown and one unresolved signal at a time are also enforced.

Signal outcomes are user-reported; the bot does not know whether a trade was placed or settled. The displayed amount is informational only. Binary options are high risk; signals are not a guarantee of results.

## Local checks

```sh
python -m unittest discover -s tests
```
