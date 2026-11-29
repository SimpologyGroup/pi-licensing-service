from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

urlpatterns = [
    path("support/", views.new_request, name="support_new"),
    path("support/thanks/", views.thanks, name="support_thanks"),
    path("support/my/", views.my_requests, name="support_my"),
    path("support/my/code/", views.my_code, name="support_code"),
    path("support/my/sign-out/", views.my_signout, name="support_signout"),
    path("support/my/<int:number>/", views.my_ticket, name="support_my_ticket"),
    path("support/file/<int:pk>/", views.attachment, name="support_file"),
    path("desk/login/", views.DeskLogin.as_view(), name="desk_login"),
    path("desk/logout/", auth_views.LogoutView.as_view(next_page="/desk/login/"), name="desk_logout"),
    path("desk/", views.desk, name="desk"),
    path("desk/new/", views.desk_new, name="desk_new"),
    path("desk/<int:number>/", views.desk_ticket, name="desk_ticket"),
]
