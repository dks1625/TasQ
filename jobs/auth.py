"""Simple API-key authentication for TasQ clients."""
import hashlib

from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import BasePermission

from .models import Client


class APIKeyAuthentication(BaseAuthentication):
    keyword = "Api-Key"

    def authenticate(self, request):
        raw_key = request.headers.get("X-API-Key")
        if not raw_key:
            return None
        key_hash = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
        try:
            client = Client.objects.get(api_key_hash=key_hash, is_active=True)
        except Client.DoesNotExist:
            raise AuthenticationFailed("Invalid or inactive API key.")
        return (client, None)

    def authenticate_header(self, request):
        return self.keyword


class HasValidAPIKey(BasePermission):
    message = "A valid X-API-Key header is required."

    def has_permission(self, request, view):
        return bool(request.user and getattr(request.user, "is_authenticated", False))
