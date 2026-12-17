from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.utils import timezone


class ContentSecurityPolicyMiddleware:
    """Keep the local UI self-contained and prevent framing/object embeds."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; object-src 'none'; base-uri 'self'; "
            "form-action 'self'; frame-ancestors 'none'",
        )
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response


class UserTimezoneMiddleware:
    """Activate the owner's selected IANA timezone for each authenticated request."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        timezone_name = settings.TIME_ZONE
        if getattr(request, "user", None) is not None and request.user.is_authenticated:
            profile = getattr(request.user, "ascend_profile", None)
            if profile:
                timezone_name = profile.timezone_name
        try:
            timezone.activate(ZoneInfo(timezone_name))
        except (ZoneInfoNotFoundError, ValueError):
            timezone.activate(ZoneInfo(settings.TIME_ZONE))
        try:
            return self.get_response(request)
        finally:
            timezone.deactivate()
