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

from .models import Spot, Stroll
from .services import ROUTE_MODES, metric_length

User = get_user_model()

# A generous box around County Dublin. Anything outside it is almost certainly
# a mistake (swapped lat/lon is the classic one), so it is rejected.
DUBLIN_AREA = Polygon.from_bbox((-6.55, 53.20, -6.00, 53.65))
DUBLIN_AREA.srid = 4326

MIN_STROLL_LENGTH_M = 20
MAX_STROLL_LENGTH_M = 10_000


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
            if "geometry" not in data:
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
