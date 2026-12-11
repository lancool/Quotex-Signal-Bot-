# Quotex OTC 5-minute Telegram signal bot

This worker reads Quotex OTC prices from OTCharts and sends eligible signals to one Telegram chat. OTCharts is an independent third-party provider, not an official Quotex API. This bot is read-only and never places or manages trades. It does not use a Quotex SSID.

The strategy checks EUR/USD OTC, GBP/USD OTC, USD/JPY OTC, EUR/JPY OTC, and AUD/USD OTC using 5-minute candles and a 5-minute expiry. It requires the pair to be open, confirmed as OTC by the feed, payout of at least 80%, ADX above 25, fresh candles and live ticks, no USD news blackout, and all four signal checks. It fails closed if any required data is absent or stale.

## Deploy on Render

Create a **Background Worker** from this repository using `render.yaml`, or set:

- Build command: `pip install -r requirements.txt`
- Start command: `python -m qxsignal`
- `TELEGRAM_BOT_TOKEN`: token from BotFather
- `TELEGRAM_CHAT_ID`: the one chat allowed to receive signals and report outcomes
- `OTCHARTS_API_KEY`: your OTCharts API key, stored only as a Render secret

The OTCharts plan must include live streaming for the Quotex book and access to all five configured pairs. The free tier documented by the client does not include live streams; this worker will refuse to start with a plan that has no stream capacity. Check the current plan limits with OTCharts before upgrading. Keep the key private; never commit it or paste it into chat or logs. If a key has been exposed, revoke it and replace it.

Optional variables are `NEWS_CALENDAR_URL`, `DATABASE_PATH`, `TRADE_AMOUNT` (default `$1`), and `TIMEZONE` (default `Africa/Harare`). `render.yaml` configures a persistent disk at `/var/data`, used to retain signal limits and pause state through worker restarts.

The economic calendar defaults to the Forex Factory weekly JSON feed. If the feed is unreachable or malformed, the bot fails closed. It blocks USD NFP, CPI, FOMC, and interest-rate events for 30 minutes before and after the event.

## Telegram controls and limits

Use `/start` to show the persistent **Stop signals** and **Resume signals** buttons. `/stop` pauses searching and signal posting, while result buttons continue to work. `/resume` re-enables scanning. The pause state survives worker restarts.

Each signal has a **Next** button. It opens **Direct win**, **Win with gale**, or **Loss**. A reported initial loss queues at most one same-pair gale signal at 2x the configured amount, and only if a fresh 4/4 setup occurs; a gale loss blocks that pair for an hour. Two final losses in a row pause the bot for an hour, three losses or three wins stop signals for the day, and no more than five signals can be sent in a day. The 10-minute same-pair cooldown and one unresolved signal at a time are also enforced.

Signal outcomes are user-reported; the bot does not know whether a trade was placed or settled. The displayed amount is informational only. Binary options are high risk; signals are not a guarantee of results.

## Local checks

```sh
python -m unittest discover -s tests
```
