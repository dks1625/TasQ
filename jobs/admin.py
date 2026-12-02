from django.contrib import admin

from .models import Job


@admin.register(Job)
class JobAdmin(admin.ModelAdmin):
    list_display = (
        "id", "job_type", "status", "priority", "attempts", "max_attempts", "run_at", "created_at",
    )
    list_filter = ("status", "priority", "job_type")
    search_fields = ("job_type", "idempotency_key")
    readonly_fields = ("id", "request_hash", "created_at", "updated_at")
    date_hierarchy = "created_at"


from .models import Client

@admin.register(Client)
class ClientAdmin(admin.ModelAdmin):
    list_display = ("name", "rate_limit_per_minute", "is_active", "created_at")
    search_fields = ("name",)
    list_filter = ("is_active",)
    readonly_fields = ("api_key_hash", "created_at")
