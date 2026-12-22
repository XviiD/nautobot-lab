from django.urls import path
from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("tunnels/<uuid:pk>/visual/", views.TunnelVisualView.as_view(), name="visual"),
]
