from datetime import date

from django.conf import settings

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse

from accounts.models import User
from accounts.services.employee_accounts import (
    create_employee_account,
    eligible_employee_account_roles,
)
from inventory.models import Department, Hotel, Organization
from personnel.models import EmployeeProfile


class EmployeeAccountProvisioningServiceTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(name="Provisioning Org")
        self.hotel = Hotel.objects.create(
            name="Provisioning Hotel",
            organization=self.organization,
        )
        self.frontdesk = Department.objects.get(
            hotel=self.hotel,
            department_type="FRONTDESK",
        )
        self.hr_department = Department.objects.get(
            hotel=self.hotel,
            department_type="HUMAN_RESOURCES",
        )
        self.admin = User.objects.create_user(
            username="provision-admin",
            password="admin-password",
            role="ADMIN",
        )
        self.director = User.objects.create_user(
            username="provision-director",
            password="director-password",
            role="DIRECTOR",
            organization=self.organization,
        )
        self.hr_head = User.objects.create_user(
            username="provision-hr-head",
            password="hr-password",
            role="HR",
            department=self.hr_department,
            is_department_head=True,
        )
        self.employee = self.make_employee(
            "Amina", "Bello", department=self.frontdesk,
        )

    def make_employee(self, first_name, last_name, *, department):
        return EmployeeProfile.objects.create(
            hotel=self.hotel,
            department=department,
            first_name=first_name,
            last_name=last_name,
            personal_email=f"{first_name.lower()}@example.com",
            phone="08012345678",
            job_title="Staff member",
            hire_date=date(2024, 1, 1),
            created_by=self.admin,
            updated_by=self.admin,
        )

    def test_admin_can_provision_active_employee_with_temporary_password(self):
        employee, user, temporary_password = create_employee_account(
            employee=self.employee,
            username="amina.bello",
            role="FRONTDESK",
            actor=self.admin,
        )

        self.employee.refresh_from_db()
        user.refresh_from_db()
        self.assertEqual(employee.linked_user_id, user.pk)
        self.assertEqual(self.employee.linked_user_id, user.pk)
        self.assertEqual(user.role, "FRONTDESK")
        self.assertEqual(user.department_id, self.frontdesk.pk)
        self.assertEqual(user.hotel_id, self.hotel.pk)
        self.assertEqual(user.first_name, "Amina")
        self.assertEqual(user.last_name, "Bello")
        self.assertEqual(user.email, "amina@example.com")
        self.assertTrue(user.is_active)
        self.assertTrue(user.must_change_password)
        self.assertTrue(user.check_password(temporary_password))
        self.assertNotEqual(user.password, temporary_password)
        self.assertEqual(temporary_password, settings.EMPLOYEE_ACCOUNT_DEFAULT_PASSWORD)
        self.assertEqual(self.employee.updated_by_id, self.admin.pk)


    def test_hr_head_can_provision_operational_accounts_across_departments(self):
        employee, user, temporary_password = create_employee_account(
            employee=self.employee,
            username="hr.created.frontdesk",
            role="FRONTDESK",
            actor=self.hr_head,
        )
        self.assertEqual(employee.linked_user_id, user.pk)
        self.assertTrue(user.check_password(settings.EMPLOYEE_ACCOUNT_DEFAULT_PASSWORD))
        self.assertEqual(temporary_password, settings.EMPLOYEE_ACCOUNT_DEFAULT_PASSWORD)
        self.assertTrue(user.must_change_password)

    def test_hr_head_cannot_provision_manager_account(self):
        employee = self.make_employee("Musa", "Manager", department=None)
        with self.assertRaises(ValidationError):
            create_employee_account(
                employee=employee,
                username="hr.manager",
                role="MANAGER",
                actor=self.hr_head,
            )
        self.assertFalse(User.objects.filter(username="hr.manager").exists())

    def test_hr_head_can_link_existing_operational_account_without_changing_password(self):
        from accounts.services.employee_accounts import link_employee_account

        existing = User.objects.create_user(
            username="hr.linked.existing",
            password="unchanged-password",
            role="FRONTDESK",
            department=self.frontdesk,
        )
        old_hash = existing.password
        linked = link_employee_account(
            employee=self.employee,
            user=existing,
            actor=self.hr_head,
        )
        existing.refresh_from_db()
        self.assertEqual(linked.linked_user_id, existing.pk)
        self.assertEqual(existing.password, old_hash)


    def test_hr_head_cannot_link_existing_manager_account(self):
        from accounts.services.employee_accounts import link_employee_account

        manager_employee = self.make_employee("Musa", "Manager", department=None)
        manager_user = User.objects.create_user(
            username="existing.manager",
            password="manager-password",
            role="MANAGER",
            hotel=self.hotel,
        )
        with self.assertRaises(PermissionDenied):
            link_employee_account(
                employee=manager_employee,
                user=manager_user,
                actor=self.hr_head,
            )
        manager_employee.refresh_from_db()
        self.assertIsNone(manager_employee.linked_user_id)

    def test_director_can_provision_employee_in_own_organization(self):
        employee, user, _ = create_employee_account(
            employee=self.employee,
            username="director.provisioned",
            role="FRONTDESK",
            actor=self.director,
        )
        self.assertEqual(employee.linked_user_id, user.pk)

    def test_director_cannot_provision_employee_in_another_organization(self):
        other_org = Organization.objects.create(name="Other Provisioning Org")
        other_hotel = Hotel.objects.create(
            name="Other Provisioning Hotel",
            organization=other_org,
        )
        other_department = Department.objects.get(
            hotel=other_hotel,
            department_type="FRONTDESK",
        )
        employee = EmployeeProfile.objects.create(
            hotel=other_hotel,
            department=other_department,
            first_name="Other",
            last_name="Employee",
            job_title="Staff member",
            hire_date=date(2024, 1, 1),
            created_by=self.admin,
            updated_by=self.admin,
        )
        with self.assertRaises(PermissionDenied):
            create_employee_account(
                employee=employee,
                username="other.employee",
                role="FRONTDESK",
                actor=self.director,
            )
        self.assertFalse(User.objects.filter(username="other.employee").exists())

    def test_non_admin_or_director_cannot_provision_account(self):
        manager = User.objects.create_user(
            username="provision-manager",
            password="manager-password",
            role="MANAGER",
            hotel=self.hotel,
        )
        with self.assertRaises(PermissionDenied):
            create_employee_account(
                employee=self.employee,
                username="manager.provisioned",
                role="FRONTDESK",
                actor=manager,
            )

    def test_inactive_employee_cannot_receive_login(self):
        self.employee.employment_status = EmployeeProfile.SUSPENDED
        self.employee.save(update_fields=["employment_status"])
        with self.assertRaises(ValidationError):
            create_employee_account(
                employee=self.employee,
                username="suspended.employee",
                role="FRONTDESK",
                actor=self.admin,
            )
        self.assertFalse(User.objects.filter(username="suspended.employee").exists())

    def test_employee_cannot_receive_duplicate_login(self):
        existing = User.objects.create_user(
            username="already.linked",
            password="existing-password",
            role="FRONTDESK",
            department=self.frontdesk,
        )
        self.employee.linked_user = existing
        self.employee.save(update_fields=["linked_user"])
        with self.assertRaises(ValidationError):
            create_employee_account(
                employee=self.employee,
                username="second.login",
                role="FRONTDESK",
                actor=self.admin,
            )
        self.assertFalse(User.objects.filter(username="second.login").exists())

    def test_role_must_match_employee_department(self):
        with self.assertRaises(ValidationError):
            create_employee_account(
                employee=self.employee,
                username="wrong.role",
                role="HOUSEKEEPING",
                actor=self.admin,
            )
        self.assertFalse(User.objects.filter(username="wrong.role").exists())

    def test_departmentless_employee_can_receive_hotel_level_role(self):
        employee = self.make_employee(
            "Musa", "Manager", department=None,
        )
        linked_employee, user, _ = create_employee_account(
            employee=employee,
            username="musa.manager",
            role="MANAGER",
            actor=self.admin,
        )
        self.assertEqual(linked_employee.linked_user_id, user.pk)
        self.assertEqual(user.hotel_id, self.hotel.pk)
        self.assertIsNone(user.department_id)

    def test_departmentless_employee_roles_are_only_hotel_level_roles(self):
        roles = dict(eligible_employee_account_roles(
            self.make_employee("Hauwa", "Accountant", department=None),
        ))
        self.assertEqual(set(roles), {"MANAGER", "ACCOUNTANT"})

    def test_employee_department_gets_only_matching_supported_role(self):
        roles = dict(eligible_employee_account_roles(self.employee))
        self.assertEqual(set(roles), {"FRONTDESK"})


class EmployeeAccountProvisioningViewTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(name="Provisioning View Org")
        self.hotel = Hotel.objects.create(
            name="Provisioning View Hotel",
            organization=self.organization,
        )
        self.department = Department.objects.get(
            hotel=self.hotel,
            department_type="FRONTDESK",
        )
        self.admin = User.objects.create_user(
            username="provision-view-admin",
            password="admin-password",
            role="ADMIN",
        )
        self.employee = EmployeeProfile.objects.create(
            hotel=self.hotel,
            department=self.department,
            first_name="Zainab",
            last_name="Yusuf",
            job_title="Receptionist",
            hire_date=date(2025, 1, 1),
            created_by=self.admin,
            updated_by=self.admin,
        )

    def test_admin_can_open_provisioning_form(self):
        self.client.force_login(self.admin)
        response = self.client.get(
            reverse("personnel:employee_account_provision", args=[self.employee.pk]),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Create HMS Login")
        self.assertContains(response, "FRONTDESK")

    def test_successful_provisioning_shows_temporary_password_once(self):
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("personnel:employee_account_provision", args=[self.employee.pk]),
            {"username": "zainab.yusuf", "role": "FRONTDESK"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Temporary password")
        self.assertContains(response, "must choose a new password")
        self.employee.refresh_from_db()
        self.assertIsNotNone(self.employee.linked_user_id)
        self.assertEqual(response["Cache-Control"], "private, no-store")


    def test_hr_head_can_open_and_submit_provisioning_form(self):
        hr_department = Department.objects.get(
            hotel=self.hotel, department_type="HUMAN_RESOURCES",
        )
        hr_head = User.objects.create_user(
            username="provision-view-hr-head",
            password="hr-password",
            role="HR",
            department=hr_department,
            is_department_head=True,
        )
        self.client.force_login(hr_head)
        response = self.client.post(
            reverse("personnel:employee_account_provision", args=[self.employee.pk]),
            {"username": "hr.zainab", "role": "FRONTDESK"},
        )
        self.assertEqual(response.status_code, 200)
        self.employee.refresh_from_db()
        self.assertIsNotNone(self.employee.linked_user_id)
        self.assertContains(response, settings.EMPLOYEE_ACCOUNT_DEFAULT_PASSWORD)


    def test_hr_head_can_reconcile_existing_account(self):
        hr_department = Department.objects.get(
            hotel=self.hotel, department_type="HUMAN_RESOURCES",
        )
        hr_head = User.objects.create_user(
            username="reconcile-hr-head",
            password="hr-password",
            role="HR",
            department=hr_department,
            is_department_head=True,
        )
        existing = User.objects.create_user(
            username="existing.zainab",
            password="existing-password",
            role="FRONTDESK",
            department=self.department,
        )
        old_hash = existing.password
        self.client.force_login(hr_head)
        response = self.client.post(
            reverse("personnel:account_reconciliation"),
            {"employee": self.employee.pk, "user": existing.pk},
        )
        self.assertEqual(response.status_code, 302)
        self.employee.refresh_from_db()
        existing.refresh_from_db()
        self.assertEqual(self.employee.linked_user_id, existing.pk)
        self.assertEqual(existing.password, old_hash)

    def test_hr_user_cannot_provision_login(self):
        hr_department = Department.objects.get(
            hotel=self.hotel,
            department_type="HUMAN_RESOURCES",
        )
        hr_user = User.objects.create_user(
            username="provision-hr",
            password="hr-password",
            role="HR",
            department=hr_department,
        )
        self.client.force_login(hr_user)
        response = self.client.get(
            reverse("personnel:employee_account_provision", args=[self.employee.pk]),
        )
        self.assertEqual(response.status_code, 403)
