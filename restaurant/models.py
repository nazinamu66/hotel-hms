from django.db import models, transaction
from django.conf import settings
from inventory.models import Product, Department, stock_out
from django.utils import timezone
from inventory.models import Stock,StockMovement
from kitchen.models import KitchenTicket, KitchenTicketItem
from billing.models import Charge, Payment, Folio
from rooms.models import Room
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db.models import Q
from accounting.models import BusinessDay



# from inventory.services.stock import stock_in  # adjust import if needed


User = settings.AUTH_USER_MODEL


# =========================
# MENU ITEM (WHAT IS SOLD)
# =========================
class MenuItem(models.Model):
    CATEGORY_CHOICES = (
        ('DRINK', 'Drink'),
        ('FOOD', 'Food'),
        ('SERVICE', 'Service'),
    )

    name = models.CharField(max_length=150)
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    price = models.DecimalField(max_digits=10, decimal_places=2)
    category = models.CharField(
        max_length=10,
        choices=CATEGORY_CHOICES,
        default='DRINK'
    )
    is_active = models.BooleanField(default=True)
    is_breakfast_item = models.BooleanField(
        default=False,
        help_text="Allow this existing menu item to be selected for complimentary breakfast redemptions.",
    )

    def save(self, *args, **kwargs):
        if self.product_id:
            if self.product.product_type in ("FOOD", "SNACK"):
                self.category = "FOOD"
            elif self.product.product_type == "DRINK":
                self.category = "DRINK"
            elif self.product.product_type == "SERVICE":
                self.category = "SERVICE"

        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} ({self.category})"
    
    def get_cost_price(self):
    # If product has a recipe → calculate from ingredients
        if hasattr(self.product, "recipe"):
            return self.product.recipe.total_cost()

        # Otherwise fallback (e.g. drinks)
        return self.product.cost_price


    def get_profit(self):
        return self.price - self.get_cost_price()
    
    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["product"],
                name="unique_menu_item_per_product"
            )
        ]


User = settings.AUTH_USER_MODEL




class POSOrder(models.Model):

    STATUS_CHOICES = (
        ('OPEN', 'Open'),
        ('CHARGED', 'Charged'),
        ('PAID', 'Paid'),
        ('CANCELLED', 'Cancelled'),
    )

    department = models.ForeignKey(Department, on_delete=models.PROTECT)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)

    folio = models.ForeignKey(
        Folio,
        on_delete=models.PROTECT,
        related_name="pos_orders"
    )

    total_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='OPEN'
    )
    shift = models.ForeignKey(
        "restaurant.Shift",
        on_delete=models.PROTECT,
        related_name="orders",
        null=True,
        blank=True
    )

    table = models.ForeignKey(
        "restaurant.RestaurantTable",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="orders"
    )

    business_day = models.ForeignKey(
        BusinessDay,
        on_delete=models.PROTECT,
        null=True,
        blank=True
    )

    created_at = models.DateTimeField(auto_now_add=True)
    is_posted = models.BooleanField(default=False)
    is_cogs_posted = models.BooleanField(default=False)
    # Refund tracking
    is_refunded = models.BooleanField(default=False)
    refunded_at = models.DateTimeField(null=True, blank=True)
    refunded_by = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="refunded_orders"
    )
    refund_reason = models.TextField(blank=True)
    is_complimentary_breakfast = models.BooleanField(
        default=False,
        help_text="Order redeems a complimentary breakfast entitlement and is not guest revenue.",
    )

    def __str__(self):
        return f"POS-{self.id} ({self.status})"

    # -----------------------------------------
    # 🔒 Internal Safety Check (Hotel Isolation)
    # -----------------------------------------
    def _validate_hotel_integrity(self):

        if not self.department:
            raise ValidationError("Order must belong to a department.")

        hotel = self.department.hotel

        if not hotel:
            raise ValidationError("Department must belong to a hotel.")

        if self.created_by and self.created_by.department:
            if self.created_by.department.hotel != hotel:
                raise ValidationError("User and order must belong to same hotel.")

        if self.folio and hasattr(self.folio, "hotel"):
            if self.folio.hotel != hotel:
                raise ValidationError("Folio and order must belong to same hotel.")

        return hotel

    # =====================================
    # CHARGE ORDER
    # =====================================
    @transaction.atomic
    def charge_order(self):

        if self.status != "OPEN":
            raise ValidationError("Only OPEN orders can be charged.")
        if self.is_complimentary_breakfast and self.folio.folio_type != "ROOM":
            raise ValidationError("Complimentary breakfast must be assigned to a guest room folio.")

        hotel = self._validate_hotel_integrity()

        total = Decimal("0.00")

        restaurant = self.department

        # Resolve the Kitchen for prepared FOOD.
        kitchen = (
            Department.objects
            .filter(
                hotel=restaurant.hotel,
                department_type="KITCHEN",
                is_active=True,
            )
            .first()
        )

        has_food_items = self.items.filter(
            menu_item__product__product_type="FOOD"
        ).exists()
        if has_food_items and not kitchen:
            raise ValidationError("Kitchen department not found.")

        # =========================
        # PROCESS ORDER ITEMS
        # =========================
        food_fulfillment = {}

        for item in self.items.select_related("menu_item__product"):

            product = item.menu_item.product
            if product.hotel_id != hotel.pk:
                raise ValidationError(
                    "Every POS menu item must belong to the same hotel as the order."
                )
            qty = item.quantity
            total += qty * item.price

            if not product.is_stock_item():
                continue

            if product.product_type in ("DRINK", "SNACK"):
                stock_department = restaurant
                result = stock_out(
                    product=product,
                    department=stock_department,
                    quantity=qty,
                    user=self.created_by,
                    reason=("Complimentary breakfast redemption" if self.is_complimentary_breakfast else "Restaurant POS sale"),
                    reference=(f"COMP-BREAKFAST-{self.id}" if self.is_complimentary_breakfast else f"POS-{self.id}"),
                )
                item.cost_at_sale = result["total_cost"] / Decimal(qty)
                item.save(update_fields=["cost_at_sale"])
                continue

            if product.product_type != "FOOD":
                continue

            from kitchen.models import MealCombination
            combination = MealCombination.objects.select_for_update().filter(
                product=product
            ).first()
            if combination:
                from kitchen.services.meal_combinations import meal_combination_availability
                availability = meal_combination_availability(
                    product=product, department=kitchen
                )
                if availability["available_quantity"] < qty:
                    component_status = "; ".join(
                        f"{row['product'].name}: prepared={row['prepared_quantity']}, "
                        f"fresh={row['fresh_quantity']}, total={row['available_quantity']}"
                        for row in availability["components"]
                    )
                    raise ValidationError(
                        f"Insufficient Kitchen stock or ingredients for {product.name}. "
                        f"Complete combinations available: {availability['available_quantity']}. "
                        f"Component capacity: {component_status or 'no configured components'}."
                    )
                food_fulfillment[item.pk] = {
                    "combination": combination,
                    "precooked_quantity": qty,
                    "fresh_quantity": 0,
                    "recipe_version": None,
                }
                item.precooked_quantity = qty
                item.fresh_quantity = 0
                item.save(update_fields=["precooked_quantity", "fresh_quantity"])
                continue

            stock = Stock.objects.select_for_update().filter(
                product=product, department=kitchen
            ).first()
            finished_available = stock.quantity if stock else Decimal("0")
            precooked_qty = max(min(qty, int(finished_available)), 0)
            fresh_qty = qty - precooked_qty

            recipe = None
            recipe_version = None
            if fresh_qty:
                from kitchen.models import Recipe
                recipe = (
                    Recipe.objects.select_for_update().select_related("active_version")
                    .filter(product=product, is_active=True)
                    .first()
                )
                recipe_version = recipe.active_version if recipe else None
                if not recipe_version or recipe_version.status != "APPROVED":
                    raise ValidationError(
                        f"{item.menu_item.name} has insufficient precooked stock and no approved fresh recipe."
                    )

            if precooked_qty:
                result = stock_out(
                    product=product,
                    department=kitchen,
                    quantity=precooked_qty,
                    user=self.created_by,
                    reason=("Complimentary breakfast redemption" if self.is_complimentary_breakfast else "Restaurant POS sale"),
                    reference=(f"COMP-BREAKFAST-{self.id}" if self.is_complimentary_breakfast else f"POS-{self.id}"),
                    allow_negative=False,
                    allow_uncosted_shortage=False,
                )
                item.cost_at_sale = result["total_cost"] / Decimal(precooked_qty)
            else:
                item.cost_at_sale = Decimal("0.000000")

            item.precooked_quantity = precooked_qty
            item.fresh_quantity = fresh_qty
            item.save(update_fields=["cost_at_sale", "precooked_quantity", "fresh_quantity"])
            food_fulfillment[item.pk] = {
                "precooked_quantity": precooked_qty,
                "fresh_quantity": fresh_qty,
                "recipe_version": recipe_version,
            }

        # =========================
        # CREATE SOURCE-AWARE KITCHEN TICKET
        # =========================
        food_items = [
            item
            for item in self.items.select_related("menu_item__product")
            if item.menu_item.product.product_type == "FOOD"
        ]

        if food_items:
            ticket = KitchenTicket.objects.create(
                order=self,
                room=self.folio.room if self.folio.folio_type == "ROOM" else None,
            )

            for item in food_items:
                fulfillment = food_fulfillment.get(item.pk, {})
                precooked_qty = fulfillment.get("precooked_quantity", item.quantity)
                fresh_qty = fulfillment.get("fresh_quantity", 0)
                recipe_version = fulfillment.get("recipe_version")
                combination = fulfillment.get("combination")

                if combination:
                    combination_ticket_item = KitchenTicketItem.objects.create(
                        ticket=ticket,
                        menu_item=item.menu_item,
                        quantity=item.quantity,
                        fulfillment_source="COMBINATION",
                    )
                    from kitchen.services.meal_combinations import consume_meal_combination
                    result = consume_meal_combination(
                        ticket_item=combination_ticket_item,
                        combination=combination,
                        department=kitchen,
                        user=self.created_by,
                        reference=f"POS-COMBO-{self.id}-{item.pk}",
                    )
                    item.cost_at_sale = (
                        result["prepared_total_cost"] / Decimal(item.quantity)
                    )
                    item.save(update_fields=["cost_at_sale"])
                    continue

                if precooked_qty:
                    KitchenTicketItem.objects.create(
                        ticket=ticket,
                        menu_item=item.menu_item,
                        quantity=precooked_qty,
                        fulfillment_source="PRECOOKED",
                    )
                if fresh_qty:
                    fresh_ticket_item = KitchenTicketItem.objects.create(
                        ticket=ticket,
                        menu_item=item.menu_item,
                        quantity=fresh_qty,
                        fulfillment_source="MADE_TO_ORDER",
                        recipe_version=recipe_version,
                    )
                    from kitchen.services.pos_fulfillment import reserve_recipe_ingredients
                    try:
                        reserve_recipe_ingredients(
                            ticket_item=fresh_ticket_item,
                            recipe_version=recipe_version,
                            department=kitchen,
                        )
                    except ValidationError:
                        raise ValidationError(
                            f"{item.menu_item.name} is no longer available for fresh preparation. Refresh the POS and try again."
                        )

        # =========================
        # CREATE FOLIO CHARGE
        # =========================
        if not self.is_complimentary_breakfast:
            Charge.objects.create(
                folio=self.folio,
                description=f"Restaurant Order #{self.id}",
                department=self.department,
                amount=total,
                reference=f"POS-{self.id}",
            )

        # =========================
        # FINALIZE ORDER
        # =========================
        self.total_amount = total
        self.status = "CHARGED"
        self.save(
            update_fields=[
                "total_amount",
                "status",
            ]
        )
        
    # =====================================
    # PAY ORDER
    # =====================================
    @transaction.atomic
    def pay_order(self, method="CASH", account=None):

        if self.is_complimentary_breakfast:
            raise ValidationError("Complimentary breakfast orders cannot receive guest payments.")

        if self.status != "CHARGED":
            raise ValidationError("Only CHARGED orders can be paid.")

        self._validate_hotel_integrity()

        payment = Payment.objects.create(
            folio=self.folio,
            allocation_tracking_enabled=True,
            applied_amount=self.total_amount,
            amount=self.total_amount,
            method=method,
            account=account,
            shift=self.shift,
            collected_by=self.created_by,
            reference=f"POS-{self.id}"
        )

        charge = Charge.objects.get(
            folio=self.folio,
            reference=f"POS-{self.id}",
            amount=self.total_amount,
        )
        from billing.services.charge_allocations import allocate_payment_to_charge
        allocate_payment_to_charge(payment, charge)

        self.status = "PAID"
        self.save(update_fields=["status"])

    @transaction.atomic
    def refund(order, user, reason=""):

        from restaurant.workflows.refund_order import refund_order

        return refund_order(
            order=order,
            user=user,
            reason=reason,
        )
# =========================
# POS ORDER ITEM (LINE ITEM)
# =========================
class POSOrderItem(models.Model):
    order = models.ForeignKey(
        POSOrder,
        related_name='items',
        on_delete=models.CASCADE
    )
    menu_item = models.ForeignKey(MenuItem, on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField()
    price = models.DecimalField(max_digits=10, decimal_places=2)
    # Preserve fractional unit costs from FIFO allocations. Currency totals
    # are rounded by the accounting layer, but unit cost must retain enough
    # precision for small quantities and recipe-produced food.
    cost_at_sale = models.DecimalField(
        max_digits=18,
        decimal_places=6,
        default=0
    )
    # Null means a legacy line whose full quantity was fulfilled from stock.
    precooked_quantity = models.PositiveIntegerField(null=True, blank=True, default=None)
    fresh_quantity = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f"{self.menu_item} x {self.quantity}"

    def line_total(self):
        return self.quantity * self.price


class Shift(models.Model):

    STATUS_CHOICES = (
        ("OPEN", "Open"),
        ("CLOSED", "Closed"),
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="restaurant_shifts"
    )

    department = models.ForeignKey(
        "inventory.Department",
        on_delete=models.PROTECT
    )

    opened_at = models.DateTimeField(auto_now_add=True)

    closed_at = models.DateTimeField(
        null=True,
        blank=True
    )

    opening_cash = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0
    )

    closing_cash = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True
    )

    status = models.CharField(
        max_length=10,
        choices=STATUS_CHOICES,
        default="OPEN"
    )

    notes = models.TextField(blank=True)

class Meta:
    ordering = ["-opened_at"]


def close(self, closing_cash):

    self.closing_cash = closing_cash
    self.closed_at = timezone.now()
    self.status = "CLOSED"

    self.save()


def __str__(self):
    return f"{self.user} - {self.opened_at}"


def save(self, *args, **kwargs):
    if (
        not self.pk
        and self.status == "OPEN"
        and self.department_id
        and self.department.department_type == "RESTAURANT"
    ):
        existing = (
            Shift.objects
            .filter(
                department=self.department,
                status="OPEN",
            )
            .exclude(pk=self.pk)
            .first()
        )

        if existing:
            raise ValueError(
                "This Restaurant department already has an open shift."
            )

    super().save(*args, **kwargs)

class RestaurantTable(models.Model):

    department = models.ForeignKey(
        "inventory.Department",
        on_delete=models.PROTECT
    )

    name = models.CharField(max_length=50)

    capacity = models.PositiveIntegerField(default=4)

    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name

class RestaurantSpoilageRecord(models.Model):
    """Restaurant stock loss awaiting management approval before write-off."""

    REASON_CHOICES = (
        ("OPENED", "Opened / unsealed"),
        ("DAMAGED", "Damaged / broken"),
        ("SPOILED", "Spoiled / contaminated"),
        ("EXPIRED", "Expired"),
        ("OTHER", "Other"),
    )
    STATUS_CHOICES = (
        ("PENDING", "Pending approval"),
        ("APPROVED", "Approved"),
        ("REJECTED", "Rejected"),
    )

    product = models.ForeignKey(
        Product, on_delete=models.PROTECT, related_name="restaurant_spoilage_records"
    )
    department = models.ForeignKey(
        Department, on_delete=models.PROTECT, related_name="restaurant_spoilage_records"
    )
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    reason_code = models.CharField(max_length=20, choices=REASON_CHOICES)
    notes = models.TextField(blank=True)
    reported_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, related_name="reported_restaurant_spoilage"
    )
    reported_at = models.DateTimeField(default=timezone.now)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="PENDING")
    approved_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="approved_restaurant_spoilage"
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    rejected_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="rejected_restaurant_spoilage"
    )
    rejected_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True)
    stock_movement = models.OneToOneField(
        StockMovement, on_delete=models.PROTECT, null=True, blank=True,
        related_name="restaurant_spoilage_record"
    )
    cost_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    journal_entry = models.ForeignKey(
        "accounting.JournalEntry", on_delete=models.PROTECT, null=True, blank=True,
        related_name="restaurant_spoilage_records"
    )

    class Meta:
        ordering = ["-reported_at", "-id"]

    def __str__(self):
        return f"Restaurant spoilage #{self.pk}: {self.product} x {self.quantity}"


class ComplimentaryBreakfastRedemption(models.Model):
    """Audit record proving a room's one breakfast entitlement was redeemed."""

    folio = models.ForeignKey(
        "billing.Folio", on_delete=models.PROTECT, related_name="breakfast_redemptions"
    )
    room = models.ForeignKey(
        "rooms.Room", on_delete=models.PROTECT, related_name="breakfast_redemptions"
    )
    source_charge = models.ForeignKey(
        "billing.Charge", on_delete=models.PROTECT, related_name="breakfast_redemptions"
    )
    order = models.OneToOneField(
        POSOrder, on_delete=models.PROTECT, related_name="breakfast_redemption"
    )
    room_night_date = models.DateField()
    breakfast_date = models.DateField()
    redeemed_by = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="complimentary_breakfast_redemptions"
    )
    redeemed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-redeemed_at", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["room", "breakfast_date"], name="unique_room_breakfast_redemption_per_day"),
            models.UniqueConstraint(fields=["source_charge"], name="unique_breakfast_redemption_per_room_night"),
        ]

    def clean(self):
        if self.order_id:
            if not self.order.is_complimentary_breakfast:
                raise ValidationError("Redemption order must be marked as complimentary breakfast.")
            if self.order.folio_id != self.folio_id:
                raise ValidationError("Redemption order and folio must match.")
        if self.folio_id and self.room_id and self.folio.room_id != self.room_id:
            raise ValidationError("Redemption room and folio room must match.")
        if self.source_charge_id and self.source_charge.folio_id != self.folio_id:
            raise ValidationError("Qualifying room charge and folio must match.")

    def __str__(self):
        return "Breakfast redemption: folio %s on %s" % (self.folio_id, self.breakfast_date)
