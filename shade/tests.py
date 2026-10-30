"""
Automated tests for Sun Trap.

Run them with:
    docker compose exec web python manage.py test shade

Django creates a separate, empty test database (with PostGIS and pgRouting),
runs every test against it, then deletes it. Your real data is never touched.

Each test builds a tiny, made-up scene near Trinity College where the right
answer is known in advance, then checks the app gets that answer.
"""
from datetime import datetime

from django.contrib.auth.models import User
from django.contrib.gis.geos import LineString, Point, Polygon
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from .models import Building, Spot, Stroll, Walkway
from .services import (
    metric_length,
    spots_with_sun,
    stroll_sunshine,
    sun_position,
    walking_route,
)

# 3pm on midsummer's day: the sun is 55° up, in the south-west (azimuth ~220°),
# so shadows point north-east.
MIDSUMMER_3PM = datetime(2027, 6, 21, 15, 0)
MIDNIGHT = datetime(2027, 6, 21, 0, 30)

# Origin of the test scene (Trinity College), and helpers to place things
# a given number of metres east (dx) and north (dy) of it.
LON0, LAT0 = -6.2546, 53.3438
M_PER_DEG_LAT = 111_320
M_PER_DEG_LON = 66_520          # at Dublin's latitude


def at(dx, dy):
    """(lon, lat) of a point dx metres east and dy metres north of the origin."""
    return (LON0 + dx / M_PER_DEG_LON, LAT0 + dy / M_PER_DEG_LAT)


def square(x0, y0, x1, y1):
    """A rectangular footprint between two corners, in metres from the origin."""
    (w, s), (e, n) = at(x0, y0), at(x1, y1)
    return Polygon.from_bbox((w, s, e, n))


def make_spot(name, dx, dy, owner=None):
    return Spot.objects.create(name=name, category="bench", location=Point(*at(dx, dy), srid=4326), created_by=owner)


def spot_feature(dx, dy, name="Test bench", category="bench"):
    """A spot in the GeoJSON format the API expects."""
    lon, lat = at(dx, dy)
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
        "properties": {"name": name, "category": category},
    }


# ---------------------------------------------------------------------------
# 1. Sun position
# ---------------------------------------------------------------------------

class SunPositionTests(TestCase):

    def test_midsummer_afternoon_matches_known_values(self):
        sun = sun_position(MIDSUMMER_3PM)
        self.assertAlmostEqual(sun.elevation, 55.3, delta=0.5)
        self.assertAlmostEqual(sun.azimuth, 219.6, delta=0.5)   # south-west
        self.assertTrue(sun.is_up)

    def test_sun_is_down_at_night(self):
        self.assertFalse(sun_position(MIDNIGHT).is_up)

    def test_shadows_point_away_from_the_sun(self):
        # Sun in the south-west, so the shadow direction should be north-east:
        # positive x (east) and positive y (north).
        params = sun_position(MIDSUMMER_3PM).shadow_params()
        self.assertGreater(params["ux"], 0)
        self.assertGreater(params["uy"], 0)
