import os
import datetime
from types import SimpleNamespace
from unittest import mock

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from langsmith.utils import LangSmithError

from aiops.models import AIConfiguration, AIOperation, AIMonthlyReport
from aiops.observability import get_langsmith_observability_data
from aiops.reporting import (
    _langsmith_report_rows,
    get_ai_tool_report_rows,
    get_monthly_ai_usage_data,
)
from aiops.views import AI_AGENT_CATALOG
from audit.models import AuditLog
from clinic import gemini
from clinic.testing import make_user
from public.models import PublicAISummaryCache, PublicAISummaryCacheEvent


class AIOperationsTests(TestCase):
    def test_ai_engineer_sees_dashboard(self):
        self.client.force_login(make_user("ai_engineer"))
        response = self.client.get(reverse("aiops:index"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Recent AI activity")

    def test_dashboard_shows_operation_metadata_without_content(self):
        AIOperation.objects.create(
            operation=AIOperation.Operation.MESSAGE_TRANSLATION,
            status=AIOperation.Status.SUCCEEDED,
            model="gemini-test",
            actor_role="doctor",
            target_language="English",
            input_count=1,
            duration_ms=123,
        )
        self.client.force_login(make_user("ai_engineer"))

        response = self.client.get(reverse("aiops:index"))

        self.assertContains(response, "Message translation")
        self.assertContains(response, "gemini-test")
        self.assertContains(response, "doctor")
        self.assertContains(response, "English")
        self.assertContains(response, "123 ms")
        self.assertNotContains(response, "Prompt text")

    def test_dashboard_shows_failure_metadata(self):
        AIOperation.objects.create(
            operation=AIOperation.Operation.PORTAL_PAGE_TRANSLATION,
            status=AIOperation.Status.FAILED,
            model="gemini-test",
            actor_role="patient",
            target_language="Spanish",
            input_count=12,
            duration_ms=45,
            error_type="GeminiError",
        )
        self.client.force_login(make_user("ai_engineer"))

        response = self.client.get(reverse("aiops:index"))

        self.assertContains(response, "Failed model calls")
        self.assertContains(response, "Portal page translation")
        self.assertContains(response, "GeminiError")

    def test_dashboard_catalog_describes_agents_and_tool_access(self):
        self.client.force_login(make_user("ai_engineer"))

        response = self.client.get(reverse("aiops:index"))

        self.assertContains(response, "AI agent inventory")
        self.assertContains(response, "Employee assistant")
        self.assertContains(response, "Published policy retrieval")
        self.assertContains(response, "Daily operations brief")
        self.assertContains(response, "Public website assistant")
        self.assertContains(response, "Medicine lookup")
        self.assertContains(response, "Google Search grounding")
        self.assertContains(response, "Public website search")
        self.assertContains(response, "Authorized patient allergy match")
        self.assertContains(response, "Patient record lookup")
        self.assertContains(response, "Authorized patient SQL lookup")
        self.assertContains(response, "Translation assistant")
        self.assertContains(response, "portal page text may include patient-specific content")

    def test_dashboard_analytics_are_grouped_by_agent_for_last_30_days(self):
        recent_operations = [
            {
                "operation": AIOperation.Operation.MEDICINE_LOOKUP,
                "status": AIOperation.Status.SUCCEEDED,
                "duration_ms": 100,
            },
            {
                "operation": AIOperation.Operation.MEDICINE_LOOKUP,
                "status": AIOperation.Status.FAILED,
                "duration_ms": 300,
            },
            {
                "operation": AIOperation.Operation.STAFF_POLICY_ASSISTANT,
                "status": AIOperation.Status.SUCCEEDED,
                "duration_ms": 200,
            },
            {
                "operation": AIOperation.Operation.TEXT_GENERATION,
                "status": AIOperation.Status.SUCCEEDED,
                "duration_ms": 100,
            },
        ]
        for values in recent_operations:
            AIOperation.objects.create(model="gemini-test", actor_role="doctor", **values)
        old_operation = AIOperation.objects.create(
            operation=AIOperation.Operation.MEDICINE_LOOKUP,
            status=AIOperation.Status.SUCCEEDED,
            model="gemini-test",
            actor_role="doctor",
            duration_ms=150,
        )
        AIOperation.objects.filter(pk=old_operation.pk).update(
            created_at=timezone.now() - datetime.timedelta(days=31)
        )
        self.client.force_login(make_user("ai_engineer"))

        response = self.client.get(reverse("aiops:index"))

        analytics = response.context["agent_analytics"]
        agents = {agent["slug"]: agent for agent in analytics["agents"]}
        self.assertEqual(analytics["calls"], 4)
        self.assertEqual(analytics["failures"], 1)
        self.assertEqual(analytics["success_rate"], 75.0)
        self.assertEqual(analytics["average_duration_ms"], 175)
        self.assertEqual(agents["medicine-lookup"]["calls"], 2)
        self.assertEqual(agents["medicine-lookup"]["failures"], 1)
        self.assertEqual(agents["medicine-lookup"]["success_rate"], 50.0)
        self.assertEqual(agents["medicine-lookup"]["average_duration_ms"], 200)
        self.assertEqual(agents["staff-policy-assistant"]["calls"], 1)
        self.assertEqual(agents["other-ai-operations"]["calls"], 1)
        self.assertEqual(agents["other-ai-operations"]["operation_labels"], "Text generation")

    def test_patient_lookup_usage_is_visible_to_the_ai_engineer(self):
        AIOperation.objects.create(
            operation=AIOperation.Operation.PATIENT_RECORD_LOOKUP,
            status=AIOperation.Status.SUCCEEDED,
            model="local-sql",
            actor_role="front_office",
            duration_ms=8,
        )
        self.client.force_login(make_user("ai_engineer"))

        response = self.client.get(reverse("aiops:index"))

        agents = {agent["slug"]: agent for agent in response.context["agent_analytics"]["agents"]}
        self.assertEqual(agents["patient-record-lookup"]["calls"], 1)
        self.assertEqual(agents["patient-record-lookup"]["failures"], 0)
        self.assertContains(response, "Patient record lookup")
        self.assertContains(response, "local-sql")

    def test_public_summary_calls_are_grouped_and_visible_on_the_dashboard(self):
        AIOperation.objects.create(
            operation=AIOperation.Operation.PUBLIC_POLICY_SUMMARY,
            status=AIOperation.Status.SUCCEEDED,
            model="gemini-test",
            actor_role="public_visitor",
            duration_ms=120,
        )
        AIOperation.objects.create(
            operation=AIOperation.Operation.PUBLIC_APPOINTMENT_SUMMARY,
            status=AIOperation.Status.FAILED,
            model="gemini-test",
            actor_role="public_visitor",
            duration_ms=80,
            error_type="GeminiError",
        )
        AIOperation.objects.create(
            operation=AIOperation.Operation.PUBLIC_INSURANCE_SUMMARY,
            status=AIOperation.Status.SUCCEEDED,
            model="gemini-test",
            actor_role="public_visitor",
            duration_ms=95,
        )
        self.client.force_login(make_user("ai_engineer"))

        response = self.client.get(reverse("aiops:index"))

        agents = {agent["slug"]: agent for agent in response.context["agent_analytics"]["agents"]}
        summary_agent = agents["public-summaries"]
        self.assertEqual(summary_agent["calls"], 3)
        self.assertEqual(summary_agent["failures"], 1)
        self.assertEqual(summary_agent["success_rate"], 66.7)
        self.assertContains(response, "Public document summaries")
        self.assertContains(response, "Public policy summary")
        self.assertContains(response, "Public appointment summary")
        self.assertContains(response, "Public insurance summary")
        self.assertContains(response, "public_visitor")

    def test_public_visitor_chat_rag_usage_is_grouped_on_the_dashboard(self):
        AIOperation.objects.create(
            operation=AIOperation.Operation.PUBLIC_VISITOR_CHAT_RAG,
            status=AIOperation.Status.SUCCEEDED,
            model="gemini-test",
            actor_role="public_visitor",
            duration_ms=110,
        )
        self.client.force_login(make_user("ai_engineer"))

        response = self.client.get(reverse("aiops:index"))

        agents = {agent["slug"]: agent for agent in response.context["agent_analytics"]["agents"]}
        rag_agent = agents["public-visitor-chat-rag"]
        self.assertEqual(rag_agent["calls"], 1)
        self.assertEqual(rag_agent["failures"], 0)
        self.assertContains(response, "Public visitor chatbot RAG")
        self.assertContains(response, "public_visitor")

    def test_dashboard_shows_only_aggregate_allergy_tool_analytics(self):
        engineer = make_user("ai_engineer")
        doctor = make_user("doctor")
        for matches_found in (True, True, False):
            AuditLog.objects.create(
                user=doctor,
                username=doctor.username,
                role=doctor.role,
                action=AuditLog.Action.SEARCH_ALLERGY_RECORDS,
                details={"matches_found": matches_found},
            )
        old_event = AuditLog.objects.create(
            user=doctor,
            username=doctor.username,
            role=doctor.role,
            action=AuditLog.Action.SEARCH_ALLERGY_RECORDS,
            details={"matches_found": True},
        )
        AuditLog.objects.filter(pk=old_event.pk).update(
            timestamp=timezone.now() - datetime.timedelta(days=31)
        )
        self.client.force_login(engineer)

        response = self.client.get(reverse("aiops:index"))

        analytics = response.context["agent_analytics"]["allergy_tool_analytics"]
        self.assertEqual(analytics["checks"], 3)
        self.assertEqual(analytics["checks_with_matches"], 2)
        self.assertEqual(analytics["match_rate"], 66.7)
        self.assertContains(response, "Clinician allergy-check usage")
        self.assertContains(response, "Checks with matches")
        self.assertNotContains(response, "Metformin")
        self.assertNotContains(response, "Test Patient")

    @mock.patch.dict(os.environ, {"GEMINI_APPROVED_MODELS": ""}, clear=False)
    def test_engineer_saves_draft_then_publishes_settings(self):
        engineer = make_user("ai_engineer")
        self.client.force_login(engineer)
        settings_data = {
            "translation_enabled": "",
            "selected_model": gemini.model_name(),
            "target_languages": ["Spanish", "Vietnamese"],
            "supplemental_instruction": "Prefer plain-language wording.",
        }

        draft_response = self.client.post(reverse("aiops:save_settings_draft"), settings_data)

        self.assertRedirects(draft_response, reverse("aiops:index"))
        configuration = AIConfiguration.objects.get(pk=1)
        self.assertTrue(configuration.translation_enabled)
        self.assertTrue(configuration.has_draft)
        self.assertFalse(AuditLog.objects.filter(action=AuditLog.Action.PUBLISH_AI_SETTINGS).exists())
        self.assertTrue(AuditLog.objects.filter(action=AuditLog.Action.UPDATE_AI_SETTINGS, user=engineer).exists())

        publish_response = self.client.post(reverse("aiops:publish_settings"))

        self.assertRedirects(publish_response, reverse("aiops:index"))
        configuration.refresh_from_db()
        self.assertFalse(configuration.translation_enabled)
        self.assertEqual(configuration.selected_model, gemini.model_name())
        self.assertEqual(configuration.target_languages, ["Spanish", "Vietnamese"])
        self.assertEqual(configuration.supplemental_instruction, "Prefer plain-language wording.")
        self.assertFalse(configuration.has_draft)
        self.assertTrue(AuditLog.objects.filter(action=AuditLog.Action.PUBLISH_AI_SETTINGS, user=engineer).exists())

    @mock.patch.dict(os.environ, {"GEMINI_APPROVED_MODELS": ""}, clear=False)
    def test_unapproved_model_cannot_be_saved(self):
        self.client.force_login(make_user("ai_engineer"))

        response = self.client.post(
            reverse("aiops:save_settings_draft"),
            {
                "translation_enabled": "on",
                "selected_model": "unapproved-model",
                "target_languages": ["English"],
                "supplemental_instruction": "",
            },
            follow=True,
        )

        self.assertContains(response, "not saved")
        self.assertFalse(AIConfiguration.objects.filter(pk=1, draft_updated_at__isnull=False).exists())

    def test_translation_settings_are_only_drafts_until_published(self):
        configuration = AIConfiguration.objects.create(
            translation_enabled=True,
            selected_model=gemini.model_name(),
            target_languages=["Spanish"],
            supplemental_instruction="Use simple wording.",
        )
        self.client.force_login(make_user("ai_engineer"))
        draft_data = {
            "translation_enabled": "on",
            "selected_model": gemini.model_name(),
            "target_languages": ["Spanish"],
            "supplemental_instruction": "Use formal wording.",
        }

        self.client.post(reverse("aiops:save_settings_draft"), draft_data)

        configuration.refresh_from_db()
        self.assertEqual(configuration.supplemental_instruction, "Use simple wording.")
        self.assertEqual(configuration.draft_supplemental_instruction, "Use formal wording.")

    def test_only_ai_engineers_can_manage_settings(self):
        self.client.force_login(make_user("doctor"))

        response = self.client.post(reverse("aiops:save_settings_draft"), {})

        self.assertEqual(response.status_code, 403)

    def test_other_roles_are_denied(self):
        for role in ("patient", "front_office", "doctor"):
            with self.subTest(role=role):
                self.client.force_login(make_user(role))
                self.assertEqual(self.client.get(reverse("aiops:index")).status_code, 403)

    def test_anonymous_redirected_to_login(self):
        response = self.client.get(reverse("aiops:index"))
        self.assertRedirects(response, f"{reverse('accounts:login')}?next={reverse('aiops:index')}")


class LangSmithObservabilityTests(TestCase):
    def setUp(self):
        self.start = timezone.make_aware(datetime.datetime(2025, 1, 1))
        self.end = timezone.make_aware(datetime.datetime(2025, 2, 1))

    def _run(self, **overrides):
        values = {
            "id": "run-123",
            "trace_id": "trace-123",
            "run_type": "chain",
            "error": None,
            "start_time": self.start + datetime.timedelta(hours=1),
            "end_time": self.start + datetime.timedelta(hours=1, seconds=125),
            "outputs": {},
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
            "total_cost": None,
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    def test_queries_root_runs_and_spans_and_aggregates_safe_metrics(self):
        root = self._run()
        llm_span = self._run(
            id="llm-run",
            run_type="llm",
            start_time=self.start + datetime.timedelta(hours=1),
            end_time=self.start + datetime.timedelta(hours=1, seconds=1),
            outputs={
                "prompt_token_count": 120,
                "candidates_token_count": 30,
                "total_token_count": 150,
            },
            total_cost=0.0012,
        )
        failed_span = self._run(
            id="tool-run",
            run_type="tool",
            error="tool failed",
        )

        class FakeLangSmithClient:
            def __init__(self):
                self.queries = []

            def list_runs(self, **kwargs):
                self.queries.append(kwargs)
                return [root] if kwargs["is_root"] else [llm_span, failed_span]

            def get_run_url(self, *, run, project_name):
                return f"https://smith.langchain.com/r/{run.id}"

        client = FakeLangSmithClient()
        with mock.patch("aiops.observability.gemini.langsmith_api_key", return_value="test-key"):
            with mock.patch(
                "aiops.observability.gemini.langsmith_project_name",
                return_value="alderwick-health",
            ):
                with mock.patch(
                    "aiops.observability.gemini._get_langsmith_client",
                    return_value=client,
                ):
                    result = get_langsmith_observability_data(self.start, self.end)

        self.assertEqual(result["status"], "connected")
        self.assertEqual(result["root_run_count"], 1)
        self.assertEqual(result["trace_count"], 1)
        self.assertEqual(result["span_count"], 2)
        self.assertEqual(result["failed_root_runs"], 0)
        self.assertEqual(result["failed_spans"], 1)
        self.assertEqual(result["average_root_duration_ms"], 125000)
        self.assertEqual(result["prompt_tokens"], 120)
        self.assertEqual(result["completion_tokens"], 30)
        self.assertEqual(result["total_tokens"], 150)
        self.assertEqual(result["total_cost"], 0.0012)
        self.assertEqual(result["recent_traces"][0]["url"], "https://smith.langchain.com/r/run-123")
        self.assertEqual(len(client.queries), 2)
        self.assertTrue(all(query["limit"] == 5001 for query in client.queries))
        self.assertTrue(all("inputs" not in query["select"] for query in client.queries))
        self.assertIn("lt(start_time", client.queries[0]["filter"])

    def test_missing_key_and_api_failure_are_reported_without_crashing(self):
        with mock.patch("aiops.observability.gemini.langsmith_api_key", return_value=""):
            unconfigured = get_langsmith_observability_data(self.start, self.end)
        self.assertEqual(unconfigured["status"], "not_configured")

        client = mock.Mock()
        client.list_runs.side_effect = LangSmithError("service unavailable")
        with mock.patch("aiops.observability.gemini.langsmith_api_key", return_value="test-key"):
            with mock.patch(
                "aiops.observability.gemini._get_langsmith_client",
                return_value=client,
            ):
                unavailable = get_langsmith_observability_data(self.start, self.end)
        self.assertEqual(unavailable["status"], "unavailable")
        self.assertIn("LangSmithError", unavailable["message"])

    def test_pdf_observability_rows_include_runs_spans_and_unavailable_state(self):
        connected_rows = _langsmith_report_rows(
            {
                "status": "connected",
                "project_name": "alderwick-health",
                "root_run_count": 3,
                "trace_count": 3,
                "span_count": 8,
                "failed_root_runs": 1,
                "failed_spans": 2,
                "average_root_duration_ms": 200,
                "prompt_tokens": 100,
                "completion_tokens": 50,
                "total_tokens": 150,
                "total_cost": 0.001,
                "truncated": False,
            }
        )
        self.assertIn(["Root runs / traces", "3 / 3"], connected_rows)
        self.assertIn(["Child spans", "8"], connected_rows)
        self.assertIn(["LangSmith-reported cost", "$0.001000"], connected_rows)

        unavailable_rows = _langsmith_report_rows(
            {
                "status": "not_configured",
                "project_name": "alderwick-health",
                "message": "LangSmith is not configured.",
            }
        )
        self.assertIn(["Connection status", "Not configured"], unavailable_rows)
        self.assertIn(["Availability", "LangSmith is not configured."], unavailable_rows)


class MonthlyAIUsageReportTests(TestCase):
    def setUp(self):
        self.engineer = make_user("ai_engineer")
        self.client.force_login(self.engineer)

    def _create_operation(self, *, year, month, day, status, model, operation, duration_ms, actor_role="doctor"):
        record = AIOperation.objects.create(
            operation=operation,
            status=status,
            model=model,
            actor_role=actor_role,
            duration_ms=duration_ms,
        )
        created_at = timezone.make_aware(datetime.datetime(year, month, day, 12))
        AIOperation.objects.filter(pk=record.pk).update(created_at=created_at)
        return record

    def test_selected_month_report_summarizes_only_that_month_and_downloads_pdf(self):
        self._create_operation(
            year=2025,
            month=1,
            day=5,
            status=AIOperation.Status.SUCCEEDED,
            model="gemini-test",
            operation=AIOperation.Operation.MESSAGE_TRANSLATION,
            duration_ms=100,
        )
        self._create_operation(
            year=2025,
            month=1,
            day=20,
            status=AIOperation.Status.FAILED,
            model="gemini-test",
            operation=AIOperation.Operation.MESSAGE_TRANSLATION,
            duration_ms=300,
        )
        self._create_operation(
            year=2025,
            month=2,
            day=2,
            status=AIOperation.Status.SUCCEEDED,
            model="gemini-other",
            operation=AIOperation.Operation.MEDICINE_LOOKUP,
            duration_ms=200,
        )

        report_data = get_monthly_ai_usage_data(datetime.date(2025, 1, 1))
        self.assertEqual(report_data["summary"]["calls"], 2)
        self.assertEqual(report_data["summary"]["failures"], 1)
        self.assertEqual(report_data["summary"]["average_duration_ms"], 200)
        self.assertEqual(report_data["operation_rows"][1][1:3], ["2", "1"])
        self.assertEqual(
            report_data["model_rows"][1],
            ["gemini-test", "2", "1", "2025-01-05"],
        )
        self.assertTrue(report_data["gemini_sdk_version"])

        response = self.client.post(
            reverse("aiops:monthly_usage_report"),
            {"month": "2025-01"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn('filename="ai-usage-2025-01.pdf"', response["Content-Disposition"])
        self.assertTrue(response.content.startswith(b"%PDF-"))
        self.assertIn(b"Monthly AI usage report - January 2025", response.content)
        self.assertEqual(response["Cache-Control"], "private, no-store")
        saved_report = AIMonthlyReport.objects.get(report_month=datetime.date(2025, 1, 1))
        self.assertEqual(saved_report.generated_by, self.engineer)
        self.assertFalse(saved_report.generated_automatically)

    def test_monthly_report_includes_visitor_summary_operation_rows(self):
        self._create_operation(
            year=2025,
            month=1,
            day=12,
            status=AIOperation.Status.SUCCEEDED,
            model="gemini-test",
            operation=AIOperation.Operation.PUBLIC_POLICY_SUMMARY,
            duration_ms=120,
            actor_role="public_visitor",
        )
        self._create_operation(
            year=2025,
            month=1,
            day=19,
            status=AIOperation.Status.FAILED,
            model="gemini-test",
            operation=AIOperation.Operation.PUBLIC_APPOINTMENT_SUMMARY,
            duration_ms=80,
            actor_role="public_visitor",
        )
        self._create_operation(
            year=2025,
            month=1,
            day=24,
            status=AIOperation.Status.SUCCEEDED,
            model="gemini-test",
            operation=AIOperation.Operation.PUBLIC_VISITOR_CHAT_RAG,
            duration_ms=110,
            actor_role="public_visitor",
        )
        self._create_operation(
            year=2025,
            month=1,
            day=24,
            status=AIOperation.Status.SUCCEEDED,
            model="gemini-test",
            operation=AIOperation.Operation.PUBLIC_INSURANCE_SUMMARY,
            duration_ms=90,
            actor_role="public_visitor",
        )

        response = self.client.post(
            reverse("aiops:monthly_usage_report"),
            {"month": "2025-01"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        report = AIMonthlyReport.objects.get(report_month=datetime.date(2025, 1, 1))
        operation_rows = {row[0]: row[1:] for row in report.report_data["operation_rows"][1:]}
        self.assertEqual(
            operation_rows["Public policy summary"],
            ["1", "0", "100.0%", "120 ms"],
        )
        self.assertEqual(
            operation_rows["Public appointment summary"],
            ["1", "1", "0.0%", "80 ms"],
        )
        self.assertEqual(
            operation_rows["Public visitor chatbot RAG"],
            ["1", "0", "100.0%", "110 ms"],
        )
        self.assertEqual(
            operation_rows["Public insurance summary"],
            ["1", "0", "100.0%", "90 ms"],
        )

    def test_monthly_pdf_saves_langsmith_observability_snapshot(self):
        langsmith_snapshot = {
            "status": "connected",
            "message": "Live metadata from the configured LangSmith project.",
            "project_name": "alderwick-health",
            "root_run_count": 2,
            "trace_count": 2,
            "span_count": 5,
            "failed_root_runs": 1,
            "failed_spans": 1,
            "average_root_duration_ms": 250,
            "prompt_tokens": 400,
            "completion_tokens": 100,
            "total_tokens": 500,
            "total_cost": 0.0025,
            "truncated": False,
            "recent_traces": [
                {
                    "trace_id": "trace-456",
                    "run_type": "chain",
                    "status": "failed",
                    "span_count": 3,
                    "start_time": "2025-01-15T12:00:00-07:00",
                    "duration_ms": 250,
                    "url": "https://smith.langchain.com/r/trace-456",
                }
            ],
        }
        with mock.patch(
            "aiops.reporting.get_langsmith_observability_data",
            return_value=langsmith_snapshot,
        ):
            response = self.client.post(
                reverse("aiops:monthly_usage_report"),
                {"month": "2025-01"},
            )

        report = AIMonthlyReport.objects.get(report_month=datetime.date(2025, 1, 1))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            report.report_data["langsmith_observability"]["root_run_count"],
            2,
        )
        self.assertEqual(
            report.report_data["langsmith_observability"]["recent_traces"][0]["trace_id"],
            "trace-456",
        )
        self.assertTrue(response.content.startswith(b"%PDF-"))

    def test_monthly_pdf_saves_public_summary_cache_metrics_for_selected_month(self):
        events = (
            (PublicAISummaryCache.SummaryType.POLICY, PublicAISummaryCacheEvent.EventType.HIT, 3, 2025, 1, 10),
            (PublicAISummaryCache.SummaryType.POLICY, PublicAISummaryCacheEvent.EventType.MISS, 2, 2025, 1, 15),
            (
                PublicAISummaryCache.SummaryType.INSURANCE,
                PublicAISummaryCacheEvent.EventType.INVALIDATED,
                1,
                2025,
                1,
                20,
            ),
            (PublicAISummaryCache.SummaryType.POLICY, PublicAISummaryCacheEvent.EventType.HIT, 99, 2025, 2, 2),
        )
        for summary_type, event_type, amount, year, month, day in events:
            event = PublicAISummaryCacheEvent.objects.create(
                summary_type=summary_type,
                event_type=event_type,
                amount=amount,
            )
            event_time = timezone.make_aware(datetime.datetime(year, month, day, 12))
            PublicAISummaryCacheEvent.objects.filter(pk=event.pk).update(created_at=event_time)

        response = self.client.post(
            reverse("aiops:monthly_usage_report"),
            {"month": "2025-01"},
        )

        report = AIMonthlyReport.objects.get(report_month=datetime.date(2025, 1, 1))
        metrics = report.report_data["public_summary_cache"]
        self.assertEqual(response.status_code, 200)
        self.assertEqual(metrics["hits"], 3)
        self.assertEqual(metrics["misses"], 2)
        self.assertEqual(metrics["requests"], 5)
        self.assertEqual(metrics["invalidations"], 1)
        self.assertEqual(metrics["hit_rate"], 60.0)

    def test_dashboard_offers_monthly_pdf_download(self):
        response = self.client.get(reverse("aiops:index"))

        self.assertContains(response, "Monthly AI usage report")
        self.assertContains(response, "Generate and download PDF")
        self.assertContains(response, 'type="month"')
        self.assertContains(response, "Front office, Doctor")
        self.assertContains(response, "Public provider concierge")
        self.assertContains(response, "Public specialty explainer")
        self.assertContains(response, "Trusted-source citation filter")
        self.assertContains(response, "Public document summaries")
        self.assertContains(response, "Public insurance acceptance matrix")
        self.assertContains(response, "Public visitor chatbot RAG")
        self.assertContains(response, "Usage guardrails")
        self.assertContains(response, "Appointment field allowlist")
        self.assertContains(response, "LangSmith trace analytics")

    def test_dashboard_shows_langsmith_root_runs_spans_and_trace_link(self):
        langsmith_data = {
            "status": "connected",
            "message": "Live metadata from the configured LangSmith project.",
            "project_name": "alderwick-health",
            "root_run_count": 1,
            "trace_count": 1,
            "span_count": 2,
            "failed_root_runs": 0,
            "failed_spans": 1,
            "average_root_duration_ms": 125,
            "prompt_tokens": 100,
            "completion_tokens": 25,
            "total_tokens": 125,
            "total_cost": 0.001,
            "truncated": False,
            "recent_traces": [
                {
                    "trace_id": "trace-123",
                    "run_type": "chain",
                    "status": "succeeded",
                    "span_count": 2,
                    "start_time": "2025-01-15T12:00:00-07:00",
                    "duration_ms": 125,
                    "url": "https://smith.langchain.com/r/trace-123",
                }
            ],
        }
        self.client.force_login(make_user("ai_engineer"))

        with mock.patch(
            "aiops.views.get_langsmith_observability_data",
            return_value=langsmith_data,
        ):
            response = self.client.get(reverse("aiops:index"))

        self.assertContains(response, "LangSmith traces and spans")
        self.assertContains(response, "Root runs")
        self.assertContains(response, "trace-123")
        self.assertContains(response, "https://smith.langchain.com/r/trace-123")
        self.assertContains(response, "Failed roots / spans")

    def test_dashboard_explains_when_langsmith_is_not_configured(self):
        self.client.force_login(make_user("ai_engineer"))

        with mock.patch("aiops.observability.gemini.langsmith_api_key", return_value=""):
            response = self.client.get(reverse("aiops:index"))

        self.assertContains(response, "Configure")
        self.assertContains(response, "LANGSMITH_API_KEY")
        self.assertEqual(response.context["langsmith_observability"]["status"], "not_configured")

    def test_dashboard_shows_public_summary_cache_hits_misses_and_invalidations(self):
        events = (
            (PublicAISummaryCache.SummaryType.POLICY, PublicAISummaryCacheEvent.EventType.HIT, 3),
            (PublicAISummaryCache.SummaryType.POLICY, PublicAISummaryCacheEvent.EventType.MISS, 2),
            (
                PublicAISummaryCache.SummaryType.POLICY,
                PublicAISummaryCacheEvent.EventType.INVALIDATED,
                1,
            ),
            (PublicAISummaryCache.SummaryType.INSURANCE, PublicAISummaryCacheEvent.EventType.HIT, 1),
        )
        for summary_type, event_type, amount in events:
            PublicAISummaryCacheEvent.objects.create(
                summary_type=summary_type,
                event_type=event_type,
                amount=amount,
            )
        self.client.force_login(make_user("ai_engineer"))

        response = self.client.get(reverse("aiops:index"))

        analytics = response.context["summary_cache_analytics"]
        self.assertEqual(analytics["requests"], 6)
        self.assertEqual(analytics["hits"], 4)
        self.assertEqual(analytics["misses"], 2)
        self.assertEqual(analytics["invalidations"], 1)
        self.assertEqual(analytics["hit_rate"], 66.7)
        self.assertContains(response, "Public summary cache")
        self.assertContains(response, "Stale entries discarded")
        self.assertContains(response, "Cache hits / misses")
        policy_metrics = next(
            item for item in analytics["by_type"]
            if item["summary_type"] == PublicAISummaryCache.SummaryType.POLICY
        )
        self.assertEqual(policy_metrics["hit_rate"], 60.0)

    def test_pdf_tool_catalog_includes_every_tool_and_description(self):
        tool_rows = get_ai_tool_report_rows(AI_AGENT_CATALOG)
        expected_tool_count = sum(len(feature["tools"]) for feature in AI_AGENT_CATALOG)

        self.assertEqual(len(tool_rows) - 1, expected_tool_count)
        self.assertIn(
            [
                "Employee assistant / Published policy retrieval",
                "Loads published policy documents from the practice library for the current request.",
            ],
            tool_rows,
        )
        self.assertIn(
            [
                "Public provider concierge / Public provider directory search",
                "Finds active public provider listings using selected specialty, location, insurance, language, and visit options.",
            ],
            tool_rows,
        )

    def test_report_lists_model_publication_changes_during_selected_month(self):
        previous_event = AuditLog.objects.create(
            action=AuditLog.Action.PUBLISH_AI_SETTINGS,
            details={"selected_model": "gemini-old"},
        )
        previous_timestamp = timezone.make_aware(datetime.datetime(2024, 12, 15, 12))
        AuditLog.objects.filter(pk=previous_event.pk).update(timestamp=previous_timestamp)
        changed_event = AuditLog.objects.create(
            action=AuditLog.Action.PUBLISH_AI_SETTINGS,
            details={"selected_model": "gemini-test"},
        )
        changed_timestamp = timezone.make_aware(datetime.datetime(2025, 1, 10, 12))
        AuditLog.objects.filter(pk=changed_event.pk).update(timestamp=changed_timestamp)

        report_data = get_monthly_ai_usage_data(datetime.date(2025, 1, 1))

        self.assertEqual(
            report_data["model_change_rows"][1],
            ["2025-01-10", "gemini-test", "Model changed"],
        )

    def test_only_ai_engineers_can_download_report(self):
        self.client.force_login(make_user("doctor"))

        response = self.client.post(
            reverse("aiops:monthly_usage_report"),
            {"month": "2025-01"},
        )

        self.assertEqual(response.status_code, 403)

    def test_invalid_or_future_month_is_rejected(self):
        response = self.client.post(
            reverse("aiops:monthly_usage_report"),
            {"month": "9999-12"},
            follow=True,
        )

        self.assertContains(response, "Select a completed month to generate an AI usage report.")
        self.assertFalse(AIMonthlyReport.objects.exists())

    def test_saved_reports_tab_and_download_are_engineer_only(self):
        report = AIMonthlyReport.objects.create(
            report_month=datetime.date(2025, 1, 1),
            pdf_content=b"%PDF-saved-report",
            generated_by=self.engineer,
        )

        listing = self.client.get(reverse("aiops:saved_reports"))
        download = self.client.get(
            reverse("aiops:download_saved_report", args=[report.pk])
        )

        self.assertContains(listing, "January 2025")
        self.assertEqual(download.content, b"%PDF-saved-report")
        self.assertEqual(download["Content-Type"], "application/pdf")

        self.client.force_login(make_user("doctor"))
        self.assertEqual(self.client.get(reverse("aiops:saved_reports")).status_code, 403)
        self.assertEqual(
            self.client.get(
                reverse("aiops:download_saved_report", args=[report.pk])
            ).status_code,
            403,
        )

    def test_existing_month_report_is_returned_without_overwriting_snapshot(self):
        original_pdf = b"%PDF-original"
        AIMonthlyReport.objects.create(
            report_month=datetime.date(2025, 1, 1),
            pdf_content=original_pdf,
            generated_automatically=True,
        )

        with mock.patch("aiops.views.build_monthly_ai_usage_pdf") as build_pdf:
            response = self.client.post(
                reverse("aiops:monthly_usage_report"),
                {"month": "2025-01"},
            )

        build_pdf.assert_not_called()
        self.assertEqual(response.content, original_pdf)
        self.assertEqual(AIMonthlyReport.objects.count(), 1)

    def test_engineer_can_generate_saved_metadata_only_observability_review(self):
        report_data = {
            "summary": {"calls": 4, "failures": 1, "average_duration_ms": 125},
            "operation_rows": [["AI operation", "Calls"], ["Message translation", "4"]],
            "model_rows": [["Gemini model ID", "Calls"], ["gemini-test", "4"]],
            "model_change_rows": [["Effective date", "Model ID"], ["2025-01-10", "gemini-test"]],
            "gemini_sdk_version": "test-version",
            "langsmith_observability": {
                "status": "connected",
                "root_run_count": 2,
                "trace_count": 2,
                "span_count": 5,
                "failed_root_runs": 1,
                "failed_spans": 1,
                "average_root_duration_ms": 250,
                "prompt_tokens": 400,
                "completion_tokens": 100,
                "total_tokens": 500,
                "total_cost": 0.0025,
                "truncated": False,
                "recent_traces": [{"trace_id": "trace-id-must-not-reach-gemini"}],
            },
            "public_summary_cache": {
                "requests": 4,
                "hits": 3,
                "misses": 1,
                "hit_rate": 75.0,
                "invalidations": 2,
                "by_type": [
                    {
                        "summary_type": "policy",
                        "label": "Public policy",
                        "requests": 4,
                        "hits": 3,
                        "misses": 1,
                        "invalidations": 2,
                        "hit_rate": 75.0,
                    }
                ],
            },
        }
        report = AIMonthlyReport.objects.create(
            report_month=datetime.date(2025, 1, 1),
            pdf_content=b"%PDF-report",
            report_data=report_data,
        )
        AIConfiguration.objects.create(selected_model="gemini-selected")

        with mock.patch("clinic.gemini.approved_model_names", return_value=("gemini-selected",)):
            with mock.patch(
                "aiops.views.gemini.generate_text",
                return_value="Check the failure rate.",
            ) as generate:
                response = self.client.post(
                    reverse("aiops:generate_observability_review", args=[report.pk]),
                )

        self.assertRedirects(response, reverse("aiops:saved_reports"))
        report.refresh_from_db()
        self.assertEqual(report.ai_review, "Check the failure rate.")
        prompt = generate.call_args.args[0]
        self.assertIn('"root_run_count": 2', prompt)
        self.assertIn('"span_count": 5', prompt)
        self.assertIn('"hit_rate": 75.0', prompt)
        self.assertNotIn("trace-id-must-not-reach-gemini", prompt)
        self.assertEqual(report.ai_reviewed_by, self.engineer)
        prompt = generate.call_args.args[0]
        self.assertIn('"calls": 4', prompt)
        self.assertNotIn("patient", prompt.lower())
        self.assertEqual(
            generate.call_args.kwargs["operation"],
            AIOperation.Operation.AI_OBSERVABILITY_REVIEW,
        )
        self.assertEqual(generate.call_args.kwargs["actor_role"], "ai_engineer")
        self.assertEqual(generate.call_args.kwargs["model"], "gemini-selected")
        listing = self.client.get(reverse("aiops:saved_reports"))
        self.assertContains(listing, "Check the failure rate.")
        self.assertContains(listing, "Verify against source logs")

    def test_observability_review_is_engineer_only_and_surfaces_gemini_errors(self):
        report = AIMonthlyReport.objects.create(
            report_month=datetime.date(2025, 1, 1),
            pdf_content=b"%PDF-report",
            report_data={"summary": {}, "operation_rows": [], "model_rows": [], "model_change_rows": [], "gemini_sdk_version": "x"},
        )
        self.client.force_login(make_user("doctor"))
        with mock.patch("aiops.views.gemini.generate_text") as generate:
            denied = self.client.post(
                reverse("aiops:generate_observability_review", args=[report.pk]),
            )
        self.assertEqual(denied.status_code, 403)
        generate.assert_not_called()

        self.client.force_login(self.engineer)
        with mock.patch(
            "aiops.views.gemini.generate_text",
            side_effect=gemini.GeminiError("Gemini unavailable."),
        ):
            response = self.client.post(
                reverse("aiops:generate_observability_review", args=[report.pk]),
                follow=True,
            )
        self.assertContains(response, "The observability review could not be generated: Gemini unavailable.")
        report.refresh_from_db()
        self.assertFalse(report.ai_review)


class GenerateMonthlyAIReportCommandTests(TestCase):
    @mock.patch(
        "aiops.management.commands.generate_monthly_ai_report.timezone.localdate",
        return_value=datetime.date(2025, 2, 1),
    )
    def test_command_saves_previous_month_report_once(self, _localdate):
        with mock.patch(
            "aiops.management.commands.generate_monthly_ai_report.build_monthly_ai_usage_pdf",
            return_value=b"%PDF-automatic-report",
        ) as build_pdf:
            call_command("generate_monthly_ai_report")
            call_command("generate_monthly_ai_report")

        report = AIMonthlyReport.objects.get(report_month=datetime.date(2025, 1, 1))
        self.assertTrue(report.generated_automatically)
        self.assertIsNone(report.generated_by)
        self.assertEqual(report.pdf_content, b"%PDF-automatic-report")
        build_pdf.assert_called_once()
