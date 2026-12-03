from django.conf import settings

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
    if not resolver_match or resolver_match.app_name not in {"portal", "frontdesk", "clinician"}:
        return {}

    from aiops.models import AIConfiguration

    enabled = AIConfiguration.objects.filter(pk=1).values_list("translation_enabled", flat=True).first()
    return {"ai_translation_enabled": enabled if enabled is not None else True}
