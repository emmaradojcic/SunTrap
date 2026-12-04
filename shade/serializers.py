"""
Serializers turn models into GeoJSON for the API, and check incoming data.

GeoFeatureModelSerializer (from djangorestframework-gis) outputs each object as
a GeoJSON Feature, which Leaflet can draw directly.
"""
from django.contrib.auth import get_user_model, password_validation
from django.contrib.gis.geos import Polygon
from django.core.exceptions import ValidationError as DjangoValidationError
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework_gis.fields import GeometryField
from rest_framework_gis.serializers import GeoFeatureModelSerializer

from .models import Spot, Stroll, SunAlert
from .services import DEFAULT_BBOX, ROUTE_MODES, metric_length

User = get_user_model()

# A generous box around County Dublin. Anything outside it is almost certainly
# a mistake (swapped lat/lon is the classic one), so it is rejected.
DUBLIN_AREA = Polygon.from_bbox((-6.55, 53.20, -6.00, 53.65))
DUBLIN_AREA.srid = 4326

MIN_STROLL_LENGTH_M = 20
MAX_STROLL_LENGTH_M = 10_000

# Stops anyone asking for shadows over a huge area, which would be slow.
MAX_BBOX_SIZE_DEG = 0.1  # roughly 7km x 11km


def _to_wgs84(geom):
    if geom.srid is None:
        geom.srid = 4326
    elif geom.srid != 4326:
        geom.transform(4326)
    return geom


def validate_stroll_path(value):
    """Shared by saved strolls and the quick 'check a route' endpoint."""
    value = _to_wgs84(value)
    if value.geom_type != "LineString":
        raise serializers.ValidationError("A stroll must be a LineString.")
    if value.num_points < 2:
        raise serializers.ValidationError("A stroll needs at least two points.")
    if not DUBLIN_AREA.contains(value):
        raise serializers.ValidationError("Strolls must be inside County Dublin.")

    length = metric_length(value)
    if length < MIN_STROLL_LENGTH_M:
        raise serializers.ValidationError(f"Stroll is too short ({length:.0f}m). Minimum is {MIN_STROLL_LENGTH_M}m.")
    if length > MAX_STROLL_LENGTH_M:
        raise serializers.ValidationError(f"Stroll is too long ({length / 1000:.1f}km). Maximum is 10km.")
    return value


class GeoJSONFeatureInputMixin:
    """
    Check the shape of an incoming GeoJSON Feature before djangorestframework-gis
    unpacks it. The library assumes "properties" is an object and "geometry"
    exists; if not, it crashes with a Python error (a 500) instead of a 400.
    """

    def to_internal_value(self, data):
        if isinstance(data, dict) and "properties" in data:
            if not isinstance(data["properties"], dict):
                raise serializers.ValidationError(
                    {"properties": 'Must be an object, e.g. {"name": "...", "category": "bench"}.'}
                )
            # A partial update (PATCH) may change just the name, with no geometry.
            if "geometry" not in data and not self.partial:
                raise serializers.ValidationError({"geometry": "A GeoJSON Feature needs a geometry."})
        return super().to_internal_value(data)


class SpotSerializer(GeoJSONFeatureInputMixin, GeoFeatureModelSerializer):
    created_by = serializers.SerializerMethodField()
    is_imported = serializers.SerializerMethodField()

    class Meta:
        model = Spot
        geo_field = "location"
        fields = (
            "id", "name", "description", "category", "location",
            "created_by", "is_imported", "created_at", "updated_at",
        )
        read_only_fields = ("created_at", "updated_at")

    @extend_schema_field(OpenApiTypes.STR)
    def get_created_by(self, obj):
        return obj.created_by.username if obj.created_by else None

    @extend_schema_field(OpenApiTypes.BOOL)
    def get_is_imported(self, obj):
        return obj.osm_id is not None

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Name can't be blank.")
        return value

    def validate_location(self, value):
        value = _to_wgs84(value)
        if value.geom_type != "Point":
            raise serializers.ValidationError("A spot's location must be a Point.")
        if not DUBLIN_AREA.contains(value):
            raise serializers.ValidationError(
                "Spots must be inside County Dublin. Check longitude comes before latitude."
            )
        return value


class SunnySpotSerializer(SpotSerializer):
    """A spot plus in_sun, for spots/sunny/. in_sun comes from services.spots_in_sun()."""

    in_sun = serializers.BooleanField(read_only=True, help_text="True if no building shadow covers the spot.")

    class Meta(SpotSerializer.Meta):
        fields = SpotSerializer.Meta.fields + ("in_sun",)


class NearestSpotSerializer(SunnySpotSerializer):
    """A sunny spot plus how far away it is, for spots/nearest-sunny/."""

    distance_m = serializers.SerializerMethodField(help_text="Straight-line distance in metres.")

    class Meta(SunnySpotSerializer.Meta):
        fields = SunnySpotSerializer.Meta.fields + ("distance_m",)

    @extend_schema_field(OpenApiTypes.INT)
    def get_distance_m(self, obj):
        return round(obj.distance.m)   # services.nearest_sunny_spots() adds .distance


class StrollSerializer(GeoJSONFeatureInputMixin, GeoFeatureModelSerializer):
    created_by = serializers.SerializerMethodField()
    length_m = serializers.SerializerMethodField()

    class Meta:
        model = Stroll
        geo_field = "path"
        fields = ("id", "name", "path", "source", "created_by", "length_m", "created_at")
        read_only_fields = ("created_at",)

    @extend_schema_field(OpenApiTypes.STR)
    def get_created_by(self, obj):
        return obj.created_by.username if obj.created_by else None

    @extend_schema_field(OpenApiTypes.INT)
    def get_length_m(self, obj):
        return round(metric_length(obj.path))

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Name can't be blank.")
        return value

    def validate_path(self, value):
        return validate_stroll_path(value)


@extend_schema_field({
    "type": "object",
    "description": "A GeoJSON LineString, longitude first.",
    "properties": {
        "type": {"type": "string", "enum": ["LineString"]},
        "coordinates": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
    },
    "example": {"type": "LineString", "coordinates": [[-6.2603, 53.3441], [-6.2594, 53.3410], [-6.2596, 53.3390]]},
})
class LineStringField(GeometryField):
    pass


class StrollCheckSerializer(serializers.Serializer):
    """Input for checking a route without saving it: {"path": <GeoJSON LineString>}."""

    path = LineStringField()

    def validate_path(self, value):
        return validate_stroll_path(value)


@extend_schema_field({
    "type": "object",
    "description": "A GeoJSON MultiPoint: start, any stops, and end, in walking order, longitude first.",
    "properties": {
        "type": {"type": "string", "enum": ["MultiPoint"]},
        "coordinates": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
    },
    "example": {"type": "MultiPoint", "coordinates": [[-6.2603, 53.3441], [-6.2596, 53.3390]]},
})
class MultiPointField(GeometryField):
    pass


class RouteRequestSerializer(serializers.Serializer):
    """Input for planning a walking route: {"waypoints": <GeoJSON MultiPoint>, "mode": "sunniest"}."""

    waypoints = MultiPointField()
    mode = serializers.ChoiceField(choices=ROUTE_MODES, default="quickest")

    def validate_waypoints(self, value):
        value = _to_wgs84(value)
        if value.geom_type != "MultiPoint":
            raise serializers.ValidationError("Waypoints must be a GeoJSON MultiPoint.")
        if not 2 <= len(value) <= 10:
            raise serializers.ValidationError("A route needs between 2 and 10 points.")
        if not DUBLIN_AREA.contains(value):
            raise serializers.ValidationError("Every point must be in County Dublin. Check longitude comes first.")
        return [(point.x, point.y) for point in value]   # [(lon, lat), ...] for services.walking_route


# ---------------------------------------------------------------------------
# Query parameters
#
# Each GET endpoint checks its ?query=parameters with one of these, the same way
# request bodies are checked. drf-spectacular reads them too, so the Swagger
# docs always list exactly what the code accepts.
# ---------------------------------------------------------------------------

class BBoxField(serializers.CharField):
    """A map area as west,south,east,north in degrees, turned into a tuple of four floats."""

    def to_internal_value(self, data):
        text = super().to_internal_value(data)
        try:
            west, south, east, north = (float(v) for v in text.split(","))
        except ValueError:
            raise serializers.ValidationError("Use bbox=west,south,east,north in degrees.")
        if west >= east or south >= north:
            raise serializers.ValidationError("West must be less than east, and south less than north.")
        if east - west > MAX_BBOX_SIZE_DEG or north - south > MAX_BBOX_SIZE_DEG:
            raise serializers.ValidationError("That area is too large. Zoom in on the map.")
        return west, south, east, north


class AtQuerySerializer(serializers.Serializer):
    """?at= : the moment to work out the sun for."""

    at = serializers.DateTimeField(
        required=False,
        help_text="Date and time in Dublin, e.g. 2027-06-21T15:00. Defaults to now.",
    )


class SunAlertSerializer(serializers.ModelSerializer):
    """A sun reminder: send {"spot": 12} to watch spot 12."""

    spot_name = serializers.CharField(source="spot.name", read_only=True)

    class Meta:
        model = SunAlert
        fields = ["id", "spot", "spot_name", "created_at"]
        read_only_fields = ["created_at"]

    def validate_spot(self, spot):
        user = self.context["request"].user
        alerts = SunAlert.objects.filter(user=user)
        if alerts.filter(spot=spot).exists():
            raise serializers.ValidationError("You already have a reminder for this spot.")
        if alerts.count() >= SunAlert.MAX_PER_USER:
            raise serializers.ValidationError(
                f"You can have up to {SunAlert.MAX_PER_USER} reminders. Stop one to add another.")
        return spot


class DayQuerySerializer(serializers.Serializer):
    """?date= : a whole day (for things worked out across the day, like a spot's sun times)."""

    date = serializers.DateField(required=False, help_text="A day, e.g. 2027-06-21. Defaults to today in Dublin.")


class AreaQuerySerializer(AtQuerySerializer):
    """?at= and ?bbox= : a moment and a map area."""

    bbox = BBoxField(
        required=False,
        default=DEFAULT_BBOX,
        help_text="Map area as west,south,east,north, e.g. -6.27,53.336,-6.248,53.349. Defaults to the demo area.",
    )


class NearestSunnyQuerySerializer(AtQuerySerializer):
    """Where you are, and how far you'd walk for some sun."""

    lat = serializers.FloatField(min_value=53.20, max_value=53.65, help_text="Your latitude (County Dublin).")
    lon = serializers.FloatField(min_value=-6.55, max_value=-6.00, help_text="Your longitude (County Dublin).")
    radius = serializers.IntegerField(min_value=50, max_value=3000, default=800,
                                      help_text="Search radius in metres.")
    limit = serializers.IntegerField(min_value=1, max_value=20, default=5, help_text="Maximum results.")


class WalkAreaQuerySerializer(AtQuerySerializer):
    """Where you are, and how many minutes you'd walk."""

    lat = serializers.FloatField(min_value=53.20, max_value=53.65, help_text="Your latitude (County Dublin).")
    lon = serializers.FloatField(min_value=-6.55, max_value=-6.00, help_text="Your longitude (County Dublin).")
    minutes = serializers.IntegerField(min_value=1, max_value=15, default=5,
                                       help_text="Walking time in minutes, at about 4.8 km/h.")


class SpotListQuerySerializer(serializers.Serializer):
    """Filters for the spot list. Both are optional."""

    category = serializers.ChoiceField(choices=Spot.CATEGORIES, required=False)
    bbox = BBoxField(required=False, help_text="Only spots inside west,south,east,north.")


# ---------------------------------------------------------------------------
# Accounts
# ---------------------------------------------------------------------------

class LoginSerializer(serializers.Serializer):
    username = serializers.CharField()
    password = serializers.CharField(trim_whitespace=False, style={"input_type": "password"})


class RegisterSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    password = serializers.CharField(write_only=True, trim_whitespace=False, style={"input_type": "password"})

    def validate_username(self, value):
        value = value.strip()
        # Django's own username rules: letters, digits and @ . + - _
        User._meta.get_field("username").run_validators(value)
        if User.objects.filter(username__iexact=value).exists():
            raise serializers.ValidationError("That username is taken.")
        return value

    def validate(self, attrs):
        # Django's password rules from settings.AUTH_PASSWORD_VALIDATORS:
        # at least 8 characters, not too common, not all numbers, not too like the username.
        try:
            password_validation.validate_password(attrs["password"], user=User(username=attrs["username"]))
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"password": list(exc.messages)})
        return attrs

    def create(self, validated_data):
        return User.objects.create_user(**validated_data)
