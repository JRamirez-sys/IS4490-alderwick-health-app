"""Shared deterministic read/proposal interface. Never pass a model-supplied actor."""
import datetime
import hashlib
import json
from django import forms
from django.core.exceptions import ValidationError, PermissionDenied
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, transaction
from django.db.models import Avg, Count
from django.utils import timezone
from accounts.models import User
from audit.models import AuditLog
from audit.utils import log_event
from aiops.models import AIOperation
from clinic.models import Allergy, Problem, Medication, Patient, Provider, Appointment, AppointmentType, Office, Visit, LabResult
from clinic.services import available_slots, book_appointment, parse_slot_value, SlotUnavailable
from .models import Proposal, VisitAmendment
from .permissions import actor, require, deny, patient_for, patient_scope, appointment_scope, providers_for

DEMOGRAPHICS = ("first_name", "last_name", "preferred_name", "date_of_birth", "sex", "phone", "email", "address_line", "city", "state", "postal_code", "preferred_language", "insurance_plan", "insurance_member_id", "guardian_name", "emergency_contact_name", "emergency_contact_relationship", "emergency_contact_phone")
FRONT_EDIT_FIELDS = ("preferred_name", "phone", "email", "address_line", "city", "state", "postal_code", "preferred_language", "insurance_plan", "insurance_member_id", "emergency_contact_name", "emergency_contact_relationship", "emergency_contact_phone")
FRONT_FIELDS = ("first_name", "last_name", "date_of_birth", *FRONT_EDIT_FIELDS)
CLINICAL_FIELDS = {
    "allergy": (Allergy, ("substance", "reaction", "severity", "recorded_on")),
    "condition": (Problem, ("description", "icd10_code", "status", "onset_date", "resolved_date")),
    "medication": (Medication, ("name", "dose", "route", "frequency", "instructions", "start_date", "end_date", "is_active")),
    "lab": (LabResult, ("panel", "test_name", "value", "unit", "reference_range", "flag", "collected_on", "resulted_on", "comment")),
    "visit.draft": (Visit, ("visit_date", "visit_type", "chief_complaint", "blood_pressure", "heart_rate", "temperature_f", "weight_lb", "height_in", "oxygen_saturation", "subjective", "objective", "assessment", "plan", "patient_instructions")),
}
ACTIONS = ("patient.create", "patient.edit", *CLINICAL_FIELDS, "visit.create", "visit.sign", "visit.amend", "appointment.book", "appointment.cancel", "appointment.reschedule")

def _values(obj, fields):
    return {f: getattr(obj, f + "_id", getattr(obj, f)) for f in fields}

def profile_snapshot(request, patient_id):
    user = require(request, "patient.read")
    patient = patient_for(request, patient_id)
    fields = FRONT_FIELDS if user.role == User.Role.FRONT_OFFICE else DEMOGRAPHICS
    result = {"id": patient.pk, "demographics": _values(patient, fields)}
    appointments = appointment_scope(request).filter(patient=patient).order_by("-start")[:50]
    result["appointments"] = list(appointments.values("id", "start", "end", "status", "provider_id", "office_id"))
    if user.role != User.Role.FRONT_OFFICE:
        require(request, "clinical.read")
        for name, (model, fields) in CLINICAL_FIELDS.items():
            result[name] = list(model.objects.filter(patient=patient).order_by("pk").values("id", *fields)[:100])
        result["visits"] = list(Visit.objects.filter(patient=patient).order_by("-visit_date").values("id", "visit_date", "assessment", "plan", "status")[:50])
        result["amendments"] = list(VisitAmendment.objects.filter(visit__patient=patient).order_by("created_at", "pk").values("visit_id", "author__first_name", "author__last_name", "created_at", "reason", "clinical_addendum", "patient_addendum")[:100])
        result["labs"] = list(LabResult.objects.filter(patient=patient).order_by("-collected_on").values("id", "test_name", "value", "unit", "flag", "collected_on")[:100])
    log_event(request, AuditLog.Action.VIEW_PATIENT_PROFILE, patient=patient, target=patient)
    return json.loads(json.dumps(result, cls=DjangoJSONEncoder))

def monitoring(request):
    require(request, "monitor.read")
    since = timezone.now() - datetime.timedelta(days=7)
    recent = AuditLog.objects.filter(timestamp__gte=since)
    ai = AIOperation.objects.filter(created_at__gte=since)
    # Deliberately return aggregates only, not logs, IPs, prompts, or patient identifiers.
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        db_ok = cursor.fetchone()[0] == 1
    return {"Patient profiles": Patient.objects.count(),
            "Active staff": User.objects.filter(is_active=True).exclude(role=User.Role.PATIENT).count(),
            "Database reachable": "Yes" if db_ok else "No",
            "Denied access (7 days)": recent.filter(action=AuditLog.Action.ACCESS_DENIED).count(),
            "Failed sign-ins (7 days)": recent.filter(action=AuditLog.Action.LOGIN_FAILED).count(),
            "AI operations (7 days)": ai.count(),
            "AI average duration (ms)": round(ai.aggregate(v=Avg("duration_ms"))["v"] or 0),
            "AI status counts": {r["status"]: r["n"] for r in ai.values("status").annotate(n=Count("id"))}}

class BookingForm(forms.Form):
    provider = forms.ModelChoiceField(queryset=Provider.objects.none())
    office = forms.ModelChoiceField(queryset=Office.objects.none())
    appointment_type = forms.ModelChoiceField(queryset=AppointmentType.objects.all())
    slot = forms.CharField(max_length=100, help_text="Choose a slot shown in availability, then paste its slot code.")
    def __init__(self, *args, request, **kwargs):
        super().__init__(*args, **kwargs)
        user = require(request, "schedule.edit")
        self.fields["provider"].queryset = providers_for(request)
        self.fields["office"].queryset = Office.objects.filter(pk=user.office_id) if user.role == User.Role.FRONT_OFFICE else Office.objects.all()
    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        try:
            office_id, start = parse_slot_value(data["slot"])
        except (ValueError, TypeError, OverflowError):
            raise forms.ValidationError("Invalid slot code.")
        if office_id != data["office"].pk:
            raise forms.ValidationError("Slot does not match office.")
        if not any(s.start == start for s in available_slots(data["provider"], timezone.localtime(start).date(), days=1, appointment_type=data["appointment_type"], office=data["office"])):
            raise forms.ValidationError("Slot is not available.")
        data["start"] = start
        return data

def _form(request, action, target_id=None, record_id=None, data=None):
    if action not in ACTIONS:
        deny(request, "unknown_action")
    user = actor(request)
    patient = instance = None
    if action == "patient.create":
        require(request, "patient.create")
        if target_id or record_id:
            deny(request)
        fields = DEMOGRAPHICS + (("primary_provider", "primary_office") if user.role == User.Role.ADMIN else ())
        form = forms.modelform_factory(Patient, fields=fields)(data=data)
    elif action == "patient.edit":
        patient = patient_for(request, target_id, "patient.edit")
        instance = patient
        if record_id:
            deny(request)
        form = forms.modelform_factory(Patient, fields=FRONT_EDIT_FIELDS if user.role == User.Role.FRONT_OFFICE else DEMOGRAPHICS)(data=data, instance=patient)
    elif action in CLINICAL_FIELDS:
        patient = patient_for(request, target_id, "clinical.edit")
        model, fields = CLINICAL_FIELDS[action]
        if record_id:
            instance = model.objects.filter(pk=record_id, patient=patient).first()
            if instance is None:
                deny(request, "record_scope")
        if action == "visit.draft":
            if instance is None or instance.is_signed or (user.role == User.Role.DOCTOR and instance.provider_id != user.provider.pk):
                deny(request, "draft_author_required")
        form = forms.modelform_factory(model, fields=fields)(data=data, instance=instance)
    elif action == "visit.create":
        patient = patient_for(request, target_id, "clinical.edit")
        if user.role != User.Role.DOCTOR or record_id:
            deny(request, "draft_author_required")
        fields = CLINICAL_FIELDS["visit.draft"][1]
        form = forms.modelform_factory(Visit, fields=fields)(data=data)
    elif action == "visit.amend":
        patient = patient_for(request, target_id, "clinical.edit")
        instance = Visit.objects.filter(pk=record_id, patient=patient, status=Visit.Status.SIGNED).first()
        if instance is None or user.role != User.Role.DOCTOR or instance.provider_id != user.provider.pk:
            deny(request, "signed_note_author_required")
        form = forms.modelform_factory(VisitAmendment, fields=("reason", "clinical_addendum", "patient_addendum"))(data=data)
    elif action == "visit.sign":
        patient = patient_for(request, target_id, "clinical.edit")
        instance = Visit.objects.filter(pk=record_id, patient=patient, status=Visit.Status.DRAFT).first()
        if instance is None or user.role != User.Role.DOCTOR or instance.provider_id != user.provider.pk:
            deny(request, "draft_author_required")
        if not instance.assessment or not instance.plan:
            raise ValidationError("Assessment and plan are required before signing.")
        form = forms.Form(data=data)
    elif action in ("appointment.book", "appointment.reschedule"):
        patient = patient_for(request, target_id, "schedule.edit")
        if action == "appointment.reschedule":
            instance = appointment_scope(request, "schedule.edit").filter(pk=record_id, patient=patient).first()
            if instance is None or not instance.is_upcoming():
                deny(request, "appointment_scope_or_status")
        elif record_id:
            deny(request)
        form = BookingForm(data=data, request=request, initial={"provider": instance.provider_id, "office": instance.office_id, "appointment_type": instance.appointment_type_id} if instance else None)
    else:
        patient = patient_for(request, target_id, "schedule.edit")
        instance = appointment_scope(request, "schedule.edit").filter(pk=record_id, patient=patient).first()
        if instance is None or not instance.is_upcoming():
            deny(request, "appointment_scope_or_status")
        form = forms.Form(data=data)
    # Snapshot before ModelForm.is_valid mutates its instance.
    raw = {"actor": [user.pk, user.role, user.is_staff, user.is_superuser, user.office_id],
           "patient": patient.pk if patient else None,
           "record": {f.attname: getattr(instance, f.attname) for f in instance._meta.concrete_fields} if instance else None}
    fingerprint = hashlib.sha256(json.dumps(raw, cls=DjangoJSONEncoder, sort_keys=True).encode()).hexdigest()
    return user, patient, instance, form, fingerprint

def action_form(request, action, target_id=None, record_id=None, data=None):
    return _form(request, action, target_id, record_id, data)[3]

def _session_digest(request):
    if not request.session.session_key:
        request.session.save()
    return hashlib.sha256(request.session.session_key.encode()).hexdigest()

def propose(request, *, action, target_id=None, record_id=None, payload):
    """Chatbot-callable: validate and stage only. No clinical write or confirmation."""
    if not isinstance(payload, dict) or any(not isinstance(k, str) or not isinstance(v, (str, int, bool, type(None))) for k,v in payload.items()):
        raise ValidationError("Use a flat object of form field values.")
    user, patient, instance, form, initial_fingerprint = _form(request, action, target_id, record_id)
    if set(payload) - set(form.fields):
        raise ValidationError("Unexpected field.")
    if instance is not None and (action == "patient.edit" or action in CLINICAL_FIELDS):
        # Partial updates preserve omitted fields; explicit empty values still clear optional fields.
        payload = {**form.initial, **payload}
    user, patient, instance, form, fingerprint = _form(request, action, target_id, record_id, payload)
    # A concurrent update between these reads must not turn omitted fields
    # from an earlier snapshot into explicit writes against a newer version.
    if initial_fingerprint != fingerprint:
        raise ValidationError("Record or permissions changed while preparing the proposal. Try again.")
    if not form.is_valid():
        raise ValidationError(form.errors.as_text())
    clean = {}
    for name, value in form.cleaned_data.items():
        if name not in form.fields:
            continue
        clean[name] = value.pk if hasattr(value, "pk") else value
    clean = json.loads(json.dumps(clean, cls=DjangoJSONEncoder))
    # Remove expired/consumed proposals; the audit trail remains.
    Proposal.objects.filter(actor=user, expires_at__lt=timezone.now()).delete()
    proposal = Proposal.objects.create(actor=user, session_digest=_session_digest(request), action=action,
        target_id=target_id, record_id=record_id, payload=clean, fingerprint=fingerprint,
        expires_at=timezone.now()+datetime.timedelta(minutes=5))
    log_event(request, "profile_proposal", target=proposal, operation=action)
    return {"proposal_id": str(proposal.pk), "confirmation_path": "/staff/profiles/confirm/" + str(proposal.pk) + "/"}

def proposal_for(request, proposal_id):
    user = actor(request)
    p = Proposal.objects.filter(pk=proposal_id, actor=user, session_digest=_session_digest(request),
        consumed_at__isnull=True, expires_at__gt=timezone.now()).first()
    if p is None:
        deny(request, "proposal_invalid")
    return p

def confirmation_preview(request, proposal):
    """Display exact proposed values and current values to the authorized human."""
    user, patient, instance, form, fingerprint = _form(request, proposal.action, proposal.target_id, proposal.record_id)
    rows = []
    def display(field, value):
        if value is None or value == "":
            return "—"
        if isinstance(field, forms.ModelChoiceField):
            return str(field.queryset.filter(pk=value).first() or value)
        if isinstance(field, forms.BooleanField):
            return "Yes" if value else "No"
        return str(value)
    for name, field in form.fields.items():
        old = form.initial.get(name)
        new = proposal.payload.get(name)
        rows.append({"label": field.label or name, "old": display(field, old), "new": display(field, new)})
    if proposal.action == "visit.create":
        rows.insert(0, {"label": "Clinical note", "old": "None", "new": "New unsigned draft; not released to patient portal"})
    if proposal.action == "visit.amend":
        rows.insert(0, {"label": "Signed visit", "old": str(instance), "new": "Append addendum; original note remains unchanged"})
        rows.append({"label": "Portal visibility", "old": "—", "new": "Only the patient addendum is shown in the patient portal"})
    if proposal.action == "visit.sign":
        rows = [{"label":"Visit note","old":str(instance),"new":"Signed; patient-visible visit summary released"}, {"label":"Assessment","old":instance.assessment,"new":instance.assessment},{"label":"Plan","old":instance.plan,"new":instance.plan},{"label":"Patient instructions","old":instance.patient_instructions,"new":instance.patient_instructions}]
    if proposal.action == "appointment.cancel":
        rows = [{"label":"Appointment","old":str(instance),"new":"Cancelled"}]
    return {"patient_name": patient.display_name if patient else "New patient",
            "rows": rows, "stale": fingerprint != proposal.fingerprint}

def _confirm_browser_action(request, proposal_id):
    """Private to the CSRF-protected browser view; never expose as an AI tool."""
    p = proposal_for(request, proposal_id)
    try:
        with transaction.atomic():
            claimed = Proposal.objects.filter(pk=p.pk, consumed_at__isnull=True, expires_at__gt=timezone.now()).update(consumed_at=timezone.now())
            if not claimed:
                raise ValidationError("Proposal expired or already used.")
            # Serialize confirmation against staff suspension and patient archival.
            # Re-read permissions and the record only after acquiring these locks.
            User.objects.select_for_update().get(pk=p.actor_id)
            if p.target_id is not None:
                Patient.objects.select_for_update().filter(pk=p.target_id).first()
            if p.action in ("appointment.book", "appointment.reschedule"):
                # Lock the destination provider before the slot availability check.
                Provider.objects.select_for_update().filter(pk=p.payload.get("provider")).first()
            if p.record_id is not None:
                if p.action in CLINICAL_FIELDS:
                    record_model = CLINICAL_FIELDS[p.action][0]
                elif p.action in ("visit.sign", "visit.amend"):
                    record_model = Visit
                elif p.action.startswith("appointment."):
                    record_model = Appointment
                else:
                    record_model = None
                if record_model is not None:
                    record_model.objects.select_for_update().filter(pk=p.record_id, patient_id=p.target_id).first()
            user, patient, instance, form, fingerprint = _form(request, p.action, p.target_id, p.record_id, p.payload)
            if fingerprint != p.fingerprint:
                raise ValidationError("Record or permissions changed. Prepare a new proposal.")
            if not form.is_valid():
                raise ValidationError(form.errors.as_text())
            if p.action == "patient.create":
                obj = form.save(commit=False)
                obj.mrn = Patient.generate_mrn()
                if user.role == User.Role.DOCTOR:
                    obj.primary_provider = user.provider
                    obj.primary_office = user.provider.offices.first()
                obj.full_clean()
                obj.save()
                patient = obj
                event = AuditLog.Action.REGISTER_PATIENT
            elif p.action in ("appointment.book", "appointment.reschedule"):
                d = form.cleaned_data
                end = d["start"] + datetime.timedelta(minutes=d["appointment_type"].duration_minutes)
                overlapping = Appointment.objects.filter(patient=patient, status__in=Appointment.BLOCKING_STATUSES, start__lt=end, end__gt=d["start"])
                if instance:
                    overlapping = overlapping.exclude(pk=instance.pk)
                if overlapping.exists():
                    raise ValidationError("Patient has an overlapping appointment.")
                if p.action == "appointment.reschedule":
                    obj = instance
                    obj.provider = d["provider"]
                    obj.office = d["office"]
                    obj.appointment_type = d["appointment_type"]
                    obj.start = d["start"]
                    obj.end = end
                    obj.full_clean()
                    obj.save(update_fields=["provider","office","appointment_type","start","end","updated_at"])
                    event = "appointment_reschedule"
                else:
                    obj = book_appointment(patient=patient, provider=d["provider"], office=d["office"], appointment_type=d["appointment_type"], start=d["start"], created_by=user)
                    event = AuditLog.Action.SCHEDULE_APPOINTMENT
            elif p.action == "visit.create":
                obj = form.save(commit=False)
                obj.patient = patient
                obj.provider = user.provider
                obj.full_clean()
                obj.save()
                event = AuditLog.Action.SAVE_VISIT_NOTE
            elif p.action == "visit.amend":
                obj = form.save(commit=False)
                obj.visit = instance
                obj.author = user
                obj.full_clean()
                obj.save()
                event = "visit_amendment"
            elif p.action == "visit.sign":
                obj = instance
                obj.sign(user)
                if obj.appointment and obj.appointment.status != Appointment.Status.COMPLETED:
                    obj.appointment.status = Appointment.Status.COMPLETED
                    obj.appointment.save(update_fields=["status","updated_at"])
                event = AuditLog.Action.SIGN_VISIT_NOTE
            elif p.action == "appointment.cancel":
                obj = instance
                obj.status = Appointment.Status.CANCELLED
                obj.save(update_fields=["status", "updated_at"])
                event = AuditLog.Action.CANCEL_APPOINTMENT
            else:
                obj = form.save(commit=False)
                if p.action in CLINICAL_FIELDS:
                    obj.patient = patient
                    if p.action == "medication" and user.role == User.Role.DOCTOR:
                        obj.prescriber = user.provider
                    if p.action == "lab" and user.role == User.Role.DOCTOR and not obj.ordered_by_id:
                        obj.ordered_by = user.provider
                obj.full_clean()
                obj.save()
                event = "profile_update" if p.action == "patient.edit" else "clinical_update"
            log_event(request, event, patient=patient, target=obj, operation=p.action)
            # Clear clinical proposal data after successful use, keep consumed marker.
            Proposal.objects.filter(pk=p.pk).update(payload={})
            return patient.pk
    except PermissionDenied:
        # The audit inside the rolled-back transaction would otherwise be lost.
        log_event(request, AuditLog.Action.ACCESS_DENIED, reason="confirmation_denied")
        raise
