from datetime import timedelta
from unittest.mock import patch
import re

from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from inventory.models import Hotel, Organization
from wifi.models import WiFiPortalDesign, WiFiProfile, WiFiVoucher


class GuestCaptivePortalTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        organization = Organization.objects.create(name="CCH Captive Portal Tests")
        cls.hotel = Hotel.objects.create(
            organization=organization,
            name="City Center Hotels",
        )
        cls.design = WiFiPortalDesign.objects.create(
            hotel=cls.hotel,
            is_published=True,
        )
        cls.profile = WiFiProfile.objects.create(
            hotel=cls.hotel,
            name="Guest Standard",
            download_speed_mbps=20,
            upload_speed_mbps=10,
            max_devices=2,
            is_active=True,
        )

    def create_voucher(self, **overrides):
        now = timezone.now()
        values = {
            "hotel": self.hotel,
            "code": "CCH-TEST-2468",
            "profile": self.profile,
            "valid_from": now - timedelta(minutes=5),
            "valid_until": now + timedelta(hours=3),
            "status": "ACTIVE",
            "max_devices": 2,
        }
        values.update(overrides)
        return WiFiVoucher.objects.create(**values)

    def router_payload(self):
        return {
            "mac": "AA:BB:CC:11:22:33",
            "ip": "192.168.20.25",
            "link-login": "https://login.cchotels.com.ng/login",
            "link-orig": "http://neverssl.com/",
        }

    @patch.dict("os.environ", {"CCH_WIFI_PORTAL_HOTEL_ID": ""})
    def test_guest_handoff_displays_published_cch_portal(self):
        response = self.client.post(
            reverse("wifi:guest_portal_handoff"),
            self.router_payload(),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Welcome to CCH")
        self.assertContains(response, "handoff_token")
        self.assertTrue(response.cookies.get("csrftoken"))

    @patch.dict("os.environ", {"CCH_WIFI_PORTAL_HOTEL_ID": ""})
    def test_valid_voucher_is_posted_to_fixed_https_router_login(self):
        self.create_voucher()
        client = Client(enforce_csrf_checks=True)
        first = client.post(
            reverse("wifi:guest_portal_handoff"),
            self.router_payload(),
        )
        self.assertEqual(first.status_code, 200)
        token = first.context["handoff_token"]
        csrf_token = re.search(
            r'name="csrfmiddlewaretoken" value="([^"]+)"',
            first.content.decode(),
        ).group(1)

        response = client.post(
            reverse("wifi:guest_portal_login"),
            {
                "handoff_token": token,
                "voucher_code": "CCH-TEST-2468",
                "csrfmiddlewaretoken": csrf_token,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'action="https://login.cchotels.com.ng/login"')
        self.assertContains(response, 'name="username" value="CCH-TEST-2468"')
        self.assertContains(response, 'name="password" value="CCH-TEST-2468"')

    @patch.dict("os.environ", {"CCH_WIFI_PORTAL_HOTEL_ID": ""})
    def test_invalid_voucher_is_rejected_without_router_login(self):
        token_response = self.client.post(
            reverse("wifi:guest_portal_handoff"),
            self.router_payload(),
        )
        response = self.client.post(
            reverse("wifi:guest_portal_login"),
            {
                "handoff_token": token_response.context["handoff_token"],
                "voucher_code": "NOT-A-REAL-CODE",
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "voucher is invalid", status_code=400)
        self.assertNotContains(response, "router-login", status_code=400)

    @patch.dict("os.environ", {"CCH_WIFI_PORTAL_HOTEL_ID": ""})
    def test_expired_voucher_is_rejected(self):
        self.create_voucher(
            valid_until=timezone.now() - timedelta(minutes=1),
        )
        first = self.client.post(
            reverse("wifi:guest_portal_handoff"),
            self.router_payload(),
        )
        response = self.client.post(
            reverse("wifi:guest_portal_login"),
            {
                "handoff_token": first.context["handoff_token"],
                "voucher_code": "CCH-TEST-2468",
            },
        )
        self.assertEqual(response.status_code, 400)

    @patch.dict("os.environ", {"CCH_WIFI_PORTAL_HOTEL_ID": ""})
    def test_untrusted_router_login_host_is_rejected(self):
        payload = self.router_payload()
        payload["link-login"] = "https://evil.example/login"
        response = self.client.post(
            reverse("wifi:guest_portal_handoff"),
            payload,
        )
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "gateway address", status_code=400)

    @patch.dict("os.environ", {"CCH_WIFI_PORTAL_HOTEL_ID": ""})
    def test_non_guest_subnet_ip_is_rejected(self):
        payload = self.router_payload()
        payload["ip"] = "192.168.5.100"
        response = self.client.post(
            reverse("wifi:guest_portal_handoff"),
            payload,
        )
        self.assertEqual(response.status_code, 400)

    @patch.dict("os.environ", {"CCH_WIFI_PORTAL_HOTEL_ID": ""})
    def test_unpublished_portal_is_not_exposed(self):
        self.design.is_published = False
        self.design.save(update_fields=["is_published"])
        response = self.client.post(
            reverse("wifi:guest_portal_handoff"),
            self.router_payload(),
        )
        self.assertEqual(response.status_code, 503)
