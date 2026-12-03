from django.urls import path

from . import views

app_name = "frontdesk"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("documents/", views.patient_documents, name="patient_documents"),
    path(
        "documents/<slug:slug>/download/",
        views.download_patient_document,
        name="download_patient_document",
    ),
    path("operations-brief/", views.operations_brief, name="operations_brief"),
    path("requests/", views.request_list, name="requests"),
    path("requests/<int:pk>/", views.request_detail, name="request_detail"),
    path("requests/<int:pk>/translate/", views.translate_request, name="translate_request"),
    path("requests/<int:pk>/action/", views.request_action, name="request_action"),
    path("schedule/", views.schedule, name="schedule"),
    path("appointments/<int:pk>/action/", views.appointment_action, name="appointment_action"),
    path("messages/", views.message_list, name="messages"),
    path("messages/<int:pk>/", views.thread_detail, name="thread"),
    path("messages/<int:pk>/translate/<int:message_pk>/", views.translate_message, name="translate_message"),
    path("patients/", views.patient_search, name="patient_search"),
    path("patients/<int:pk>/", views.patient_detail, name="patient_detail"),
    path("patients/<int:pk>/book/", views.book_for_patient, name="book_for_patient"),
]
