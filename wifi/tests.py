from datetime import timedelta
from types import SimpleNamespace

from django.test import TestCase
from django.utils import timezone

from billing.models import Folio
from inventory.models import Hotel, Organization
from wifi.models import WiFiProfile, WiFiSettings, WiFiSession, WiFiVoucher
from wifi.services.vouchers import (
    create_room_stay_wifi_voucher,
    extend_room_stay_wifi_voucher,
    revoke_room_stay_wifi_voucher,
)


class RoomStayWiFiVoucherLifecycleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organization = Organization.objects.create(
            name="Wi-Fi Lifecycle Test Organization"
        )
        cls.hotel = Hotel.objects.create(
            organization=cls.organization,
            name="Wi-Fi Lifecycle Test Hotel",
        )
        cls.profile = WiFiProfile.objects.create(
            hotel=cls.hotel,
            name="Guest Standard",
            download_speed_mbps=20,
            upload_speed_mbps=10,
            max_devices=3,
            is_active=True,
        )
        WiFiSettings.objects.create(
            hotel=cls.hotel,
            default_guest_profile=cls.profile,
        )

    def make_folio(self, checkout_in_hours=48):
        return Folio.objects.create(
            hotel=self.hotel,
            folio_type="ROOM",
            check_out_at=timezone.now() + timedelta(hours=checkout_in_hours),
        )

    def test_checkin_service_creates_one_voucher_linked_to_folio(self):
        folio = self.make_folio()

        voucher = create_room_stay_wifi_voucher(folio=folio)

        self.assertIsNotNone(voucher)
        self.assertEqual(voucher.folio_id, folio.pk)
        self.assertEqual(voucher.hotel_id, self.hotel.pk)
        self.assertEqual(voucher.profile_id, self.profile.pk)
        self.assertEqual(voucher.status, "ACTIVE")
        self.assertEqual(voucher.max_devices, self.profile.max_devices)
        self.assertEqual(voucher.valid_until, folio.check_out_at)

    def test_repeated_checkin_hook_does_not_create_duplicate_vouchers(self):
        folio = self.make_folio()

        first = create_room_stay_wifi_voucher(folio=folio)
        second = create_room_stay_wifi_voucher(folio=folio)

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(WiFiVoucher.objects.filter(folio=folio).count(), 1)

    def test_each_room_folio_gets_its_own_voucher(self):
        first_folio = self.make_folio()
        second_folio = self.make_folio()

        first_voucher = create_room_stay_wifi_voucher(folio=first_folio)
        second_voucher = create_room_stay_wifi_voucher(folio=second_folio)

        self.assertNotEqual(first_voucher.pk, second_voucher.pk)
        self.assertEqual(first_voucher.folio_id, first_folio.pk)
        self.assertEqual(second_voucher.folio_id, second_folio.pk)

    def test_no_default_profile_means_no_automatic_voucher(self):
        WiFiSettings.objects.filter(hotel=self.hotel).update(
            default_guest_profile=None
        )
        folio = self.make_folio()

        voucher = create_room_stay_wifi_voucher(folio=folio)

        self.assertIsNone(voucher)
        self.assertFalse(WiFiVoucher.objects.filter(folio=folio).exists())

    def test_inactive_default_profile_means_no_automatic_voucher(self):
        self.profile.is_active = False
        self.profile.save(update_fields=["is_active"])
        folio = self.make_folio()

        voucher = create_room_stay_wifi_voucher(folio=folio)

        self.assertIsNone(voucher)
        self.assertFalse(WiFiVoucher.objects.filter(folio=folio).exists())

    def test_stay_extension_updates_active_voucher_expiry(self):
        folio = self.make_folio()
        voucher = create_room_stay_wifi_voucher(folio=folio)
        new_checkout = timezone.now() + timedelta(days=5)
        folio.check_out_at = new_checkout
        folio.save(update_fields=["check_out_at"])

        result = extend_room_stay_wifi_voucher(folio=folio)

        voucher.refresh_from_db()
        self.assertEqual(result.pk, voucher.pk)
        self.assertEqual(voucher.valid_until, new_checkout)
        self.assertEqual(voucher.status, "ACTIVE")

    def test_extension_does_not_reactivate_or_extend_revoked_voucher(self):
        folio = self.make_folio()
        voucher = create_room_stay_wifi_voucher(folio=folio)
        original_expiry = voucher.valid_until
        voucher.status = "REVOKED"
        voucher.save(update_fields=["status"])
        folio.check_out_at = timezone.now() + timedelta(days=7)
        folio.save(update_fields=["check_out_at"])

        result = extend_room_stay_wifi_voucher(folio=folio)

        voucher.refresh_from_db()
        self.assertEqual(result.pk, voucher.pk)
        self.assertEqual(voucher.status, "REVOKED")
        self.assertEqual(voucher.valid_until, original_expiry)

    def test_checkout_revokes_voucher_and_terminates_active_sessions(self):
        folio = self.make_folio()
        voucher = create_room_stay_wifi_voucher(folio=folio)
        session = WiFiSession.objects.create(
            hotel=self.hotel,
            voucher=voucher,
            username=voucher.code,
            started_at=timezone.now(),
            status="ACTIVE",
        )

        result = revoke_room_stay_wifi_voucher(
            folio=folio,
            hotel=self.hotel,
        )

        voucher.refresh_from_db()
        session.refresh_from_db()
        self.assertEqual(voucher.status, "REVOKED")
        self.assertEqual(session.status, "TERMINATED")
        self.assertIsNotNone(session.ended_at)
        self.assertEqual(result["sessions_terminated"], 1)

    def test_checkout_without_voucher_is_safe(self):
        folio = self.make_folio()

        result = revoke_room_stay_wifi_voucher(
            folio=folio,
            hotel=self.hotel,
        )

        self.assertIsNone(result["voucher"])
        self.assertEqual(result["sessions_terminated"], 0)

from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, SimpleTestCase


class CaptivePortalDesignerAccessTests(SimpleTestCase):
    def setUp(self):
        self.request = RequestFactory().get("/wifi/portal-designer/")
        self.view = __import__("wifi.views", fromlist=["portal_designer"]).portal_designer

    def assert_role_denied(self, role):
        self.request.user = SimpleNamespace(
            is_authenticated=True,
            is_active=True,
            role=role,
        )
        with self.assertRaises(PermissionDenied):
            self.view(self.request)

    def test_frontdesk_and_operational_roles_cannot_open_designer_directly(self):
        for role in (
            "FRONTDESK",
            "RESTAURANT",
            "STORE",
            "KITCHEN",
            "HOUSEKEEPING",
            "MAINTENANCE",
            "LAUNDRY",
            "GYM",
            "SALON",
            "BOUTIQUE",
            "SECURITY",
            "HR",
        ):
            with self.subTest(role=role):
                self.assert_role_denied(role)

    def test_general_manager_and_chief_accountant_cannot_open_designer(self):
        for role in ("GENERAL_MANAGER", "CHIEF_ACCOUNTANT", "ACCOUNTANT"):
            with self.subTest(role=role):
                self.assert_role_denied(role)



from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from wifi.forms import WiFiPortalDesignForm


class WiFiPortalDesignFormValidationTests(SimpleTestCase):
    def base_data(self, **overrides):
        data = {
            "brand_name": "CCH Kano",
            "welcome_heading": "Welcome home",
            "welcome_message": "Enjoy your stay.",
            "voucher_label": "Enter voucher",
            "connect_button_text": "Connect now",
            "assistance_message": "Contact reception.",
            "footer_text": "City Center Hotels",
            "logo_url": "https://example.com/logo.png",
            "primary_color": "#C99A4E",
            "background_color": "#241D16",
            "is_published": "on",
        }
        data.update(overrides)
        return data

    def test_valid_branding_and_external_logo_url_are_accepted(self):
        form = WiFiPortalDesignForm(data=self.base_data())
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["brand_name"], "CCH Kano")
        self.assertTrue(form.cleaned_data["is_published"])

    def test_svg_logo_is_rejected(self):
        form = WiFiPortalDesignForm(
            data=self.base_data(),
            files={"logo_image": SimpleUploadedFile(
                "logo.svg", b"<svg></svg>", content_type="image/svg+xml"
            )},
        )
        self.assertFalse(form.is_valid())
        self.assertIn("logo_image", form.errors)

    def test_logo_over_two_mb_is_rejected(self):
        form = WiFiPortalDesignForm(
            data=self.base_data(),
            files={"logo_image": SimpleUploadedFile(
                "large.png", b"x" * (2 * 1024 * 1024 + 1),
                content_type="image/png",
            )},
        )
        self.assertFalse(form.is_valid())
        self.assertIn("logo_image", form.errors)

    def test_external_url_replaces_an_existing_uploaded_logo(self):
        design = WiFiPortalDesign(
            hotel_id=1,
            logo_image="wifi/portal_logos/existing.png",
        )
        form = WiFiPortalDesignForm(
            data=self.base_data(logo_url="https://example.com/new-logo.png"),
            instance=design,
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertIsNone(form.cleaned_data["logo_image"])
        self.assertEqual(
            form.cleaned_data["logo_url"],
            "https://example.com/new-logo.png",
        )

    def test_new_uploaded_logo_replaces_external_url(self):
        import struct
        import zlib

        def png_chunk(kind, data):
            payload = kind + data
            return (
                struct.pack(">I", len(data))
                + payload
                + struct.pack(">I", zlib.crc32(payload) & 0xFFFFFFFF)
            )

        png_bytes = (
            b"\x89PNG\r\n\x1a\n"
            + png_chunk(b"IHDR", struct.pack(">2I5B", 1, 1, 8, 2, 0, 0, 0))
            + png_chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00"))
            + png_chunk(b"IEND", b"")
        )
        form = WiFiPortalDesignForm(
            data=self.base_data(logo_url="https://example.com/old-logo.png"),
            files={"logo_image": SimpleUploadedFile(
                "new-logo.png", png_bytes, content_type="image/png"
            )},
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["logo_url"], "")
        self.assertEqual(form.cleaned_data["logo_image"].name, "new-logo.png")


from django.urls import reverse
from accounts.models import User
from wifi.models import WiFiPortalDesign


class CaptivePortalDesignerSaveWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organization = Organization.objects.create(
            name="Portal Designer Test Organization"
        )
        cls.hotel_one = Hotel.objects.create(
            organization=cls.organization,
            name="Portal Designer Hotel One",
        )
        cls.hotel_two = Hotel.objects.create(
            organization=cls.organization,
            name="Portal Designer Hotel Two",
        )
        cls.manager = User.objects.create_user(
            username="portal_designer_manager",
            password="test-password",
            role="MANAGER",
            hotel=cls.hotel_one,
        )

    def portal_data(self, **overrides):
        data = {
            "brand_name": "CCH Custom",
            "welcome_heading": "Welcome to our hotel",
            "welcome_message": "Enjoy your stay with us.",
            "voucher_label": "Your voucher code",
            "connect_button_text": "Connect securely",
            "assistance_message": "Please contact reception.",
            "footer_text": "City Center Hotels",
            "logo_url": "https://example.com/cch-logo.png",
            "primary_color": "#B98742",
            "background_color": "#211A14",
            "is_published": "on",
        }
        data.update(overrides)
        return data

    def test_manager_can_save_and_reopen_hotel_portal_branding(self):
        self.client.force_login(self.manager)
        response = self.client.post(
            reverse("wifi:portal_designer"),
            self.portal_data(),
        )
        self.assertEqual(response.status_code, 302)

        design = WiFiPortalDesign.objects.get(hotel=self.hotel_one)
        self.assertEqual(design.brand_name, "CCH Custom")
        self.assertEqual(design.welcome_heading, "Welcome to our hotel")
        self.assertEqual(design.logo_url, "https://example.com/cch-logo.png")
        self.assertEqual(design.primary_color, "#B98742")
        self.assertEqual(design.background_color, "#211A14")
        self.assertTrue(design.is_published)

        response = self.client.get(reverse("wifi:portal_designer"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "CCH Custom")
        self.assertContains(response, "Welcome to our hotel")

    def test_design_is_scoped_to_the_managers_hotel(self):
        self.client.force_login(self.manager)
        self.client.post(
            reverse("wifi:portal_designer"),
            self.portal_data(brand_name="Hotel One Branding"),
        )

        first_design = WiFiPortalDesign.objects.get(hotel=self.hotel_one)
        second_design, created = WiFiPortalDesign.objects.get_or_create(
            hotel=self.hotel_two
        )
        second_design.brand_name = "Hotel Two Branding"
        second_design.save()

        first_design.refresh_from_db()
        second_design.refresh_from_db()
        self.assertEqual(first_design.brand_name, "Hotel One Branding")
        self.assertEqual(second_design.brand_name, "Hotel Two Branding")
        self.assertEqual(
            WiFiPortalDesign.objects.filter(
                hotel__in=[self.hotel_one, self.hotel_two]
            ).count(),
            2,
        )

    def test_design_approval_does_not_claim_router_deployment(self):
        self.client.force_login(self.manager)
        self.client.post(
            reverse("wifi:portal_designer"),
            self.portal_data(is_published="on"),
        )
        design = WiFiPortalDesign.objects.get(hotel=self.hotel_one)
        self.assertTrue(design.is_published)
        self.assertFalse(hasattr(design, "router_deployed_at"))

    def test_uploaded_logo_is_persisted_and_served_after_reopening_designer(self):
        from io import BytesIO
        from tempfile import TemporaryDirectory
        from PIL import Image
        from django.test import override_settings

        image_buffer = BytesIO()
        Image.new("RGB", (2, 2), color=(185, 135, 66)).save(
            image_buffer, format="PNG"
        )
        image_buffer.seek(0)
        uploaded_logo = SimpleUploadedFile(
            "cch-test-logo.png",
            image_buffer.read(),
            content_type="image/png",
        )

        self.client.force_login(self.manager)
        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                post_data = self.portal_data(logo_url="")
                post_data["logo_image"] = uploaded_logo
                response = self.client.post(
                    reverse("wifi:portal_designer"),
                    post_data,
                )
                self.assertEqual(response.status_code, 302)

                design = WiFiPortalDesign.objects.get(hotel=self.hotel_one)
                self.assertTrue(design.logo_image.name)
                self.assertTrue(design.logo_image.storage.exists(design.logo_image.name))

                response = self.client.get(reverse("wifi:portal_designer"))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, design.logo_image.url)

from unittest.mock import patch
from django.test import SimpleTestCase
from wifi.services.development import DevelopmentWiFiBackend
from wifi.services.mikrotik import MikroTikWiFiBackend
from wifi.services.provisioning import get_wifi_backend


class WiFiBackendSelectionTests(SimpleTestCase):
    @patch.dict("os.environ", {}, clear=True)
    def test_development_backend_remains_the_default(self):
        self.assertIsInstance(get_wifi_backend(), DevelopmentWiFiBackend)

    @patch.dict("os.environ", {"WIFI_BACKEND": "mikrotik"})
    @patch("wifi.services.provisioning.MikroTikWiFiBackend")
    def test_mikrotik_backend_can_be_selected_explicitly(self, backend_class):
        backend_class.return_value = object()
        self.assertIs(get_wifi_backend(), backend_class.return_value)
        backend_class.assert_called_once_with()

    @patch.dict("os.environ", {"WIFI_BACKEND": "unknown"})
    def test_unknown_backend_fails_closed(self):
        with self.assertRaisesMessage(RuntimeError, "Unsupported WIFI_BACKEND"):
            get_wifi_backend()

    @patch.dict("os.environ", {"WIFI_BACKEND": "mikrotik"}, clear=True)
    def test_mikrotik_backend_requires_connection_credentials(self):
        from django.core.exceptions import ImproperlyConfigured

        with self.assertRaisesMessage(ImproperlyConfigured, "CCH_MIKROTIK_HOST"):
            MikroTikWiFiBackend()


from unittest.mock import Mock, patch


class RoomStayWiFiRouterSyncTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organization = Organization.objects.create(name="Router Sync Test Org")
        cls.hotel = Hotel.objects.create(
            organization=cls.organization, name="Router Sync Test Hotel"
        )
        cls.profile = WiFiProfile.objects.create(
            hotel=cls.hotel, name="Guest", download_speed_mbps=20,
            upload_speed_mbps=10, max_devices=2, is_active=True,
        )
        WiFiSettings.objects.create(
            hotel=cls.hotel, default_guest_profile=cls.profile
        )

    def make_folio(self):
        return Folio.objects.create(
            hotel=self.hotel, folio_type="ROOM",
            check_out_at=timezone.now() + timedelta(days=2),
        )

    @patch("wifi.services.provisioning.get_wifi_backend")
    def test_room_voucher_creation_provisions_router_user(self, get_backend):
        backend = Mock()
        get_backend.return_value = backend
        voucher = create_room_stay_wifi_voucher(folio=self.make_folio())
        backend.create_voucher.assert_called_once_with(voucher)

    @patch("wifi.services.provisioning.get_wifi_backend")
    def test_stay_extension_updates_router_user(self, get_backend):
        backend = Mock()
        get_backend.return_value = backend
        folio = self.make_folio()
        voucher = create_room_stay_wifi_voucher(folio=folio)
        backend.create_voucher.assert_called_once_with(voucher)
        backend.reset_mock()

        folio.check_out_at = timezone.now() + timedelta(days=5)
        folio.save(update_fields=["check_out_at"])
        extend_room_stay_wifi_voucher(folio=folio)

        backend.update_voucher.assert_called_once_with(voucher)

    @patch("wifi.services.provisioning.get_wifi_backend")
    def test_checkout_revokes_router_user(self, get_backend):
        backend = Mock()
        get_backend.return_value = backend
        folio = self.make_folio()
        voucher = create_room_stay_wifi_voucher(folio=folio)
        backend.reset_mock()

        revoke_room_stay_wifi_voucher(folio=folio, hotel=self.hotel)

        backend.revoke_voucher.assert_called_once_with(voucher)


class WiFiVoucherCalendarExpiryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.organization = Organization.objects.create(name="Expiry Test Org")
        cls.hotel = Hotel.objects.create(
            organization=cls.organization, name="Expiry Test Hotel"
        )
        cls.profile = WiFiProfile.objects.create(
            hotel=cls.hotel, name="Guest", download_speed_mbps=20,
            upload_speed_mbps=10, max_devices=2, is_active=True,
        )
        WiFiSettings.objects.create(
            hotel=cls.hotel, default_guest_profile=cls.profile
        )

    def test_due_voucher_is_expired_and_router_user_revoked(self):
        from unittest.mock import Mock, patch
        from wifi.services.vouchers import expire_due_wifi_vouchers

        folio = Folio.objects.create(
            hotel=self.hotel, folio_type="ROOM",
            check_out_at=timezone.now() + timedelta(days=1),
        )
        voucher = create_room_stay_wifi_voucher(folio=folio)
        now = timezone.now()
        WiFiVoucher.objects.filter(pk=voucher.pk).update(
            valid_until=now - timedelta(seconds=1)
        )
        session = WiFiSession.objects.create(
            hotel=self.hotel, voucher=voucher, username=voucher.code,
            started_at=now - timedelta(minutes=10), status="ACTIVE",
        )
        backend = Mock()
        with patch("wifi.services.provisioning.get_wifi_backend", return_value=backend):
            self.assertEqual(expire_due_wifi_vouchers(now=now), 1)
            self.assertEqual(expire_due_wifi_vouchers(now=now), 0)

        voucher.refresh_from_db()
        session.refresh_from_db()
        self.assertEqual(voucher.status, "EXPIRED")
        self.assertEqual(session.status, "EXPIRED")
        self.assertIsNotNone(session.ended_at)
        backend.revoke_voucher.assert_called_once_with(voucher)

    def test_future_voucher_is_not_expired(self):
        from wifi.services.vouchers import expire_due_wifi_vouchers

        folio = Folio.objects.create(
            hotel=self.hotel, folio_type="ROOM",
            check_out_at=timezone.now() + timedelta(days=1),
        )
        voucher = create_room_stay_wifi_voucher(folio=folio)

        self.assertEqual(expire_due_wifi_vouchers(), 0)
        voucher.refresh_from_db()
        self.assertEqual(voucher.status, "ACTIVE")
