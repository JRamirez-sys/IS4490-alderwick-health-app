import uuid
from django.conf import settings
from django.db import models

class Proposal(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    session_digest = models.CharField(max_length=64)
    action = models.CharField(max_length=40)
    target_id = models.PositiveBigIntegerField(null=True)
    record_id = models.PositiveBigIntegerField(null=True)
    payload = models.JSONField(default=dict)
    fingerprint = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(db_index=True)
    consumed_at = models.DateTimeField(null=True, blank=True)


class ArchivedPatient(models.Model):
    """Reversible workspace archive marker; never deletes a medical chart."""
    patient = models.OneToOneField("clinic.Patient", on_delete=models.PROTECT, related_name="workspace_archive")
    archived_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    archived_at = models.DateTimeField(auto_now_add=True)


class ArchivedStaff(models.Model):
    """Record the original provider availability when suspending a staff account."""
    employee = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="workspace_archive")
    archived_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    archived_at = models.DateTimeField(auto_now_add=True)
    provider = models.ForeignKey("clinic.Provider", null=True, blank=True, on_delete=models.PROTECT)
    provider_was_active = models.BooleanField(default=False)


class VisitAmendment(models.Model):
    """Append-only application record; the original signed note stays intact."""
    visit = models.ForeignKey("clinic.Visit", on_delete=models.PROTECT, related_name="workspace_amendments")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=255)
    clinical_addendum = models.TextField(max_length=8000)
    patient_addendum = models.TextField(max_length=4000, blank=True)

    class Meta:
        ordering = ["created_at", "pk"]
