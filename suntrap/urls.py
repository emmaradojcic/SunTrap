from django.contrib import admin
from django.urls import include, path
from django.views.decorators.cache import cache_control
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.generic import TemplateView
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

urlpatterns = [
    # The map page. It loads all of its data from the API with JavaScript.
    # ensure_csrf_cookie gives the page the CSRF token it needs to save changes.
    path("", ensure_csrf_cookie(TemplateView.as_view(template_name="shade/map.html")), name="map"),
    # The web app manifest: lets phones install Sun Trap like an app (name, icons, colours).
    # Made from a template so the icon links get the same versioned names as other static files.
    path(
        "manifest.webmanifest",
        TemplateView.as_view(template_name="shade/manifest.webmanifest", content_type="application/manifest+json"),
        name="manifest",
    ),
    # The service worker. It has to be at the top of the site (not under /static/) to look
    # after every page. no-cache makes browsers check for a new version on every visit.
    path(
        "sw.js",
        cache_control(no_cache=True)(
            TemplateView.as_view(template_name="shade/sw.js", content_type="text/javascript")
        ),
        name="service-worker",
    ),
    # What the service worker shows when there's no connection
    path("offline/", TemplateView.as_view(template_name="shade/offline.html"), name="offline"),
    path("admin/", admin.site.urls),
    # API documentation (OpenAPI schema + interactive Swagger page)
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="swagger-ui"),
    # The API itself
    path("api/", include("shade.urls")),
    # Log in / log out links for the browsable API
    path("api-auth/", include("rest_framework.urls")),
]

# JSON instead of HTML error pages for /api/ addresses (only used when DEBUG is off)
handler404 = "shade.errors.not_found"
handler500 = "shade.errors.server_error"
