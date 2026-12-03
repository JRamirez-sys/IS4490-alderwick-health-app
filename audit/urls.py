from django.urls import path

from . import views

app_name = "audit"

urlpatterns = [
    path("", views.ai_audit_review, name="ai_audit_review"),
]
