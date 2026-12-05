from django.urls import path

from apps.runs import views

app_name = "runs"

urlpatterns = [
    path("runs/", views.run_list, name="run-list"),
    # Run.url builds the same path for Helix.
    path("runs/<uuid:public_id>/", views.run_detail, name="run-detail"),
    path("status/", views.queue_status, name="status"),
]
