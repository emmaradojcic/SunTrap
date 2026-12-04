"""
Response shapes for the API docs (Swagger at /api/docs/).

Some answers are a GeoJSON collection with extra keys next to "features" (the
sun position, a summary), or dictionaries built in services.py (sun, shadows,
sunshine, routes). These serializers describe exactly what those answers look
like, so every endpoint in Swagger lists its fields instead of just "object".
tests.py (ResponseShapeTests) checks the real responses match them.
"""
from drf_spectacular.utils import OpenApiResponse, extend_schema_field
from rest_framework import serializers

from .models import Spot
from .services import ROUTE_MODES


@extend_schema_field({
    "type": "object",
    "description": "A GeoJSON geometry, longitude first.",
    "properties": {"type": {"type": "string"}, "coordinates": {"type": "array", "items": {}}},
})
class GeoJSONGeometryField(serializers.JSONField):
    pass


def feature_type(kind):
    return serializers.ChoiceField(choices=[kind], help_text="GeoJSON object type.")


# ---------- Errors ----------

BAD_INPUT = OpenApiResponse(
    description='Bad input. Field errors look like {"bbox": ["That area is too large. Zoom in on the map."]}; '
                'other problems look like {"detail": "..."}.'
)


# ---------- Sun ----------

class SunSerializer(serializers.Serializer):
    time = serializers.DateTimeField(help_text="The moment used, in Dublin time.")
    elevation = serializers.FloatField(help_text="Degrees above the horizon.")
    azimuth = serializers.FloatField(help_text="Compass direction in degrees, clockwise from north.")
    is_up = serializers.BooleanField(help_text="False when the sun is below 1°: everything counts as shade.")


class SunDaySerializer(SunSerializer):
    date = serializers.DateField()
    sunrise = serializers.DateTimeField()
    noon = serializers.DateTimeField(help_text="Solar noon, when the sun is highest.")
    sunset = serializers.DateTimeField()


# ---------- Shadows ----------

class ShadowPropertiesSerializer(serializers.Serializer):
    building_id = serializers.IntegerField()
    height_m = serializers.FloatField(help_text="Building height used for the shadow.")


class ShadowFeatureSerializer(serializers.Serializer):
    type = feature_type("Feature")
    geometry = GeoJSONGeometryField(help_text="The shadow polygon.")
    properties = ShadowPropertiesSerializer()


class ShadowCollectionSerializer(serializers.Serializer):
    type = feature_type("FeatureCollection")
    sun = SunSerializer()
    features = ShadowFeatureSerializer(many=True, help_text="Empty at night.")


# ---------- Spots in the sun ----------

class SpotPropertiesSerializer(serializers.Serializer):
    """The same properties as /api/spots/ (SpotSerializer)."""

    name = serializers.CharField()
    description = serializers.CharField(allow_blank=True)
    category = serializers.ChoiceField(choices=Spot.CATEGORIES)
    created_by = serializers.CharField(allow_null=True, help_text="Username, or null for OpenStreetMap spots.")
    is_imported = serializers.BooleanField(help_text="True if it came from OpenStreetMap.")
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()


class SunnySpotPropertiesSerializer(SpotPropertiesSerializer):
    in_sun = serializers.BooleanField(help_text="True if no building shadow covers the spot.")


class SunnySpotFeatureSerializer(serializers.Serializer):
    type = feature_type("Feature")
    id = serializers.IntegerField()
    geometry = GeoJSONGeometryField(help_text="A Point.")
    properties = SunnySpotPropertiesSerializer()


class SpotSummarySerializer(serializers.Serializer):
    total = serializers.IntegerField()
    in_sun = serializers.IntegerField()


class SunnySpotCollectionSerializer(serializers.Serializer):
    type = feature_type("FeatureCollection")
    sun = SunSerializer()
    summary = SpotSummarySerializer()
    features = SunnySpotFeatureSerializer(many=True)


class WalkAreaCollectionSerializer(SunnySpotCollectionSerializer):
    """The spots inside a walking area, plus the area itself."""

    area = GeoJSONGeometryField(help_text="Everywhere you can reach on foot: a Polygon or MultiPolygon.")
    minutes = serializers.IntegerField()
    walk_m = serializers.IntegerField(help_text="The walking distance used, in metres.")


class NearestSpotPropertiesSerializer(SunnySpotPropertiesSerializer):
    distance_m = serializers.IntegerField(help_text="Straight-line distance in metres.")


class NearestSpotFeatureSerializer(serializers.Serializer):
    type = feature_type("Feature")
    id = serializers.IntegerField()
    geometry = GeoJSONGeometryField(help_text="A Point.")
    properties = NearestSpotPropertiesSerializer()


class NearestSpotCollectionSerializer(serializers.Serializer):
    type = feature_type("FeatureCollection")
    sun = SunSerializer()
    features = NearestSpotFeatureSerializer(many=True, help_text="Nearest first. Empty at night.")


# ---------- Sunshine along a walk ----------

class SunshineSerializer(serializers.Serializer):
    sun = SunSerializer()
    length_m = serializers.IntegerField()
    sunny_m = serializers.IntegerField()
    shaded_m = serializers.IntegerField()
    sunny_percent = serializers.IntegerField(help_text="0 to 100.")
    shaded_geometry = GeoJSONGeometryField(allow_null=True, help_text="The shaded parts of the walk, or null.")


class RouteResponseSerializer(SunshineSerializer):
    mode = serializers.ChoiceField(choices=ROUTE_MODES)
    route = GeoJSONGeometryField(help_text="The walk as a LineString along real streets.")
    note = serializers.CharField(required=False, help_text="Only present when there's something to explain.")



# ---------- Weather ----------

class WeatherHourSerializer(serializers.Serializer):
    hour = serializers.IntegerField(help_text="Hour of the day in Dublin, 0 to 23.")
    cloud_cover = serializers.IntegerField(help_text="How much of the sky is cloud, 0 to 100%.")
    sunshine_minutes = serializers.IntegerField(help_text="Minutes of sunshine expected in this hour, 0 to 60.")
    sky = serializers.CharField(help_text="Clear skies, Partly cloudy, Mostly cloudy or Overcast.")


class WeatherSerializer(serializers.Serializer):
    date = serializers.DateField()
    time = serializers.DateTimeField(help_text="The moment asked about, in Dublin time.")
    available = serializers.BooleanField(help_text="False when there's no forecast for this date, or Open-Meteo didn't answer.")
    message = serializers.CharField(allow_null=True, help_text="Why there's no forecast, or null.")
    hours = WeatherHourSerializer(many=True, help_text="The whole day, hour by hour. Empty when not available.")
    this_hour = WeatherHourSerializer(allow_null=True, help_text="The hour containing the time asked about.")
    source = serializers.CharField(help_text="Where the forecast comes from.")



# ---------- A spot's sun times ----------

class WindowWeatherSerializer(serializers.Serializer):
    cloud_cover = serializers.IntegerField(help_text="Average cloud cover during the window, 0 to 100%.")
    sky = serializers.CharField(help_text="Clear skies, Partly cloudy, Mostly cloudy or Overcast.")
    sunshine_minutes = serializers.IntegerField(help_text="Minutes of sunshine forecast during the window.")


class SunWindowSerializer(serializers.Serializer):
    start = serializers.CharField(help_text="When the spot comes into the sun, HH:MM Dublin time.")
    end = serializers.CharField(help_text="When it goes into shade (or the sun sets), HH:MM.")
    minutes = serializers.IntegerField()
    weather = WindowWeatherSerializer(allow_null=True, help_text="The forecast for the window, or null if there's none.")


class SpotSunTimesSerializer(serializers.Serializer):
    spot = serializers.IntegerField(help_text="The spot's id.")
    name = serializers.CharField()
    date = serializers.DateField()
    step_minutes = serializers.IntegerField(help_text="How often the spot is checked. Times are accurate to about this.")
    windows = SunWindowSerializer(many=True, help_text="When the spot is in direct sun, earliest first. Empty if never.")
    sunny_minutes = serializers.IntegerField(help_text="All the windows added up.")
    weather_available = serializers.BooleanField()
    weather_message = serializers.CharField(allow_null=True, help_text="Why there's no forecast, or null.")



class UpcomingAlertSerializer(serializers.Serializer):
    id = serializers.IntegerField(help_text="The reminder's id (DELETE /api/alerts/{id}/ to stop it).")
    spot = serializers.IntegerField()
    spot_name = serializers.CharField()
    lon = serializers.FloatField(help_text="Where the spot is.")
    lat = serializers.FloatField()
    windows = SunWindowSerializer(many=True, help_text="The spot's sunny windows on the day.")


class UpcomingAlertsSerializer(serializers.Serializer):
    date = serializers.DateField()
    weather_available = serializers.BooleanField()
    alerts = UpcomingAlertSerializer(many=True)


# ---------- Accounts ----------

class UserInfoSerializer(serializers.Serializer):
    authenticated = serializers.BooleanField()
    username = serializers.CharField(allow_null=True)
    is_staff = serializers.BooleanField()
