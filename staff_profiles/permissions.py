"""Deny by default. Identity is obtained from the authenticated Django request."""
from django.core.exceptions import PermissionDenied
from accounts.models import User
from audit.models import AuditLog
from audit.utils import log_event
from clinic.models import Patient, Provider
from clinic.services import patients_for_provider

CLINICAL = frozenset({"patient.create", "patient.edit", "clinical.edit", "clinical.read", "patient.read", "schedule.read", "schedule.edit"})
ROLE_PERMISSIONS = {
    User.Role.ADMIN: CLINICAL | {"staff.manage", "monitor.read"},
    User.Role.DOCTOR: CLINICAL | {"monitor.read"},
    User.Role.FRONT_OFFICE: frozenset({"patient.read", "patient.edit", "schedule.read", "schedule.edit"}),
    User.Role.AI_ENGINEER: frozenset({"monitor.read"}),
}

def deny(request, reason="policy"):
    # Fixed reason only; no clinical content, payload or patient identifiers.
    log_event(request, AuditLog.Action.ACCESS_DENIED, reason=reason)
    raise PermissionDenied("You are not authorized for this operation.")

def actor(request):
    current = getattr(request, "user", None)
    if not getattr(current, "is_authenticated", False) or not current.pk:
        deny(request, "authentication_required")
    user = User.objects.filter(pk=current.pk, is_active=True).first()
    if user is None or user.role not in ROLE_PERMISSIONS:
        deny(request, "staff_required")
    if user.role == User.Role.ADMIN and not (user.is_staff and user.is_superuser):
        deny(request, "verified_superadmin_required")
    if user.role == User.Role.DOCTOR and not Provider.objects.filter(user=user, is_active=True).exists():
        deny(request, "active_provider_required")
    if user.role == User.Role.FRONT_OFFICE and not user.office_id:
        deny(request, "assigned_office_required")
    return user

def require(request, permission):
    user = actor(request)
    if permission not in ROLE_PERMISSIONS.get(user.role, ()):
        deny(request)
    return user

def patient_scope(request, permission="patient.read"):
    user = require(request, permission)
    if user.role == User.Role.ADMIN:
        return Patient.objects.filter(workspace_archive__isnull=True)
    if user.role == User.Role.DOCTOR:
        return patients_for_provider(user.provider).filter(workspace_archive__isnull=True)
    if user.role == User.Role.FRONT_OFFICE:
        from django.db.models import Q
        return Patient.objects.filter(Q(primary_office_id=user.office_id) | Q(appointments__office_id=user.office_id), workspace_archive__isnull=True).distinct()
    deny(request)

def patient_for(request, patient_id, permission="patient.read"):
    patient = patient_scope(request, permission).filter(pk=patient_id).first()
    if patient is None:
        deny(request, "record_scope")
    return patient

def appointment_scope(request, permission="schedule.read"):
    from clinic.models import Appointment
    user = require(request, permission)
    qs = Appointment.objects.filter(patient__workspace_archive__isnull=True)
    if user.role == User.Role.FRONT_OFFICE:
        return qs.filter(office_id=user.office_id)
    if user.role == User.Role.DOCTOR:
        return qs.filter(provider__user=user)
    return qs

def providers_for(request):
    user = require(request, "schedule.read")
    qs = Provider.objects.filter(is_active=True)
    if user.role == User.Role.DOCTOR:
        return qs.filter(user=user)
    if user.role == User.Role.FRONT_OFFICE:
        return qs.filter(offices=user.office)
    return qs
