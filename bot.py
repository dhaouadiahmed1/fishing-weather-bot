#!/usr/bin/env python3
"""Fishing weather bot for Ras Jebel, Bizerte, Tunisia.

Runs once a day via GitHub Actions and sends AHMED a Telegram message with
today's fishing weather: air temp, wind, waves, sea temperature, the best
morning fishing hours and a simple go / caution / stay-home verdict.

Free Open-Meteo APIs, no key needed:
  - Forecast API  https://api.open-meteo.com/v1/forecast
  - Marine API    https://marine-api.open-meteo.com/v1/marine

Usage:
  python bot.py --dry-run    Print the message instead of sending it.
  python bot.py              Send it via the Telegram Bot API.

Env vars (only needed for a real send, never hardcode them):
  TELEGRAM_BOT_TOKEN  token from @BotFather
  TELEGRAM_CHAT_ID    AHMED's Telegram chat id
"""

import json
import os
import sys
import urllib.request
from datetime import date

LAT = 37.247649
LON = 10.069712
PLACE = "Ras Jebel, Bizerte"
TIMEZONE = "Africa/Tunis"

FORECAST_URL = (
    "https://api.open-meteo.com/v1/forecast"
    f"?latitude={LAT}&longitude={LON}"
    "&hourly=temperature_2m,wind_speed_10m,wind_gusts_10m,wind_direction_10m"
    "&forecast_days=1"
    f"&timezone={TIMEZONE}"
)
MARINE_URL = (
    "https://marine-api.open-meteo.com/v1/marine"
    f"?latitude={LAT}&longitude={LON}"
    "&hourly=wave_height,sea_surface_temperature"
    "&forecast_days=1"
    f"&timezone={TIMEZONE}"
)


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "fishing-weather-bot/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def compass(deg: float) -> str:
    dirs = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    return dirs[int((deg + 22.5) % 360 // 45)]


def build_message() -> str:
    forecast = fetch_json(FORECAST_URL)
    marine = fetch_json(MARINE_URL)

    hours = forecast["hourly"]["time"]
    temp = forecast["hourly"]["temperature_2m"]
    wind = forecast["hourly"]["wind_speed_10m"]
    gust = forecast["hourly"]["wind_gusts_10m"]
    wdir = forecast["hourly"]["wind_direction_10m"]
    wave = marine["hourly"]["wave_height"]
    sea = marine["hourly"]["sea_surface_temperature"]

    today = date.fromisoformat(hours[0][:10])
    day = today.strftime("%A %d %B %Y")

    # Morning hours 05:00-12:00 for the fishing window.
    morning = [i for i, t in enumerate(hours) if 5 <= int(t[11:13]) <= 12]

    def morning_avg(values):
        vals = [v for v in (values[i] for i in morning) if v is not None]
        return sum(vals) / len(vals) if vals else None

    avg_wind = morning_avg(wind)
    max_gust = max(gust[i] for i in morning if gust[i] is not None)
    avg_wave = morning_avg(wave)
    avg_sea = morning_avg(sea)
    min_temp = min(v for v in temp if v is not None)
    max_temp = max(v for v in temp if v is not None)

    # Best 3 morning hours: lowest wind, then lowest waves.
    ranked = sorted(morning, key=lambda i: (wind[i] or 999, wave[i] or 999))
    best = sorted(ranked[:3])
    best_str = ", ".join(f"{hours[i][11:16]}" for i in best)

    # Verdict from morning wind + waves.
    if avg_wind is not None and avg_wave is not None:
        if avg_wind < 20 and avg_wave < 0.8:
            verdict = "✅ Good to go"
        elif avg_wind < 35 and avg_wave < 1.5:
            verdict = "⚠️ Caution — wind / waves picking up"
        else:
            verdict = "🛑 Stay home — too windy / rough"
    else:
        verdict = "❓ No data"

    wind_dir = compass(wdir[morning[0]]) if morning else "?"

    lines = [
        f"🎣 Fishing weather — {PLACE}",
        f"📅 {day}",
        "",
        f"🌡️ Air: {min_temp:.0f}–{max_temp:.0f}°C",
        f"💨 Wind (morning): {avg_wind:.0f} km/h avg, gusts {max_gust:.0f} km/h, {wind_dir}",
        f"🌊 Waves (morning): {avg_wave:.1f} m",
        f"🌡️ Sea: {avg_sea:.0f}°C",
        f"🕐 Best hours: {best_str}",
        "",
        verdict,
    ]
    return "\n".join(lines)


def send_message(text: str) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        sys.exit("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID env var.")
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.dumps({"chat_id": chat_id, "text": text}).encode("utf-8")
    req = urllib.request.Request(
        url, data=payload, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        result = json.loads(resp.read().decode("utf-8"))
    if not result.get("ok"):
        sys.exit(f"Telegram send failed: {result}")


def main() -> None:
    dry_run = "--dry-run" in sys.argv
    message = build_message()
    if dry_run:
        print(message)
    else:
        send_message(message)
        print("Sent to Telegram.")


if __name__ == "__main__":
    main()
