"""Looking things up: Minecraft servers, timers and the time, web search,
Wikipedia, weather, arithmetic.

Part of commands.py: import commands, not this module; commands.py imports
it at its end and re-exports every name.
"""

import datetime
import json
import os
import re
import sys
import urllib.parse
import urllib.request

import settings
from commands import action, browse, clean, fetch, number, SEARCH, sh, Sorry
from actions.pc import place_workspace


# --- Minecraft servers (settings "minecraft_servers") -------------------------

def mc_servers():
    """[(name, host, port)] from settings: [{"name", "host", "port"}]."""
    out = []
    for s in settings.section("minecraft_servers") or []:
        try:
            out.append((s.get("name") or s["host"], s["host"], int(s.get("port", 25565))))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return out


def mc_ping(host, port):
    """Server List Ping: players online, or None if it isn't running."""
    import socket
    import struct

    def varint(n):
        out = b""
        while True:
            b, n = n & 0x7F, n >> 7
            out += bytes([b | (0x80 if n else 0)])
            if not n:
                return out

    def read_varint(s):
        n = shift = 0
        while True:
            b = s.recv(1)
            if not b:
                raise OSError("closed")
            n |= (b[0] & 0x7F) << shift
            if not b[0] & 0x80:
                return n
            shift += 7

    try:
        with socket.create_connection((host, port), timeout=2) as s:
            name = host.encode()
            hs = (b"\x00" + varint(772) + varint(len(name)) + name
                  + struct.pack(">H", port) + varint(1))
            s.sendall(varint(len(hs)) + hs + b"\x01\x00")
            read_varint(s)
            if read_varint(s) != 0:
                return None
            size, data = read_varint(s), bytearray()
            while len(data) < size:
                chunk = s.recv(min(65536, size - len(data)))
                if not chunk:
                    return None
                data += chunk
        players = json.loads(data.decode("utf-8", "replace")).get("players", {})
        return (players.get("online", 0),
                sorted(x.get("name", "") for x in players.get("sample") or []))
    except (OSError, ValueError):
        return None


@action("Say whether the Minecraft servers are running and who is playing.",
        needs=("minecraft",))
def minecraft_status():
    servers = mc_servers()
    if not servers:
        raise Sorry("No Minecraft servers are set up")
    lines = []
    for name, host, port in servers:
        got = mc_ping(host, port)
        if got is None:
            continue
        count, names = got
        lines.append("%s is up with %s" % (
            name[:1].upper() + name[1:],
            "nobody on" if not count else
            (", ".join(names) if names and len(names) == count
             else "%d player%s" % (count, "" if count == 1 else "s")) + " on"))
    said = ". ".join(lines) + "." if lines else (
        "The Minecraft server isn't running." if len(servers) == 1
        else "None of the Minecraft servers are running.")
    return "Minecraft", said, said


@action("Start a countdown timer that notifies when it ends.",
        amount="how many", unit="seconds, minutes or hours")
def timer(amount, unit):
    n = number(amount)
    unit = clean(unit).rstrip("s")
    seconds = n * {"second": 1, "sec": 1, "minute": 60, "min": 60,
                   "hour": 3600}.get(unit, 0)
    if not 0 < seconds <= 86400:
        raise Sorry("I can't set a timer for %s %s" % (amount, unit))
    label = "%d %s%s" % (n, unit, "" if n == 1 else "s")
    sh("systemd-run", "--user", "--collect", "--quiet",
       "--on-active=%d" % seconds, sys.executable,
       os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "delilah.py"),
       "announce",
       "Your %s timer is done" % label)
    return "Timer set: " + label


@action("Tell the current time and date.")
def time_now():
    now = datetime.datetime.now()
    return now.strftime("It's %-I:%M %p, %A %B %-d")


# --- the web -----------------------------------------------------------------

@action("Search the web in the browser. Use for 'search for', 'google', "
        "'find ... online', or 'search youtube/amazon/maps/... for'.",
        query="what to search for",
        site="optional: one of " + ", ".join(SEARCH) + " (default web)",
        where="optional: where to put the window, e.g. 'right monitor'",
        needs=("desktop",), sends_off_device=True)
def web_search(query, site="web", where=None):
    site = clean(site or "web")
    site = {"google": "web", "the web": "web", "internet": "web",
            "online": "web", "pictures": "images", "google maps": "maps",
            "wiki": "wikipedia"}.get(site, site)
    if site not in SEARCH:
        site = "web"
    query = query.strip(" .?!")
    if not query:
        raise Sorry("Search for what?")
    ws = place_workspace(where)
    browse(SEARCH[site].format(urllib.parse.quote_plus(query)), ws)
    return "Searching %s for %s" % ("the web" if site == "web" else site,
                                    query)


@action("Look a person, place or thing up on Wikipedia and read out a short "
        "summary. Use for 'who is', 'tell me about', 'look up'.",
        topic="the person, place or thing",
        needs=("web",), sends_off_device=True)
def look_up(topic):
    topic = topic.strip(" .?!")
    api = "https://en.wikipedia.org/w/api.php?format=json&action=query"
    try:
        found = json.loads(fetch(api + "&list=search&srlimit=1&srsearch="
                                 + urllib.parse.quote_plus(topic)))
        title = found["query"]["search"][0]["title"]
        page = json.loads(fetch(
            api + "&prop=extracts&exintro=1&explaintext=1&redirects=1&titles="
            + urllib.parse.quote_plus(title)))
        text = next(iter(page["query"]["pages"].values()))["extract"]
    except (IndexError, KeyError):
        raise Sorry("I couldn't find anything about %s" % topic)
    except OSError:
        raise Sorry("I couldn't reach Wikipedia")
    text = text.strip().split("\n")[0]                # first paragraph only
    text = re.sub(r"\s*\([^)]*\)", "", text)          # drop (born 1970...) asides
    sentences = re.split(r"(?<=[a-z0-9][.!?]) +(?=[A-Z])", text.strip())
    short = " ".join(sentences[:2])
    if not short:
        raise Sorry("I couldn't find anything about %s" % topic)
    return title, short, short


# Where you are: settings "weather": {"place", "lat", "lon", "units"}.
# With lat/lon inside the US the National Weather Service is asked first
# (official, free, no key; "now" is the nearest station's measured reading).
# wttr.in is the fallback and the source everywhere else: "place" is a city
# name, or "" to let wttr.in guess from your IP address.
_nws = {}


def where():
    w = settings.section("weather")
    try:
        lat, lon = float(w.get("lat")), float(w.get("lon"))
    except (TypeError, ValueError):
        lat = lon = None
    return lat, lon, str(w.get("place") or ""), str(w.get("units") or "F").upper()[:1]


def nws(url):
    req = urllib.request.Request(url, headers={"User-Agent": "voice-assistant/1.0",
                                               "Accept": "application/geo+json"})
    return json.load(urllib.request.urlopen(req, timeout=10))


def deg(f, units):
    """A Fahrenheit number in the units asked for."""
    return round(f) if units != "C" else round((f - 32) * 5 / 9)


def weather_nws(tomorrow):
    lat, lon, _, units = where()
    if lat is None:
        raise ValueError("no lat/lon set")
    if "forecast" not in _nws:
        p = nws("https://api.weather.gov/points/%.4f,%.4f" % (lat, lon))["properties"]
        _nws["forecast"] = p["forecast"]
        try:
            stations = nws(p["observationStations"])["features"]
            _nws["station"] = stations[0]["properties"]["stationIdentifier"]
        except (OSError, KeyError, IndexError, ValueError):
            _nws["station"] = None
    periods = nws(_nws["forecast"])["properties"]["periods"]
    want = datetime.date.today() + datetime.timedelta(days=1 if tomorrow else 0)
    mine = [x for x in periods
            if datetime.datetime.fromisoformat(x["startTime"]).date() == want]
    if not mine:
        raise ValueError("no forecast for that day")
    day = next((x for x in mine if x["isDaytime"]), None)
    night = next((x for x in mine if not x["isDaytime"]), None)
    if night is None:                       # tonight may start after midnight
        night = next((x for x in periods if not x["isDaytime"]
                      and datetime.datetime.fromisoformat(x["startTime"]).date() >= want), None)
    main = day or night
    rain = max((x.get("probabilityOfPrecipitation") or {}).get("value") or 0
               for x in (day, night) if x)
    sky = main["shortForecast"].lower()
    parts = []
    if tomorrow:
        parts.append("Tomorrow: %s" % sky)
    else:
        try:
            if not _nws.get("station"):
                raise KeyError("no station")
            obs = nws("https://api.weather.gov/stations/%s/observations/latest"
                      % _nws["station"])["properties"]
            temp = obs["temperature"]["value"]
            if temp is not None:
                now = (obs.get("textDescription") or "").lower()
                parts.append("It's %d degrees%s" % (deg(temp * 9 / 5 + 32, units),
                                                    " and " + now if now else ""))
        except (OSError, KeyError, ValueError):
            pass
        parts.append(("%s" if parts else "Today: %s") % (
            ("later " + sky) if parts and day else sky))
    temps = []
    if day:
        temps.append("high %d" % deg(day["temperature"], units))
    if night:
        temps.append("low %d" % deg(night["temperature"], units))
    line = ". ".join(p[:1].upper() + p[1:] for p in parts)
    if temps:
        line += ", " + ", ".join(temps)
    if rain >= 30:
        what = "snow" if "snow" in sky or "snow" in (night or {}).get("shortForecast", "").lower() else "rain"
        line += ", %d percent chance of %s" % (rain, what)
    return line + "."


@action("Tell the weather forecast.", day="'today' or 'tomorrow'",
        needs=("web",))
def weather(day="today"):
    tomorrow = "tomorrow" in clean(day or "")
    try:
        line = weather_nws(tomorrow)
        return "Weather", line, line
    except (OSError, KeyError, IndexError, ValueError, TypeError) as e:
        print("weather: NWS failed (%r), using wttr.in" % e, flush=True)
    _, _, place, units = where()
    hi, lo, now_t = ("maxtempC", "mintempC", "temp_C") if units == "C" else \
        ("maxtempF", "mintempF", "temp_F")
    try:
        data = json.loads(fetch("https://wttr.in/%s?format=j1" % urllib.parse.quote(place)))
        now = data["current_condition"][0]
        tomorrow = "tomorrow" in clean(day or "")
        d = data["weather"][1 if tomorrow else 0]
        rain = max(int(h["chanceofrain"]) for h in d["hourly"])
        snow = max(int(h["chanceofsnow"]) for h in d["hourly"])
    except (OSError, KeyError, IndexError, ValueError):
        raise Sorry("I couldn't get the weather")
    wet = ("%d percent chance of snow" % snow if snow >= 30 and snow >= rain
           else "%d percent chance of rain" % rain if rain >= 30 else "")
    if tomorrow:
        sky = d["hourly"][4]["weatherDesc"][0]["value"].strip().lower()
        line = "Tomorrow: %s, high %s, low %s" % (sky, d[hi], d[lo])
    else:
        sky = now["weatherDesc"][0]["value"].strip().lower()
        line = "It's %s degrees and %s. High %s, low %s" % (
            now[now_t], sky, d[hi], d[lo])
    line += (", " + wet if wet else "") + "."
    return "Weather", line, line


@action("Work out simple arithmetic with two numbers.",
        a="first number", op="plus, minus, times or divided by",
        b="second number")
def calculate(a, op, b):
    try:
        x, y = float(str(a).replace(",", "")), float(str(b).replace(",", ""))
    except ValueError:
        x, y = number(a), number(b)
    op = clean(op)
    if op in ("plus", "and", "added to"):
        r = x + y
    elif op in ("minus", "take away"):
        r = x - y
    elif op in ("times", "x", "multiplied by"):
        r = x * y
    elif op in ("divided by", "over"):
        if y == 0:
            raise Sorry("I can't divide by zero")
        r = x / y
    elif op == "percent of":
        r = x * y / 100
    else:
        raise Sorry("I don't know how to %s" % op)
    return ("%.4f" % r).rstrip("0").rstrip(".")
