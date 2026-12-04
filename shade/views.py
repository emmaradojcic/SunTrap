"""
REST API views for Sun Trap.

Endpoints (all under /api/):
    sun/                      sun position, sunrise and sunset for a time
    weather/                  cloud cover and sunshine forecast for the day, hour by hour
    shadows/                  building shadows as GeoJSON
    spots/                    spots: list, create, read, update, delete
    spots/sunny/              every spot flagged in sun or in shade
    spots/nearest-sunny/      closest sunny spots to a point
    spots/within-walk/        the area you can walk to in a few minutes, and the spots in it
    spots/{id}/sun-times/     when a spot is in the sun on a day, with the cloud forecast
    strolls/                  your saved strolls: list, create, read, update, delete
    alerts/                   your sun reminders: list, add (watch a spot), remove
    alerts/upcoming/          today's sunny windows for every spot you're watching
    strolls/{id}/sunshine/    how much of a saved stroll is sunny
    strolls/check/            how much of a route is sunny, without saving it (POST)
    routes/                   plan walking directions along real streets, quickest or sunniest (POST)

Design rules, so every endpoint works the same way:
    - Collections are plural nouns (spots/, strolls/, routes/). sun/ is singular: there's one sun.
    - Sending a shape (a line or several points)? It's GeoJSON in a JSON body, with POST,
      checked by a serializer. Just a point, a map box or a time? Query parameters, with GET.
    - The time is always the ?at= query parameter, e.g. ?at=2027-06-21T15:00
      (Dublin time, defaults to now).
    - Every input, body or query parameters, is checked by a serializer (see serializers.py),
      so bad input always gets a 400 with a message for the field that's wrong.
"""
import json

from django.contrib.gis.geos import Polygon
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, permissions, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from . import services, weather
from .models import Spot, Stroll, SunAlert
from .permissions import IsOwnerOrReadOnly
from .schema import (
    BAD_INPUT,
    NearestSpotCollectionSerializer,
    RouteResponseSerializer,
    ShadowCollectionSerializer,
    SunDaySerializer,
    SunnySpotCollectionSerializer,
    SpotSunTimesSerializer,
    UpcomingAlertsSerializer,
    SunshineSerializer,
    WalkAreaCollectionSerializer,
    WeatherSerializer,
)
from .serializers import (
    AreaQuerySerializer,
    AtQuerySerializer,
    DayQuerySerializer,
    NearestSpotSerializer,
    NearestSunnyQuerySerializer,
    RouteRequestSerializer,
    SpotListQuerySerializer,
    SpotSerializer,
    StrollCheckSerializer,
    StrollSerializer,
    SunAlertSerializer,
    SunnySpotSerializer,
    WalkAreaQuerySerializer,
)


def sunny_collection(spots, sun):
    """Spots annotated with in_sun as GeoJSON (same as /api/spots/ plus in_sun), with the sun and a summary."""
    collection = SunnySpotSerializer(spots, many=True).data
    features = collection["features"]
    return {
        **collection,
        "sun": sun.as_dict(),
        "summary": {"total": len(features), "in_sun": sum(f["properties"]["in_sun"] for f in features)},
    }


def validated_query(request, serializer_class):
    """Check the request's ?query=parameters with a serializer. Bad input raises a 400."""
    serializer = serializer_class(data=request.query_params)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


# ---------------------------------------------------------------------------
# Sun and shadows
# ---------------------------------------------------------------------------

class SunView(APIView):
    permission_classes = [permissions.AllowAny]

    @extend_schema(parameters=[AtQuerySerializer], responses={200: SunDaySerializer, 400: BAD_INPUT},
                   summary="Sun position, sunrise and sunset")
    def get(self, request):
        query = validated_query(request, AtQuerySerializer)
        sun = services.sun_position(query.get("at"))
        return Response({**sun.as_dict(), **services.sun_times(sun.when)})


class WeatherView(APIView):
    """Is the sky clear enough for the sun to get through? (Open-Meteo forecast, see weather.py)"""
    permission_classes = [permissions.AllowAny]

    @extend_schema(parameters=[AtQuerySerializer], responses={200: WeatherSerializer, 400: BAD_INPUT},
                   summary="Cloud cover and sunshine forecast for the day")
    def get(self, request):
        query = validated_query(request, AtQuerySerializer)
        return Response(weather.weather_at(query.get("at")))


class ShadowsView(APIView):
    permission_classes = [permissions.AllowAny]

    @extend_schema(parameters=[AreaQuerySerializer], responses={200: ShadowCollectionSerializer, 400: BAD_INPUT},
                   summary="Building shadows as GeoJSON")
    def get(self, request):
        query = validated_query(request, AreaQuerySerializer)
        sun = services.sun_position(query.get("at"))
        return Response(services.shadow_features(sun, query["bbox"]))


# ---------------------------------------------------------------------------
# Walking routes
# ---------------------------------------------------------------------------

class RouteView(APIView):
    """
    Walking directions along real streets, found with pgRouting's Dijkstra
    algorithm. mode=sunniest prefers streets that are in the sun at that time.

    POST, like strolls/check/, because the input is a shape (GeoJSON points)
    sent as a JSON body. Nothing is saved.
    """

    permission_classes = [permissions.AllowAny]

    @extend_schema(
        parameters=[AtQuerySerializer],
        request=RouteRequestSerializer,
        responses={200: RouteResponseSerializer, 400: BAD_INPUT},
        summary="Plan walking directions, quickest or sunniest",
    )
    def post(self, request):
        query = validated_query(request, AtQuerySerializer)
        serializer = RouteRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            return Response(services.walking_route(data["waypoints"], data["mode"], query.get("at")))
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

    @extend_schema(parameters=[SpotListQuerySerializer], responses={200: SpotSerializer(many=True), 400: BAD_INPUT})
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    def get_queryset(self):
        queryset = Spot.objects.select_related("created_by").order_by("name")
        if self.action != "list":
            return queryset

        query = validated_query(self.request, SpotListQuerySerializer)
        if "category" in query:
            queryset = queryset.filter(category=query["category"])
        if "bbox" in query:
            area = Polygon.from_bbox(query["bbox"])
            area.srid = 4326
            queryset = queryset.filter(location__intersects=area)
        return queryset

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    @extend_schema(parameters=[AreaQuerySerializer], responses={200: SunnySpotCollectionSerializer, 400: BAD_INPUT},
                   summary="All spots, each marked in sun or in shade")
    @action(detail=False, methods=["get"])
    def sunny(self, request):
        query = validated_query(request, AreaQuerySerializer)
        sun = services.sun_position(query.get("at"))
        spots = services.spots_in_sun(sun, query["bbox"]).order_by("name")
        return Response(sunny_collection(spots, sun))

    @extend_schema(parameters=[NearestSunnyQuerySerializer],
                   responses={200: NearestSpotCollectionSerializer, 400: BAD_INPUT},
                   summary="Nearest spots that are in the sun")
    @action(detail=False, methods=["get"], url_path="nearest-sunny")
    def nearest_sunny(self, request):
        q = validated_query(request, NearestSunnyQuerySerializer)
        sun = services.sun_position(q.get("at"))
        spots = services.nearest_sunny_spots(sun, q["lon"], q["lat"], q["radius"], q["limit"])
        return Response({**NearestSpotSerializer(spots, many=True).data, "sun": sun.as_dict()})

    @extend_schema(parameters=[WalkAreaQuerySerializer],
                   responses={200: WalkAreaCollectionSerializer, 400: BAD_INPUT},
                   summary="The area you can walk to in a few minutes, and the spots in it")
    @action(detail=False, methods=["get"], url_path="within-walk")
    def within_walk(self, request):
        q = validated_query(request, WalkAreaQuerySerializer)
        sun = services.sun_position(q.get("at"))
        try:
            area = services.walk_area(q["lon"], q["lat"], q["minutes"])
        except services.RoutingError as exc:
            raise ValidationError({"detail": str(exc)})
        spots = services.spots_in_walk_area(sun, area).order_by("name")
        return Response({
            **sunny_collection(spots, sun),
            "area": json.loads(area.geojson),
            "minutes": q["minutes"],
            "walk_m": q["minutes"] * services.WALKING_SPEED_M_PER_MIN,
        })

    @extend_schema(parameters=[DayQuerySerializer],
                   responses={200: SpotSunTimesSerializer, 400: BAD_INPUT},
                   summary="When a spot is in the sun on a day, with the cloud forecast")
    @action(detail=True, methods=["get"], url_path="sun-times")
    def sun_times(self, request, pk=None):
        q = validated_query(request, DayQuerySerializer)
        day = q.get("date") or services.to_dublin_time().date()
        spot = self.get_object()
        windows = services.spot_sun_windows(spot, day)
        windows, weather_available, weather_message = weather.weather_for_windows(windows, day)
        return Response({
            "spot": spot.pk,
            "name": spot.name,
            "date": day.isoformat(),
            "step_minutes": services.SUN_WINDOW_STEP_MIN,
            "windows": windows,
            "sunny_minutes": sum(w["minutes"] for w in windows),
            "weather_available": weather_available,
            "weather_message": weather_message,
        })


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

    @extend_schema(parameters=[AtQuerySerializer], responses={200: SunshineSerializer, 400: BAD_INPUT},
                   summary="How much of a saved stroll is in the sun")
    @action(detail=True, methods=["get"])
    def sunshine(self, request, pk=None):
        query = validated_query(request, AtQuerySerializer)
        stroll = self.get_object()
        return Response(services.stroll_sunshine(stroll.path, query.get("at")))

    @extend_schema(parameters=[AtQuerySerializer], request=StrollCheckSerializer,
                   responses={200: SunshineSerializer, 400: BAD_INPUT},
                   summary="Check a route's sunshine without saving it")
    @action(detail=False, methods=["post"], permission_classes=[permissions.AllowAny])
    def check(self, request):
        query = validated_query(request, AtQuerySerializer)
        serializer = StrollCheckSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(services.stroll_sunshine(serializer.validated_data["path"], query.get("at")))


# ---------------------------------------------------------------------------
# Sun reminders
# ---------------------------------------------------------------------------

class SunAlertViewSet(mixins.ListModelMixin, mixins.CreateModelMixin, mixins.RetrieveModelMixin,
                      mixins.DestroyModelMixin, viewsets.GenericViewSet):
    """
    "Remind me when it's sunny". You must be logged in, and you only see your own.
    There's nothing to edit: you add a reminder for a spot, or remove it.
    """

    serializer_class = SunAlertSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):  # API docs generation
            return SunAlert.objects.none()
        return SunAlert.objects.filter(user=self.request.user).select_related("spot").order_by("spot__name")

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

    @extend_schema(parameters=[DayQuerySerializer], responses={200: UpcomingAlertsSerializer, 400: BAD_INPUT},
                   summary="The sunny windows on a day for every spot you're watching")
    @action(detail=False, methods=["get"])
    def upcoming(self, request):
        q = validated_query(request, DayQuerySerializer)
        day = q.get("date") or services.to_dublin_time().date()
        alerts, weather_available = [], False
        for alert in self.get_queryset():
            windows = services.spot_sun_windows(alert.spot, day)   # cached for a day per spot
            windows, weather_available, _ = weather.weather_for_windows(windows, day)
            alerts.append({
                "id": alert.pk,
                "spot": alert.spot_id,
                "spot_name": alert.spot.name,
                "lon": alert.spot.location.x,
                "lat": alert.spot.location.y,
                "windows": windows,
            })
        return Response({"date": day.isoformat(), "weather_available": weather_available, "alerts": alerts})
