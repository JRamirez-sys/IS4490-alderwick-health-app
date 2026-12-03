from datetime import datetime, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from aiops.models import AIMonthlyReport
from aiops.reporting import build_monthly_ai_usage_pdf, get_monthly_ai_usage_data
from aiops.views import AI_AGENT_CATALOG


class Command(BaseCommand):
    help = "Generate and save the previous completed month's AI usage PDF."

    def add_arguments(self, parser):
        parser.add_argument(
            "--month",
            help="Completed month to report, in YYYY-MM format. Defaults to the previous month.",
        )

    def handle(self, *args, **options):
        month = self._month_to_generate(options["month"])
        existing = AIMonthlyReport.objects.filter(report_month=month).first()
        if existing:
            self.stdout.write(f"AI usage report for {month:%Y-%m} already exists.")
            return

        report_data = get_monthly_ai_usage_data(month)
        pdf_content = build_monthly_ai_usage_pdf(month, AI_AGENT_CATALOG, report_data)
        report, created = AIMonthlyReport.objects.get_or_create(
            report_month=month,
            defaults={
                "pdf_content": pdf_content,
                "report_data": report_data,
                "generated_automatically": True,
            },
        )
        if created:
            self.stdout.write(self.style.SUCCESS(f"Generated AI usage report for {month:%Y-%m}."))
        else:
            self.stdout.write(f"AI usage report for {month:%Y-%m} already exists.")

    @staticmethod
    def _month_to_generate(value):
        current_month = timezone.localdate().replace(day=1)
        if value:
            try:
                month = datetime.strptime(value, "%Y-%m").date().replace(day=1)
            except ValueError as exc:
                raise CommandError("--month must use YYYY-MM format.") from exc
            if month >= current_month:
                raise CommandError("Only completed months can be reported.")
            return month

        return (current_month - timedelta(days=1)).replace(day=1)
