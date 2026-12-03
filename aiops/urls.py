from django.urls import path

from . import views

app_name = "aiops"

urlpatterns = [
    path("", views.index, name="index"),
    path("reports/monthly/generate/", views.monthly_usage_report, name="monthly_usage_report"),
    path("reports/", views.saved_reports, name="saved_reports"),
    path(
        "reports/<int:report_id>/observability-review/",
        views.generate_observability_review,
        name="generate_observability_review",
    ),
    path("reports/<int:report_id>/download/", views.download_saved_report, name="download_saved_report"),
    path("settings/draft/", views.save_settings_draft, name="save_settings_draft"),
    path("settings/publish/", views.publish_settings, name="publish_settings"),
]
