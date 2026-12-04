from django.conf import settings
from django.db import connection
from django.http import Http404, HttpResponse, JsonResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from . import services
from .auth import ClientRequiredWhenConfigured
from .metrics import API_REGISTRY, JOBS_SUBMITTED
from .models import Client, Job
from .serializers import JobCreateSerializer, JobSerializer
from .throttling import ClientRateThrottle

IDEMPOTENCY_HEADER = OpenApiParameter(
    name="Idempotency-Key",
    type=OpenApiTypes.STR,
    location=OpenApiParameter.HEADER,
    required=False,
    description=(
        "Reuse the same key to safely retry a request. A replay returns the original "
        "job (200). Reusing a key with a different body returns 409."
    ),
)


class JobViewSet(
    mixins.CreateModelMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    permission_classes = [ClientRequiredWhenConfigured]

    def get_throttles(self):
        # Only endpoints that create work are rate limited; reads are cheap.
        if self.action in ("create", "retry"):
            return [ClientRateThrottle()]
        return []

    def current_client(self):
        auth = getattr(self.request, "auth", None)
        return auth if isinstance(auth, Client) else None

    def get_serializer_class(self):
        return JobCreateSerializer if self.action == "create" else JobSerializer

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):  # schema generation
            return Job.objects.none()
        # Each client only ever sees its own jobs (anonymous requests see unowned jobs).
        qs = Job.objects.filter(client=self.current_client())
        params = self.request.query_params
        status_filter = params.get("status")
        if status_filter:
            if status_filter not in Job.Status.values:
                raise ValidationError(
                    {"status": f"Must be one of: {', '.join(Job.Status.values)}"}
                )
            qs = qs.filter(status=status_filter)
        if params.get("job_type"):
            qs = qs.filter(job_type=params["job_type"])
        return qs

    @extend_schema(
        request=JobCreateSerializer,
        responses={201: JobSerializer, 200: JobSerializer},
        parameters=[IDEMPOTENCY_HEADER],
    )
    def create(self, request, *args, **kwargs):
        serializer = JobCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        key = request.headers.get("Idempotency-Key")
        if key is not None:
            key = key.strip()
            if not key or len(key) > 255:
                raise ValidationError({"Idempotency-Key": "Must be 1-255 characters."})

        try:
            result = services.create_job(
                **serializer.validated_data, idempotency_key=key, client=self.current_client()
            )
        except services.IdempotencyConflict:
            JOBS_SUBMITTED.labels(result="conflict").inc()
            return Response(
                {"detail": "Idempotency-Key was already used with a different request body."},
                status=status.HTTP_409_CONFLICT,
            )

        JOBS_SUBMITTED.labels(result="created" if result.created else "replayed").inc()
        data = JobSerializer(result.job).data
        if result.created:
            return Response(data, status=status.HTTP_201_CREATED)
        return Response(data, status=status.HTTP_200_OK, headers={"Idempotent-Replayed": "true"})

    @extend_schema(request=None, responses={200: JobSerializer})
    @action(detail=True, methods=["post"])
    def retry(self, request, pk=None):
        """Send a dead job back to the queue with a fresh set of attempts."""
        job = self.get_object()
        try:
            job = services.retry_job(job.pk)
        except services.JobNotRetryable:
            return Response(
                {"detail": "Only dead jobs can be retried."}, status=status.HTTP_409_CONFLICT
            )
        return Response(JobSerializer(job).data)

    @extend_schema(responses={200: OpenApiTypes.OBJECT})
    @action(detail=False, methods=["get"])
    def stats(self, request):
        counts = services.status_counts(client=self.current_client())
        return Response({"total": sum(counts.values()), "by_status": counts})


def healthz(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except Exception:
        return JsonResponse({"status": "unhealthy"}, status=503)
    return JsonResponse({"status": "ok"})


def metrics_view(request):
    """Prometheus scrape endpoint."""
    if not settings.METRICS_ENABLED:
        raise Http404
    return HttpResponse(generate_latest(API_REGISTRY), content_type=CONTENT_TYPE_LATEST)
