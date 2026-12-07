from django.conf import settings

from clinic.models import Patient

PRACTICE = {
    "name": "Alderwick Family Health",
    "main_phone": "(801) 555-0100",
    "billing_phone": "(801) 555-0199",
    "nurse_line": "(801) 555-0190",
}


def practice(request):
    return {"practice": PRACTICE, "debug_banner": settings.DEBUG}


def ai_translation(request):
    resolver_match = getattr(request, "resolver_match", None)
    if not resolver_match or resolver_match.app_name not in {"portal", "frontdesk", "clinician", "public"}:
        return {}

    from aiops.models import AIConfiguration

    enabled = AIConfiguration.objects.filter(pk=1).values_list("translation_enabled", flat=True).first()
    context = {"ai_translation_enabled": enabled if enabled is not None else True}
    if (
        resolver_match.app_name == "public"
        and request.user.is_authenticated
        and getattr(request.user, "is_patient", False)
    ):
        try:
            patient = request.user.patient
        except Patient.DoesNotExist:
            # A patient account without a linked record cannot translate content.
            return context
        if patient.preferred_language and not patient.prefers_english:
            context["public_translation_patient"] = patient
    return context
