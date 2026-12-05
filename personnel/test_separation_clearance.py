from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from inventory.models import Department, Hotel, Organization
from .action_services import apply_personnel_action
from .models import (
    EmployeeProfile,
    EmployeeSeparationClearance,
    EmployeeSeparationClearanceEvent,
    PersonnelAction,
)

User = get_user_model()


class EmployeeSeparationClearanceTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(name="Separation Test Org")
        self.hotel = Hotel.objects.create(
            name="Separation Test Hotel", organization=self.organization,
        )
        self.hr_department, _ = Department.objects.get_or_create(
            hotel=self.hotel, name="Human Resources",
            defaults={"code": "HR", "department_type": "HUMAN_RESOURCES"},
        )
        self.department, _ = Department.objects.get_or_create(
            hotel=self.hotel, name="Front Desk",
            defaults={"code": "FD", "department_type": "FRONTDESK"},
        )
        self.other_department, _ = Department.objects.get_or_create(
            hotel=self.hotel, name="Restaurant",
            defaults={"code": "REST", "department_type": "RESTAURANT"},
        )
        self.hr = User.objects.create_user(
            username="separation-hr", password="test", role="HR",
            department=self.hr_department,
        )
        self.hod = User.objects.create_user(
            username="separation-hod", password="test", role="FRONTDESK",
            department=self.department, is_department_head=True,
        )
        self.other_hod = User.objects.create_user(
            username="separation-other-hod", password="test", role="RESTAURANT",
            department=self.other_department, is_department_head=True,
        )
        self.director = User.objects.create_user(
            username="separation-director", password="test", role="DIRECTOR",
            organization=self.organization,
        )
        self.login_user = User.objects.create_user(
            username="separation-login", password="test", role="FRONTDESK",
            department=self.department,
        )
        self.employee = EmployeeProfile.objects.create(
            hotel=self.hotel, department=self.department,
            linked_user=self.login_user,
            first_name="Amina", last_name="Clearance",
            job_title="Front Desk Agent",
            hire_date=date.today() - timedelta(days=180),
            created_by=self.hr, updated_by=self.hr,
        )

    def make_action(self, action_type=PersonnelAction.RESIGNATION, effective_date=None):
        return PersonnelAction.objects.create(
            employee=self.employee,
            action_type=action_type,
            title=f"Test {action_type.lower()}",
            reason="Separation workflow test",
            effective_date=effective_date or timezone.localdate(),
            submitted_by=self.hr,
            status=PersonnelAction.APPROVED,
            decided_by=self.director,
            decided_at=timezone.now(),
        )

    def create_clearance(self):
        action = self.make_action()
        self.assertTrue(apply_personnel_action(action.pk))
        return action, EmployeeSeparationClearance.objects.get(action=action)

    def test_manager_approval_opens_future_clearance_and_hod_inventory_request(self):
        manager = User.objects.create_user(
            username="separation-manager", password="test", role="MANAGER",
            hotel=self.hotel,
        )
        action = PersonnelAction.objects.create(
            employee=self.employee, action_type=PersonnelAction.RESIGNATION,
            title="Future resignation", reason="Manager workflow test",
            effective_date=timezone.localdate() + timedelta(days=5),
            submitted_by=self.hr, status=PersonnelAction.DRAFT,
        )

        self.client.force_login(self.hr)
        submit_response = self.client.post(reverse("personnel:action_submit", args=[action.pk]))
        self.assertEqual(submit_response.status_code, 302)
        self.login_user.refresh_from_db()
        self.assertFalse(self.login_user.is_active)

        self.client.force_login(manager)
        self.assertEqual(
            self.client.get(reverse("personnel:action_approval_queue")).status_code, 200,
        )
        response = self.client.post(
            reverse("personnel:action_decide", args=[action.pk, "approve"]),
            {"decision_note": "Reviewed by Hotel Manager."},
        )
        self.assertEqual(response.status_code, 302)
        action.refresh_from_db()
        self.assertEqual(action.status, PersonnelAction.APPROVED)
        self.assertEqual(action.decided_by, manager)
        self.assertIsNone(action.applied_at)
        self.login_user.refresh_from_db()
        self.assertFalse(self.login_user.is_active)

        clearance = EmployeeSeparationClearance.objects.get(action=action)
        self.assertTrue(clearance.events.filter(event_type="HOD_ITEMS_REQUESTED").exists())
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.employment_status, EmployeeProfile.ACTIVE)

        self.client.force_login(self.hod)
        response = self.client.get(
            reverse("personnel:separation_detail", args=[clearance.pk]),
        )
        self.assertEqual(response.status_code, 200)

    def test_hr_submission_suspends_login_and_manager_rejection_restores_it(self):
        manager = User.objects.create_user(
            username="suspension-manager", password="test", role="MANAGER",
            hotel=self.hotel,
        )
        action = PersonnelAction.objects.create(
            employee=self.employee, action_type=PersonnelAction.RESIGNATION,
            title="Pending resignation", reason="Immediate access suspension test",
            effective_date=timezone.localdate() + timedelta(days=5),
            submitted_by=self.hr, status=PersonnelAction.DRAFT,
        )

        self.client.force_login(self.hr)
        response = self.client.post(reverse("personnel:action_submit", args=[action.pk]))
        self.assertEqual(response.status_code, 302)
        self.login_user.refresh_from_db()
        self.assertFalse(self.login_user.is_active)
        self.assertTrue(action.events.filter(
            event_type="ACCOUNT_SUSPENDED",
            note__contains="Account was active before suspension: yes.",
        ).exists())

        self.client.force_login(manager)
        response = self.client.post(
            reverse("personnel:action_decide", args=[action.pk, "reject"]),
            {"decision_note": "The separation request is not approved."},
        )
        self.assertEqual(response.status_code, 302)
        self.login_user.refresh_from_db()
        self.assertTrue(self.login_user.is_active)
        self.assertTrue(action.events.filter(event_type="ACCOUNT_RESTORED").exists())

    def test_rejection_does_not_activate_an_account_that_was_already_inactive(self):
        self.login_user.is_active = False
        self.login_user.save(update_fields=["is_active"])
        manager = User.objects.create_user(
            username="inactive-suspension-manager", password="test", role="MANAGER",
            hotel=self.hotel,
        )
        action = PersonnelAction.objects.create(
            employee=self.employee, action_type=PersonnelAction.RESIGNATION,
            title="Pending resignation", reason="Preserve prior inactive state",
            effective_date=timezone.localdate() + timedelta(days=5),
            submitted_by=self.hr, status=PersonnelAction.DRAFT,
        )
        self.client.force_login(self.hr)
        self.client.post(reverse("personnel:action_submit", args=[action.pk]))
        self.client.force_login(manager)
        self.client.post(
            reverse("personnel:action_decide", args=[action.pk, "reject"]),
            {"decision_note": "Rejected."},
        )
        self.login_user.refresh_from_db()
        self.assertFalse(self.login_user.is_active)
        self.assertFalse(action.events.filter(event_type="ACCOUNT_RESTORED").exists())

    def test_manager_return_keeps_separation_login_suspended(self):
        manager = User.objects.create_user(
            username="return-suspension-manager", password="test", role="MANAGER",
            hotel=self.hotel,
        )
        action = PersonnelAction.objects.create(
            employee=self.employee, action_type=PersonnelAction.RESIGNATION,
            title="Returned resignation", reason="Suspension remains during correction",
            effective_date=timezone.localdate() + timedelta(days=5),
            submitted_by=self.hr, status=PersonnelAction.DRAFT,
        )
        self.client.force_login(self.hr)
        self.client.post(reverse("personnel:action_submit", args=[action.pk]))
        self.client.force_login(manager)
        self.client.post(
            reverse("personnel:action_decide", args=[action.pk, "return"]),
            {"decision_note": "Please correct the request."},
        )
        self.login_user.refresh_from_db()
        self.assertFalse(self.login_user.is_active)

    def test_hod_inventory_inbox_shows_only_actionable_department_requests(self):
        _, pending_clearance = self.create_clearance()
        _, submitted_clearance = self.create_clearance()
        submitted_clearance.status = EmployeeSeparationClearance.SUBMITTED
        submitted_clearance.save(update_fields=["status"])

        self.client.force_login(self.hod)
        response = self.client.get(reverse("personnel:separation_list"))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["is_department_inventory_inbox"])
        self.assertEqual(
            list(response.context["clearances"].values_list("pk", flat=True)),
            [pending_clearance.pk],
        )

    def test_hr_clearance_workspace_separates_three_coordination_queues(self):
        _, awaiting = self.create_clearance()
        _, follow_up = self.create_clearance()
        follow_up.verified_by = self.hod
        follow_up.verified_at = timezone.now()
        follow_up.outstanding_items = "Unreturned department keys"
        follow_up.save(update_fields=["verified_by", "verified_at", "outstanding_items"])

        _, ready = self.create_clearance()
        ready.verified_by = self.hod
        ready.verified_at = timezone.now()
        ready.no_outstanding_confirmed = True
        ready.status = EmployeeSeparationClearance.SUBMITTED
        ready.submitted_by = self.hod
        ready.submitted_at = timezone.now()
        ready.save(update_fields=[
            "verified_by", "verified_at", "no_outstanding_confirmed",
            "status", "submitted_by", "submitted_at",
        ])

        self.client.force_login(self.hr)
        response = self.client.get(reverse("personnel:separation_list"))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["is_hr_clearance_workspace"])
        queues = response.context["hr_clearance_queues"]
        self.assertEqual(
            [item.pk for item in queues[0]["items"]], [awaiting.pk],
        )
        self.assertEqual(
            [item.pk for item in queues[1]["items"]], [follow_up.pk],
        )
        self.assertEqual(
            [item.pk for item in queues[2]["items"]], [ready.pk],
        )

    def test_hr_dashboard_exposes_separation_coordination_counts(self):
        _, awaiting = self.create_clearance()
        _, follow_up = self.create_clearance()
        follow_up.verified_by = self.hod
        follow_up.verified_at = timezone.now()
        follow_up.save(update_fields=["verified_by", "verified_at"])
        _, ready = self.create_clearance()
        ready.verified_by = self.hod
        ready.verified_at = timezone.now()
        ready.no_outstanding_confirmed = True
        ready.status = EmployeeSeparationClearance.SUBMITTED
        ready.submitted_by = self.hod
        ready.submitted_at = timezone.now()
        ready.save()

        self.client.force_login(self.hr)
        response = self.client.get(reverse("personnel:dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["separation_awaiting_department_count"], 1)
        self.assertEqual(response.context["separation_hr_follow_up_count"], 1)
        self.assertEqual(response.context["separation_ready_for_final_count"], 1)

    def test_manager_inbox_contains_only_pending_separation_actions(self):
        manager = User.objects.create_user(
            username="separation-queue-manager", password="test",
            role="MANAGER", hotel=self.hotel,
        )
        pending_separation = PersonnelAction.objects.create(
            employee=self.employee, action_type=PersonnelAction.RESIGNATION,
            title="Pending separation", reason="Queue scope test",
            effective_date=timezone.localdate() + timedelta(days=5),
            submitted_by=self.hr, submitted_at=timezone.now(),
            status=PersonnelAction.SUBMITTED,
        )
        PersonnelAction.objects.create(
            employee=self.employee, action_type=PersonnelAction.PROMOTION,
            title="Pending promotion", reason="Queue scope test",
            effective_date=timezone.localdate() + timedelta(days=5),
            submitted_by=self.hr, submitted_at=timezone.now(),
            status=PersonnelAction.SUBMITTED,
        )
        self.client.force_login(manager)
        response = self.client.get(reverse("personnel:action_approval_queue"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [item.pk for item in response.context["personnel_action_items"]],
            [pending_separation.pk],
        )

    def test_manager_cannot_review_separation_from_another_hotel(self):
        other_hotel = Hotel.objects.create(
            name="Other Separation Hotel", organization=self.organization,
        )
        manager = User.objects.create_user(
            username="other-hotel-manager", password="test", role="MANAGER",
            hotel=other_hotel,
        )
        action = PersonnelAction.objects.create(
            employee=self.employee, action_type=PersonnelAction.RESIGNATION,
            title="Cross-hotel resignation", reason="Scope test",
            effective_date=timezone.localdate() + timedelta(days=5),
            submitted_by=self.hr, submitted_at=timezone.now(),
            status=PersonnelAction.SUBMITTED,
        )
        self.client.force_login(manager)
        self.assertEqual(
            self.client.get(reverse("personnel:action_detail", args=[action.pk])).status_code,
            404,
        )
        response = self.client.post(
            reverse("personnel:action_decide", args=[action.pk, "approve"]),
        )
        self.assertEqual(response.status_code, 404)
        self.assertFalse(EmployeeSeparationClearance.objects.filter(action=action).exists())

    def test_department_head_cannot_make_manager_or_final_separation_decision(self):
        action = PersonnelAction.objects.create(
            employee=self.employee, action_type=PersonnelAction.RESIGNATION,
            title="Pending resignation", reason="Role separation test",
            effective_date=timezone.localdate() + timedelta(days=5),
            submitted_by=self.hr, submitted_at=timezone.now(),
            status=PersonnelAction.SUBMITTED,
        )
        self.client.force_login(self.hod)
        response = self.client.post(
            reverse("personnel:action_decide", args=[action.pk, "approve"]),
        )
        # The action is outside this user's personnel-action visibility scope.
        self.assertEqual(response.status_code, 404)
        action.refresh_from_db()
        self.assertEqual(action.status, PersonnelAction.SUBMITTED)
        self.assertFalse(EmployeeSeparationClearance.objects.filter(action=action).exists())

    def test_due_separation_creates_one_linked_clearance_and_preserves_login(self):
        action = self.make_action()
        self.assertTrue(apply_personnel_action(action.pk))
        self.assertFalse(apply_personnel_action(action.pk))

        clearance = EmployeeSeparationClearance.objects.get(action=action)
        self.assertEqual(clearance.action.employee, self.employee)
        self.assertEqual(
            EmployeeSeparationClearance.objects.filter(action=action).count(), 1,
        )
        self.assertEqual(clearance.events.filter(event_type="CREATED").count(), 1)
        self.assertTrue(clearance.events.filter(event_type="INVENTORY_IMPORTED").exists())
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.employment_status, EmployeeProfile.ACTIVE)
        self.assertIsNone(self.employee.end_date)
        self.login_user.refresh_from_db()
        self.assertTrue(self.login_user.is_active)

    def test_future_separation_does_not_create_clearance_until_effective(self):
        action = self.make_action(effective_date=timezone.localdate() + timedelta(days=2))
        self.assertFalse(apply_personnel_action(action.pk))
        self.assertFalse(EmployeeSeparationClearance.objects.filter(action=action).exists())

        self.assertTrue(apply_personnel_action(
            action.pk, today=action.effective_date,
        ))
        self.assertTrue(EmployeeSeparationClearance.objects.filter(action=action).exists())

    def test_non_separation_action_does_not_create_clearance(self):
        action = self.make_action(PersonnelAction.SUSPENSION)
        self.assertTrue(apply_personnel_action(action.pk))
        self.assertFalse(EmployeeSeparationClearance.objects.filter(action=action).exists())

    def test_hod_can_verify_only_own_department_clearance(self):
        _, clearance = self.create_clearance()
        self.client.force_login(self.hod)
        response = self.client.post(
            reverse("personnel:separation_verify", args=[clearance.pk]),
            {"no_outstanding_confirmed": "on"},
        )
        self.assertEqual(response.status_code, 302)
        clearance.refresh_from_db()
        self.assertEqual(clearance.verified_by, self.hod)
        self.assertTrue(clearance.no_outstanding_confirmed)

        self.client.force_login(self.other_hod)
        response = self.client.get(
            reverse("personnel:separation_detail", args=[clearance.pk]),
        )
        self.assertEqual(response.status_code, 404)

    def test_department_head_cannot_verify_own_exit_hr_can_fallback(self):
        # The employee is also the Front Desk Department Head.
        self.login_user.is_department_head = True
        self.login_user.save(update_fields=["is_department_head"])
        _, clearance = self.create_clearance()

        self.client.force_login(self.login_user)
        response = self.client.post(
            reverse("personnel:separation_verify", args=[clearance.pk]),
            {"no_outstanding_confirmed": "on"},
        )
        self.assertEqual(response.status_code, 403)
        clearance.refresh_from_db()
        self.assertIsNone(clearance.verified_by_id)

        # An independent HR user in the same hotel can perform the fallback verification.
        self.client.force_login(self.hr)
        response = self.client.post(
            reverse("personnel:separation_verify", args=[clearance.pk]),
            {"no_outstanding_confirmed": "on"},
        )
        self.assertEqual(response.status_code, 302)
        clearance.refresh_from_db()
        self.assertEqual(clearance.verified_by, self.hr)

    def test_hr_employee_cannot_verify_own_exit_department_head_can_fallback(self):
        hr_employee = EmployeeProfile.objects.create(
            hotel=self.hotel, department=self.hr_department,
            linked_user=self.hr,
            first_name="Hauwa", last_name="HR",
            job_title="HR Officer",
            hire_date=date.today() - timedelta(days=180),
            created_by=self.director, updated_by=self.director,
        )
        action = PersonnelAction.objects.create(
            employee=hr_employee,
            action_type=PersonnelAction.RESIGNATION,
            title="Test HR resignation",
            reason="HR clearance workflow test",
            effective_date=timezone.localdate(),
            submitted_by=self.director,
            status=PersonnelAction.APPROVED,
            decided_by=self.director,
            decided_at=timezone.now(),
        )
        self.assertTrue(apply_personnel_action(action.pk))
        clearance = EmployeeSeparationClearance.objects.get(action=action)

        self.client.force_login(self.hr)
        response = self.client.post(
            reverse("personnel:separation_verify", args=[clearance.pk]),
            {"no_outstanding_confirmed": "on"},
        )
        self.assertEqual(response.status_code, 403)

        # The HR department's independent Head of Department can verify.
        hr_hod = User.objects.create_user(
            username="separation-hr-hod", password="test", role="HR",
            department=self.hr_department, is_department_head=True,
        )
        self.client.force_login(hr_hod)
        response = self.client.post(
            reverse("personnel:separation_verify", args=[clearance.pk]),
            {"no_outstanding_confirmed": "on"},
        )
        self.assertEqual(response.status_code, 302)
        clearance.refresh_from_db()
        self.assertEqual(clearance.verified_by, hr_hod)

    def test_outstanding_matters_block_submission_until_cleared(self):
        _, clearance = self.create_clearance()
        self.client.force_login(self.hod)
        self.client.post(
            reverse("personnel:separation_verify", args=[clearance.pk]),
            {
                "outstanding_items": "Unreturned department keys",
                "no_outstanding_confirmed": "on",
            },
        )
        clearance.refresh_from_db()
        self.assertEqual(clearance.outstanding_items, "Unreturned department keys")
        self.assertFalse(clearance.no_outstanding_confirmed)

        self.client.post(reverse("personnel:separation_submit", args=[clearance.pk]))
        clearance.refresh_from_db()
        self.assertEqual(clearance.status, EmployeeSeparationClearance.PENDING)

        self.client.post(
            reverse("personnel:separation_verify", args=[clearance.pk]),
            {"no_outstanding_confirmed": "on"},
        )
        self.client.post(reverse("personnel:separation_submit", args=[clearance.pk]))
        clearance.refresh_from_db()
        self.assertEqual(clearance.status, EmployeeSeparationClearance.SUBMITTED)
        self.assertEqual(clearance.submitted_by, self.hod)

    def test_only_director_or_admin_can_make_final_decision(self):
        _, clearance = self.create_clearance()
        clearance.verified_by = self.hod
        clearance.verified_at = timezone.now()
        clearance.no_outstanding_confirmed = True
        clearance.status = EmployeeSeparationClearance.SUBMITTED
        clearance.submitted_by = self.hod
        clearance.submitted_at = timezone.now()
        clearance.save()

        self.client.force_login(self.hr)
        response = self.client.post(
            reverse("personnel:separation_decision", args=[clearance.pk, "approve"]),
        )
        self.assertEqual(response.status_code, 403)

        self.client.force_login(self.director)
        response = self.client.post(
            reverse("personnel:separation_decision", args=[clearance.pk, "approve"]),
        )
        self.assertEqual(response.status_code, 302)
        clearance.refresh_from_db()
        self.assertEqual(clearance.status, EmployeeSeparationClearance.APPROVED)
        self.assertEqual(clearance.decided_by, self.director)
        self.assertTrue(clearance.events.filter(event_type="APPROVED").exists())
        self.assertTrue(clearance.events.filter(event_type="EMPLOYMENT_SEPARATED").exists())

        self.employee.refresh_from_db()
        self.assertEqual(self.employee.employment_status, EmployeeProfile.RESIGNED)
        self.assertEqual(self.employee.end_date, clearance.action.effective_date)
        self.login_user.refresh_from_db()
        self.assertFalse(self.login_user.is_active)
        self.assertTrue(clearance.events.filter(event_type="ACCOUNT_DEACTIVATED").exists())

    def test_verifier_cannot_approve_their_own_clearance(self):
        _, clearance = self.create_clearance()
        clearance.verified_by = self.director
        clearance.verified_at = timezone.now()
        clearance.no_outstanding_confirmed = True
        clearance.status = EmployeeSeparationClearance.SUBMITTED
        clearance.submitted_by = self.hod
        clearance.submitted_at = timezone.now()
        clearance.save()

        self.client.force_login(self.director)
        response = self.client.post(
            reverse("personnel:separation_decision", args=[clearance.pk, "approve"]),
        )
        self.assertEqual(response.status_code, 403)
        clearance.refresh_from_db()
        self.assertEqual(clearance.status, EmployeeSeparationClearance.SUBMITTED)

    def test_return_requires_reason_and_records_return_event(self):
        _, clearance = self.create_clearance()
        clearance.verified_by = self.hod
        clearance.verified_at = timezone.now()
        clearance.no_outstanding_confirmed = True
        clearance.status = EmployeeSeparationClearance.SUBMITTED
        clearance.submitted_by = self.hod
        clearance.submitted_at = timezone.now()
        clearance.save()

        self.client.force_login(self.director)
        response = self.client.post(
            reverse("personnel:separation_decision", args=[clearance.pk, "return"]),
            {"decision_note": "Please confirm the final handover."},
        )
        self.assertEqual(response.status_code, 302)
        clearance.refresh_from_db()
        self.assertEqual(clearance.status, EmployeeSeparationClearance.RETURNED)
        self.assertEqual(clearance.decision_note, "Please confirm the final handover.")
        self.assertTrue(clearance.events.filter(
            event_type="RETURNED", note="Please confirm the final handover.",
        ).exists())

    def test_hr_can_verify_and_audit_events_are_retained(self):
        _, clearance = self.create_clearance()
        self.client.force_login(self.hr)
        self.client.post(
            reverse("personnel:separation_verify", args=[clearance.pk]),
            {"no_outstanding_confirmed": "on"},
        )
        self.client.post(reverse("personnel:separation_submit", args=[clearance.pk]))
        self.assertEqual(
            list(clearance.events.values_list("event_type", flat=True)),
            ["CREATED", "INVENTORY_IMPORTED", "HOD_ITEMS_REQUESTED", "VERIFIED", "SUBMITTED"],
        )
