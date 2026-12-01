from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse

from housekeeping.models import (
    CleaningAssignment,
    CleaningAssignmentReassignment,
)
from housekeeping.workflows.assign_room import reassign_room
from housekeeping.workflows.start_cleaning import start_cleaning
from inventory.models import Department, Hotel, Organization
from rooms.models import Room, RoomCategory


class HousekeepingTaskControlTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.org = Organization.objects.create(name="HK Task Control Org")
        cls.hotel = Hotel.objects.create(
            organization=cls.org,
            name="HK Task Control Hotel",
        )
        cls.department, _ = Department.objects.get_or_create(
            hotel=cls.hotel,
            name="Housekeeping",
            defaults={
                "code": "HK",
                "department_type": "HOUSEKEEPING",
                "is_active": True,
            },
        )
        cls.category = RoomCategory.objects.create(
            hotel=cls.hotel,
            name="HK Task Control Standard",
        )
        cls.room_one = Room.objects.create(
            hotel=cls.hotel,
            room_number="TC101",
            category=cls.category,
        )
        cls.room_two = Room.objects.create(
            hotel=cls.hotel,
            room_number="TC102",
            category=cls.category,
        )
        cls.head = User.objects.create_user(
            username="task-control-head",
            password="test",
            role="HOUSEKEEPING",
            hotel=cls.hotel,
            department=cls.department,
            is_department_head=True,
        )
        cls.staff_one = User.objects.create_user(
            username="task-control-staff-one",
            password="test",
            role="HOUSEKEEPING",
            hotel=cls.hotel,
            department=cls.department,
        )
        cls.staff_two = User.objects.create_user(
            username="task-control-staff-two",
            password="test",
            role="HOUSEKEEPING",
            hotel=cls.hotel,
            department=cls.department,
        )
        cls.outsider = User.objects.create_user(
            username="task-control-outsider",
            password="test",
            role="HOUSEKEEPING",
            hotel=cls.hotel,
            department=cls.department,
        )

    def make_assignment(self, room, assignee=None, status="ASSIGNED"):
        return CleaningAssignment.objects.create(
            room=room,
            assigned_to=assignee or self.staff_one,
            assigned_by=self.head,
            status=status,
        )

    def test_housekeeper_cannot_start_second_room_while_first_is_in_progress(self):
        first = self.make_assignment(self.room_one)
        second = self.make_assignment(self.room_two)

        started = start_cleaning(self.room_one, self.staff_one)
        self.assertEqual(started.pk, first.pk)
        self.assertEqual(started.status, "IN_PROGRESS")

        with self.assertRaisesMessage(
            ValidationError,
            "You already have a room cleaning task in progress.",
        ):
            start_cleaning(self.room_two, self.staff_one)

        second.refresh_from_db()
        self.assertEqual(second.status, "ASSIGNED")

    def test_another_housekeeper_can_start_their_own_room(self):
        self.make_assignment(self.room_one, self.staff_one)
        self.make_assignment(self.room_two, self.staff_two)

        start_cleaning(self.room_one, self.staff_one)
        second_started = start_cleaning(self.room_two, self.staff_two)

        self.assertEqual(second_started.status, "IN_PROGRESS")

    def test_housekeeping_head_can_reassign_unstarted_task_and_audit_it(self):
        assignment = self.make_assignment(self.room_one)

        reassign_room(
            assignment=assignment,
            reassigned_by=self.head,
            housekeeper_id=self.staff_two.pk,
            reason="Workload balancing for the morning shift.",
        )

        assignment.refresh_from_db()
        self.assertEqual(assignment.assigned_to, self.staff_two)
        self.assertEqual(assignment.status, "ASSIGNED")
        self.assertEqual(assignment.reassignments.count(), 1)

        audit = assignment.reassignments.get()
        self.assertEqual(audit.previous_assignee, self.staff_one)
        self.assertEqual(audit.new_assignee, self.staff_two)
        self.assertEqual(audit.reassigned_by, self.head)
        self.assertEqual(audit.reason, "Workload balancing for the morning shift.")

    def test_regular_housekeeper_cannot_reassign_task(self):
        assignment = self.make_assignment(self.room_one)

        with self.assertRaises(PermissionDenied):
            reassign_room(
                assignment=assignment,
                reassigned_by=self.staff_one,
                housekeeper_id=self.staff_two.pk,
                reason="Attempted reassignment.",
            )

        assignment.refresh_from_db()
        self.assertEqual(assignment.assigned_to, self.staff_one)
        self.assertFalse(
            CleaningAssignmentReassignment.objects.filter(
                assignment=assignment
            ).exists()
        )

    def test_started_task_cannot_be_reassigned(self):
        assignment = self.make_assignment(self.room_one, status="IN_PROGRESS")

        with self.assertRaisesMessage(
            ValidationError,
            "Only tasks that have not started can be reassigned.",
        ):
            reassign_room(
                assignment=assignment,
                reassigned_by=self.head,
                housekeeper_id=self.staff_two.pk,
                reason="Attempted after start.",
            )

        assignment.refresh_from_db()
        self.assertEqual(assignment.assigned_to, self.staff_one)
        self.assertFalse(assignment.reassignments.exists())

    def test_reassignment_page_is_available_to_head_but_not_regular_staff(self):
        assignment = self.make_assignment(self.room_one)
        url = reverse("housekeeping_reassign_cleaning_assignment", args=[assignment.pk])

        self.client.force_login(self.head)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Reassign a room")
        self.assertContains(response, self.staff_one.username)

        self.client.force_login(self.staff_one)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)

    def test_reassignment_requires_reason_and_different_staff_member(self):
        assignment = self.make_assignment(self.room_one)

        with self.assertRaisesMessage(ValidationError, "Please provide a reason"):
            reassign_room(
                assignment=assignment,
                reassigned_by=self.head,
                housekeeper_id=self.staff_two.pk,
                reason="  ",
            )

        with self.assertRaisesMessage(ValidationError, "Choose a different housekeeper"):
            reassign_room(
                assignment=assignment,
                reassigned_by=self.head,
                housekeeper_id=self.staff_one.pk,
                reason="A reason is present.",
            )

        self.assertFalse(assignment.reassignments.exists())
