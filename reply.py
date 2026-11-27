#!/usr/bin/env python3
"""On-demand 3-day forecast replies for the fishing weather bot.

There is no always-on server: GitHub Actions runs this script every
5 minutes and it polls Telegram getUpdates for new messages.

- A message with a Telegram location pin, a Google Maps link
  (long link or maps.app.goo.gl short link, shared from the
  Google Maps app), text with decimal coordinates like
  "37.247649, 10.069712" or "37.24 10.06", or a plus code
  like "63QQ+WJ8" (short codes are recovered against the place
  named in the message, else Ras Jebel), gets a 3-day forecast
  reply for that place.
- /now (optionally followed by a place) and Telegram live
  locations get a short "right now" reply instead of the
  3-day forecast. A normal location pin keeps getting the
  3-day forecast.
- /start or /help gets a short help text.
- Any other text is ignored (no reply) to avoid spam.
- Only messages sent within the last 30 minutes are answered
  (GitHub's cron can fire late). Answered message IDs are
  remembered in seen.json, so repeated polls never re-reply
  to the same message.
- poll.py (the always-on VPS runner, see README) dispatches each
  incoming message through handle_message() instead of this
  polling loop, so replies arrive in seconds.

Free Open-Meteo APIs, no key needed:
  - Forecast API  https://api.open-meteo.com/v1/forecast
  - Marine API    https://marine-api.open-meteo.com/v1/marine

Usage:
  python reply.py --dry-run <lat> <lon>
      Print the 3-day forecast message for the coordinates instead
      of calling Telegram.
  python reply.py --dry-run-now [lat lon]
      Print the right-now message (default Ras Jebel).
  python reply.py
      Poll Telegram and reply to new location / coordinate messages.

Env vars (only needed for a real run, never hardcode them):
  TELEGRAM_BOT_TOKEN  token from @BotFather
"""

import json
import math
import os
import re
import sys
import time
import urllib.request
from urllib.parse import quote, unquote_plus, urlencode
from datetime import date

# Messages older than this (seconds) are ignored. GitHub's 5-minute
# cron can fire late, so the window is generous; answered message IDs
# are remembered in seen.json (see load_seen/save_seen) so repeated
# polls never re-reply to the same message.
FRESH_SECONDS = 30 * 60

SEEN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "seen.json")
MAX_SEEN = 500


def load_seen():
    """Message IDs already answered, from seen.json (empty if missing)."""
    try:
        with open(SEEN_FILE, encoding="utf-8") as fh:
            ids = json.load(fh)
        return {int(x) for x in ids}
    except Exception:
        return set()


def save_seen(seen):
    """Persist answered message IDs, keeping only the newest ones."""
    try:
        ids = sorted(seen)[-MAX_SEEN:]
        with open(SEEN_FILE, "w", encoding="utf-8") as fh:
            json.dump(ids, fh)
    except Exception as exc:
        print(f"Could not save {SEEN_FILE}: {exc}", file=sys.stderr)

COORD_RE = re.compile(
    r"^\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)\s*$"
)

HELP_TEXT = (
    "🎣 Fishing weather bot\n\n"
    "Send me a location pin 📍, a live location, a Google Maps link,\n"
    "a plus code like \"63QQ+WJ8\", or coordinates like\n"
    "\"37.247649, 10.069712\" and I'll reply with the 3-day\n"
    "forecast for that place (wind, waves, sea temp, rain).\n\n"
    "Send /now for the weather right now at Ras Jebel, or\n"
    "/now <place> for right now somewhere else — a live\n"
    "location also gets a right-now reply.\n\n"
    "I also send you the Ras Jebel weather every morning\n"
    "at 06:30 automatically."
)


FALLBACK_TEXT = (
    "I couldn't find that place on the map 🗺️\n\n"
    "Send me the coordinates instead, like "
    "\"37.247649, 10.069712\", or a location pin 📍 and I'll "
    "reply with the 3-day forecast."
)


# --- Open Location Codes (plus codes) ---
# Vendored decode/recover logic from Google's openlocationcode
# reference library (Apache License 2.0),
# https://github.com/google/open-location-code
# Only what is needed to decode full codes and recover short codes
# against a reference location is included.
SEPARATOR_ = '+'

# The number of characters to place before the separator.
SEPARATOR_POSITION_ = 8

# The character used to pad codes.
PADDING_CHARACTER_ = '0'

# The character set used to encode the values.
CODE_ALPHABET_ = '23456789CFGHJMPQRVWX'

# The base to use to convert numbers to/from.
ENCODING_BASE_ = len(CODE_ALPHABET_)

# The maximum value for latitude in degrees.
LATITUDE_MAX_ = 90

# The maximum value for longitude in degrees.
LONGITUDE_MAX_ = 180

# The max number of digits to process in a plus code.
MAX_DIGIT_COUNT_ = 15

# Maximum code length using lat/lng pair encoding. The area of such a
# code is approximately 13x13 meters (at the equator), and should be suitable
# for identifying buildings. This excludes prefix and separator characters.
PAIR_CODE_LENGTH_ = 10

# First place value of the pairs (if the last pair value is 1).
PAIR_FIRST_PLACE_VALUE_ = ENCODING_BASE_**(PAIR_CODE_LENGTH_ / 2 - 1)

# Inverse of the precision of the pair section of the code.
PAIR_PRECISION_ = ENCODING_BASE_**3

# The resolution values in degrees for each position in the lat/lng pair
# encoding. These give the place value of each position, and therefore the
# dimensions of the resulting area.
PAIR_RESOLUTIONS_ = [20.0, 1.0, .05, .0025, .000125]

# Number of digits in the grid precision part of the code.
GRID_CODE_LENGTH_ = MAX_DIGIT_COUNT_ - PAIR_CODE_LENGTH_

# Number of columns in the grid refinement method.
GRID_COLUMNS_ = 4

# Number of rows in the grid refinement method.
GRID_ROWS_ = 5

# First place value of the latitude grid (if the last place is 1).
GRID_LAT_FIRST_PLACE_VALUE_ = GRID_ROWS_**(GRID_CODE_LENGTH_ - 1)

# First place value of the longitude grid (if the last place is 1).
GRID_LNG_FIRST_PLACE_VALUE_ = GRID_COLUMNS_**(GRID_CODE_LENGTH_ - 1)

# Multiply latitude by this much to make it a multiple of the finest
# precision.
FINAL_LAT_PRECISION_ = PAIR_PRECISION_ * GRID_ROWS_**(MAX_DIGIT_COUNT_ -
                                                      PAIR_CODE_LENGTH_)

# Multiply longitude by this much to make it a multiple of the finest
# precision.
FINAL_LNG_PRECISION_ = PAIR_PRECISION_ * GRID_COLUMNS_**(MAX_DIGIT_COUNT_ -
                                                         PAIR_CODE_LENGTH_)

# Minimum length of a code that can be shortened.
MIN_TRIMMABLE_CODE_LEN_ = 6

GRID_SIZE_DEGREES_ = 0.000125
"""
Determines if a code is valid.
To be valid, all characters must be from the Open Location Code character
set with at most one separator. The separator can be in any even-numbered
position up to the eighth digit.
"""


def isValid(code):
    # The separator is required.
    sep = code.find(SEPARATOR_)
    if code.count(SEPARATOR_) > 1:
        return False
    # Is it the only character?
    if len(code) == 1:
        return False
    # Is it in an illegal position?
    if sep == -1 or sep > SEPARATOR_POSITION_ or sep % 2 == 1:
        return False
    # We can have an even number of padding characters before the separator,
    # but then it must be the final character.
    pad = code.find(PADDING_CHARACTER_)
    if pad != -1:
        # Short codes cannot have padding
        if sep < SEPARATOR_POSITION_:
            return False
        # Not allowed to start with them!
        if pad == 0:
            return False

        # There can only be one group and it must have even length.
        rpad = code.rfind(PADDING_CHARACTER_) + 1
        pads = code[pad:rpad]
        if len(pads) % 2 == 1 or pads.count(PADDING_CHARACTER_) != len(pads):
            return False
        # If the code is long enough to end with a separator, make sure it does.
        if not code.endswith(SEPARATOR_):
            return False
    # If there are characters after the separator, make sure there isn't just
    # one of them (not legal).
    if len(code) - sep - 1 == 1:
        return False
    # Check the code contains only valid characters.
    sepPad = SEPARATOR_ + PADDING_CHARACTER_
    for ch in code:
        if ch.upper() not in CODE_ALPHABET_ and ch not in sepPad:
            return False
    return True


"""
Determines if a code is a valid short code.
A short Open Location Code is a sequence created by removing four or more
digits from an Open Location Code. It must include a separator
character.
"""


def isShort(code):
    # Check it's valid.
    if not isValid(code):
        return False
    # If there are less characters than expected before the SEPARATOR.
    sep = code.find(SEPARATOR_)
    if sep >= 0 and sep < SEPARATOR_POSITION_:
        return True
    return False


"""
 Determines if a code is a valid full Open Location Code.
 Not all possible combinations of Open Location Code characters decode to
 valid latitude and longitude values. This checks that a code is valid
 and also that the latitude and longitude values are legal. If the prefix
 character is present, it must be the first character. If the separator
 character is present, it must be after four characters.
"""


def isFull(code):
    if not isValid(code):
        return False
    # If it's short, it's not full
    if isShort(code):
        return False
    # Work out what the first latitude character indicates for latitude.
    firstLatValue = CODE_ALPHABET_.find(code[0].upper()) * ENCODING_BASE_
    if firstLatValue >= LATITUDE_MAX_ * 2:
        # The code would decode to a latitude of >= 90 degrees.
        return False
    if len(code) > 1:
        # Work out what the first longitude character indicates for longitude.
        firstLngValue = CODE_ALPHABET_.find(code[1].upper()) * ENCODING_BASE_
    if firstLngValue >= LONGITUDE_MAX_ * 2:
        # The code would decode to a longitude of >= 180 degrees.
        return False
    return True


"""
 Encode a location into an Open Location Code.
 Produces a code of the specified length, or the default length if no length
 is provided.
 The length determines the accuracy of the code. The default length is
 10 characters, returning a code of approximately 13.5x13.5 meters. Longer
 codes represent smaller areas, but lengths > 14 are sub-centimetre and so
 11 or 12 are probably the limit of useful codes.
 Args:
   latitude: A latitude in signed decimal degrees. Will be clipped to the
       range -90 to 90.
   longitude: A longitude in signed decimal degrees. Will be normalised to
       the range -180 to 180.
   codeLength: The number of significant digits in the output code, not
       including any separator characters.
"""


def encode(latitude, longitude, codeLength=PAIR_CODE_LENGTH_):
    if codeLength < 2 or (codeLength < PAIR_CODE_LENGTH_ and
                          codeLength % 2 == 1):
        raise ValueError('Invalid Open Location Code length - ' +
                         str(codeLength))
    codeLength = min(codeLength, MAX_DIGIT_COUNT_)
    # Ensure that latitude and longitude are valid.
    latitude = clipLatitude(latitude)
    longitude = normalizeLongitude(longitude)
    # Latitude 90 needs to be adjusted to be just less, so the returned code
    # can also be decoded.
    if latitude == 90:
        latitude = latitude - computeLatitudePrecision(codeLength)
    code = ''

    # Compute the code.
    # This approach converts each value to an integer after multiplying it by
    # the final precision. This allows us to use only integer operations, so
    # avoiding any accumulation of floating point representation errors.

    # Multiply values by their precision and convert to positive.
    # Force to integers so the division operations will have integer results.
    # Note: Python requires rounding before truncating to ensure precision!
    latVal = int(round((latitude + LATITUDE_MAX_) * FINAL_LAT_PRECISION_, 6))
    lngVal = int(round((longitude + LONGITUDE_MAX_) * FINAL_LNG_PRECISION_, 6))

    # Compute the grid part of the code if necessary.
    if codeLength > PAIR_CODE_LENGTH_:
        for i in range(0, MAX_DIGIT_COUNT_ - PAIR_CODE_LENGTH_):
            latDigit = latVal % GRID_ROWS_
            lngDigit = lngVal % GRID_COLUMNS_
            ndx = latDigit * GRID_COLUMNS_ + lngDigit
            code = CODE_ALPHABET_[ndx] + code
            latVal //= GRID_ROWS_
            lngVal //= GRID_COLUMNS_
    else:
        latVal //= pow(GRID_ROWS_, GRID_CODE_LENGTH_)
        lngVal //= pow(GRID_COLUMNS_, GRID_CODE_LENGTH_)
    # Compute the pair section of the code.
    for i in range(0, PAIR_CODE_LENGTH_ // 2):
        code = CODE_ALPHABET_[lngVal % ENCODING_BASE_] + code
        code = CODE_ALPHABET_[latVal % ENCODING_BASE_] + code
        latVal //= ENCODING_BASE_
        lngVal //= ENCODING_BASE_

    # Add the separator character.
    code = code[:SEPARATOR_POSITION_] + SEPARATOR_ + code[SEPARATOR_POSITION_:]

    # If we don't need to pad the code, return the requested section.
    if codeLength >= SEPARATOR_POSITION_:
        return code[0:codeLength + 1]

    # Pad and return the code.
    return code[0:codeLength] + ''.zfill(SEPARATOR_POSITION_ -
                                         codeLength) + SEPARATOR_


"""
 Decodes an Open Location Code into the location coordinates.
 Returns a CodeArea object that includes the coordinates of the bounding
 box - the lower left, center and upper right.
 Args:
   code: The Open Location Code to decode.
 Returns:
   A CodeArea object that provides the latitude and longitude of two of the
   corners of the area, the center, and the length of the original code.
"""


def decode(code):
    if not isFull(code):
        raise ValueError(
            'Passed Open Location Code is not a valid full code - ' + str(code))
    # Strip out separator character (we've already established the code is
    # valid so the maximum is one), and padding characters. Convert to upper
    # case and constrain to the maximum number of digits.
    code = re.sub('[+0]', '', code)
    code = code.upper()
    code = code[:MAX_DIGIT_COUNT_]
    # Initialise the values for each section. We work them out as integers and
    # convert them to floats at the end.
    normalLat = -LATITUDE_MAX_ * PAIR_PRECISION_
    normalLng = -LONGITUDE_MAX_ * PAIR_PRECISION_
    gridLat = 0
    gridLng = 0
    # How many digits do we have to process?
    digits = min(len(code), PAIR_CODE_LENGTH_)
    # Define the place value for the most significant pair.
    pv = PAIR_FIRST_PLACE_VALUE_
    # Decode the paired digits.
    for i in range(0, digits, 2):
        normalLat += CODE_ALPHABET_.find(code[i]) * pv
        normalLng += CODE_ALPHABET_.find(code[i + 1]) * pv
        if i < digits - 2:
            pv //= ENCODING_BASE_

    # Convert the place value to a float in degrees.
    latPrecision = float(pv) / PAIR_PRECISION_
    lngPrecision = float(pv) / PAIR_PRECISION_
    # Process any extra precision digits.
    if len(code) > PAIR_CODE_LENGTH_:
        # Initialise the place values for the grid.
        rowpv = GRID_LAT_FIRST_PLACE_VALUE_
        colpv = GRID_LNG_FIRST_PLACE_VALUE_
        # How many digits do we have to process?
        digits = min(len(code), MAX_DIGIT_COUNT_)
        for i in range(PAIR_CODE_LENGTH_, digits):
            digitVal = CODE_ALPHABET_.find(code[i])
            row = digitVal // GRID_COLUMNS_
            col = digitVal % GRID_COLUMNS_
            gridLat += row * rowpv
            gridLng += col * colpv
            if i < digits - 1:
                rowpv //= GRID_ROWS_
                colpv //= GRID_COLUMNS_

        # Adjust the precisions from the integer values to degrees.
        latPrecision = float(rowpv) / FINAL_LAT_PRECISION_
        lngPrecision = float(colpv) / FINAL_LNG_PRECISION_

    # Merge the values from the normal and extra precision parts of the code.
    lat = float(normalLat) / PAIR_PRECISION_ + float(
        gridLat) / FINAL_LAT_PRECISION_
    lng = float(normalLng) / PAIR_PRECISION_ + float(
        gridLng) / FINAL_LNG_PRECISION_
    # Multiple values by 1e14, round and then divide. This reduces errors due
    # to floating point precision.
    return CodeArea(round(lat, 14), round(lng,
                                          14), round(lat + latPrecision, 14),
                    round(lng + lngPrecision, 14),
                    min(len(code), MAX_DIGIT_COUNT_))


"""
 Recover the nearest matching code to a specified location.
 Given a short Open Location Code of between four and seven characters,
 this recovers the nearest matching full code to the specified location.
 The number of characters that will be prepended to the short code, depends
 on the length of the short code and whether it starts with the separator.
 If it starts with the separator, four characters will be prepended. If it
 does not, the characters that will be prepended to the short code, where S
 is the supplied short code and R are the computed characters, are as
 follows:
 SSSS    -> RRRR.RRSSSS
 SSSSS   -> RRRR.RRSSSSS
 SSSSSS  -> RRRR.SSSSSS
 SSSSSSS -> RRRR.SSSSSSS
 Note that short codes with an odd number of characters will have their
 last character decoded using the grid refinement algorithm.
 Args:
   code: A valid OLC character sequence.
   referenceLatitude: The latitude (in signed decimal degrees) to use to
       find the nearest matching full code.
   referenceLongitude: The longitude (in signed decimal degrees) to use
       to find the nearest matching full code.
 Returns:
   The nearest full Open Location Code to the reference location that matches
   the short code. If the passed code was not a valid short code, but was a
   valid full code, it is returned with proper capitalization but otherwise
   unchanged.
"""


def recoverNearest(code, referenceLatitude, referenceLongitude):
    # if code is a valid full code, return it properly capitalized
    if isFull(code):
        return code.upper()
    if not isShort(code):
        raise ValueError('Passed short code is not valid - ' + str(code))
    # Ensure that latitude and longitude are valid.
    referenceLatitude = clipLatitude(referenceLatitude)
    referenceLongitude = normalizeLongitude(referenceLongitude)
    # Clean up the passed code.
    code = code.upper()
    # Compute the number of digits we need to recover.
    paddingLength = SEPARATOR_POSITION_ - code.find(SEPARATOR_)
    # The resolution (height and width) of the padded area in degrees.
    resolution = pow(20, 2 - (paddingLength / 2))
    # Distance from the center to an edge (in degrees).
    halfResolution = resolution / 2.0
    # Use the reference location to pad the supplied short code and decode it.
    codeArea = decode(
        encode(referenceLatitude, referenceLongitude)[0:paddingLength] + code)
    # How many degrees latitude is the code from the reference? If it is more
    # than half the resolution, we need to move it north or south but keep it
    # within -90 to 90 degrees.
    if (referenceLatitude + halfResolution < codeArea.latitudeCenter and
            codeArea.latitudeCenter - resolution >= -LATITUDE_MAX_):
        # If the proposed code is more than half a cell north of the reference location,
        # it's too far, and the best match will be one cell south.
        codeArea.latitudeCenter -= resolution
    elif (referenceLatitude - halfResolution > codeArea.latitudeCenter and
          codeArea.latitudeCenter + resolution <= LATITUDE_MAX_):
        # If the proposed code is more than half a cell south of the reference location,
        # it's too far, and the best match will be one cell north.
        codeArea.latitudeCenter += resolution
    # Adjust longitude if necessary.
    if referenceLongitude + halfResolution < codeArea.longitudeCenter:
        codeArea.longitudeCenter -= resolution
    elif referenceLongitude - halfResolution > codeArea.longitudeCenter:
        codeArea.longitudeCenter += resolution
    return encode(codeArea.latitudeCenter, codeArea.longitudeCenter,
                  codeArea.codeLength)


"""
 Remove characters from the start of an OLC code.
 This uses a reference location to determine how many initial characters
 can be removed from the OLC code. The number of characters that can be
 removed depends on the distance between the code center and the reference
 location.
 The minimum number of characters that will be removed is four. If more than
 four characters can be removed, the additional characters will be replaced
 with the padding character. At most eight characters will be removed.
 The reference location must be within 50% of the maximum range. This ensures
 that the shortened code will be able to be recovered using slightly different
 locations.
 Args:
   code: A full, valid code to shorten.
   latitude: A latitude, in signed decimal degrees, to use as the reference
       point.
   longitude: A longitude, in signed decimal degrees, to use as the reference
       point.
 Returns:
   Either the original code, if the reference location was not close enough,
   or the .
"""


def shorten(code, latitude, longitude):
    if not isFull(code):
        raise ValueError('Passed code is not valid and full: ' + str(code))
    if code.find(PADDING_CHARACTER_) != -1:
        raise ValueError('Cannot shorten padded codes: ' + str(code))
    code = code.upper()
    codeArea = decode(code)
    if codeArea.codeLength < MIN_TRIMMABLE_CODE_LEN_:
        raise ValueError('Code length must be at least ' +
                         MIN_TRIMMABLE_CODE_LEN_)
    # Ensure that latitude and longitude are valid.
    latitude = clipLatitude(latitude)
    longitude = normalizeLongitude(longitude)
    # How close are the latitude and longitude to the code center.
    coderange = max(abs(codeArea.latitudeCenter - latitude),
                    abs(codeArea.longitudeCenter - longitude))
    for i in range(len(PAIR_RESOLUTIONS_) - 2, 0, -1):
        # Check if we're close enough to shorten. The range must be less than 1/2
        # the resolution to shorten at all, and we want to allow some safety, so
        # use 0.3 instead of 0.5 as a multiplier.
        if coderange < (PAIR_RESOLUTIONS_[i] * 0.3):
            # Trim it.
            return code[(i + 1) * 2:]
    return code


"""
 Clip a latitude into the range -90 to 90.
 Args:
   latitude: A latitude in signed decimal degrees.
"""


def clipLatitude(latitude):
    return min(90, max(-90, latitude))


"""
 Compute the latitude precision value for a given code length. Lengths <=
 10 have the same precision for latitude and longitude, but lengths > 10
 have different precisions due to the grid method having fewer columns than
 rows.
"""


def computeLatitudePrecision(codeLength):
    if codeLength <= 10:
        return pow(20, math.floor((codeLength / -2) + 2))
    return pow(20, -3) / pow(GRID_ROWS_, codeLength - 10)


"""
 Normalize a longitude into the range -180 to 180, not including 180.
 Args:
   longitude: A longitude in signed decimal degrees.
"""


def normalizeLongitude(longitude):
    while longitude < -180:
        longitude = longitude + 360
    while longitude >= 180:
        longitude = longitude - 360
    return longitude


"""
 Coordinates of a decoded Open Location Code.
 The coordinates include the latitude and longitude of the lower left and
 upper right corners and the center of the bounding box for the area the
 code represents.
 Attributes:
   latitude_lo: The latitude of the SW corner in degrees.
   longitude_lo: The longitude of the SW corner in degrees.
   latitude_hi: The latitude of the NE corner in degrees.
   longitude_hi: The longitude of the NE corner in degrees.
   latitude_center: The latitude of the center in degrees.
   longitude_center: The longitude of the center in degrees.
   code_length: The number of significant characters that were in the code.
       This excludes the separator.
"""


class CodeArea(object):

    def __init__(self, latitudeLo, longitudeLo, latitudeHi, longitudeHi,
                 codeLength):
        self.latitudeLo = latitudeLo
        self.longitudeLo = longitudeLo
        self.latitudeHi = latitudeHi
        self.longitudeHi = longitudeHi
        self.codeLength = codeLength
        self.latitudeCenter = min(latitudeLo + (latitudeHi - latitudeLo) / 2,
                                  LATITUDE_MAX_)
        self.longitudeCenter = min(
            longitudeLo + (longitudeHi - longitudeLo) / 2, LONGITUDE_MAX_)

    def __repr__(self):
        return str([
            self.latitudeLo, self.longitudeLo, self.latitudeHi,
            self.longitudeHi, self.latitudeCenter, self.longitudeCenter,
            self.codeLength
        ])

    def latlng(self):
        return [self.latitudeCenter, self.longitudeCenter]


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
    """Return (lat, lon) from plain coordinates, a Google Maps link,
    or a plus code in the text.

    Handles text shared from the Google Maps app, e.g. a place name
    followed by a maps.app.goo.gl short link or a google.com/maps link.
    Place links without coordinates in the URL are resolved by
    geocoding the place name. Plus codes like "63QQ+WJ8" are decoded
    (short codes recovered against the place named in the message,
    else Ras Jebel).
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
    for m in PLUS_CODE_RE.finditer(text or ""):
        coords = decode_plus_code(m.group(0), text)
        if coords:
            return coords
    return None


# Ras Jebel, Bizerte — the daily spot, and the reference for short
# plus codes when no place name can be geocoded from the message.
RAS_JEBEL_LAT = 37.247649
RAS_JEBEL_LON = 10.069712


def compass(deg: float) -> str:
    dirs = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    return dirs[int((deg + 22.5) % 360 // 45)]


PLUS_CODE_RE = re.compile(
    r"[23456789CFGHJMPQRVWX]{2,8}\+[23456789CFGHJMPQRVWX]{2,5}",
    re.IGNORECASE,
)


def decode_plus_code(code: str, text: str):
    """Return (lat, lon) center for a plus code found in text, else None.

    Full codes decode directly. Short codes are recovered against a
    reference location: first the rest of the message (plus code
    removed) geocoded with Photon (e.g. "Beni Atta"), else Ras Jebel.
    Only results inside Tunisia (lat 30-38, lon 7-12) are accepted.
    """
    code = code.upper()
    if not isValid(code):
        return None
    try:
        if isFull(code):
            area = decode(code)
            lat, lon = area.latitudeCenter, area.longitudeCenter
        else:
            rest = PLUS_CODE_RE.sub(" ", text).strip(" ,")
            refs = []
            if rest:
                ref = geocode_place(rest)
                if ref:
                    refs.append(ref)
            refs.append((RAS_JEBEL_LAT, RAS_JEBEL_LON))
            lat = lon = None
            for ref_lat, ref_lon in refs:
                full = recoverNearest(code, ref_lat, ref_lon)
                area = decode(full)
                lat, lon = area.latitudeCenter, area.longitudeCenter
                if 30 <= lat <= 38 and 7 <= lon <= 12:
                    break
                lat = lon = None
            if lat is None:
                return None
    except Exception:
        return None
    if not (30 <= lat <= 38 and 7 <= lon <= 12):
        return None
    return lat, lon


def verdict(avg_wind, avg_wave) -> str:
    """Same thresholds as bot.py (daily Ras Jebel message)."""
    if avg_wind is None or avg_wave is None:
        return "❓ No data"
    if avg_wind < 20 and avg_wave < 0.8:
        return "✅ Good"
    if avg_wind < 35 and avg_wave < 1.5:
        return "⚠️ Caution"
    return "🛑 Stay home"


# --- Moon phase (same math as Pêche Débutant's Solunar.kt) ---
SYNODIC_MONTH = 29.530588853
NEW_MOON_JD = 2451550.1  # 2000-01-06 18:14 UTC


def moon_phase(day: date):
    """Return (phase name, illumination %) for a date.

    Age in days since the new moon of 2000-01-06, from the Julian
    day at noon UT; illumination from the phase angle. Names and
    boundaries match Pêche Débutant's Solunar.
    """
    jd_noon = day.toordinal() + 1721425.0  # Julian day at noon UT
    age = (jd_noon - NEW_MOON_JD) % SYNODIC_MONTH
    illum = int((1.0 - math.cos(2.0 * math.pi * age / SYNODIC_MONTH))
                / 2.0 * 100)
    illum = max(0, min(100, illum))
    if age < 1.84 or age >= 27.68:
        name = "New moon"
    elif age < 5.53:
        name = "Waxing crescent"
    elif age < 9.22:
        name = "First quarter"
    elif age < 12.91:
        name = "Waxing gibbous"
    elif age < 16.61:
        name = "Full moon"
    elif age < 20.30:
        name = "Waning gibbous"
    elif age < 23.99:
        name = "Last quarter"
    else:
        name = "Waning crescent"
    return name, illum


def find_tides(times, levels, day_str):
    """High/low tide events for one day: local maxima/minima of the
    hourly sea_level_height_msl curve (same rule as Pêche
    Débutant's MeteoScreen: high if now > prev and now >= next,
    low if now < prev and now <= next — a flat run counts once, at
    its first hour). Returns [(hh:mm, height_m, "High"/"Low"), ...].
    Empty list when the data is missing.
    """
    events = []
    if not times or not levels:
        return events
    for i in range(1, len(levels) - 1):
        if not times[i].startswith(day_str):
            continue
        prev, now, nxt = levels[i - 1], levels[i], levels[i + 1]
        if prev is None or now is None or nxt is None:
            continue
        if now > prev and now >= nxt:
            events.append((times[i][11:16], now, "High"))
        elif now < prev and now <= nxt:
            events.append((times[i][11:16], now, "Low"))
    return events


def hourly_strip(hours, wind, wave, day_str):
    """Day-1 strip: wind + waves at 06, 09, 12, 15, 18h, e.g.
    "🕐 06h 💨12 🌊0.5 · 09h 💨14 🌊0.6". None when no data."""
    parts = []
    for hour in (6, 9, 12, 15, 18):
        want = f"{day_str}T{hour:02d}:00"
        idx = next((i for i, t in enumerate(hours) if t == want), None)
        if idx is None:
            continue
        w, v = wind[idx], wave[idx]
        if w is None or v is None:
            continue
        parts.append(f"{hour:02d}h 💨{w:.0f} 🌊{v:.1f}")
    return "🕐 " + " · ".join(parts) if parts else None


def build_forecast(lat: float, lon: float) -> str:
    forecast = fetch_json(
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat}&longitude={lon}"
        "&hourly=temperature_2m,wind_speed_10m,wind_gusts_10m"
        "&daily=temperature_2m_max,temperature_2m_min,"
        "precipitation_probability_max,sunrise,sunset"
        "&forecast_days=3&timezone=auto"
    )
    marine = fetch_json(
        "https://marine-api.open-meteo.com/v1/marine"
        f"?latitude={lat}&longitude={lon}"
        "&hourly=wave_height,sea_surface_temperature,"
        "sea_level_height_msl"
        "&forecast_days=3&timezone=auto"
    )

    hours = forecast["hourly"]["time"]
    wind = forecast["hourly"]["wind_speed_10m"]
    gust = forecast["hourly"]["wind_gusts_10m"]
    wave = marine["hourly"]["wave_height"]
    sea = marine["hourly"]["sea_surface_temperature"]
    m_hours = marine["hourly"]["time"]
    sea_level = marine["hourly"].get("sea_level_height_msl") or []
    days = forecast["daily"]["time"]
    t_max = forecast["daily"]["temperature_2m_max"]
    t_min = forecast["daily"]["temperature_2m_min"]
    rain = forecast["daily"]["precipitation_probability_max"]
    sunrise = forecast["daily"].get("sunrise") or []
    sunset = forecast["daily"].get("sunset") or []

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
        ]
        # Tides: local extrema of the hourly sea-level curve.
        tides = find_tides(m_hours, sea_level, day_str)
        if tides:
            lines.append("🌊 " + " · ".join(
                f"{kind} {hhmm} ({h:.1f} m)" for hhmm, h, kind in tides))
        # Sunrise/sunset + moon phase, one compact line.
        name, illum = moon_phase(date.fromisoformat(day_str))
        moon = f"🌙 {name} {illum}%"
        if i < len(sunrise) and i < len(sunset) and sunrise[i] and sunset[i]:
            lines.append(
                f"☀️ {sunrise[i][11:16]}–{sunset[i][11:16]} · {moon}")
        else:
            lines.append(moon)
        # Day 1 only: wind + waves at 06/09/12/15/18h.
        if i == 0:
            strip = hourly_strip(hours, wind, wave, day_str)
            if strip:
                lines.append(strip)
        lines.append(verdict(avg_wind, avg_wave))
    return "\n".join(lines)


def build_now(lat: float, lon: float, label=None) -> str:
    """Short 'right now' message: current conditions at a place."""
    if label is None:
        label = f"{lat:.4f}, {lon:.4f}"
    forecast = fetch_json(
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={lat}&longitude={lon}"
        "&current=temperature_2m,wind_speed_10m,wind_gusts_10m,"
        "wind_direction_10m"
        "&timezone=auto"
    )
    current = forecast.get("current", {}) or {}
    temp = current.get("temperature_2m")
    wind = current.get("wind_speed_10m")
    gust = current.get("wind_gusts_10m")
    wdir = current.get("wind_direction_10m")
    when = current.get("time") or ""

    # Marine current values; fall back to the most recent hourly value
    # at or before now if the current parameter is not supported.
    wave = sea = None
    try:
        marine = fetch_json(
            "https://marine-api.open-meteo.com/v1/marine"
            f"?latitude={lat}&longitude={lon}"
            "&current=wave_height,sea_surface_temperature"
            "&timezone=auto"
        )
        mcur = marine.get("current", {}) or {}
        wave = mcur.get("wave_height")
        sea = mcur.get("sea_surface_temperature")
    except Exception:
        pass
    if wave is None or sea is None:
        marine = fetch_json(
            "https://marine-api.open-meteo.com/v1/marine"
            f"?latitude={lat}&longitude={lon}"
            "&hourly=wave_height,sea_surface_temperature"
            "&forecast_days=1&timezone=auto"
        )
        hours = marine["hourly"]["time"]
        past = [i for i, t in enumerate(hours) if not when or t <= when]
        idx = past[-1] if past else len(hours) - 1
        if wave is None:
            wave = marine["hourly"]["wave_height"][idx]
        if sea is None:
            sea = marine["hourly"]["sea_surface_temperature"][idx]

    day = ""
    if when:
        try:
            day = date.fromisoformat(when[:10]).strftime("%A %d %B")
        except ValueError:
            day = when[:10]

    def num(value, fmt):
        return fmt % value if value is not None else "n/a"

    lines = ["🎣 Right now", f"📍 {label}"]
    if day:
        lines.append(f"🕐 {day}" + (f", {when[11:16]}" if len(when) >= 16 else ""))
    lines += [
        "",
        f"🌡️ Air: {num(temp, '%.0f°C')}",
        f"💨 Wind: {num(wind, '%.0f km/h')}"
        + (f", gusts {gust:.0f} km/h" if gust is not None else "")
        + (f", {compass(wdir)}" if wdir is not None else ""),
        f"🌊 Waves: {num(wave, '%.1f m')}",
        f"🌡️ Sea: {num(sea, '%.0f°C')}",
        "",
        verdict(wind, wave),
    ]
    return "\n".join(lines)


def get_updates(token: str, offset=None, timeout=0) -> list:
    """Fetch pending Telegram updates.

    offset: only return updates with update_id >= offset (acknowledges
    everything before it). timeout: long-poll seconds (0 = return
    immediately). Called with no extra args by main() (GitHub Actions
    polling) and with offset + timeout by poll.py (long polling).
    """
    params = {}
    if offset is not None:
        params["offset"] = offset
    if timeout:
        params["timeout"] = timeout
    url = f"https://api.telegram.org/bot{token}/getUpdates"
    if params:
        url += "?" + urlencode(params)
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


def handle_message(token: str, message: dict, seen=None, now=None) -> bool:
    """Handle one Telegram message, replying if it asks for weather.

    Returns True if a reply was sent, False otherwise (ignored text,
    stale message, already answered, or send failed). `seen` is the
    set of already answered message IDs — loaded from seen.json when
    None — and is updated and saved in place. `now` is the current
    epoch time (time.time() when None).

    This is the dispatch logic main() used to run inline; poll.py
    (the always-on VPS runner) calls it once per incoming message.
    """
    if seen is None:
        seen = load_seen()
    if now is None:
        now = time.time()
    if not message:
        return False
    # Only fresh messages: repeated polls must not re-reply.
    if now - message.get("date", 0) > FRESH_SECONDS:
        return False
    chat_id = message["chat"]["id"]
    message_id = message["message_id"]
    if message_id in seen:
        return False  # already answered in an earlier poll run
    text = (message.get("text") or "").strip()

    location = message.get("location")
    if location:
        lat, lon = location["latitude"], location["longitude"]
        if location.get("live_period"):
            reply = build_now(lat, lon)
        else:
            reply = build_forecast(lat, lon)
    elif text:
        first = text.split()[0]
        command = first.split("@")[0].lower()
        rest = text[len(first):].strip()
        if command in ("/start", "/help"):
            reply = HELP_TEXT
        elif command == "/now":
            if not rest:
                reply = build_now(
                    RAS_JEBEL_LAT, RAS_JEBEL_LON, "Ras Jebel, Bizerte"
                )
            else:
                coords = extract_coordinates(rest)
                if coords is None:
                    coords = geocode_place(rest)
                if coords is None:
                    reply = FALLBACK_TEXT
                else:
                    reply = build_now(*coords)
        else:
            coords = extract_coordinates(text)
            if coords is None:
                if ("maps.app.goo.gl" in text
                        or "google.com/maps" in text
                        or "maps.google." in text
                        or PLUS_CODE_RE.search(text)):
                    reply = FALLBACK_TEXT
                else:
                    seen.add(message_id)
                    save_seen(seen)
                    return False  # ignore other text, no reply
            else:
                reply = build_forecast(*coords)
    else:
        seen.add(message_id)
        save_seen(seen)
        return False

    try:
        send_reply(token, chat_id, message_id, reply)
        seen.add(message_id)
        save_seen(seen)
        print(f"Replied to message {message_id} in chat {chat_id}.")
        return True
    except SystemExit:
        raise
    except Exception as exc:  # keep polling the rest
        print(f"Failed to reply to message {message_id}: {exc}",
              file=sys.stderr)
        return False


def main() -> None:
    argv = sys.argv[1:]
    if "--dry-run-now" in argv:
        rest = [a for a in argv if a != "--dry-run-now"]
        if not rest:
            print(build_now(RAS_JEBEL_LAT, RAS_JEBEL_LON, "Ras Jebel, Bizerte"))
        elif len(rest) == 2:
            try:
                lat, lon = float(rest[0]), float(rest[1])
            except ValueError:
                sys.exit("Latitude and longitude must be numbers.")
            print(build_now(lat, lon))
        else:
            sys.exit(
                "Usage: python reply.py --dry-run-now [latitude longitude]"
            )
        return

    if "--dry-run" in argv:
        args = [a for a in argv if a != "--dry-run"]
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
    seen = load_seen()
    for update in get_updates(token):
        handle_message(token, update.get("message"), seen=seen, now=now)


if __name__ == "__main__":
    main()
