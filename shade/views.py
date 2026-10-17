"""
REST API views for Sun Trap.

Endpoints (all under /api/):
    sun/                      sun position, sunrise and sunset for a time
    shadows/                  building shadows as GeoJSON
    spots/                    spots: list, create, read, update, delete
    spots/sunny/              every spot flagged in sun or in shade
    spots/nearest-sunny/      closest sunny spots to a point
    strolls/                  your saved strolls: list, create, read, update, delete
    strolls/{id}/sunshine/    how much of a saved stroll is sunny
    strolls/check/            how much of a route is sunny, without saving it
    route/                    walking directions along real streets, quickest or sunniest

Most endpoints take ?at=2027-06-21T15:00 (Dublin time, defaults to now).
"""
from datetime import datetime

from django.contrib.gis.geos import Polygon
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import permissions, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from . import services
from .models import Spot, Stroll
from .permissions import IsOwnerOrReadOnly
from .serializers import SpotSerializer, StrollCheckSerializer, StrollSerializer

# Stops anyone asking for shadows over a huge area, which would be slow.
MAX_BBOX_SIZE_DEG = 0.1  # roughly 7km x 11km


# ---------------------------------------------------------------------------
# Query parameter helpers. Each one turns bad input into a clear 400 error.
# ---------------------------------------------------------------------------

def parse_time(request):
    raw = request.query_params.get("at")
    if not raw:
        return None  # services treat None as "now"
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        raise ValidationError({"at": "Use ISO format, for example 2027-06-21T15:00."})


def parse_bbox(request, default=services.DEFAULT_BBOX):
    raw = request.query_params.get("bbox")
    if not raw:
        return default
    try:
        west, south, east, north = (float(v) for v in raw.split(","))
    except ValueError:
        raise ValidationError({"bbox": "Use bbox=west,south,east,north in degrees."})
    if west >= east or south >= north:
        raise ValidationError({"bbox": "West must be less than east, and south less than north."})
    if east - west > MAX_BBOX_SIZE_DEG or north - south > MAX_BBOX_SIZE_DEG:
        raise ValidationError({"bbox": "That area is too large. Zoom in on the map."})
    return west, south, east, north


def parse_number(request, name, minimum, maximum, default=None, cast=float):
    raw = request.query_params.get(name)
    if raw is None:
        if default is None:
            raise ValidationError({name: "This parameter is required."})
        return default
    try:
        value = cast(raw)
    except ValueError:
        raise ValidationError({name: "Must be a number."})
    if not minimum <= value <= maximum:
        raise ValidationError({name: f"Must be between {minimum} and {maximum}."})
    return value


AT_PARAM = OpenApiParameter(
    "at", OpenApiTypes.DATETIME,
    description="Date and time in Dublin, e.g. 2027-06-21T15:00. Defaults to now.",
)
BBOX_PARAM = OpenApiParameter(
    "bbox", OpenApiTypes.STR,
    description="Map area as west,south,east,north, e.g. -6.27,53.336,-6.248,53.349. Defaults to the demo area.",
)


# ---------------------------------------------------------------------------
# Sun and shadows
# ---------------------------------------------------------------------------

class SunView(APIView):
    permission_classes = [permissions.AllowAny]

    @extend_schema(parameters=[AT_PARAM], responses=OpenApiTypes.OBJECT, summary="Sun position, sunrise and sunset")
    def get(self, request):
        sun = services.sun_position(parse_time(request))
        return Response({**sun.as_dict(), **services.sun_times(sun.when)})


class ShadowsView(APIView):
    permission_classes = [permissions.AllowAny]

    @extend_schema(parameters=[AT_PARAM, BBOX_PARAM], responses=OpenApiTypes.OBJECT,
                   summary="Building shadows as GeoJSON")
    def get(self, request):
        return Response(services.shadow_features(parse_time(request), parse_bbox(request)))


def parse_waypoints(request):
    """?points=lon,lat;lon,lat;... into [(lon, lat), ...], checked to be in County Dublin."""
    raw = request.query_params.get("points", "")
    waypoints = []
    try:
        for pair in raw.split(";"):
            lon, lat = (float(v) for v in pair.split(","))
            waypoints.append((lon, lat))
    except ValueError:
        raise ValidationError({"points": "Use points=lon,lat;lon,lat with at least two points."})
    for lon, lat in waypoints:
        if not (-6.55 <= lon <= -6.00 and 53.20 <= lat <= 53.65):
            raise ValidationError({"points": "Every point must be in County Dublin. Check longitude comes first."})
    return waypoints


class RouteView(APIView):
    """
    Walking directions along real streets, found with pgRouting's Dijkstra
    algorithm. mode=sunniest prefers streets that are in the sun at that time.
    """

    permission_classes = [permissions.AllowAny]

    @extend_schema(
        parameters=[
            OpenApiParameter("points", OpenApiTypes.STR, required=True,
                             description="Start, any stops, and end as lon,lat;lon,lat;... (2 to 10 points)."),
            OpenApiParameter("mode", OpenApiTypes.STR, enum=list(services.ROUTE_MODES),
                             description="quickest (default) or sunniest."),
            AT_PARAM,
        ],
        responses=OpenApiTypes.OBJECT,
        summary="Walking directions, quickest or sunniest",
    )
    def get(self, request):
        waypoints = parse_waypoints(request)
        mode = request.query_params.get("mode", "quickest")
        try:
            return Response(services.walking_route(waypoints, mode, parse_time(request)))
        except services.RoutingError as exc:
            raise ValidationError({"detail": str(exc)})


# ---------------------------------------------------------------------------
# Spots
# ---------------------------------------------------------------------------

class SpotViewSet(viewsets.ModelViewSet):
    """
    Places to sit outside. Anyone can browse; logged-in users can add spots
    and edit or delete their own.
    """

    serializer_class = SpotSerializer
    permission_classes = [permissions.IsAuthenticatedOrReadOnly, IsOwnerOrReadOnly]

    @extend_schema(parameters=[
        OpenApiParameter("category", OpenApiTypes.STR, enum=[c for c, _ in Spot.CATEGORIES]),
        BBOX_PARAM,
    ])
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    def get_queryset(self):
        queryset = Spot.objects.select_related("created_by").order_by("name")
        if self.action != "list":
            return queryset

        category = self.request.query_params.get("category")
        if category:
            valid = {c for c, _ in Spot.CATEGORIES}
            if category not in valid:
                raise ValidationError({"category": f"Choose one of: {', '.join(sorted(valid))}."})
            queryset = queryset.filter(category=category)

        if "bbox" in self.request.query_params:
            area = Polygon.from_bbox(parse_bbox(self.request))
            area.srid = 4326
            queryset = queryset.filter(location__intersects=area)

        return queryset

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    @extend_schema(parameters=[AT_PARAM, BBOX_PARAM], responses=OpenApiTypes.OBJECT,
                   summary="All spots, each marked in sun or in shade")
    @action(detail=False, methods=["get"])
    def sunny(self, request):
        return Response(services.spots_with_sun(parse_time(request), parse_bbox(request)))

    @extend_schema(
        parameters=[
            OpenApiParameter("lat", OpenApiTypes.FLOAT, required=True),
            OpenApiParameter("lon", OpenApiTypes.FLOAT, required=True),
            OpenApiParameter("radius", OpenApiTypes.INT, description="Search radius in metres (50-3000, default 800)."),
            OpenApiParameter("limit", OpenApiTypes.INT, description="Maximum results (1-20, default 5)."),
            AT_PARAM,
        ],
        responses=OpenApiTypes.OBJECT,
        summary="Nearest spots that are in the sun",
    )
    @action(detail=False, methods=["get"], url_path="nearest-sunny")
    def nearest_sunny(self, request):
        lat = parse_number(request, "lat", 53.20, 53.65)
        lon = parse_number(request, "lon", -6.55, -6.00)
        radius = parse_number(request, "radius", 50, 3000, default=800, cast=int)
        limit = parse_number(request, "limit", 1, 20, default=5, cast=int)
        return Response(services.nearest_sunny_spots(lon, lat, parse_time(request), radius, limit))


# ---------------------------------------------------------------------------
# Strolls
# ---------------------------------------------------------------------------

class StrollViewSet(viewsets.ModelViewSet):
    """Walking routes. You must be logged in, and you only see your own."""

    serializer_class = StrollSerializer
    permission_classes = [permissions.IsAuthenticated, IsOwnerOrReadOnly]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):  # API docs generation
            return Stroll.objects.none()
        return Stroll.objects.filter(created_by=self.request.user).order_by("-created_at")

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    @extend_schema(parameters=[AT_PARAM], responses=OpenApiTypes.OBJECT,
                   summary="How much of a saved stroll is in the sun")
    @action(detail=True, methods=["get"])
    def sunshine(self, request, pk=None):
        stroll = self.get_object()
        return Response(services.stroll_sunshine(stroll.path, parse_time(request)))

    @extend_schema(parameters=[AT_PARAM], request=StrollCheckSerializer, responses=OpenApiTypes.OBJECT,
                   summary="Check a route's sunshine without saving it")
    @action(detail=False, methods=["post"], permission_classes=[permissions.AllowAny])
    def check(self, request):
        serializer = StrollCheckSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(services.stroll_sunshine(serializer.validated_data["path"], parse_time(request)))
