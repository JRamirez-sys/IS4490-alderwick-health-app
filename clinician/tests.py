import datetime
import json
from unittest import mock

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from aiops.models import AIOperation
from audit.models import AuditLog
from clinic import gemini
from clinic.models import Allergy, Appointment, LabResult, Message, MessageThread, Visit
from clinic.operations_brief import operations_brief_session_key
from clinic.testing import (
    local_dt,
    make_appointment,
    make_patient,
    make_provider,
    make_thread,
    make_user,
    make_visit,
    tomorrow,
)


class ClinicianTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.provider = make_provider(first_name="James", last_name="Whitaker")
        cls.colleague = make_provider()
        cls.patient = make_patient(provider=cls.provider)
        cls.stranger = make_patient(provider=cls.colleague)

    def setUp(self):
        self.client.force_login(self.provider.user)


class ClinicianAccessTests(ClinicianTestCase):
    def test_other_roles_denied(self):
        for role in ("patient", "front_office", "ai_engineer"):
            with self.subTest(role=role):
                self.client.force_login(make_user(role))
                self.assertEqual(self.client.get(reverse("clinician:dashboard")).status_code, 403)

    def test_doctor_without_provider_profile_gets_404(self):
        self.client.force_login(make_user("doctor"))
        self.assertEqual(self.client.get(reverse("clinician:dashboard")).status_code, 404)

    def test_pages_render(self):
        for name in ("dashboard", "schedule", "patients", "inbox", "document_generator"):
            with self.subTest(page=name):
                self.assertEqual(self.client.get(reverse(f"clinician:{name}")).status_code, 200)


class ClinicianDocumentGeneratorTests(ClinicianTestCase):
    def test_generator_explains_review_and_prescription_safety(self):
        response = self.client.get(reverse("clinician:document_generator"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Work or school absence note")
        self.assertContains(response, "Patient details are entered manually and are not sent to AI.")
        self.assertContains(response, "Medication order template")
        self.assertContains(response, "No medication or dose is generated or changed by AI.")

    def test_absence_note_ai_draft_uses_temperature_zero_without_patient_details(self):
        with mock.patch(
            "clinician.documents.gemini.generate_text",
            return_value="Please excuse the above-named patient for the dates indicated.",
        ) as generate:
            response = self.client.post(
                reverse("clinician:absence_note_draft"),
                data=json.dumps({"patient_name": "Private Test Name", "absence_start": "2026-01-02"}),
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"draft": "Please excuse the above-named patient for the dates indicated."},
        )
        self.assertNotIn("Private Test Name", generate.call_args.args[0])
        self.assertEqual(generate.call_args.kwargs["temperature"], 0)
        self.assertEqual(
            generate.call_args.kwargs["operation"],
            AIOperation.Operation.CLINICIAN_DOCUMENT_DRAFT,
        )
        self.assertEqual(generate.call_args.kwargs["actor_role"], "doctor")

    def test_absence_note_download_is_a_pdf_and_does_not_call_ai(self):
        with mock.patch("clinician.documents.gemini.generate_text") as generate:
            response = self.client.post(
                reverse("clinician:download_document"),
                {
                    "document_type": "absence_note",
                    "patient_name": "Taylor Patient",
                    "absence_start": "2026-01-02",
                    "absence_end": "2026-01-03",
                    "return_date": "2026-01-04",
                    "draft_text": "Please excuse the above-named patient for the dates indicated.",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response.content.startswith(b"%PDF"))
        self.assertIn("work-school-absence-note-draft.pdf", response["Content-Disposition"])
        generate.assert_not_called()

    def test_medication_template_uses_only_doctor_entered_details(self):
        with (
            mock.patch("clinician.views.build_medication_template_pdf", return_value=b"%PDF-template") as build_pdf,
            mock.patch("clinician.documents.gemini.generate_text") as generate,
        ):
            response = self.client.post(
                reverse("clinician:download_document"),
                {
                    "document_type": "medication_template",
                    "patient_name": "Taylor Patient",
                    "medication": "Example Medicine",
                    "strength": "10 mg",
                    "directions": "Take as directed by the prescriber.",
                    "quantity": "30",
                    "refills": "0",
                    "pharmacy": "Example Pharmacy",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertEqual(
            build_pdf.call_args.kwargs["form_data"]["medication"],
            "Example Medicine",
        )
        self.assertEqual(build_pdf.call_args.kwargs["form_data"]["strength"], "10 mg")
        generate.assert_not_called()

    def test_invalid_absence_dates_are_rejected(self):
        response = self.client.post(
            reverse("clinician:download_document"),
            {
                "document_type": "absence_note",
                "patient_name": "Taylor Patient",
                "absence_start": "2026-01-04",
                "absence_end": "2026-01-03",
                "return_date": "",
                "draft_text": "Please excuse the above-named patient.",
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "The last day cannot be before the first day.", status_code=400)

    def test_non_clinicians_cannot_generate_or_download_documents(self):
        for role in ("patient", "front_office", "ai_engineer"):
            with self.subTest(role=role):
                self.client.force_login(make_user(role))
                self.assertEqual(self.client.get(reverse("clinician:document_generator")).status_code, 403)
                self.assertEqual(self.client.post(reverse("clinician:absence_note_draft")).status_code, 403)
                self.assertEqual(self.client.post(reverse("clinician:download_document")).status_code, 403)


class DashboardAndScheduleTests(ClinicianTestCase):
    def test_dashboard_lists_today_drafts_and_messages(self):
        today = local_dt(timezone.localdate(), 23, 0)
        appointment = make_appointment(patient=self.patient, provider=self.provider, start=today)
        draft = make_visit(patient=self.patient, provider=self.provider, status=Visit.Status.DRAFT)
        thread = make_thread(patient=self.patient, category="clinical")
        LabResult.objects.create(
            patient=self.patient, ordered_by=self.provider, test_name="LDL", value="180",
            flag=LabResult.Flag.HIGH, collected_on=timezone.localdate(),
        )
        context = self.client.get(reverse("clinician:dashboard")).context
        self.assertIn(appointment, context["todays"])
        self.assertIn(draft, context["drafts"])
        self.assertIn(thread, context["inbox"])
        self.assertEqual(context["awaiting_count"], 1)
        self.assertEqual(len(context["abnormal_labs"]), 1)

    def test_operations_calendar_shows_only_the_current_provider_schedule(self):
        appointment = make_appointment(
            patient=self.patient,
            provider=self.provider,
            start=local_dt(timezone.localdate(), 10),
        )
        make_appointment(
            patient=self.stranger,
            provider=self.colleague,
            start=local_dt(timezone.localdate(), 11),
        )

        response = self.client.get(reverse("clinician:dashboard"))

        self.assertIn(appointment, response.context["operations_calendar_days"][0]["appointments"])
        self.assertContains(response, self.patient.full_name)
        self.assertNotContains(response, self.stranger.full_name)

    def test_existing_brief_session_without_new_summary_fields_still_loads(self):
        session = self.client.session
        session[operations_brief_session_key(self.provider.user)] = {
            "items": [
                {
                    "key": "unsigned_notes",
                    "label": "Unsigned notes",
                    "count": 1,
                    "over_24h": 0,
                    "oldest_age_hours": 1,
                    "url": "#notes",
                }
            ],
            "error": "",
            "ai_prioritized": True,
        }
        session.save()

        response = self.client.get(reverse("clinician:dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Unsigned notes")
        self.assertNotContains(response, "AI-generated overview")

    @mock.patch(
        "clinician.views.get_operations_tasks",
        return_value=[
            {
                "key": "unsigned_notes",
                "label": "Unsigned notes",
                "count": 1,
                "over_24h": 1,
                "oldest_age_hours": 72,
            }
        ],
    )
    @mock.patch("clinician.views.generate_operations_summary", return_value="One appointment this week.")
    @mock.patch(
        "clinician.views.prioritize_operations_tasks",
        side_effect=lambda tasks, role: tasks,
    )
    def test_dashboard_generates_operations_brief_for_current_provider(
        self, prioritize, generate_summary, get_tasks
    ):
        post_response = self.client.post(
            reverse("clinician:dashboard"),
            {"action": "generate_operations_brief"},
        )

        self.assertRedirects(post_response, reverse("clinician:dashboard"))
        response = self.client.get(reverse("clinician:dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["operations_brief"][0]["url"], "#notes")
        self.assertContains(response, "AI-prioritized")
        self.assertContains(response, "One appointment this week.")
        self.assertContains(response, "data-clear-operations-brief")
        self.assertContains(response, "Saved for this signed-in session")
        get_tasks.assert_called_once_with(self.provider.user.role, provider=self.provider)
        prioritize.assert_called_once()
        generate_summary.assert_called_once()

        clear_response = self.client.post(
            reverse("clinician:dashboard"),
            {"action": "clear_operations_brief"},
        )
        self.assertRedirects(clear_response, reverse("clinician:dashboard"))
        response = self.client.get(reverse("clinician:dashboard"))
        self.assertNotContains(response, "data-clear-operations-brief")

    def test_schedule_by_date(self):
        day = tomorrow()
        appointment = make_appointment(patient=self.patient, provider=self.provider, start=local_dt(day, 9))
        make_appointment(patient=self.stranger, provider=self.colleague, start=local_dt(day, 9))
        response = self.client.get(reverse("clinician:schedule") + f"?date={day.isoformat()}")
        self.assertEqual(list(response.context["appointments"]), [appointment])
        self.assertEqual(self.client.get(reverse("clinician:schedule") + "?date=bad").context["day"], timezone.localdate())


class ChartAccessTests(ClinicianTestCase):
    def test_patient_list_is_care_relationships_only(self):
        response = self.client.get(reverse("clinician:patients"))
        self.assertIn(self.patient, response.context["patients"])
        self.assertNotIn(self.stranger, response.context["patients"])
        search = self.client.get(reverse("clinician:patients") + f"?q={self.patient.last_name}")
        self.assertEqual(list(search.context["patients"]), [self.patient])

    def test_chart_is_audited(self):
        response = self.client.get(reverse("clinician:chart", args=[self.patient.pk]))
        self.assertEqual(response.status_code, 200)
        event = AuditLog.objects.get(action=AuditLog.Action.VIEW_CHART)
        self.assertEqual(event.patient, self.patient)
        self.assertEqual(event.user, self.provider.user)

    def test_doctor_can_record_allergy_and_chart_displays_it(self):
        response = self.client.post(
            reverse("clinician:chart", args=[self.patient.pk]),
            {"substance": "Peanuts", "reaction": "Hives", "severity": Allergy.Severity.SEVERE},
        )

        self.assertRedirects(response, reverse("clinician:chart", args=[self.patient.pk]))
        allergy = Allergy.objects.get(patient=self.patient, substance="Peanuts")
        self.assertEqual(allergy.reaction, "Hives")
        self.assertEqual(allergy.severity, Allergy.Severity.SEVERE)
        event = AuditLog.objects.get(action=AuditLog.Action.RECORD_ALLERGY)
        self.assertEqual(event.patient, self.patient)
        self.assertEqual(event.user, self.provider.user)
        self.assertEqual(event.object_type, "Allergy")

        chart = self.client.get(reverse("clinician:chart", args=[self.patient.pk]))
        self.assertContains(chart, "Peanuts")

    def test_doctor_cannot_record_allergy_for_patient_outside_care_relationship(self):
        response = self.client.post(
            reverse("clinician:chart", args=[self.stranger.pk]),
            {"substance": "Peanuts"},
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(Allergy.objects.filter(patient=self.stranger).exists())
        self.assertTrue(
            AuditLog.objects.filter(action=AuditLog.Action.ACCESS_DENIED, patient=self.stranger).exists()
        )

    def test_front_office_cannot_record_patient_allergy(self):
        self.client.force_login(make_user("front_office"))

        response = self.client.post(
            reverse("clinician:chart", args=[self.patient.pk]),
            {"substance": "Peanuts"},
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(Allergy.objects.filter(patient=self.patient).exists())

    def test_duplicate_allergy_is_rejected(self):
        Allergy.objects.create(patient=self.patient, substance="Peanuts")

        response = self.client.post(
            reverse("clinician:chart", args=[self.patient.pk]),
            {"substance": "peanuts"},
        )

        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "This allergy is already recorded.", status_code=400)
        self.assertEqual(self.patient.allergies.count(), 1)

    def test_chart_outside_care_relationship_is_denied_and_audited(self):
        response = self.client.get(reverse("clinician:chart", args=[self.stranger.pk]))
        self.assertEqual(response.status_code, 403)
        self.assertTrue(
            AuditLog.objects.filter(action=AuditLog.Action.ACCESS_DENIED, patient=self.stranger).exists()
        )
        self.assertFalse(AuditLog.objects.filter(action=AuditLog.Action.VIEW_CHART).exists())

    def test_scheduling_creates_care_relationship(self):
        make_appointment(patient=self.stranger, provider=self.provider, start=local_dt(tomorrow(), 9))
        self.assertEqual(self.client.get(reverse("clinician:chart", args=[self.stranger.pk])).status_code, 200)

    def test_visit_detail_respects_access(self):
        mine = make_visit(patient=self.patient, provider=self.colleague)
        theirs = make_visit(patient=self.stranger, provider=self.colleague)
        response = self.client.get(reverse("clinician:visit_detail", args=[mine.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["can_edit"])
        self.assertEqual(self.client.get(reverse("clinician:visit_detail", args=[theirs.pk])).status_code, 403)


class NoteTests(ClinicianTestCase):
    def note_data(self, **overrides):
        data = {
            "chief_complaint": "Follow-up",
            "blood_pressure": "128/82",
            "heart_rate": "72",
            "temperature_f": "98.4",
            "weight_lb": "180",
            "height_in": "70",
            "oxygen_saturation": "98",
            "subjective": "Doing well.",
            "objective": "Normal exam.",
            "assessment": "1. Hypertension, controlled.",
            "plan": "- Continue lisinopril.",
            "patient_instructions": "Keep taking your medicine.",
        }
        data.update(overrides)
        return data

    def test_start_note_creates_one_draft_per_appointment(self):
        appointment = make_appointment(patient=self.patient, provider=self.provider, start=local_dt(tomorrow(), 9))
        first = self.client.get(reverse("clinician:start_note", args=[appointment.pk]))
        visit = Visit.objects.get(appointment=appointment)
        self.assertRedirects(first, reverse("clinician:edit_note", args=[visit.pk]))
        self.client.get(reverse("clinician:start_note", args=[appointment.pk]))
        self.assertEqual(Visit.objects.filter(appointment=appointment).count(), 1)
        self.assertEqual(visit.status, Visit.Status.DRAFT)

    def test_cannot_start_note_for_colleagues_or_cancelled_appointments(self):
        theirs = make_appointment(patient=self.stranger, provider=self.colleague, start=local_dt(tomorrow(), 9))
        self.assertEqual(self.client.get(reverse("clinician:start_note", args=[theirs.pk])).status_code, 404)
        cancelled = make_appointment(
            patient=self.patient, provider=self.provider, start=local_dt(tomorrow(), 10), status=Appointment.Status.CANCELLED
        )
        self.assertRedirects(self.client.get(reverse("clinician:start_note", args=[cancelled.pk])), reverse("clinician:schedule"))

    def test_save_draft(self):
        visit = make_visit(patient=self.patient, provider=self.provider, status=Visit.Status.DRAFT, assessment="", plan="")
        response = self.client.post(reverse("clinician:edit_note", args=[visit.pk]), self.note_data(save="1"))
        self.assertRedirects(response, reverse("clinician:edit_note", args=[visit.pk]))
        visit.refresh_from_db()
        self.assertEqual(visit.blood_pressure, "128/82")
        self.assertEqual(visit.status, Visit.Status.DRAFT)
        self.assertTrue(AuditLog.objects.filter(action=AuditLog.Action.SAVE_VISIT_NOTE).exists())

    def test_signing_requires_assessment_and_plan(self):
        visit = make_visit(patient=self.patient, provider=self.provider, status=Visit.Status.DRAFT)
        response = self.client.post(reverse("clinician:edit_note", args=[visit.pk]), self.note_data(plan="", sign="1"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "required before signing")
        visit.refresh_from_db()
        self.assertEqual(visit.status, Visit.Status.DRAFT)

    def test_sign_note_completes_appointment(self):
        appointment = make_appointment(
            patient=self.patient, provider=self.provider, start=local_dt(timezone.localdate(), 0, 20),
            status=Appointment.Status.CHECKED_IN,
        )
        visit = make_visit(patient=self.patient, provider=self.provider, status=Visit.Status.DRAFT, appointment=appointment)
        response = self.client.post(reverse("clinician:edit_note", args=[visit.pk]), self.note_data(sign="1"))
        self.assertRedirects(response, reverse("clinician:visit_detail", args=[visit.pk]))
        visit.refresh_from_db()
        appointment.refresh_from_db()
        self.assertTrue(visit.is_signed)
        self.assertEqual(visit.signed_by, self.provider.user)
        self.assertEqual(appointment.status, Appointment.Status.COMPLETED)
        self.assertTrue(AuditLog.objects.filter(action=AuditLog.Action.SIGN_VISIT_NOTE).exists())

    def test_signed_notes_are_locked(self):
        visit = make_visit(patient=self.patient, provider=self.provider)
        response = self.client.get(reverse("clinician:edit_note", args=[visit.pk]))
        self.assertRedirects(response, reverse("clinician:visit_detail", args=[visit.pk]))

    def test_cannot_edit_colleagues_note(self):
        visit = make_visit(patient=self.patient, provider=self.colleague, status=Visit.Status.DRAFT)
        self.assertEqual(self.client.get(reverse("clinician:edit_note", args=[visit.pk])).status_code, 403)

    def test_blood_pressure_format(self):
        visit = make_visit(patient=self.patient, provider=self.provider, status=Visit.Status.DRAFT)
        response = self.client.post(reverse("clinician:edit_note", args=[visit.pk]), self.note_data(blood_pressure="high"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("blood_pressure", response.context["form"].errors)


class ClinicianMessagingTests(ClinicianTestCase):
    def test_inbox_shows_assigned_clinical_threads_only(self):
        mine = make_thread(patient=self.patient, category="clinical")
        billing = make_thread(patient=self.patient, category="billing")
        theirs = make_thread(patient=self.stranger, category="clinical")
        threads = list(self.client.get(reverse("clinician:inbox")).context["threads"])
        self.assertEqual(threads, [mine])
        self.assertEqual(self.client.get(reverse("clinician:thread", args=[theirs.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("clinician:thread", args=[billing.pk])).status_code, 404)

    def test_reply_and_close(self):
        thread = make_thread(patient=self.patient, category="test_results")
        self.client.post(reverse("clinician:thread", args=[thread.pk]), {"body": "Your results look good."})
        reply = thread.messages.last()
        self.assertEqual(reply.sender_name, self.provider.display_name)
        self.assertFalse(reply.from_patient)
        self.client.post(reverse("clinician:thread", args=[thread.pk]), {"action": "close"})
        thread.refresh_from_db()
        self.assertEqual(thread.status, MessageThread.Status.CLOSED)
        closed = self.client.get(reverse("clinician:inbox") + "?status=closed").context["threads"]
        self.assertIn(thread, closed)

    @mock.patch("clinician.views.gemini.translate_to_english", return_value="I have a question.")
    def test_doctor_can_translate_assigned_patient_message(self, translate_to_english):
        thread = make_thread(patient=self.patient, category="clinical")
        message = Message.objects.create(
            thread=thread,
            sender_name=self.patient.full_name,
            from_patient=True,
            body="Tengo una pregunta.",
        )

        response = self.client.post(
            reverse("clinician:translate_message", args=[thread.pk, message.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Translate with AI")
        self.assertContains(response, "AI-generated English translation")
        self.assertContains(response, "I have a question.")
        translate_to_english.assert_called_once_with(message.body, actor_role="doctor")
        message.refresh_from_db()
        self.assertEqual(message.body, "Tengo una pregunta.")
        self.assertTrue(
            AuditLog.objects.filter(
                action=AuditLog.Action.TRANSLATE_MESSAGE,
                patient=self.patient,
                object_id=str(message.pk),
            ).exists()
        )

    def test_translation_is_scoped_to_assigned_patient_messages(self):
        thread = make_thread(patient=self.patient, category="clinical")
        staff_message = Message.objects.create(
            thread=thread,
            sender_name=self.provider.display_name,
            from_patient=False,
            body="I can help.",
        )
        colleague_thread = make_thread(patient=self.stranger, category="clinical")
        colleague_message = Message.objects.create(
            thread=colleague_thread,
            sender_name=self.stranger.full_name,
            from_patient=True,
            body="Hola.",
        )

        staff_response = self.client.post(
            reverse("clinician:translate_message", args=[thread.pk, staff_message.pk])
        )
        colleague_response = self.client.post(
            reverse("clinician:translate_message", args=[colleague_thread.pk, colleague_message.pk])
        )

        self.assertEqual(staff_response.status_code, 404)
        self.assertEqual(colleague_response.status_code, 404)

    @mock.patch("clinician.views.gemini.translate_to_english", return_value="Hello.")
    def test_patient_cannot_access_translation_endpoint(self, translate_to_english):
        thread = make_thread(patient=self.patient, category="clinical")
        message = Message.objects.create(
            thread=thread,
            sender_name=self.patient.full_name,
            from_patient=True,
            body="Hola.",
        )
        self.client.force_login(make_user("patient"))

        response = self.client.post(
            reverse("clinician:translate_message", args=[thread.pk, message.pk])
        )

        self.assertEqual(response.status_code, 403)
        translate_to_english.assert_not_called()

    @mock.patch("clinician.views.gemini.translate_to_english", side_effect=gemini.GeminiError("unavailable"))
    def test_translation_failure_keeps_original_and_shows_error(self, translate_to_english):
        thread = make_thread(patient=self.patient, category="clinical")
        message = Message.objects.create(
            thread=thread,
            sender_name=self.patient.full_name,
            from_patient=True,
            body="Hola.",
        )

        response = self.client.post(
            reverse("clinician:translate_message", args=[thread.pk, message.pk]),
            follow=True,
        )

        self.assertContains(response, "translation service is unavailable")
        message.refresh_from_db()
        self.assertEqual(message.body, "Hola.")
