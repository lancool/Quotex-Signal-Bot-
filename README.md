# Quotex OTC 5-minute Telegram signal bot

The bot fetches recent Quotex OTC 5-minute candles from OTCharts on demand. It never uses a Quotex SSID, creates live streams, or places trades. OTCharts is independent of Quotex and is not an official broker API.

At startup the bot does not assume a hardcoded watchlist. Use `/pairs` to fetch the supported OTC symbols currently exposed and open in your OTCharts Quotex book, then `/select 1 2 3` to choose up to five. Forex pairs and BTC/USD OTC are supported if OTCharts lists them; other crypto and non-FX instruments are filtered out. Pair discovery is cached for 15 minutes; `/pairs refresh` forces a fresh provider lookup and consumes an API request.

The bot requires closed 5-minute candles, a manually confirmed payout of at least 80%, ADX above 25, all four signal checks, and no USD news blackout. Since the free OTCharts tier does not include payout percentages, manually enter a selected pair's current payout with `/payout EURUSD_otc 85`. The entry expires after 15 minutes. If a pair is closed, absent from the provider book, lacks enough candles, or has stale data, the bot skips it.

## API request budget

Each `/scan` uses at most one candle request per selected eligible pair (up to five). The bot checks remaining quota before candle requests and scans are limited to once every five minutes. The first pair discovery uses one additional request; `/pairs refresh` can use another. `/usage`, `/payouts`, and `/status` do not consume candle quota according to OTCharts' current docs. A 200-request trial therefore supports at most about 40 full five-pair scans, fewer if you refresh the catalogue or requests fail. Select and set payouts only for pairs you want checked.

The bot uses the OTCharts `quotex` venue and symbols such as `EURUSD_otc`, with `tf=300` (seconds) for five-minute candles. It does not use a live stream.

## Files needed on your server

Copy `qxbot.py`, `requirements.txt`, and `.env.example`. Create your own `.env` from `.env.example`; do not upload, publish, or commit your real `.env`.

Required environment variables:

```env
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
OTCHARTS_API_KEY=
```

Optional settings are `NEWS_CALENDAR_URL`, `DATABASE_PATH`, `TRADE_AMOUNT` (default `$1`), and `TIMEZONE` (default `Africa/Harare`). Keep the OTCharts and Telegram tokens private. If any token has been exposed, revoke it and issue a replacement.

## Install and start

From the project directory on your server:

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Edit .env and enter your three required values.
python qxbot.py
```

For BotifyHost, upload `qxbot.py`, `requirements.txt`, and your `.env`. If BotifyHost always starts a file named `bot.py`, upload `qxbot.py` under that filename. The script checks for its Python libraries and installs missing ones from `requirements.txt` on startup, so the first launch needs internet access and permission for pip installs. If the host blocks package installation, use its app settings to select/install the listed requirements.

The bot stores selected pairs, manual payouts, signal outcomes, and pause state in SQLite. Set `DATABASE_PATH` to a persistent local path if you want to choose it explicitly.

## Telegram commands

- `/pairs` — show currently open supported OTC pairs in the provider's Quotex book.
- `/pairs refresh` — refresh the list; this may use one API request.
- `/select 1 2 3` — choose up to five pairs from the displayed list. You may also pass symbols, for example `/select EURUSD_otc GBPJPY_otc`.
- `/payout EURUSD_otc 85` — record the pair's current payout for 15 minutes.
- `/payouts` — see payouts configured for selected pairs and their expiry.
- `/usage` — view OTCharts plan and remaining API calls (quota/status lookup does not use a candle call).
- `/scan` — manually scan selected pairs with a valid payout; only the highest-ADX 4/4 setup is sent.
- `/stop` or **Stop signals** — stop searching and posting.
- `/resume` or **Resume signals** — allow scans again.
- `/status` — check pause/risk-limit state.

Signal messages keep their **Next** button for reporting results. One-gale, daily signal/win/loss, and cooldown rules remain in force. Signal outcomes are user-reported; the bot cannot know whether a trade was placed or settled. Binary options are high risk; signals are not a guarantee of results.

## Tests

```sh
python -m unittest discover -s tests
```
