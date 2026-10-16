"""
Sun and shadow logic for Sun Trap.

Kept separate from the views so the same functions can be reused later by the
REST API, WebSocket consumers (CA2) and tests.

How shadows are calculated
--------------------------
1. Work out the sun's elevation (height in the sky) and azimuth (compass
   direction) for a given date and time in Dublin, using the astral library.
2. A building of height h casts a shadow of length h / tan(elevation),
   pointing directly away from the sun.
3. In PostGIS, each footprint is converted to Irish Transverse Mercator
   (EPSG:2157) so we can work in metres, copied and shifted along the shadow
   direction (ST_Translate), and the original and shifted shapes are wrapped
   together (ST_ConvexHull). That hull is the shadow polygon.

Known simplification: the convex hull slightly over-estimates shadows for
L-shaped or U-shaped buildings. Good enough for this scale; noted in the README.
"""
import json
import math
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from astral import Observer
from astral.sun import azimuth, elevation
from django.db import connection

DUBLIN_TZ = ZoneInfo("Europe/Dublin")

# Observer location: Trinity College, centre of the demo area
DUBLIN = Observer(latitude=53.3438, longitude=-6.2546)

# Demo area (west, south, east, north) in WGS84
DEFAULT_BBOX = (-6.2700, 53.3360, -6.2480, 53.3490)

# Metric coordinate system for Ireland, so lengths and areas are in metres
IRISH_GRID_SRID = 2157

# When the sun is very low, shadows become hundreds of metres long.
# Capping them keeps the maths sensible and the map readable.
MAX_SHADOW_LENGTH_M = 400

# Below this elevation we treat it as night: everything is in shade.
MIN_SUN_ELEVATION_DEG = 1.0


@dataclass
class SunPosition:
    when: datetime
    elevation: float  # degrees above the horizon
    azimuth: float    # degrees clockwise from north

    @property
    def is_up(self):
        return self.elevation > MIN_SUN_ELEVATION_DEG

    def shadow_params(self):
        """
        Numbers PostGIS needs to shift each building into its shadow.

        length_per_metre: shadow length for each metre of building height
        ux, uy: unit vector pointing away from the sun (x = east, y = north)
        """
        length_per_metre = 1 / math.tan(math.radians(self.elevation))
        away_from_sun = math.radians(self.azimuth + 180)
        return {
            "length_per_metre": length_per_metre,
            "ux": math.sin(away_from_sun),
            "uy": math.cos(away_from_sun),
            "max_length": MAX_SHADOW_LENGTH_M,
        }

    def as_dict(self):
        return {
            "time": self.when.isoformat(),
            "elevation": round(self.elevation, 1),
            "azimuth": round(self.azimuth, 1),
            "is_up": self.is_up,
        }


def to_dublin_time(when=None):
    """Use now if no time is given, and treat naive datetimes as Dublin local time."""
    if when is None:
        return datetime.now(DUBLIN_TZ)
    if when.tzinfo is None:
        return when.replace(tzinfo=DUBLIN_TZ)
    return when.astimezone(DUBLIN_TZ)


def sun_position(when=None):
    when = to_dublin_time(when)
    return SunPosition(
        when=when,
        elevation=elevation(DUBLIN, when),
        azimuth=azimuth(DUBLIN, when),
    )


# SQL shared by the queries below. It builds one shadow polygon per building
# inside the bounding box. The && operator uses the GiST spatial index, so
# buildings outside the box are skipped without any geometry maths.
SHADOWS_CTE = f"""
shadows AS (
    SELECT
        b.id,
        b.height_m,
        ST_Transform(b.footprint, {IRISH_GRID_SRID}) AS footprint,
        ST_ConvexHull(ST_Collect(
            ST_Transform(b.footprint, {IRISH_GRID_SRID}),
            ST_Translate(
                ST_Transform(b.footprint, {IRISH_GRID_SRID}),
                LEAST(b.height_m * %(length_per_metre)s, %(max_length)s) * %(ux)s,
                LEAST(b.height_m * %(length_per_metre)s, %(max_length)s) * %(uy)s
            )
        )) AS geom
    FROM shade_building b
    WHERE b.footprint && ST_Expand(
        ST_MakeEnvelope(%(west)s, %(south)s, %(east)s, %(north)s, 4326),
        0.004  -- roughly 300-400m, so shadows cast in from just outside are included
    )
)
"""


def _query_params(sun, bbox):
    west, south, east, north = bbox
    return {**sun.shadow_params(), "west": west, "south": south, "east": east, "north": north}


def shadow_features(when=None, bbox=DEFAULT_BBOX):
    """All building shadows in the bounding box, as a GeoJSON FeatureCollection."""
    sun = sun_position(when)
    collection = {"type": "FeatureCollection", "sun": sun.as_dict(), "features": []}

    if not sun.is_up:
        return collection  # night: no individual shadows, the map shows night mode

    sql = f"""
        WITH {SHADOWS_CTE}
        SELECT id, height_m, ST_AsGeoJSON(ST_Transform(geom, 4326), 6)
        FROM shadows
    """
    with connection.cursor() as cursor:
        cursor.execute(sql, _query_params(sun, bbox))
        for building_id, height_m, geometry in cursor.fetchall():
            collection["features"].append({
                "type": "Feature",
                "geometry": json.loads(geometry),
                "properties": {"building_id": building_id, "height_m": height_m},
            })

    return collection


def spots_with_sun(when=None, bbox=DEFAULT_BBOX):
    """
    Every spot in the bounding box, flagged in_sun True or False.

    A spot is in shade if any building's shadow covers it. OSM often places
    pubs and cafés as a point inside their own building, so the building that
    contains the spot is ignored. Otherwise every pub would be "in shade"
    from its own roof.
    """
    sun = sun_position(when)
    west, south, east, north = bbox

    if not sun.is_up:
        sql = """
            SELECT id, name, category, ST_X(location), ST_Y(location), FALSE
            FROM shade_spot
            WHERE location && ST_MakeEnvelope(%(west)s, %(south)s, %(east)s, %(north)s, 4326)
        """
        params = {"west": west, "south": south, "east": east, "north": north}
    else:
        sql = f"""
            WITH {SHADOWS_CTE}
            SELECT
                s.id, s.name, s.category,
                ST_X(s.location), ST_Y(s.location),
                NOT EXISTS (
                    SELECT 1 FROM shadows sh
                    WHERE ST_Intersects(sh.geom, ST_Transform(s.location, {IRISH_GRID_SRID}))
                      AND NOT ST_Contains(sh.footprint, ST_Transform(s.location, {IRISH_GRID_SRID}))
                ) AS in_sun
            FROM shade_spot s
            WHERE s.location && ST_MakeEnvelope(%(west)s, %(south)s, %(east)s, %(north)s, 4326)
        """
        params = _query_params(sun, bbox)

    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return [
            {"id": row[0], "name": row[1], "category": row[2], "lon": row[3], "lat": row[4], "in_sun": row[5]}
            for row in cursor.fetchall()
        ]