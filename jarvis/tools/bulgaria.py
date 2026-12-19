"""Bulgaria: earthquakes, air quality and wildfires from public data, and the list of public sources.

`bg_quakes` asks the EMSC earthquake catalogue (USGS when EMSC doesn't answer) for recent earthquakes in
and around Bulgaria. `bg_air` gives the air quality for a town from Open-Meteo's air-quality service (a
model of Europe's air, CAMS, not a measuring station). `bg_fires` lists NASA FIRMS satellite fire
detections in Bulgaria, once you have your own free FIRMS key. `bg_sources` lists the public sources in
bulgaria_sources.yaml, with the publisher's page for each.

Each answer names its source and how old the data is. Only a place name or coordinates are sent; the
answers carry numbers and the names of Bulgarian towns from the list below, not text from the services.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import math
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from .registry import Registry, Tool, ToolContext, params

EMSC = "https://www.seismicportal.eu/fdsnws/event/1/query"
USGS = "https://earthquake.usgs.gov/fdsnws/event/1/query"
AIR = "https://air-quality-api.open-meteo.com/v1/air-quality"
FIRMS = "https://firms.modaps.eosdis.nasa.gov/api/area/csv/{key}/{source}/{area}/{days}"
FIRMS_SOURCE = "VIIRS_SNPP_NRT"
SOURCES_FILE = Path(__file__).with_name("bulgaria_sources.yaml")
BORDER_FILE = Path(__file__).with_name("bulgaria_border.json")

# Bulgaria with a margin, so strong earthquakes just across the border (and Vrancea, felt in the north) count.
QUAKE_BOX = {"minlat": 40.8, "maxlat": 46.0, "minlon": 21.8, "maxlon": 29.8}
# Bulgaria itself, for fire detections: west, south, east, north. What comes back is then checked against the
# border itself, so a field burning across the Danube or near Edirne is not counted as Bulgaria.
FIRE_BOX = (22.3, 41.2, 28.7, 44.25)

# The 28 district centres and a few more, for "12 km NE of Pernik". Approximate centres.
TOWNS = {
    "Sofia": (42.698, 23.322), "Plovdiv": (42.136, 24.745), "Varna": (43.214, 27.915), "Burgas": (42.504, 27.462),
    "Ruse": (43.848, 25.954), "Stara Zagora": (42.426, 25.634), "Pleven": (43.417, 24.607), "Sliven": (42.682, 26.322),
    "Dobrich": (43.567, 27.830), "Shumen": (43.271, 26.936), "Pernik": (42.605, 23.038), "Haskovo": (41.934, 25.556),
    "Yambol": (42.484, 26.503), "Pazardzhik": (42.193, 24.333), "Blagoevgrad": (42.021, 23.094),
    "Veliko Tarnovo": (43.081, 25.629), "Vratsa": (43.210, 23.552), "Gabrovo": (42.874, 25.334), "Vidin": (43.990, 22.882),
    "Montana": (43.409, 23.225), "Kardzhali": (41.650, 25.378), "Kyustendil": (42.284, 22.691), "Lovech": (43.137, 24.717),
    "Targovishte": (43.251, 26.572), "Silistra": (44.117, 27.261), "Razgrad": (43.534, 26.517), "Smolyan": (41.577, 24.701),
    "Sandanski": (41.567, 23.283), "Bansko": (41.838, 23.488), "Petrich": (41.398, 23.207), "Svilengrad": (41.766, 26.200),
    "Lom": (43.821, 23.237), "Kazanlak": (42.619, 25.393), "Dimitrovgrad": (42.057, 25.594), "Asenovgrad": (42.017, 24.873),
}

# European Air Quality Index bands (EEA)
AQI_BANDS = ((20, "good"), (40, "fair"), (60, "moderate"), (80, "poor"), (100, "very poor"), (math.inf, "extremely poor"))


class DataError(Exception):
    pass


def _get(url: str, query: dict[str, Any] | None = None, *, text: bool = False) -> Any:
    import httpx

    try:
        r = httpx.get(url, params=query, timeout=15, headers={"User-Agent": "JARVIS desktop assistant"})
        if r.status_code == 204:  # FDSN: nothing matched
            return "" if text else {}
        r.raise_for_status()
        return r.text if text else r.json()
    except Exception as e:
        raise DataError(f"{type(e).__name__}") from None


def km(a: tuple[float, float], b: tuple[float, float]) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(h))


def _bearing(a: tuple[float, float], b: tuple[float, float]) -> str:
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    x = math.sin(lo2 - lo1) * math.cos(la2)
    y = math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(lo2 - lo1)
    deg = (math.degrees(math.atan2(x, y)) + 360) % 360
    return ("N", "NE", "E", "SE", "S", "SW", "W", "NW")[int((deg + 22.5) // 45) % 8]


def nearest_town(lat: float, lon: float) -> tuple[str, float]:
    name = min(TOWNS, key=lambda t: km(TOWNS[t], (lat, lon)))
    return name, km(TOWNS[name], (lat, lon))


def where(lat: float, lon: float) -> str:
    """'12 km NE of Pernik', or 'in Pernik' when within 5 km."""
    town, d = nearest_town(lat, lon)
    if d < 5:
        return f"in {town}"
    return f"{d:.0f} km {_bearing(TOWNS[town], (lat, lon))} of {town}"


@lru_cache(maxsize=1)
def border() -> tuple[tuple[float, float], ...]:
    """Bulgaria's land border as (lon, lat) points (Natural Earth 1:10m, public domain; about 1 km accurate)."""
    import json

    return tuple((float(x), float(y)) for x, y in json.loads(BORDER_FILE.read_text(encoding="utf-8"))["border"])


BORDER_SLACK_KM = 0.5  # a point this close outside the drawn border still counts (Silistra sits right on it)


def _km_to_border(lat: float, lon: float, pts: tuple[tuple[float, float], ...]) -> float:
    kx, ky = 111.2 * math.cos(math.radians(lat)), 111.2  # km per degree here; fine over a few km
    best = math.inf
    x2, y2 = pts[-1]
    for x1, y1 in pts:
        ax, ay, bx, by = (x2 - lon) * kx, (y2 - lat) * ky, (x1 - lon) * kx, (y1 - lat) * ky
        dx, dy = bx - ax, by - ay
        seg = dx * dx + dy * dy
        t = 0.0 if seg == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / seg))
        best = min(best, math.hypot(ax + t * dx, ay + t * dy))
        x2, y2 = x1, y1
    return best


def in_bulgaria(lat: float, lon: float) -> bool:
    """True inside Bulgaria's border (the sea and the neighbours are outside)."""
    if not (FIRE_BOX[0] <= lon <= FIRE_BOX[2] and FIRE_BOX[1] <= lat <= FIRE_BOX[3]):
        return False
    pts = border()
    inside = False
    x2, y2 = pts[-1]
    for x1, y1 in pts:
        if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
            inside = not inside
        x2, y2 = x1, y1
    return inside or _km_to_border(lat, lon, pts) <= BORDER_SLACK_KM


def _local(t: dt.datetime) -> str:
    return t.astimezone().strftime("%a %d %b %H:%M")


def _ago(t: dt.datetime, now: dt.datetime) -> str:
    mins = max(0, int((now - t).total_seconds() // 60))
    if mins < 60:
        return f"{mins} min ago"
    if mins < 48 * 60:
        return f"{mins // 60} h ago"
    return f"{mins // 1440} days ago"


def _place_coords(ctx: ToolContext, place_name: str) -> tuple[str, tuple[float, float]] | None:
    from . import briefing

    name = (place_name or briefing._home(ctx.cfg)).strip()
    if not name:
        return None
    for town, ll in TOWNS.items():  # Bulgarian towns need no lookup
        if name.split(",")[0].strip().lower() == town.lower():
            return town, ll
    try:
        p = briefing.place(name)
    except briefing.WeatherError as e:
        raise DataError(str(e)) from None
    return p.get("name", name), (float(p["latitude"]), float(p["longitude"]))


# ---- earthquakes ----

def _parse_time(v: Any) -> dt.datetime:
    if isinstance(v, (int, float)):  # USGS: milliseconds since 1970
        return dt.datetime.fromtimestamp(v / 1000, dt.timezone.utc)
    s = str(v).replace("Z", "+00:00")
    t = dt.datetime.fromisoformat(s)
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def _quake(feature: dict) -> dict | None:
    p = feature.get("properties") or {}
    coords = (feature.get("geometry") or {}).get("coordinates") or [None, None, None]
    lat = p.get("lat", coords[1] if len(coords) > 1 else None)
    lon = p.get("lon", coords[0])
    depth = p.get("depth", abs(coords[2]) if len(coords) > 2 and coords[2] is not None else None)
    try:
        return {"time": _parse_time(p["time"]), "mag": float(p["mag"]), "lat": float(lat), "lon": float(lon),
                "depth": None if depth is None else abs(float(depth))}
    except (KeyError, TypeError, ValueError):
        return None


def fetch_quakes(days: int, min_mag: float, now: dt.datetime) -> tuple[list[dict], str]:
    start = (now - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    try:
        data = _get(EMSC, {"format": "json", "start": start, "minmag": min_mag, "limit": 200, "orderby": "time", **QUAKE_BOX})
        source = "EMSC"
    except DataError:
        b = QUAKE_BOX
        data = _get(USGS, {"format": "geojson", "starttime": start, "minmagnitude": min_mag, "limit": 200, "orderby": "time",
                           "minlatitude": b["minlat"], "maxlatitude": b["maxlat"], "minlongitude": b["minlon"],
                           "maxlongitude": b["maxlon"]})
        source = "USGS"
    found = [q for q in map(_quake, (data or {}).get("features") or []) if q]
    found.sort(key=lambda q: q["time"], reverse=True)
    return found, source


def bg_quakes(ctx: ToolContext, days: int = 7, min_mag: float = 2.5, near: str = "", now: dt.datetime | None = None) -> str:
    now = now or dt.datetime.now(dt.timezone.utc)
    days = max(1, min(int(days or 7), 60))
    min_mag = max(0.0, float(min_mag if min_mag is not None else 2.5))
    try:
        found, source = fetch_quakes(days, min_mag, now)
        ref = _place_coords(ctx, near) if near else None
    except DataError as e:
        return f"ERROR: the earthquake services didn't answer ({e})."
    span = "the last day" if days == 1 else f"the last {days} days"
    if not found:
        return f"No earthquakes of magnitude {min_mag:g}+ in or near Bulgaria in {span} ({source})."
    lines = [f"{len(found)} earthquake{'s' if len(found) != 1 else ''} of magnitude {min_mag:g}+ in or near Bulgaria in {span} "
             f"({source}; automatic solutions can still be revised):"]
    for q in found[:15]:
        depth = f", {q['depth']:.0f} km deep" if q["depth"] is not None else ""
        extra = f", {km(ref[1], (q['lat'], q['lon'])):.0f} km from {ref[0]}" if ref else ""
        abroad = "" if in_bulgaria(q["lat"], q["lon"]) else " (outside Bulgaria)"
        lines.append(f"- {_local(q['time'])} ({_ago(q['time'], now)}): M{q['mag']:.1f}{depth}, "
                     f"{where(q['lat'], q['lon'])}{abroad}{extra}")
    if len(found) > 15:
        lines.append(f"...and {len(found) - 15} more.")
    big = max(found, key=lambda q: q["mag"])
    abroad = "" if in_bulgaria(big["lat"], big["lon"]) else " (outside Bulgaria)"
    lines.append(f"Strongest: M{big['mag']:.1f} {where(big['lat'], big['lon'])}{abroad}. "
                 "Bulgarian institute's page: https://ndc.niggg.bas.bg/en/")
    return "\n".join(lines)


# ---- air quality ----

def aqi_band(v: float) -> str:
    return next(label for top, label in AQI_BANDS if v <= top)


def bg_air(ctx: ToolContext, place_name: str = "") -> str:
    try:
        got = _place_coords(ctx, place_name)
        if not got:
            return "ERROR: name a town, or set briefing.location in config.yaml for home."
        name, (lat, lon) = got
        data = _get(AIR, {"latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": 1,
                          "current": "european_aqi,pm10,pm2_5,nitrogen_dioxide,ozone,sulphur_dioxide",
                          "hourly": "european_aqi"})
    except DataError as e:
        return f"ERROR: the air-quality service didn't answer ({e})."
    cur = data.get("current") or {}
    aqi = cur.get("european_aqi")
    if aqi is None:
        return f"ERROR: no air-quality value for {name} right now."
    parts = [f"{label} {cur[k]:.0f} µg/m³" for k, label in (("pm2_5", "PM2.5"), ("pm10", "PM10"), ("nitrogen_dioxide", "NO2"),
                                                          ("ozone", "ozone"), ("sulphur_dioxide", "SO2")) if cur.get(k) is not None]
    out = f"Air in {name} now: European AQI {aqi:.0f} ({aqi_band(aqi)})" + (f"; {', '.join(parts)}." if parts else ".")
    hourly = data.get("hourly") or {}
    values = hourly.get("european_aqi") or []
    times = hourly.get("time") or []
    now_at = str(cur.get("time") or "")
    if times and now_at:  # the day's list starts at midnight: only the hours still to come count
        values = [v for t, v in zip(times, values) if str(t) > now_at]
    later = [v for v in values if v is not None]
    if later and max(later) > aqi + 10:
        out += f" It gets worse later today, up to {max(later):.0f} ({aqi_band(max(later))})."
    return out + (" Model estimate (CAMS via Open-Meteo), not a measuring station; the stations are at "
                  "https://eea.government.bg/kav/")


# ---- wildfires ----

def firms_key(ctx: ToolContext) -> str:
    env = os.environ.get("FIRMS_MAP_KEY", "").strip()
    if env:
        return env
    f = Path(ctx.data_dir) / "firms.key"
    return f.read_text(encoding="utf-8").strip() if f.exists() else ""


def bg_fires(ctx: ToolContext, days: int = 1) -> str:
    key = firms_key(ctx)
    if not key:
        return ("ERROR: fire detections need a free NASA FIRMS map key (your own account step): ask for one at "
                "https://firms.modaps.eosdis.nasa.gov/api/map_key/ and save it in data/firms.key. "
                "Meanwhile the EFFIS map shows them: https://forest-fire.emergency.copernicus.eu/apps/effis_current_situation/index.html")
    days = max(1, min(int(days or 1), 5))
    try:
        body = _get(FIRMS.format(key=key, source=FIRMS_SOURCE, area=",".join(map(str, FIRE_BOX)), days=days), text=True)
    except DataError as e:
        return f"ERROR: NASA FIRMS didn't answer ({e})."
    if body.lstrip().lower().startswith("invalid"):
        return "ERROR: NASA FIRMS refused the map key in data/firms.key."
    groups: dict[str, list[dict]] = {}
    for row in csv.DictReader(io.StringIO(body)):
        try:
            lat, lon = float(row["latitude"]), float(row["longitude"])
        except (KeyError, ValueError):
            continue
        if not in_bulgaria(lat, lon):  # across the border or in the sea
            continue
        try:
            frp = float(row.get("frp") or 0)
        except ValueError:
            frp = 0.0
        town, _ = nearest_town(lat, lon)
        groups.setdefault(town, []).append({"lat": lat, "lon": lon, "frp": frp,
                                            "date": row.get("acq_date", ""), "conf": row.get("confidence", "")})
    span = "the last 24 hours" if days == 1 else f"the last {days} days"
    if not groups:
        return f"No satellite fire detections in Bulgaria in {span} (NASA FIRMS, VIIRS)."
    total = sum(map(len, groups.values()))
    lines = [f"{total} satellite fire detection{'s' if total != 1 else ''} in Bulgaria in {span} (NASA FIRMS, VIIRS), by nearest town:"]
    for town, hits in sorted(groups.items(), key=lambda kv: -len(kv[1]))[:12]:
        top = max(hits, key=lambda h: h["frp"])
        lines.append(f"- near {town}: {len(hits)}, strongest {top['frp']:.0f} MW at {top['lat']:.3f}, {top['lon']:.3f} "
                     f"({where(top['lat'], top['lon'])})")
    lines.append("A detection is a hot spot seen from space: it can be a wildfire, a field burn or an industrial site "
                 "(power plants, refineries). Check before acting.")
    return "\n".join(lines)


# ---- the source list ----

@lru_cache(maxsize=1)
def sources() -> list[dict]:
    import yaml

    return list((yaml.safe_load(SOURCES_FILE.read_text(encoding="utf-8")) or {}).get("sources") or [])


def bg_sources(ctx: ToolContext, kind: str = "", query: str = "") -> str:
    rows = sources()
    if kind:
        rows = [s for s in rows if s.get("kind") == kind.strip().lower()]
    if query:
        words = re.findall(r"\w+", query.lower())
        rows = [s for s in rows if all(w in " ".join(str(v) for v in s.values()).lower() for w in words)]
    if not rows:
        kinds = sorted({s.get("kind", "") for s in sources()})
        return f"No public source matches. Kinds: {', '.join(kinds)}."
    status = {"in_use": "used by JARVIS", "to_verify": "terms not checked yet", "link_only": "publisher's page only"}
    return "\n".join(f"- {s['name']} ({s.get('owner', '')}; {s.get('kind', '')}, {s.get('region', '')}; "
                     f"{status.get(s.get('status', ''), s.get('status', ''))}): {s['url']}" for s in rows)


def register(reg: Registry) -> None:
    reg.add(Tool("bg_quakes", "Recent earthquakes in and around Bulgaria (EMSC catalogue): when, magnitude, depth and "
                 "the nearest town. days back (default 7), min_mag (default 2.5), near: a town to give distances from.",
                 params([], days={"type": "integer"}, min_mag={"type": "number"},
                        near={"type": "string", "description": "a town, like 'Sofia'"}),
                 lambda ctx, days=7, min_mag=2.5, near="", **kw: bg_quakes(ctx, days, min_mag, near),
                 describe=lambda a: "Earthquakes in Bulgaria"))
    reg.add(Tool("bg_air", "Air quality (smog, PM2.5, PM10, NO2, ozone) now for a town, or for home if left out; "
                 "European AQI with its band.",
                 params([], place={"type": "string", "description": "town, like 'Plovdiv'"}),
                 lambda ctx, place="", **kw: bg_air(ctx, place), describe=lambda a: f"Air quality {a.get('place', 'at home')}"))
    reg.add(Tool("bg_fires", "Wildfires and other hot spots seen by satellite in Bulgaria (NASA FIRMS), grouped by the "
                 "nearest town. days back, 1 to 5 (default 1).",
                 params([], days={"type": "integer"}),
                 lambda ctx, days=1, **kw: bg_fires(ctx, days), describe=lambda a: "Fires in Bulgaria"))
    reg.add(Tool("bg_sources", "Public data sources for Bulgaria (quakes, air, weather, wildfire, transit, rail, roads, "
                 "datasets) with the publisher's page. kind filters: seismic, air_quality, weather, wildfire, transit, rail, "
                 "roads, datasets, geospatial, procurement; query searches the names.",
                 params([], kind={"type": "string"}, query={"type": "string"}),
                 lambda ctx, kind="", query="", **kw: bg_sources(ctx, kind, query), describe=lambda a: "Bulgaria data sources"))
