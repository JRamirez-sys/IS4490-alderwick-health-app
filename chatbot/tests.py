import datetime
import json
from types import SimpleNamespace
from unittest import mock

from django.utils import timezone
from django.test import TestCase
from django.urls import reverse

from aiops.models import AIOperation
from clinic import gemini
from clinic.models import OfficeHours, PolicyDocument
from clinic.testing import make_office, make_patient, make_plan, make_provider, make_specialty, make_user

from . import engine
from .models import ChatContactRequest


class ChatbotDataMixin:
    @classmethod
    def setUpTestData(cls):
        cls.office = make_office(name="Sandy Clinic", slug="sandy", parking_notes="Free lot behind the building.")
        for weekday in range(5):
            OfficeHours.objects.create(office=cls.office, weekday=weekday,
                                       opens=datetime.time(8, 0), closes=datetime.time(17, 0))
        OfficeHours.objects.create(office=cls.office, weekday=5, opens=datetime.time(9, 0), closes=datetime.time(13, 0))
        cls.plan = make_plan(name="SilverPeak PPO", carrier="SilverPeak Health", code="silverpeak-ppo")
        cls.specialty = make_specialty(name="Pediatrics", slug="pediatrics")
        cls.provider = make_provider(office=cls.office, specialty=cls.specialty, plans=[cls.plan],
                                     languages="English, Spanish", offers_telehealth=True)


class EngineTests(ChatbotDataMixin, TestCase):
    def ask(self, text):
        return engine.respond(text)

    def test_office_hours_are_grouped_by_day(self):
        self.assertEqual(engine.format_hours(self.office), "Mon-Fri 8:00 AM-5:00 PM; Sat 9:00 AM-1:00 PM")

    def test_hours_for_named_office(self):
        reply = self.ask("What are the hours at your Sandy office?")
        self.assertEqual(reply.intent, "hours")
        self.assertIn("Mon-Fri 8:00 AM-5:00 PM", reply.text)
        self.assertIn("Free lot", reply.text)

    def test_general_hours(self):
        reply = self.ask("are you open on saturday")
        self.assertEqual(reply.intent, "hours")
        self.assertIn("Sandy Clinic", reply.text)

    def test_named_insurance_plan(self):
        reply = self.ask("Do you take SilverPeak PPO?")
        self.assertEqual(reply.intent, "insurance")
        self.assertIn("Yes, we accept SilverPeak PPO", reply.text)
        self.assertTrue(any("insurance=silverpeak-ppo" in link["url"] for link in reply.links))

    def test_general_insurance_lists_plans(self):
        reply = self.ask("what insurance do you accept")
        self.assertEqual(reply.intent, "insurance")
        self.assertIn("SilverPeak PPO", reply.text)

    def test_specialty_question(self):
        reply = self.ask("Do you have a pediatrician accepting new patients?")
        self.assertEqual(reply.intent, "providers")
        self.assertIn("Pediatrics", reply.text)

    def test_language_question(self):
        reply = self.ask("Do any doctors speak Spanish?")
        self.assertEqual(reply.intent, "providers")
        self.assertIn("speak Spanish", reply.text)

    def test_unlisted_requested_language_is_still_checked(self):
        for question in (
            "Do you have doctors who speak French?",
            "Do you have French-speaking doctors?",
        ):
            with self.subTest(question=question):
                reply = self.ask(question)
                self.assertEqual(reply.intent, "providers")
                self.assertIn("0 of our providers speak French", reply.text)

    def test_booking_links_to_request_form(self):
        reply = self.ask("How do I book an appointment?")
        self.assertEqual(reply.intent, "booking")
        self.assertIn(reverse("public:request_appointment"), [link["url"] for link in reply.links])

    def test_portal_help(self):
        self.assertEqual(self.ask("I forgot my portal password").intent, "portal")

    def test_cancel(self):
        self.assertEqual(self.ask("I need to cancel my appointment").intent, "cancel")

    def test_emergency_is_checked_first(self):
        reply = self.ask("I have chest pain, what are your hours?")
        self.assertEqual(reply.intent, "emergency")
        self.assertTrue(reply.urgent)
        self.assertIn("911", reply.text)

    def test_crisis_points_to_988(self):
        reply = self.ask("I want to kill myself")
        self.assertTrue(reply.urgent)
        self.assertIn("988", reply.text)

    def test_medical_questions_are_not_answered(self):
        reply = self.ask("Should I take ibuprofen for my rash?")
        self.assertEqual(reply.intent, "medical_advice")
        self.assertIn("can't give medical advice", reply.text)

    def test_ask_for_a_person_offers_contact_form(self):
        reply = self.ask("Can I talk to a real person?")
        self.assertEqual(reply.intent, "human")
        self.assertTrue(reply.offer_contact)

    def test_unknown_question_falls_back(self):
        reply = self.ask("qwerty zxcv")
        self.assertEqual(reply.intent, "fallback")
        self.assertTrue(reply.offer_contact)


class MessageEndpointTests(ChatbotDataMixin, TestCase):
    url = reverse("chatbot:message")

    def setUp(self):
        patcher = mock.patch("chatbot.engine.gemini.generate_text", return_value="")
        self.generate = patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, payload):
        return self.client.post(self.url, json.dumps(payload), content_type="application/json")

    def test_returns_reply_json(self):
        response = self.post({"message": "What insurance do you accept?"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["intent"], "insurance")
        self.assertIn("reply", data)
        self.assertIn("links", data)
        self.assertIn("sources", data)

    def test_provider_language_question_uses_public_rag_without_sending_raw_message(self):
        french_provider = make_provider(
            office=self.office,
            specialty=self.specialty,
            plans=[self.plan],
            with_user=False,
            first_name="Amelie",
            last_name="French",
            languages="English, French",
        )
        question = "Do you have doctors who speak French? Jane Doe has an autoimmune disease."
        with mock.patch(
            "chatbot.engine.gemini.generate_text",
            return_value="Yes. Amelie French is listed as speaking French.",
        ) as generate:
            response = self.post({"message": question})

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["reply"], "Yes. Amelie French is listed as speaking French.")
        prompt = generate.call_args.args[0]
        prompt_data = json.loads(prompt)
        self.assertEqual(prompt_data["visitor_request"]["requested_language"], "French")
        self.assertEqual(
            prompt_data["retrieved_website_information"]["matching_provider_count"],
            1,
        )
        self.assertEqual(
            prompt_data["retrieved_website_information"]["public_provider_listings"][0]["name"],
            french_provider.display_name,
        )
        self.assertNotIn("Jane Doe", prompt)
        self.assertNotIn("autoimmune disease", prompt)
        self.assertNotIn(question, prompt)
        self.assertEqual(
            generate.call_args.kwargs["operation"],
            AIOperation.Operation.PUBLIC_VISITOR_CHAT_RAG,
        )
        self.assertEqual(generate.call_args.kwargs["actor_role"], "public_visitor")
        self.assertEqual(generate.call_args.kwargs["max_output_tokens"], 200)

    def test_rag_retrieves_published_policy_content(self):
        PolicyDocument.objects.create(
            title="Appointment Cancellation Policy",
            slug="cancellation-no-show",
            category=PolicyDocument.Category.PATIENT_POLICY,
            summary="How to cancel or reschedule.",
            body="Please give at least 24 hours' notice to cancel or reschedule.",
            effective_date=datetime.date(2026, 1, 1),
        )
        with mock.patch(
            "chatbot.engine.gemini.generate_text",
            return_value="Please give at least 24 hours' notice.",
        ) as generate:
            response = self.post({"message": "How much notice do I need to cancel?"})

        self.assertEqual(response.status_code, 200)
        prompt = json.loads(generate.call_args.args[0])
        self.assertEqual(
            prompt["retrieved_website_information"]["published_policy_pages"][0]["title"],
            "Appointment Cancellation Policy",
        )
        self.assertIn(
            "24 hours' notice",
            prompt["retrieved_website_information"]["published_policy_pages"][0]["published_page_excerpt"],
        )

    def test_rag_does_not_retrieve_private_policy_content(self):
        PolicyDocument.objects.create(
            title="Internal Billing Draft",
            slug="insurance-billing",
            category=PolicyDocument.Category.BILLING,
            summary="Private draft.",
            body="Private billing instructions.",
            effective_date=datetime.date(2026, 1, 1),
            is_public=False,
        )
        with mock.patch(
            "chatbot.engine.gemini.generate_text",
            return_value="Call our billing office with questions.",
        ) as generate:
            response = self.post({"message": "How do I pay a bill?"})

        self.assertEqual(response.status_code, 200)
        prompt = json.loads(generate.call_args.args[0])
        self.assertNotIn("published_policy_pages", prompt["retrieved_website_information"])
        self.assertNotIn("Internal Billing Draft", generate.call_args.args[0])
        self.assertNotIn("Private billing instructions", generate.call_args.args[0])

    def test_gemini_failure_falls_back_to_public_website_answer(self):
        with mock.patch(
            "chatbot.engine.gemini.generate_text",
            side_effect=gemini.GeminiError("Gemini unavailable."),
        ):
            response = self.post({"message": "Do you have doctors who speak French?"})

        self.assertEqual(response.status_code, 200)
        self.assertIn("AI response is temporarily unavailable", response.json()["reply"])
        self.assertIn("0 of our providers speak French", response.json()["reply"])

    def test_medical_advice_question_is_not_sent_to_gemini(self):
        response = self.post({"message": "Should I take ibuprofen for my rash?"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["intent"], "medical_advice")
        self.generate.assert_not_called()

    def test_public_rag_questions_are_not_limited_by_prior_session_usage(self):
        session = self.client.session
        session["chatbot_public_gemini_request_times"] = [
            timezone.now().timestamp() for _ in range(5)
        ]
        session.save()

        response = self.post({"message": "Do you have doctors who speak French?"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.generate.call_count, 1)

    def test_patient_selected_translation_translates_chat_in_and_out_of_spanish(self):
        patient = make_patient(provider=self.provider, preferred_language="Spanish")
        self.client.force_login(patient.user)

        with mock.patch(
            "chatbot.views.gemini.translate_to_language",
            side_effect=["What are your hours?", "Tenemos horario de atención."],
        ) as translate:
            response = self.post({"message": "¿Cuál es su horario?", "translate_chat": True})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["reply"], "Tenemos horario de atención.")
        self.assertEqual(
            translate.call_args_list,
            [
                mock.call("¿Cuál es su horario?", "English", actor_role="patient"),
                mock.call(mock.ANY, "Spanish", actor_role="patient"),
            ],
        )

    def test_patient_chat_translation_requires_an_active_translation_selection(self):
        patient = make_patient(provider=self.provider, preferred_language="Spanish")
        self.client.force_login(patient.user)

        with mock.patch("chatbot.views.gemini.translate_to_language") as translate:
            response = self.post({"message": "What are your hours?"})

        self.assertEqual(response.status_code, 200)
        translate.assert_not_called()

    def test_specialty_definitions_use_grounded_search_and_show_trusted_sources(self):
        examples = (
            ("Dermatology", "dermatology", "https://www.aad.org/public/about-dermatology"),
            ("Internal Medicine", "internal-medicine", "https://www.acponline.org/about-acp/about-internal-medicine"),
        )
        for name, slug, source_url in examples:
            with self.subTest(specialty=name):
                specialty = make_specialty(name=name, slug=slug)
                make_provider(office=self.office, specialty=specialty, plans=[self.plan])
                generated = SimpleNamespace(
                    text=f"{name} is a medical specialty.",
                    candidates=[
                        SimpleNamespace(
                            grounding_metadata=SimpleNamespace(
                                grounding_chunks=[
                                    SimpleNamespace(
                                        web=SimpleNamespace(uri=source_url, title=f"{name} information")
                                    )
                                ]
                            )
                        )
                    ],
                )
                with mock.patch(
                    "chatbot.engine.gemini.generate_with_google_search",
                    return_value=generated,
                ) as search:
                    response = self.post({"message": f"What is {name.lower()}?"})

                self.assertEqual(response.status_code, 200)
                data = response.json()
                self.assertEqual(data["reply"], f"{name} is a medical specialty.")
                self.assertEqual(data["sources"][0]["url"], source_url)
                self.assertEqual(json.loads(search.call_args.args[0]), {"specialty": name})
                self.assertEqual(
                    search.call_args.kwargs["operation"],
                    AIOperation.Operation.PUBLIC_SPECIALTY_SEARCH,
                )
                self.assertEqual(search.call_args.kwargs["actor_role"], "public_visitor")

    def test_symptom_details_are_not_sent_to_public_web_search(self):
        specialty = make_specialty(name="Dermatology", slug="dermatology")
        make_provider(office=self.office, specialty=specialty, plans=[self.plan])
        with mock.patch("chatbot.engine.gemini.generate_with_google_search") as search:
            response = self.post({"message": "What is dermatology for my rash?"})

        self.assertEqual(response.status_code, 200)
        search.assert_not_called()

    def test_untrusted_grounding_sources_fall_back_to_directory_answer(self):
        specialty = make_specialty(name="Dermatology", slug="dermatology")
        make_provider(office=self.office, specialty=specialty, plans=[self.plan])
        generated = SimpleNamespace(
            text="Unverified description.",
            candidates=[
                SimpleNamespace(
                    grounding_metadata=SimpleNamespace(
                        grounding_chunks=[
                            SimpleNamespace(
                                web=SimpleNamespace(
                                    uri="https://health-info.example/dermatology",
                                    title="Unverified source",
                                )
                            )
                        ]
                    )
                )
            ],
        )
        with mock.patch(
            "chatbot.engine.gemini.generate_with_google_search",
            return_value=generated,
        ):
            response = self.post({"message": "What is dermatology?"})

        self.assertEqual(response.status_code, 200)
        self.assertIn("couldn't retrieve a verified web explanation", response.json()["reply"])
        self.assertEqual(response.json()["sources"], [])

    def test_gemini_search_failure_keeps_directory_answer(self):
        specialty = make_specialty(name="Dermatology", slug="dermatology")
        make_provider(office=self.office, specialty=specialty, plans=[self.plan])
        with mock.patch(
            "chatbot.engine.gemini.generate_with_google_search",
            side_effect=gemini.GeminiError("Gemini unavailable."),
        ):
            response = self.post({"message": "What is dermatology?"})

        self.assertEqual(response.status_code, 200)
        self.assertIn("couldn't retrieve a verified web explanation", response.json()["reply"])

    def test_short_term_web_search_limit_falls_back_without_calling_gemini(self):
        specialty = make_specialty(name="Dermatology", slug="dermatology")
        make_provider(office=self.office, specialty=specialty, plans=[self.plan])
        session = self.client.session
        session["chatbot_specialty_search_times"] = [
            timezone.now().timestamp() for _ in range(5)
        ]
        session.save()
        with mock.patch("chatbot.engine.gemini.generate_with_google_search") as search:
            response = self.post({"message": "What is dermatology?"})

        self.assertEqual(response.status_code, 200)
        self.assertIn("short-term web search limit", response.json()["reply"])
        search.assert_not_called()

    def test_empty_message_rejected(self):
        self.assertEqual(self.post({"message": "  "}).status_code, 400)

    def test_bad_json_rejected(self):
        response = self.client.post(self.url, "not json", content_type="application/json")
        self.assertEqual(response.status_code, 400)

    def test_get_not_allowed(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_csrf_is_enforced(self):
        client = self.client_class(enforce_csrf_checks=True)
        response = client.post(self.url, json.dumps({"message": "hi"}), content_type="application/json")
        self.assertEqual(response.status_code, 403)


class ContactEndpointTests(ChatbotDataMixin, TestCase):
    url = reverse("chatbot:contact")

    def test_creates_request_with_last_topic(self):
        with mock.patch("chatbot.engine.gemini.generate_text", return_value=""):
            self.client.post(reverse("chatbot:message"), json.dumps({"message": "billing question"}),
                             content_type="application/json")
        response = self.client.post(self.url, {"name": "Rae Visitor", "phone": "(801) 555-0123",
                                               "message": "Can someone call me about a bill?"})
        self.assertEqual(response.status_code, 200)
        item = ChatContactRequest.objects.get()
        self.assertTrue(item.reference.startswith("WC-"))
        self.assertEqual(item.topic, "Billing and payments")
        self.assertEqual(item.status, ChatContactRequest.Status.OPEN)
        self.assertIn(item.reference, response.json()["reply"])

    def test_requires_email_or_phone(self):
        response = self.client.post(self.url, {"name": "Rae", "message": "Hello"})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(ChatContactRequest.objects.exists())

    def test_honeypot_is_silently_dropped(self):
        response = self.client.post(self.url, {"name": "Bot", "email": "bot@example.com", "message": "spam",
                                               "website": "http://spam.example"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(ChatContactRequest.objects.exists())

    def test_limited_per_session(self):
        data = {"name": "Rae", "email": "rae@example.com", "message": "Question"}
        for _ in range(3):
            self.assertEqual(self.client.post(self.url, data).status_code, 200)
        self.assertEqual(self.client.post(self.url, data).status_code, 429)
        self.assertEqual(ChatContactRequest.objects.count(), 3)


class HomepageWidgetTests(TestCase):
    def test_widget_is_on_homepage(self):
        response = self.client.get(reverse("public:home"))
        self.assertContains(response, 'id="chatbot"')
        self.assertContains(response, "chatbot/chatbot.js")
        self.assertContains(response, "not your full message")

    def test_widget_is_not_on_other_pages(self):
        response = self.client.get(reverse("public:insurance"))
        self.assertNotContains(response, 'id="chatbot"')


class PublicProviderConciergeTests(ChatbotDataMixin, TestCase):
    url = reverse("chatbot:provider_concierge")

    def _filters(self, **overrides):
        filters = {
            "specialty": self.specialty.slug,
            "office": "",
            "insurance": "",
            "language": "",
            "telehealth": "",
            "accepting_new_patients": "",
        }
        filters.update(overrides)
        return filters

    def _run_local_tool(self, _tool_name, tool, **_kwargs):
        return tool()

    def test_homepage_links_to_guided_provider_concierge(self):
        homepage = self.client.get(reverse("public:home"))
        self.assertContains(homepage, reverse("chatbot:provider_concierge"))
        self.assertContains(homepage, 'class="btn"')
        self.assertContains(homepage, "Try the AI provider concierge")
        self.assertContains(homepage, "Gemini summarizes matching public provider listings")
        self.assertContains(homepage, "does not provide medical advice or book appointments")
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "AI provider concierge")
        self.assertNotContains(response, 'name="message"')
        self.assertContains(response, "Please do not enter health details")

    def test_gemini_summarizes_only_selected_filters_and_public_provider_listings(self):
        payload = self._filters(message="Patient Jane Doe has these symptoms.")
        with (
            mock.patch(
                "chatbot.concierge.gemini.run_tool_call",
                side_effect=self._run_local_tool,
            ),
            mock.patch(
                "chatbot.concierge.gemini.generate_text",
                return_value='{"summary":"A pediatrics provider is listed at the clinic."}',
            ) as generate,
        ):
            response = self.client.post(self.url, payload)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "A pediatrics provider is listed at the clinic.")
        self.assertContains(response, self.provider.display_name)
        self.assertContains(response, "Continue to request form")
        prompt = generate.call_args.args[0]
        self.assertNotIn("Jane Doe", prompt)
        self.assertNotIn("symptoms", prompt)
        self.assertEqual(
            generate.call_args.kwargs["operation"],
            "public_provider_concierge",
        )
        self.assertEqual(generate.call_args.kwargs["actor_role"], "public_visitor")
        request_form = self.client.get(
            reverse("public:request_appointment"),
            {"provider": self.provider.slug},
        )
        self.assertEqual(
            request_form.context["form"]["preferred_provider"].value(),
            self.provider.pk,
        )

    def test_invalid_filters_are_rejected_without_search_or_gemini(self):
        with (
            mock.patch("chatbot.concierge.gemini.run_tool_call") as search,
            mock.patch("chatbot.concierge.gemini.generate_text") as generate,
        ):
            response = self.client.post(self.url, self._filters(specialty="not-a-public-specialty"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Select a valid choice")
        search.assert_not_called()
        generate.assert_not_called()

    def test_no_matching_provider_skips_gemini(self):
        with (
            mock.patch(
                "chatbot.concierge.gemini.run_tool_call",
                side_effect=self._run_local_tool,
            ),
            mock.patch("chatbot.concierge.gemini.generate_text") as generate,
        ):
            response = self.client.post(self.url, self._filters(telehealth="no"))

        self.assertContains(response, "No matches found")
        generate.assert_not_called()

    def test_gemini_failure_keeps_directory_results_and_surfaces_message(self):
        with (
            mock.patch(
                "chatbot.concierge.gemini.run_tool_call",
                side_effect=self._run_local_tool,
            ),
            mock.patch(
                "chatbot.concierge.gemini.generate_text",
                side_effect=gemini.GeminiError("Gemini unavailable."),
            ),
        ):
            response = self.client.post(self.url, self._filters())

        self.assertContains(response, "The AI summary is temporarily unavailable")
        self.assertContains(response, self.provider.display_name)

    def test_session_limit_prevents_excess_gemini_requests(self):
        session = self.client.session
        session["provider_concierge_request_times"] = [
            timezone.now().timestamp() for _ in range(5)
        ]
        session.save()
        with (
            mock.patch("chatbot.concierge.gemini.run_tool_call") as search,
            mock.patch("chatbot.concierge.gemini.generate_text") as generate,
        ):
            response = self.client.post(self.url, self._filters())

        self.assertContains(response, "reached the short-term search limit")
        search.assert_not_called()
        generate.assert_not_called()


class StaffQueueTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = make_user("front_office")
        cls.item = ChatContactRequest.objects.create(name="Rae Visitor", email="rae@example.com", message="Question")

    def test_front_office_can_view_and_close(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("chatbot_staff:chat_requests"))
        self.assertContains(response, "Rae Visitor")
        detail = reverse("chatbot_staff:chat_request_detail", args=[self.item.pk])
        self.assertContains(self.client.get(detail), "Question")
        self.client.post(detail, {"action": "close", "staff_notes": "Called back."})
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, ChatContactRequest.Status.CLOSED)
        self.assertEqual(self.item.handled_by, self.staff)
        self.assertEqual(self.item.staff_notes, "Called back.")

    def test_other_roles_are_denied(self):
        for role in ("patient", "doctor", "ai_engineer"):
            with self.subTest(role=role):
                self.client.force_login(make_user(role))
                self.assertEqual(self.client.get(reverse("chatbot_staff:chat_requests")).status_code, 403)

    def test_anonymous_redirected_to_login(self):
        response = self.client.get(reverse("chatbot_staff:chat_requests"))
        self.assertEqual(response.status_code, 302)
