from django.contrib import admin

from .models import Client, Job


@admin.register(Job)
class JobAdmin(admin.ModelAdmin):
    list_display = (
        "id", "client", "job_type", "status", "priority", "attempts", "max_attempts", "run_at",
        "created_at",
    )
    list_filter = ("status", "priority", "job_type", "client")
    search_fields = ("job_type", "idempotency_key")
    readonly_fields = ("id", "request_hash", "created_at", "updated_at")
    date_hierarchy = "created_at"


@admin.register(Client)
class ClientAdmin(admin.ModelAdmin):
    list_display = ("name", "key_prefix", "rate_per_minute", "burst", "is_active", "created_at")
    list_filter = ("is_active",)
    readonly_fields = ("key_prefix", "key_hash", "created_at")

    def has_add_permission(self, request):
        return False  # create clients with `manage.py create_client` so a key is generated
