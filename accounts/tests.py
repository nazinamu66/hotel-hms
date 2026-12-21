from types import SimpleNamespace

from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TestCase

from accounts.decorators import role_required
from accounts.forms import UserCreateForm
from accounts.models import User


class RoleRequiredTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def make_user(self, *, authenticated=True, active=True, role="MANAGER"):
        return SimpleNamespace(
            is_authenticated=authenticated,
            is_active=active,
            role=role,
        )

    def test_unauthenticated_user_is_redirected_to_login(self):
        @role_required("MANAGER")
        def protected_view(request):
            return HttpResponse("ok")

        request = self.factory.get("/protected/")
        request.user = self.make_user(authenticated=False)

        response = protected_view(request)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, "/accounts/login/")

    def test_disallowed_role_is_forbidden(self):
        @role_required("MANAGER")
        def protected_view(request):
            return HttpResponse("ok")

        request = self.factory.get("/protected/")
        request.user = self.make_user(role="KITCHEN")

        with self.assertRaises(PermissionDenied):
            protected_view(request)

    def test_inactive_user_is_forbidden(self):
        @role_required("MANAGER")
        def protected_view(request):
            return HttpResponse("ok")

        request = self.factory.get("/protected/")
        request.user = self.make_user(active=False)

        with self.assertRaises(PermissionDenied):
            protected_view(request)

    def test_allowed_role_can_access_view(self):
        @role_required("MANAGER", "DIRECTOR")
        def protected_view(request):
            return HttpResponse("ok")

        request = self.factory.get("/protected/")
        request.user = self.make_user(role="DIRECTOR")

        response = protected_view(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"ok")

    def test_decorator_preserves_view_metadata(self):
        def original_view(request):
            """Original view docstring."""
            return HttpResponse("ok")

        wrapped = role_required("MANAGER")(original_view)

        self.assertEqual(wrapped.__name__, "original_view")
        self.assertEqual(wrapped.__doc__, "Original view docstring.")


from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from inventory.models import Hotel, Organization


User = get_user_model()


class FirstRunBootstrapTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="first-run-superuser",
            password="test-password",
            is_superuser=True,
            is_staff=True,
            role="FRONTDESK",
        )
        self.client.force_login(self.admin)

    def test_superuser_is_sent_to_first_run_bootstrap_on_empty_install(self):
        response = self.client.get(reverse("role_redirect"))

        self.assertRedirects(
            response,
            reverse("first_run_bootstrap"),
            fetch_redirect_response=False,
        )

    def test_bootstrap_activates_existing_superuser_as_director_without_recreating_account(self):
        response = self.client.post(reverse("first_run_bootstrap"))

        self.admin.refresh_from_db()
        self.assertRedirects(
            response,
            reverse("initial_setup"),
            fetch_redirect_response=False,
        )
        self.assertEqual(self.admin.role, "DIRECTOR")
        self.assertTrue(self.admin.is_superuser)
        self.assertEqual(User.objects.count(), 1)

    def test_activated_director_can_open_initial_setup(self):
        self.client.post(reverse("first_run_bootstrap"))

        response = self.client.get(reverse("initial_setup"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Organization")

    def test_activated_director_is_routed_to_initial_setup(self):
        self.client.post(reverse("first_run_bootstrap"))

        response = self.client.get(reverse("role_redirect"))

        self.assertRedirects(
            response,
            reverse("initial_setup"),
            fetch_redirect_response=False,
        )

    def test_all_six_onboarding_steps_render_for_first_director(self):
        self.client.post(reverse("first_run_bootstrap"))
        session = self.client.session
        session["initial_setup"] = {
            "organization": {"organization_name": "Demo Organization"},
            "hotel": {
                "hotel_name": "Demo Hotel",
                "address": "123 Test Street",
                "city": "Kano",
                "state": "Kano",
                "country": "Nigeria",
                "phone": "08000000000",
                "email": "",
                "website": "",
                "tax_number": "",
                "currency": "₦",
            },
            "features": ["FRONTDESK", "HOUSEKEEPING"],
            "departments_confirmed": True,
            "accounting_confirmed": True,
        }
        session.save()

        for step in range(1, 7):
            with self.subTest(step=step):
                response = self.client.get(
                    reverse("initial_setup"),
                    {"step": step},
                )
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, f"Step {step} of 6")

    def test_non_superuser_cannot_use_first_run_bootstrap(self):
        ordinary_user = User.objects.create_user(
            username="ordinary-user",
            password="test-password",
            role="FRONTDESK",
        )
        self.client.force_login(ordinary_user)

        response = self.client.get(reverse("first_run_bootstrap"))

        self.assertEqual(response.status_code, 403)

    def test_bootstrap_is_unavailable_after_organization_exists(self):
        organization = Organization.objects.create(name="Existing Organization")
        Hotel.objects.create(
            organization=organization,
            name="Existing Hotel",
        )

        response = self.client.get(reverse("first_run_bootstrap"))

        self.assertRedirects(
            response,
            reverse("role_redirect"),
            fetch_redirect_response=False,
        )


class RoleDashboardRoutingTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Dashboard Routing Organization",
        )
        self.hotel = Hotel.objects.create(
            organization=self.organization,
            name="Dashboard Routing Hotel",
        )

    def login_as(self, role):
        user = User.objects.create_user(
            username=f"routing-{role.lower()}",
            password="test-password",
            role=role,
            organization=self.organization if role == "DIRECTOR" else None,
            hotel=self.hotel if role in {"MANAGER", "ACCOUNTANT"} else None,
        )
        if role == "GENERAL_MANAGER":
            user.assigned_hotels.add(self.hotel)
        self.client.force_login(user)
        return user

    def test_director_is_routed_to_executive_overview(self):
        self.login_as("DIRECTOR")
        response = self.client.get(reverse("role_redirect"))
        self.assertRedirects(
            response,
            reverse("management_overview"),
            fetch_redirect_response=False,
        )

    def test_general_manager_is_routed_to_executive_overview(self):
        self.login_as("GENERAL_MANAGER")
        response = self.client.get(reverse("role_redirect"))
        self.assertRedirects(
            response,
            reverse("management_overview"),
            fetch_redirect_response=False,
        )

    def test_manager_remains_on_hotel_dashboard(self):
        self.login_as("MANAGER")
        response = self.client.get(reverse("role_redirect"))
        self.assertRedirects(
            response,
            reverse("hotel_dashboard"),
            fetch_redirect_response=False,
        )

    def test_accountant_remains_on_hotel_dashboard(self):
        self.login_as("ACCOUNTANT")
        response = self.client.get(reverse("role_redirect"))
        self.assertRedirects(
            response,
            reverse("hotel_dashboard"),
            fetch_redirect_response=False,
        )


from accounts.permissions import creatable_roles

class UserManagementPolicyTests(TestCase):
    def test_role_creation_policy(self):
        roles = {value for value, _label in User.ROLE_CHOICES}
        self.assertEqual(creatable_roles("ADMIN", roles), roles)
        self.assertNotIn("ADMIN", creatable_roles("DIRECTOR", roles))
        manager = creatable_roles("MANAGER", roles)
        self.assertTrue({"ACCOUNTANT", "HR"}.issubset(manager))
        self.assertTrue({"MANAGER", "GENERAL_MANAGER", "CHIEF_ACCOUNTANT", "ADMIN", "DIRECTOR"}.isdisjoint(manager))
        hr = creatable_roles("HR", roles)
        self.assertIn("ACCOUNTANT", hr)
        self.assertTrue({"HR", "MANAGER", "GENERAL_MANAGER", "CHIEF_ACCOUNTANT", "ADMIN", "DIRECTOR"}.isdisjoint(hr))


class UserEditPasswordPreservationTests(TestCase):
    def setUp(self):
        self.actor = User.objects.create_user(
            username="account-admin",
            password="AdminPassword123!",
            role="ADMIN",
            email="admin@example.com",
        )
        self.target = User.objects.create_user(
            username="restaurant-user",
            password="OriginalPassword123!",
            role="ADMIN",
            email="staff@example.com",
        )

    def form_data(self, password=""):
        return {
            "username": self.target.username,
            "email": self.target.email,
            "role": "ADMIN",
            "organization": "",
            "hotel": "",
            "assigned_hotels": [],
            "department": "",
            "is_department_head": "",
            "password": password,
        }

    def test_edit_without_password_preserves_existing_password_hash(self):
        original_hash = self.target.password
        form = UserCreateForm(
            data=self.form_data(),
            instance=self.target,
            actor=self.actor,
        )
        self.assertTrue(form.is_valid(), form.errors)
        updated = form.save()
        self.assertEqual(updated.password, original_hash)
        self.assertTrue(updated.check_password("OriginalPassword123!"))

    def test_edit_with_password_replaces_existing_password(self):
        form = UserCreateForm(
            data=self.form_data(password="ReplacementPassword123!"),
            instance=self.target,
            actor=self.actor,
        )
        self.assertTrue(form.is_valid(), form.errors)
        updated = form.save()
        self.assertTrue(updated.check_password("ReplacementPassword123!"))
        self.assertFalse(updated.check_password("OriginalPassword123!"))
        self.assertTrue(updated.must_change_password)
