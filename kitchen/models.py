from django.db import models
from django.conf import settings
from decimal import Decimal, InvalidOperation
from django.db import transaction
from django.core.exceptions import ValidationError
from inventory.models import Stock, PurchaseOrder,Supplier
from django.utils import timezone
from inventory.models import (
    Product,
    Department,
    StockMovement,
    StockCostLayer,
    StockMovementCostAllocation,
    stock_out,
)

# from .models import ProductionIngredientUsage

User = settings.AUTH_USER_MODEL


class Recipe(models.Model):
    """
    A finished food item produced by the kitchen
    and sold by the restaurant.
    """

    name = models.CharField(max_length=150, unique=True)

    # Finished product (must be a Product tied to Restaurant stock)
    product = models.OneToOneField(
        Product,
        on_delete=models.PROTECT,
        help_text="Finished food product sold by restaurant"
    )

    is_active = models.BooleanField(default=True)

    version = models.IntegerField(default=1)

    active_version = models.ForeignKey(
        "RecipeVersion",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="active_for_recipes",
        help_text="Currently approved recipe version used for new production."
    )

    created_at = models.DateTimeField(auto_now_add=True)

    def total_cost(self):
        return sum(
            item.ingredient.cost_price * item.quantity
            for item in self.items.all()
        )

    def clean(self):
        if self.product.product_type not in ["FOOD", "SNACK", "DRINK"]:
            raise ValidationError(
                "Recipe product must be a FINISHED product."
            )
    
    def __str__(self):
        return self.name

class RecipeItem(models.Model):

    CONTROL_CHOICES = (
        ("STRICT", "Strict (No Variance)"),
        ("TOLERANCE", "Tolerance Allowed"),
        ("FLEXIBLE", "Fully Flexible"),
    )

    recipe = models.ForeignKey(
        Recipe,
        related_name="items",
        on_delete=models.CASCADE
    )

    ingredient = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        limit_choices_to={"product_type": "RAW"}
    )

    quantity = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        help_text="Quantity required per unit"
    )

    control_mode = models.CharField(
        max_length=15,
        choices=CONTROL_CHOICES,
        default="STRICT"
    )
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    tolerance_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0,
        help_text="Allowed variance % (only for TOLERANCE mode)"
    )
    tolerance_quantity = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        null=True,
        blank=True,
        default=None,
        help_text="Optional maximum absolute variance per production batch, in the ingredient's inventory base unit."
    )
    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["recipe", "ingredient"],
                name="unique_ingredient_per_recipe"
            )
        ]

class RecipeVersion(models.Model):
    """Immutable, auditable snapshot of an approved recipe configuration."""

    STATUS_CHOICES = (
        ("DRAFT", "Draft"),
        ("APPROVED", "Approved"),
        ("SUPERSEDED", "Superseded"),
    )

    recipe = models.ForeignKey(
        Recipe,
        on_delete=models.PROTECT,
        related_name="versions",
    )
    version_number = models.PositiveIntegerField()
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="DRAFT")
    change_note = models.TextField(blank=True)
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="created_recipe_versions",
    )
    approved_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="approved_recipe_versions",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    is_legacy_snapshot = models.BooleanField(
        default=False,
        help_text="True when migrated from current recipe data; historical version is not independently verified."
    )

    class Meta:
        ordering = ["recipe_id", "-version_number"]
        constraints = [
            models.UniqueConstraint(
                fields=["recipe", "version_number"],
                name="unique_recipe_version_number",
            )
        ]

    def __str__(self):
        return f"{self.recipe.name} v{self.version_number}"


class RecipeVersionItem(models.Model):
    """Ingredient and control settings frozen for a recipe version."""

    CONTROL_CHOICES = RecipeItem.CONTROL_CHOICES

    recipe_version = models.ForeignKey(
        RecipeVersion, on_delete=models.PROTECT, related_name="items"
    )
    ingredient = models.ForeignKey(Product, on_delete=models.PROTECT)
    quantity = models.DecimalField(max_digits=10, decimal_places=3)
    unit = models.CharField(max_length=20, help_text="Inventory base unit or prepared portion unit frozen in this recipe version.")
    requires_preparation = models.BooleanField(default=False)
    portion_size = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    portion_unit = models.CharField(max_length=20, default="portion")
    control_mode = models.CharField(
        max_length=15, choices=CONTROL_CHOICES, default="STRICT"
    )
    tolerance_percent = models.DecimalField(
        max_digits=5, decimal_places=2, default=0
    )
    tolerance_quantity = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        null=True,
        blank=True,
        default=None,
        help_text="Optional maximum absolute variance in the ingredient's recipe unit."
    )

    class Meta:
        ordering = ["ingredient__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["recipe_version", "ingredient"],
                name="unique_ingredient_per_recipe_version",
            )
        ]

    def __str__(self):
        return f"{self.recipe_version}: {self.ingredient} × {self.quantity} {self.unit}"


class PreparedIngredientStock(models.Model):
    """Prepared ingredient balance kept separately from ordinary bulk Stock."""
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="prepared_stock_balances")
    department = models.ForeignKey(Department, on_delete=models.PROTECT, related_name="prepared_ingredient_balances")
    quantity = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal("0.000"))
    legacy_quantity = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal("0.000"))
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["product", "department"], name="unique_prepared_stock_product_department")]


class PreparedIngredientCostLayer(models.Model):
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="prepared_portion_cost_layers")
    department = models.ForeignKey(Department, on_delete=models.PROTECT, related_name="prepared_portion_cost_layers")
    preparation_batch = models.ForeignKey("IngredientPreparationBatch", on_delete=models.PROTECT, null=True, blank=True, related_name="portion_cost_layers")
    opening_batch = models.ForeignKey("KitchenOpeningStockBatch", on_delete=models.PROTECT, null=True, blank=True, related_name="prepared_cost_layers")
    quantity_received = models.DecimalField(max_digits=12, decimal_places=3)
    quantity_remaining = models.DecimalField(max_digits=12, decimal_places=3)
    unit_cost = models.DecimalField(max_digits=14, decimal_places=4)
    received_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["received_at", "id"]
        indexes = [models.Index(fields=["product", "department", "received_at"], name="prep_portion_fifo_idx")]

class PreparedIngredientMovement(models.Model):
    MOVEMENT_CHOICES = (("IN", "Prepared"), ("OUT", "Consumed"))
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="prepared_portion_movements")
    department = models.ForeignKey(Department, on_delete=models.PROTECT, related_name="prepared_portion_movements")
    preparation_batch = models.ForeignKey("IngredientPreparationBatch", on_delete=models.PROTECT, null=True, blank=True, related_name="portion_movements")
    opening_batch = models.ForeignKey("KitchenOpeningStockBatch", on_delete=models.PROTECT, null=True, blank=True, related_name="prepared_movements")
    movement_type = models.CharField(max_length=3, choices=MOVEMENT_CHOICES)
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    reference = models.CharField(max_length=100, db_index=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)


def consume_prepared_ingredient(*, product, department, portion_quantity, user, reference):
    quantity = Decimal(str(portion_quantity))
    if not quantity.is_finite() or quantity <= 0:
        raise ValidationError("Prepared portion quantity must be greater than zero.")
    balance = PreparedIngredientStock.objects.select_for_update().filter(product=product, department=department).first()
    available = balance.quantity if balance else Decimal("0.000")
    if not balance or available < quantity:
        raise ValidationError(f"Insufficient prepared portions of {product.name}: need {quantity}, available {available}.")
    layers = PreparedIngredientCostLayer.objects.select_for_update().filter(
        product=product, department=department, quantity_remaining__gt=0
    ).order_by("received_at", "id")
    remaining, total_cost, allocations = quantity, Decimal("0.00"), []
    for layer in layers:
        if remaining <= 0:
            break
        qty = min(layer.quantity_remaining, remaining)
        amount = (qty * layer.unit_cost).quantize(Decimal("0.01"))
        layer.quantity_remaining -= qty
        layer.save(update_fields=["quantity_remaining"])
        allocations.append((layer, qty, layer.unit_cost, amount))
        total_cost += amount
        remaining -= qty
    if remaining > 0:
        raise ValidationError(f"Prepared FIFO cost layers do not cover the prepared balance for {product.name}.")
    balance.quantity -= quantity
    balance.save(update_fields=["quantity", "updated_at"])
    movement = PreparedIngredientMovement.objects.create(
        product=product, department=department, quantity=quantity,
        movement_type="OUT", created_by=user, reference=reference,
    )
    return {"movement": movement, "allocations": allocations, "total_cost": total_cost, "uncosted_quantity": Decimal("0.000"), "is_prepared": True}


class ProductionBatch(models.Model):

    recipe = models.ForeignKey(
        Recipe,
        on_delete=models.PROTECT
    )

    recipe_version = models.ForeignKey(
        "RecipeVersion",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="production_batches",
        help_text="Immutable recipe snapshot pinned to this batch."
    )

    event_order_line = models.ForeignKey(
        "billing.EventOrderLine",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="production_batches",
        help_text="Event food line fulfilled by this production batch.",
    )

    quantity_produced = models.PositiveIntegerField(
        help_text="Number of units produced"
    )

    produced_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True
    )

    created_at = models.DateTimeField(auto_now_add=True)

    is_executed = models.BooleanField(default=False)

    OVERRIDE_STATUS_CHOICES = (
        ("NONE", "No override requested"),
        ("PENDING", "Awaiting manager approval"),
        ("APPROVED", "Override approved"),
        ("REJECTED", "Override rejected"),
    )
    override_status = models.CharField(max_length=12, choices=OVERRIDE_STATUS_CHOICES, default="NONE")
    pending_actual_quantities = models.JSONField(default=dict, blank=True)
    override_reason = models.TextField(blank=True)
    override_requested_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="requested_production_overrides",
    )
    override_approved_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="approved_production_overrides",
    )
    override_approved_at = models.DateTimeField(null=True, blank=True)
    override_rejected_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="rejected_production_overrides",
    )
    override_rejected_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.recipe} x {self.quantity_produced}"

    def total_cost(self):
        
        """
        Return the actual FIFO cost consumed by this production batch.

        ProductionIngredientUsage records quantity and variance for audit.
        The authoritative monetary cost comes from the FIFO allocations
        attached to the production StockMovement.
        """
        # Each ingredient is consumed through its own stock_out call, so a
        # production batch can have multiple OUT movements with the same
        # PROD reference. Aggregate every FIFO allocation, not just the
        # first ingredient movement.
        from django.db.models import Sum

        total = StockMovementCostAllocation.objects.filter(
            movement__reference=f"PROD-{self.id}",
            movement__movement_type="OUT",
        ).aggregate(total=Sum("total_cost"))["total"]

        return total or Decimal("0.00")

    def cost_per_unit(self):
        if self.quantity_produced == 0:
            return 0
        return self.total_cost() / self.quantity_produced
    
    def calculate_variance(self):

        variance_data = []

        recipe_items = (
            self.recipe_version.items.all()
            if self.recipe_version_id
            else self.recipe.items.all()
        )
        for item in recipe_items:

            expected = item.quantity * self.quantity_produced

            actual = sum(
                u.actual_quantity
                for u in self.ingredient_usages.filter(
                    ingredient=item.ingredient
                )
            )

            variance = actual - expected

            variance_data.append({
                "ingredient": item.ingredient.name,
                "expected": expected,
                "actual": actual,
                "variance": variance,
            })

        return variance_data
    
    def calculate_variance_cost(self):
        """Estimate excess-usage cost against the recipe version pinned to this batch.

        This is an estimate at the ingredient's current cost price, not the
        authoritative FIFO cost. Actual inventory valuation remains based on
        the cost allocations recorded on stock movements.
        """
        total_loss = Decimal("0.00")
        recipe_items = (
            self.recipe_version.items.select_related("ingredient")
            if self.recipe_version_id
            else self.recipe.items.select_related("ingredient")
        )

        for item in recipe_items:
            expected = Decimal(item.quantity) * Decimal(self.quantity_produced)
            actual = sum(
                (u.actual_quantity for u in self.ingredient_usages.filter(
                    ingredient_id=item.ingredient_id
                )),
                Decimal("0.000"),
            )
            variance = actual - expected
            if variance > 0:
                total_loss += variance * item.ingredient.cost_price

        return total_loss
    # =====================================
    # EXECUTE PRODUCTION
    # =====================================
    @transaction.atomic
    def execute(self, actual_quantities: dict | None = None, allow_strict_override=False):
        # Lock the batch itself before checking is_executed. Locking only the
        # stock rows is insufficient: two requests could otherwise both pass
        # the idempotency check and produce the same batch twice.
        batch = (
            self.__class__.objects
            .select_for_update()
            .select_related(
                "recipe__product",
                "recipe__active_version",
                "recipe_version",
                "produced_by__department__hotel",
            )
            .get(pk=self.pk)
        )
        self.__dict__.update(batch.__dict__)

        if not self.recipe.is_active:
            raise ValidationError("Cannot produce inactive recipe.")

        # Pin the approved immutable snapshot before validating ingredients.
        # Validation must never fall back to mutable RecipeItem rows when this
        # batch is about to use an approved version.
        if not self.recipe_version_id:
            version = self.recipe.active_version
            if not version or version.status != "APPROVED":
                raise ValidationError(
                    "This recipe has no approved version. Ask the Head Chef to approve it."
                )
            self.recipe_version = version
            self.save(update_fields=["recipe_version"])

        if self.recipe_version.recipe_id != self.recipe_id:
            raise ValidationError("The pinned recipe version does not match this recipe.")

        if self.event_order_line_id:
            event_line = (
                self.event_order_line.__class__.objects
                .select_for_update()
                .select_related("event", "recipe")
                .get(pk=self.event_order_line_id)
            )
            if event_line.line_type != "FOOD" or event_line.recipe_id != self.recipe_id:
                raise ValidationError("The production recipe must match the linked FOOD event line.")
            if event_line.event.status != "RELEASED":
                raise ValidationError("Event production is only allowed after the event is released to operations.")
            if event_line.event.hotel_id != self.recipe.product.hotel_id:
                raise ValidationError("The event and production recipe must belong to the same hotel.")
            already_produced = (
                self.__class__.objects
                .filter(event_order_line=event_line, is_executed=True)
                .exclude(pk=self.pk)
                .aggregate(total=models.Sum("quantity_produced"))["total"] or 0
            )
            if already_produced + self.quantity_produced > event_line.quantity:
                raise ValidationError(
                    f"Production would exceed the event requirement of {event_line.quantity} portions."
                )

        # Validate hotel and kitchen assignments against the pinned snapshot.
        self._validate_producer()

        if self.is_executed:
            raise ValidationError("This production batch is already executed.")

        if self.quantity_produced <= 0:
            raise ValidationError("Production quantity must be greater than zero.")

        actual_quantities = actual_quantities or {}
        ingredient_rows = self._collect_ingredient_rows(
            actual_quantities,
            allow_strict_override=allow_strict_override,
        )

        total_cost = self._deduct_ingredients(ingredient_rows)
        self._add_finished_product(total_cost)
        self._finalize(total_cost)

    # =====================================
    # VALIDATE PRODUCER
    # =====================================
    def _validate_producer(self):

        if not self.produced_by:
            raise ValidationError("Producing user is required.")

        if self.produced_by.role != "KITCHEN":
            raise ValidationError("Only kitchen staff can execute production.")

        kitchen = self.produced_by.department

        if not kitchen:
            raise ValidationError("Producing user must belong to a department.")

        if kitchen.department_type != "KITCHEN":
            raise ValidationError(
                "Production must be executed from a kitchen department."
            )

        # Recipes and ingredients must be owned by the same hotel as
        # the kitchen performing production.
        if not self.recipe_id or not self.recipe.product_id:
            raise ValidationError("A recipe with a finished product is required.")

        if self.recipe.product.hotel_id != kitchen.hotel_id:
            raise ValidationError(
                "The recipe's finished product must belong to the kitchen's hotel."
            )

        version_items = (
            self.recipe_version.items.select_related("ingredient")
            if self.recipe_version_id
            else self.recipe.items.select_related("ingredient")
        )
        for recipe_item in version_items:
            if recipe_item.ingredient.hotel_id != kitchen.hotel_id:
                raise ValidationError(
                    f"Ingredient {recipe_item.ingredient} belongs to another hotel."
                )
            if not recipe_item.ingredient.departments.filter(pk=kitchen.pk).exists():
                raise ValidationError(
                    f"Ingredient {recipe_item.ingredient} is not assigned to this kitchen."
                )

    # =====================================
    # VALIDATE INGREDIENTS
    # =====================================
    
    def _collect_ingredient_rows(self, actual_quantities, allow_strict_override=False):

        kitchen = self.produced_by.department
        ingredient_rows = []

        recipe_items = (
            self.recipe_version.items.select_related("ingredient")
            if self.recipe_version_id
            else self.recipe.items.select_related("ingredient")
        )
        for item in recipe_items:
            if not self.recipe_version_id and item.ingredient.requires_preparation:
                raise ValidationError(
                    f"{item.ingredient} requires preparation. Create and approve a recipe version "
                    "with its ingredient quantity expressed in prepared portions before production."
                )

            # Recipe standard × number of portions, from the immutable
            # snapshot pinned to this production batch.
            expected_qty = (
                Decimal(item.quantity)
                * Decimal(self.quantity_produced)
            )

            # Actual quantity entered by the kitchen.
            # If nothing was supplied, use expected as the fallback.
            raw_entry = actual_quantities.get(
                str(item.ingredient.id),
                actual_quantities.get(item.ingredient.id, expected_qty),
            )
            raw_actual_qty = (
                raw_entry.get("quantity", expected_qty)
                if isinstance(raw_entry, dict) else raw_entry
            )
            try:
                actual_qty = Decimal(str(raw_actual_qty))
                # Optional unit-aware input is converted into the snapshot's
                # inventory base unit before variance, stock, and costing logic.
                submitted_unit = (
                    raw_entry.get("unit")
                    if isinstance(raw_entry, dict) else None
                )
                inventory_unit = (
                    getattr(item, "unit", "")
                    or getattr(item.ingredient, "base_unit", "")
                )
                if submitted_unit:
                    from .unit_conversion import convert_quantity
                    actual_qty = convert_quantity(
                        actual_qty, submitted_unit, inventory_unit
                    )
            except (InvalidOperation, TypeError, ValueError):
                raise ValidationError(
                    f"Enter a valid actual quantity for {item.ingredient}."
                )

            if not actual_qty.is_finite() or actual_qty <= 0:
                raise ValidationError(
                    f"Actual quantity must be a finite number greater than 0 for "
                    f"{item.ingredient}."
                )

            variance = actual_qty - expected_qty
            absolute_variance = abs(variance)
            variance_percent = (
                absolute_variance / expected_qty * Decimal("100")
                if expected_qty > 0 else Decimal("0")
            )
            absolute_limit = getattr(item, "tolerance_quantity", None)
            percentage_exceeded = variance_percent > Decimal(item.tolerance_percent)
            absolute_exceeded = (
                absolute_limit is not None
                and absolute_variance > Decimal(absolute_limit)
            )
            if item.control_mode == "STRICT" and variance != 0:
                approved_override = (
                    allow_strict_override
                    and self.override_status == "APPROVED"
                    and self.override_approved_by_id
                    and self.override_approved_by.role in ("MANAGER", "GENERAL_MANAGER", "DIRECTOR", "ADMIN")
                    and self.override_approved_at is not None
                    and self.override_approved_by_id != self.produced_by_id
                    and self.override_approved_by_id != self.override_requested_by_id
                )
                if not approved_override:
                    raise ValidationError(
                        f"{item.ingredient}: STRICT recipe requires exactly {expected_qty}; "
                        "variance requires an authorized manager override."
                    )
            if item.control_mode == "TOLERANCE" and (
                percentage_exceeded or absolute_exceeded
            ):
                limits = []
                if percentage_exceeded:
                    limits.append(f"{variance_percent:.2f}% exceeds {item.tolerance_percent}%")
                if absolute_exceeded:
                    limits.append(
                        f"absolute variance {absolute_variance} exceeds {absolute_limit} {inventory_unit}"
                    )
                raise ValidationError(
                    f"{item.ingredient}: variance exceeds the configured tolerance ({'; '.join(limits)})."
                )

            variance_reason = (
                str(raw_entry.get("reason", "")).strip()
                if isinstance(raw_entry, dict) else ""
            )
            if (
                item.control_mode == "FLEXIBLE"
                and (percentage_exceeded or absolute_exceeded)
                and not variance_reason
            ):
                thresholds = [f"{item.tolerance_percent}%"]
                if absolute_limit is not None:
                    thresholds.append(f"{absolute_limit} {inventory_unit}")
                raise ValidationError(
                    f"{item.ingredient}: provide a reason when variance exceeds "
                    f"the configured threshold ({' or '.join(thresholds)})."
                )

            if getattr(item, "requires_preparation", False):
                prepared = PreparedIngredientStock.objects.select_for_update().filter(product=item.ingredient, department=kitchen).first()
                available_qty = prepared.quantity if prepared else Decimal("0")
            else:
                stock = Stock.objects.select_for_update().filter(product=item.ingredient, department=kitchen).first()
                available_qty = stock.quantity if stock else Decimal("0")
            shortage_qty = max(actual_qty - available_qty, Decimal("0"))

            # Enforce the zero-negative-stock policy before any ingredient
            # is deducted. This method validates and locks every ingredient
            # first; execute() only starts deductions after this full pass
            # succeeds, so a shortage cannot leave a partially consumed batch.
            if shortage_qty > 0:
                raise ValidationError(
                    f"Insufficient stock for {item.ingredient}: "
                    f"need {actual_qty}, available {available_qty}."
                )

            ingredient_rows.append(
                (item, expected_qty, actual_qty, variance_reason, shortage_qty)
            )

        return ingredient_rows

    # =====================================
    # DEDUCT INGREDIENTS
    # =====================================
    def _deduct_ingredients(self, ingredient_rows):

        kitchen = self.produced_by.department

        total_cost = Decimal("0.00")

        for item, expected_qty, actual_qty, variance_reason, shortage_qty in ingredient_rows:

            if getattr(item, "requires_preparation", False):
                result = consume_prepared_ingredient(
                    product=item.ingredient, department=kitchen,
                    portion_quantity=actual_qty,
                    user=self.produced_by, reference=f"PROD-{self.id}",
                )
            else:
                result = stock_out(
                    product=item.ingredient, department=kitchen, quantity=actual_qty,
                    user=self.produced_by, reason="Kitchen production",
                    reference=f"PROD-{self.id}", allow_negative=False,
                    allow_uncosted_shortage=True,
                )

            uncosted_quantity = Decimal(
                str(result.get("uncosted_quantity", "0"))
            )
            if uncosted_quantity > 0:
                raise ValidationError(
                    f"Cannot complete production: {uncosted_quantity} "
                    f"{item.ingredient.base_unit} of {item.ingredient.name} "
                    "has no FIFO cost-layer coverage. Reconcile inventory "
                    "costing before producing finished goods."
                )

            total_cost += result["total_cost"]

            ProductionIngredientUsage.objects.create(
                production=self,
                ingredient=item.ingredient,
                expected_quantity=expected_qty,
                actual_quantity=actual_qty,
                variance=actual_qty - expected_qty,
                variance_reason=variance_reason,
                shortage_quantity=shortage_qty,
                uncosted_quantity=result.get("uncosted_quantity", Decimal("0")),
            )

        return total_cost

    # =====================================
    # ADD FINISHED PRODUCT
    # =====================================
    def _add_finished_product(self, total_cost):

        kitchen = self.produced_by.department

        finished_stock, _ = (
            Stock.objects
            .select_for_update()
            .get_or_create(
                product=self.recipe.product,
                department=kitchen,
                defaults={"quantity": 0}
            )
        )

        finished_stock.quantity += self.quantity_produced
        finished_stock.save(update_fields=["quantity"])

        StockMovement.objects.create(
            product=self.recipe.product,
            to_department=kitchen,
            quantity=self.quantity_produced,
            movement_type="IN",
            created_by=self.produced_by,
            reference=f"PROD-{self.id}"
        )

        # --------------------------------------
        # CREATE FIFO COST LAYER FOR PREPARED FOOD
        # --------------------------------------

        if total_cost > 0:

            unit_cost = (
                total_cost
                / Decimal(self.quantity_produced)
            )

            StockCostLayer.objects.create(
                product=self.recipe.product,
                department=kitchen,
                purchase_item=None,
                source_reference=f"PROD-{self.id}",
                quantity_received=self.quantity_produced,
                quantity_remaining=self.quantity_produced,
                unit_cost=unit_cost,
                is_opening_balance=False,
            )

    # =====================================
    # FINALIZE BATCH
    # =====================================

    def _finalize(self, total_cost):

        # --------------------------------------
        # ACCOUNTING ENTRY (RAW → FINISHED)
        # --------------------------------------
        from accounting.services.journal import post_journal_entry
        from accounting.models import Account

        hotel = self.produced_by.department.hotel

        raw_inventory = Account.objects.get(
            hotel=hotel,
            slug="inventory-asset"
        )

        finished_inventory = Account.objects.get(
            hotel=hotel,
            slug="finished-goods-inventory"
        )

        if total_cost > 0:
            post_journal_entry(
                hotel=hotel,
                description=f"Production #{self.id} - {self.recipe.name}",
                created_by=self.produced_by,
                entry_type="PRODUCTION",
                reference=f"PROD-{self.id}",
                lines=[
                    {"account": finished_inventory, "debit": total_cost},
                    {"account": raw_inventory, "credit": total_cost},
                ]
            )

        # --------------------------------------
        # FINALIZE
        # --------------------------------------
        self.is_executed = True
        self.save(update_fields=["is_executed"])

class ProductionIngredientUsage(models.Model):
    """
    Audit log of ingredients actually used during a production batch.
    Immutable once created.
    """

    production = models.ForeignKey(
        "ProductionBatch",
        related_name="ingredient_usages",
        on_delete=models.CASCADE
    )

    ingredient = models.ForeignKey(
        Product,
        on_delete=models.PROTECT
    )

    expected_quantity = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        help_text="Quantity expected based on recipe"
    )

    actual_quantity = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        help_text="Quantity actually used by kitchen"
    )

    variance = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        help_text="actual - expected"
    )

    variance_reason = models.TextField(blank=True, help_text="Reason for a material FLEXIBLE-mode variance.")

    shortage_quantity = models.DecimalField(
        max_digits=10, decimal_places=3, default=0,
        help_text="Quantity consumed beyond recorded physical stock at production time."
    )
    uncosted_quantity = models.DecimalField(
        max_digits=10, decimal_places=3, default=0,
        help_text="Consumed quantity without a matching FIFO cost layer; requires costing reconciliation."
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["ingredient__name"]

    def __str__(self):
        return (
            f"{self.ingredient} | "
            f"Exp: {self.expected_quantity} | "
            f"Act: {self.actual_quantity}"
        )

# kitchen/models.py

class KitchenSpoilageRecord(models.Model):
    """Immediate stock write-off with an auditable management review trail."""

    REASON_CHOICES = (
        ("EXPIRED", "Expired"),
        ("SPOILED", "Spoiled / contaminated"),
        ("DAMAGED", "Damaged"),
        ("OVERPRODUCTION", "Overproduction"),
        ("PREPARATION_ERROR", "Preparation error"),
        ("OTHER", "Other"),
    )
    REVIEW_STATUS_CHOICES = (
        ("PENDING", "Pending review"),
        ("REVIEWED", "Reviewed"),
    )

    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="kitchen_spoilage_records")
    department = models.ForeignKey(Department, on_delete=models.PROTECT, related_name="kitchen_spoilage_records")
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    reason_code = models.CharField(max_length=24, choices=REASON_CHOICES)
    notes = models.TextField(blank=True)
    recorded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="recorded_kitchen_spoilage")
    recorded_at = models.DateTimeField(default=timezone.now)
    stock_movement = models.OneToOneField(StockMovement, on_delete=models.PROTECT, null=True, blank=True, related_name="spoilage_record")
    cost_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    review_status = models.CharField(max_length=12, choices=REVIEW_STATUS_CHOICES, default="PENDING")
    reviewed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="reviewed_kitchen_spoilage")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True)

    class Meta:
        ordering = ["-recorded_at", "-id"]

    def __str__(self):
        return f"Spoilage #{self.pk}: {self.product} x {self.quantity}"


class IngredientRestockRequest(models.Model):
    STATUS_CHOICES = (
        ("PENDING", "Pending"),
        ("APPROVED", "Approved"),
        ("RECONCILIATION_PENDING", "Awaiting Reconciliation"),
        ("PARTIALLY_ISSUED", "Partially Issued"),   # 🔑 NEW
        ("REJECTED", "Rejected"),
        ("RECEIVED", "Received"),
    )

    requested_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True
    )

    status = models.CharField(
        max_length=24,
        choices=STATUS_CHOICES,
        default="PENDING"
    )

    note = models.TextField(blank=True)

    approved_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_ingredient_requests"
    )

    received_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def update_issue_status(self):
        """
        Recalculate fulfillment from the quantities actually issued from
        Store and the receipt state of any linked Direct Purchase.

        A request is RECEIVED only when every requested source is fulfilled.
        Partial fulfillment is reported even when one line has received
        nothing yet but another line has already been fulfilled.
        """
        if self.status in ("PENDING", "REJECTED"):
            return

        items = list(self.items.all())
        if not items:
            return

        store_items = [item for item in items if item.source == "STORE"]
        direct_items = [item for item in items if item.source == "DIRECT"]

        all_fulfilled = True
        any_fulfilled = False

        for item in store_items:
            total_issued = Decimal("0")
            for transfer in item.transfers.all():
                # A transfer record is only a request/draft until its stock
                # movement exists. Never report unexecuted transfers as issued.
                if StockMovement.objects.filter(
                    reference=f"TRANSFER-{transfer.pk}",
                    movement_type="TRANSFER",
                ).exists():
                    total_issued += transfer.quantity

            line_fulfilled = total_issued >= item.quantity
            if total_issued > 0:
                any_fulfilled = True
            if not line_fulfilled:
                all_fulfilled = False

        if direct_items:
            try:
                direct_purchase = self.direct_purchase
            except DirectPurchase.DoesNotExist:
                direct_purchase = None

            direct_fulfilled = bool(
                direct_purchase and direct_purchase.status == "RECEIVED"
            )
            direct_partially_fulfilled = bool(
                direct_purchase
                and direct_purchase.status == "PARTIALLY_RECEIVED"
            )
            if direct_fulfilled or direct_partially_fulfilled:
                any_fulfilled = True
            if not direct_fulfilled:
                all_fulfilled = False

        if all_fulfilled:
            self.status = "RECEIVED"
            if self.received_at is None:
                self.received_at = timezone.now()
        elif any_fulfilled:
            self.status = "PARTIALLY_ISSUED"
            self.received_at = None
        else:
            self.status = "APPROVED"
            self.received_at = None

        self.save(update_fields=["status", "received_at"])


    def has_direct_items(self):
        return self.items.filter(source="DIRECT").exists()

    def has_store_items(self):
        return self.items.filter(source="STORE").exists()
    


class IngredientRestockItem(models.Model):
    SOURCE_CHOICES = (
        ("STORE", "From Store"),
        ("DIRECT", "Direct Purchase"),
    )

    request = models.ForeignKey(
        IngredientRestockRequest,
        related_name="items",
        on_delete=models.CASCADE
    )

    ingredient = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        limit_choices_to={"product_type": "RAW"}
    )

    quantity = models.DecimalField(
        max_digits=10,
        decimal_places=3
    )

    source = models.CharField(
        max_length=10,
        choices=SOURCE_CHOICES
    )

    def __str__(self):
        return f"{self.ingredient} ({self.quantity})"

class DirectPurchase(models.Model):
    STATUS_CHOICES = (
        ("DRAFT", "Draft — awaiting management approval"),
        ("APPROVED", "Approved"),
        ("RECONCILIATION_PENDING", "Awaiting Reconciliation"),
        ("PAID", "Paid"),
        ("PARTIALLY_RECEIVED", "Partially Received"),
        ("RECEIVED", "Received"),
        ("REJECTED", "Rejected"),
    )

    ingredient_request = models.OneToOneField(
        "IngredientRestockRequest",
        on_delete=models.CASCADE,
        related_name="direct_purchase",
        null=True,
        blank=True
    )


    supplier = models.ForeignKey(
        Supplier,
        on_delete=models.PROTECT
    )

    requested_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        related_name="direct_purchases"
    )

    approved_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_direct_purchases"
    )

    paid_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="paid_direct_purchases"
    )

    total_cost = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0
    )

    status = models.CharField(
        max_length=24,
        choices=STATUS_CHOICES,
        default="APPROVED"
    )

    note = models.TextField(blank=True)
    payment_reference = models.CharField(max_length=100, blank=True)
    purchase_date = models.DateField(null=True, blank=True)
    payment_source = models.CharField(max_length=20, choices=(("HOTEL_FUNDS", "Hotel funds"), ("STAFF_FUNDS", "Staff funds"), ("UNPAID", "Not yet paid")), blank=True)
    receipt_reference = models.CharField(max_length=120, blank=True)
    urgent_reason = models.TextField(blank=True)
    urgent_purchase = models.BooleanField(default=False)
    goods_already_received = models.BooleanField(default=False)
    reconciliation_note = models.TextField(blank=True)
    reconciled_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="reconciled_direct_purchases")
    reconciled_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    received_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"Direct Purchase #{self.id} – {self.supplier} ({self.status})"

class DirectPurchaseItem(models.Model):
    purchase = models.ForeignKey(
        DirectPurchase,
        related_name="items",
        on_delete=models.CASCADE
    )

    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        limit_choices_to={"product_type": "RAW"}
    )

    # Purchase-facing quantity and price preserve the supplier's quoted unit.
    # quantity/unit_cost below remain normalized to inventory base units.
    purchase_quantity = models.DecimalField(
        max_digits=10, decimal_places=3, null=True, blank=True,
        help_text="Quantity ordered in the supplier purchase unit.",
    )
    purchase_unit = models.CharField(max_length=40, blank=True)
    purchase_unit_multiplier = models.DecimalField(
        max_digits=12, decimal_places=4, default=Decimal("1.0000"),
        help_text="Inventory base units represented by one supplier purchase unit, snapshotted when ordered.",
    )
    purchase_unit_cost = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text="Supplier price per purchase unit.",
    )
    quantity = models.DecimalField(max_digits=10, decimal_places=3)
    quantity_received = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        default=Decimal("0.000"),
        help_text="Cumulative quantity received in the product's base unit.",
    )
    unit_cost = models.DecimalField(
        max_digits=12,
        decimal_places=4,
        help_text="Cost per product base unit, derived from the supplier purchase-unit price.",
    )

    @property
    def outstanding_quantity(self):
        return max(Decimal("0.000"), self.quantity - self.quantity_received)

    @property
    def conversion_multiplier(self):
        value = Decimal(str(self.purchase_unit_multiplier or "1"))
        return value if value > 0 else Decimal("1")

    @property
    def received_purchase_quantity(self):
        return self.quantity_received / self.conversion_multiplier

    @property
    def outstanding_purchase_quantity(self):
        return self.outstanding_quantity / self.conversion_multiplier

    @property
    def total_cost(self):
        return self.quantity * self.unit_cost

class KitchenTicket(models.Model):

    STATUS_CHOICES = (
        ("NEW", "New"),
        ("PREPARING", "Preparing"),
        ("READY", "Ready"),
        ("SERVED", "Served"),
        ("CANCELLED", "Cancelled"),
    )

    order = models.OneToOneField(
        "restaurant.POSOrder",
        on_delete=models.CASCADE,
        related_name="kitchen_ticket"
    )

    room = models.ForeignKey(
        "rooms.Room",
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="NEW"
    )

    accepted_by = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL
    )
    
    eta_minutes = models.PositiveIntegerField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"KOT-{self.id} (Order {self.order.id})"


class KitchenTicketItem(models.Model):

    FULFILLMENT_SOURCE_CHOICES = (
        ("PRECOOKED", "Precooked"),
        ("MADE_TO_ORDER", "Fresh made-to-order"),
        ("COMBINATION", "Meal combination"),
    )

    ticket = models.ForeignKey(
        KitchenTicket,
        related_name="items",
        on_delete=models.CASCADE
    )

    menu_item = models.ForeignKey(
        "restaurant.MenuItem",
        on_delete=models.PROTECT
    )

    quantity = models.PositiveIntegerField()
    fulfillment_source = models.CharField(
        max_length=20,
        choices=FULFILLMENT_SOURCE_CHOICES,
        default="PRECOOKED",
    )
    recipe_version = models.ForeignKey(
        "RecipeVersion",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="pos_kitchen_ticket_items",
    )
    parent_combination_item = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="fresh_combination_components",
        help_text="Parent combo ticket line when this fresh-made item fulfils one combo component.",
    )

    def clean(self):
        if self.fulfillment_source == "MADE_TO_ORDER" and not self.recipe_version_id:
            raise ValidationError("Fresh-made ticket items must pin an approved recipe version.")
        if self.fulfillment_source == "COMBINATION" and self.recipe_version_id:
            raise ValidationError("Meal combinations do not use a raw-ingredient recipe.")
        if self.parent_combination_item_id:
            parent = self.parent_combination_item
            if self.fulfillment_source != "MADE_TO_ORDER":
                raise ValidationError("A fresh combination component must be made-to-order.")
            if parent.fulfillment_source != "COMBINATION" or parent.ticket_id != self.ticket_id:
                raise ValidationError("Fresh component must belong to a combination on the same Kitchen ticket.")
            from kitchen.models import MealCombinationComponent
            if not MealCombinationComponent.objects.filter(
                combination__product=parent.menu_item.product,
                component_product=self.menu_item.product,
            ).exists():
                raise ValidationError("Fresh component is not configured in the parent meal combination.")
        if self.recipe_version_id and self.recipe_version.recipe.product_id != self.menu_item.product_id:
            raise ValidationError("Ticket recipe must produce the selected menu item.")

    def __str__(self):
        return f"{self.menu_item.name} x {self.quantity}"


class MealCombinationTicketComponent(models.Model):
    """Immutable sale-time snapshot and FIFO movement for one combo component."""

    ticket_item = models.ForeignKey(
        KitchenTicketItem,
        on_delete=models.PROTECT,
        related_name="combination_components",
    )
    component_product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="meal_combination_ticket_usages",
    )
    SOURCE_CHOICES = (
        ("PRECOOKED", "Prepared Kitchen stock"),
        ("FRESH", "Fresh made-to-order"),
        ("MIXED", "Prepared and fresh"),
    )

    quantity = models.DecimalField(max_digits=14, decimal_places=3)
    prepared_quantity = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0.000"))
    fresh_quantity = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0.000"))
    source = models.CharField(max_length=12, choices=SOURCE_CHOICES, default="PRECOOKED")
    unit_cost = models.DecimalField(max_digits=18, decimal_places=6, default=Decimal("0.000000"))
    total_cost = models.DecimalField(max_digits=18, decimal_places=6, default=Decimal("0.000000"))
    stock_movement = models.OneToOneField(
        StockMovement,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="meal_combination_ticket_component",
    )
    fresh_ticket_item = models.OneToOneField(
        KitchenTicketItem,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="meal_combination_component_snapshot",
    )

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.CheckConstraint(condition=models.Q(quantity__gt=0), name="meal_combo_ticket_qty_positive"),
        ]

    def __str__(self):
        return f"{self.ticket_item.menu_item.name}: {self.component_product.name} x {self.quantity}"


class MealCombinationTicketCostAllocation(models.Model):
    """Exact FIFO layer allocation retained for accurate refund restoration."""

    component_snapshot = models.ForeignKey(
        MealCombinationTicketComponent,
        on_delete=models.PROTECT,
        related_name="cost_allocations",
    )
    original_cost_layer = models.ForeignKey(
        StockCostLayer,
        on_delete=models.PROTECT,
        related_name="meal_combination_refund_allocations",
    )
    quantity = models.DecimalField(max_digits=14, decimal_places=3)
    unit_cost = models.DecimalField(max_digits=12, decimal_places=4)
    total_cost = models.DecimalField(max_digits=18, decimal_places=6)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.CheckConstraint(condition=models.Q(quantity__gt=0), name="meal_combo_fifo_qty_positive"),
        ]


class RecipeIngredientReservation(models.Model):
    """Ingredient quantity held for a fresh-made Kitchen ticket line."""

    STATUS_CHOICES = (
        ("RESERVED", "Reserved"),
        ("CONSUMED", "Consumed"),
        ("RELEASED", "Released"),
    )

    ticket_item = models.ForeignKey(
        KitchenTicketItem, on_delete=models.PROTECT, related_name="ingredient_reservations"
    )
    recipe_version = models.ForeignKey(
        RecipeVersion, on_delete=models.PROTECT, related_name="pos_ingredient_reservations"
    )
    ingredient = models.ForeignKey(
        Product, on_delete=models.PROTECT, related_name="pos_ingredient_reservations"
    )
    department = models.ForeignKey(
        Department, on_delete=models.PROTECT, related_name="pos_ingredient_reservations"
    )
    quantity_reserved = models.DecimalField(max_digits=14, decimal_places=3)
    quantity_consumed = models.DecimalField(max_digits=14, decimal_places=3, default=Decimal("0.000"))
    requires_preparation = models.BooleanField(default=False, help_text="True when the reserved quantity is measured in prepared portions.")
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="RESERVED")
    stock_movement = models.OneToOneField(
        StockMovement, on_delete=models.PROTECT, null=True, blank=True,
        related_name="pos_ingredient_reservation"
    )
    prepared_stock_movement = models.OneToOneField(
        "PreparedIngredientMovement", on_delete=models.PROTECT, null=True, blank=True,
        related_name="pos_ingredient_reservation"
    )
    total_cost = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    reserved_at = models.DateTimeField(default=timezone.now)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["ingredient__name", "pk"]
        indexes = [
            models.Index(
                fields=["ingredient", "department", "status"],
                name="kitch_pos_reserve_idx",
            ),
            models.Index(fields=["ticket_item", "status"], name="kitch_pos_ticket_res_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(quantity_reserved__gt=0),
                name="kitch_pos_reserve_qty_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(quantity_consumed__gte=0),
                name="kitch_pos_consume_qty_nonnegative",
            ),
        ]

    def clean(self):
        if self.ticket_item_id and self.ticket_item.ticket.order.department.hotel_id != self.department.hotel_id:
            raise ValidationError("Reservation Kitchen must belong to the POS order's hotel.")
        if self.ingredient_id and self.ingredient.product_type != "RAW":
            raise ValidationError("Only raw ingredients can be reserved for fresh-made food.")
        if self.ingredient_id and self.department_id:
            if self.ingredient.hotel_id != self.department.hotel_id:
                raise ValidationError("Ingredient and Kitchen must belong to the same hotel.")
            if not self.ingredient.departments.filter(pk=self.department_id).exists():
                raise ValidationError("Ingredient is not assigned to this Kitchen.")
        if self.quantity_consumed > self.quantity_reserved:
            raise ValidationError("Consumed quantity cannot exceed the reserved quantity.")
        if self.status == "CONSUMED" and not (self.stock_movement_id or self.prepared_stock_movement_id):
            raise ValidationError("Consumed reservations must reference their stock movement.")
        if self.stock_movement_id and self.prepared_stock_movement_id:
            raise ValidationError("A reservation cannot reference both bulk and prepared stock movements.")
        if self.status == "RELEASED" and (self.stock_movement_id or self.prepared_stock_movement_id):
            raise ValidationError("Released reservations cannot have a consumption movement.")

    def __str__(self):
        return f"{self.ingredient} reserved for KOT item #{self.ticket_item_id}"

class KitchenStorageLocation(models.Model):
    """
    Physical kitchen storage area. RESTRICTED locations are visible only to
    the Kitchen Department Head; shared locations are visible to kitchen staff.
    """
    ACCESS_CHOICES = (
        ("SHARED", "Shared kitchen access"),
        ("RESTRICTED", "Head Chef only"),
    )

    department = models.ForeignKey(
        Department, on_delete=models.CASCADE, related_name="kitchen_storage_locations"
    )
    name = models.CharField(max_length=100)
    access_level = models.CharField(max_length=12, choices=ACCESS_CHOICES, default="SHARED")
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="created_kitchen_storage_locations",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["access_level", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["department", "name"],
                name="unique_kitchen_storage_location",
            )
        ]

    def __str__(self):
        return f"{self.department.name} — {self.name}"


class KitchenShiftHandover(models.Model):
    STATUS_CHOICES = (
        ("DRAFT", "Draft"),
        ("AWAITING_RECEIPT", "Awaiting incoming staff confirmation"),
        ("CONFIRMED", "Confirmed"),
        ("VARIANCE", "Discrepancy recorded"),
        ("CANCELLED", "Cancelled"),
    )

    department = models.ForeignKey(
        Department, on_delete=models.PROTECT, related_name="shift_handovers"
    )
    outgoing_user = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="kitchen_handovers_sent"
    )
    incoming_user = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="kitchen_handovers_received"
    )
    status = models.CharField(max_length=24, choices=STATUS_CHOICES, default="DRAFT")
    outgoing_note = models.TextField(blank=True)
    incoming_note = models.TextField(blank=True)
    outgoing_acknowledged = models.BooleanField(default=False)
    outgoing_acknowledged_at = models.DateTimeField(null=True, blank=True)
    incoming_acknowledged = models.BooleanField(default=False)
    incoming_acknowledged_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Kitchen handover #{self.pk} — {self.department}"


class KitchenShiftHandoverLine(models.Model):
    STOCK_KIND_CHOICES = (
        ("BULK", "Bulk stock"),
        ("PREPARED", "Prepared portions"),
        ("MANUAL", "Unregistered item"),
    )

    handover = models.ForeignKey(
        KitchenShiftHandover, on_delete=models.CASCADE, related_name="lines"
    )
    location = models.ForeignKey(
        KitchenStorageLocation, on_delete=models.PROTECT, related_name="handover_lines"
    )
    product = models.ForeignKey(
        Product, on_delete=models.PROTECT, null=True, blank=True,
        related_name="kitchen_handover_lines",
    )
    stock_kind = models.CharField(max_length=12, choices=STOCK_KIND_CHOICES, default="BULK")
    item_name = models.CharField(max_length=150)
    unit = models.CharField(max_length=20)
    system_quantity = models.DecimalField(
        max_digits=12, decimal_places=3, null=True, blank=True,
        help_text="Department-wide inventory balance captured when the outgoing handover was submitted."
    )
    outgoing_quantity = models.DecimalField(max_digits=12, decimal_places=3)
    incoming_quantity = models.DecimalField(
        max_digits=12, decimal_places=3, null=True, blank=True
    )
    discrepancy_note = models.TextField(blank=True)

    class Meta:
        ordering = ["location__name", "item_name"]

    @property
    def variance(self):
        if self.incoming_quantity is None:
            return None
        return self.incoming_quantity - self.outgoing_quantity

    def __str__(self):
        return f"{self.item_name}: {self.outgoing_quantity} {self.unit}"



class KitchenRestrictedStockLayer(models.Model):
    """
    FIFO cost layer held in a Head-Chef-only physical storage location.
    Kept separate from department stock so ordinary kitchen stock-outs cannot consume it.
    """
    department = models.ForeignKey(
        Department, on_delete=models.PROTECT, related_name="restricted_stock_layers"
    )
    location = models.ForeignKey(
        KitchenStorageLocation, on_delete=models.PROTECT, related_name="restricted_stock_layers"
    )
    product = models.ForeignKey(
        Product, on_delete=models.PROTECT, related_name="restricted_stock_layers"
    )
    source_cost_layer = models.ForeignKey(
        StockCostLayer, on_delete=models.PROTECT, related_name="restricted_stock_layers"
    )
    source_reference = models.CharField(max_length=100, blank=True, default="", db_index=True)
    quantity_received = models.DecimalField(max_digits=12, decimal_places=3)
    quantity_remaining = models.DecimalField(max_digits=12, decimal_places=3)
    unit_cost = models.DecimalField(max_digits=12, decimal_places=4)
    received_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["received_at", "pk"]
        indexes = [
            models.Index(
                fields=["product", "location", "quantity_remaining", "received_at"],
                name="kitch_restrict_fifo_idx",
            )
        ]

    def __str__(self):
        return f"{self.product} — {self.location}: {self.quantity_remaining}"


class KitchenRestrictedStockRecord(models.Model):
    """
    Head-Chef-only physical count and restricted/general inventory transfer audit record.
    """
    RECORD_TYPES = (
        ("COUNT", "Physical count"),
        ("TRANSFER", "Location transfer"),
    )

    department = models.ForeignKey(
        Department, on_delete=models.PROTECT, related_name="restricted_stock_records"
    )
    record_type = models.CharField(max_length=12, choices=RECORD_TYPES)
    source_location = models.ForeignKey(
        KitchenStorageLocation, on_delete=models.PROTECT, related_name="restricted_stock_out_records"
    )
    destination_location = models.ForeignKey(
        KitchenStorageLocation, on_delete=models.PROTECT, null=True, blank=True,
        related_name="restricted_stock_in_records",
    )
    product = models.ForeignKey(
        Product, on_delete=models.PROTECT, null=True, blank=True,
        related_name="restricted_stock_records",
    )
    item_name = models.CharField(max_length=150)
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    unit = models.CharField(max_length=20)
    reason = models.TextField()
    recorded_by = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="kitchen_restricted_stock_records"
    )
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-recorded_at", "-pk"]

    def __str__(self):
        return f"{self.get_record_type_display()}: {self.item_name} — {self.quantity} {self.unit}"

class KitchenHandoverReconciliation(models.Model):
    """
    Investigation and management approval record for discrepancies found
    during a two-party Kitchen shift handover. Creating or investigating this
    record never changes stock.
    """

    STATUS_CHOICES = (
        ("INVESTIGATING", "Under Head Chef investigation"),
        ("SUBMITTED", "Submitted for management approval"),
        ("APPROVED", "Approved for adjustment"),
        ("REJECTED", "Rejected by management"),
        ("ADJUSTED", "Inventory adjustment posted"),
        ("CLOSED", "Closed without adjustment"),
    )

    handover = models.OneToOneField(
        KitchenShiftHandover,
        on_delete=models.PROTECT,
        related_name="reconciliation",
    )
    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="handover_reconciliations",
    )
    status = models.CharField(
        max_length=16,
        choices=STATUS_CHOICES,
        default="INVESTIGATING",
    )
    opened_by = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="opened_kitchen_reconciliations",
    )
    opened_at = models.DateTimeField(default=timezone.now)
    investigation_notes = models.TextField(blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="reviewed_kitchen_reconciliations",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    approval_note = models.TextField(blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-opened_at", "-pk"]

    def __str__(self):
        return f"Reconciliation for Kitchen handover #{self.handover_id}"


class KitchenHandoverReconciliationLine(models.Model):
    """
    Investigation result for one handover line.

    verified_quantity is a fresh physical count taken during investigation;
    it is deliberately separate from the handover snapshot because stock may
    have moved since the shift change.
    """

    reconciliation = models.ForeignKey(
        KitchenHandoverReconciliation,
        on_delete=models.CASCADE,
        related_name="lines",
    )
    handover_line = models.OneToOneField(
        KitchenShiftHandoverLine,
        on_delete=models.PROTECT,
        related_name="reconciliation_line",
    )
    verified_quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        null=True,
        blank=True,
    )
    investigation_note = models.TextField(blank=True)
    adjustment_movement = models.OneToOneField(
        "inventory.StockMovement",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="kitchen_handover_reconciliation_line",
    )
    adjustment_cost = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        null=True,
        blank=True,
    )
    book_quantity_at_adjustment = models.DecimalField(
        max_digits=12, decimal_places=3, null=True, blank=True,
    )
    adjustment_quantity = models.DecimalField(
        max_digits=12, decimal_places=3, null=True, blank=True,
        help_text="Positive absolute quantity adjusted, in the product base unit.",
    )
    adjustment_unit_cost = models.DecimalField(
        max_digits=12, decimal_places=4, null=True, blank=True,
    )
    adjusted_by = models.ForeignKey(
        User, on_delete=models.PROTECT, null=True, blank=True,
        related_name="posted_kitchen_handover_adjustments",
    )
    adjusted_at = models.DateTimeField(null=True, blank=True)
    adjustment_journal = models.ForeignKey(
        "accounting.JournalEntry", on_delete=models.PROTECT,
        null=True, blank=True, related_name="kitchen_handover_adjustments",
    )

    class Meta:
        ordering = ["handover_line__location__name", "handover_line__item_name"]

    def __str__(self):
        return f"{self.handover_line.item_name} reconciliation"

class KitchenRestaurantTransfer(models.Model):
    """Auditable physical handover of finished SNACK stock to Restaurant."""

    STATUS_CHOICES = (
        ("PENDING", "Awaiting Restaurant receipt"),
        ("RECEIVED", "Received"),
        ("REJECTED", "Rejected"),
    )

    product = models.ForeignKey(
        Product, on_delete=models.PROTECT, related_name="kitchen_snack_transfers"
    )
    from_department = models.ForeignKey(
        Department, on_delete=models.PROTECT, related_name="restaurant_snack_transfers"
    )
    to_department = models.ForeignKey(
        Department, on_delete=models.PROTECT, null=True, blank=True,
        related_name="received_snack_transfers",
    )
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="PENDING")
    note = models.TextField(blank=True)
    requested_by = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="requested_kitchen_snack_transfers"
    )
    requested_at = models.DateTimeField(default=timezone.now)
    received_by = models.ForeignKey(
        User, on_delete=models.PROTECT, null=True, blank=True,
        related_name="received_kitchen_snack_transfers",
    )
    received_at = models.DateTimeField(null=True, blank=True)
    rejected_by = models.ForeignKey(
        User, on_delete=models.PROTECT, null=True, blank=True,
        related_name="rejected_kitchen_snack_transfers",
    )
    rejected_at = models.DateTimeField(null=True, blank=True)
    rejection_note = models.TextField(blank=True)

    class Meta:
        ordering = ["-requested_at", "-pk"]

    def clean(self):
        if self.quantity is None or self.quantity <= 0:
            raise ValidationError({"quantity": "Transfer quantity must be greater than zero."})
        if self.product_id:
            if self.product.product_type != "SNACK" or self.product.usage_type != "RESALE":
                raise ValidationError("Only recipe-produced SNACK resale products can be transferred to Restaurant.")
        if self.from_department_id:
            if self.from_department.department_type != "KITCHEN":
                raise ValidationError("The source department must be a Kitchen.")
            if self.product_id and self.product.hotel_id != self.from_department.hotel_id:
                raise ValidationError("The snack and Kitchen must belong to the same hotel.")
        if self.to_department_id:
            if self.to_department.department_type != "RESTAURANT":
                raise ValidationError("The destination department must be a Restaurant.")
            if self.from_department_id and self.to_department.hotel_id != self.from_department.hotel_id:
                raise ValidationError("The Kitchen and Restaurant must belong to the same hotel.")

    def __str__(self):
        return f"Kitchen → Restaurant: {self.product} x {self.quantity} ({self.status})"


class StaffFoodProduction(models.Model):
    STATUS_CHOICES = (
        ("PREPARED", "Prepared"),
        ("NOT_PREPARED", "No staff meal prepared"),
    )

    department = models.ForeignKey(
        Department, on_delete=models.PROTECT, related_name="staff_food_productions"
    )
    production_date = models.DateField(default=timezone.localdate)
    meal_name = models.CharField(max_length=150, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="PREPARED")
    recipe = models.ForeignKey(
        Recipe, on_delete=models.PROTECT, null=True, blank=True,
        related_name="staff_food_productions",
    )
    recipe_version = models.ForeignKey(
        RecipeVersion, on_delete=models.PROTECT, null=True, blank=True,
        related_name="staff_food_productions",
    )
    portions_prepared = models.PositiveIntegerField(default=0)
    portions_served = models.PositiveIntegerField(default=0)
    notes = models.TextField(blank=True)
    total_cost = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    recorded_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True,
        related_name="recorded_staff_food_productions",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-production_date", "-created_at"]

    @property
    def leftovers(self):
        return max(self.portions_prepared - self.portions_served, 0)

    def __str__(self):
        return f"Staff food {self.production_date} - {self.meal_name or self.get_status_display()}"


class StaffFoodIngredientUsage(models.Model):
    production = models.ForeignKey(
        StaffFoodProduction, on_delete=models.CASCADE, related_name="ingredient_usages"
    )
    ingredient = models.ForeignKey(
        Product, on_delete=models.PROTECT, related_name="staff_food_usages"
    )
    expected_quantity = models.DecimalField(max_digits=12, decimal_places=3, default=Decimal("0.000"))
    actual_quantity = models.DecimalField(max_digits=12, decimal_places=3)
    total_cost = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    stock_movement = models.OneToOneField(
        StockMovement, on_delete=models.PROTECT, related_name="staff_food_usage"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["ingredient__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["production", "ingredient"],
                name="unique_staff_food_ingredient_per_production",
            )
        ]

    def __str__(self):
        return f"{self.ingredient} - {self.actual_quantity} for Staff Food #{self.production_id}"



class IngredientPreparationBatch(models.Model):
    """
    Auditable raw-ingredient preparation/portioning run.

    Bulk raw stock is issued and usable yield is returned to the same
    product's Kitchen stock with a new FIFO layer carrying the original
    input cost. Normal preparation yield loss is absorbed into the usable
    output cost rather than expensed as spoilage.
    """

    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="preparation_batches",
    )
    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="ingredient_preparation_batches",
    )
    input_quantity = models.DecimalField(max_digits=12, decimal_places=3)
    usable_quantity = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    waste_quantity = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    portion_size = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    portion_count = models.PositiveIntegerField(default=0)
    total_cost = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    output_unit_cost = models.DecimalField(max_digits=14, decimal_places=4, default=Decimal("0.0000"))
    input_movement = models.OneToOneField(
        StockMovement,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="ingredient_preparation_input",
    )
    output_movement = models.OneToOneField(
        StockMovement,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="ingredient_preparation_output",
    )
    prepared_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        related_name="ingredient_preparation_batches",
    )
    notes = models.TextField(blank=True)
    is_completed = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["department", "product", "created_at"], name="kitchen_ing_dept_product_idx"),
        ]

    def clean(self):
        errors = {}
        if self.product_id and self.product.product_type not in ("RAW", "HOUSEKEEPING"):
            errors["product"] = "Only raw ingredients and Housekeeping supplies can be portioned in this workflow."
        if self.department_id and self.department.department_type not in ("KITCHEN", "STORE"):
            errors["department"] = "Ingredient preparation must be recorded against Kitchen or Store."
        if self.product_id and self.department_id:
            expected_type = "KITCHEN" if self.product.product_type == "RAW" else "STORE"
            if self.department.department_type != expected_type:
                errors["department"] = f"{self.product.product_type.title()} preparation must be recorded against {expected_type.title()}."
        if self.product_id and self.department_id and self.product.hotel_id != self.department.hotel_id:
            errors["department"] = "The ingredient and Kitchen must belong to the same hotel."
        if self.product_id and self.department_id and not self.product.departments.filter(pk=self.department_id).exists():
            errors["product"] = "The ingredient must be assigned to this preparation department."
        if self.input_quantity is None or self.input_quantity <= 0:
            errors["input_quantity"] = "Input quantity must be greater than zero."
        # portion_count is the chef-confirmed actual yield; never derive it from a standard size.
        if self.portion_count <= 0:
            errors["portion_count"] = "At least one complete portion must be produced."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.pk:
            previous = type(self).objects.filter(pk=self.pk).values_list("is_completed", flat=True).first()
            if previous:
                raise ValidationError("Completed ingredient preparation batches are immutable.")
        super().save(*args, **kwargs)

    @property
    def remaining_usable_quantity(self):
        if not self.pk:
            return Decimal("0.000")
        remaining = PreparedIngredientCostLayer.objects.filter(
            preparation_batch_id=self.pk, quantity_remaining__gt=0,
        ).aggregate(total=models.Sum("quantity_remaining"))["total"]
        return remaining or Decimal("0.000")

    @property
    def remaining_portions(self):
        return int(self.remaining_usable_quantity)

    def __str__(self):
        return f"Preparation #{self.pk}: {self.product} ({self.portion_count} portions)"


class IngredientPreparationAdditionalItem(models.Model):
    """Auditable additional raw ingredient issued during a preparation batch."""

    preparation_batch = models.ForeignKey(
        IngredientPreparationBatch,
        on_delete=models.PROTECT,
        related_name="additional_ingredients",
    )
    ingredient = models.ForeignKey(Product, on_delete=models.PROTECT)
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    unit = models.CharField(max_length=30)
    total_cost = models.DecimalField(max_digits=14, decimal_places=2)
    stock_movement = models.OneToOneField(
        StockMovement,
        on_delete=models.PROTECT,
        related_name="preparation_additional_item",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["preparation_batch", "ingredient"],
                name="unique_additional_ingredient_per_prep",
            )
        ]

    def __str__(self):
        return f"{self.preparation_batch}: {self.ingredient} × {self.quantity} {self.unit}"


class KitchenOpeningStockBatch(models.Model):
    """Immutable, one-time opening stock posting for a Kitchen department."""
    department = models.OneToOneField(Department, on_delete=models.PROTECT, related_name="kitchen_opening_stock")
    opening_date = models.DateField()
    reference = models.CharField(max_length=100, unique=True)
    total_value = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    journal_entry = models.OneToOneField("accounting.JournalEntry", on_delete=models.PROTECT, null=True, blank=True, related_name="kitchen_opening_stock")
    created_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="kitchen_opening_batches_created")
    posted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-posted_at", "-pk"]

    def __str__(self):
        return f"Kitchen opening {self.reference}"


class KitchenOpeningStockLine(models.Model):
    LINE_TYPES = (("BULK", "Bulk ingredient"), ("PREPARED", "Prepared portions"), ("FOOD", "Prepared food"))
    batch = models.ForeignKey(KitchenOpeningStockBatch, on_delete=models.PROTECT, related_name="lines")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="kitchen_opening_lines")
    line_type = models.CharField(max_length=12, choices=LINE_TYPES)
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    unit_cost = models.DecimalField(max_digits=14, decimal_places=4)
    total_value = models.DecimalField(max_digits=14, decimal_places=2)

    class Meta:
        ordering = ["product__name", "line_type"]
        constraints = [models.UniqueConstraint(fields=["batch", "product", "line_type"], name="unique_kitchen_opening_line")]


class MealCombination(models.Model):
    """A sellable prepared-food product assembled from fixed prepared portions."""

    product = models.OneToOneField(
        Product,
        on_delete=models.PROTECT,
        related_name="meal_combination",
    )
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_meal_combinations",
    )
    updated_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["product__name"]

    def clean(self):
        if self.product_id and self.product.product_type != "FOOD":
            raise ValidationError("A meal combination must be a Prepared Food product.")

    def __str__(self):
        return f"{self.product.name} combination"


class MealCombinationComponent(models.Model):
    """One fixed portion of a prepared food included in a meal combination."""

    combination = models.ForeignKey(
        MealCombination,
        on_delete=models.CASCADE,
        related_name="components",
    )
    component_product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="used_in_meal_combinations",
    )
    display_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["display_order", "component_product__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["combination", "component_product"],
                name="unique_meal_combo_component",
            ),
        ]

    def clean(self):
        if not self.combination_id or not self.component_product_id:
            return
        combo_product = self.combination.product
        component = self.component_product
        if component_id := getattr(component, "pk", None):
            if combo_product.pk == component_id:
                raise ValidationError("A meal combination cannot contain itself.")
        if component.hotel_id != combo_product.hotel_id:
            raise ValidationError("Combination components must belong to the same hotel.")
        if component.product_type != "FOOD":
            raise ValidationError("Only prepared FOOD products can be combination components.")
        if not component.departments.filter(
            department_type="KITCHEN",
            hotel_id=combo_product.hotel_id,
            is_active=True,
        ).exists():
            raise ValidationError("Each combination component must be assigned to this hotel's Kitchen.")
        if hasattr(component, "meal_combination"):
            raise ValidationError("A meal combination cannot be used as a component of another combination.")

    def __str__(self):
        return f"{self.combination.product.name} — {self.component_product.name}"
