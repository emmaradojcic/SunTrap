"""
PostGIS functions that GeoDjango doesn't ship with.

GeoDjango has Transform, Translate, Distance, Intersection and friends built in.
The ones below are missing, so each one is declared here as a GeoFunc: Django then
writes the SQL call for us and they can be used inside any QuerySet, just like
the built-in ones.
"""
from django.contrib.gis.db.models.functions import GeoFunc


class ConvexHull(GeoFunc):
    """ST_ConvexHull(geom): the smallest convex shape around a geometry (a rubber band around it)."""

    function = "ST_ConvexHull"
    arity = 1


class CollectPair(GeoFunc):
    """ST_Collect(a, b): two geometries as one collection, e.g. a footprint and its shifted copy."""

    function = "ST_Collect"
    arity = 2


class Buffer(GeoFunc):
    """
    ST_Buffer(geom, distance, 'quad_segs=2'): the area within `distance` of a geometry,
    in the geometry's units (metres in EPSG:2157). quad_segs=2 draws rounded corners
    with fewer points, which is much faster and looks the same on the map.
    """

    function = "ST_Buffer"


class CollectionExtract(GeoFunc):
    """
    ST_CollectionExtract(geom, 2): keep only the line parts of a geometry. A walk that
    just touches a shadow's corner gives a point, which has no length and isn't drawn.
    """

    function = "ST_CollectionExtract"
    arity = 2


class MakeLine(GeoFunc):
    """ST_MakeLine(a, b): a straight line from point a to point b."""

    function = "ST_MakeLine"
    arity = 2
