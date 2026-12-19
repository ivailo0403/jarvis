"""Bulgaria tools (earthquakes, air quality, fires, sources) with the public services stood in for."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from jarvis import toolpick
from jarvis.config import DEFAULTS
from jarvis.tools import ToolContext, build_registry
from jarvis.tools import briefing as B
from jarvis.tools import bulgaria as BG

NOW = dt.datetime(2026, 12, 19, 10, 0, tzinfo=dt.timezone.utc)

EMSC_REPLY = {"type": "FeatureCollection", "features": [
    {"type": "Feature", "geometry": {"type": "Point", "coordinates": [23.15, 42.68, -9.0]},
     "properties": {"time": "2026-12-19T08:30:00.0Z", "lat": 42.68, "lon": 23.15, "depth": 9.0, "mag": 3.1,
                    "flynn_region": "BULGARIA"}},
    {"type": "Feature", "geometry": {"type": "Point", "coordinates": [26.6, 45.7, -120.0]},
     "properties": {"time": "2026-12-17T22:05:10Z", "lat": 45.7, "lon": 26.6, "depth": 120.0, "mag": 4.2,
                    "flynn_region": "ROMANIA"}},
    {"type": "Feature", "geometry": None, "properties": {"time": "bad"}},  # broken entries are skipped
]}
USGS_REPLY = {"features": [{"geometry": {"coordinates": [27.9, 43.2, 10.0]},
                            "properties": {"time": 1766131200000, "mag": 2.8}}]}
AIR_REPLY = {"current": {"european_aqi": 47.0, "pm10": 31.2, "pm2_5": 22.4, "nitrogen_dioxide": 18.0, "ozone": 40.0},
             "hourly": {"european_aqi": [47, 52, 66, 71, None]}}
FIRMS_CSV = """latitude,longitude,bright_ti4,scan,track,acq_date,acq_time,satellite,instrument,confidence,version,bright_ti5,frp,daynight
42.40,25.70,330.1,0.4,0.4,2026-12-19,0112,N,VIIRS,n,2.0NRT,290.1,25.3,N
42.41,25.72,335.1,0.4,0.4,2026-12-19,0112,N,VIIRS,h,2.0NRT,291.1,40.0,N
42.70,23.30,320.0,0.4,0.4,2026-12-19,0112,N,VIIRS,n,2.0NRT,289.0,5.0,N
41.25,28.60,320.0,0.4,0.4,2026-12-19,0112,N,VIIRS,n,2.0NRT,289.0,9.0,N
"""


@pytest.fixture
def ctx(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (tmp_path / "data").mkdir()
    cfg = {**DEFAULTS, "briefing": {"location": "Sofia, Bulgaria"}}
    return ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp_path / "data", cfg=cfg)


@pytest.fixture
def service(monkeypatch):
    asked = []
    down = set()

    def fake_get(url, query=None, *, text=False):
        asked.append((url, query))
        if any(url.startswith(d) for d in down):
            raise BG.DataError("ConnectError")
        if url == BG.EMSC:
            return EMSC_REPLY
        if url == BG.USGS:
            return USGS_REPLY
        if url == BG.AIR:
            return AIR_REPLY
        if url.startswith("https://firms."):
            return FIRMS_CSV
        raise AssertionError(url)

    monkeypatch.setattr(BG, "_get", fake_get)
    monkeypatch.setattr(B, "_get", lambda url, q: {"results": [{"name": "Lyon", "latitude": 45.76, "longitude": 4.83}]})
    B._PLACES.clear()
    monkeypatch.delenv("FIRMS_MAP_KEY", raising=False)
    fake_get.down = down
    return fake_get, asked


def test_where_names_the_nearest_town_and_direction():
    assert BG.where(42.698, 23.322) == "in Sofia"
    out = BG.where(42.68, 23.15)
    assert out == "12 km NE of Pernik"
    assert BG.aqi_band(15) == "good" and BG.aqi_band(47) == "moderate" and BG.aqi_band(130) == "extremely poor"


def test_quakes_from_emsc_newest_first(service, ctx):
    _, asked = service
    out = BG.bg_quakes(ctx, days=7, min_mag=2.5, now=NOW)
    url, q = asked[0]
    assert url == BG.EMSC and q["minmag"] == 2.5 and q["start"] == "2026-12-12T10:00:00" and q["minlat"] == 40.8
    lines = out.splitlines()
    assert lines[0].startswith("2 earthquakes of magnitude 2.5+ in or near Bulgaria in the last 7 days (EMSC")
    assert "M3.1, 9 km deep" in lines[1] and "of Pernik" in lines[1] and "(1 h ago)" in lines[1]
    assert "M4.2, 120 km deep" in lines[2] and "(1 days ago)" not in lines[2]
    assert "Strongest: M4.2" in out and "ndc.niggg.bas.bg" in out
    assert "BULGARIA" not in out and "ROMANIA" not in out  # no text from the service is passed on


def test_quakes_fall_back_to_usgs_and_give_distances(service, ctx):
    fake, asked = service
    fake.down.add(BG.EMSC)
    out = BG.bg_quakes(ctx, days=1, near="Varna", now=NOW)
    assert asked[-1][0] == BG.USGS and asked[-1][1]["minmagnitude"] == 2.5
    assert "(USGS" in out and "M2.8" in out and "km from Varna" in out and "in the last day" in out
    fake.down.add(BG.USGS)
    assert BG.bg_quakes(ctx, now=NOW).startswith("ERROR: the earthquake services didn't answer")


def test_air_quality_for_home_a_town_and_abroad(service, ctx):
    _, asked = service
    out = BG.bg_air(ctx)
    assert asked[-1][1]["latitude"] == BG.TOWNS["Sofia"][0]  # home from the config, no lookup needed
    assert out.startswith("Air in Sofia now: European AQI 47 (moderate); PM2.5 22 µg/m³, PM10 31 µg/m³")
    assert "up to 71 (poor)" in out and "Model estimate" in out
    assert BG.bg_air(ctx, "Lyon, France").startswith("Air in Lyon now")
    ctx.cfg = {**ctx.cfg, "briefing": {"location": ""}}
    assert BG.bg_air(ctx).startswith("ERROR: name a town")


def test_fires_need_a_key_then_group_by_town(service, ctx):
    _, asked = service
    assert "data/firms.key" in BG.bg_fires(ctx)
    assert not asked  # nothing was sent without a key
    (Path(ctx.data_dir) / "firms.key").write_text("abc123\n", encoding="utf-8")
    out = BG.bg_fires(ctx, days=9)
    assert "/abc123/VIIRS_SNPP_NRT/22.3,41.2,28.7,44.25/5" in asked[-1][0]  # days capped at 5
    lines = out.splitlines()
    assert lines[0].startswith("3 satellite fire detections in Bulgaria in the last 5 days")  # the one in the sea is left out
    assert lines[1].startswith("- near Stara Zagora: 2, strongest 40 MW")
    assert "near Sofia: 1" in out and "industrial" in out


def test_sources_list_and_filter(ctx):
    every = BG.sources()
    assert {"emsc_quakes", "sofia_gtfs", "bdz_live"} <= {s["id"] for s in every}
    assert all(s["url"].startswith("https://") for s in every)
    assert all(s["method"] in ("api", "link") and s["status"] in ("in_use", "to_verify", "link_only") for s in every)
    out = BG.bg_sources(ctx, kind="transit")
    assert "Sofia Traffic" in out and "EMSC" not in out
    assert "BDZ" in BG.bg_sources(ctx, query="train radar")
    assert BG.bg_sources(ctx, kind="nothing").startswith("No public source matches.")


def test_registered_and_found_by_the_words_people_use():
    reg = build_registry(DEFAULTS)
    assert {"bg_quakes", "bg_air", "bg_fires", "bg_sources"} <= set(reg.tools)
    specs = reg.specs()
    core = sum(toolpick.size(s) for s in specs if s.name in toolpick.CORE)
    for ask, tool in [("any earthquake today?", "bg_quakes"), ("how bad is the smog in plovdiv", "bg_air"),
                      ("is there a wildfire near me", "bg_fires")]:
        assert tool in [s.name for s in toolpick.pick(specs, ask, core + 2500)], ask
    off = build_registry({**DEFAULTS, "tools": {"disabled": ["bulgaria"]}})
    assert "bg_quakes" not in off.tools
    assert "start" in toolpick.words("fire up Blender") and "fire" not in toolpick.words("fire up Blender")


def test_border_tells_bulgaria_from_its_neighbours():
    for town in ("Sofia", "Ruse", "Vidin", "Svilengrad", "Silistra", "Lom", "Burgas", "Petrich"):
        assert BG.in_bulgaria(*BG.TOWNS[town]), town
    # Just across the Danube, the southern border, the west, and the sea off Varna
    for lat, lon in ((43.90, 25.97), (43.99, 22.94), (41.677, 26.555), (43.153, 22.586), (41.135, 24.888), (43.2, 28.3)):
        assert not BG.in_bulgaria(lat, lon), (lat, lon)


def test_fires_across_the_border_are_not_counted_as_bulgaria(service, ctx, monkeypatch):
    (Path(ctx.data_dir) / "firms.key").write_text("abc123\n", encoding="utf-8")
    giurgiu = "43.90,25.97,330.1,0.4,0.4,2026-12-19,0112,N,VIIRS,n,2.0NRT,290.1,80.0,N\n"  # across the Danube from Ruse
    edirne = "41.677,26.555,330.1,0.4,0.4,2026-12-19,0112,N,VIIRS,n,2.0NRT,290.1,60.0,N\n"  # Turkey, near Svilengrad
    monkeypatch.setattr(BG, "_get", lambda url, query=None, *, text=False: FIRMS_CSV + giurgiu + edirne)
    out = BG.bg_fires(ctx)
    assert out.splitlines()[0].startswith("3 satellite fire detections in Bulgaria")
    assert "Ruse" not in out and "Svilengrad" not in out


def test_air_warning_only_counts_the_hours_still_to_come(service, ctx, monkeypatch):
    reply = {"current": {"time": "2026-12-19T18:45", "european_aqi": 30.0},
             "hourly": {"time": ["2026-12-19T08:00", "2026-12-19T09:00", "2026-12-19T19:00", "2026-12-19T20:00"],
                        "european_aqi": [90, 85, 32, 35]}}
    monkeypatch.setattr(BG, "_get", lambda url, query=None, *, text=False: reply)
    out = BG.bg_air(ctx, "Sofia")
    assert "gets worse" not in out  # the bad morning is over
    reply["hourly"]["european_aqi"][3] = 61
    assert "up to 61 (poor)" in BG.bg_air(ctx, "Sofia")


def test_quakes_across_the_border_say_so(service, ctx):
    out = BG.bg_quakes(ctx, now=NOW)
    lines = out.splitlines()
    assert "(outside Bulgaria)" not in lines[1]  # near Pernik
    assert "(outside Bulgaria)" in lines[2]  # Vrancea, Romania
