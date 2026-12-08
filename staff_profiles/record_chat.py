"""Explicit legacy MRN command protocol; natural-language record turns use the AI dispatcher."""
import json
import re
from django.http import JsonResponse
from django.core.exceptions import ValidationError, PermissionDenied
from django.urls import reverse
from accounts.models import User
from . import services
from .permissions import require, patient_scope, deny

PREFIX = re.compile(r"^record\s+(?=[A-Za-z0-9-]*\d)[A-Za-z][A-Za-z0-9-]{2,19}(?:\s|$)", re.I)
COMMAND = re.compile(r"^record\s+(\S+)\s+(.+)$", re.I | re.S)
UPDATE = re.compile(r"^(?:change|update|set)\s+(.+?)\s+to\s+(.+)$", re.I | re.S)
ALIASES = {"phone": "phone", "phone number": "phone", "email": "email",
           "preferred name": "preferred_name", "address": "address_line",
           "city": "city", "state": "state", "zip": "postal_code",
           "preferred language": "preferred_language", "insurance member id": "insurance_member_id"}
HELP = ("Use record MRN show; record MRN change phone to VALUE; "
        "or record MRN propose followed by a JSON object with action, optional record_id, and payload. "
        "Use the exact MRN. Every change requires human browser confirmation.")

def response(answer, links=()):
    return JsonResponse({"answer": answer, "sources": [{"title": title, "url": url} for title,url in links], "record_mode": True, "response_engine": "database"})

def dispatch_legacy(request, payload):
    if not isinstance(payload, dict):
        return None
    messages = payload.get("messages")
    if not isinstance(messages, list) or not messages:
        return None
    # Do not send any record-mode transcript to the reference model, including
    # browser-provided prior replies. Require a fresh conversation to switch modes.
    record_turn = any(isinstance(m, dict) and isinstance(m.get("content"), str)
                      and PREFIX.match(m["content"].strip())
                      for m in messages)
    if not record_turn:
        return None
    user = require(request, "patient.read")
    if user.role not in (User.Role.DOCTOR, User.Role.FRONT_OFFICE):
        deny(request, "record_assistant_role")
    request.session["staff_record_private"] = True
    last = messages[-1]
    if not isinstance(last, dict) or last.get("role") != "user" or not isinstance(last.get("content"), str):
        return JsonResponse({"error":"Invalid record request."}, status=400)
    text = last["content"].strip()
    if len(text) > 4000:
        return JsonResponse({"error":"Record command is too long."}, status=400)
    if not PREFIX.match(text):
        return response("Start a fresh conversation before asking a general question. Record transcripts are not sent to the external model.")
    match = COMMAND.fullmatch(text)
    if not match:
        return response(HELP)
    mrn, command = match.groups()
    patient = patient_scope(request).filter(mrn__iexact=mrn).first()
    if patient is None:
        deny(request, "record_scope")
    try:
        if command.lower().strip() in ("show", "show profile", "show records"):
            services.profile_snapshot(request, patient.pk)
            return response("Open the authorized patient profile to review current records.", [("View patient profile", reverse("staff_profiles:patient",args=[patient.pk]))])
        if command.lower().strip() in ("availability", "find availability"):
            require(request, "schedule.read")
            return response("Open the available appointment slots.", [("Find availability", reverse("staff_profiles:availability"))])
        if command.lower().strip() in ("edit insurance", "edit profile", "edit contact information"):
            require(request, "patient.edit")
            return response("Open the authorized form. Review and confirm any changes.", [("Edit profile", reverse("staff_profiles:prepare",args=["patient.edit",patient.pk]))])
        update = UPDATE.fullmatch(command)
        if update:
            field = ALIASES.get(update.group(1).strip().lower())
            if field is None:
                return response(HELP)
            args = {"action":"patient.edit", "payload":{field:update.group(2).strip()}}
        elif command.lower().startswith("propose "):
            args = json.loads(command[8:])
            if not isinstance(args, dict) or set(args)-{"action","record_id","payload"}:
                raise ValidationError("Invalid proposal fields.")
            if not isinstance(args.get("action"),str) or args["action"] not in services.ACTIONS or args["action"]=="patient.create":
                raise ValidationError("Invalid patient-scoped action.")
            record_id = args.get("record_id")
            if record_id is not None and (type(record_id) is not int or record_id <= 0):
                raise ValidationError("Invalid record ID.")
            if not isinstance(args.get("payload"),dict):
                raise ValidationError("A payload object is required.")
        else:
            return response(HELP)
        staged = services.propose(request, target_id=patient.pk, **args)
        return response("Proposal prepared. No patient data has changed. Review the exact values and confirm in your browser.", [("Review and confirm proposed change",staged["confirmation_path"])])
    except (ValidationError, ValueError, TypeError):
        return JsonResponse({"error":"The record change could not be prepared. Check the authorized fields and values."},status=400)
    except PermissionDenied:
        raise

def dispatch(request, payload):
    from .conversation import dispatch_conversation
    reply = dispatch_conversation(request, payload)
    return reply if reply is not None else dispatch_legacy(request, payload)
