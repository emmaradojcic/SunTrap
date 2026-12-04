from django.contrib.gis import admin

from .models import Building, Spot, Stroll, SunAlert


@admin.register(Building)
class BuildingAdmin(admin.GISModelAdmin):
    list_display = ("__str__", "height_m", "height_source")
    list_filter = ("height_source",)


@admin.register(Spot)
class SpotAdmin(admin.GISModelAdmin):
    list_display = ("name", "category", "created_by", "updated_at")
    list_filter = ("category",)
    search_fields = ("name",)


@admin.register(Stroll)
class StrollAdmin(admin.GISModelAdmin):
    list_display = ("name", "source", "created_by", "created_at")


@admin.register(SunAlert)
class SunAlertAdmin(admin.ModelAdmin):
    list_display = ("user", "spot", "created_at")
    search_fields = ("user__username", "spot__name")
