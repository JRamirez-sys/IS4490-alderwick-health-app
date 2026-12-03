import uuid
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    initial = True
    dependencies = [migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.CreateModel(name="Proposal", fields=[
            ("id", models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False, serialize=False)),
            ("session_digest", models.CharField(max_length=64)),
            ("action", models.CharField(max_length=40)),
            ("target_id", models.PositiveBigIntegerField(null=True)),
            ("record_id", models.PositiveBigIntegerField(null=True)),
            ("payload", models.JSONField(default=dict)),
            ("fingerprint", models.CharField(max_length=64)),
            ("created_at", models.DateTimeField(auto_now_add=True)),
            ("expires_at", models.DateTimeField(db_index=True)),
            ("consumed_at", models.DateTimeField(null=True, blank=True)),
            ("actor", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to=settings.AUTH_USER_MODEL)),
        ]),
    ]
