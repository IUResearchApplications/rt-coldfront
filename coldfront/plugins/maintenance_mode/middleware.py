import logging

from django.conf import settings
from django.db import DatabaseError
from django.shortcuts import render
from django.utils.cache import add_never_cache_headers

from coldfront.plugins.maintenance_mode.utils import get_maintenance_mode_status

logger = logging.getLogger(__name__)


class MaintenanceModeMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path
        if not get_maintenance_mode_status():
            return self.get_response(request)

        if path.startswith(settings.STATIC_URL):
            return self.get_response(request)

        try:
            if request.user.is_authenticated and request.user.is_superuser:
                return self.get_response(request)
        except DatabaseError:
            logger.warning("Could not check user status while maintenance mode is on; serving 503")

        if "/admin" in path:
            return self.get_response(request)

        if "/oidc/callback" in path:
            return self.get_response(request)

        response = render(request, "maintenance_mode/503.html", status=503)
        add_never_cache_headers(response)

        return response
