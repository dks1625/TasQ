# Generated for TasQ Part 4: API clients and job ownership.
import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jobs", "0001_initial")]

    operations = [
        migrations.CreateModel(
            name="Client",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("name", models.CharField(max_length=120, unique=True)),
                ("api_key_hash", models.CharField(max_length=64, unique=True)),
                ("rate_limit_per_minute", models.PositiveIntegerField(default=60)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
        ),
        migrations.AddField(
            model_name="job",
            name="client_id",
            field=models.CharField(blank=True, db_index=True, max_length=36, null=True),
        ),
    ]
