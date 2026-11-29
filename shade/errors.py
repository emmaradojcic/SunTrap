"""
Errors always come back as JSON from the API, never as an HTML page.

- DRF already turns its own errors (bad input, not logged in, not found) into
  JSON like {"detail": "..."} or {"field": ["..."]}.
- Anything else (a bug, the database going away, a library raising a Python
  error) would normally skip DRF and become Django's HTML error page, or the
  yellow debug page that shows code and settings. api_exception_handler catches
  those, writes the full details to the server log, and answers with a short
  JSON 500 that gives nothing away.
- not_found and server_error do the same for /api/ addresses that never reach
  a DRF view, e.g. a mistyped URL.
"""
import logging

from django.http import JsonResponse
from django.views import defaults
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler, set_rollback

logger = logging.getLogger("shade")

SERVER_ERROR_MESSAGE = "Something went wrong on our side. Please try again in a moment."


def api_exception_handler(exc, context):
    """DRF's EXCEPTION_HANDLER (see settings.py)."""
    response = exception_handler(exc, context)   # DRF's own errors: 400, 401, 403, 404, 405, 429
    if response is not None:
        return response

    view = context.get("view")
    logger.exception("Unhandled error in %s", type(view).__name__ if view else "API view")
    set_rollback()   # undo any half-finished database changes, as DRF does for its own errors
    return Response({"detail": SERVER_ERROR_MESSAGE}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


def _is_api(request):
    return request.path.startswith("/api/")


def not_found(request, exception):
    """handler404 (see suntrap/urls.py). Only used when DEBUG is off."""
    if _is_api(request):
        return JsonResponse({"detail": "There's no API endpoint at this address. See /api/docs/."}, status=404)
    return defaults.page_not_found(request, exception)


def server_error(request):
    """handler500 (see suntrap/urls.py). Only used when DEBUG is off."""
    if _is_api(request):
        return JsonResponse({"detail": SERVER_ERROR_MESSAGE}, status=500)
    return defaults.server_error(request)
