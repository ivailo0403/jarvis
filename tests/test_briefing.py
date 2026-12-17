"""Weather (with the weather service stood in for) and the daily briefing."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import pytest

from jarvis import reminders as R
from jarvis.config import DEFAULTS
from jarvis.tools import ToolContext, build_registry
from jarvis.tools import briefing as B

PLACE = {"name": "Sofia", "country": "Bulgaria", "country_code": "BG", "latitude": 42.7, "longitude": 23.3}
FORECAST = {
    "current": {"temperature_2m": 3.4, "apparent_temperature": -0.6, "weather_code": 3, "wind_speed_10m": 11.2},
    "daily": {"time": ["2026-12-17", "2026-12-18", "2026-12-19"], "temperature_2m_min": [-2.1, -1, 0],
              "temperature_2m_max": [5.2, 6, 4], "precipitation_probability_max": [40, 0, 85], "weather_code": [61, 1, 71],
              "sunrise": ["2026-12-17T07:48"], "sunset": ["2026-12-17T16:52"]},
}


@pytest.fixture
def service(monkeypatch):
    asked = []

    def fake_get(url, query):
        asked.append((url, query))
        if url == B.GEO:
            if query["name"] == "Nowhere":
                return {}
            other = {**PLACE, "country": "United States", "country_code": "US", "admin1": "Ohio"}
            return {"results": [other, PLACE]}
        return FORECAST

    B._PLACES.clear()
    monkeypatch.setattr(B, "_get", fake_get)
    return asked


@pytest.fixture
def ctx(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = {**DEFAULTS, "user": {"name": "Ivo"}, "briefing": {"location": "Sofia, Bulgaria"}}
    return ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp_path / "data", cfg=cfg)


def test_weather_for_a_place_and_for_home(service, ctx):
    out = B.weather(ctx, "Sofia, BG")
    assert out.startswith("Sofia, Bulgaria now: 3°C, feels like -1°C, overcast, wind 11 km/h.")
    assert re.search(r"Today \(\w{3} \d+ \w{3}\): -2 to 5°C, light rain, 40% chance of rain\.", out)
    assert re.search(r"Tomorrow \(\w{3} \d+ \w{3}\): -1 to 6°C, mostly clear\.", out)
    assert re.search(r"Saturday \(Sat \d+ \w{3}\): 0 to 4°C, light snow, 85% chance of rain\.", out)
    assert "Sunrise 07:48, sunset 16:52." in out
    assert B.weather(ctx).startswith("Sofia, Bulgaria now")  # home from the config
    assert sum(1 for u, _ in service if u == B.GEO) == 2  # each name looked up once
    assert B.weather(ctx, "Nowhere") == "ERROR: I couldn't find a place called 'Nowhere'."
    no_home = ToolContext(workspace=ctx.workspace, allowed_roots=[ctx.workspace], data_dir=ctx.data_dir, cfg=DEFAULTS)
    assert B.weather(no_home).startswith("ERROR: which place?")


def test_weather_service_down_is_said_plainly(monkeypatch, ctx):
    def down(url, query):
        raise B.WeatherError("the weather service didn't answer (ConnectError)")

    B._PLACES.clear()
    monkeypatch.setattr(B, "_get", down)
    assert B.weather(ctx, "Sofia") == "ERROR: the weather service didn't answer (ConnectError)."


def test_briefing_has_date_weather_and_today(service, ctx):
    now = dt.datetime.now().replace(hour=7, minute=0, second=0, microsecond=0)
    box = R.store(ctx)
    box.add(now.replace(hour=18, minute=30), "call the bank")
    box.add(now + dt.timedelta(days=1), "tomorrow's thing")
    text = B.compose(ctx.cfg, ctx.data_dir, now)
    assert text.startswith(f"Good morning, Ivo. It's {now:%A} the ")
    assert "Outside it's 3 degrees and overcast, -2 to 5 today, with a 40% chance of rain." in text
    assert text.endswith("Coming up today: 18:30 call the bank.") and "tomorrow's thing" not in text
    assert B._nth(1) == "1st" and B._nth(12) == "12th" and B._nth(23) == "23rd"


def test_briefing_can_be_set_to_come_by_itself(service, ctx):
    reg = build_registry(DEFAULTS)
    assert {"weather", "briefing"} <= set(reg.tools)
    out = reg.get("briefing").func(ctx, when="6:30", repeat="weekdays")
    assert out.startswith("Briefing set for 06:30") and out.endswith(", then weekdays.")
    item = R.store(ctx).items()[0]
    assert item["kind"] == "briefing" and item["repeat"] == "weekdays"
    now = reg.get("briefing").func(ctx)
    assert now.startswith("Good ") and "Nothing is set for the rest of today." in now  # the briefing itself isn't listed
