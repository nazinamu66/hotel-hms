"""RouterOS API backend for the CCH MikroTik HotSpot.

The backend is opt-in. Configure credentials in the server environment; never
commit router credentials or certificates to the repository.
"""
import os
from contextlib import contextmanager

from django.core.exceptions import ImproperlyConfigured

from .backend import WiFiBackend, WiFiBackendError


class MikroTikWiFiBackend(WiFiBackend):
    """Manage HotSpot users and active sessions through RouterOS API-SSL."""

    def __init__(self):
        self.host = os.environ.get("CCH_MIKROTIK_HOST", "").strip()
        self.username = os.environ.get("CCH_MIKROTIK_USERNAME", "").strip()
        self.password = os.environ.get("CCH_MIKROTIK_PASSWORD", "")
        self.port = int(os.environ.get("CCH_MIKROTIK_API_PORT", "8729"))
        self.verify_ssl = os.environ.get("CCH_MIKROTIK_VERIFY_SSL", "true").lower() in {
            "1", "true", "yes", "on"
        }
        if not all((self.host, self.username, self.password)):
            raise ImproperlyConfigured(
                "Set CCH_MIKROTIK_HOST, CCH_MIKROTIK_USERNAME and "
                "CCH_MIKROTIK_PASSWORD before enabling the MikroTik backend."
            )

    @contextmanager
    def _api(self):
        try:
            import routeros_api
        except ImportError as exc:
            raise ImproperlyConfigured(
                "The routeros-api package is required for the MikroTik backend. "
                "Install requirements-wifi.txt."
            ) from exc

        pool = None
        try:
            pool = routeros_api.RouterOsApiPool(
                self.host,
                username=self.username,
                password=self.password,
                port=self.port,
                use_ssl=True,
                ssl_verify=self.verify_ssl,
                ssl_verify_hostname=self.verify_ssl,
                plaintext_login=True,
            )
            yield pool.get_api()
        except Exception as exc:
            raise WiFiBackendError(
                f"MikroTik API-SSL operation failed: {exc}"
            ) from exc
        finally:
            if pool is not None:
                pool.disconnect()

    @staticmethod
    def _find_user(resource, username):
        matches = resource.get(name=username)
        return matches[0] if matches else None

    def create_account(self, account):
        with self._api() as api:
            users = api.get_resource("/ip/hotspot/user")
            existing = self._find_user(users, account.username)
            fields = {
                "name": account.username,
                "password": account.password,
                "disabled": "no",
                "comment": f"CCH HMS RadiusAccount {account.pk}",
                "limit-uptime": self._uptime_limit(account),
            }
            if existing:
                users.set(id=existing["id"], **fields)
            else:
                users.add(**fields)
        return {"success": True, "username": account.username}

    def update_account(self, account):
        return self.create_account(account)

    def disable_account(self, account):
        with self._api() as api:
            users = api.get_resource("/ip/hotspot/user")
            existing = self._find_user(users, account.username)
            if existing:
                users.set(id=existing["id"], disabled="yes")
        return {"success": True, "username": account.username}

    def delete_account(self, account):
        with self._api() as api:
            users = api.get_resource("/ip/hotspot/user")
            existing = self._find_user(users, account.username)
            if existing:
                users.remove(id=existing["id"])
        return {"success": True, "username": account.username}

    def disconnect_session(self, session):
        if not session.username:
            return {"success": True, "disconnected": False}
        with self._api() as api:
            active = api.get_resource("/ip/hotspot/active")
            matches = active.get(user=session.username)
            for item in matches:
                if session.mac_address and item.get("mac-address", "").upper() != session.mac_address.upper():
                    continue
                active.remove(id=item["id"])
        return {"success": True, "username": session.username}

    def get_active_sessions(self):
        with self._api() as api:
            return api.get_resource("/ip/hotspot/active").get()

    def get_usage(self, session):
        for item in self.get_active_sessions():
            if item.get("user") == session.username:
                return {
                    "upload_bytes": int(item.get("bytes-in", 0)),
                    "download_bytes": int(item.get("bytes-out", 0)),
                }
        return {"upload_bytes": 0, "download_bytes": 0}

    def create_voucher(self, voucher):
        return self._write_voucher(voucher)

    def update_voucher(self, voucher):
        return self._write_voucher(voucher)

    def _write_voucher(self, voucher):
        """Create/update a HotSpot user and apply its simultaneous-device limit."""
        from django.utils import timezone

        active = (
            voucher.status == "ACTIVE"
            and voucher.valid_from <= timezone.now() < voucher.valid_until
        )
        # RouterOS stores the simultaneous-device limit on a HotSpot user
        # profile, not directly on the individual HotSpot user.
        device_limit = max(1, int(voucher.max_devices))
        profile_name = f"CCH-WIFI-DEVICES-{device_limit}"
        fields = {
            "name": voucher.code,
            "password": voucher.code,
            "disabled": "no" if active else "yes",
            "comment": f"CCH HMS WiFiVoucher {voucher.pk}",
            "profile": profile_name,
        }
        with self._api() as api:
            profiles = api.get_resource("/ip/hotspot/user/profile")
            profile = self._find_user(profiles, profile_name)
            profile_fields = {
                "name": profile_name,
                "shared-users": str(device_limit),
            }
            if profile:
                profiles.set(id=profile["id"], **profile_fields)
            else:
                profiles.add(**profile_fields)

            users = api.get_resource("/ip/hotspot/user")
            existing = self._find_user(users, voucher.code)
            if existing:
                users.set(id=existing["id"], **fields)
            else:
                users.add(**fields)
        return {"success": True, "username": voucher.code, "enabled": active}

    def revoke_voucher(self, voucher):
        with self._api() as api:
            users = api.get_resource("/ip/hotspot/user")
            existing = self._find_user(users, voucher.code)
            if existing:
                users.set(id=existing["id"], disabled="yes")
            active = api.get_resource("/ip/hotspot/active")
            for item in active.get(user=voucher.code):
                active.remove(id=item["id"])
        return {"success": True, "username": voucher.code, "revoked": True}

    def sync_device_exemption(self, device):
        """Synchronise a company device's HotSpot bypass binding."""
        mac = device.mac_address.strip().upper().replace("-", ":")
        should_bypass = bool(
            device.is_active
            and device.is_exempt
            and device.device_type == "COMPANY"
        )
        comment = f"CCH HMS WiFiDevice {device.pk}"
        with self._api() as api:
            bindings = api.get_resource("/ip/hotspot/ip-binding")
            matches = [
                item for item in bindings.get()
                if item.get("comment", "") == comment
            ]
            if should_bypass:
                fields = {
                    "mac-address": mac,
                    "type": "bypassed",
                    "comment": comment,
                }
                if matches:
                    bindings.set(id=matches[0]["id"], **fields)
                    for duplicate in matches[1:]:
                        bindings.remove(id=duplicate["id"])
                else:
                    bindings.add(**fields)
            else:
                for item in matches:
                    bindings.remove(id=item["id"])
        return {"success": True, "mac_address": mac, "bypassed": should_bypass}

    @staticmethod
    def _uptime_limit(account):
        """RouterOS accumulated-uptime limit for legacy RadiusAccount records."""
        from django.utils import timezone

        seconds = max(0, int((account.valid_until - timezone.now()).total_seconds()))
        days, seconds = divmod(seconds, 86400)
        hours, seconds = divmod(seconds, 3600)
        minutes, seconds = divmod(seconds, 60)
        return f"{days}d{hours:02}:{minutes:02}:{seconds:02}"
