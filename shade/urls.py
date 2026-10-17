from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import ShadowsView, SpotViewSet, StrollViewSet, SunView

router = DefaultRouter()
router.register("spots", SpotViewSet, basename="spot")
router.register("strolls", StrollViewSet, basename="stroll")

urlpatterns = [
    path("sun/", SunView.as_view(), name="sun"),
    path("shadows/", ShadowsView.as_view(), name="shadows"),
    path("", include(router.urls)),
]
