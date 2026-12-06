from django.urls import path

from api import views

urlpatterns = [
    path("health/", views.HealthView.as_view()),
    path("routes/", views.RoutePlanView.as_view()),
    path("geocode/", views.GeocodeView.as_view()),
    path("geocode/reverse/", views.ReverseGeocodeView.as_view()),
]

