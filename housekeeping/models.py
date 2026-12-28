from django.db import models
from django.conf import settings
from rooms.models import Room
from django.utils import timezone
from inventory.models import Hotel, Product


class CleaningLog(models.Model):

    room = models.ForeignKey(
        Room,
        on_delete=models.PROTECT,
        related_name="cleaning_logs"
    )

    cleaned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True
    )

    cleaned_at = models.DateTimeField(auto_now_add=True)

    previous_status = models.CharField(max_length=50)

    notes = models.TextField(blank=True)

    # Nullable to preserve historical cleaning logs created before
    # assignments were linked to their final inspection record.
    assignment = models.OneToOneField(
        "housekeeping.CleaningAssignment",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cleaning_log",
    )

    def __str__(self):
        return f"Room {self.room.room_number} cleaned at {self.cleaned_at}"


class CleaningAssignment(models.Model):

    STATUS_CHOICES = (
        ("ASSIGNED", "Assigned"),
        ("IN_PROGRESS", "In Progress"),
        ("DONE", "Done"),
        ("INSPECTION", "Waiting Inspection"),
    )

    room = models.ForeignKey(
        Room,
        on_delete=models.CASCADE,
        related_name="cleaning_assignments"
    )

    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="assigned_cleanings"
    )

    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_assignments"
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="ASSIGNED"
    )
    notes = models.TextField(
        blank=True,
    )

    assigned_at = models.DateTimeField(
        auto_now_add=True,
    )

    started_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    completed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    inspected_at = models.DateTimeField(
        null=True,
        blank=True,
    )
    inspected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="inspected_cleanings",
    )

    cleaning_deadline_at = models.DateTimeField(null=True, blank=True)
    warning_sent_at = models.DateTimeField(null=True, blank=True)
    overdue_alert_sent_at = models.DateTimeField(null=True, blank=True)


    def __str__(self):
        return f"Room {self.room.room_number} → {self.assigned_to}"

class CleaningTimeExtension(models.Model):
    """Auditable 10-minute increments added to an active room-cleaning deadline."""

    assignment = models.ForeignKey(
        CleaningAssignment,
        on_delete=models.PROTECT,
        related_name="time_extensions",
    )
    minutes_added = models.PositiveSmallIntegerField()
    reason = models.TextField()
    extended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="housekeeping_time_extensions",
    )
    previous_deadline_at = models.DateTimeField()
    new_deadline_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("created_at", "id")

    def __str__(self):
        return f"Room {self.assignment.room.room_number}: +{self.minutes_added} minutes"


class CleaningMaterialUsage(models.Model):

    assignment = models.ForeignKey(
        CleaningAssignment,
        on_delete=models.PROTECT,
        related_name="material_usages",
    )

    PURPOSE_CHOICES = (
        ("CLEANING", "Cleaning"),
        ("ROOM_REPLENISHMENT", "Guest Room Replenishment"),
    )

    purpose = models.CharField(
        max_length=24,
        choices=PURPOSE_CHOICES,
        default="CLEANING",
        db_index=True,
    )

    issue = models.ForeignKey(
        "housekeeping.CleaningMaterialIssue",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="usages",
    )

    staff_custody_line = models.ForeignKey(
        "housekeeping.StaffMaterialCustodyLine",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="usages",
    )

    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
    )

    quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3,
    )

    entered_quantity = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    entered_unit = models.CharField(max_length=20, blank=True)

    notes = models.TextField(
        blank=True,
    )

    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="cleaning_material_usages",
    )

    recorded_at = models.DateTimeField(
        auto_now_add=True,
    )

    def __str__(self):
        return (
            f"Room {self.assignment.room.room_number} - "
            f"{self.product.name} - "
            f"{self.quantity}"
        )
    



class CleaningMaterialIssue(models.Model):
    """A per-assignment allocation of Housekeeping stock to a housekeeper."""

    assignment = models.ForeignKey(
        CleaningAssignment,
        on_delete=models.PROTECT,
        related_name="material_issues",
    )
    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="housekeeping_material_issues",
    )
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="housekeeping_material_issues_created",
    )
    issued_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("issued_at", "id")
        indexes = [
            models.Index(fields=("assignment", "product"), name="hk_cmi_assign_product_idx"),
        ]

    def __str__(self):
        return f"{self.product} · {self.quantity} · Room {self.assignment.room.room_number}"


class CleaningMaterialReturn(models.Model):
    """A housekeeper's unused-stock return, subject to Housekeeping Head confirmation."""

    STATUS_CHOICES = (
        ("PENDING", "Pending Confirmation"),
        ("CONFIRMED", "Confirmed"),
        ("REJECTED", "Rejected"),
    )

    issue = models.ForeignKey(
        CleaningMaterialIssue,
        on_delete=models.PROTECT,
        related_name="returns",
    )
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    entered_quantity = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    entered_unit = models.CharField(max_length=20, blank=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="PENDING", db_index=True)
    returned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="housekeeping_material_returns",
    )
    confirmed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="housekeeping_material_returns_confirmed",
    )
    recorded_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ("recorded_at", "id")
        indexes = [
            models.Index(fields=("issue", "status"), name="hk_cmr_issue_status_idx"),
        ]

    def __str__(self):
        return f"Return {self.quantity} · {self.issue.product} · {self.status}"



class StaffMaterialCustody(models.Model):
    """One multi-product stock handover from Housekeeping management to a staff member."""
    STATUS_CHOICES = (("PENDING", "Awaiting Staff Acceptance"), ("ACCEPTED", "Accepted"), ("CANCELLED", "Cancelled"))
    hotel = models.ForeignKey(Hotel, on_delete=models.PROTECT, related_name="housekeeping_staff_custodies")
    staff = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="housekeeping_material_custodies_received")
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="housekeeping_staff_custodies_issued")
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="PENDING", db_index=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    accepted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="housekeeping_staff_custodies_accepted")
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="housekeeping_staff_custodies_cancelled")
    class Meta:
        ordering = ("-created_at", "-id")
        indexes = [models.Index(fields=("hotel", "staff", "status"), name="hk_staff_custody_idx")]
    def __str__(self):
        return f"Housekeeping custody · {self.staff} · {self.status}"


class StaffMaterialCustodyLine(models.Model):
    custody = models.ForeignKey(StaffMaterialCustody, on_delete=models.PROTECT, related_name="lines")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="housekeeping_staff_custody_lines")
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    issued_quantity = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    issued_unit = models.CharField(max_length=20, blank=True)
    issued_units_per_base_unit = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    class Meta:
        ordering = ("product__name", "id")
        constraints = [models.UniqueConstraint(fields=("custody", "product"), name="hk_staff_custody_product_uniq")]
    def __str__(self):
        return f"{self.product} · {self.quantity} · {self.custody.staff}"


class StaffMaterialCustodyReturn(models.Model):
    STATUS_CHOICES = (("PENDING", "Pending Confirmation"), ("CONFIRMED", "Confirmed"), ("REJECTED", "Rejected"))
    line = models.ForeignKey(StaffMaterialCustodyLine, on_delete=models.PROTECT, related_name="returns")
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    entered_quantity = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    entered_unit = models.CharField(max_length=20, blank=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="PENDING", db_index=True)
    returned_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="housekeeping_staff_material_returns")
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="housekeeping_staff_material_returns_confirmed")
    recorded_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)
    class Meta:
        ordering = ("recorded_at", "id")
        indexes = [models.Index(fields=("line", "status"), name="hk_staff_return_status_idx")]
    def __str__(self):
        return f"Staff return {self.quantity} · {self.line.product} · {self.status}"


class CleaningInspection(models.Model):
    RESULT_CHOICES = (("PASS", "Passed"), ("FAIL", "Failed"))
    assignment = models.ForeignKey(
        CleaningAssignment, on_delete=models.PROTECT, related_name="inspections"
    )
    inspected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="cleaning_inspections"
    )
    result = models.CharField(max_length=10, choices=RESULT_CHOICES)
    checklist = models.JSONField(default=dict)
    notes = models.TextField(blank=True)
    inspected_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-inspected_at", "-id")

class LostFoundItem(models.Model):

    STATUS_CHOICES = (
        ("FOUND", "Found"),
        ("CLAIMED", "Claimed"),
        ("DISPOSED", "Disposed"),
    )

    hotel = models.ForeignKey(
        Hotel,
        on_delete=models.PROTECT,
        related_name="lost_found_items",
    )

    room = models.ForeignKey(
        Room,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lost_found_items",
    )

    description = models.TextField()

    found_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="found_items",
    )

    found_at = models.DateTimeField(
        default=timezone.now,
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="FOUND",
    )

    claimed_by = models.CharField(
        max_length=200,
        blank=True,
    )

    claimed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    claimed_verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="verified_lost_found_claims",
    )

    disposed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    disposed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="disposed_lost_found_items",
    )

    def __str__(self):
        return f"Lost Item - {self.hotel.name} - Room {self.room}"

class CleaningAssignmentReassignment(models.Model):
    """Immutable audit record for a pre-start housekeeping task reassignment."""

    assignment = models.ForeignKey(
        CleaningAssignment,
        on_delete=models.PROTECT,
        related_name="reassignments",
    )
    previous_assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="housekeeping_reassignments_from",
    )
    new_assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="housekeeping_reassignments_to",
    )
    reassigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="housekeeping_reassignments_created",
    )
    reason = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")

    def __str__(self):
        return (
            f"Room {self.assignment.room.room_number}: "
            f"{self.previous_assignee} → {self.new_assignee}"
        )
