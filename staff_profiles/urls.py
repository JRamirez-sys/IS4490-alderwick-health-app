from django.urls import path
from . import views
app_name = "staff_profiles"
urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("patient/<int:pk>/", views.patient_detail, name="patient"),
    path("prepare/<str:action>/", views.prepare, name="prepare_new"),
    path("prepare/<str:action>/<int:pk>/", views.prepare, name="prepare"),
    path("prepare/<str:action>/<int:pk>/<int:record>/", views.prepare, name="prepare_record"),
    path("confirm/<uuid:proposal_id>/", views.confirm, name="confirm"),
    path("availability/", views.availability, name="availability"),
    path("archives/", views.archive_directory, name="archive_directory"),
    path("archives/<str:kind>/<int:pk>/<str:operation>/", views.archive_record, name="archive_record"),
    path("staff/", views.employees, name="employees"),
]
