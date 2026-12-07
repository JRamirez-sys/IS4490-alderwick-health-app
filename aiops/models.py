from django.conf import settings
from django.db import models


def default_target_languages():
    return ["English", "Spanish", "Vietnamese", "Arabic", "Mandarin"]


class AIOperation(models.Model):
    class Operation(models.TextChoices):
        TEXT_GENERATION = "text_generation", "Text generation"
        MESSAGE_TRANSLATION = "message_translation", "Message translation"
        APPOINTMENT_REQUEST_TRANSLATION = "appointment_request_translation", "Appointment request translation"
        PORTAL_PAGE_TRANSLATION = "portal_page_translation", "Portal page translation"
        STAFF_POLICY_ASSISTANT = "staff_policy_assistant", "Staff policy assistant"
        DAILY_OPERATIONS_BRIEF = "daily_operations_brief", "Daily operations brief"
        MEDICINE_LOOKUP = "medicine_lookup", "Medicine lookup"
        CLINICIAN_DOCUMENT_DRAFT = "clinician_document_draft", "Clinician document draft"
        PORTAL_HEALTH_LOOKUP = "portal_health_lookup", "Patient portal health lookup"
        PATIENT_RECORD_LOOKUP = "patient_record_lookup", "Patient record lookup"
        PUBLIC_WEBSITE_ASSISTANT = "public_website_assistant", "Public website assistant"
        PUBLIC_VISITOR_CHAT_RAG = "public_visitor_chat_rag", "Public visitor chatbot RAG"
        PUBLIC_PROVIDER_CONCIERGE = "public_provider_concierge", "Public provider concierge"
        PUBLIC_SPECIALTY_SEARCH = "public_specialty_search", "Public specialty web search"
        PUBLIC_POLICY_SUMMARY = "public_policy_summary", "Public policy summary"
        PUBLIC_INSURANCE_SUMMARY = "public_insurance_summary", "Public insurance summary"
        PUBLIC_APPOINTMENT_SUMMARY = "public_appointment_summary", "Public appointment summary"
        AI_OBSERVABILITY_REVIEW = "ai_observability_review", "AI observability review"
        AI_AUDIT_REVIEW = "ai_audit_review", "AI audit review"

    class Status(models.TextChoices):
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    operation = models.CharField(max_length=32, choices=Operation.choices, db_index=True)
    status = models.CharField(max_length=12, choices=Status.choices, db_index=True)
    model = models.CharField(max_length=120)
    actor_role = models.CharField(max_length=20, blank=True)
    target_language = models.CharField(max_length=40, blank=True)
    input_count = models.PositiveIntegerField(default=1)
    duration_ms = models.PositiveIntegerField(default=0)
    error_type = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "AI operation"

    def __str__(self):
        return f"{self.get_operation_display()} ({self.get_status_display()})"


class AIConfiguration(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    translation_enabled = models.BooleanField(default=True)
    selected_model = models.CharField(max_length=120, blank=True)
    target_languages = models.JSONField(
        default=default_target_languages,
        blank=True,
    )
    supplemental_instruction = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    draft_translation_enabled = models.BooleanField(null=True, blank=True)
    draft_selected_model = models.CharField(max_length=120, blank=True)
    draft_target_languages = models.JSONField(null=True, blank=True)
    draft_supplemental_instruction = models.TextField(blank=True)
    draft_updated_at = models.DateTimeField(null=True, blank=True)
    draft_updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    class Meta:
        verbose_name = "AI configuration"

    @property
    def has_draft(self):
        return self.draft_updated_at is not None

    def __str__(self):
        return "Alderwick AI configuration"


class AIMonthlyReport(models.Model):
    report_month = models.DateField(unique=True)
    pdf_content = models.BinaryField()
    report_data = models.JSONField(default=dict, blank=True)
    generated_at = models.DateTimeField(auto_now_add=True, db_index=True)
    generated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="generated_ai_reports",
    )
    generated_automatically = models.BooleanField(default=False)
    ai_review = models.TextField(blank=True)
    ai_reviewed_at = models.DateTimeField(null=True, blank=True)
    ai_reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="reviewed_ai_reports",
    )

    class Meta:
        ordering = ["-report_month"]
        verbose_name = "monthly AI usage report"

    def __str__(self):
        return f"AI usage report for {self.report_month:%B %Y}"
