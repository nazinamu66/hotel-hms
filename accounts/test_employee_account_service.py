from datetime import date

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase

from accounts.models import User
from accounts.services.employee_accounts import link_employee_account
from inventory.models import Department, Hotel, Organization
from personnel.models import EmployeeProfile


class EmployeeAccountLinkingServiceTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(name="Account Linking Org")
        self.hotel = Hotel.objects.create(name="Account Linking Hotel", organization=self.organization)
        # Hotel creation provisions its standard departments. Reuse those
        # records rather than attempting to create duplicate hotel/name pairs.
        self.frontdesk = Department.objects.get(
            hotel=self.hotel, department_type="FRONTDESK",
        )
        self.housekeeping = Department.objects.get(
            hotel=self.hotel, department_type="HOUSEKEEPING",
        )
        self.admin = User.objects.create_user(
            username="link-admin", password="original-password", role="ADMIN",
        )
        self.director = User.objects.create_user(
            username="link-director", password="director-password",
            role="DIRECTOR", organization=self.organization,
        )
        self.employee = self.make_employee("Amina", "Bello", self.frontdesk)
        self.frontdesk_user = User.objects.create_user(
            username="amina-login", password="original-password",
            role="FRONTDESK", department=self.frontdesk, first_name="Amina", last_name="Bello",
        )

    def make_employee(self, first, last, department, **kwargs):
        hotel = kwargs.pop("hotel", self.hotel)
        return EmployeeProfile.objects.create(
            hotel=hotel, department=department,
            first_name=first, last_name=last, job_title="Staff member",
            hire_date=date(2024, 1, 1),
            created_by=self.admin if hasattr(self, "admin") else User.objects.create_user(
                username="bootstrap-hr", password="test", role="ADMIN",
            ),
            updated_by=self.admin if hasattr(self, "admin") else User.objects.get(username="bootstrap-hr"),
            **kwargs,
        )

    def test_admin_can_link_matching_existing_account_without_changing_credentials(self):
        old_password = self.frontdesk_user.password
        linked = link_employee_account(employee=self.employee, user=self.frontdesk_user, actor=self.admin)
        self.employee.refresh_from_db()
        self.frontdesk_user.refresh_from_db()
        self.assertEqual(linked.pk, self.employee.pk)
        self.assertEqual(self.employee.linked_user_id, self.frontdesk_user.pk)
        self.assertEqual(self.frontdesk_user.password, old_password)
        self.assertFalse(self.frontdesk_user.must_change_password)

    def test_director_can_link_employee_in_own_organization(self):
        linked = link_employee_account(employee=self.employee, user=self.frontdesk_user, actor=self.director)
        self.assertEqual(linked.linked_user_id, self.frontdesk_user.pk)

    def test_director_cannot_link_employee_in_another_organization(self):
        other_org = Organization.objects.create(name="Other Account Org")
        other_hotel = Hotel.objects.create(name="Other Account Hotel", organization=other_org)
        other_department = Department.objects.get(
            hotel=other_hotel, department_type="FRONTDESK",
        )
        employee = self.make_employee("Other", "Employee", other_department, hotel=other_hotel)
        other_user = User.objects.create_user(
            username="other-account", password="test", role="FRONTDESK", department=other_department,
        )
        with self.assertRaises(PermissionDenied):
            link_employee_account(employee=employee, user=other_user, actor=self.director)

    def test_non_admin_or_director_cannot_link_accounts(self):
        manager = User.objects.create_user(
            username="ordinary-manager", password="test", role="MANAGER", hotel=self.hotel,
        )
        with self.assertRaises(PermissionDenied):
            link_employee_account(employee=self.employee, user=self.frontdesk_user, actor=manager)

    def test_wrong_department_is_rejected(self):
        wrong_user = User.objects.create_user(
            username="wrong-department", password="test",
            role="HOUSEKEEPING", department=self.housekeeping,
        )
        with self.assertRaises(ValidationError):
            link_employee_account(employee=self.employee, user=wrong_user, actor=self.admin)
        self.employee.refresh_from_db()
        self.assertIsNone(self.employee.linked_user_id)

    def test_account_already_linked_to_another_employee_is_rejected(self):
        other_employee = self.make_employee("Other", "Frontdesk", self.frontdesk)
        other_employee.linked_user = self.frontdesk_user
        other_employee.save(update_fields=["linked_user"])
        with self.assertRaises(ValidationError):
            link_employee_account(employee=self.employee, user=self.frontdesk_user, actor=self.admin)

    def test_employee_cannot_receive_a_second_account(self):
        existing = User.objects.create_user(
            username="already-linked", password="test",
            role="FRONTDESK", department=self.frontdesk,
        )
        self.employee.linked_user = existing
        self.employee.save(update_fields=["linked_user"])
        with self.assertRaises(ValidationError):
            link_employee_account(employee=self.employee, user=self.frontdesk_user, actor=self.admin)

    def test_inactive_employee_cannot_be_linked(self):
        self.employee.employment_status = EmployeeProfile.TERMINATED
        self.employee.save(update_fields=["employment_status"])
        with self.assertRaises(ValidationError):
            link_employee_account(employee=self.employee, user=self.frontdesk_user, actor=self.admin)

    def test_organization_level_account_is_rejected(self):
        executive = User.objects.create_user(
            username="executive-account", password="test",
            role="GENERAL_MANAGER", organization=self.organization,
        )
        with self.assertRaises(ValidationError):
            link_employee_account(employee=self.employee, user=executive, actor=self.admin)

    def test_hotel_level_manager_can_only_link_to_departmentless_employee(self):
        manager_employee = self.make_employee("Hotel", "Manager", None)
        manager_user = User.objects.create_user(
            username="hotel-manager-account", password="test", role="MANAGER", hotel=self.hotel,
        )
        linked = link_employee_account(employee=manager_employee, user=manager_user, actor=self.admin)
        self.assertEqual(linked.linked_user_id, manager_user.pk)

    def test_manager_account_is_rejected_for_department_employee(self):
        manager_user = User.objects.create_user(
            username="manager-for-dept", password="test", role="MANAGER", hotel=self.hotel,
        )
        with self.assertRaises(ValidationError):
            link_employee_account(employee=self.employee, user=manager_user, actor=self.admin)
