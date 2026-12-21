from datetime import date, timedelta
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from inventory.models import Department, Hotel, Organization
from .models import EmployeeCleanupAudit, EmployeeProfile, LeaveRequest, RosterAssignment, RosterAuditEvent, RosterReconciliation, ShiftDefinition, WeeklyRoster
from .permissions import is_hr_head

User = get_user_model()


class PersonnelRosterTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Personnel Test Org")
        self.hotel = Hotel.objects.create(name="Personnel Test Hotel", organization=self.org)
        self.hr_department, _ = Department.objects.get_or_create(
            hotel=self.hotel, name="Human Resources",
            defaults={"code": "HR", "department_type": "HUMAN_RESOURCES"},
        )
        self.department, _ = Department.objects.get_or_create(
            hotel=self.hotel, name="Front Desk",
            defaults={"code": "FD", "department_type": "FRONTDESK"},
        )
        self.hr_head = User.objects.create_user(
            username="hr-head", password="test", role="HR",
            department=self.hr_department, is_department_head=True,
        )
        self.hod = User.objects.create_user(
            username="frontdesk-hod", password="test", role="FRONTDESK",
            department=self.department, is_department_head=True,
        )
        self.staff = [
            User.objects.create_user(
                username=f"frontdesk-{i}", password="test", role="FRONTDESK",
                department=self.department,
            ) for i in range(2)
        ]
        self.hod_profile = self.make_employee_profile(self.hod)
        self.staff_profiles = [self.make_employee_profile(user) for user in self.staff]
        self.morning = ShiftDefinition.objects.create(
            hotel=self.hotel, department=self.department, code="MORNING", name="Morning",
            start_time="08:00", end_time="15:00",
        )
        self.afternoon = ShiftDefinition.objects.create(
            hotel=self.hotel, department=self.department, code="AFTERNOON", name="Afternoon",
            start_time="15:00", end_time="20:00",
        )
        self.night = ShiftDefinition.objects.create(
            hotel=self.hotel, department=self.department, code="NIGHT", name="Night",
            start_time="20:00", end_time="08:00",
        )
        self.monday = date.today() - timedelta(days=date.today().weekday())

    def make_employee_profile(self, user):
        return EmployeeProfile.objects.create(
            hotel=self.hotel,
            department=self.department,
            linked_user=user,
            first_name=user.first_name or user.username,
            last_name=user.last_name or "Staff",
            job_title=user.get_role_display(),
            hire_date=date.today(),
            created_by=self.hr_head,
            updated_by=self.hr_head,
        )

    def make_roster(self):
        return WeeklyRoster.objects.create(
            hotel=self.hotel, department=self.department, week_start=self.monday,
            responsible_hod=self.hod, created_by=self.hod,
        )

    def fill_roster(self, roster):
        for employee in [self.hod_profile, *self.staff_profiles]:
            for offset in range(7):
                work_date = roster.week_start + timedelta(days=offset)
                if offset == 6:
                    RosterAssignment.objects.create(
                        roster=roster, employee=employee, work_date=work_date,
                        is_day_off=True,
                    )
                else:
                    shift = self.night if offset == 2 else self.morning
                    RosterAssignment.objects.create(
                        roster=roster, employee=employee, work_date=work_date,
                        shift=shift,
                    )

    def test_hr_head_is_identified_by_role_department_and_department_head_flag(self):
        from accounts.services.access import is_department_head
        self.assertTrue(is_hr_head(self.hr_head))
        self.assertFalse(self.hr_head.is_operational_staff)
        self.assertFalse(is_department_head(self.hr_head))
        ordinary_hr = User.objects.create_user(
            username="hr-clerk", password="test", role="HR",
            department=self.hr_department,
        )
        self.assertFalse(is_hr_head(ordinary_hr))

    def test_existing_user_form_can_create_hr_head_without_manager_role(self):
        from accounts.forms import UserCreateForm
        manager = User.objects.create_user(
            username="hotel-manager", password="test", role="MANAGER", hotel=self.hotel,
        )
        form = UserCreateForm(data={
            "username": "new-hr-head", "email": "", "role": "HR",
            "organization": "", "hotel": "", "assigned_hotels": "",
            "department": str(self.hr_department.pk),
            "is_department_head": "on", "password": "test-password",
        }, actor=manager)
        self.assertTrue(form.is_valid(), form.errors)
        created = form.save()
        self.assertEqual(created.role, "HR")
        self.assertTrue(is_hr_head(created))
        self.assertNotEqual(created.role, "MANAGER")

    def test_hr_role_cannot_be_assigned_to_another_department(self):
        from accounts.forms import UserCreateForm
        manager = User.objects.create_user(
            username="form-manager", password="test", role="MANAGER", hotel=self.hotel,
        )
        form = UserCreateForm(data={
            "username": "misassigned-hr", "email": "", "role": "HR",
            "organization": "", "hotel": "", "assigned_hotels": "",
            "department": str(self.department.pk), "password": "test-password",
        }, actor=manager)
        self.assertFalse(form.is_valid())
        self.assertIn("department", form.errors)

    def test_hr_role_uses_existing_department_scope_not_manager_scope(self):
        self.assertEqual(self.hr_head.department.hotel, self.hotel)
        self.assertEqual(self.hr_head.department, self.hr_department)
        from accounts.services.access import get_accessible_departments, get_accessible_hotels
        self.assertQuerySetEqual(get_accessible_hotels(self.hr_head), [self.hotel])
        self.assertQuerySetEqual(get_accessible_departments(self.hr_head), [self.hr_department])

    def test_ordinary_hr_staff_can_view_rosters_but_cannot_edit_or_approve(self):
        ordinary_hr = User.objects.create_user(
            username="hr-clerk-readonly", password="test", role="HR",
            department=self.hr_department,
        )
        roster = self.make_roster()
        self.client.force_login(ordinary_hr)
        self.assertEqual(self.client.get(reverse("personnel:dashboard")).status_code, 200)
        self.assertEqual(self.client.get(reverse("personnel:roster_detail", args=[roster.pk])).status_code, 200)
        self.assertEqual(self.client.post(reverse("personnel:roster_detail", args=[roster.pk]), {}).status_code, 403)
        roster.status = WeeklyRoster.SUBMITTED
        roster.save()
        self.assertEqual(self.client.post(reverse("personnel:roster_approve", args=[roster.pk])).status_code, 403)

    def test_department_head_can_create_roster_for_own_department(self):
        self.client.force_login(self.hod)
        response = self.client.post(reverse("personnel:roster_create"), {
            "department": self.department.pk,
            "week_start": self.monday.isoformat(),
            "responsible_hod": self.hod.pk,
        })
        self.assertEqual(response.status_code, 302)
        roster = WeeklyRoster.objects.get()
        self.assertEqual(roster.created_by, self.hod)
        self.assertEqual(roster.responsible_hod, self.hod)
        self.assertTrue(roster.audit_events.filter(event_type="CREATED").exists())

    def test_hr_head_can_create_shift_definition_for_assigned_hotel(self):
        self.client.force_login(self.hr_head)
        response = self.client.post(reverse("personnel:shifts"), {
            "department": self.department.pk,
            "code": "EVENING",
            "name": "Evening",
            "start_time": "15:00",
            "end_time": "23:00",
            "grace_minutes": "10",
            "is_active": "on",
        })
        self.assertEqual(response.status_code, 302)
        shift = ShiftDefinition.objects.get(code="EVENING", hotel=self.hotel)
        self.assertEqual(shift.name, "Evening")
        self.assertEqual(shift.grace_minutes, 10)
        self.assertEqual(shift.department, self.department)

 
    def test_department_shift_configuration_allows_same_code_in_different_departments(self):
        restaurant, _ = Department.objects.get_or_create(
            hotel=self.hotel, name="Restaurant",
            defaults={"code": "REST", "department_type": "RESTAURANT"},
        )
        self.client.force_login(self.hr_head)
        from .forms import ShiftDefinitionForm
        form = ShiftDefinitionForm(data={
            "department": restaurant.pk, "code": "MORNING", "name": "Restaurant Morning",
            "start_time": "08:00", "end_time": "16:00", "grace_minutes": "10", "is_active": "on",
        }, actor=self.hr_head)
        self.assertTrue(form.is_valid(), form.errors)
        shift = form.save(commit=False)
        shift.full_clean()
        shift.save()
        self.assertEqual(ShiftDefinition.objects.filter(code="MORNING", department=self.department).count(), 1)
        self.assertEqual(ShiftDefinition.objects.filter(code="MORNING", department=restaurant).count(), 1)

    def test_roster_editor_only_offers_its_own_department_shifts(self):
        restaurant, _ = Department.objects.get_or_create(
            hotel=self.hotel, name="Restaurant",
            defaults={"code": "REST", "department_type": "RESTAURANT"},
        )
        ShiftDefinition.objects.create(
            hotel=self.hotel, department=restaurant, code="REST-AM", name="Restaurant Morning",
            start_time="08:00", end_time="16:00",
        )
        roster = self.make_roster()
        self.client.force_login(self.hod)
        response = self.client.get(reverse("personnel:roster_detail", args=[roster.pk]))
        self.assertEqual(response.status_code, 200)
        offered = list(response.context["assignable_shifts"])
        self.assertTrue(offered)
        self.assertTrue(all(item.department_id == self.department.pk for item in offered))

    def test_shift_must_belong_to_roster_department(self):
        restaurant, _ = Department.objects.get_or_create(
            hotel=self.hotel, name="Restaurant",
            defaults={"code": "REST", "department_type": "RESTAURANT"},
        )
        other_shift = ShiftDefinition.objects.create(
            hotel=self.hotel, department=restaurant, code="REST-AM", name="Restaurant Morning",
            start_time="08:00", end_time="16:00",
        )
        assignment = RosterAssignment(
            roster=self.make_roster(), employee=self.staff_profiles[0], work_date=self.monday,
            shift=other_shift,
        )
        with self.assertRaises(ValidationError):
            assignment.full_clean()

    def test_hr_head_can_create_roster_on_behalf_of_another_hod(self):
        self.client.force_login(self.hr_head)
        response = self.client.post(reverse("personnel:roster_create"), {
            "department": self.department.pk,
            "week_start": self.monday.isoformat(),
            "responsible_hod": self.hod.pk,
        })
        self.assertEqual(response.status_code, 302)
        roster = WeeklyRoster.objects.get()
        self.assertEqual(roster.created_by, self.hr_head)
        self.assertEqual(roster.responsible_hod, self.hod)

    def test_non_department_head_cannot_access_personnel_rosters(self):
        clerk = User.objects.create_user(
            username="frontdesk-clerk", password="test", role="FRONTDESK",
            department=self.department,
        )
        self.client.force_login(clerk)
        self.assertEqual(self.client.get(reverse("personnel:dashboard")).status_code, 403)

    def test_other_department_head_cannot_view_roster(self):
        roster = self.make_roster()
        other_department, _ = Department.objects.get_or_create(
            hotel=self.hotel, name="Restaurant",
            defaults={"code": "REST", "department_type": "RESTAURANT"},
        )
        other_hod = User.objects.create_user(
            username="restaurant-hod", password="test", role="RESTAURANT",
            department=other_department, is_department_head=True,
        )
        self.client.force_login(other_hod)
        self.assertEqual(self.client.get(reverse("personnel:roster_detail", args=[roster.pk])).status_code, 403)

    def test_roster_requires_monday_start(self):
        roster = WeeklyRoster(
            hotel=self.hotel, department=self.department,
            week_start=self.monday + timedelta(days=1),
            responsible_hod=self.hod, created_by=self.hod,
        )
        with self.assertRaises(ValidationError):
            roster.full_clean()

    def test_overnight_shift_rolls_into_following_day(self):
        start, end = self.night.interval_for(self.monday)
        self.assertEqual(end.date(), self.monday + timedelta(days=1))
        self.assertEqual((end - start).total_seconds(), 12 * 60 * 60)

    def test_complete_roster_can_be_submitted_and_approved_by_hr_head(self):
        roster = self.make_roster()
        self.fill_roster(roster)
        self.client.force_login(self.hod)
        response = self.client.post(reverse("personnel:roster_submit", args=[roster.pk]))
        self.assertEqual(response.status_code, 302)
        roster.refresh_from_db()
        self.assertEqual(roster.status, WeeklyRoster.SUBMITTED)
        self.client.force_login(self.hr_head)
        response = self.client.post(reverse("personnel:roster_approve", args=[roster.pk]), {"review_note": "Reviewed"})
        self.assertEqual(response.status_code, 302)
        roster.refresh_from_db()
        self.assertEqual(roster.status, WeeklyRoster.APPROVED)
        self.assertEqual(roster.reviewed_by, self.hr_head)
        self.assertTrue(roster.audit_events.filter(event_type="APPROVED").exists())

    def test_overlapping_overnight_and_following_shift_cannot_be_submitted(self):
        roster = self.make_roster()
        self.fill_roster(roster)
        early = ShiftDefinition.objects.create(
            hotel=self.hotel, department=self.department, code="EARLY", name="Early",
            start_time="07:00", end_time="15:00",
        )
        for employee in [self.hod_profile, *self.staff_profiles]:
            RosterAssignment.objects.filter(
                roster=roster, employee=employee, work_date=roster.week_start + timedelta(days=3),
            ).update(shift=early)
        self.client.force_login(self.hod)
        self.client.post(reverse("personnel:roster_submit", args=[roster.pk]))
        roster.refresh_from_db()
        self.assertEqual(roster.status, WeeklyRoster.DRAFT)

    def test_roster_uses_week_specific_rest_day_entitlement(self):
        roster = self.make_roster()
        roster.rest_days_per_employee = 2
        roster.save(update_fields=["rest_days_per_employee"])
        for employee in [self.hod_profile, *self.staff_profiles]:
            for offset in range(7):
                work_date = roster.week_start + timedelta(days=offset)
                if offset in (5, 6):
                    RosterAssignment.objects.create(roster=roster, employee=employee, work_date=work_date, is_day_off=True)
                else:
                    RosterAssignment.objects.create(roster=roster, employee=employee, work_date=work_date, shift=self.morning)
        self.client.force_login(self.hod)
        response = self.client.post(reverse("personnel:roster_submit", args=[roster.pk]))
        self.assertEqual(response.status_code, 302)
        roster.refresh_from_db()
        self.assertEqual(roster.status, WeeklyRoster.SUBMITTED)

    def test_roster_with_wrong_number_of_rest_days_cannot_be_submitted(self):
        roster = self.make_roster()
        self.fill_roster(roster)
        roster.rest_days_per_employee = 2
        roster.save(update_fields=["rest_days_per_employee"])
        self.client.force_login(self.hod)
        self.client.post(reverse("personnel:roster_submit", args=[roster.pk]))
        roster.refresh_from_db()
        self.assertEqual(roster.status, WeeklyRoster.DRAFT)

    def test_roster_creation_saves_weekly_rest_day_entitlement(self):
        self.client.force_login(self.hod)
        response = self.client.post(reverse("personnel:roster_create"), {
            "department": self.department.pk,
            "week_start": self.monday.isoformat(),
            "rest_days_per_employee": "2",
            "responsible_hod": self.hod.pk,
        })
        self.assertEqual(response.status_code, 302)
        roster = WeeklyRoster.objects.get()
        self.assertEqual(roster.rest_days_per_employee, 2)

    def test_incomplete_roster_cannot_be_submitted(self):
        roster = self.make_roster()
        self.client.force_login(self.hod)
        self.client.post(reverse("personnel:roster_submit", args=[roster.pk]))
        roster.refresh_from_db()
        self.assertEqual(roster.status, WeeklyRoster.DRAFT)

    def test_non_hr_head_cannot_approve_roster(self):
        roster = self.make_roster()
        roster.status = WeeklyRoster.SUBMITTED
        roster.save()
        self.client.force_login(self.hod)
        self.assertEqual(self.client.post(reverse("personnel:roster_approve", args=[roster.pk])).status_code, 403)

    def test_approved_roster_cannot_be_edited(self):
        roster = self.make_roster()
        self.fill_roster(roster)
        roster.status = WeeklyRoster.APPROVED
        roster.save()
        self.client.force_login(self.hod)
        response = self.client.post(reverse("personnel:roster_detail", args=[roster.pk]), {})
        self.assertEqual(response.status_code, 403)

    def test_assignment_requires_exactly_one_of_shift_or_day_off(self):
        roster = self.make_roster()
        assignment = RosterAssignment(
            roster=roster, employee=self.staff_profiles[0], work_date=self.monday,
            shift=self.morning, is_day_off=True,
        )
        with self.assertRaises(ValidationError):
            assignment.full_clean()


    def test_zero_rest_days_can_be_saved_on_existing_draft(self):
        roster = self.make_roster()
        payload = {"rest_days_per_employee": "0"}
        for employee in [self.hod_profile, *self.staff_profiles]:
            for offset in range(7):
                work_date = roster.week_start + timedelta(days=offset)
                payload[f"slot_{employee.pk}_{work_date.isoformat()}"] = str(self.morning.pk)
        self.client.force_login(self.hod)
        response = self.client.post(reverse("personnel:roster_detail", args=[roster.pk]), payload)
        self.assertEqual(response.status_code, 302)
        roster.refresh_from_db()
        self.assertEqual(roster.rest_days_per_employee, 0)
        self.assertEqual(roster.assignments.count(), 21)
        self.assertFalse(roster.assignments.filter(is_day_off=True).exists())

    def test_duplicate_draft_creation_redirects_to_existing_draft_for_editing(self):
        roster = self.make_roster()
        self.client.force_login(self.hod)
        response = self.client.post(reverse("personnel:roster_create"), {
            "department": self.department.pk,
            "week_start": self.monday.isoformat(),
            "rest_days_per_employee": "0",
            "responsible_hod": self.hod.pk,
        })
        self.assertRedirects(response, reverse("personnel:roster_detail", args=[roster.pk]))
        self.assertEqual(WeeklyRoster.objects.count(), 1)

    def test_department_head_can_delete_own_draft_roster(self):
        roster = self.make_roster()
        self.fill_roster(roster)
        self.client.force_login(self.hod)
        response = self.client.post(reverse("personnel:roster_delete", args=[roster.pk]))
        self.assertRedirects(response, reverse("personnel:roster_dashboard"))
        self.assertFalse(WeeklyRoster.objects.filter(pk=roster.pk).exists())

    def test_approved_roster_cannot_be_deleted(self):
        roster = self.make_roster()
        roster.status = WeeklyRoster.APPROVED
        roster.save()
        self.client.force_login(self.hod)
        response = self.client.post(reverse("personnel:roster_delete", args=[roster.pk]))
        self.assertEqual(response.status_code, 403)
        self.assertTrue(WeeklyRoster.objects.filter(pk=roster.pk).exists())


    def test_approved_leave_is_automatically_marked_and_not_editable_in_roster(self):
        employee = self.staff_profiles[0]
        leave_day = self.monday + timedelta(days=2)
        LeaveRequest.objects.create(
            employee=employee, hotel=self.hotel, leave_type=LeaveRequest.ANNUAL,
            start_date=leave_day, end_date=leave_day, reason="Annual leave",
            status=LeaveRequest.APPROVED, submitted_by=self.hr_head,
        )
        roster = self.make_roster()
        self.client.force_login(self.hod)
        response = self.client.get(reverse("personnel:roster_detail", args=[roster.pk]))
        self.assertEqual(response.status_code, 200)
        row = next(item for item in response.context["grid_rows"] if item["employee"].pk == employee.pk)
        leave_cell = next(cell for cell in row["cells"] if cell["date"] == leave_day)
        self.assertEqual(leave_cell["value"], "LEAVE")
        self.assertContains(response, "LEAVE")
        self.assertNotContains(response, f'name="slot_{employee.pk}_{leave_day.isoformat()}"')

    def test_approved_leave_does_not_count_as_weekly_rest_day(self):
        roster = self.make_roster()
        roster.rest_days_per_employee = 1
        roster.save(update_fields=["rest_days_per_employee"])
        leave_day = roster.week_start + timedelta(days=2)
        for employee in [self.hod_profile, *self.staff_profiles]:
            LeaveRequest.objects.create(
                employee=employee, hotel=self.hotel, leave_type=LeaveRequest.ANNUAL,
                start_date=leave_day, end_date=leave_day, reason="Approved annual leave",
                status=LeaveRequest.APPROVED, submitted_by=self.hr_head,
            )
            for offset in range(7):
                work_date = roster.week_start + timedelta(days=offset)
                if work_date == leave_day:
                    continue
                if offset == 6:
                    RosterAssignment.objects.create(
                        roster=roster, employee=employee, work_date=work_date, is_day_off=True,
                    )
                else:
                    RosterAssignment.objects.create(
                        roster=roster, employee=employee, work_date=work_date, shift=self.morning,
                    )
        self.client.force_login(self.hod)
        response = self.client.post(reverse("personnel:roster_submit", args=[roster.pk]))
        self.assertEqual(response.status_code, 302)
        roster.refresh_from_db()
        self.assertEqual(roster.status, WeeklyRoster.SUBMITTED)


    def test_leave_requires_hr_then_separate_director_approval(self):
        leave_day = self.monday + timedelta(days=1)
        self.client.force_login(self.hr_head)
        response = self.client.post(reverse("personnel:leave_create"), {
            "employee": self.staff_profiles[0].pk, "leave_type": LeaveRequest.ANNUAL,
            "start_date": leave_day.isoformat(), "end_date": leave_day.isoformat(),
            "reason": "Annual leave request",
        })
        self.assertEqual(response.status_code, 302)
        leave = LeaveRequest.objects.get(employee=self.staff_profiles[0])
        self.assertEqual(leave.status, LeaveRequest.SUBMITTED)
        self.client.post(reverse("personnel:leave_hr_decision", args=[leave.pk, "approve"]), {"note": "HR checked"})
        leave.refresh_from_db()
        self.assertEqual(leave.status, LeaveRequest.HR_APPROVED)
        director = User.objects.create_user(username="leave-director", password="test", role="DIRECTOR", organization=self.org)
        self.client.force_login(director)
        response = self.client.post(reverse("personnel:leave_final_decision", args=[leave.pk, "approve"]), {"note": "Approved"})
        self.assertEqual(response.status_code, 302)
        leave.refresh_from_db()
        self.assertEqual(leave.status, LeaveRequest.APPROVED)
        self.assertEqual(leave.final_reviewed_by, director)

    def test_unlinked_active_profile_can_be_cleaned_without_termination(self):
        unlinked = EmployeeProfile.objects.create(
            hotel=self.hotel, department=self.department, first_name="Mary", last_name="Duplicate",
            job_title="Front Desk", hire_date=date(2025, 1, 1), employment_status=EmployeeProfile.ACTIVE,
            created_by=self.hr_head, updated_by=self.hr_head,
        )
        admin = User.objects.create_user(username="cleanup-admin", password="test", role="ADMIN", organization=self.org)
        self.client.force_login(admin)
        response = self.client.post(reverse("personnel:employee_cleanup"), {
            "employee_id": unlinked.pk, "reason": "Duplicate unlinked profile; preserve the actual employee record.",
        })
        self.assertEqual(response.status_code, 302)
        self.assertFalse(EmployeeProfile.objects.filter(pk=unlinked.pk).exists())
        audit = EmployeeCleanupAudit.objects.get(employee_number=unlinked.employee_number)
        self.assertEqual(audit.employee_name, "Mary Duplicate")


class RosterReconciliationTests(TestCase):
    def setUp(self):
        from security.models import StaffAttendance
        self.org = Organization.objects.create(name="Reconciliation Test Org")
        self.hotel = Hotel.objects.create(name="Reconciliation Test Hotel", organization=self.org)
        self.hr_department, _ = Department.objects.get_or_create(hotel=self.hotel, name="Human Resources", defaults={"code": "HR", "department_type": "HUMAN_RESOURCES"})
        self.department, _ = Department.objects.get_or_create(hotel=self.hotel, name="Front Desk", defaults={"code": "FD", "department_type": "FRONTDESK"})
        self.security_department, _ = Department.objects.get_or_create(hotel=self.hotel, name="Security", defaults={"code": "SEC", "department_type": "SECURITY"})
        self.hr_head = User.objects.create_user(username="recon-hr-head", password="test", role="HR", department=self.hr_department, is_department_head=True)
        self.employee = User.objects.create_user(username="recon-employee", password="test", role="FRONTDESK", department=self.department)
        self.employee_profile = EmployeeProfile.objects.create(
            hotel=self.hotel, department=self.department, linked_user=self.employee,
            first_name="Recon", last_name="Employee", job_title="Front Desk",
            hire_date=date.today(), created_by=self.hr_head, updated_by=self.hr_head,
        )
        self.hod = User.objects.create_user(username="recon-hod", password="test", role="FRONTDESK", department=self.department, is_department_head=True)
        self.security = User.objects.create_user(username="recon-security", password="test", role="SECURITY", department=self.security_department)
        self.day_off = date.today() - timedelta(days=date.today().weekday())
        self.roster = WeeklyRoster.objects.create(hotel=self.hotel, department=self.department, week_start=self.day_off, responsible_hod=self.hod, created_by=self.hod, status=WeeklyRoster.APPROVED)
        self.assignment = RosterAssignment.objects.create(roster=self.roster, employee=self.employee_profile, work_date=self.day_off, is_day_off=True)
        self.attendance = StaffAttendance.objects.create(hotel=self.hotel, employee=self.employee_profile, work_date=self.day_off, arrival_recorded_by=self.security)
        self.reconciliation = RosterReconciliation.objects.create(hotel=self.hotel, attendance=self.attendance, roster_assignment=self.assignment, employee=self.employee_profile)

    def test_hr_head_can_reconcile_and_sign_off_day_off_arrival(self):
        self.client.force_login(self.hr_head)
        response = self.client.post(reverse("personnel:reconciliation_detail", args=[self.reconciliation.pk]), {
            "reason": RosterReconciliation.SHIFT_SWAP, "covered_employee": "",
            "actual_shift_name": "Morning cover", "notes": "Emergency cover agreed with the department head.",
        })
        self.assertEqual(response.status_code, 302)
        self.reconciliation.refresh_from_db()
        self.assertEqual(self.reconciliation.status, RosterReconciliation.RECONCILED)
        self.assertEqual(self.reconciliation.reconciled_by, self.hr_head)
        self.assertIsNotNone(self.reconciliation.reconciled_at)
        self.assertEqual(self.reconciliation.reason, RosterReconciliation.SHIFT_SWAP)
        self.roster.refresh_from_db()
        self.assertEqual(self.roster.status, WeeklyRoster.APPROVED)
        self.assertTrue(self.assignment.is_day_off)

    def test_non_hr_head_cannot_reconcile_day_off_arrival(self):
        self.client.force_login(self.hod)
        response = self.client.get(reverse("personnel:reconciliation_detail", args=[self.reconciliation.pk]))
        self.assertEqual(response.status_code, 403)

    def test_hr_dashboard_lists_pending_reconciliation(self):
        self.client.force_login(self.hr_head)
        response = self.client.get(reverse("personnel:dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Pending roster reconciliations")
        # The HR dashboard identifies staff by their authoritative EmployeeProfile,
        # not by the optional HMS login username.
        self.assertContains(response, "Recon Employee")


class RosterReconciliationTests(TestCase):
    def setUp(self):
        from security.models import StaffAttendance
        self.org = Organization.objects.create(name="Reconciliation Test Org")
        self.hotel = Hotel.objects.create(name="Reconciliation Test Hotel", organization=self.org)
        self.hr_department, _ = Department.objects.get_or_create(hotel=self.hotel, name="Human Resources", defaults={"code": "HR", "department_type": "HUMAN_RESOURCES"})
        self.department, _ = Department.objects.get_or_create(hotel=self.hotel, name="Front Desk", defaults={"code": "FD", "department_type": "FRONTDESK"})
        self.security_department, _ = Department.objects.get_or_create(hotel=self.hotel, name="Security", defaults={"code": "SEC", "department_type": "SECURITY"})
        self.hr_head = User.objects.create_user(username="recon-hr-head", password="test", role="HR", department=self.hr_department, is_department_head=True)
        self.employee = User.objects.create_user(username="recon-employee", password="test", role="FRONTDESK", department=self.department)
        self.employee_profile = EmployeeProfile.objects.create(
            hotel=self.hotel, department=self.department, linked_user=self.employee,
            first_name="Recon", last_name="Employee", job_title="Front Desk",
            hire_date=date.today(), created_by=self.hr_head, updated_by=self.hr_head,
        )
        self.hod = User.objects.create_user(username="recon-hod", password="test", role="FRONTDESK", department=self.department, is_department_head=True)
        self.security = User.objects.create_user(username="recon-security", password="test", role="SECURITY", department=self.security_department)
        self.day_off = date.today() - timedelta(days=date.today().weekday())
        self.roster = WeeklyRoster.objects.create(hotel=self.hotel, department=self.department, week_start=self.day_off, responsible_hod=self.hod, created_by=self.hod, status=WeeklyRoster.APPROVED)
        self.assignment = RosterAssignment.objects.create(roster=self.roster, employee=self.employee_profile, work_date=self.day_off, is_day_off=True)
        self.attendance = StaffAttendance.objects.create(hotel=self.hotel, employee=self.employee_profile, work_date=self.day_off, arrival_recorded_by=self.security)
        self.reconciliation = RosterReconciliation.objects.create(hotel=self.hotel, attendance=self.attendance, roster_assignment=self.assignment, employee=self.employee_profile)

    def test_hr_head_can_reconcile_and_sign_off_day_off_arrival(self):
        self.client.force_login(self.hr_head)
        response = self.client.post(reverse("personnel:reconciliation_detail", args=[self.reconciliation.pk]), {
            "reason": RosterReconciliation.SHIFT_SWAP, "covered_employee": "",
            "actual_shift_name": "Morning cover", "notes": "Emergency cover agreed with the department head.",
        })
        self.assertEqual(response.status_code, 302)
        self.reconciliation.refresh_from_db()
        self.assertEqual(self.reconciliation.status, RosterReconciliation.RECONCILED)
        self.assertEqual(self.reconciliation.reconciled_by, self.hr_head)
        self.assertIsNotNone(self.reconciliation.reconciled_at)
        self.assertEqual(self.reconciliation.reason, RosterReconciliation.SHIFT_SWAP)
        self.roster.refresh_from_db()
        self.assertEqual(self.roster.status, WeeklyRoster.APPROVED)
        self.assertTrue(self.assignment.is_day_off)

    def test_non_hr_head_cannot_reconcile_day_off_arrival(self):
        self.client.force_login(self.hod)
        response = self.client.get(reverse("personnel:reconciliation_detail", args=[self.reconciliation.pk]))
        self.assertEqual(response.status_code, 403)

    def test_hr_dashboard_lists_pending_reconciliation(self):
        self.client.force_login(self.hr_head)
        response = self.client.get(reverse("personnel:dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Pending roster reconciliations")
        # The HR dashboard identifies staff by their authoritative EmployeeProfile,
        # not by the optional HMS login username.
        self.assertContains(response, "Recon Employee")
