# Quotex OTC 5-minute Telegram signal bot

The bot fetches recent Quotex OTC 5-minute candles from OTCharts on demand. It never uses a Quotex SSID, creates live streams, or places trades. OTCharts is independent of Quotex and is not an official broker API.

The strategy checks EUR/USD OTC, GBP/USD OTC, USD/JPY OTC, EUR/JPY OTC, and AUD/USD OTC. It requires the pair to be listed and open in the provider's Quotex book, a manually confirmed payout of at least 80%, ADX above 25, all four signal checks, fresh closed 5-minute candles, and no USD news blackout. Because the free OTCharts tier does not include payouts, you enter each pair's current payout manually in Telegram; the entry expires after 15 minutes.

## Free-tier API usage

One `/scan` uses at most one candle request per eligible pair (up to five); the bot first checks the provider's remaining quota and does not fetch candles if fewer requests remain than needed. The first scan also uses one request to discover which symbols the selected provider book exposes. Scans are limited to once every five minutes to match the candle interval and avoid spending calls on unchanged candles. A 200-request allowance is therefore at most 40 full five-pair scans, less the initial symbol lookup and any failed requests. Set payouts only for pairs you want checked. `/status` and `/payouts` do not fetch candles.

Use the OTCharts `quotex` venue with symbols such as `EURUSD_otc` (not the generic `otc` venue). The bot intentionally uses `tf=300` for five-minute candles. It evaluates recent candle history—not live streaming—and skips a pair if the selected book doesn't list it or its history is missing or stale. In particular, the free tier may not include every pair from the bot's whitelist.

## Run locally on Android (Termux)

Install Termux from a trusted source, then run:

```sh
pkg update
pkg install python git
git clone https://github.com/lancool/Quotex-Signal-Bot-.git
cd Quotex-Signal-Bot-
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` with your Telegram bot token, numeric Telegram chat ID, and OTCharts API key. Keep it private; `.env` is ignored by git. Start the bot:

```sh
python -m qxsignal
```

To keep it running while Termux is in the background, Android may need battery optimization disabled for Termux. The bot stores signal, payout, and pause state in `signals.sqlite3` in the project directory.

## Telegram commands

- `/start` — show the persistent **Stop signals** and **Resume signals** buttons.
- `/stop` or **Stop signals** — stop scanning and signal posting.
- `/resume` or **Resume signals** — allow scans again.
- `/payout EURUSD_otc 85` — record the current pair payout (valid for 15 minutes).
- `/payouts` — see which payouts are set and still valid.
- `/scan` — manually scan the pairs with valid payouts. A scan checks eligible pairs one at a time and sends only the highest-ADX 4/4 signal.
- `/status` — check pause/risk-limit state.

Signal messages keep their **Next** button for reporting results. The existing one-gale, daily signal/win/loss, and cooldown rules remain in force. Signal outcomes are user-reported; the bot cannot know whether a trade was placed or settled. Binary options are high risk; signals are not a guarantee of results.

## Tests

```sh
python -m unittest discover -s tests
```
