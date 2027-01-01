"""Secure handoff helpers for the CCH external MikroTik HotSpot portal."""
import ipaddress
import os
import re
from urllib.parse import unquote, urlsplit

from django.core import signing
from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone

from wifi.models import WiFiPortalDesign, WiFiVoucher

TOKEN_SALT = "wifi.captive-portal.handoff"
GUEST_NETWORK = ipaddress.ip_network(
    os.environ.get("CCH_GUEST_NETWORK", "192.168.20.0/24"), strict=False
)
LOGIN_HOST = os.environ.get(
    "CCH_HOTSPOT_LOGIN_HOST", "login.cchotels.com.ng"
).strip().lower()
LOGIN_URL = os.environ.get(
    "CCH_HOTSPOT_LOGIN_URL", "https://login.cchotels.com.ng/login"
).strip()
_configured_login = urlsplit(LOGIN_URL)
if (
    _configured_login.scheme.lower() != "https"
    or (_configured_login.hostname or "").lower() != LOGIN_HOST
    or _configured_login.path.rstrip("/") != "/login"
    or _configured_login.username
    or _configured_login.password
):
    raise ImproperlyConfigured(
        "CCH_HOTSPOT_LOGIN_URL must be the HTTPS /login endpoint on "
        "CCH_HOTSPOT_LOGIN_HOST."
    )


class CaptivePortalError(ValueError):
    """Invalid or incomplete captive portal handoff."""


def resolve_portal_design():
    """Return the explicitly configured hotel's portal design, if unambiguous."""
    hotel_id = os.environ.get("CCH_WIFI_PORTAL_HOTEL_ID", "").strip()
    designs = WiFiPortalDesign.objects.select_related("hotel")
    if hotel_id:
        return designs.filter(hotel_id=hotel_id).first()
    matches = list(designs[:2])
    return matches[0] if len(matches) == 1 else None


def validate_router_handoff(*, mac, ip, link_login, link_orig):
    mac = (mac or "").strip().upper()
    ip = (ip or "").strip()
    if not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", mac):
        raise CaptivePortalError("The router did not provide a valid device address.")
    try:
        client_ip = ipaddress.ip_address(ip)
    except ValueError as exc:
        raise CaptivePortalError("The router did not provide a valid device address.") from exc
    if client_ip not in GUEST_NETWORK:
        raise CaptivePortalError("This device is not on the CCH guest Wi-Fi network.")

    login = urlsplit(link_login or "")
    if (
        login.scheme.lower() != "https"
        or (login.hostname or "").lower() != LOGIN_HOST
        or login.path.rstrip("/") != "/login"
        or login.username
        or login.password
    ):
        raise CaptivePortalError("The secure CCH Wi-Fi gateway address is not configured correctly.")

    link_orig = unquote(link_orig or "")
    original = urlsplit(link_orig)
    if original.scheme.lower() not in {"http", "https"} or not original.netloc:
        link_orig = "https://wifi.cchotels.com.ng/"
    return {
        "mac": mac,
        "ip": str(client_ip),
        "link_login": LOGIN_URL,
        "link_orig": link_orig,
    }


def sign_handoff(data):
    return signing.dumps(data, salt=TOKEN_SALT, compress=True)


def read_handoff(token):
    try:
        data = signing.loads(token, salt=TOKEN_SALT, max_age=600)
    except signing.BadSignature as exc:
        raise CaptivePortalError("Your Wi-Fi login session expired. Reconnect to the CCH Wi-Fi network.") from exc
    return validate_router_handoff(
        mac=data.get("mac"),
        ip=data.get("ip"),
        link_login=data.get("link_login"),
        link_orig=data.get("link_orig"),
    )


def find_valid_voucher(*, code, hotel):
    code = (code or "").strip()
    if not code or len(code) > 100:
        return None
    now = timezone.now()
    return (
        WiFiVoucher.objects.select_related("hotel", "profile")
        .filter(
            hotel=hotel,
            code=code,
            status="ACTIVE",
            valid_from__lte=now,
            valid_until__gt=now,
            profile__is_active=True,
        )
        .first()
    )
