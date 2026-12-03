from decimal import Decimal, InvalidOperation

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from inventory.models import (
    Product,
    Stock,
    StockCostLayer,
    StockMovement,
    stock_out,
)
from kitchen.models import IngredientPreparationBatch, PreparedIngredientStock


@transaction.atomic
def prepare_raw_ingredient(
    *,
    product,
    department,
    input_quantity,
    usable_quantity,
    portion_size,
    user,
    notes="",
):
    """
    Portion bulk Kitchen raw stock and return usable yield to stock.

    All quantities are in the Product base unit. FIFO input cost is carried
    into the usable output layer. Preparation yield loss is recorded on the
    batch and absorbed into the cost of usable output.
    """
    try:
        input_quantity = Decimal(str(input_quantity))
        usable_quantity = Decimal(str(usable_quantity))
        portion_size = Decimal(str(portion_size))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError("Enter valid preparation quantities.")

    values = (input_quantity, usable_quantity, portion_size)
    if any(not value.is_finite() for value in values):
        raise ValidationError("Preparation quantities must be finite numbers.")
    if input_quantity <= 0:
        raise ValidationError("Input quantity must be greater than zero.")
    if usable_quantity <= 0 or usable_quantity > input_quantity:
        raise ValidationError("Usable output must be greater than zero and cannot exceed input.")
    if portion_size <= 0:
        raise ValidationError("Portion size must be greater than zero.")

    locked_product = Product.objects.select_for_update().get(pk=product.pk)
    if locked_product.product_type != "RAW" or not locked_product.is_active:
        raise ValidationError("Select an active raw ingredient.")
    if not locked_product.requires_preparation:
        raise ValidationError("This ingredient is not configured to require preparation.")
    configured_size = Decimal(str(locked_product.standard_portion_size or "0"))
    if configured_size <= 0 or portion_size != configured_size:
        raise ValidationError("Use the standard portion size configured on the product.")
    if locked_product.hotel_id != department.hotel_id:
        raise ValidationError("The ingredient and Kitchen must belong to the same hotel.")
    if not locked_product.departments.filter(pk=department.pk).exists():
        raise PermissionDenied("This ingredient is not assigned to the selected Kitchen.")

    if (
        getattr(user, "role", None) != "KITCHEN"
        or getattr(user, "department_id", None) != department.pk
        or department.department_type != "KITCHEN"
    ):
        raise PermissionDenied("Only staff assigned to this Kitchen can prepare its ingredients.")

    portion_count = int(usable_quantity // portion_size)
    if portion_count < 1:
        raise ValidationError(
            f"The usable output must be at least one portion of {portion_size} {locked_product.base_unit}."
        )

    batch = IngredientPreparationBatch(
        product=locked_product,
        department=department,
        input_quantity=input_quantity,
        usable_quantity=usable_quantity,
        waste_quantity=input_quantity - usable_quantity,
        portion_size=portion_size,
        portion_count=portion_count,
        prepared_by=user,
        notes=(notes or "").strip(),
    )
    batch.full_clean()
    batch.save()

    input_result = stock_out(
        product=locked_product,
        department=department,
        quantity=input_quantity,
        user=user,
        reason=f"Ingredient preparation #{batch.pk} - bulk issue",
        reference=f"PREP-{batch.pk}-INPUT",
        allow_negative=False,
        allow_uncosted_shortage=False,
    )
    if Decimal(str(input_result.get("uncosted_quantity", "0"))) > 0:
        raise ValidationError(
            "Preparation cannot proceed because the issued ingredient quantity is not fully covered by FIFO cost layers."
        )

    total_cost = Decimal(str(input_result["total_cost"] or "0")).quantize(Decimal("0.01"))
    if total_cost <= 0:
        raise ValidationError(
            "Preparation requires a positive, traceable FIFO cost. Reconcile the ingredient's cost layers first."
        )

    prepared_stock, _ = PreparedIngredientStock.objects.select_for_update().get_or_create(
        product=locked_product, department=department,
        defaults={"quantity": Decimal("0.000")},
    )
    prepared_stock.quantity += usable_quantity
    prepared_stock.save(update_fields=["quantity", "updated_at"])

    output_movement = StockMovement.objects.create(
        product=locked_product,
        to_department=department,
        quantity=usable_quantity,
        movement_type="IN",
        created_by=user,
        reference=f"PREP-{batch.pk}-OUTPUT",
    )

    output_unit_cost = (total_cost / usable_quantity).quantize(Decimal("0.0001"))
    StockCostLayer.objects.create(
        product=locked_product,
        department=department,
        source_reference=f"PREP-{batch.pk}",
        quantity_received=usable_quantity,
        quantity_remaining=usable_quantity,
        unit_cost=output_unit_cost,
        is_opening_balance=False,
        received_at=timezone.now(),
    )

    batch.input_movement = input_result["movement"]
    batch.output_movement = output_movement
    batch.total_cost = total_cost
    batch.output_unit_cost = output_unit_cost
    batch.is_completed = True
    # Bypass the completed-record immutability guard only for this first
    # completion write; the row is still inside the same atomic transaction.
    IngredientPreparationBatch.objects.filter(pk=batch.pk).update(
        input_movement=input_result["movement"],
        output_movement=output_movement,
        total_cost=total_cost,
        output_unit_cost=output_unit_cost,
        is_completed=True,
    )
    batch.refresh_from_db()
    return batch
