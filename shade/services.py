"""
Sun and shadow logic for Sun Trap.

Kept separate from the views so the same functions can be reused by the
REST API, WebSocket consumers (CA2) and tests. Every function that returns map
data returns GeoJSON, so the views can pass it straight to Leaflet.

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
from astral.sun import azimuth, elevation, sun as sun_events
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


def sun_times(day=None):
    """Sunrise, solar noon and sunset in Dublin for a given day (used for the time slider's range)."""
    day = day or to_dublin_time().date()
    if isinstance(day, datetime):
        day = day.date()
    events = sun_events(DUBLIN, date=day, tzinfo=DUBLIN_TZ)
    return {
        "date": day.isoformat(),
        "sunrise": events["sunrise"].isoformat(),
        "noon": events["noon"].isoformat(),
        "sunset": events["sunset"].isoformat(),
    }


def bbox_around(lon, lat, radius_m):
    """A (west, south, east, north) box of roughly radius_m around a point."""
    dlat = radius_m / 111_320
    dlon = radius_m / (111_320 * math.cos(math.radians(lat)))
    return (lon - dlon, lat - dlat, lon + dlon, lat + dlat)


def metric_length(geom):
    """Length of a WGS84 geometry in metres."""
    if geom.srid is None:
        geom.srid = 4326
    return geom.transform(IRISH_GRID_SRID, clone=True).length


# ---------------------------------------------------------------------------
# SQL building blocks
# ---------------------------------------------------------------------------

# One shadow polygon per building near the bounding box. The && operator uses
# the GiST spatial index, so buildings far away are skipped without any
# geometry maths. MATERIALIZED makes Postgres calculate the shadows once,
# rather than again for every spot it checks.
SHADOWS_CTE = f"""
shadows AS MATERIALIZED (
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

# True when spot "s" is not covered by any shadow. OSM often places pubs and
# cafés as a point inside their own building, so the building that contains
# the spot is ignored. Otherwise every pub would be "in shade" from its own roof.
SPOT_IN_SUN_SQL = f"""
NOT EXISTS (
    SELECT 1 FROM shadows sh
    WHERE ST_Intersects(sh.geom, ST_Transform(s.location, {IRISH_GRID_SRID}))
      AND NOT ST_Contains(sh.footprint, ST_Transform(s.location, {IRISH_GRID_SRID}))
)
"""

IN_BBOX_SQL = "s.location && ST_MakeEnvelope(%(west)s, %(south)s, %(east)s, %(north)s, 4326)"


def _query_params(sun, bbox):
    west, south, east, north = bbox
    params = {"west": west, "south": south, "east": east, "north": north}
    if sun.is_up:
        params.update(sun.shadow_params())
    return params


def _fetch(sql, params):
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        return cursor.fetchall()


def _spot_feature(spot_id, name, category, lon, lat, **properties):
    return {
        "type": "Feature",
        "id": spot_id,
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
        "properties": {"name": name, "category": category, **properties},
    }


# ---------------------------------------------------------------------------
# Public functions used by the API
# ---------------------------------------------------------------------------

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
    for building_id, height_m, geometry in _fetch(sql, _query_params(sun, bbox)):
        collection["features"].append({
            "type": "Feature",
            "geometry": json.loads(geometry),
            "properties": {"building_id": building_id, "height_m": height_m},
        })
    return collection


def spots_with_sun(when=None, bbox=DEFAULT_BBOX):
    """Every spot in the bounding box with an in_sun flag (and who added it), as GeoJSON."""
    sun = sun_position(when)

    if sun.is_up:
        sql = f"""
            WITH {SHADOWS_CTE}
            SELECT s.id, s.name, s.category, ST_X(s.location), ST_Y(s.location), {SPOT_IN_SUN_SQL},
                   u.username, s.description
            FROM shade_spot s
            LEFT JOIN auth_user u ON u.id = s.created_by_id
            WHERE {IN_BBOX_SQL}
        """
    else:
        sql = f"""
            SELECT s.id, s.name, s.category, ST_X(s.location), ST_Y(s.location), FALSE,
                   u.username, s.description
            FROM shade_spot s
            LEFT JOIN auth_user u ON u.id = s.created_by_id
            WHERE {IN_BBOX_SQL}
        """

    rows = _fetch(sql, _query_params(sun, bbox))
    features = [
        _spot_feature(*row[:5], in_sun=row[5], created_by=row[6], description=row[7])
        for row in rows
    ]
    return {
        "type": "FeatureCollection",
        "sun": sun.as_dict(),
        "summary": {"total": len(features), "in_sun": sum(f["properties"]["in_sun"] for f in features)},
        "features": features,
    }


def nearest_sunny_spots(lon, lat, when=None, radius_m=800, limit=5):
    """
    The closest spots to a point that are in the sun right now, nearest first.
    Uses ST_DWithin for the radius search and ST_Distance to rank, both in metres.
    """
    sun = sun_position(when)
    collection = {"type": "FeatureCollection", "sun": sun.as_dict(), "features": []}
    if not sun.is_up:
        return collection

    params = {
        **_query_params(sun, bbox_around(lon, lat, radius_m)),
        "lon": lon, "lat": lat, "radius": radius_m, "limit": limit,
    }
    sql = f"""
        WITH {SHADOWS_CTE},
        here AS (
            SELECT ST_Transform(ST_SetSRID(ST_MakePoint(%(lon)s, %(lat)s), 4326), {IRISH_GRID_SRID}) AS g
        )
        SELECT s.id, s.name, s.category, ST_X(s.location), ST_Y(s.location),
               ST_Distance(ST_Transform(s.location, {IRISH_GRID_SRID}), here.g) AS distance_m
        FROM shade_spot s, here
        WHERE {IN_BBOX_SQL}
          AND ST_DWithin(ST_Transform(s.location, {IRISH_GRID_SRID}), here.g, %(radius)s)
          AND {SPOT_IN_SUN_SQL}
        ORDER BY distance_m
        LIMIT %(limit)s
    """
    for row in _fetch(sql, params):
        collection["features"].append(_spot_feature(*row[:5], distance_m=round(row[5])))
    return collection


def stroll_sunshine(path, when=None):
    """
    How much of a walking route is in the sun.

    Merges the shadows that touch the route (ST_Union), then measures the part
    of the route inside them (ST_Intersection). Returns the numbers plus the
    shaded sections as GeoJSON so the map can colour them.
    """
    if path.srid is None:
        path.srid = 4326
    sun = sun_position(when)
    length_m = metric_length(path)

    if not sun.is_up:
        shaded_m, shaded_geometry = length_m, json.loads(path.geojson)
    else:
        params = {**_query_params(sun, path.extent), "route": path.ewkt}
        sql = f"""
            WITH {SHADOWS_CTE},
            route AS (
                SELECT ST_Transform(ST_GeomFromEWKT(%(route)s), {IRISH_GRID_SRID}) AS g
            ),
            shade AS (
                SELECT ST_Union(sh.geom) AS g
                FROM shadows sh, route r
                WHERE ST_Intersects(sh.geom, r.g)
            )
            SELECT COALESCE(ST_Length(ST_Intersection(r.g, shade.g)), 0),
                   -- keep only the line parts (a route that just touches a shadow gives a point)
                   ST_AsGeoJSON(ST_Transform(ST_CollectionExtract(ST_Intersection(r.g, shade.g), 2), 4326), 6)
            FROM route r, shade
        """
        shaded_m, geometry = _fetch(sql, params)[0]
        shaded_geometry = json.loads(geometry) if geometry else None

    shaded_m = min(shaded_m, length_m)
    return {
        "sun": sun.as_dict(),
        "length_m": round(length_m),
        "sunny_m": round(length_m - shaded_m),
        "shaded_m": round(shaded_m),
        "sunny_percent": round(100 * (length_m - shaded_m) / length_m) if length_m else 0,
        "shaded_geometry": shaded_geometry,
    }
