# Fishing Weather Bot 🎣

A Telegram bot that messages you every morning at **06:30 (Tunis time)** with
today's fishing weather for **Ras Jebel, Bizerte** — air temperature, wind,
waves, sea temperature, the best morning fishing hours and a simple
go / caution / stay-home verdict.

Data comes from the free [Open-Meteo](https://open-meteo.com/) APIs
(forecast + marine). No API key needed.

## How it works

GitHub Actions runs `bot.py` once a day (cron `30 5 * * *` = 05:30 UTC =
06:30 Tunis, UTC+1 all year) and sends the message through the Telegram
Bot API. A second workflow runs `reply.py` every 10 minutes: it polls
Telegram for new messages, so there is no always-on server — replies
arrive within about 10 minutes of sending a location.

## On-demand 3-day forecast

Send the bot a location pin 📍 in Telegram, a Google Maps link
shared from the Google Maps app (long link or `maps.app.goo.gl`
short link — place links like Chat Mami are resolved by name),
or coordinates as text like `37.247649, 10.069712`, and it replies
with the 3-day forecast for that place: air min–max, wind + gusts,
waves, sea temperature, rain chance, and a Good / Caution / Stay home
verdict per day.
`/start` or `/help` gets a short help text. Other messages are
ignored. The daily 06:30 Ras Jebel message is unchanged.

To turn this on, add the workflow file `.github/workflows/reply.yml`
on the GitHub website (same as `daily.yml` — the GitHub App cannot
write workflow files). It needs only the `TELEGRAM_BOT_TOKEN`
secret, already added for the daily message.

## Setup (do it yourself — the token is never sent in chat)

### 1. Create the bot in Telegram

1. Open Telegram and talk to **@BotFather**.
2. Send `/newbot`, give it a name (e.g. `Ras Jebel Fishing Weather`)
   and a username (e.g. `rasjebel_fishing_bot`).
3. BotFather gives you a token. **Keep it secret — never send it in a chat.**

### 2. Start the bot and get your chat id

1. Open your new bot in Telegram and press **Start** (or send `/start`).
2. In a browser, open:
   `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates`
   (replace `<YOUR_TOKEN>` with the token from step 1).
3. Find `"chat":{"id": 123456789 ...}` in the result — that number is your
   `TELEGRAM_CHAT_ID`.

### 3. Create the GitHub repo

Create an empty public repo named **`fishing-weather-bot`** on
[github.com/dhaouadiahmed1](https://github.com/dhaouadiahmed1)
and push this project to it:

```bash
git init
git add .
git commit -m "Fishing weather bot v1.0"
git branch -M main
git remote add origin https://github.com/dhaouadiahmed1/fishing-weather-bot.git
git push -u origin main
```

### 4. Add the two secrets

In the repo on GitHub, go to **Settings → Secrets and variables →
Actions → New repository secret** and add:

| Secret name          | Value                        |
| -------------------- | ---------------------------- |
| `TELEGRAM_BOT_TOKEN` | the token from BotFather     |
| `TELEGRAM_CHAT_ID`   | your chat id from step 2     |

### 5. Test it

In the repo, go to **Actions → Daily fishing weather → Run workflow**.
You should get the message in Telegram within a minute. The first
automatic message arrives the next morning at 06:30.

## Test locally (no token needed)

```bash
python bot.py --dry-run
```

This prints today's message instead of sending it.

```bash
python reply.py --dry-run 37.247649 10.069712
```

This prints the 3-day forecast reply for those coordinates instead
of calling Telegram.
