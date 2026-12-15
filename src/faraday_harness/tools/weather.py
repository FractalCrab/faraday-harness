"""Harness tool wrapper for the standalone weather module."""

from pathlib import Path

from faraday_harness.integrations.weather import fetch_weather, format_weather
from faraday_harness.tools.registry import tool


@tool(
    "Get current weather and a 1-7 day forecast for a city or 'lat,lon' coordinates "
    "(uses Open-Meteo; no API key required).",
    category="web",
    location="City name or 'lat,lon' coordinates. If the user gave no place, ask; never assume one",
    units="Temperature units: 'celsius' or 'fahrenheit' (default 'celsius')",
    days="Number of forecast days, 1-7 (default 1)",
)
def get_weather(root: Path, location: str, units: str = "celsius", days: int = 1) -> str:
    report = fetch_weather(location, units=units, days=days)
    return format_weather(report)
