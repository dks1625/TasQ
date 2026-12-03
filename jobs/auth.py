"""API-key authentication.

Clients send `X-API-Key: tq_...`. Only a SHA-256 hash of each key is stored, so a
database leak does not leak usable keys. Create keys with `manage.py create_client`.
"""
from django.conf import settings
from drf_spectacular.extensions import OpenApiAuthenticationExtension
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import BasePermission

from .models import Client

API_KEY_HEADER = "X-API-Key"


class ApiKeyAuthentication(BaseAuthentication):
    def authenticate(self, request):
        raw_key = request.headers.get(API_KEY_HEADER)
        if not raw_key:
            return None  # anonymous; ClientRequiredWhenConfigured decides if that is allowed
        client = Client.objects.filter(key_hash=Client.hash_key(raw_key.strip()), is_active=True).first()
        if client is None:
            raise AuthenticationFailed("Invalid or inactive API key.")
        return (client, client)  # request.user and request.auth are both the Client

    def authenticate_header(self, request):
        return API_KEY_HEADER  # makes DRF answer 401 instead of 403


class ClientRequiredWhenConfigured(BasePermission):
    message = "A valid X-API-Key header is required."

    def has_permission(self, request, view):
        if not settings.JOB_API_KEY_REQUIRED:
            return True
        return isinstance(request.auth, Client)


class ApiKeyScheme(OpenApiAuthenticationExtension):
    """Adds an 'Authorize' button for the key to the Swagger UI."""

    target_class = "jobs.auth.ApiKeyAuthentication"
    name = "ApiKeyAuth"

    def get_security_definition(self, auto_schema):
        return {"type": "apiKey", "in": "header", "name": API_KEY_HEADER}
