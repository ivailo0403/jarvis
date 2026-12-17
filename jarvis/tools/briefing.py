"""Weather and the daily briefing.

`weather` asks Open-Meteo (free, no account or key) for the current weather and the next days, for
any place, or for your home place (briefing.location in config.yaml). Only the place name, or its
coordinates, is sent. `briefing` puts the date, today's weather and today's reminders into a few
spoken sentences; with a time it is set to come by itself, like a reminder ("every weekday at 6:30").
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from .registry import Registry, Tool, ToolContext, params

GEO = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST = "https://api.open-meteo.com/v1/forecast"
SKY = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "foggy", 48: "foggy with rime",
       51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 56: "freezing drizzle", 57: "heavy freezing drizzle",
       61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "heavy freezing rain", 71: "light snow",
       73: "snow", 75: "heavy snow", 77: "snow grains", 80: "light showers", 81: "showers", 82: "violent showers",
       85: "light snow showers", 86: "heavy snow showers", 95: "thunderstorms", 96: "thunderstorms with hail",
       99: "thunderstorms with heavy hail"}
_PLACES: dict[str, dict[str, Any]] = {}  # names already looked up, so a daily briefing asks once


class WeatherError(Exception):
    pass


def _get(url: str, query: dict[str, Any]) -> dict[str, Any]:
    import httpx

    try:
        r = httpx.get(url, params=query, timeout=12)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        raise WeatherError(f"the weather service didn't answer ({type(e).__name__})") from None


def place(name: str) -> dict[str, Any]:
    key = name.strip().lower()
    if key in _PLACES:
        return _PLACES[key]
    m = [p.strip() for p in name.split(",")]
    query: dict[str, Any] = {"name": m[0], "count": 5, "language": "en", "format": "json"}
    found = _get(GEO, query).get("results") or []
    if len(m) > 1:  # "Paris, France" or "Paris, FR": keep the matching country or region
        want = m[1].lower()
        found = [p for p in found if want in (str(p.get("country", "")).lower(), str(p.get("country_code", "")).lower(),
                                              str(p.get("admin1", "")).lower())] or found
    if not found:
        raise WeatherError(f"I couldn't find a place called {name!r}")
    _PLACES[key] = found[0]
    return found[0]


def forecast(where: dict[str, Any], days: int = 3) -> dict[str, Any]:
    return _get(FORECAST, {
        "latitude": where["latitude"], "longitude": where["longitude"], "timezone": "auto", "forecast_days": max(1, min(days, 7)),
        "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m,precipitation",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code,sunrise,sunset",
    })


def _home(ctx_cfg: dict) -> str:
    return str((ctx_cfg.get("briefing") or {}).get("location") or "").strip()


def describe(where: dict[str, Any], f: dict[str, Any], days: int = 3) -> str:
    now, d = f.get("current") or {}, f.get("daily") or {}
    name = ", ".join(x for x in (where.get("name"), where.get("country")) if x)
    out = []
    if now:
        feels = now.get("apparent_temperature")
        feel = f", feels like {feels:.0f}°C" if feels is not None and abs(feels - now["temperature_2m"]) >= 2 else ""
        out.append(f"{name} now: {now['temperature_2m']:.0f}°C{feel}, {SKY.get(now.get('weather_code'), 'unknown sky')}, "
                   f"wind {now.get('wind_speed_10m', 0):.0f} km/h.")
    for i, day in enumerate((d.get("time") or [])[:days]):
        date = dt.date.fromisoformat(day)
        label = ("Today" if i == 0 else "Tomorrow" if i == 1 else date.strftime("%A")) + f" ({date:%a} {date.day} {date:%b})"
        rain = (d.get("precipitation_probability_max") or [None] * 8)[i]
        out.append(f"{label}: {d['temperature_2m_min'][i]:.0f} to {d['temperature_2m_max'][i]:.0f}°C, "
                   f"{SKY.get(d['weather_code'][i], 'mixed')}" + (f", {rain}% chance of rain" if rain else "") + ".")
    if d.get("sunrise") and d.get("sunset"):
        out.append(f"Sunrise {d['sunrise'][0][-5:]}, sunset {d['sunset'][0][-5:]}.")
    return " ".join(out)


def weather(ctx: ToolContext, place_name: str = "", days: int = 3, **kw) -> str:
    name = (place_name or kw.get("place") or _home(ctx.cfg)).strip()
    if not name:
        return "ERROR: which place? (Set briefing.location in config.yaml for your home town.)"
    try:
        where = place(name)
        return describe(where, forecast(where, int(days or 3)), int(days or 3))
    except WeatherError as e:
        return f"ERROR: {e}."


def compose(cfg: dict, data_dir, now: dt.datetime | None = None) -> str:
    """The briefing: date, weather at home, and what is coming up today. No model needed."""
    from .. import reminders

    now = now or dt.datetime.now()
    user = (cfg.get("user") or {}).get("name", "")
    part = "morning" if now.hour < 12 else "afternoon" if now.hour < 18 else "evening"
    lines = [f"Good {part}{', ' + user if user else ''}. It's {now:%A} the {_nth(now.day)} of {now:%B}, {now:%H:%M}."]
    home = _home(cfg)
    if home:
        try:
            where = place(home)
            f = forecast(where, 1)
            c, d = f.get("current") or {}, f.get("daily") or {}
            rain = (d.get("precipitation_probability_max") or [0])[0] or 0
            lines.append(f"Outside it's {c['temperature_2m']:.0f} degrees and {SKY.get(c.get('weather_code'), 'mixed')}, "
                         f"{d['temperature_2m_min'][0]:.0f} to {d['temperature_2m_max'][0]:.0f} today"
                         + (f", with a {rain}% chance of rain" if rain >= 30 else "") + ".")
        except Exception:
            lines.append("I couldn't reach the weather service.")
    end = now.replace(hour=23, minute=59, second=59)
    today = [r for r in reminders.store(data_dir).items() if now.timestamp() <= r["at"] <= end.timestamp() and r.get("kind") != "briefing"]
    if today:
        said = "; ".join(f"{dt.datetime.fromtimestamp(r['at']):%H:%M} {r['text']}" for r in today[:5])
        lines.append(f"Coming up today: {said}.")
    else:
        lines.append("Nothing is set for the rest of today.")
    return " ".join(lines)


def _nth(n: int) -> str:
    return f"{n}{'th' if 11 <= n % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def briefing(ctx: ToolContext, when: str = "", repeat: str = "") -> str:
    if not when:
        return compose(ctx.cfg, ctx.data_dir)
    from .. import reminders

    try:
        at = reminders.when(when)
    except reminders.WhenError as e:
        return f"ERROR: {e}"
    r = reminders.store(ctx).add(at, "briefing", repeat, kind="briefing")
    again = f", then {r['repeat']}" if r["repeat"] else ""
    return f"Briefing set for {reminders.say_when(at)}{again}."


def register(reg: Registry) -> None:
    reg.add(Tool("weather", "The weather now and for the next days (default 3), for a place, or for the user's home if left out.",
                 params([], place={"type": "string", "description": "town, optionally with country: 'Sofia, Bulgaria'"},
                        days={"type": "integer"}),
                 lambda ctx, place="", days=3: weather(ctx, place, days), describe=lambda a: f"Weather {a.get('place', 'at home')}"))
    reg.add(Tool("briefing", "The daily briefing (date, weather at home, today's reminders). Without when: give it now. With when "
                 "(like '6:30'): set it to come by itself, with repeat daily or weekdays.",
                 params([], when={"type": "string"}, repeat={"type": "string", "enum": ["daily", "weekdays", "weekly"]}),
                 briefing, describe=lambda a: "Briefing" + (f" at {a['when']}" if a.get("when") else "")))
