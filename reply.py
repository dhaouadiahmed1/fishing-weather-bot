#!/usr/bin/env python3
"""On-demand 3-day forecast replies for the fishing weather bot.

There is no always-on server: GitHub Actions runs this script every
10 minutes and it polls Telegram getUpdates for new messages.

- A message with a Telegram location pin, a Google Maps link
  (long link or maps.app.goo.gl short link, shared from the
  Google Maps app), or text with decimal coordinates like
  "37.247649, 10.069712" or "37.24 10.06", gets a
  3-day forecast reply for that place.
- /start or /help gets a short help text.
- Any other text is ignored (no reply) to avoid spam.
- Only messages sent within the last 10 minutes are answered, so
  repeated poll runs do not re-reply to old messages.

Free Open-Meteo APIs, no key needed:
  - Forecast API  https://api.open-meteo.com/v1/forecast
  - Marine API    https://marine-api.open-meteo.com/v1/marine

Usage:
  python reply.py --dry-run <lat> <lon>
      Print the 3-day forecast message for the coordinates instead
      of calling Telegram.
  python reply.py
      Poll Telegram and reply to new location / coordinate messages.

Env vars (only needed for a real run, never hardcode them):
  TELEGRAM_BOT_TOKEN  token from @BotFather
"""

import json
import os
import re
import sys
import time
import urllib.request
from urllib.parse import quote, unquote_plus
from datetime import date

# Messages older than this (seconds) are ignored.
FRESH_SECONDS = 10 * 60

COORD_RE = re.compile(
    r"^\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)\s*$"
)

HELP_TEXT = (
    "🎣 Fishing weather bot\n\n"
    "Send me a location pin 📍, a Google Maps link, or coordinates "
    "like \"37.247649, 10.069712\" and I'll reply with the 3-day "
    "forecast for that place (wind, waves, sea temp, rain).\n\n"
    "I also send you the Ras Jebel weather every morning "
    "at 06:30 automatically."
)


FALLBACK_TEXT = (
    "I couldn't find that place on the map 🗺️\n\n"
    "Send me the coordinates instead, like "
    "\"37.247649, 10.069712\", or a location pin 📍 and I'll "
    "reply with the 3-day forecast."
)


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(
        url, headers={"User-Agent": "fishing-weather-bot/1.0"}
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def post_json(url: str, payload: dict) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def parse_coordinates(text: str):
    """Return (lat, lon) if text is decimal coordinates, else None."""
    if not text:
        return None
    m = COORD_RE.match(text)
    if not m:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return lat, lon


URL_RE = re.compile(r"https?://\S+")

# Coordinate patterns found inside Google Maps URLs:
#   ?q=lat,lon  @lat,lon  !3dlat!4dlon  ?ll= / ?center= / ?sll= lat,lon
COORD_IN_URL_RES = [
    re.compile(r"[?&]q=(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)"),
    re.compile(r"@(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)"),
    re.compile(r"!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)"),
    re.compile(r"[?&](?:ll|center|sll)=(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)"),
]


def coords_from_url(url: str):
    """Return (lat, lon) found in a Google Maps URL, else None."""
    for pattern in COORD_IN_URL_RES:
        m = pattern.search(url)
        if m:
            lat, lon = float(m.group(1)), float(m.group(2))
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                return lat, lon
    return None


def resolve_short_link(url: str) -> str:
    """Follow redirects of a maps.app.goo.gl short link, return final URL."""
    req = urllib.request.Request(
        url, headers={"User-Agent": "fishing-weather-bot/1.0"}, method="GET"
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.geturl()


def place_name_from_url(url: str):
    """Return the place name from a /place/<name>/ Google Maps URL."""
    m = re.search(r"/place/([^/]+)/", url)
    if not m:
        return None
    name = unquote_plus(m.group(1)).strip()
    return name or None


def geocode_place(name: str):
    """Geocode a place name with Photon (OpenStreetMap), Tunisia first.

    Returns (lat, lon) or None. Tries the name as-is, then with
    " Tunisia" appended. Prefers results inside Tunisia's bounding box.
    """
    for query in (name, f"{name} Tunisia"):
        url = (
            "https://photon.komoot.io/api/?q="
            + quote(query) + "&limit=5"
        )
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "fishing-weather-bot/1.0"}
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception:
            continue
        for feature in data.get("features", []):
            lon, lat = feature["geometry"]["coordinates"]
            if 30 <= lat <= 38 and 7 <= lon <= 12:  # Tunisia
                return lat, lon
        for feature in data.get("features", []):
            lon, lat = feature["geometry"]["coordinates"]
            return lat, lon
    return None


def extract_coordinates(text: str):
    """Return (lat, lon) from plain coordinates or a Google Maps link.

    Handles text shared from the Google Maps app, e.g. a place name
    followed by a maps.app.goo.gl short link or a google.com/maps link.
    Place links without coordinates in the URL are resolved by
    geocoding the place name.
    """
    coords = parse_coordinates(text)
    if coords:
        return coords
    for url in URL_RE.findall(text or ""):
        url = url.rstrip(").,")
        try:
            if "maps.app.goo.gl" in url:
                url = resolve_short_link(url)
            coords = coords_from_url(url)
            if not coords:
                name = place_name_from_url(url)
                if name:
                    coords = geocode_place(name)
        except Exception:
            continue
        if coords:
            return coords
    return None


def verdict(avg_wind, avg_wave) -> str:
    """Same thresholds as bot.py (daily Ras Jebel message)."""
    if avg_wind is None or avg_wave is None:
        return "❓ No data"
    if avg_wind < 20 and avg_wave < 0.8:
        return "✅ Good"
    if avg_wind < 35 and avg_wave < 1.5:
        return "⚠️ Caution"
    return "🛑 Stay home"


def build_forecast(lat: float, lon: float) -> str:
    forecast = fetch_json(
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat}&longitude={lon}"
        "&hourly=temperature_2m,wind_speed_10m,wind_gusts_10m"
        "&daily=temperature_2m_max,temperature_2m_min,"
        "precipitation_probability_max"
        "&forecast_days=3&timezone=auto"
    )
    marine = fetch_json(
        "https://marine-api.open-meteo.com/v1/marine"
        f"?latitude={lat}&longitude={lon}"
        "&hourly=wave_height,sea_surface_temperature"
        "&forecast_days=3&timezone=auto"
    )

    hours = forecast["hourly"]["time"]
    wind = forecast["hourly"]["wind_speed_10m"]
    gust = forecast["hourly"]["wind_gusts_10m"]
    wave = marine["hourly"]["wave_height"]
    sea = marine["hourly"]["sea_surface_temperature"]
    days = forecast["daily"]["time"]
    t_max = forecast["daily"]["temperature_2m_max"]
    t_min = forecast["daily"]["temperature_2m_min"]
    rain = forecast["daily"]["precipitation_probability_max"]

    def day_avg(values, day_str):
        vals = [
            v
            for t, v in zip(hours, values)
            if t.startswith(day_str) and v is not None
        ]
        return sum(vals) / len(vals) if vals else None

    def day_max(values, day_str):
        vals = [
            v
            for t, v in zip(hours, values)
            if t.startswith(day_str) and v is not None
        ]
        return max(vals) if vals else None

    lines = [
        "🎣 3-day forecast",
        f"📍 {lat:.4f}, {lon:.4f}",
    ]
    for i, day_str in enumerate(days):
        day = date.fromisoformat(day_str).strftime("%A %d %B")
        avg_wind = day_avg(wind, day_str)
        max_gust = day_max(gust, day_str)
        avg_wave = day_avg(wave, day_str)
        avg_sea = day_avg(sea, day_str)
        rain_pct = rain[i] if i < len(rain) else None
        lines += [
            "",
            f"📅 {day}",
            f"🌡️ Air: {t_min[i]:.0f}–{t_max[i]:.0f}°C",
            f"💨 Wind: {avg_wind:.0f} km/h avg, gusts {max_gust:.0f} km/h",
            f"🌊 Waves: {avg_wave:.1f} m",
            f"🌡️ Sea: {avg_sea:.0f}°C",
            f"🌧️ Rain chance: {rain_pct:.0f}%"
            if rain_pct is not None
            else "🌧️ Rain chance: n/a",
            verdict(avg_wind, avg_wave),
        ]
    return "\n".join(lines)


def get_updates(token: str) -> list:
    url = f"https://api.telegram.org/bot{token}/getUpdates"
    result = fetch_json(url)
    if not result.get("ok"):
        sys.exit(f"Telegram getUpdates failed: {result}")
    return result.get("result", [])


def send_reply(token: str, chat_id, message_id: int, text: str) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    result = post_json(
        url,
        {
            "chat_id": chat_id,
            "text": text,
            "reply_to_message_id": message_id,
        },
    )
    if not result.get("ok"):
        sys.exit(f"Telegram send failed: {result}")


def main() -> None:
    args = [a for a in sys.argv[1:] if a != "--dry-run"]
    if "--dry-run" in sys.argv:
        if len(args) != 2:
            sys.exit("Usage: python reply.py --dry-run <latitude> <longitude>")
        try:
            lat, lon = float(args[0]), float(args[1])
        except ValueError:
            sys.exit("Latitude and longitude must be numbers.")
        print(build_forecast(lat, lon))
        return

    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        sys.exit("Missing TELEGRAM_BOT_TOKEN env var.")

    now = time.time()
    for update in get_updates(token):
        message = update.get("message")
        if not message:
            continue
        # Only fresh messages: repeated polls must not re-reply.
        if now - message.get("date", 0) > FRESH_SECONDS:
            continue
        chat_id = message["chat"]["id"]
        message_id = message["message_id"]
        text = (message.get("text") or "").strip()

        location = message.get("location")
        if location:
            lat, lon = location["latitude"], location["longitude"]
            reply = build_forecast(lat, lon)
        elif text:
            command = text.split("@")[0].split()[0].lower()
            if command in ("/start", "/help"):
                reply = HELP_TEXT
            else:
                coords = extract_coordinates(text)
                if coords is None:
                    if ("maps.app.goo.gl" in text
                            or "google.com/maps" in text
                            or "maps.google." in text):
                        reply = FALLBACK_TEXT
                    else:
                        continue  # ignore other text, no reply
                else:
                    reply = build_forecast(*coords)
        else:
            continue

        try:
            send_reply(token, chat_id, message_id, reply)
            print(f"Replied to message {message_id} in chat {chat_id}.")
        except SystemExit:
            raise
        except Exception as exc:  # keep polling the rest
            print(f"Failed to reply to message {message_id}: {exc}",
                  file=sys.stderr)


if __name__ == "__main__":
    main()
