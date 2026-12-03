from django.urls import path

from . import views

app_name = "portal"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("appointments/", views.appointments, name="appointments"),
    path("appointments/<int:pk>/cancel/", views.cancel_appointment, name="cancel_appointment"),
    path("appointments/request/", views.request_appointment, name="request_appointment"),
    path("health-record/", views.health_summary, name="health_summary"),
    path("health-topics/", views.health_lookup, name="health_lookup"),
    path("health-topics/search/", views.health_lookup_search, name="health_lookup_search"),
    path("health-record/test-results/", views.lab_results, name="lab_results"),
    path("health-record/visits/", views.visits, name="visits"),
    path("health-record/visits/<int:pk>/", views.visit_detail, name="visit_detail"),
    path("messages/", views.message_list, name="messages"),
    path("messages/new/", views.new_message, name="new_message"),
    path("messages/<int:pk>/", views.thread_detail, name="thread"),
    path("messages/<int:pk>/translate/<int:message_pk>/", views.translate_message, name="translate_message"),
    path("translate-page/", views.translate_page, name="translate_page"),
    path("profile/", views.profile, name="profile"),
]
