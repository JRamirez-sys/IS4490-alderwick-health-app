import datetime
import json
from unittest import mock

from django.core import mail
from django.test import Client, TestCase
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from aiops.models import AIOperation
from audit.models import AuditLog
from clinic import gemini
from clinic.models import AppointmentRequest, PolicyDocument
from clinic.testing import make_office, make_patient, make_plan, make_provider, make_specialty, make_user
from public.models import PublicAISummaryCache, PublicAISummaryCacheEvent


def request_data(**overrides):
    data = {
        "first_name": "Rae",
        "last_name": "Visitor",
        "date_of_birth": "1991-02-03",
        "email": "rae@example.com",
        "phone": "",
        "is_new_patient": "on",
        "insurance_plan": "",
        "insurance_other": "Out-of-state plan",
        "preferred_specialty": "",
        "preferred_provider": "",
        "preferred_office": "",
        "preferred_times": "Mornings",
        "reason": "Annual checkup",
        "acknowledge": "on",
    }
    data.update(overrides)
    return data


class DirectoryPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.plan = make_plan(name="SilverPeak PPO", code="silverpeak-ppo")
        cls.peds = make_specialty(name="Pediatrics", slug="pediatrics")
        cls.derm = make_specialty(name="Dermatology", slug="dermatology")
        cls.sandy = make_office(name="Alderwick Sandy Clinic", slug="sandy")
        cls.virtual = make_office(name="Alderwick Virtual Care", slug="virtual-care", is_virtual=True)
        cls.liu = make_provider(
            first_name="Grace", last_name="Liu", slug="grace-liu", specialty=cls.peds, office=cls.sandy,
            languages="English, Mandarin", plans=[cls.plan], accepting_new_patients=True, offers_telehealth=False,
        )
        cls.brooks = make_provider(
            first_name="Natalie", last_name="Brooks", slug="natalie-brooks", specialty=cls.derm, office=cls.sandy,
            languages="English", accepting_new_patients=False, offers_telehealth=True, gender="M",
        )
        cls.hidden = make_provider(first_name="Gone", last_name="Away", slug="gone-away", is_active=False)
        PolicyDocument.objects.create(
            title="New Patient Policy",
            slug="new-patients",
            category="patient_policy",
            summary="How to become an Alderwick patient and prepare for your first visit.",
            body="## Bring\n- Insurance card", effective_date=datetime.date(2026, 1, 1),
        )
        PolicyDocument.objects.create(
            title="Internal memo", slug="internal", category="privacy", summary="s", body="secret",
            effective_date=datetime.date(2026, 1, 1), is_public=False,
        )

    def names(self, response):
        return [p.last_name for p, _ in response.context["results"]]

    def test_home(self):
        response = self.client.get(reverse("public:home"))
        self.assertContains(response, "Pediatrics")
        self.assertContains(response, "Alderwick Sandy Clinic")
        self.assertEqual(response.context["provider_count"], 2)

    def test_non_english_patient_sees_public_translation_controls(self):
        patient = make_patient(provider=self.liu, preferred_language="Spanish")
        self.client.force_login(patient.user)

        home = self.client.get(reverse("public:home"))
        resource = self.client.get(reverse("public:resource_detail", args=["new-patients"]))

        self.assertContains(home, 'id="portal-page-translate-button"')
        self.assertContains(home, "portal-translation.js")
        self.assertContains(home, 'data-preferred-language="Spanish"')
        self.assertContains(resource, "Download Spanish PDF")

    def test_english_patient_does_not_see_public_translation_controls(self):
        patient = make_patient(provider=self.liu, preferred_language="English")
        self.client.force_login(patient.user)

        response = self.client.get(reverse("public:home"))

        self.assertNotContains(response, 'id="portal-page-translate-button"')
        self.assertNotContains(response, "portal-translation.js")

    @mock.patch(
        "public.views.gemini.translate_text_batch",
        return_value=["Nueva política", "Resumen", "Contenido de la política"],
    )
    def test_non_english_patient_can_download_translated_policy_pdf(self, translate_text_batch):
        patient = make_patient(provider=self.liu, preferred_language="Spanish")
        self.client.force_login(patient.user)

        response = self.client.post(
            reverse("public:resource_translated_download", args=["new-patients"]),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn('filename="new-patients-spanish.pdf"', response["Content-Disposition"])
        self.assertTrue(response.content.startswith(b"%PDF"))
        translate_text_batch.assert_called_once_with(
            [
                "New Patient Policy",
                "How to become an Alderwick patient and prepare for your first visit.",
                "## Bring\n- Insurance card",
            ],
            "Spanish",
            actor_role="patient",
            operation="portal_page_translation",
        )

    @mock.patch("public.views.gemini.translate_text_batch")
    def test_english_patient_cannot_download_translated_policy_pdf(self, translate_text_batch):
        patient = make_patient(provider=self.liu, preferred_language="English")
        self.client.force_login(patient.user)

        response = self.client.post(
            reverse("public:resource_translated_download", args=["new-patients"]),
        )

        self.assertEqual(response.status_code, 400)
        translate_text_batch.assert_not_called()

    def test_provider_list_shows_active_providers_with_next_slot(self):
        response = self.client.get(reverse("public:provider_list"))
        self.assertEqual(sorted(self.names(response)), ["Brooks", "Liu"])
        self.assertIsNotNone(response.context["results"][0][1])

    def test_provider_filters(self):
        url = reverse("public:provider_list")
        cases = {
            "specialty=pediatrics": ["Liu"],
            "office=sandy": ["Brooks", "Liu"],
            "insurance=silverpeak-ppo": ["Liu"],
            "language=Mandarin": ["Liu"],
            "accepting=1": ["Liu"],
            "telehealth=1": ["Brooks"],
            "gender=M": ["Brooks"],
            "q=grace": ["Liu"],
            "q=dermatology": ["Brooks"],
            "specialty=pediatrics&telehealth=1": [],
        }
        for query, expected in cases.items():
            with self.subTest(query=query):
                self.assertEqual(sorted(self.names(self.client.get(f"{url}?{query}"))), expected)

    def test_empty_results_message(self):
        response = self.client.get(reverse("public:provider_list") + "?q=zzz")
        self.assertContains(response, "No providers match")

    def test_provider_detail(self):
        response = self.client.get(reverse("public:provider_detail", args=["grace-liu"]))
        self.assertContains(response, "Dr. Grace Liu, MD")
        self.assertContains(response, "SilverPeak PPO")
        self.assertTrue(response.context["slots"])
        self.assertEqual(self.client.get(reverse("public:provider_detail", args=["gone-away"])).status_code, 404)

    def test_locations(self):
        self.assertContains(self.client.get(reverse("public:location_list")), "Alderwick Sandy Clinic")
        detail = self.client.get(reverse("public:location_detail", args=["sandy"]))
        self.assertContains(detail, "Grace Liu")
        self.assertEqual(self.client.get(reverse("public:location_detail", args=["nowhere"])).status_code, 404)

    def test_insurance_matrix(self):
        response = self.client.get(reverse("public:insurance"))
        plan, row = response.context["matrix"][0]
        accepted = {specialty.name: ok for specialty, ok in row}
        self.assertTrue(accepted["Pediatrics"])
        self.assertFalse(accepted["Dermatology"])

    def test_resources(self):
        listing = self.client.get(reverse("public:resource_list"))
        self.assertContains(listing, "New Patient Policy")
        self.assertNotContains(listing, "Internal memo")
        detail = self.client.get(reverse("public:resource_detail", args=["new-patients"]))
        self.assertContains(detail, "<h3>Bring</h3>", html=True)
        self.assertContains(detail, "Patient policies")
        self.assertContains(detail, "How to become an Alderwick patient and prepare for your first visit.")
        self.assertContains(detail, '<time datetime="2026-01-01">January 1, 2026</time>', html=True)
        self.assertContains(detail, "AI policy summary")
        self.assertContains(detail, "Generate AI summary PDF")
        self.assertEqual(self.client.get(reverse("public:resource_detail", args=["internal"])).status_code, 404)

    def test_custom_404_page(self):
        response = self.client.get("/does-not-exist/")
        self.assertEqual(response.status_code, 404)
        self.assertContains(response, "couldn't find that page", status_code=404)


class AppointmentRequestFormTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.provider = make_provider(slug="grace-liu")

    def test_prefill_from_provider(self):
        response = self.client.get(reverse("public:request_appointment") + "?provider=grace-liu")
        form = response.context["form"]
        self.assertEqual(form.initial["preferred_provider"], self.provider)
        self.assertEqual(form.initial["preferred_specialty"], self.provider.specialty)

    def test_valid_request_is_saved_audited_and_confirmed(self):
        response = self.client.post(reverse("public:request_appointment"), request_data())
        self.assertRedirects(response, reverse("public:request_thanks"))
        request = AppointmentRequest.objects.get()
        self.assertEqual(request.source, AppointmentRequest.Source.WEBSITE)
        self.assertEqual(request.status, AppointmentRequest.Status.SUBMITTED)
        self.assertTrue(request.is_new_patient)
        self.assertTrue(AuditLog.objects.filter(action=AuditLog.Action.CREATE_APPOINTMENT_REQUEST).exists())
        thanks = self.client.get(reverse("public:request_thanks"))
        self.assertContains(thanks, request.reference)
        self.assertContains(thanks, "Want a short summary of your request?")
        self.assertContains(
            thanks,
            "Gemini gets only your selected specialty, provider, and clinic. Your name, date of birth, contact details, insurance, and reason for visit stay private.",
        )

    def test_thanks_page_recovers_summary_option_for_existing_session_request(self):
        self.client.post(reverse("public:request_appointment"), request_data())
        session = self.client.session
        session.pop("last_appointment_summary_fields")
        session.save()

        thanks = self.client.get(reverse("public:request_thanks"))

        self.assertContains(thanks, "Want a short summary of your request?")
        self.assertEqual(
            self.client.session["last_appointment_summary_fields"],
            {"specialty": "", "provider": "", "office": ""},
        )

    def test_validation_errors(self):
        tomorrow = (timezone.localdate() + datetime.timedelta(days=1)).isoformat()
        cases = {
            "no contact": request_data(email="", phone=""),
            "future birth date": request_data(date_of_birth=tomorrow),
            "no insurance": request_data(insurance_other=""),
            "no acknowledgement": request_data(acknowledge=""),
            "no reason": request_data(reason=""),
        }
        for label, data in cases.items():
            with self.subTest(case=label):
                response = self.client.post(reverse("public:request_appointment"), data)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context["form"].errors)
        self.assertFalse(AppointmentRequest.objects.exists())

    def test_thanks_page_requires_a_submission(self):
        self.assertRedirects(self.client.get(reverse("public:request_thanks")), reverse("public:request_appointment"))

    def test_signed_in_patients_use_the_portal_form(self):
        patient = make_patient()
        self.client.force_login(patient.user)
        response = self.client.get(reverse("public:request_appointment"))
        self.assertRedirects(response, reverse("portal:request_appointment"))

    def test_appointment_summary_uses_only_selected_public_scheduling_fields(self):
        office = self.provider.offices.first()
        self.client.post(
            reverse("public:request_appointment"),
            request_data(
                first_name="PrivateName",
                last_name="PrivateSurname",
                date_of_birth="1985-06-07",
                email="private@example.com",
                phone="8015550199",
                insurance_other="Private insurance detail",
                preferred_specialty=self.provider.specialty.pk,
                preferred_provider=self.provider.pk,
                preferred_office=office.pk,
                preferred_times="Private preferred time",
                reason="Private health details that must not reach Gemini",
            ),
        )
        with mock.patch(
            "public.ai_summaries.gemini.generate_text",
            return_value="You requested this provider at this clinic.",
        ) as generate:
            response = self.client.post(
                reverse("public:appointment_summary"),
                {"delivery": "download", "email": ""},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response.content.startswith(b"%PDF"))
        prompt = json.loads(generate.call_args.args[0])
        self.assertEqual(
            prompt,
            {
                "specialty": self.provider.specialty.name,
                "provider": self.provider.display_name,
                "office": office.name,
            },
        )
        self.assertNotIn("PrivateName", generate.call_args.args[0])
        self.assertNotIn("private@example.com", generate.call_args.args[0])
        self.assertNotIn("Private health details", generate.call_args.args[0])
        self.assertEqual(
            generate.call_args.kwargs["operation"],
            AIOperation.Operation.PUBLIC_APPOINTMENT_SUMMARY,
        )
        self.assertEqual(generate.call_args.kwargs["actor_role"], "public_visitor")
        self.assertFalse(PublicAISummaryCache.objects.exists())
        self.assertFalse(PublicAISummaryCacheEvent.objects.exists())


class PublicAISummaryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.insurance_plan = make_plan(
            name="SilverPeak PPO",
            carrier="SilverPeak Health",
            code="silverpeak-ppo",
        )
        cls.insurance_specialty = make_specialty(name="Family Medicine", slug="family-medicine")
        cls.insurance_office = make_office()
        make_provider(
            office=cls.insurance_office,
            specialty=cls.insurance_specialty,
            plans=[cls.insurance_plan],
            with_user=False,
            first_name="Private",
            last_name="Provider",
        )
        cls.document = PolicyDocument.objects.create(
            title="New Patient Policy",
            slug="new-patients",
            category=PolicyDocument.Category.PATIENT_POLICY,
            summary="Getting started at Alderwick.",
            body="Bring a photo ID and insurance card. Arrive 15 minutes early.",
            effective_date=datetime.date(2026, 1, 1),
        )
        PolicyDocument.objects.create(
            title="Insurance and Billing FAQ",
            slug="insurance-billing",
            category=PolicyDocument.Category.BILLING,
            summary="Insurance and payment details.",
            body="Confirm coverage with your insurer.",
            effective_date=datetime.date(2026, 1, 1),
        )
        PolicyDocument.objects.create(
            title="Preparing for Your Visit",
            slug="preparing-for-your-visit",
            category=PolicyDocument.Category.VISIT_PREPARATION,
            summary="Get ready for your visit.",
            body="Bring your current medication list.",
            effective_date=datetime.date(2026, 1, 1),
        )
        cls.after_hours_document = PolicyDocument.objects.create(
            title="After Hours",
            slug="after-hours-and-emergencies",
            category=PolicyDocument.Category.PATIENT_POLICY,
            summary="After-hours information.",
            body="Call the nurse line.",
            effective_date=datetime.date(2026, 1, 1),
        )
        cls.privacy_document = PolicyDocument.objects.create(
            title="Privacy Notice",
            slug="privacy-notice",
            category=PolicyDocument.Category.PRIVACY,
            summary="Privacy practices.",
            body="We protect your information.",
            effective_date=datetime.date(2026, 1, 1),
        )
        cls.private_document = PolicyDocument.objects.create(
            title="Internal Policy",
            slug="internal-policy",
            category=PolicyDocument.Category.PATIENT_POLICY,
            summary="Internal guidance.",
            body="Not for public distribution.",
            effective_date=datetime.date(2026, 1, 1),
            is_public=False,
        )

    def policy_summary_url(self, slug="new-patients"):
        return reverse("public:resource_summary", args=[slug])

    def test_insurance_page_offers_an_expandable_summary(self):
        response = self.client.get(reverse("public:insurance"))

        self.assertContains(response, "AI insurance summary")
        self.assertContains(response, "Get a concise overview as a PDF or by email")
        self.assertContains(response, reverse("public:insurance_summary"))

    def test_insurance_summary_pdf_uses_only_public_plan_and_specialty_data(self):
        with mock.patch(
            "public.ai_summaries.gemini.generate_text",
            return_value="SilverPeak PPO is listed for Family Medicine.",
        ) as generate:
            response = self.client.post(
                reverse("public:insurance_summary"),
                {"delivery": "download", "email": ""},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn('filename="insurance-we-accept-ai-summary.pdf"', response["Content-Disposition"])
        self.assertTrue(response.content.startswith(b"%PDF"))
        prompt = json.loads(generate.call_args.args[0])
        self.assertEqual(
            prompt["plans"],
            [
                {
                    "plan": "SilverPeak PPO",
                    "carrier": "SilverPeak Health",
                    "plan_type": "PPO",
                    "accepted_specialties": ["Family Medicine"],
                }
            ],
        )
        self.assertEqual(
            prompt["page_note"],
            "Coverage varies by specialty. Check individual provider pages for details.",
        )
        self.assertNotIn("PrivateProvider", generate.call_args.args[0])
        self.assertEqual(
            generate.call_args.kwargs["operation"],
            AIOperation.Operation.PUBLIC_INSURANCE_SUMMARY,
        )
        self.assertEqual(generate.call_args.kwargs["actor_role"], "public_visitor")

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_insurance_summary_can_be_emailed_to_the_address_the_visitor_enters(self):
        with mock.patch(
            "public.ai_summaries.gemini.generate_text",
            return_value="SilverPeak PPO is listed for Family Medicine.",
        ) as generate:
            response = self.client.post(
                reverse("public:insurance_summary"),
                {"delivery": "email", "email": "visitor@example.com"},
            )

        self.assertRedirects(response, reverse("public:insurance"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["visitor@example.com"])
        self.assertEqual(mail.outbox[0].attachments[0][2], "application/pdf")
        self.assertTrue(mail.outbox[0].attachments[0][1].startswith(b"%PDF"))
        self.assertNotIn("visitor@example.com", generate.call_args.args[0])

    def test_all_public_policy_pages_have_summary_options(self):
        for document in PolicyDocument.objects.filter(is_public=True):
            with self.subTest(slug=document.slug):
                response = self.client.get(reverse("public:resource_detail", args=[document.slug]))
                self.assertContains(response, "AI policy summary")
                self.assertContains(response, "Generate AI summary PDF")

    def test_additional_public_policy_can_be_summarized(self):
        with mock.patch(
            "public.ai_summaries.gemini.generate_text",
            return_value="Call the nurse line for after-hours concerns.",
        ) as generate:
            response = self.client.post(
                self.policy_summary_url(self.after_hours_document.slug),
                {"delivery": "download", "email": ""},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        prompt = json.loads(generate.call_args.args[0])
        self.assertEqual(prompt["title"], self.after_hours_document.title)
        self.assertEqual(prompt["policy_text"], self.after_hours_document.body)

    def test_public_summary_calls_are_logged_as_public_operations(self):
        client = mock.Mock()
        client.models.generate_content.return_value.text = "A concise summary."

        with (
            mock.patch("clinic.gemini.get_client", return_value=client),
            mock.patch("clinic.gemini.langsmith_api_key", return_value=""),
        ):
            policy_response = self.client.post(
                self.policy_summary_url(),
                {"delivery": "download", "email": ""},
            )
            self.client.post(reverse("public:request_appointment"), request_data())
            appointment_response = self.client.post(
                reverse("public:appointment_summary"),
                {"delivery": "download", "email": ""},
            )
            insurance_response = self.client.post(
                reverse("public:insurance_summary"),
                {"delivery": "download", "email": ""},
            )

        self.assertEqual(policy_response["Content-Type"], "application/pdf")
        self.assertEqual(appointment_response["Content-Type"], "application/pdf")
        self.assertEqual(insurance_response["Content-Type"], "application/pdf")
        logged_operations = {
            record.operation: record
            for record in AIOperation.objects.filter(actor_role="public_visitor")
        }
        self.assertEqual(
            set(logged_operations),
            {
                AIOperation.Operation.PUBLIC_POLICY_SUMMARY,
                AIOperation.Operation.PUBLIC_APPOINTMENT_SUMMARY,
                AIOperation.Operation.PUBLIC_INSURANCE_SUMMARY,
            },
        )
        self.assertTrue(
            all(record.status == AIOperation.Status.SUCCEEDED for record in logged_operations.values())
        )

    def test_private_policy_cannot_be_summarized(self):
        response = self.client.post(
            self.policy_summary_url(self.private_document.slug),
            {"delivery": "download", "email": ""},
        )
        self.assertEqual(response.status_code, 404)

    def test_policy_summary_download_uses_only_the_published_document(self):
        with mock.patch(
            "public.ai_summaries.gemini.generate_text",
            return_value="Bring identification and arrive early.",
        ) as generate:
            response = self.client.post(
                self.policy_summary_url(),
                {"delivery": "download", "email": ""},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response.content.startswith(b"%PDF"))
        prompt = json.loads(generate.call_args.args[0])
        self.assertEqual(prompt["title"], self.document.title)
        self.assertEqual(prompt["policy_text"], self.document.body)
        self.assertNotIn("patient name", prompt)
        self.assertEqual(
            generate.call_args.kwargs["operation"],
            AIOperation.Operation.PUBLIC_POLICY_SUMMARY,
        )
        self.assertEqual(generate.call_args.kwargs["actor_role"], "public_visitor")

    def test_policy_summary_is_reused_between_visitors_without_another_gemini_call(self):
        with mock.patch(
            "public.ai_summaries.gemini.generate_text",
            return_value="Bring identification and arrive early.",
        ) as generate:
            first_response = self.client.post(
                self.policy_summary_url(),
                {"delivery": "download", "email": ""},
            )
            second_response = Client().post(
                self.policy_summary_url(),
                {"delivery": "download", "email": ""},
            )

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 200)
        generate.assert_called_once()
        self.assertEqual(
            PublicAISummaryCache.objects.filter(
                summary_type=PublicAISummaryCache.SummaryType.POLICY,
                resource_key=f"policy:{self.document.pk}",
            ).count(),
            1,
        )
        self.assertEqual(
            PublicAISummaryCacheEvent.objects.filter(
                summary_type=PublicAISummaryCache.SummaryType.POLICY,
                event_type=PublicAISummaryCacheEvent.EventType.MISS,
            ).count(),
            1,
        )
        self.assertEqual(
            PublicAISummaryCacheEvent.objects.filter(
                summary_type=PublicAISummaryCache.SummaryType.POLICY,
                event_type=PublicAISummaryCacheEvent.EventType.HIT,
            ).count(),
            1,
        )

    def test_policy_content_change_discards_stale_summary_and_regenerates(self):
        with mock.patch(
            "public.ai_summaries.gemini.generate_text",
            side_effect=["Original summary.", "Updated summary."],
        ) as generate:
            first_response = self.client.post(
                self.policy_summary_url(),
                {"delivery": "download", "email": ""},
            )
            self.document.body = "Bring a photo ID, insurance card, and medication list."
            self.document.save(update_fields=["body"])
            second_response = self.client.post(
                self.policy_summary_url(),
                {"delivery": "download", "email": ""},
            )

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 200)
        self.assertEqual(generate.call_count, 2)
        cache_entries = PublicAISummaryCache.objects.filter(
            summary_type=PublicAISummaryCache.SummaryType.POLICY,
            resource_key=f"policy:{self.document.pk}",
        )
        self.assertEqual(cache_entries.count(), 1)
        self.assertEqual(cache_entries.get().summary, "Updated summary.")
        self.assertEqual(
            PublicAISummaryCacheEvent.objects.filter(
                summary_type=PublicAISummaryCache.SummaryType.POLICY,
                event_type=PublicAISummaryCacheEvent.EventType.INVALIDATED,
            ).count(),
            1,
        )

    def test_insurance_matrix_change_discards_stale_summary_and_regenerates(self):
        with mock.patch(
            "public.ai_summaries.gemini.generate_text",
            side_effect=["One accepted specialty.", "Two accepted specialties."],
        ) as generate:
            first_response = self.client.post(
                reverse("public:insurance_summary"),
                {"delivery": "download", "email": ""},
            )
            additional_specialty = make_specialty(
                name="Internal Medicine",
                slug="internal-medicine",
            )
            make_provider(
                first_name="Morgan",
                last_name="Lee",
                slug="morgan-lee",
                specialty=additional_specialty,
                office=self.insurance_office,
                plans=[self.insurance_plan],
                with_user=False,
            )
            second_response = self.client.post(
                reverse("public:insurance_summary"),
                {"delivery": "download", "email": ""},
            )

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 200)
        self.assertEqual(generate.call_count, 2)
        cache_entries = PublicAISummaryCache.objects.filter(
            summary_type=PublicAISummaryCache.SummaryType.INSURANCE,
            resource_key="insurance:acceptance-matrix",
        )
        self.assertEqual(cache_entries.count(), 1)
        self.assertEqual(cache_entries.get().summary, "Two accepted specialties.")
        self.assertEqual(
            PublicAISummaryCacheEvent.objects.filter(
                summary_type=PublicAISummaryCache.SummaryType.INSURANCE,
                event_type=PublicAISummaryCacheEvent.EventType.INVALIDATED,
            ).count(),
            1,
        )

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_policy_summary_can_be_emailed_to_the_address_the_visitor_enters(self):
        with mock.patch(
            "public.ai_summaries.gemini.generate_text",
            return_value="Bring identification and arrive early.",
        ) as generate:
            response = self.client.post(
                self.policy_summary_url(),
                {"delivery": "email", "email": "visitor@example.com"},
            )

        self.assertRedirects(response, reverse("public:resource_detail", args=["new-patients"]))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["visitor@example.com"])
        self.assertEqual(mail.outbox[0].attachments[0][2], "application/pdf")
        self.assertTrue(mail.outbox[0].attachments[0][1].startswith(b"%PDF"))
        self.assertNotIn("visitor@example.com", generate.call_args.args[0])

    def test_email_delivery_failure_is_visible_and_not_reported_as_success(self):
        with (
            mock.patch(
                "public.ai_summaries.gemini.generate_text",
                return_value="Bring identification and arrive early.",
            ),
            mock.patch("public.views.EmailMessage.send", side_effect=OSError("SMTP unavailable")),
        ):
            response = self.client.post(
                self.policy_summary_url(),
                {"delivery": "email", "email": "visitor@example.com"},
            )

        self.assertEqual(response.status_code, 503)
        self.assertContains(response, "choose PDF download instead.", status_code=503)

    def test_summary_limit_blocks_additional_ai_requests(self):
        session = self.client.session
        session["public_ai_summary_requests"] = [
            timezone.now().timestamp() for _ in range(5)
        ]
        session.save()
        with mock.patch("public.ai_summaries.gemini.generate_text") as generate:
            response = self.client.post(
                self.policy_summary_url(),
                {"delivery": "download", "email": ""},
            )

        self.assertEqual(response.status_code, 429)
        self.assertContains(response, "short-term summary limit", status_code=429)
        generate.assert_not_called()

    def test_gemini_failure_displays_an_error_instead_of_a_summary_file(self):
        with mock.patch(
            "public.ai_summaries.gemini.generate_text",
            side_effect=gemini.GeminiError("Gemini unavailable."),
        ):
            response = self.client.post(
                self.policy_summary_url(),
                {"delivery": "download", "email": ""},
            )

        self.assertEqual(response.status_code, 503)
        self.assertContains(response, "AI summary is temporarily unavailable", status_code=503)

    def test_staff_can_use_public_form(self):
        self.client.force_login(make_user("front_office"))
        self.assertEqual(self.client.get(reverse("public:request_appointment")).status_code, 200)
