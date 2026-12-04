from django.conf import settings
from django.contrib.gis.db import models


class Building(models.Model):
    """A building footprint from OpenStreetMap, used to cast shadows."""

    HEIGHT_SOURCES = [
        ("tag", "OSM height tag"),
        ("levels", "Estimated from number of floors"),
        ("default", "Default estimate"),
    ]

    osm_id = models.BigIntegerField(unique=True, null=True, blank=True)
    name = models.CharField(max_length=200, blank=True)
    footprint = models.PolygonField(srid=4326)
    height_m = models.FloatField(help_text="Height in metres")
    height_source = models.CharField(max_length=10, choices=HEIGHT_SOURCES, default="default")

    def __str__(self):
        return self.name or f"Building {self.osm_id or self.pk}"


class Spot(models.Model):
    """A place to sit outside: beer garden, café terrace, bench or park."""

    CATEGORIES = [
        ("beer_garden", "Beer garden"),
        ("terrace", "Café terrace"),
        ("bench", "Bench"),
        ("park", "Park / green space"),
    ]

    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    category = models.CharField(max_length=20, choices=CATEGORIES)
    location = models.PointField(srid=4326)
    osm_id = models.BigIntegerField(unique=True, null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name


class Stroll(models.Model):
    """A walking route, checked for how much of it is in the sun."""

    SOURCES = [
        ("drawn", "Drawn on map"),
        ("gps", "Recorded with GPS"),  # used in CA2
    ]

    name = models.CharField(max_length=200)
    path = models.LineStringField(srid=4326)
    source = models.CharField(max_length=10, choices=SOURCES, default="drawn")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name


class SunAlert(models.Model):
    """
    "Remind me when it's sunny": someone watching a spot. It carries on every day
    until they turn it off. The app works out the spot's sunny times each day and
    notifies them 15 minutes before each one (see /api/alerts/upcoming/ and reminders.js).
    """

    MAX_PER_USER = 20   # each one costs a day's sun check, so keep the list sensible

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="sun_alerts")
    spot = models.ForeignKey(Spot, on_delete=models.CASCADE, related_name="sun_alerts")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "spot"], name="one_sun_alert_per_user_and_spot"),
        ]

    def __str__(self):
        return f"{self.user} → {self.spot}"


class Walkway(models.Model):
    """
    One stretch of walkable street or path between two junctions, from OpenStreetMap.
    Together they form the network that pgRouting finds routes on: each walkway
    joins junction `source` to junction `target` (OSM node IDs).
    """

    osm_id = models.BigIntegerField(help_text="The OSM way this stretch was cut from")
    name = models.CharField(max_length=200, blank=True)
    highway = models.CharField(max_length=40, help_text="OSM highway type, e.g. footway or residential")
    geom = models.LineStringField(srid=4326)
    source = models.BigIntegerField(db_index=True)
    target = models.BigIntegerField(db_index=True)
    length_m = models.FloatField(default=0)
    in_main_network = models.BooleanField(
        default=True,
        help_text="False for small pieces that don't connect to the street network, e.g. corridors "
                  "inside buildings. Clicks only snap to walkways in the main network. "
                  "Set by services.mark_main_network().",
    )

    def __str__(self):
        return self.name or f"{self.highway} {self.osm_id}"
