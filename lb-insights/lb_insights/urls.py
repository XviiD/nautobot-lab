from django.urls import path

from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("virtual-servers/<uuid:pk>/visual/", views.VirtualServerVisualView.as_view(), name="visual"),
]
