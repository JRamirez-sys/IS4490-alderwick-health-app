import datetime
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import render, redirect
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from accounts.models import User
from audit.utils import log_event
from clinic.models import Provider, Office, AppointmentType
from clinic.services import available_slots, SlotUnavailable
from .permissions import actor, require, deny, patient_scope, appointment_scope, providers_for
from . import services, archives
from .models import ArchivedPatient, ArchivedStaff

@login_required
@never_cache
def dashboard(request):
    user = actor(request)
    ctx = {"role": user.role}
    if user.role in (User.Role.ADMIN, User.Role.DOCTOR, User.Role.AI_ENGINEER):
        ctx["metrics"] = services.monitoring(request)
    if user.role != User.Role.AI_ENGINEER:
        query = request.GET.get("q", "").strip()[:100]
        patients = patient_scope(request)
        if query:
            patients = patients.filter(Q(first_name__icontains=query)|Q(last_name__icontains=query)|Q(mrn__iexact=query))
        ctx.update(patients=patients.order_by("last_name","first_name","pk")[:100], query=query,
                   appointments=appointment_scope(request).filter(start__gte=timezone.now()).select_related("patient","provider","office").order_by("start")[:25])
    return render(request,"staff_profiles/dashboard.html",ctx)

@login_required
@never_cache
def patient_detail(request, pk):
    user = actor(request)
    return render(request,"staff_profiles/patient.html",{"profile":services.profile_snapshot(request,pk),"role":user.role})

@login_required
@never_cache
@require_http_methods(["GET","POST"])
def prepare(request, action, pk=None, record=None):
    form = services.action_form(request,action,pk,record,request.POST if request.method=="POST" else None)
    if request.method=="POST" and form.is_valid():
        payload = {k:request.POST.get(k,"") for k in form.fields}
        # HTML unchecked checkboxes are absent. Django interprets "" as false.
        try:
            info = services.propose(request,action=action,target_id=pk,record_id=record,payload=payload)
            return redirect(info["confirmation_path"])
        except ValidationError as exc:
            form.add_error(None,exc)
    return render(request,"staff_profiles/form.html",{"form":form,"heading":action.replace("."," ").title(),"patient_id":pk})

@login_required
@never_cache
@require_http_methods(["GET","POST"])
def confirm(request, proposal_id):
    p = services.proposal_for(request,proposal_id)
    preview = services.confirmation_preview(request,p)
    if request.method=="POST":
        if request.POST.get("decision")=="cancel":
            p.delete()
            return redirect("staff_profiles:dashboard")
        if request.POST.get("decision")!="confirm":
            return render(request,"staff_profiles/confirm.html",{"proposal":p,"preview":preview,"error":"Explicit confirmation required."},status=400)
        try:
            pk=services._confirm_browser_action(request,proposal_id)
        except (ValidationError, SlotUnavailable, IntegrityError) as exc:
            return render(request,"staff_profiles/confirm.html",{"proposal":p,"preview":preview,"error":"Change not saved. Prepare a fresh proposal."},status=409)
        messages.success(request,"Confirmed change saved and audited.")
        return redirect("staff_profiles:patient",pk=pk)
    return render(request,"staff_profiles/confirm.html",{"proposal":p,"preview":preview})

@login_required
@never_cache
def availability(request):
    user=require(request,"schedule.read")
    providers=providers_for(request)
    types=AppointmentType.objects.all()
    slots=[]
    provider=providers.filter(pk=request.GET.get("provider") or 0).first() if str(request.GET.get("provider","")).isdigit() else None
    kind=types.filter(pk=request.GET.get("kind") or 0).first() if str(request.GET.get("kind","")).isdigit() else None
    if provider and kind:
        office=user.office if user.role==User.Role.FRONT_OFFICE else None
        slots=available_slots(provider,timezone.localdate(),days=7,appointment_type=kind,office=office,limit=50)
    return render(request,"staff_profiles/availability.html",{"providers":providers,"types":types,"slots":slots})

class StaffForm(forms.Form):
    username=forms.CharField(max_length=150)
    first_name=forms.CharField(max_length=150)
    last_name=forms.CharField(max_length=150)
    role=forms.ChoiceField(choices=[(r.value,r.label) for r in (User.Role.FRONT_OFFICE,User.Role.DOCTOR,User.Role.AI_ENGINEER,User.Role.ADMIN)])
    office=forms.ModelChoiceField(queryset=Office.objects.all(),required=False)
    provider=forms.ModelChoiceField(queryset=Provider.objects.filter(user__isnull=True,is_active=True),required=False)
    password=forms.CharField(widget=forms.PasswordInput,required=False)
    confirm=forms.BooleanField(label="I confirm this staff account change")
    def clean(self):
        d=super().clean()
        if d.get("role")==User.Role.FRONT_OFFICE and not d.get("office"):
            self.add_error("office","Select a home office.")
        return d

@login_required
@never_cache
@require_http_methods(["GET","POST"])
def employees(request):
    user=require(request,"staff.manage")
    form=StaffForm(request.POST if request.method=="POST" else None)
    if request.method=="POST" and form.is_valid():
        d=form.cleaned_data
        try:
            with transaction.atomic():
                target=User.objects.select_for_update().filter(username=d["username"]).first()
                created=target is None
                if target is not None and (target.pk==user.pk or target.role==User.Role.PATIENT):
                    raise ValidationError("Cannot change your own account or a patient account.")
                if target is not None and ArchivedStaff.objects.filter(employee=target).exists():
                    raise ValidationError("Restore the archived staff account before editing it.")
                if target is None:
                    target=User(username=d["username"])
                    if not d["password"]:
                        raise ValidationError("A password is required for a new account.")
                    validate_password(d["password"],target)
                    target.set_password(d["password"])
                elif d["password"]:
                    raise ValidationError("Existing passwords are managed in Django admin.")
                existing_provider=Provider.objects.filter(user=target).first() if not created else None
                if d["role"]==User.Role.DOCTOR and not (existing_provider or d["provider"]):
                    raise ValidationError("Doctor accounts require an existing or unassigned active provider.")
                if d["provider"] and (existing_provider or d["role"]!=User.Role.DOCTOR):
                    raise ValidationError("Provider selection is invalid.")
                target.first_name=d["first_name"]; target.last_name=d["last_name"]
                target.role=d["role"]; target.office=d["office"]
                target.is_staff=target.is_superuser=(d["role"]==User.Role.ADMIN)
                target.full_clean(); target.save()
                if d["provider"]:
                    if not Provider.objects.filter(pk=d["provider"].pk,user__isnull=True).update(user=target):
                        raise ValidationError("Provider already assigned.")
                log_event(request,"staff_account_change",target=target,operation="create" if created else "update")
            messages.success(request,"Staff account saved.")
            return redirect("staff_profiles:employees")
        except (ValidationError,IntegrityError) as exc:
            form.add_error(None,exc if isinstance(exc,ValidationError) else "Account could not be saved.")
    return render(request,"staff_profiles/employees.html",{"form":form,"employees":User.objects.exclude(role=User.Role.PATIENT).order_by("username")[:200]})


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def archive_directory(request):
    require(request, "staff.manage")
    return render(request, "staff_profiles/archives.html", {
        "patients": ArchivedPatient.objects.select_related("patient").order_by("-archived_at")[:200],
        "staff": ArchivedStaff.objects.select_related("employee").order_by("-archived_at")[:200],
    })


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def archive_record(request, kind, pk, operation):
    target = archives.target_for(request, kind, pk)
    if operation not in ("archive", "restore"):
        deny(request, "unknown_archive_operation")
    context = {"target": target, "kind": kind, "operation": operation}
    if request.method == "POST":
        if request.POST.get("decision") != "confirm":
            return render(request, "staff_profiles/archive_confirm.html", {**context, "error": "Explicit confirmation required."}, status=400)
        try:
            archives.change_archive(request, kind, pk, operation)
        except ValidationError as exc:
            return render(request, "staff_profiles/archive_confirm.html", {**context, "error": " ".join(exc.messages)}, status=409)
        messages.success(request, "Confirmed archive change saved and audited.")
        return redirect("staff_profiles:archive_directory")
    return render(request, "staff_profiles/archive_confirm.html", context)
