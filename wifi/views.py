from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from accounts.decorators import role_required
from .forms import WiFiProfileForm
from .models import WiFiProfile
from datetime import timedelta
from .services.vouchers import create_wifi_voucher, revoke_wifi_voucher
from django.utils import timezone
from billing.models import Guest
from .forms import WiFiProfileForm, WiFiGuestAccountForm, WiFiDeviceForm,WiFiVoucherForm
from .models import WiFiProfile, RadiusAccount,WiFiSession,WiFiDevice,WiFiVoucher
from .services.provisioning import create_guest_wifi_account
from .services.provisioning import sync_wifi_device_exemption
from django.views.decorators.csrf import csrf_exempt
from django.http import HttpResponseNotAllowed
from .services.captive_portal import (
    CaptivePortalError,
    find_valid_voucher,
    read_handoff,
    resolve_portal_design,
    sign_handoff,
    validate_router_handoff,
)




@role_required("DIRECTOR", "ADMIN", "MANAGER")
def profile_list(request):

    hotel = _wifi_management_hotel(request)
    if hotel is None:
        from inventory.models import Hotel
        hotels = Hotel.objects.all() if request.user.role == "ADMIN" else Hotel.objects.filter(organization=request.user.organization)
        return render(request, "wifi/select_hotel.html", {"hotels": hotels, "next_url": request.path})

    profiles = WiFiProfile.objects.filter(
        hotel=hotel
    ).order_by("name")

    return render(
        request,
        "wifi/profiles.html",
        {
            "profiles": profiles,
            "hotel": hotel,
            "active_profiles": profiles.filter(is_active=True).count(),
            "inactive_profiles": profiles.filter(is_active=False).count(),
        },
    )


@role_required("DIRECTOR", "ADMIN", "MANAGER")
def profile_create(request):

    hotel = _wifi_management_hotel(request)
    if hotel is None:
        from inventory.models import Hotel
        hotels = Hotel.objects.all() if request.user.role == "ADMIN" else Hotel.objects.filter(organization=request.user.organization)
        return render(request, "wifi/select_hotel.html", {"hotels": hotels, "next_url": request.path})

    if request.method == "POST":

        form = WiFiProfileForm(request.POST)

        if form.is_valid():

            profile = form.save(commit=False)
            profile.hotel = hotel
            profile.save()

            messages.success(
                request,
                f"Wi-Fi profile '{profile.name}' created successfully.",
            )

            return redirect(f"/wifi/profiles/?hotel={hotel.pk}")

    else:

        form = WiFiProfileForm()

    return render(
        request,
        "wifi/profile_form.html",
        {
            "form": form,
            "page_title": "Create Wi-Fi Profile",
            "hotel": hotel,
        },
    )


@role_required("DIRECTOR", "ADMIN", "MANAGER")
def profile_edit(request, profile_id):

    hotel = _wifi_management_hotel(request)
    if hotel is None:
        from inventory.models import Hotel
        hotels = Hotel.objects.all() if request.user.role == "ADMIN" else Hotel.objects.filter(organization=request.user.organization)
        return render(request, "wifi/select_hotel.html", {"hotels": hotels, "next_url": request.path})

    profile = get_object_or_404(
        WiFiProfile,
        id=profile_id,
        hotel=hotel,
    )

    if request.method == "POST":

        form = WiFiProfileForm(
            request.POST,
            instance=profile,
        )

        if form.is_valid():

            profile = form.save()

            messages.success(
                request,
                f"Wi-Fi profile '{profile.name}' updated successfully.",
            )

            return redirect(f"/wifi/profiles/?hotel={hotel.pk}")

    else:

        form = WiFiProfileForm(
            instance=profile,
        )

    return render(
        request,
        "wifi/profile_form.html",
        {
            "form": form,
            "page_title": "Edit Wi-Fi Profile",
            "profile": profile,
            "hotel": hotel,
        },
    )


@role_required("DIRECTOR", "ADMIN", "MANAGER")
def profile_toggle(request, profile_id):

    hotel = _wifi_management_hotel(request)
    if hotel is None:
        from inventory.models import Hotel
        hotels = Hotel.objects.all() if request.user.role == "ADMIN" else Hotel.objects.filter(organization=request.user.organization)
        return render(request, "wifi/select_hotel.html", {"hotels": hotels, "next_url": request.path})

    profile = get_object_or_404(
        WiFiProfile,
        id=profile_id,
        hotel=hotel,
    )

    if request.method == "POST":

        profile.is_active = not profile.is_active

        profile.save(
            update_fields=[
                "is_active",
                "updated_at",
            ]
        )

        status = "activated" if profile.is_active else "deactivated"

        messages.success(
            request,
            f"Wi-Fi profile '{profile.name}' {status}.",
        )

    return redirect("wifi:profile_list")

@role_required("DIRECTOR", "ADMIN", "MANAGER")
def account_list(request):
    return redirect("wifi:voucher_list")

@role_required("DIRECTOR", "ADMIN", "MANAGER")
def account_create(request):
    return redirect("wifi:voucher_create")

@role_required("DIRECTOR", "ADMIN", "MANAGER")
def account_detail(request, account_id):

    hotel = request.user.hotel

    account = get_object_or_404(
        RadiusAccount,
        id=account_id,
        hotel=hotel,
    )

    # Credentials are available only immediately after account creation.
    created_credentials = None

    session_credentials = request.session.pop(
        "wifi_created_account",
        None,
    )

    if (
        session_credentials
        and session_credentials.get("account_id") == account.id
    ):
        created_credentials = {
            "username": session_credentials.get("username"),
            "password": session_credentials.get("password"),
        }

    sessions = (
        WiFiSession.objects
        .filter(radius_account=account)
        .order_by("-started_at")
    )

    return render(
        request,
        "wifi/account_detail.html",
        {
            "account": account,
            "sessions": sessions,
            "created_credentials": created_credentials,
        },
    )
@role_required("DIRECTOR", "ADMIN", "MANAGER")
def device_list(request):
    hotel = _wifi_management_hotel(request)
    if hotel is None:
        from inventory.models import Hotel
        hotels = Hotel.objects.all() if request.user.role == "ADMIN" else Hotel.objects.filter(organization=request.user.organization)
        return render(request, "wifi/select_hotel.html", {"hotels": hotels, "next_url": request.path})
    devices = WiFiDevice.objects.filter(hotel=hotel)

    search = request.GET.get("q", "").strip()
    device_type = request.GET.get("type", "").strip().upper()
    status = request.GET.get("status", "").strip().lower()

    if search:
        from django.db.models import Q
        devices = devices.filter(
            Q(name__icontains=search)
            | Q(mac_address__icontains=search)
            | Q(description__icontains=search)
        )
    if device_type in {"COMPANY", "GUEST", "OTHER"}:
        devices = devices.filter(device_type=device_type)
    if status == "active":
        devices = devices.filter(is_active=True)
    elif status == "inactive":
        devices = devices.filter(is_active=False)
    elif status == "exempt":
        devices = devices.filter(is_active=True, is_exempt=True, device_type="COMPANY")

    all_devices = WiFiDevice.objects.filter(hotel=hotel)
    context = {
        "devices": devices.order_by("name"),
        "search": search,
        "selected_type": device_type,
        "selected_status": status,
        "total_devices": all_devices.count(),
        "active_devices": all_devices.filter(is_active=True).count(),
        "hotel": hotel,
        "exempt_devices": all_devices.filter(
            is_active=True, is_exempt=True, device_type="COMPANY"
        ).count(),
    }
    return render(request, "wifi/devices.html", context)


@role_required("DIRECTOR", "ADMIN", "MANAGER")
def device_create(request):

    hotel = _wifi_management_hotel(request)
    if hotel is None:
        from inventory.models import Hotel
        hotels = Hotel.objects.all() if request.user.role == "ADMIN" else Hotel.objects.filter(organization=request.user.organization)
        return render(request, "wifi/select_hotel.html", {"hotels": hotels, "next_url": request.path})

    if request.method == "POST":

        form = WiFiDeviceForm(request.POST)

        if form.is_valid():

            device = form.save(commit=False)
            device.hotel = hotel
            device.save()
            try:
                sync_wifi_device_exemption(device)
            except Exception as exc:
                messages.error(request, f"Device saved, but MikroTik synchronisation failed: {exc}")
            else:
                messages.success(
                    request,
                    f"Wi-Fi device '{device.name}' registered and synchronised.",
                )

            return redirect("wifi:device_list")

    else:

        form = WiFiDeviceForm()

    return render(
        request,
        "wifi/device_form.html",
        {
            "form": form,
            "page_title": "Register Wi-Fi Device",
            "hotel": hotel,
            "hotel": hotel,
        },
    )


@role_required("DIRECTOR", "ADMIN", "MANAGER")
def device_edit(request, device_id):

    hotel = _wifi_management_hotel(request)
    if hotel is None:
        from inventory.models import Hotel
        hotels = Hotel.objects.all() if request.user.role == "ADMIN" else Hotel.objects.filter(organization=request.user.organization)
        return render(request, "wifi/select_hotel.html", {"hotels": hotels, "next_url": request.path})

    device = get_object_or_404(
        WiFiDevice,
        id=device_id,
        hotel=hotel,
    )

    if request.method == "POST":

        form = WiFiDeviceForm(
            request.POST,
            instance=device,
        )

        if form.is_valid():

            device = form.save()
            try:
                sync_wifi_device_exemption(device)
            except Exception as exc:
                messages.error(request, f"Device saved, but MikroTik synchronisation failed: {exc}")
            else:
                messages.success(
                    request,
                    f"Wi-Fi device '{device.name}' updated and synchronised.",
                )

            return redirect("wifi:device_list")

    else:

        form = WiFiDeviceForm(
            instance=device,
        )

    return render(
        request,
        "wifi/device_form.html",
        {
            "form": form,
            "page_title": "Edit Wi-Fi Device",
            "hotel": hotel,
            "hotel": hotel,
            "device": device,
        },
    )


@role_required("DIRECTOR", "ADMIN", "MANAGER")
def device_toggle(request, device_id):

    hotel = _wifi_management_hotel(request)
    if hotel is None:
        from inventory.models import Hotel
        hotels = Hotel.objects.all() if request.user.role == "ADMIN" else Hotel.objects.filter(organization=request.user.organization)
        return render(request, "wifi/select_hotel.html", {"hotels": hotels, "next_url": request.path})

    device = get_object_or_404(
        WiFiDevice,
        id=device_id,
        hotel=hotel,
    )

    if request.method == "POST":

        device.is_active = not device.is_active

        device.save(
            update_fields=[
                "is_active",
                "updated_at",
            ]
        )
        try:
            sync_wifi_device_exemption(device)
        except Exception as exc:
            messages.error(request, f"Device status saved, but MikroTik synchronisation failed: {exc}")
        else:
            status = "activated" if device.is_active else "deactivated"
            messages.success(
                request,
                f"Wi-Fi device '{device.name}' {status} and synchronised.",
            )

    return redirect("wifi:device_list")

@role_required("DIRECTOR", "ADMIN", "MANAGER")
def voucher_list(request):

    hotel = _wifi_management_hotel(request)
    if hotel is None:
        from inventory.models import Hotel
        hotels = Hotel.objects.all() if request.user.role == "ADMIN" else Hotel.objects.filter(organization=request.user.organization)
        return render(request, "wifi/select_hotel.html", {"hotels": hotels, "next_url": request.path})

    vouchers = (
        WiFiVoucher.objects
        .filter(hotel=hotel)
        .select_related("profile", "created_by")
        .order_by("-created_at")
    )

    return render(
        request,
        "wifi/vouchers.html",
        {
            "vouchers": vouchers,
            "hotel": hotel,
        },
    )


@role_required("DIRECTOR", "ADMIN", "MANAGER")
def voucher_create(request):

    hotel = _wifi_management_hotel(request)
    if hotel is None:
        from inventory.models import Hotel
        hotels = Hotel.objects.all() if request.user.role == "ADMIN" else Hotel.objects.filter(organization=request.user.organization)
        return render(request, "wifi/select_hotel.html", {"hotels": hotels, "next_url": request.path})

    if request.method == "POST":

        form = WiFiVoucherForm(
            request.POST,
            hotel=hotel,
        )

        if form.is_valid():

            voucher = create_wifi_voucher(
                hotel=hotel,
                profile=form.cleaned_data["profile"],
                valid_from=form.cleaned_data["valid_from"],
                valid_until=form.cleaned_data["valid_until"],
                max_devices=form.cleaned_data["max_devices"],
                created_by=request.user,
                notes=form.cleaned_data["notes"],
            )

            # Store the newly-created voucher ID temporarily.
            # This allows the detail page to know that this
            # voucher was just generated.
            request.session["wifi_created_voucher"] = voucher.id

            messages.success(
                request,
                f"Wi-Fi voucher '{voucher.code}' created successfully.",
            )

            return redirect(f"/wifi/vouchers/{voucher.id}/?hotel={hotel.pk}")

    else:

        now = timezone.now()

        form = WiFiVoucherForm(
            hotel=hotel,
            initial={
                "valid_from": now,
                "valid_until": now + timedelta(hours=4),
                "max_devices": 1,
            },
        )

    return render(
        request,
        "wifi/voucher_form.html",
        {
            "form": form,
            "page_title": "Generate Wi-Fi Voucher",
            "hotel": hotel,
        },
    )

@role_required("DIRECTOR", "ADMIN", "MANAGER")
def voucher_detail(request, voucher_id):

    hotel = _wifi_management_hotel(request)
    if hotel is None:
        from inventory.models import Hotel
        hotels = Hotel.objects.all() if request.user.role == "ADMIN" else Hotel.objects.filter(organization=request.user.organization)
        return render(request, "wifi/select_hotel.html", {"hotels": hotels, "next_url": request.path})

    voucher = get_object_or_404(
        WiFiVoucher.objects.select_related(
            "profile",
            "created_by",
        ),
        id=voucher_id,
        hotel=hotel,
    )

    # Only the voucher that was just created gets
    # its code highlighted as a newly generated credential.
    is_new = (
        request.session.pop(
            "wifi_created_voucher",
            None,
        )
        == voucher.id
    )

    return render(
        request,
        "wifi/voucher_detail.html",
        {
            "voucher": voucher,
            "is_new": is_new,
            "hotel": hotel,
        },
    )

@role_required("DIRECTOR", "ADMIN", "MANAGER")
def voucher_revoke(request, voucher_id):

    hotel = _wifi_management_hotel(request)
    if hotel is None:
        from inventory.models import Hotel
        hotels = Hotel.objects.all() if request.user.role == "ADMIN" else Hotel.objects.filter(organization=request.user.organization)
        return render(request, "wifi/select_hotel.html", {"hotels": hotels, "next_url": request.path})

    voucher = get_object_or_404(
        WiFiVoucher,
        id=voucher_id,
        hotel=hotel,
    )

    if request.method == "POST":

        if voucher.status == "REVOKED":
            messages.info(
                request,
                f"Voucher '{voucher.code}' is already revoked.",
            )

            return redirect(
                "wifi:voucher_detail",
                voucher_id=voucher.id,
            )

        result = revoke_wifi_voucher(
            voucher=voucher,
            hotel=hotel,
        )

        messages.success(
            request,
            (
                f"Voucher '{voucher.code}' revoked successfully. "
                f"{result['sessions_terminated']} active session(s) terminated."
            ),
        )

        return redirect(f"/wifi/vouchers/{voucher.id}/?hotel={hotel.pk}")

    return redirect(
        "wifi:voucher_detail",
        voucher_id=voucher.id,
    )


def _wifi_management_hotel(request):
    """Resolve the hotel in scope for organisation-level and hotel-level managers."""
    from inventory.models import Hotel
    from django.core.exceptions import PermissionDenied

    user = request.user
    if user.hotel_id:
        return user.hotel

    hotels = Hotel.objects.all()
    if user.role != "ADMIN":
        if not user.organization_id:
            raise PermissionDenied("Your account is not assigned to a hotel or organisation.")
        hotels = hotels.filter(organization_id=user.organization_id)

    selected_id = request.GET.get("hotel") or request.POST.get("hotel")
    if selected_id:
        hotel = get_object_or_404(hotels, pk=selected_id)
        if not user.has_hotel_access(hotel):
            raise PermissionDenied("You do not have access to this hotel.")
        return hotel

    hotels = hotels.order_by("name")
    if hotels.count() == 1:
        return hotels.first()

    if not hotels.exists():
        raise PermissionDenied("No hotels are available in your account scope.")

    return None


@role_required("DIRECTOR", "ADMIN", "MANAGER")
def wifi_settings(request):
    from .forms import WiFiSettingsForm
    from .models import WiFiSettings
    hotel = _wifi_management_hotel(request)
    if hotel is None:
        hotels = request.user.assigned_hotels.all() if request.user.role == "GENERAL_MANAGER" else __import__("inventory.models", fromlist=["Hotel"]).Hotel.objects.filter(organization=request.user.organization) if request.user.role != "ADMIN" else __import__("inventory.models", fromlist=["Hotel"]).Hotel.objects.all()
        return render(request, "wifi/select_hotel.html", {"hotels": hotels, "next_url": request.path})
    settings, _ = WiFiSettings.objects.get_or_create(hotel=hotel)
    if request.method == "POST":
        form = WiFiSettingsForm(request.POST, instance=settings, hotel=hotel)
        if form.is_valid():
            settings = form.save(commit=False)
            settings.hotel = hotel
            settings.full_clean()
            settings.save()
            messages.success(request, "Guest Wi-Fi settings saved.")
            return redirect(f"{request.path}?hotel={hotel.pk}")
    else:
        form = WiFiSettingsForm(instance=settings, hotel=hotel)
    return render(request, "wifi/settings.html", {"form": form, "page_title": "Guest Wi-Fi Settings", "hotel": hotel})


@role_required("DIRECTOR", "ADMIN", "MANAGER")
def portal_designer(request):
    from .forms import WiFiPortalDesignForm
    from .models import WiFiPortalDesign

    hotel = _wifi_management_hotel(request)
    if hotel is None:
        from inventory.models import Hotel
        hotels = Hotel.objects.all() if request.user.role == "ADMIN" else Hotel.objects.filter(organization=request.user.organization)
        return render(request, "wifi/select_hotel.html", {"hotels": hotels, "next_url": request.path})
    design, _ = WiFiPortalDesign.objects.get_or_create(hotel=hotel)
    if request.method == "POST":
        form = WiFiPortalDesignForm(request.POST, request.FILES, instance=design)
        if form.is_valid():
            design = form.save(commit=False)
            design.hotel = hotel
            design.full_clean()
            design.save()
            messages.success(request, "Captive portal design saved.")
            return redirect(f"{request.path}?hotel={hotel.pk}")
    else:
        form = WiFiPortalDesignForm(instance=design)
    return render(
        request,
        "wifi/portal_designer.html",
        {"form": form, "design": design, "page_title": "Captive Portal Designer", "hotel": hotel},
    )



@csrf_exempt
def guest_portal_handoff(request):
    """Receive the initial POST from the MikroTik HotSpot login.html page."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])

    design = resolve_portal_design()
    if design is None or not design.is_published:
        return render(
            request,
            "wifi/portal_unavailable.html",
            status=503,
        )

    try:
        handoff = validate_router_handoff(
            mac=request.POST.get("mac"),
            ip=request.POST.get("ip"),
            link_login=request.POST.get("link-login"),
            link_orig=request.POST.get("link-orig"),
        )
    except CaptivePortalError as exc:
        return render(
            request,
            "wifi/portal_unavailable.html",
            {"error": str(exc), "design": design},
            status=400,
        )

    return render(
        request,
        "wifi/portal_login.html",
        {
            "design": design,
            "handoff_token": sign_handoff(handoff),
            "router_error": bool(request.POST.get("error")),
        },
    )


def guest_portal_login(request):
    """Validate a voucher and prepare a secure POST back to RouterOS."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])

    design = resolve_portal_design()
    if design is None or not design.is_published:
        return render(request, "wifi/portal_unavailable.html", status=503)

    token = request.POST.get("handoff_token", "")
    try:
        handoff = read_handoff(token)
    except CaptivePortalError as exc:
        return render(
            request,
            "wifi/portal_unavailable.html",
            {"error": str(exc), "design": design},
            status=400,
        )

    voucher = find_valid_voucher(
        code=request.POST.get("voucher_code"),
        hotel=design.hotel,
    )
    if voucher is None:
        return render(
            request,
            "wifi/portal_login.html",
            {
                "design": design,
                "handoff_token": token,
                "error": "That voucher is invalid, expired, or not currently active. Please check the code or contact reception.",
            },
            status=400,
        )

    return render(
        request,
        "wifi/portal_submit.html",
        {
            "design": design,
            "login_url": handoff["link_login"],
            "destination": handoff["link_orig"],
            "voucher_code": voucher.code,
        },
    )
