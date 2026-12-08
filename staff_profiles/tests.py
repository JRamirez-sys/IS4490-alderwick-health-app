from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase, Client
from django.urls import reverse
from django.utils import timezone
from accounts.models import User
from audit.models import AuditLog
from clinic.models import Allergy, Patient, Appointment
from clinic.testing import make_user, make_provider, make_patient, make_office, make_appointment_type, make_appointment
from .models import Proposal
from . import services
from clinic.services import available_slots

class WorkspaceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.office=make_office()
        cls.provider=make_provider(office=cls.office)
        cls.other=make_provider()
        cls.patient=make_patient(provider=cls.provider,primary_office=cls.office)
        cls.foreign=make_patient(provider=cls.other,primary_office=cls.other.offices.first())
        cls.front=make_user(User.Role.FRONT_OFFICE,office=cls.office)
        cls.engineer=make_user(User.Role.AI_ENGINEER)
        cls.admin=make_user(User.Role.ADMIN,is_superuser=True,is_staff=True)
        cls.fake=make_user(User.Role.ADMIN)
        cls.allergy=Allergy.objects.create(patient=cls.patient,substance="SECRET-ALLERGY")

    def login(self,user):
        self.client.force_login(user)

    def dashboard(self):
        return self.client.get(reverse("staff_profiles:dashboard"))

    def profile(self,p):
        return self.client.get(reverse("staff_profiles:patient",args=[p.pk]))

    def prepare(self,patient=None,record=None):
        args=["allergy",(patient or self.patient).pk]
        name="prepare"
        if record:
            args.append(record); name="prepare_record"
        return reverse("staff_profiles:"+name,args=args)

    def stage(self):
        return self.client.post(self.prepare(),{"substance":"Latex","reaction":"rash","severity":"mild","recorded_on":""})

    def test_anonymous_and_patient(self):
        self.assertEqual(self.dashboard().status_code,302)
        self.login(self.patient.user)
        self.assertEqual(self.dashboard().status_code,403)

    def test_all_four_workspaces(self):
        for user in [self.provider.user,self.front,self.engineer,self.admin]:
            self.login(user)
            self.assertEqual(self.dashboard().status_code,200)

    def test_fake_admin_denied(self):
        self.login(self.fake)
        self.assertEqual(self.dashboard().status_code,403)

    def test_doctor_scope(self):
        self.login(self.provider.user)
        self.assertContains(self.profile(self.patient),"SECRET-ALLERGY")
        self.assertEqual(self.profile(self.foreign).status_code,403)

    def test_doctor_workspace_hides_platform_and_ai_monitoring(self):
        self.login(self.provider.user)

        response = self.dashboard()

        self.assertNotContains(response, "Platform overview")
        self.assertNotContains(response, "AI status counts")

    def test_doctor_staff_profiles_keeps_clinician_navigation(self):
        self.login(self.provider.user)

        response = self.profile(self.patient)

        for label in (
            "Today",
            "Schedule",
            "My patients",
            "Patient messages",
            "Document generator",
            "Employee assistant",
            "Medicine lookup",
            "Practice policies",
            "Staff profiles",
        ):
            with self.subTest(label=label):
                self.assertContains(response, label)
        self.assertContains(response, 'class="nav-item active" href="/staff/profiles/"', html=False)

    def test_front_scope_and_redaction(self):
        self.login(self.front)
        self.assertNotContains(self.profile(self.patient),"SECRET-ALLERGY")
        self.assertEqual(self.profile(self.foreign).status_code,403)
        self.assertEqual(self.client.get(self.prepare()).status_code,403)

    def test_front_office_profile_keeps_the_front_office_navigation(self):
        self.login(self.front)

        response = self.profile(self.patient)

        for label in (
            "Dashboard",
            "Appointment requests",
            "Schedule",
            "Patient messages",
            "Patient lookup",
            "Website chat requests",
            "Employee assistant",
            "Medicine lookup",
            "Staff profiles",
        ):
            with self.subTest(label=label):
                self.assertContains(response, label)
        self.assertContains(response, 'class="nav-item active" href="/staff/profiles/"', html=False)

    def test_engineer_aggregates_only(self):
        self.login(self.engineer)
        response = self.dashboard()
        self.assertContains(response,"Platform overview")
        self.assertContains(response,"AI status counts")
        self.assertContains(response,"Patient profiles")
        self.assertNotContains(response,self.patient.last_name)
        self.assertEqual(self.profile(self.patient).status_code,403)

    def test_admin_facility_wide(self):
        self.login(self.admin)
        self.assertEqual(self.profile(self.foreign).status_code,200)
        self.assertEqual(self.client.get(reverse("staff_profiles:employees")).status_code,200)

    def test_preview_no_write_and_confirmation_once(self):
        self.login(self.provider.user)
        response=self.stage()
        self.assertEqual(response.status_code,302)
        self.assertFalse(Allergy.objects.filter(substance="Latex").exists())
        path=response["Location"]
        self.assertContains(self.client.get(path),"Latex")
        self.assertFalse(Allergy.objects.filter(substance="Latex").exists())
        self.assertEqual(self.client.post(path,{"decision":"confirm"}).status_code,302)
        self.assertEqual(Allergy.objects.filter(substance="Latex",patient=self.patient).count(),1)
        self.assertEqual(self.client.post(path,{"decision":"confirm"}).status_code,403)
        self.assertTrue(AuditLog.objects.filter(action="clinical_update",patient=self.patient).exists())

    def test_doctor_can_add_peanut_allergy_to_patient_profile(self):
        self.login(self.provider.user)

        prepare_response = self.client.post(
            self.prepare(),
            {
                "substance": "Peanuts",
                "reaction": "Hives",
                "severity": "severe",
                "recorded_on": "",
            },
        )

        self.assertEqual(prepare_response.status_code, 302)
        self.assertFalse(Allergy.objects.filter(patient=self.patient, substance="Peanuts").exists())

        confirmation_path = prepare_response["Location"]
        confirmation = self.client.get(confirmation_path)
        self.assertContains(confirmation, "Peanuts")
        self.assertContains(confirmation, "Hives")

        confirm_response = self.client.post(confirmation_path, {"decision": "confirm"})

        self.assertRedirects(confirm_response, reverse("staff_profiles:patient", args=[self.patient.pk]))
        allergy = Allergy.objects.get(patient=self.patient, substance="Peanuts")
        self.assertEqual(allergy.reaction, "Hives")
        self.assertEqual(allergy.severity, "severe")
        self.assertContains(self.profile(self.patient), "Peanuts")
        self.assertTrue(AuditLog.objects.filter(action="clinical_update", patient=self.patient).exists())

    def test_another_session_denied(self):
        self.login(self.provider.user)
        path=self.stage()["Location"]
        c=Client(); c.force_login(self.provider.user)
        self.assertEqual(c.post(path,{"decision":"confirm"}).status_code,403)
        self.assertFalse(Allergy.objects.filter(substance="Latex").exists())

    def test_expired_denied(self):
        self.login(self.provider.user)
        path=self.stage()["Location"]
        Proposal.objects.update(expires_at=timezone.now())
        self.assertEqual(self.client.post(path,{"decision":"confirm"}).status_code,403)

    def test_revoked_role_denied(self):
        self.login(self.provider.user)
        path=self.stage()["Location"]
        User.objects.filter(pk=self.provider.user_id).update(role=User.Role.AI_ENGINEER)
        self.assertEqual(self.client.post(path,{"decision":"confirm"}).status_code,403)

    def test_wrong_patient_record_denied(self):
        self.login(self.admin)
        self.assertEqual(self.client.get(self.prepare(self.foreign,self.allergy.pk)).status_code,403)

    def test_stale_record_rejected(self):
        self.login(self.provider.user)
        r=self.client.post(self.prepare(record=self.allergy.pk),{"substance":"Latex","reaction":"rash","severity":"mild","recorded_on":""})
        self.assertEqual(r.status_code,302)
        Allergy.objects.filter(pk=self.allergy.pk).update(reaction="changed")
        self.assertEqual(self.client.post(r["Location"],{"decision":"confirm"}).status_code,409)
        self.allergy.refresh_from_db()
        self.assertEqual(self.allergy.substance,"SECRET-ALLERGY")

    def test_csrf_enforced(self):
        self.login(self.provider.user)
        path=self.stage()["Location"]
        c=Client(enforce_csrf_checks=True)
        c.cookies=self.client.cookies
        self.assertEqual(c.post(path,{"decision":"confirm"}).status_code,403)

    def test_invalid_severity_not_staged(self):
        self.login(self.provider.user)
        r=self.client.post(self.prepare(),{"substance":"Latex","severity":"bad"})
        self.assertEqual(r.status_code,200)
        self.assertFalse(Proposal.objects.exists())

    def test_staff_management_forbidden_for_doctor(self):
        self.login(self.provider.user)
        self.assertEqual(self.client.get(reverse("staff_profiles:employees")).status_code,403)

    def test_partial_update_preserves_existing_values(self):
        from django.test import RequestFactory
        self.login(self.provider.user)
        request=RequestFactory().post("/staff/profiles/")
        request.user=self.provider.user
        request.session=self.client.session
        p=services.propose(request,action="patient.edit",target_id=self.patient.pk,payload={"phone":"555-1234"})
        self.assertNotEqual(Patient.objects.get(pk=self.patient.pk).phone,"555-1234")
        self.assertEqual(self.client.post(p["confirmation_path"],{"decision":"confirm"}).status_code,302)
        self.patient.refresh_from_db()
        self.assertEqual(self.patient.phone,"555-1234")
        self.assertEqual(self.patient.first_name,"Jamie")

    def test_unknown_fields_rejected(self):
        from django.test import RequestFactory
        self.login(self.provider.user)
        request=RequestFactory().post("/staff/profiles/")
        request.user=self.provider.user
        request.session=self.client.session
        with self.assertRaises(ValidationError):
            services.propose(request,action="patient.edit",target_id=self.patient.pk,payload={"user_id":self.admin.pk})
        self.assertFalse(Proposal.objects.exists())

    def test_patient_creation(self):
        self.login(self.provider.user)
        r=self.client.post(reverse("staff_profiles:prepare_new",args=["patient.create"]),{"first_name":"New","last_name":"Demo","date_of_birth":"1990-01-01","sex":"F","preferred_language":"English","state":"UT"})
        self.assertEqual(r.status_code,302,r.content[:2000])
        self.assertFalse(Patient.objects.filter(last_name="Demo").exists())
        self.assertEqual(self.client.post(r["Location"],{"decision":"confirm"}).status_code,302)
        self.assertEqual(Patient.objects.get(last_name="Demo").primary_provider,self.provider)

    def test_booking_reschedule_and_cancel(self):
        self.login(self.front)
        kind=make_appointment_type()
        slots=available_slots(self.provider,timezone.localdate(),days=7,appointment_type=kind,office=self.office,limit=3)
        self.assertGreaterEqual(len(slots),3)
        def payload(slot):
            return {"provider":self.provider.pk,"office":self.office.pk,"appointment_type":kind.pk,"slot":slot.value}
        url=reverse("staff_profiles:prepare",args=["appointment.book",self.patient.pk])
        r=self.client.post(url,payload(slots[0]))
        self.assertEqual(r.status_code,302,r.content[:2000])
        self.assertEqual(self.client.post(r["Location"],{"decision":"confirm"}).status_code,302)
        appointment=Appointment.objects.get(patient=self.patient)
        self.assertEqual(appointment.start,slots[0].start)
        url=reverse("staff_profiles:prepare_record",args=["appointment.reschedule",self.patient.pk,appointment.pk])
        r=self.client.post(url,payload(slots[1]))
        self.assertEqual(r.status_code,302,r.content[:2000])
        self.assertEqual(self.client.post(r["Location"],{"decision":"confirm"}).status_code,302)
        appointment.refresh_from_db()
        self.assertEqual(appointment.start,slots[1].start)
        url=reverse("staff_profiles:prepare_record",args=["appointment.cancel",self.patient.pk,appointment.pk])
        r=self.client.post(url,{})
        self.assertEqual(r.status_code,302)
        self.assertEqual(self.client.post(r["Location"],{"decision":"confirm"}).status_code,302)
        appointment.refresh_from_db()
        self.assertEqual(appointment.status,Appointment.Status.CANCELLED)

    def test_slot_taken_after_proposal(self):
        self.login(self.front)
        kind=make_appointment_type()
        slot=available_slots(self.provider,timezone.localdate(),days=7,appointment_type=kind,office=self.office,limit=1)[0]
        r=self.client.post(reverse("staff_profiles:prepare",args=["appointment.book",self.patient.pk]),{"provider":self.provider.pk,"office":self.office.pk,"appointment_type":kind.pk,"slot":slot.value})
        self.assertEqual(r.status_code,302)
        make_appointment(patient=self.foreign,provider=self.provider,office=self.office,appointment_type=kind,start=slot.start)
        self.assertEqual(self.client.post(r["Location"],{"decision":"confirm"}).status_code,409)
        self.assertFalse(Appointment.objects.filter(patient=self.patient).exists())

    def test_staff_create_and_role_assignment(self):
        self.login(self.admin)
        url=reverse("staff_profiles:employees")
        data={"username":"new-engineer","first_name":"Demo","last_name":"Employee","role":User.Role.AI_ENGINEER,"password":"N0t-a-common-password-123","confirm":"on"}
        self.assertEqual(self.client.post(url,data).status_code,302)
        employee=User.objects.get(username="new-engineer")
        self.assertTrue(employee.check_password(data["password"]))
        self.assertFalse(employee.is_superuser)
        data.update(role=User.Role.FRONT_OFFICE,office=self.office.pk,password="")
        self.assertEqual(self.client.post(url,data).status_code,302)
        employee.refresh_from_db()
        self.assertEqual(employee.role,User.Role.FRONT_OFFICE)
        self.assertEqual(employee.office,self.office)

    def test_discard_no_write(self):
        self.login(self.provider.user)
        path=self.stage()["Location"]
        self.assertEqual(self.client.post(path,{"decision":"cancel"}).status_code,302)
        self.assertFalse(Allergy.objects.filter(substance="Latex").exists())
        self.assertEqual(self.client.get(path).status_code,403)

    def record_chat(self, command, history=None):
        import json
        return self.client.post(reverse("clinic:staff_assistant_chat"),
            json.dumps({"mode":"auto","messages":(history or [])+[{"role":"user","content":command}]}),
            content_type="application/json")

    def test_front_chat_updates_shared_portal_only_after_confirmation(self):
        self.login(self.front)
        result=self.record_chat(f"record {self.patient.mrn} change phone to 555-0100")
        self.assertEqual(result.status_code,200)
        path=result.json()["sources"][0]["url"]
        self.patient.refresh_from_db()
        self.assertNotEqual(self.patient.phone,"555-0100")
        self.assertEqual(self.client.post(path,{"decision":"confirm"}).status_code,302)
        self.login(self.patient.user)
        self.assertContains(self.client.get(reverse("portal:profile")),"555-0100")

    def test_record_chat_front_cannot_edit_clinical(self):
        self.login(self.front)
        result=self.record_chat(f'record {self.patient.mrn} propose {{"action":"allergy","payload":{{"substance":"Latex"}}}}')
        self.assertEqual(result.status_code,403)
        self.assertFalse(Proposal.objects.exists())

    def test_record_chat_doctor_stages_clinical_and_portal_reads_it(self):
        self.login(self.provider.user)
        result=self.record_chat(f'record {self.patient.mrn} propose {{"action":"allergy","payload":{{"substance":"Latex","reaction":"rash","severity":"mild"}}}}')
        self.assertEqual(result.status_code,200)
        self.assertFalse(Allergy.objects.filter(substance="Latex").exists())
        self.assertEqual(self.client.post(result.json()["sources"][0]["url"],{"decision":"confirm"}).status_code,302)
        self.login(self.patient.user)
        self.assertContains(self.client.get(reverse("portal:health_summary")),"Latex")

    def test_record_chat_out_of_scope(self):
        self.login(self.provider.user)
        self.assertEqual(self.record_chat(f"record {self.foreign.mrn} show").status_code,403)

    def test_record_history_never_sent_to_reference_model(self):
        from unittest.mock import patch
        self.login(self.front)
        with patch("clinic.staff_assistant.gemini.run_agent_turn") as model:
            result=self.record_chat("What are the clinic hours?",[
                {"role":"user","content":f"record {self.patient.mrn} show"},
                {"role":"assistant","content":"Open the authorized patient profile."}])
            self.assertEqual(result.status_code,200)
            model.assert_not_called()
 
    def natural(self,text,*,actions=None):
        import json
        from unittest.mock import patch
        from django.test import override_settings
        def post():
            return self.client.post(reverse("clinic:staff_assistant_chat"),json.dumps({"mode":"records","messages":[{"role":"user","content":text}]}),content_type="application/json")
        if actions is None:
            return post()
        # Supply explicit model output in tests only; the production app has no command parser.
        plan={"intent":"propose","actions":[{"action":action,"record_id":rid,"payload":payload} for action,rid,payload in actions]}
        with override_settings(ALDERWICK_SYNTHETIC_RECORD_CHAT=True), patch("clinic.gemini.generate_text",return_value=json.dumps(plan)) as model:
            result=post()
        model.assert_called_once()
        return result

    def test_natural_doctor_and_patient_portal(self):
        self.login(self.provider.user)
        self.assertEqual(self.natural("Open "+self.patient.full_name).status_code,200)
        result=self.natural("Please add a mild latex allergy with a rash",actions=[("allergy",None,{"substance":"latex","severity":"mild","reaction":"rash"})])
        self.assertEqual(result.status_code,200)
        self.assertFalse(Allergy.objects.filter(substance="latex").exists())
        path=result.json()["sources"][0]["url"]
        self.assertEqual(self.client.post(path,{"decision":"confirm"}).status_code,302)
        self.login(self.patient.user)
        self.assertContains(self.client.get(reverse("portal:health_summary")),"latex")

    def test_natural_front_desk_and_scope(self):
        self.login(self.front)
        self.natural("Open "+self.patient.full_name)
        result=self.natural("Could you update the phone number to 555-0111",actions=[("patient.edit",None,{"phone":"555-0111"})])
        self.assertEqual(self.client.post(result.json()["sources"][0]["url"],{"decision":"confirm"}).status_code,302)
        self.assertEqual(self.natural("Add a severe latex allergy",actions=[("allergy",None,{"substance":"latex","severity":"severe"})]).status_code,403)
        result=self.natural("Open "+self.foreign.full_name)
        self.assertEqual(result.status_code,200)
        self.assertIn("No unique authorized patient",result.json()["answer"])
        self.assertEqual(self.natural("Change phone to 555-0222").status_code,503)

    def test_natural_draft_and_sign(self):
        from clinic.testing import make_visit
        from clinic.models import Visit
        note=make_visit(patient=self.patient,provider=self.provider,status=Visit.Status.DRAFT)
        self.login(self.provider.user)
        self.natural("Open "+self.patient.full_name)
        result=self.natural("Update patient instructions to Return for follow-up.",actions=[("visit.draft",note.pk,{"patient_instructions":"Return for follow-up"})])
        self.assertEqual(self.client.post(result.json()["sources"][0]["url"],{"decision":"confirm"}).status_code,302)
        note.refresh_from_db()
        self.assertEqual(note.patient_instructions,"Return for follow-up")
        result=self.natural("Sign the visit note",actions=[("visit.sign",note.pk,{})])
        self.assertEqual(self.client.post(result.json()["sources"][0]["url"],{"decision":"confirm"}).status_code,302)
        note.refresh_from_db()
        self.assertTrue(note.is_signed)
        self.login(self.patient.user)
        self.assertContains(self.client.get(reverse("portal:visit_detail",args=[note.pk])),"Return for follow-up")

    def test_natural_no_model_default(self):
        from unittest.mock import patch
        from django.test import override_settings
        self.login(self.provider.user)
        with override_settings(ALDERWICK_SYNTHETIC_RECORD_CHAT=False), patch("clinic.gemini.generate_text") as model:
            self.natural("Open "+self.patient.full_name)
            for text in ("Add a mild latex allergy with rash","Something unrecognized"):
                result=self.natural(text)
                self.assertEqual(result.status_code,503)
                self.assertEqual(result.json()["response_engine"],"disabled")
            model.assert_not_called()
            self.assertFalse(Proposal.objects.exists())

    def test_natural_model_plan_still_requires_confirmation(self):
        from unittest.mock import patch
        from django.test import override_settings
        self.login(self.provider.user)
        self.natural("Open "+self.patient.full_name)
        with override_settings(ALDERWICK_SYNTHETIC_RECORD_CHAT=True), patch("clinic.gemini.generate_text",return_value='{"intent":"propose","actions":[{"action":"allergy","record_id":null,"payload":{"substance":"Latex","severity":"mild"}},{"action":"condition","record_id":null,"payload":{"description":"Demo condition","status":"active"}}]}'):
            result=self.natural("Document my two assessed findings")
        self.assertEqual(result.status_code,200)
        self.assertEqual(len(result.json()["sources"]),2)
        self.assertFalse(Allergy.objects.filter(substance="Latex").exists())
        self.assertEqual(self.client.post(result.json()["sources"][0]["url"],{"decision":"confirm"}).status_code,302)
        self.assertTrue(Allergy.objects.filter(substance="Latex",patient=self.patient).exists())

    def test_synthetic_doctor_uses_model_even_for_simple_instruction(self):
        from unittest.mock import patch
        from django.test import override_settings
        self.login(self.provider.user)
        self.natural("Open "+self.patient.full_name)
        response='{"intent":"propose","actions":[{"action":"allergy","record_id":null,"payload":{"substance":"Latex","severity":"mild","reaction":"rash"}}]}'
        with override_settings(ALDERWICK_SYNTHETIC_RECORD_CHAT=True), patch("clinic.gemini.generate_text",return_value=response) as model:
            result=self.natural("Add a mild latex allergy with rash")
        self.assertEqual(result.status_code,200)
        model.assert_called_once()
        self.assertFalse(Allergy.objects.filter(patient=self.patient,substance="Latex").exists())
        self.assertEqual(len(result.json()["sources"]),1)
        self.assertIn("Nothing has changed",result.json()["answer"])

    def test_natural_record_verb_is_not_a_legacy_mrn_command(self):
        self.login(self.provider.user)
        self.natural("Open "+self.patient.full_name)
        result=self.natural("Record a mild latex allergy with rash",actions=[("allergy",None,{"substance":"latex","severity":"mild","reaction":"rash"})])
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.json()["response_engine"],"gemini")
        self.assertIn("Nothing has changed",result.json()["answer"])
        self.assertFalse(Allergy.objects.filter(patient=self.patient,substance="latex").exists())

    def test_initial_record_request_uses_model_and_resumes_after_patient_selection(self):
        import json
        from unittest.mock import patch
        from django.test import override_settings
        self.login(self.provider.user)
        first="i need to add an allergy to a patient"
        responses=[
            {"intent":"clarify","answer":"Of course. Which patient should I look up?"},
            {"intent":"clarify","answer":"What allergy and reaction should I document?"},
            {"intent":"propose","actions":[{"action":"allergy","record_id":None,"payload":{"substance":"Latex","severity":"mild","reaction":"rash"}}]},
        ]
        with override_settings(ALDERWICK_SYNTHETIC_RECORD_CHAT=True), patch("clinic.gemini.generate_text",side_effect=[json.dumps(x) for x in responses]) as model:
            result=self.natural(first)
            self.assertEqual(result.status_code,200)
            self.assertEqual(result.json()["response_engine"],"gemini")
            self.assertEqual(result.json()["answer"],responses[0]["answer"])
            self.assertFalse(Proposal.objects.exists())
            result=self.natural(self.patient.full_name)
            self.assertEqual(result.json()["answer"],responses[1]["answer"])
            result=self.natural("Latex, mild rash")
            self.assertEqual(result.status_code,200)
            self.assertEqual(result.json()["response_engine"],"gemini")
            self.assertIn("Nothing has changed",result.json()["answer"])
            self.assertEqual(model.call_count,3)
            first_input=json.loads(model.call_args_list[0].args[0])
            self.assertIsNone(first_input["selected_patient"])
            second_input=json.loads(model.call_args_list[1].args[0])
            self.assertIsNotNone(second_input["selected_patient"])
            self.assertIn(first,[m["content"] for m in second_input["conversation"]])
            third_input=json.loads(model.call_args_list[2].args[0])
            self.assertIn(first,[m["content"] for m in third_input["conversation"]])
        self.assertNotIn("staff_record_pending",self.client.session)
        self.assertFalse(Allergy.objects.filter(patient=self.patient,substance="Latex").exists())
        self.assertEqual(self.client.post(result.json()["sources"][0]["url"],{"decision":"confirm"}).status_code,302)

    def test_explicit_open_resumes_pending_request(self):
        import json
        from unittest.mock import patch
        from django.test import override_settings
        self.login(self.provider.user)
        replies=[{"intent":"clarify","answer":"Who is the patient?"},{"intent":"clarify","answer":"Which allergy should I record?"}]
        with override_settings(ALDERWICK_SYNTHETIC_RECORD_CHAT=True), patch("clinic.gemini.generate_text",side_effect=[json.dumps(x) for x in replies]) as model:
            self.natural("I need to add an allergy to a patient")
            result=self.natural("Open "+self.patient.full_name)
        self.assertEqual(result.json()["response_engine"],"gemini")
        self.assertEqual(model.call_count,2)
        data=json.loads(model.call_args_list[1].args[0])
        self.assertIn("I need to add an allergy to a patient",[m["content"] for m in data["conversation"]])

    def test_clearing_conversation_discards_pending_intent(self):
        import json
        from unittest.mock import patch
        from django.test import override_settings
        self.login(self.provider.user)
        with override_settings(ALDERWICK_SYNTHETIC_RECORD_CHAT=True), patch("clinic.gemini.generate_text",return_value=json.dumps({"intent":"clarify","answer":"Who is the patient?"})) as model:
            self.natural("I need to add an allergy to a patient")
            self.assertIn("staff_record_pending",self.client.session)
            self.natural("clear patient")
            self.assertNotIn("staff_record_pending",self.client.session)
            result=self.natural(self.patient.full_name)
        self.assertEqual(result.json()["response_engine"],"database")
        model.assert_called_once()

    def test_model_can_identify_patient_from_natural_first_request(self):
        import json
        from unittest.mock import patch
        from django.test import override_settings
        self.login(self.provider.user)
        responses=[
            {"intent":"select_patient","patient_query":self.patient.full_name},
            {"intent":"clarify","answer":"What allergy should I record?"},
        ]
        with override_settings(ALDERWICK_SYNTHETIC_RECORD_CHAT=True), patch("clinic.gemini.generate_text",side_effect=[json.dumps(x) for x in responses]) as model:
            result=self.natural("I need to document an allergy for "+self.patient.full_name)
        self.assertEqual(model.call_count,2)
        self.assertEqual(result.json()["response_engine"],"gemini")
        self.assertEqual(self.client.session["staff_record_patient"],self.patient.pk)
        self.assertFalse(Proposal.objects.exists())

    def test_model_selection_cannot_access_unauthorized_patient(self):
        import json
        from unittest.mock import patch
        from django.test import override_settings
        self.login(self.provider.user)
        with override_settings(ALDERWICK_SYNTHETIC_RECORD_CHAT=True), patch("clinic.gemini.generate_text",return_value=json.dumps({"intent":"select_patient","patient_query":self.foreign.full_name})) as model:
            result=self.natural("I need to document an allergy for "+self.foreign.full_name)
        model.assert_called_once()
        self.assertIn("No unique authorized patient",result.json()["answer"])
        self.assertNotIn("staff_record_patient",self.client.session)
        self.assertFalse(Proposal.objects.exists())

    def test_allergy_conversational_severity_and_relative_date(self):
        import datetime
        import json
        from unittest.mock import patch
        from django.test import override_settings
        self.login(self.provider.user)
        self.natural("Open "+self.patient.full_name)
        replies=[
            {"intent":"clarify","answer":"What reaction, severity and date should I record for the tree nut allergy?"},
            {"intent":"propose","actions":[{"action":"allergy","record_id":None,"payload":{"substance":"tree nut","reaction":"rash","severity":"medium","recorded_on":"yesterday"}}]},
        ]
        with override_settings(ALDERWICK_SYNTHETIC_RECORD_CHAT=True), patch("clinic.gemini.generate_text",side_effect=[json.dumps(x) for x in replies]):
            self.natural("Add a tree nut allergy")
            result=self.natural("rash, medium, and yesterday")
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.json()["response_engine"],"gemini")
        proposal=Proposal.objects.get()
        self.assertEqual(proposal.payload["severity"],"moderate")
        self.assertEqual(proposal.payload["recorded_on"],(timezone.localdate()-datetime.timedelta(days=1)).isoformat())
        self.assertFalse(Allergy.objects.filter(patient=self.patient,substance="tree nut").exists())
        self.assertEqual(self.client.post(result.json()["sources"][0]["url"],{"decision":"confirm"}).status_code,302)
        allergy=Allergy.objects.get(patient=self.patient,substance="tree nut")
        self.assertEqual(allergy.severity,"moderate")
        self.assertEqual(allergy.reaction,"rash")

    def test_fresh_browser_conversation_never_reuses_stale_patient(self):
        import json
        import uuid
        from unittest.mock import patch
        from django.test import override_settings
        self.login(self.provider.user)
        old=str(uuid.uuid4())
        new=str(uuid.uuid4())
        def post(text,thread):
            return self.client.post(reverse("clinic:staff_assistant_chat"),json.dumps({"mode":"records","conversation_id":thread,"messages":[{"role":"user","content":text}]}),content_type="application/json")
        with override_settings(ALDERWICK_SYNTHETIC_RECORD_CHAT=True), patch("clinic.gemini.generate_text",return_value=json.dumps({"intent":"clarify","answer":"Which patient should I update?"})) as model:
            opened=post("Open "+self.patient.full_name,old)
            self.assertEqual(opened.json()["selected_patient"]["mrn"],self.patient.mrn)
            result=post("I need to add an allergy to a patient",new)
        model.assert_called_once()
        self.assertIsNone(json.loads(model.call_args.args[0])["selected_patient"])
        self.assertEqual(result.json()["response_engine"],"gemini")
        self.assertNotIn("staff_record_patient",self.client.session)
        self.assertFalse(Proposal.objects.exists())

    def test_browser_proposal_clears_chart_for_next_task_without_invalidating_confirmation(self):
        import json
        import uuid
        from unittest.mock import patch
        from django.test import override_settings
        self.login(self.provider.user)
        thread=str(uuid.uuid4())
        def post(text):
            return self.client.post(reverse("clinic:staff_assistant_chat"),json.dumps({"mode":"records","conversation_id":thread,"messages":[{"role":"user","content":text}]}),content_type="application/json")
        replies=[{"intent":"propose","actions":[{"action":"allergy","record_id":None,"payload":{"substance":"Latex","severity":"mild"}}]},{"intent":"clarify","answer":"Which patient?"}]
        with override_settings(ALDERWICK_SYNTHETIC_RECORD_CHAT=True), patch("clinic.gemini.generate_text",side_effect=[json.dumps(x) for x in replies]) as model:
            post("Open "+self.patient.full_name)
            result=post("Add a mild latex allergy")
            self.assertTrue(result.json()["patient_context_cleared"])
            self.assertNotIn("staff_record_patient",self.client.session)
            self.assertFalse(Allergy.objects.filter(patient=self.patient,substance="Latex").exists())
            next_turn=post("Add an allergy to a patient")
        self.assertEqual(next_turn.json()["answer"],"Which patient?")
        self.assertIsNone(json.loads(model.call_args_list[1].args[0])["selected_patient"])
        self.assertEqual(self.client.post(result.json()["sources"][0]["url"],{"decision":"confirm"}).status_code,302)

    def test_initial_model_failure_is_explicit_not_scripted(self):
        from unittest.mock import patch
        from django.test import override_settings
        from clinic import gemini
        self.login(self.provider.user)
        with override_settings(ALDERWICK_SYNTHETIC_RECORD_CHAT=True), patch("clinic.gemini.generate_text",side_effect=gemini.GeminiError("Unavailable")) as model:
            result=self.natural("i need to add an allergy to a patient")
        model.assert_called_once()
        self.assertEqual(result.status_code,503)
        self.assertEqual(result.json()["response_engine"],"error")
        self.assertFalse(Proposal.objects.exists())

    def test_synthetic_doctor_read_followup_keeps_selected_patient(self):
        from unittest.mock import patch
        from django.test import override_settings
        self.login(self.provider.user)
        self.natural("Open "+self.patient.full_name)
        response='{"intent":"read","answer":"The authorized chart records SECRET-ALLERGY.","actions":[]}'
        with override_settings(ALDERWICK_SYNTHETIC_RECORD_CHAT=True), patch("clinic.gemini.generate_text",return_value=response) as model:
            result=self.natural("What allergies are documented")
        self.assertEqual(result.status_code,200)
        model.assert_called_once()
        self.assertEqual(result.json()["response_engine"],"gemini")
        self.assertEqual(result.json()["answer"],"The authorized chart records SECRET-ALLERGY.")
        self.assertEqual(self.client.session["staff_record_patient"],self.patient.pk)

    def test_synthetic_model_failure_does_not_use_regex_or_stage(self):
        from unittest.mock import patch
        from django.test import override_settings
        from clinic import gemini
        self.login(self.provider.user)
        self.natural("Open "+self.patient.full_name)
        with override_settings(ALDERWICK_SYNTHETIC_RECORD_CHAT=True), patch("clinic.gemini.generate_text",side_effect=gemini.GeminiError("Unavailable")) as model:
            result=self.natural("Add a mild latex allergy with rash")
        self.assertEqual(result.status_code,503)
        model.assert_called_once()
        self.assertFalse(Proposal.objects.exists())

    def test_natural_model_cannot_bypass_role(self):
        from unittest.mock import patch
        from django.test import override_settings
        self.login(self.front)
        self.natural("Open "+self.patient.full_name)
        with override_settings(ALDERWICK_SYNTHETIC_RECORD_CHAT=True), patch("clinic.gemini.generate_text",return_value='{"intent":"propose","actions":[{"action":"allergy","record_id":null,"payload":{"substance":"Latex","severity":"mild"}}]}'):
            result=self.natural("Document a clinical finding")
        self.assertEqual(result.status_code,403)
        self.assertFalse(Proposal.objects.exists())


    def archive_url(self, kind, pk, operation):
        return reverse("staff_profiles:archive_record", args=[kind, pk, operation])

    def test_patient_archive_review_restore_preserves_chart_and_portal(self):
        from .models import ArchivedPatient
        self.login(self.admin)
        url=self.archive_url("patient",self.patient.pk,"archive")
        self.assertEqual(self.client.get(url).status_code,200)
        self.assertFalse(ArchivedPatient.objects.exists())
        self.assertEqual(self.client.post(url,{}).status_code,400)
        self.assertEqual(self.client.post(url,{"decision":"confirm"}).status_code,302)
        self.assertTrue(ArchivedPatient.objects.filter(patient=self.patient).exists())
        self.assertTrue(Allergy.objects.filter(pk=self.allergy.pk).exists())
        self.assertEqual(self.profile(self.patient).status_code,403)
        self.assertEqual(self.client.post(url,{"decision":"confirm"}).status_code,409)
        self.login(self.patient.user)
        self.assertContains(self.client.get(reverse("portal:health_summary")),"SECRET-ALLERGY")
        self.login(self.admin)
        self.assertEqual(self.client.post(self.archive_url("patient",self.patient.pk,"restore"),{"decision":"confirm"}).status_code,302)
        self.assertEqual(self.profile(self.patient).status_code,200)
        self.assertFalse(ArchivedPatient.objects.exists())
        self.assertTrue(AuditLog.objects.filter(action="patient_archive",patient=self.patient).exists())

    def test_archive_permission_and_csrf(self):
        from .models import ArchivedPatient
        url=self.archive_url("patient",self.patient.pk,"archive")
        for role in (self.front,self.provider.user,self.engineer,self.fake,self.patient.user):
            self.login(role)
            self.assertEqual(self.client.post(url,{"decision":"confirm"}).status_code,403)
        self.login(self.admin)
        c=Client(enforce_csrf_checks=True)
        c.cookies=self.client.cookies
        self.assertEqual(c.post(url,{"decision":"confirm"}).status_code,403)
        self.assertFalse(ArchivedPatient.objects.exists())

    def test_staff_archive_and_restore(self):
        from .models import ArchivedStaff
        self.login(self.admin)
        url=self.archive_url("staff",self.front.pk,"archive")
        self.assertEqual(self.client.get(url).status_code,200)
        self.front.refresh_from_db()
        self.assertTrue(self.front.is_active)
        self.assertEqual(self.client.post(url,{"decision":"confirm"}).status_code,302)
        self.front.refresh_from_db()
        self.assertFalse(self.front.is_active)
        self.assertTrue(ArchivedStaff.objects.filter(employee=self.front).exists())
        self.assertEqual(self.client.post(self.archive_url("staff",self.admin.pk,"archive"),{"decision":"confirm"}).status_code,403)
        self.assertEqual(self.client.post(self.archive_url("staff",self.patient.user_id,"archive"),{"decision":"confirm"}).status_code,403)
        self.assertEqual(self.client.post(self.archive_url("staff",self.front.pk,"restore"),{"decision":"confirm"}).status_code,302)
        self.front.refresh_from_db()
        self.assertTrue(self.front.is_active)
        self.assertFalse(ArchivedStaff.objects.exists())

    def test_natural_combines_two_demographic_changes(self):
        self.login(self.front)
        self.natural("Open "+self.patient.full_name)
        result=self.natural("Change phone to 555-0134 and update email to fictional@example.com",actions=[("patient.edit",None,{"phone":"555-0134"}),("patient.edit",None,{"email":"fictional@example.com"})])
        self.assertEqual(result.status_code,200)
        self.assertEqual(len(result.json()["sources"]),1)
        self.patient.refresh_from_db()
        self.assertNotEqual(self.patient.phone,"555-0134")
        self.assertEqual(self.client.post(result.json()["sources"][0]["url"],{"decision":"confirm"}).status_code,302)
        self.patient.refresh_from_db()
        self.assertEqual(self.patient.phone,"555-0134")
        self.assertEqual(self.patient.email,"fictional@example.com")

    def test_natural_conflicting_changes_do_not_stage(self):
        self.login(self.front)
        self.natural("Open "+self.patient.full_name)
        self.natural("Change phone to 555-0134 and update phone to 555-0135",actions=[("patient.edit",None,{"phone":"555-0134"}),("patient.edit",None,{"phone":"555-0135"})])
        self.assertFalse(Proposal.objects.exists())


    def test_archive_blocked_by_future_appointment(self):
        from .models import ArchivedPatient, ArchivedStaff
        kind=make_appointment_type()
        slot=available_slots(self.provider,timezone.localdate(),days=7,appointment_type=kind,office=self.office,limit=1)[0]
        make_appointment(patient=self.patient,provider=self.provider,office=self.office,appointment_type=kind,start=slot.start)
        self.login(self.admin)
        for record_kind, pk in (("patient",self.patient.pk),("staff",self.provider.user_id)):
            result=self.client.post(self.archive_url(record_kind,pk,"archive"),{"decision":"confirm"})
            self.assertEqual(result.status_code,409)
        self.assertFalse(ArchivedPatient.objects.exists())
        self.assertFalse(ArchivedStaff.objects.exists())

    def test_natural_appointment_option_requires_confirmation_and_cannot_replay(self):
        kind=make_appointment_type()
        self.login(self.front)
        self.natural("Open "+self.patient.full_name)
        options=self.natural("Find "+kind.name+" appointment")
        self.assertEqual(options.status_code,200)
        self.assertIn("Available",options.json()["answer"])
        self.assertFalse(Appointment.objects.filter(patient=self.patient).exists())
        selected=self.natural("Choose option 1")
        self.assertEqual(len(selected.json()["sources"]),1)
        path=selected.json()["sources"][0]["url"]
        self.assertFalse(Appointment.objects.filter(patient=self.patient).exists())
        self.assertIn("expired",self.natural("Choose option 1").json()["answer"])
        self.assertEqual(self.client.post(path,{"decision":"confirm"}).status_code,302)
        self.assertEqual(Appointment.objects.filter(patient=self.patient).count(),1)
        self.assertEqual(self.client.post(path,{"decision":"confirm"}).status_code,403)


    def test_archive_invalidates_prepared_patient_change(self):
        self.login(self.front)
        self.natural("Open "+self.patient.full_name)
        result=self.natural("Change phone to 555-0188",actions=[("patient.edit",None,{"phone":"555-0188"})])
        path=result.json()["sources"][0]["url"]
        admin_client=Client()
        admin_client.force_login(self.admin)
        self.assertEqual(admin_client.post(self.archive_url("patient",self.patient.pk,"archive"),{"decision":"confirm"}).status_code,302)
        self.assertEqual(self.client.post(path,{"decision":"confirm"}).status_code,403)
        self.patient.refresh_from_db()
        self.assertNotEqual(self.patient.phone,"555-0188")

    def test_two_proposals_for_same_record_do_not_overwrite_newer_values(self):
        self.login(self.front)
        self.natural("Open "+self.patient.full_name)
        first=self.natural("Change phone to 555-0181",actions=[("patient.edit",None,{"phone":"555-0181"})]).json()["sources"][0]["url"]
        second=self.natural("Change phone to 555-0182",actions=[("patient.edit",None,{"phone":"555-0182"})]).json()["sources"][0]["url"]
        self.assertEqual(self.client.post(second,{"decision":"confirm"}).status_code,302)
        self.assertEqual(self.client.post(first,{"decision":"confirm"}).status_code,409)
        self.patient.refresh_from_db()
        self.assertEqual(self.patient.phone,"555-0182")

    def test_legacy_record_reply_is_marked_private(self):
        self.login(self.front)
        response=self.record_chat(f"record {self.patient.mrn} show")
        self.assertTrue(response.json()["record_mode"])

    def test_record_history_rejected_when_switching_reference_modes(self):
        import json
        from unittest.mock import patch
        self.login(self.front)
        with patch("clinic.staff_assistant.gemini.run_agent_turn") as model:
            response=self.client.post(reverse("clinic:staff_assistant_chat"),json.dumps({
                "mode":"website",
                "messages":[{"role":"user","content":"Pull up patient chart"},
                            {"role":"assistant","content":"Private chart information"},
                            {"role":"user","content":"What are the office hours?"}]
            }),content_type="application/json")
            self.assertEqual(response.status_code,200)
            self.assertTrue(response.json()["record_mode"])
            model.assert_not_called()

    def test_unsuccessful_slot_search_invalidates_old_options(self):
        kind=make_appointment_type()
        self.login(self.front)
        self.natural("Open "+self.patient.full_name)
        self.assertIn("Available",self.natural("Find "+kind.name+" appointment").json()["answer"])
        self.natural("Find nonexistent-type appointment")
        self.assertIn("expired",self.natural("Choose option 1").json()["answer"])
        self.assertFalse(Proposal.objects.exists())


    def test_signed_visit_addendum_requires_confirmation_and_preserves_original(self):
        from clinic.testing import make_visit
        from clinic.models import Visit
        from .models import VisitAmendment
        note=make_visit(patient=self.patient,provider=self.provider,status=Visit.Status.DRAFT)
        note.sign(self.provider.user)
        original=(note.assessment,note.plan,note.signed_at)
        self.login(self.provider.user)
        url=reverse("staff_profiles:prepare_record",args=["visit.amend",self.patient.pk,note.pk])
        response=self.client.post(url,{"reason":"Correction","clinical_addendum":"Internal correction","patient_addendum":"Updated instructions"})
        self.assertEqual(response.status_code,302,response.content[:2000])
        self.assertFalse(VisitAmendment.objects.exists())
        path=response["Location"]
        self.assertContains(self.client.get(path),"Updated instructions")
        self.assertEqual(self.client.post(path,{"decision":"confirm"}).status_code,302)
        self.assertEqual(self.client.post(path,{"decision":"confirm"}).status_code,403)
        self.assertEqual(VisitAmendment.objects.filter(visit=note).count(),1)
        note.refresh_from_db()
        self.assertEqual((note.assessment,note.plan,note.signed_at),original)
        self.login(self.patient.user)
        page=self.client.get(reverse("portal:visit_detail",args=[note.pk]))
        self.assertContains(page,"Updated instructions")
        self.assertNotContains(page,"Internal correction")
        self.login(self.foreign.user)
        self.assertEqual(self.client.get(reverse("portal:visit_detail",args=[note.pk])).status_code,404)

    def test_signed_visit_addendum_authorization(self):
        from clinic.testing import make_visit
        from clinic.models import Visit
        from .models import VisitAmendment
        note=make_visit(patient=self.patient,provider=self.provider,status=Visit.Status.DRAFT)
        note.sign(self.provider.user)
        url=reverse("staff_profiles:prepare_record",args=["visit.amend",self.patient.pk,note.pk])
        for user in (self.front,self.admin,self.other.user,self.engineer):
            self.login(user)
            self.assertEqual(self.client.post(url,{"reason":"Correction","clinical_addendum":"Not allowed"}).status_code,403)
        self.assertFalse(VisitAmendment.objects.exists())

    def test_signed_visit_addendum_through_record_chat(self):
        from clinic.testing import make_visit
        from clinic.models import Visit
        from .models import VisitAmendment
        note=make_visit(patient=self.patient,provider=self.provider,status=Visit.Status.DRAFT)
        note.sign(self.provider.user)
        self.login(self.provider.user)
        self.natural("Open "+self.patient.full_name)
        result=self.natural(f"Amend signed visit {note.pk} reason: correction; clinical addendum: internal text; patient addendum: follow-up instructions",actions=[("visit.amend",note.pk,{"reason":"correction","clinical_addendum":"internal text","patient_addendum":"follow-up instructions"})])
        self.assertEqual(result.status_code,200)
        self.assertEqual(len(result.json()["sources"]),1)
        self.assertFalse(VisitAmendment.objects.exists())
        self.assertEqual(self.client.post(result.json()["sources"][0]["url"],{"decision":"confirm"}).status_code,302)
        self.assertEqual(VisitAmendment.objects.get(visit=note).patient_addendum,"follow-up instructions")


    def test_archived_patient_hidden_from_legacy_active_directories_but_history_retained(self):
        from clinic.services import active_patients
        self.login(self.admin)
        self.assertEqual(self.client.post(self.archive_url("patient",self.patient.pk,"archive"),{"decision":"confirm"}).status_code,302)
        self.assertFalse(active_patients().filter(pk=self.patient.pk).exists())
        self.login(self.provider.user)
        self.assertEqual(self.client.get(reverse("clinician:chart",args=[self.patient.pk])).status_code,200)
        self.login(self.patient.user)
        self.assertContains(self.client.get(reverse("portal:health_summary")),"SECRET-ALLERGY")

    def test_archived_patient_cannot_be_booked_via_shared_legacy_service(self):
        from clinic.services import book_appointment, SlotUnavailable
        self.login(self.admin)
        self.assertEqual(self.client.post(self.archive_url("patient",self.patient.pk,"archive"),{"decision":"confirm"}).status_code,302)
        kind=make_appointment_type()
        slot=available_slots(self.provider,timezone.localdate(),days=7,appointment_type=kind,office=self.office,limit=1)[0]
        with self.assertRaises(SlotUnavailable):
            book_appointment(patient=self.patient,provider=self.provider,office=self.office,appointment_type=kind,start=slot.start)
        self.assertFalse(Appointment.objects.filter(patient=self.patient).exists())
        self.assertEqual(self.client.post(self.archive_url("patient",self.patient.pk,"restore"),{"decision":"confirm"}).status_code,302)
        self.assertIsNotNone(book_appointment(patient=self.patient,provider=self.provider,office=self.office,appointment_type=kind,start=slot.start))


    def test_record_chat_registration_requires_confirmation(self):
        self.login(self.provider.user)
        result=self.natural("Register patient first name: Fictional; last name: Newpatient; date of birth: 1990-01-01; sex: X; phone: 555-0110")
        self.assertEqual(result.status_code,200)
        self.assertFalse(Patient.objects.filter(last_name="Newpatient").exists())
        self.assertEqual(self.client.post(result.json()["sources"][0]["url"],{"decision":"confirm"}).status_code,302)
        self.assertEqual(Patient.objects.get(last_name="Newpatient").primary_provider,self.provider)

    def test_record_chat_draft_creation_is_not_patient_visible_until_signed(self):
        from clinic.models import Visit
        self.login(self.provider.user)
        self.natural("Open "+self.patient.full_name)
        result=self.natural("Create draft visit type: Follow-up; date: 2026-12-02T10:00:00-07:00; chief complaint: Fictional concern",actions=[("visit.create",None,{"visit_type":"Follow-up","visit_date":"2026-12-02T10:00:00-07:00","chief_complaint":"Fictional concern"})])
        self.assertEqual(result.status_code,200)
        self.assertFalse(Visit.objects.filter(patient=self.patient).exists())
        self.assertEqual(self.client.post(result.json()["sources"][0]["url"],{"decision":"confirm"}).status_code,302)
        visit=Visit.objects.get(patient=self.patient)
        self.assertEqual(visit.status,Visit.Status.DRAFT)
        self.assertEqual(visit.provider,self.provider)
        self.login(self.patient.user)
        self.assertEqual(self.client.get(reverse("portal:visit_detail",args=[visit.pk])).status_code,404)

    def test_front_desk_cannot_create_clinical_draft_or_patient_via_chat(self):
        self.login(self.front)
        self.natural("Open "+self.patient.full_name)
        self.assertEqual(self.natural("Create draft visit type: Follow-up; date: 2026-12-02T10:00:00-07:00",actions=[("visit.create",None,{"visit_type":"Follow-up","visit_date":"2026-12-02T10:00:00-07:00","chief_complaint":""})]).status_code,403)
        self.assertEqual(self.natural("Register patient first name: Fictional; last name: Newpatient; date of birth: 1990-01-01; sex: X").status_code,403)
        self.assertFalse(Proposal.objects.exists())


    def test_active_record_session_blocks_reference_mode_until_explicit_clear(self):
        import json
        from unittest.mock import patch
        self.login(self.front)
        self.natural("Open "+self.patient.full_name)
        def reference():
            return self.client.post(reverse("clinic:staff_assistant_chat"),json.dumps({
                "mode":"website","messages":[{"role":"user","content":"What are the office hours?"}]
            }),content_type="application/json")
        with patch("clinic.staff_assistant.gemini.run_agent_turn",return_value={"answer":"Office hours","sources":[]}) as model:
            self.assertTrue(reference().json()["record_mode"])
            model.assert_not_called()
            self.assertIn("cleared",self.natural("clear patient").json()["answer"])
            self.assertEqual(reference().status_code,200)
            model.assert_called_once()

    def test_auto_registration_is_routed_locally_not_to_reference_model(self):
        from unittest.mock import patch
        self.login(self.provider.user)
        with patch("clinic.staff_assistant.gemini.run_agent_turn") as model:
            response=self.record_chat("Register patient first name: Fictional; last name: Private; date of birth: 1990-01-01; sex: X")
            self.assertEqual(response.status_code,200)
            self.assertTrue(response.json()["record_mode"])
            self.assertEqual(len(response.json()["sources"]),1)
            model.assert_not_called()


    def test_first_turn_patient_lookup_never_reaches_reference_model(self):
        import json
        from unittest.mock import patch
        self.login(self.provider.user)
        for verb in ("Open", "Find", "Look up", "Select", "Switch to", "Pull up"):
            self.client.session.flush()
            self.login(self.provider.user)
            with patch("clinic.staff_assistant.gemini.run_agent_turn") as model:
                result=self.record_chat(verb+" "+self.patient.full_name)
                self.assertEqual(result.status_code,200)
                self.assertTrue(result.json()["record_mode"])
                model.assert_not_called()

    def test_private_first_turn_blocked_in_explicit_reference_modes(self):
        import json
        from unittest.mock import patch
        self.login(self.provider.user)
        for mode in ("website","medicine","answer","draft"):
            for message in ("Open "+self.patient.full_name, "Find "+self.patient.full_name,
                            "Register patient first name: Fictional; last name: Private; date of birth: 1990-01-01; sex: X"):
                with patch("clinic.staff_assistant.gemini.run_agent_turn") as model:
                    response=self.client.post(reverse("clinic:staff_assistant_chat"),json.dumps({
                        "mode":mode,"messages":[{"role":"user","content":message}]
                    }),content_type="application/json")
                    self.assertEqual(response.status_code,200)
                    self.assertTrue(response.json()["record_mode"])
                    model.assert_not_called()
        self.assertFalse(Proposal.objects.exists())


    def test_partial_proposal_cannot_capture_mismatched_record_versions(self):
        from unittest.mock import patch
        from django.test import RequestFactory
        self.login(self.provider.user)
        request = RequestFactory().post("/staff/profiles/")
        request.user = self.provider.user
        request.session = self.client.session
        original_form = services._form
        calls = 0

        def concurrent_edit(*args, **kwargs):
            nonlocal calls
            result = original_form(*args, **kwargs)
            calls += 1
            if calls == 1:
                Patient.objects.filter(pk=self.patient.pk).update(email="newer@example.com")
            return result

        with patch.object(services, "_form", side_effect=concurrent_edit):
            with self.assertRaises(ValidationError):
                services.propose(request, action="patient.edit", target_id=self.patient.pk,
                                 payload={"phone": "555-0114"})
        self.assertFalse(Proposal.objects.exists())
        self.patient.refresh_from_db()
        self.assertEqual(self.patient.email, "newer@example.com")
        self.assertNotEqual(self.patient.phone, "555-0114")

    def test_archive_protects_active_encounters_even_after_start_time(self):
        import datetime
        from .models import ArchivedPatient, ArchivedStaff
        start = timezone.now() - datetime.timedelta(minutes=5)
        appt = make_appointment(patient=self.patient, provider=self.provider, office=self.office, start=start)
        for status in (Appointment.Status.SCHEDULED, Appointment.Status.CHECKED_IN):
            appt.status = status
            appt.save(update_fields=["status"])
            self.login(self.admin)
            for kind, pk in (("patient", self.patient.pk), ("staff", self.provider.user_id)):
                result = self.client.post(self.archive_url(kind, pk, "archive"), {"decision": "confirm"})
                self.assertEqual(result.status_code, 409)
            self.assertFalse(ArchivedPatient.objects.exists())
            self.assertFalse(ArchivedStaff.objects.exists())
        appt.status = Appointment.Status.CHECKED_IN
        appt.end = timezone.now() - datetime.timedelta(minutes=1)
        appt.save(update_fields=["status", "end"])
        self.assertEqual(self.client.post(self.archive_url("patient", self.patient.pk, "archive"),
                                         {"decision": "confirm"}).status_code, 409)
        appt.status = Appointment.Status.COMPLETED
        appt.save(update_fields=["status"])
        self.assertEqual(self.client.post(self.archive_url("patient", self.patient.pk, "archive"),
                                         {"decision": "confirm"}).status_code, 302)
