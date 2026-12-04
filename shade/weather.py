"""
The weather: is the sky clear enough for the sun to reach the sunny spots?

Sun Trap works out where the sun *could* reach. Cloud decides whether it actually
does. This module asks Open-Meteo (https://open-meteo.com, free, no key needed) for
Dublin's hourly forecast: how cloudy the sky is and how many minutes of sunshine
each hour should get.

Each day's forecast is kept in Django's cache for 30 minutes, so the map's many
requests (every slider move, every visitor) share one call to Open-Meteo.

Open-Meteo only has forecasts from about three months ago to about two weeks ahead.
For other dates, or if Open-Meteo doesn't answer, the result says the forecast isn't
available and the rest of Sun Trap carries on without it.
"""
from datetime import date, timedelta

import requests
from django.core.cache import cache

from .services import DUBLIN, to_dublin_time

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
DAYS_BACK = 90        # Open-Meteo keeps about 92 days of past forecasts
DAYS_AHEAD = 15       # and forecasts 16 days ahead (today + 15)
CACHE_SECONDS = 30 * 60        # forecasts are updated hourly
FAILED_CACHE_SECONDS = 5 * 60  # if Open-Meteo is down, don't ask again on every request
TIMEOUT_SECONDS = 5

OUT_OF_RANGE = "No forecast for this date. Forecasts cover the last three months and the next two weeks."
UNAVAILABLE = "The weather forecast isn't available right now."


def sky_label(cloud_cover):
    """A few words for how cloudy the sky is (cloud cover in %)."""
    if cloud_cover < 20:
        return "Clear skies"
    if cloud_cover < 50:
        return "Partly cloudy"
    if cloud_cover < 85:
        return "Mostly cloudy"
    return "Overcast"


def in_forecast_range(day, today=None):
    today = today or to_dublin_time().date()
    return today - timedelta(days=DAYS_BACK) <= day <= today + timedelta(days=DAYS_AHEAD)


def day_forecast(day: date):
    """
    The hourly forecast for one day in Dublin, as
        {"available": True, "message": None, "hours": [{"hour": 0, "cloud_cover": 87, ...}, ...]}
    or, when there's none, {"available": False, "message": "...", "hours": []}.
    """
    if not in_forecast_range(day):
        return {"available": False, "message": OUT_OF_RANGE, "hours": []}

    key = f"weather:{day.isoformat()}"
    cached = cache.get(key)
    if cached is not None:
        return cached

    try:
        response = requests.get(
            FORECAST_URL,
            params={
                "latitude": DUBLIN.latitude,
                "longitude": DUBLIN.longitude,
                "hourly": "cloud_cover,sunshine_duration",
                "timezone": "Europe/Dublin",
                "start_date": day.isoformat(),
                "end_date": day.isoformat(),
            },
            timeout=TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        hourly = response.json()["hourly"]
        hours = [
            {
                "hour": int(time[11:13]),                       # "2026-12-04T15:00" -> 15
                "cloud_cover": round(cloud),
                "sunshine_minutes": round((sunshine or 0) / 60),  # Open-Meteo gives seconds
                "sky": sky_label(cloud),
            }
            for time, cloud, sunshine in zip(hourly["time"], hourly["cloud_cover"], hourly["sunshine_duration"])
            if cloud is not None
        ]
    except (requests.RequestException, KeyError, TypeError, ValueError):
        result = {"available": False, "message": UNAVAILABLE, "hours": []}
        cache.set(key, result, FAILED_CACHE_SECONDS)
        return result

    result = {"available": bool(hours), "message": None if hours else UNAVAILABLE, "hours": hours}
    cache.set(key, result, CACHE_SECONDS)
    return result


def weather_at(when=None):
    """The day's forecast plus the hour that contains `when` (Dublin time, default now)."""
    when = to_dublin_time(when)
    forecast = day_forecast(when.date())
    this_hour = next((h for h in forecast["hours"] if h["hour"] == when.hour), None)
    return {
        "date": when.date().isoformat(),
        "time": when.isoformat(),
        **forecast,
        "this_hour": this_hour,
        "source": "Open-Meteo.com",
    }


def _to_minutes(hhmm):
    hours, minutes = hhmm.split(":")
    return int(hours) * 60 + int(minutes)


def weather_for_windows(windows, day):
    """
    Adds the forecast to each sunny window from services.spot_sun_windows:
        "weather": {"cloud_cover": 20, "sky": "Partly cloudy", "sunshine_minutes": 110}
    Cloud cover is the average over the window's hours (weighted by how much of each
    hour the window covers); sunshine_minutes is Open-Meteo's sunshine for those parts
    of the hours. "weather" is None when there's no forecast for the day.
    Returns (windows, forecast_available, message).
    """
    forecast = day_forecast(day)
    if not forecast["available"]:
        return [{**w, "weather": None} for w in windows], False, forecast["message"]

    by_hour = {h["hour"]: h for h in forecast["hours"]}
    result = []
    for w in windows:
        start, end = _to_minutes(w["start"]), _to_minutes(w["end"])
        covered = cloud = sunshine = 0
        for hour in range(start // 60, (end - 1) // 60 + 1):
            h = by_hour.get(hour)
            overlap = min(end, hour * 60 + 60) - max(start, hour * 60)   # minutes of this hour in the window
            if not h or overlap <= 0:
                continue
            covered += overlap
            cloud += h["cloud_cover"] * overlap
            sunshine += h["sunshine_minutes"] * overlap / 60
        weather = None
        if covered:
            average = cloud / covered
            weather = {"cloud_cover": round(average), "sky": sky_label(average), "sunshine_minutes": round(sunshine)}
        result.append({**w, "weather": weather})
    return result, True, None
