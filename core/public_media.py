import mimetypes

from django.http import FileResponse, Http404
from django.contrib.auth.decorators import login_required

from core.models import BusinessProfile


def _logo_response(field_file):
    if not field_file:
        raise Http404("Logo not found.")

    try:
        field_file.open("rb")
    except (FileNotFoundError, OSError, ValueError):
        raise Http404("Logo file is unavailable.")

    content_type, _ = mimetypes.guess_type(field_file.name)
    response = FileResponse(
        field_file,
        content_type=content_type or "application/octet-stream",
    )
    response["Cache-Control"] = "private, max-age=300"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
def business_logo(request):
    if not request.user.hotel_id:
        raise Http404("Business logo not found.")

    profile = (
        BusinessProfile.objects
        .filter(hotel_id=request.user.hotel_id)
        .only("logo")
        .first()
    )
    return _logo_response(profile.logo if profile else None)


@login_required
def organization_logo(request):
    hotel = getattr(request.user, "hotel", None)
    organization = getattr(hotel, "organization", None) if hotel else None
    return _logo_response(organization.logo if organization else None)
