"""Cross-platform, Groq-independent weather lookup using Open-Meteo (stdlib only).

Works on macOS, Linux, and Windows with Python >=3.11 and requires no API key.
Can be imported directly or run from the command line:

    python -m faraday_harness.integrations.weather "Tokyo" --days 3 --units fahrenheit
"""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
DEFAULT_TIMEOUT = 15
USER_AGENT = "weather-tool/1.0"

_COORDS_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")

WMO_CODES: dict[int, str] = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    56: "Light freezing drizzle",
    57: "Dense freezing drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Heavy freezing rain",
    71: "Slight snow",
    73: "Moderate snow",
    75: "Heavy snow",
    77: "Snow grains",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    85: "Slight snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}


class WeatherError(Exception):
    """Raised when a location cannot be resolved or the weather service fails."""


@dataclass
class Location:
    name: str
    latitude: float
    longitude: float
    region: str = ""
    country: str = ""

    @property
    def label(self) -> str:
        parts = [p for p in (self.name, self.region, self.country) if p and p != self.name]
        return ", ".join([self.name, *parts])


@dataclass
class DayForecast:
    date: str
    condition: str
    temp_min: float | None
    temp_max: float | None
    precip_probability: int | None


@dataclass
class WeatherReport:
    location: Location
    timezone: str
    observed_at: str
    condition: str
    temperature: float
    feels_like: float
    humidity: int | None
    wind_speed: float | None
    precipitation: float | None
    temp_unit: str
    wind_unit: str
    precip_unit: str
    daily: list[DayForecast] = field(default_factory=list)


def describe_wmo(code: int | None) -> str:
    if code is None:
        return "Unknown"
    return WMO_CODES.get(int(code), f"Weather code {code}")


def _get_json(url: str, params: dict[str, str | int | float], timeout: float = DEFAULT_TIMEOUT):
    query = urllib.parse.urlencode(params)
    request = urllib.request.Request(
        f"{url}?{query}",
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")[:200]
        raise WeatherError(f"Weather API returned HTTP {e.code}: {detail}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise WeatherError(f"Could not reach weather service: {e}") from None
    except ValueError as e:
        raise WeatherError(f"Invalid response from weather service: {e}") from None


def resolve_location(
    query: str,
    *,
    geocode_url: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> Location:
    """Resolve a city/place name or 'lat,lon' pair into a Location."""
    cleaned = query.strip()
    if not cleaned:
        raise WeatherError("Location must not be empty.")

    if match := _COORDS_RE.match(cleaned):
        lat, lon = float(match[1]), float(match[2])
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise WeatherError(f"Coordinates out of range: {lat}, {lon}")
        return Location(name=f"{lat:.4f}, {lon:.4f}", latitude=lat, longitude=lon)

    endpoint = geocode_url or os.environ.get("WEATHER_GEOCODE_URL") or GEOCODE_URL
    data = _get_json(
        endpoint,
        {"name": cleaned, "count": 1, "language": "en", "format": "json"},
        timeout=timeout,
    )
    results = data.get("results") or []
    if not results:
        raise WeatherError(f"Location not found: {cleaned!r}")
    top = results[0]
    return Location(
        name=str(top.get("name", cleaned)),
        latitude=float(top["latitude"]),
        longitude=float(top["longitude"]),
        region=str(top.get("admin1") or ""),
        country=str(top.get("country") or ""),
    )


def _normalize_units(units: str) -> tuple[str, str]:
    lower = units.strip().lower()
    if lower in ("c", "celsius", "metric"):
        return "celsius", "kmh"
    if lower in ("f", "fahrenheit", "imperial"):
        return "fahrenheit", "mph"
    raise WeatherError(f"Units must be 'celsius' (metric) or 'fahrenheit' (imperial), got {units!r}")


def fetch_weather(
    location: str,
    *,
    units: str = "celsius",
    days: int = 1,
    geocode_url: str | None = None,
    forecast_url: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> WeatherReport:
    """Fetch current weather and optional daily forecast (1-7 days) for a location."""
    temp_unit_param, wind_unit_param = _normalize_units(units)
    forecast_days = max(1, min(int(days), 7))
    place = resolve_location(location, geocode_url=geocode_url, timeout=timeout)

    endpoint = forecast_url or os.environ.get("WEATHER_FORECAST_URL") or FORECAST_URL
    data = _get_json(
        endpoint,
        {
            "latitude": place.latitude,
            "longitude": place.longitude,
            "current": (
                "temperature_2m,relative_humidity_2m,apparent_temperature,"
                "precipitation,weather_code,wind_speed_10m"
            ),
            "daily": (
                "weather_code,temperature_2m_max,temperature_2m_min,"
                "precipitation_probability_max"
            ),
            "temperature_unit": temp_unit_param,
            "wind_speed_unit": wind_unit_param,
            "timezone": "auto",
            "forecast_days": forecast_days,
        },
        timeout=timeout,
    )

    current = data.get("current") or {}
    current_units = data.get("current_units") or {}
    if "temperature_2m" not in current:
        raise WeatherError("Weather service response did not include current conditions.")

    daily_raw = data.get("daily") or {}
    dates = daily_raw.get("time") or []
    codes = daily_raw.get("weather_code") or []
    highs = daily_raw.get("temperature_2m_max") or []
    lows = daily_raw.get("temperature_2m_min") or []
    probs = daily_raw.get("precipitation_probability_max") or []

    daily: list[DayForecast] = []
    for idx, date in enumerate(dates[:forecast_days]):
        daily.append(
            DayForecast(
                date=str(date),
                condition=describe_wmo(codes[idx] if idx < len(codes) else None),
                temp_min=lows[idx] if idx < len(lows) else None,
                temp_max=highs[idx] if idx < len(highs) else None,
                precip_probability=probs[idx] if idx < len(probs) else None,
            )
        )

    return WeatherReport(
        location=place,
        timezone=str(data.get("timezone") or "UTC"),
        observed_at=str(current.get("time") or ""),
        condition=describe_wmo(current.get("weather_code")),
        temperature=float(current["temperature_2m"]),
        feels_like=float(current.get("apparent_temperature", current["temperature_2m"])),
        humidity=current.get("relative_humidity_2m"),
        wind_speed=current.get("wind_speed_10m"),
        precipitation=current.get("precipitation"),
        temp_unit=str(current_units.get("temperature_2m") or ("°F" if temp_unit_param == "fahrenheit" else "°C")),
        wind_unit=str(current_units.get("wind_speed_10m") or ("mph" if wind_unit_param == "mph" else "km/h")),
        precip_unit=str(current_units.get("precipitation") or "mm"),
        daily=daily,
    )


def format_weather(report: WeatherReport) -> str:
    """Format a WeatherReport as concise, human- and LLM-readable text."""
    t_unit = report.temp_unit
    lines = [
        f"Weather for {report.location.label} ({report.timezone}):",
        f"  Condition:   {report.condition}",
        f"  Temperature: {report.temperature:.1f}{t_unit} (feels like {report.feels_like:.1f}{t_unit})",
    ]
    if report.humidity is not None:
        lines.append(f"  Humidity:    {report.humidity}%")
    if report.wind_speed is not None:
        lines.append(f"  Wind:        {report.wind_speed:.1f} {report.wind_unit}")
    if report.precipitation is not None:
        lines.append(f"  Precip:      {report.precipitation:.1f} {report.precip_unit}")
    if report.observed_at:
        lines.append(f"  Observed:    {report.observed_at}")

    if report.daily:
        lines.append("Forecast:")
        for day in report.daily:
            temp_range = (
                f"{day.temp_min:.1f}..{day.temp_max:.1f}{t_unit}"
                if day.temp_min is not None and day.temp_max is not None
                else "n/a"
            )
            rain = (
                f", precip {day.precip_probability}%"
                if day.precip_probability is not None
                else ""
            )
            lines.append(f"  {day.date}: {day.condition}, {temp_range}{rain}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="weather",
        description="Look up current weather and forecast using Open-Meteo (no API key needed).",
    )
    parser.add_argument("location", nargs="+", help="City name (e.g. 'Tokyo') or 'lat,lon'")
    parser.add_argument(
        "-u",
        "--units",
        default="celsius",
        choices=("celsius", "fahrenheit", "metric", "imperial"),
        help="Temperature/wind units (default: celsius)",
    )
    parser.add_argument(
        "-d", "--days", type=int, default=1, help="Forecast days, 1-7 (default: 1)"
    )
    args = parser.parse_args(argv)
    try:
        report = fetch_weather(" ".join(args.location), units=args.units, days=args.days)
    except WeatherError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    print(format_weather(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
