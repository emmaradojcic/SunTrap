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
L-shaped or U-shaped buildings, so the shadows drawn on the map fill courtyards.
The sun/shade check for spots avoids most of this: it only counts buildings whose
real footprint lies between the spot and the sun (see spots_in_sun).

All the spatial queries are built with the GeoDjango ORM (QuerySets with
Transform, Translate, Distance, dwithin, Exists, Union, Intersection). PostGIS
functions Django doesn't have are declared in geofuncs.py. The exceptions are
pgRouting's functions (pgr_dijkstra, pgr_drivingDistance, pgr_connectedComponents):
Django has no equivalent, and pgRouting only accepts the street network as an
SQL text query.
"""
import json
import math
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from astral import Observer
from astral.sun import azimuth, elevation, sun as sun_events
from django.contrib.gis.db.models import GeometryField, Union
from django.contrib.gis.db.models.functions import (
    AsGeoJSON,
    Distance,
    GeometryDistance,
    Intersection,
    Transform,
    Translate,
)
from django.contrib.gis.geos import LineString, Point, Polygon
from django.core.cache import cache
from django.contrib.gis.measure import D
from django.db import connection, transaction
from django.db.models import Exists, F, Max, OuterRef, Value
from django.db.models.functions import Least

from .geofuncs import Buffer, CollectionExtract, CollectPair, ConvexHull, MakeLine
from .models import Building, Spot, Walkway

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
# Shadows and sunny spots, with the GeoDjango ORM
# ---------------------------------------------------------------------------

# How many metres one degree is at Dublin's latitude, for drawing short lines in WGS84.
METRES_PER_DEG_LAT = 111_320
METRES_PER_DEG_LON = 111_320 * math.cos(math.radians(DUBLIN.latitude))


def _envelope(bbox):
    area = Polygon.from_bbox(bbox)
    area.srid = 4326
    return area


def building_shadows(sun):
    """
    Every building with its shadow for this sun position, as a QuerySet.

    Each building gets two extra fields, worked out in PostGIS:
      footprint_itm  the footprint in EPSG:2157, so distances are in metres
      shadow         ST_ConvexHull(ST_Collect(footprint, ST_Translate(footprint, dx, dy))):
                     the footprint and a copy shifted away from the sun by
                     height / tan(elevation) (at most 400m), wrapped together.
    Only call this when sun.is_up.
    """
    p = sun.shadow_params()
    length = Least(F("height_m") * p["length_per_metre"], Value(float(p["max_length"])))
    footprint = Transform("footprint", IRISH_GRID_SRID)
    shifted = Translate(footprint, length * p["ux"], length * p["uy"])
    return Building.objects.annotate(
        footprint_itm=footprint,
        shadow=ConvexHull(CollectPair(footprint, shifted, output_field=GeometryField(srid=IRISH_GRID_SRID))),
    )


# Shadows cast into the map area can come from buildings just outside it.
SHADOW_SEARCH_MARGIN_DEG = 0.004   # roughly 300-400m


def shadow_features(sun, bbox=DEFAULT_BBOX):
    """
    Every building shadow that can reach the bounding box, as a GeoJSON FeatureCollection.

    Uses the same building_shadows() QuerySet as the sun check, so the shadows
    drawn on the map always match which spots are marked as shaded. The &&
    (bboverlaps) filter uses the spatial index, and PostGIS turns each shadow
    into GeoJSON itself (AsGeoJSON), which is much faster than doing 3,000+
    shapes in Python.
    """
    collection = {"type": "FeatureCollection", "sun": sun.as_dict(), "features": []}
    if not sun.is_up:
        return collection   # night: no individual shadows, the map shows night mode

    west, south, east, north = bbox
    margin = SHADOW_SEARCH_MARGIN_DEG
    shadows = (
        building_shadows(sun)
        .filter(footprint__bboverlaps=_envelope((west - margin, south - margin, east + margin, north + margin)))
        .annotate(geojson=AsGeoJSON(Transform("shadow", 4326), precision=6))
        .values_list("id", "height_m", "geojson")
    )
    collection["features"] = [
        {
            "type": "Feature",
            "geometry": json.loads(geojson),
            "properties": {"building_id": building_id, "height_m": height_m},
        }
        for building_id, height_m, geojson in shadows
    ]
    return collection


def sun_ray_offset(sun):
    """
    (dx, dy) in degrees: from a spot towards the sun, as far as the longest shadow
    any building can cast right now, plus 10% to be safe. Only buildings that this
    "sun ray" crosses stand between the spot and the sun, so only they can shade it.
    """
    p = sun.shadow_params()
    tallest = Building.objects.aggregate(height=Max("height_m"))["height"] or 0
    reach_m = 1.1 * min(p["max_length"], tallest * p["length_per_metre"])
    return -reach_m * p["ux"] / METRES_PER_DEG_LON, -reach_m * p["uy"] / METRES_PER_DEG_LAT


def spots_in_sun(sun, bbox=DEFAULT_BBOX):
    """
    Spots in the bounding box, each with in_sun = True or False, as a QuerySet.

    A spot is in the shade when a building
      1. crosses the spot's sun ray (footprint__intersects: uses the spatial index,
         so buildings far away or behind the spot are skipped straight away),
      2. has a shadow that covers the spot (shadow__intersects), and
      3. isn't the building the spot is inside (OSM often puts a pub inside its own
         building, and its own roof shouldn't count).
    It's an Exists() subquery, so Postgres stops at the first shadow it finds.
    """
    spots = Spot.objects.select_related("created_by").filter(location__bboverlaps=_envelope(bbox))
    if not sun.is_up:
        return spots.annotate(in_sun=Value(False))   # night: everything is in the shade

    dx, dy = sun_ray_offset(sun)
    spots = spots.annotate(
        location_itm=Transform("location", IRISH_GRID_SRID),
        sun_ray=MakeLine("location", Translate("location", dx, dy), output_field=GeometryField(srid=4326)),
    )
    shading_buildings = (
        building_shadows(sun)
        .filter(footprint__intersects=OuterRef("sun_ray"))
        .filter(shadow__intersects=OuterRef("location_itm"))
        .exclude(footprint_itm__contains=OuterRef("location_itm"))
    )
    return spots.annotate(in_sun=~Exists(shading_buildings))


# Sun times: how often to check a spot between sunrise and sunset. Windows are accurate
# to about this many minutes.
SUN_WINDOW_STEP_MIN = 10
SUN_WINDOW_CACHE_SECONDS = 24 * 60 * 60   # buildings don't move, so a day's answer keeps


def _minutes(when):
    return when.hour * 60 + when.minute


def _hhmm(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def spot_sun_windows(spot, day, step_minutes=SUN_WINDOW_STEP_MIN):
    """
    When a spot is in the sun on a given day, as a list of windows:
        [{"start": "13:10", "end": "15:40", "minutes": 150}, ...]

    It runs the same check as the map (spots_in_sun, for just this spot) every
    step_minutes from sunrise to sunset, and joins sunny checks that follow each other
    into one window. A window ends one step after its last sunny check (or at sunset).

    The answer is cached for a day. The cache key includes the spot's position, so
    moving a spot works it out again.
    """
    lon, lat = spot.location.x, spot.location.y
    key = f"sun-windows:{spot.pk}:{day.isoformat()}:{lon:.6f},{lat:.6f}:{step_minutes}"
    cached = cache.get(key)
    if cached is not None:
        return cached

    times = sun_times(day)
    sunrise = _minutes(datetime.fromisoformat(times["sunrise"]))
    sunset = _minutes(datetime.fromisoformat(times["sunset"]))
    first = sunrise + (-sunrise) % step_minutes          # first check on the step grid after sunrise
    midnight = datetime(day.year, day.month, day.day, tzinfo=DUBLIN_TZ)
    bbox = bbox_around(lon, lat, 25)

    sunny_checks = []
    for minute in range(first, sunset + 1, step_minutes):
        sun = sun_position(midnight + timedelta(minutes=minute))
        if not sun.is_up:
            continue
        in_sun = spots_in_sun(sun, bbox).filter(pk=spot.pk).values_list("in_sun", flat=True).first()
        if in_sun:
            sunny_checks.append(minute)

    windows = []
    for minute in sunny_checks:
        if windows and minute - windows[-1]["last"] == step_minutes:
            windows[-1]["last"] = minute                  # carries on from the previous check
        else:
            windows.append({"first": minute, "last": minute})
    result = []
    for w in windows:
        end = min(w["last"] + step_minutes, sunset)
        result.append({"start": _hhmm(w["first"]), "end": _hhmm(end), "minutes": end - w["first"]})

    cache.set(key, result, SUN_WINDOW_CACHE_SECONDS)
    return result


def nearest_sunny_spots(sun, lon, lat, radius_m=800, limit=5):
    """
    The closest spots to a point that are in the sun, nearest first, as a QuerySet.
    ST_DWithin (location_itm__dwithin) keeps the ones within radius_m, and
    ST_Distance (Distance) ranks them, both in metres.
    """
    if not sun.is_up:
        return Spot.objects.none()
    here = Point(lon, lat, srid=4326).transform(IRISH_GRID_SRID, clone=True)
    return (
        spots_in_sun(sun, bbox_around(lon, lat, radius_m))
        .filter(in_sun=True, location_itm__dwithin=(here, D(m=radius_m)))
        .annotate(distance=Distance("location_itm", here))
        .order_by("distance")[:limit]
    )


def stroll_sunshine(path, when=None):
    """
    How much of a walking route is in the sun.

    One ORM query on building_shadows(): keep the shadows that touch the walk
    (shadow__intersects), merge them (Union), cut out the part of the walk inside
    them (Intersection) and keep only its line pieces (CollectionExtract). Python
    then reads that line's length, already in metres. Returns the numbers plus the
    shaded sections as GeoJSON so the map can colour them.
    """
    if path.srid is None:
        path.srid = 4326
    sun = sun_position(when)
    length_m = metric_length(path)

    if not sun.is_up:
        shaded_m, shaded_geometry = length_m, json.loads(path.geojson)
    else:
        route = path.transform(IRISH_GRID_SRID, clone=True)
        west, south, east, north = path.extent
        margin = SHADOW_SEARCH_MARGIN_DEG
        shaded = (
            building_shadows(sun)
            .filter(footprint__bboverlaps=_envelope((west - margin, south - margin, east + margin, north + margin)))
            .filter(shadow__intersects=route)
            .aggregate(shaded=CollectionExtract(
                Intersection(Value(route, output_field=GeometryField(srid=IRISH_GRID_SRID)), Union("shadow")),
                Value(2),   # 2 = lines
                output_field=GeometryField(srid=IRISH_GRID_SRID),
            ))["shaded"]
        )
        if shaded and not shaded.empty:
            shaded_m = shaded.length   # already in metres (EPSG:2157)
            shaded_geometry = json.loads(shaded.transform(4326, clone=True).geojson)
        else:
            shaded_m, shaded_geometry = 0, None   # no shadow touches the walk

    shaded_m = min(shaded_m, length_m)
    return {
        "sun": sun.as_dict(),
        "length_m": round(length_m),
        "sunny_m": round(length_m - shaded_m),
        "shaded_m": round(shaded_m),
        "sunny_percent": round(100 * (length_m - shaded_m) / length_m) if length_m else 0,
        "shaded_geometry": shaded_geometry,
    }


# ---------------------------------------------------------------------------
# Walking directions with pgRouting
# ---------------------------------------------------------------------------

# For the sunniest route, every metre in shadow costs this many extra metres,
# so a shaded metre "feels" three times as long and the route detours along
# sunny streets when the detour is short enough to be worth it.
SHADE_PENALTY = 2.0
SNAP_LIMIT_M = 250             # how far a clicked point can be from the nearest street
ROUTE_MARGIN_DEG = 0.004       # roughly 300-400m of extra streets around the route's area
MAX_STRAIGHT_LINE_M = 6000     # stops someone asking for a route across the county
ROUTE_MODES = ("quickest", "sunniest")


class RoutingError(Exception):
    """A routing problem we can explain to the user (shown as a 400 error)."""


def mark_main_network():
    """
    Mark which walkways belong to the main walking network (in_main_network).

    OpenStreetMap has small pieces of path that don't join any street, such as
    corridors mapped inside buildings. A click that snapped to one of those could
    never be routed. pgRouting's pgr_connectedComponents labels every junction
    with the piece of network it belongs to; the biggest piece is the main network.
    Called by import_osm after each import. Returns (walkways kept, walkways left out).
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT node, component FROM pgr_connectedComponents("
            "'SELECT id, source, target, length_m AS cost FROM shade_walkway')"
        )
        rows = cursor.fetchall()
    if not rows:
        return 0, 0
    main = Counter(component for _, component in rows).most_common(1)[0][0]
    main_nodes = [node for node, component in rows if component == main]
    Walkway.objects.update(in_main_network=False)
    kept = Walkway.objects.filter(source__in=main_nodes).update(in_main_network=True)
    return kept, Walkway.objects.count() - kept


def _nearest_junction(lon, lat):
    """
    Snap a clicked point to the network: find the nearest walkway in the main
    network and take whichever of its two ends is closer. GeometryDistance is
    PostGIS's <-> operator, which uses the spatial index to find the nearest one
    fast, and Distance measures how far away it is in metres.
    """
    here = Point(lon, lat, srid=4326)
    walkway = (
        Walkway.objects.filter(in_main_network=True)
        .annotate(distance=Distance("geom", here))
        .order_by(GeometryDistance("geom", here))
        .first()
    )
    if walkway is None:
        raise RoutingError("The walking network hasn't been imported yet. Run: python manage.py import_osm")
    if walkway.distance.m > SNAP_LIMIT_M:
        raise RoutingError("That point is too far from any street on the map. Routes work around the city centre.")
    start, end = Point(walkway.geom.coords[0]), Point(walkway.geom.coords[-1])
    return walkway.source if start.distance(here) <= end.distance(here) else walkway.target


def _edges_sql(bbox, use_shade):
    """
    The SQL pgRouting runs to get the network. This part stays as SQL on purpose:
    pgRouting is a PostgreSQL extension that Django's ORM knows nothing about, and
    pgr_dijkstra only accepts the network as a text query. The numbers are written in directly. They are floats we calculated ourselves,
    never text typed by a user, so there is no SQL injection risk.

    cost is what Dijkstra minimises: plain length for the quickest route, or
    length plus a penalty for the shaded part for the sunniest route.
    """
    west, south, east, north = (float(v) for v in bbox)
    envelope = f"ST_MakeEnvelope({west!r}, {south!r}, {east!r}, {north!r}, 4326)"
    if not use_shade:
        return f"SELECT id, source, target, length_m AS cost FROM shade_walkway WHERE geom && {envelope}"
    return f"""
        SELECT w.id, w.source, w.target,
               w.length_m + {SHADE_PENALTY!r} * LEAST(w.length_m, COALESCE((
                   SELECT SUM(ST_Length(ST_Intersection(ST_Transform(w.geom, {IRISH_GRID_SRID}), rs.geom)))
                   FROM route_shadows rs
                   WHERE ST_Intersects(rs.geom, ST_Transform(w.geom, {IRISH_GRID_SRID}))
               ), 0)) AS cost
        FROM shade_walkway w
        WHERE w.geom && {envelope}
    """


def walking_route(waypoints, mode="quickest", when=None):
    """
    Walking directions through waypoints [(lon, lat), ...] along real streets.

    Each leg between two waypoints is found with pgr_dijkstra. The result is one
    LineString plus the same sunshine numbers as a stroll.
    """
    if mode not in ROUTE_MODES:
        raise RoutingError(f"mode must be one of: {', '.join(ROUTE_MODES)}.")
    if not 2 <= len(waypoints) <= 10:
        raise RoutingError("A route needs between 2 and 10 points.")
    if len(set(waypoints)) == 1:
        # Start and end in the same place: there's no walk, and a line can't have just one point.
        raise RoutingError("Your start and end are the same place. Pick two different points.")

    straight = LineString(waypoints, srid=4326)
    if metric_length(straight) > MAX_STRAIGHT_LINE_M:
        raise RoutingError("Those points are too far apart for a walk. Keep it under about 6km.")

    sun = sun_position(when)
    use_shade = mode == "sunniest" and sun.is_up
    west, south, east, north = straight.extent
    bbox = (west - ROUTE_MARGIN_DEG, south - ROUTE_MARGIN_DEG, east + ROUTE_MARGIN_DEG, north + ROUTE_MARGIN_DEG)

    coords = [tuple(waypoints[0])]
    with transaction.atomic(), connection.cursor() as cursor:
        if use_shade:
            # Work out this moment's shadows once, into a temporary table with its
            # own spatial index, so pgRouting can check every street against them quickly.
            # The shadows come from the same building_shadows() QuerySet as everything
            # else; Django turns it into SQL (sql_with_params) for CREATE TABLE ... AS.
            margin = SHADOW_SEARCH_MARGIN_DEG
            shadows = building_shadows(sun).filter(footprint__bboverlaps=_envelope(
                (bbox[0] - margin, bbox[1] - margin, bbox[2] + margin, bbox[3] + margin)
            )).values("shadow")
            shadows_sql, params = shadows.query.sql_with_params()
            cursor.execute(
                f"CREATE TEMP TABLE route_shadows ON COMMIT DROP AS SELECT shadow AS geom FROM ({shadows_sql}) s",
                params,
            )
            cursor.execute("CREATE INDEX ON route_shadows USING gist (geom); ANALYZE route_shadows;")

        edges_sql = _edges_sql(bbox, use_shade)
        junctions = [_nearest_junction(lon, lat) for lon, lat in waypoints]

        for start, end in zip(junctions, junctions[1:]):
            if start == end:
                continue
            # pgr_dijkstra has no ORM equivalent (see _edges_sql), so this query is SQL.
            cursor.execute(
                """
                SELECT ST_AsGeoJSON(CASE WHEN w.source = d.node THEN w.geom ELSE ST_Reverse(w.geom) END, 7)
                FROM pgr_dijkstra(%s, %s::bigint, %s::bigint, directed => false) d
                JOIN shade_walkway w ON w.id = d.edge
                ORDER BY d.path_seq
                """,
                [edges_sql, start, end],
            )
            rows = cursor.fetchall()
            if not rows:
                raise RoutingError("Couldn't find a walking route between those points. Try points closer to a street.")
            for (geometry,) in rows:
                for point in json.loads(geometry)["coordinates"]:
                    point = tuple(point)
                    if point != coords[-1]:
                        coords.append(point)

    end_point = tuple(waypoints[-1])
    if end_point != coords[-1]:
        coords.append(end_point)   # a short final step from the street to where you clicked
    if len(coords) < 2:
        # Safety net: every point snapped to the same street junction (e.g. a round trip
        # of a few metres), so there's nothing to draw. Better a clear 400 than a 500.
        raise RoutingError("Those points are too close together to plan a walk. Spread them out a bit.")

    path = LineString(coords, srid=4326)
    result = {"mode": mode, "route": json.loads(path.geojson), **stroll_sunshine(path, when)}
    if mode == "sunniest" and not sun.is_up:
        result["note"] = "The sun is down, so the sunniest route is the same as the quickest."
    return result


# ---------------------------------------------------------------------------
# Walking area: everywhere you can reach on foot in a few minutes
# ---------------------------------------------------------------------------

WALKING_SPEED_M_PER_MIN = 80   # about 4.8 km/h, an easy walking pace
WALK_AREA_BUFFER_M = 30        # how far either side of a street still counts as "there"


def walk_area(lon, lat, minutes):
    """
    The area you can reach on foot from a point in `minutes`, as a WGS84 polygon.

    1. pgRouting's pgr_drivingDistance finds every junction within minutes x 80m
       along the streets (pgRouting, so SQL, like pgr_dijkstra).
    2. ORM: the streets between those junctions are each widened by 30m with
       ST_Buffer and merged with Union into one area. Buffering each street and
       then merging is about 30x faster than merging first and buffering the
       whole tangled network (0.35s instead of 10s for a 10-minute walk).
    """
    start = _nearest_junction(lon, lat)
    max_m = minutes * WALKING_SPEED_M_PER_MIN
    edges_sql = _edges_sql(bbox_around(lon, lat, max_m + 100), use_shade=False)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT node FROM pgr_drivingDistance(%s, %s::bigint, %s, directed => false)",
            [edges_sql, start, max_m],
        )
        reached = [node for (node,) in cursor.fetchall()]

    streets = Walkway.objects.filter(in_main_network=True, source__in=reached, target__in=reached)
    widened = Buffer(Transform("geom", IRISH_GRID_SRID), WALK_AREA_BUFFER_M, Value("quad_segs=2"),
                     output_field=GeometryField(srid=IRISH_GRID_SRID))
    area = streets.aggregate(area=Transform(Union(widened), 4326))["area"]
    if area is None:
        raise RoutingError("Couldn't work out a walking area from there. Try a point closer to a street.")
    return area


def spots_in_walk_area(sun, area):
    """Spots inside a walking area (ST_Intersects), each with in_sun, as a QuerySet."""
    return spots_in_sun(sun, area.extent).filter(location__intersects=area)
