"""Tests for the standalone, cross-platform weather module and harness tool."""

import io
import json
import urllib.error
import urllib.parse

import pytest

from faraday_harness import tools
from faraday_harness.config import Config
from faraday_harness.integrations import weather

GEOCODE_TOKYO = {
    "results": [
        {
            "name": "Tokyo",
            "latitude": 35.6895,
            "longitude": 139.6917,
            "admin1": "Tokyo",
            "country": "Japan",
        }
    ]
}

FORECAST_SAMPLE = {
    "timezone": "Asia/Tokyo",
    "current_units": {
        "temperature_2m": "°C",
        "relative_humidity_2m": "%",
        "apparent_temperature": "°C",
        "precipitation": "mm",
        "wind_speed_10m": "km/h",
    },
    "current": {
        "time": "2026-12-14T12:00",
        "temperature_2m": 12.5,
        "relative_humidity_2m": 55,
        "apparent_temperature": 11.0,
        "precipitation": 0.0,
        "weather_code": 2,
        "wind_speed_10m": 14.2,
    },
    "daily": {
        "time": ["2026-12-14", "2026-12-15"],
        "weather_code": [2, 61],
        "temperature_2m_max": [15.0, 13.5],
        "temperature_2m_min": [6.0, 5.2],
        "precipitation_probability_max": [10, 80],
    },
}


class _FakeResponse:
    def __init__(self, payload: dict):
        self._data = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _install_mock_api(monkeypatch, *, geocode_data=GEOCODE_TOKYO, forecast_data=FORECAST_SAMPLE):
    calls: list[tuple[str, dict[str, list[str]]]] = []

    def fake_urlopen(request, timeout=15):
        parsed = urllib.parse.urlparse(request.full_url)
        params = urllib.parse.parse_qs(parsed.query)
        calls.append((parsed.path, params))
        if "search" in parsed.path:
            return _FakeResponse(geocode_data)
        return _FakeResponse(forecast_data)

    monkeypatch.setattr(weather.urllib.request, "urlopen", fake_urlopen)
    return calls


def test_fetch_and_format_city_weather(monkeypatch):
    calls = _install_mock_api(monkeypatch)
    report = weather.fetch_weather("Tokyo", units="celsius", days=2)
    text = weather.format_weather(report)

    assert len(calls) == 2
    assert calls[0][1]["name"] == ["Tokyo"]
    assert calls[1][1]["forecast_days"] == ["2"]
    assert "Tokyo, Japan (Asia/Tokyo)" in text
    assert "Partly cloudy" in text
    assert "12.5°C (feels like 11.0°C)" in text
    assert "2026-12-15: Slight rain, 5.2..13.5°C, precip 80%" in text


def test_direct_coordinates_skip_geocoding(monkeypatch):
    calls = _install_mock_api(monkeypatch)
    report = weather.fetch_weather("35.6895, 139.6917", units="fahrenheit", days=1)

    assert len(calls) == 1  # only forecast call, no geocoding call
    assert calls[0][1]["temperature_unit"] == ["fahrenheit"]
    assert calls[0][1]["wind_speed_unit"] == ["mph"]
    assert report.location.latitude == pytest.approx(35.6895)


def test_weather_validation_and_errors(monkeypatch):
    with pytest.raises(weather.WeatherError, match="empty"):
        weather.resolve_location("   ")
    with pytest.raises(weather.WeatherError, match="out of range"):
        weather.resolve_location("99.0, 200.0")
    with pytest.raises(weather.WeatherError, match="Units must be"):
        weather.fetch_weather("Tokyo", units="kelvin")

    _install_mock_api(monkeypatch, geocode_data={})
    with pytest.raises(weather.WeatherError, match="Location not found"):
        weather.fetch_weather("Nowhereville")

    def failing_urlopen(request, timeout=15):
        raise urllib.error.HTTPError(request.full_url, 503, "down", {}, io.BytesIO(b"busy"))

    monkeypatch.setattr(weather.urllib.request, "urlopen", failing_urlopen)
    with pytest.raises(weather.WeatherError, match="HTTP 503"):
        weather.fetch_weather("35.0,139.0")


def test_standalone_cli_without_groq_key(monkeypatch, capsys):
    monkeypatch.delenv("GROQ_MY_API_KEY", raising=False)
    _install_mock_api(monkeypatch)
    exit_code = weather.main(["Tokyo", "--days", "2"])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert "Tokyo, Japan" in captured.out
    assert "Slight rain" in captured.out


def test_harness_get_weather_tool(tmp_path, monkeypatch):
    _install_mock_api(monkeypatch)
    config = Config(api_key="k", root=tmp_path, read_only=True)
    result = tools.run(
        config,
        "get_weather",
        json.dumps({"location": "Tokyo", "days": "2"}),
        approve=lambda *a, **kw: pytest.fail("get_weather should not require approval"),
        started=lambda *a: None,
    )
    assert "Tokyo, Japan" in result
    assert "12.5°C" in result
    assert "2026-12-15: Slight rain" in result
