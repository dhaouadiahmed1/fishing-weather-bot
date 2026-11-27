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
    "&forecast_days=6"
    f"&timezone={TIMEZONE}"
)
MARINE_URL = (
    "https://marine-api.open-meteo.com/v1/marine"
    f"?latitude={LAT}&longitude={LON}"
    "&hourly=wave_height,sea_surface_temperature"
    "&forecast_days=6"
    f"&timezone={TIMEZONE}"
)


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "fishing-weather-bot/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def compass(deg: float) -> str:
    dirs = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    return dirs[int((deg + 22.5) % 360 // 45)]


def morning_avg(times, values, day_str):
    """Morning (05:00-12:00) average of one hourly series for one day."""
    idx = [i for i, t in enumerate(times)
           if t[:10] == day_str and 5 <= int(t[11:13]) <= 12]
    vals = [values[i] for i in idx if values[i] is not None]
    return sum(vals) / len(vals) if vals else None


def short_verdict(avg_wind, avg_wave):
    """One-line verdict for a morning window — same thresholds as
    reply.py's verdict()."""
    if avg_wind is None or avg_wave is None:
        return "❓ No data"
    if avg_wind < 20 and avg_wave < 0.8:
        return "✅ Good"
    if avg_wind < 35 and avg_wave < 1.5:
        return "⚠️ Caution"
    return "🛑 Stay home"


def is_good_morning(avg_wind, avg_wave):
    """True when a morning window meets the Good thresholds."""
    return (avg_wind is not None and avg_wave is not None
            and avg_wind < 20 and avg_wave < 0.8)


LONG_VERDICT = {
    "✅ Good": "✅ Good to go",
    "⚠️ Caution": "⚠️ Caution — wind / waves picking up",
    "🛑 Stay home": "🛑 Stay home — too windy / rough",
    "❓ No data": "❓ No data",
}


def build_message() -> str:
    forecast = fetch_json(FORECAST_URL)
    marine = fetch_json(MARINE_URL)

    hours = forecast["hourly"]["time"]
    temp = forecast["hourly"]["temperature_2m"]
    wind = forecast["hourly"]["wind_speed_10m"]
    gust = forecast["hourly"]["wind_gusts_10m"]
    wdir = forecast["hourly"]["wind_direction_10m"]
    m_hours = marine["hourly"]["time"]
    wave = marine["hourly"]["wave_height"]
    sea = marine["hourly"]["sea_surface_temperature"]

    today = date.fromisoformat(hours[0][:10])
    today_str = hours[0][:10]
    day = today.strftime("%A %d %B %Y")

    # Morning hours 05:00-12:00 for the fishing window (today only).
    morning = [i for i, t in enumerate(hours)
               if t[:10] == today_str and 5 <= int(t[11:13]) <= 12]

    avg_wind = morning_avg(hours, wind, today_str)
    max_gust = max(gust[i] for i in morning if gust[i] is not None)
    avg_wave = morning_avg(m_hours, wave, today_str)
    avg_sea = morning_avg(m_hours, sea, today_str)
    today_temp = [temp[i] for i, t in enumerate(hours)
                  if t[:10] == today_str and temp[i] is not None]
    min_temp = min(today_temp)
    max_temp = max(today_temp)

    # Best 3 morning hours: lowest wind, then lowest waves.
    ranked = sorted(morning, key=lambda i: (wind[i] or 999, wave[i] or 999))
    best = sorted(ranked[:3])
    best_str = ", ".join(f"{hours[i][11:16]}" for i in best)

    # Verdict from morning wind + waves.
    verdict = LONG_VERDICT[short_verdict(avg_wind, avg_wave)]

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

    # Coming up: the next 5 days' morning windows, same thresholds.
    all_days = sorted({t[:10] for t in hours})
    lines += ["", "📅 Coming up"]
    any_good = False
    for day_str in all_days[1:6]:
        w = morning_avg(hours, wind, day_str)
        v = morning_avg(m_hours, wave, day_str)
        day_verdict = short_verdict(w, v)
        if day_verdict == "✅ Good":
            any_good = True
        label = date.fromisoformat(day_str).strftime("%a %d %b")
        lines.append(f"{label}: {day_verdict}")
    if not any_good:
        lines.append("No good morning in the next 5 days — check back tomorrow.")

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
