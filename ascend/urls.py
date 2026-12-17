from django.conf import settings
from django.contrib.auth import views as auth_views
from django.http import FileResponse, Http404
from django.urls import include, path


def favicon(request):
    try:
        return FileResponse((settings.BASE_DIR / "static" / "favicon.ico").open("rb"), content_type="image/x-icon")
    except FileNotFoundError as exc:
        raise Http404("Favicon is unavailable") from exc


urlpatterns = [
    path("favicon.ico", favicon, name="favicon"),
    path("accounts/login/", auth_views.LoginView.as_view(template_name="registration/login.html"), name="login"),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("", include("workspace.urls")),
]
