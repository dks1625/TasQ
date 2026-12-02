from rest_framework import serializers

from .models import Job


class JobCreateSerializer(serializers.Serializer):
    job_type = serializers.RegexField(
        r"^[a-z0-9_.\-]+$",
        max_length=100,
        help_text="Lowercase letters, digits, '_', '.', '-'. Selects the worker handler.",
    )
    payload = serializers.JSONField(required=False, default=dict)
    priority = serializers.ChoiceField(choices=Job.Priority.choices, default=Job.Priority.NORMAL)
    max_attempts = serializers.IntegerField(min_value=1, max_value=20, required=False)
    run_at = serializers.DateTimeField(
        required=False, help_text="Do not run before this time (delayed job)."
    )

    def validate_payload(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("payload must be a JSON object.")
        return value


class JobSerializer(serializers.ModelSerializer):
    class Meta:
        model = Job
        fields = [
            "id", "client_id", "job_type", "payload", "status", "priority", "attempts",
            "max_attempts", "run_at", "result", "error", "idempotency_key",
            "created_at", "updated_at", "started_at", "finished_at",
        ]
        read_only_fields = fields
