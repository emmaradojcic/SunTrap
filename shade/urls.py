from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .auth_views import LoginView, LogoutView, MeView, RegisterView
from .views import RouteView, ShadowsView, SpotViewSet, StrollViewSet, SunAlertViewSet, SunView, WeatherView

router = DefaultRouter()
router.register("spots", SpotViewSet, basename="spot")
router.register("strolls", StrollViewSet, basename="stroll")
router.register("alerts", SunAlertViewSet, basename="alert")

urlpatterns = [
    path("sun/", SunView.as_view(), name="sun"),
    path("weather/", WeatherView.as_view(), name="weather"),
    path("shadows/", ShadowsView.as_view(), name="shadows"),
    path("routes/", RouteView.as_view(), name="routes"),
    path("auth/me/", MeView.as_view(), name="auth-me"),
    path("auth/login/", LoginView.as_view(), name="auth-login"),
    path("auth/logout/", LogoutView.as_view(), name="auth-logout"),
    path("auth/register/", RegisterView.as_view(), name="auth-register"),
    path("", include(router.urls)),
]
