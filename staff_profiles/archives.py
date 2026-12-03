"""Administrative archive operations. Retain records and patient portal access."""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from accounts.models import User
from audit.utils import log_event
from clinic.models import Appointment, Patient, Provider
from .models import ArchivedPatient, ArchivedStaff
from .permissions import require, deny


def target_for(request, kind, pk):
    user = require(request, "staff.manage")
    if kind == "patient":
        obj = Patient.objects.filter(pk=pk).first()
    elif kind == "staff":
        obj = User.objects.exclude(role=User.Role.PATIENT).filter(pk=pk).first()
        if obj and (obj.pk == user.pk or obj.role == User.Role.ADMIN):
            deny(request, "protected_staff_account")
    else:
        deny(request, "unknown_archive_kind")
    if obj is None:
        deny(request, "archive_target_missing")
    return obj


def unresolved_appointments(**scope):
    """Keep active care and future appointments intact before archival."""
    return Appointment.objects.filter(**scope).filter(
        Q(status=Appointment.Status.CHECKED_IN)
        | Q(status=Appointment.Status.SCHEDULED, end__gt=timezone.now())
    )


@transaction.atomic
def change_archive(request, kind, pk, operation):
    actor = require(request, "staff.manage")
    target = target_for(request, kind, pk)
    if operation not in ("archive", "restore"):
        raise ValidationError("Invalid operation.")
    if kind == "patient":
        target = Patient.objects.select_for_update().get(pk=target.pk)
        marker = ArchivedPatient.objects.filter(patient=target).first()
        if operation == "archive":
            if marker:
                raise ValidationError("Patient is already archived.")
            if unresolved_appointments(patient=target).exists():
                raise ValidationError("Resolve upcoming or checked-in appointments before archiving.")
            ArchivedPatient.objects.create(patient=target, archived_by=actor)
        else:
            if not marker:
                raise ValidationError("Patient is not archived.")
            marker.delete()
        log_event(request, "patient_" + operation, patient=target, target=target)
    else:
        target = User.objects.select_for_update().get(pk=target.pk)
        if target.pk == actor.pk or target.role in (User.Role.ADMIN, User.Role.PATIENT):
            deny(request, "protected_staff_account")
        marker = ArchivedStaff.objects.filter(employee=target).first()
        provider = Provider.objects.select_for_update().filter(user=target).first()
        if operation == "archive":
            if marker or not target.is_active:
                raise ValidationError("Staff account is already inactive.")
            if provider and unresolved_appointments(provider=provider).exists():
                raise ValidationError("Resolve upcoming or checked-in appointments before archiving.")
            ArchivedStaff.objects.create(employee=target, archived_by=actor, provider=provider, provider_was_active=bool(provider and provider.is_active))
            target.is_active = False
            target.save(update_fields=["is_active"])
            if provider:
                provider.is_active = False
                provider.save(update_fields=["is_active"])
        else:
            if not marker or target.is_active or marker.provider_id != (provider.pk if provider else None):
                raise ValidationError("Archive state changed; review the account.")
            target.is_active = True
            target.save(update_fields=["is_active"])
            if provider:
                provider.is_active = marker.provider_was_active
                provider.save(update_fields=["is_active"])
            marker.delete()
        log_event(request, "staff_" + operation, target=target)
