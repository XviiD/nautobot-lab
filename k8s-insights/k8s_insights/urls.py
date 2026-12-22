from django.urls import path
from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("inventory/", views.inventory, name="inventory"),
    path("inventory/<str:kind>/<uuid:pk>/", views.inventory_object, name="inventory_object"),
]
