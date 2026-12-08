from django.db import models
from django.utils import timezone
from django.conf import settings
from rooms.models import Room
from decimal import Decimal
from django.core.exceptions import ValidationError
from inventory.models import Hotel, Supplier, Product


class MaintenanceLocation(models.Model):
    """A non-room physical area within a hotel that can have maintenance issues."""

    LOCATION_TYPES = (
        ("RECEPTION", "Reception"),
        ("LOBBY", "Lobby"),
        ("KITCHEN", "Kitchen"),
        ("RESTAURANT", "Restaurant / Dining Area"),
        ("LAUNDRY", "Laundry"),
        ("CORRIDOR", "Hallway / Corridor"),
        ("STAIRWELL", "Stairwell"),
        ("GROUNDS", "Grounds"),
        ("PARKING", "Parking"),
        ("GATE", "Gate / Entrance"),
        ("OFFICE", "Office"),
        ("STORE", "Store / Warehouse"),
        ("GYM", "Gym"),
        ("PUBLIC_AREA", "Other Public Area"),
        ("PLANT_ROOM", "Plant / Utility Room"),
        ("OTHER", "Other"),
    )

    STATUS_CHOICES = (
        ("ACTIVE", "Active"),
        ("INACTIVE", "Inactive"),
        ("UNDER_MAINTENANCE", "Under Maintenance"),
    )

    hotel = models.ForeignKey(
        Hotel,
        on_delete=models.CASCADE,
        related_name="maintenance_locations",
    )
    name = models.CharField(max_length=150)
    building = models.CharField(max_length=120, blank=True)
    floor = models.CharField(max_length=80, blank=True)
    area_code = models.CharField(max_length=40, blank=True)
    location_type = models.CharField(max_length=30, choices=LOCATION_TYPES, default="OTHER")
    description = models.TextField(blank=True)
    responsible_departments = models.ManyToManyField(
        "inventory.Department",
        blank=True,
        related_name="maintenance_locations",
    )
    status = models.CharField(max_length=25, choices=STATUS_CHOICES, default="ACTIVE")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["hotel__name", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["hotel", "name"],
                name="unique_maintenance_location_per_hotel",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.hotel})"


class MaintenanceScheduleCycle(models.Model):
    """A dated preventive-maintenance obligation and its completion record."""

    schedule = models.ForeignKey(
        "MaintenanceSchedule",
        on_delete=models.CASCADE,
        related_name="cycles",
    )
    due_date = models.DateField()
    work_order = models.OneToOneField(
        "MaintenanceTicket",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="schedule_cycle",
    )
    completed_at = models.DateTimeField(null=True, blank=True)
    completion_note = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["due_date", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["schedule", "due_date"],
                name="unique_maintenance_schedule_cycle_due",
            )
        ]

    @property
    def is_completed_on_time(self):
        return bool(self.completed_at and timezone.localtime(self.completed_at).date() <= self.due_date)

    @property
    def is_completed_late(self):
        return bool(self.completed_at and timezone.localtime(self.completed_at).date() > self.due_date)


class MaintenanceTicket(models.Model):

    PRIORITY_CHOICES = (
        ("LOW", "Low"),
        ("MEDIUM", "Medium"),
        ("HIGH", "High"),
    )

    STATUS_CHOICES = (
        ("OPEN", "Open"),
        ("IN_PROGRESS", "In Progress"),
        ("RESOLVED", "Resolved"),
    )

    COMPLETION_CHOICES = (
        ("ROOM_READY", "Room Ready"),
        (
            "HOUSEKEEPING_REQUIRED",
            "Housekeeping Required",
        ),
        (
            "NOT_APPLICABLE",
            "Room Not Affected",
        ),
    )

    room = models.ForeignKey(
        Room,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="maintenance_tickets",
    )

    location = models.ForeignKey(
        "MaintenanceLocation",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="maintenance_tickets",
    )
    
    schedule = models.ForeignKey(
        "MaintenanceSchedule",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="work_orders",
    )
    asset = models.ForeignKey(
        "MaintenanceAsset",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="maintenance_tickets",
    )

    description = models.TextField()

    reported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="reported_maintenance",
    )

    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_maintenance",
    )

    room_status_before_maintenance = models.CharField(
        max_length=20,
        choices=Room.STATUS_CHOICES,
        null=True,
        blank=True,
    )

    priority = models.CharField(
        max_length=10,
        choices=PRIORITY_CHOICES,
        default="MEDIUM",
    )

    blocks_room_sale = models.BooleanField(
        default=False,
        help_text="Only enable when the room is unsafe or unusable and must be removed from sale.",
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="OPEN",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    resolved_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    resolution_note = models.TextField(
        blank=True,
        default="",
    )

    completion_outcome = models.CharField(
        max_length=30,
        choices=COMPLETION_CHOICES,
        blank=True,
        default="",
    )
    @property
    def material_total(self):
        return sum(
            (
                material.total_cost
                for material in self.material_entries.all()
            ),
            Decimal("0.00"),
        )

    @property
    def labour_total(self):
        return sum(
            (
                labour.amount
                for labour in self.labour_entries.all()
            ),
            Decimal("0.00"),
        )

    @property
    def total_maintenance_cost(self):
        return (
            self.material_total
            + self.labour_total
        )

    def __str__(self):
        if self.room_id:
            target = f"Room {self.room.room_number}"
        elif self.location_id:
            target = self.location.name
        else:
            target = "Unspecified location"
        return f"{target} - {self.status}"

    def clean(self):
        from django.core.exceptions import ValidationError
        if bool(self.room_id) == bool(self.location_id):
            raise ValidationError(
                "A maintenance ticket must reference either a room or a non-room location, not both."
            )
    
class MaintenanceWorkNote(models.Model):

    ticket = models.ForeignKey(
        MaintenanceTicket,
        on_delete=models.CASCADE,
        related_name="work_notes",
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="maintenance_work_notes",
    )

    note = models.TextField()

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return (
            f"Work note for Maintenance Ticket "
            f"#{self.ticket_id}"
        )

class MaintenanceLabour(models.Model):

    LABOUR_TYPE_CHOICES = (
        ("INTERNAL", "Internal"),
        ("OUTSOURCED", "Outsourced"),
    )

    ticket = models.ForeignKey(
        MaintenanceTicket,
        on_delete=models.CASCADE,
        related_name="labour_entries",
    )

    labour_type = models.CharField(
        max_length=20,
        choices=LABOUR_TYPE_CHOICES,
    )

    technician = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="maintenance_labour",
    )

    supplier = models.ForeignKey(
        Supplier,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="maintenance_jobs",
    )

    description = models.TextField()

    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="created_maintenance_labour",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

class MaintenanceMaterial(models.Model):

    SOURCE_CHOICES = (
        ("STORE", "From Maintenance Store"),
        ("DIRECT", "Direct Purchase"),
    )

    ticket = models.ForeignKey(
        MaintenanceTicket,
        on_delete=models.CASCADE,
        related_name="material_entries",
    )

    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="maintenance_materials",
    )

    source = models.CharField(
        max_length=10,
        choices=SOURCE_CHOICES,
    )

    # For DIRECT purchases, received_quantity is accepted delivery quantity
    # and quantity is the amount actually installed/consumed on the work order.
    # STORE materials are consumed immediately, so both values are equal.
    quantity = models.DecimalField(
        max_digits=12,
        decimal_places=2,
    )

    received_quantity = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
    )

    unit_cost = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
    )

    supplier = models.ForeignKey(
        Supplier,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="maintenance_materials",
    )

    description = models.TextField(
        blank=True,
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="created_maintenance_materials",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    @property
    def total_cost(self):
        # Work-order cost reflects materials actually used, not merely delivered.
        return self.quantity * self.unit_cost

    @property
    def remaining_quantity(self):
        if self.source != "DIRECT":
            return Decimal("0.00")
        return max(self.received_quantity - self.quantity, Decimal("0.00"))

    @property
    def received_cost(self):
        return self.received_quantity * self.unit_cost

    def __str__(self):
        return (
            f"{self.ticket_id} - "
            f"{self.product.name} - "
            f"{self.quantity}"
        )

# ============================================================
# MAINTENANCE ASSET
# ============================================================

class MaintenanceAsset(models.Model):

    CONDITION_CHOICES = (
        ("NEW", "New"),
        ("GOOD", "Good"),
        ("FAIR", "Fair"),
        ("POOR", "Poor"),
        ("DAMAGED", "Damaged"),
    )

    hotel = models.ForeignKey(
        Hotel,
        on_delete=models.PROTECT,
        related_name="maintenance_assets",
    )

    room = models.ForeignKey(
        Room,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="maintenance_assets",
    )

    location = models.ForeignKey(
        "MaintenanceLocation",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="assets",
    )

    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="equipment_assets",
    )

    purchase_item = models.ForeignKey(
        "inventory.PurchaseItem",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="registered_assets",
    )

    asset_tag = models.CharField(max_length=50, unique=True, blank=True)

    name = models.CharField(
        max_length=150,
    )

    asset_type = models.CharField(
        max_length=100,
        blank=True,
    )

    serial_number = models.CharField(
        max_length=100,
        blank=True,
    )

    manufacturer = models.CharField(
        max_length=100,
        blank=True,
    )

    model_number = models.CharField(
        max_length=100,
        blank=True,
    )

    purchase_date = models.DateField(null=True, blank=True)
    purchase_cost = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    warranty_expiry = models.DateField(null=True, blank=True)
    condition = models.CharField(max_length=12, choices=CONDITION_CHOICES, default="GOOD")

    is_active = models.BooleanField(
        default=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        ordering = ["name"]

    def clean(self):
        if self.room_id and self.location_id:
            raise ValidationError("An equipment asset can be assigned to a room or a non-room location, not both.")
        if self.room_id and self.room.hotel_id != self.hotel_id:
            raise ValidationError("The selected room must belong to the asset hotel.")
        if self.location_id and self.location.hotel_id != self.hotel_id:
            raise ValidationError("The selected location must belong to the asset hotel.")
        if self.product_id and self.product.hotel_id != self.hotel_id:
            raise ValidationError("The equipment product must belong to the asset hotel.")

    def save(self, *args, **kwargs):
        if not self.asset_tag:
            super().save(*args, **kwargs)
            self.asset_tag = f"EQ-{self.hotel_id}-{self.pk:06d}"
            super().save(update_fields=["asset_tag"])
            return
        super().save(*args, **kwargs)

    def __str__(self):

        if self.room_id:
            return f"{self.name} - Room {self.room.room_number}"
        if self.location_id:
            return f"{self.name} - {self.location.name}"
        return self.name


# ============================================================
# PREVENTIVE MAINTENANCE SCHEDULE
# ============================================================

class MaintenanceSchedule(models.Model):

    asset = models.ForeignKey(
        MaintenanceAsset,
        on_delete=models.CASCADE,
        related_name="schedules",
    )

    name = models.CharField(
        max_length=150,
    )

    interval_days = models.PositiveIntegerField(
        help_text="Number of days between maintenance activities.",
    )

    next_due_date = models.DateField()

    is_active = models.BooleanField(
        default=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        ordering = ["next_due_date", "name"]

    def __str__(self):
        return (
            f"{self.asset.name} - "
            f"{self.name}"
        )

class MaintenanceDirectPurchaseRequest(models.Model):
    """A technician's request to buy a part directly for one work order."""

    STATUS_CHOICES = (
        ("PENDING", "Pending approval"),
        ("REJECTED", "Rejected"),
        ("APPROVED", "Approved — purchase order required"),
        ("PARTIALLY_RECEIVED", "Partially received"),
        ("FULFILLED", "Fulfilled"),
    )

    ticket = models.ForeignKey(
        MaintenanceTicket, on_delete=models.PROTECT,
        related_name="direct_purchase_requests",
    )
    product = models.ForeignKey(
        Product, on_delete=models.PROTECT, null=True, blank=True,
        related_name="maintenance_direct_purchase_requests",
    )
    requested_item_name = models.CharField(max_length=150, blank=True)
    requested_unit = models.CharField(max_length=20, default="pcs")
    requested_quantity = models.PositiveIntegerField()
    reason = models.TextField(blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="maintenance_direct_purchase_requests",
    )
    status = models.CharField(max_length=24, choices=STATUS_CHOICES, default="PENDING")
    manager_note = models.TextField(blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name="reviewed_maintenance_purchase_requests",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    purchase_order = models.OneToOneField(
        "inventory.PurchaseOrder", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="maintenance_direct_request",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"Direct purchase request #{self.pk} · Work order #{self.ticket_id}"
