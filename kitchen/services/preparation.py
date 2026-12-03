from decimal import Decimal, InvalidOperation

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from inventory.models import Product, stock_out
from kitchen.models import IngredientPreparationBatch, PreparedIngredientStock, PreparedIngredientCostLayer, PreparedIngredientMovement


@transaction.atomic
def prepare_raw_ingredient(*, product, department, input_quantity, portion_count, user, notes=""):
    """Issue bulk stock and record the chef-confirmed count of equal portions."""
    try:
        input_quantity = Decimal(str(input_quantity))
        portion_count = int(portion_count)
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError("Enter a valid bulk quantity and whole-number portion count.")
    if not input_quantity.is_finite() or input_quantity <= 0:
        raise ValidationError("Bulk quantity used must be greater than zero.")
    if portion_count <= 0:
        raise ValidationError("Actual portions created must be at least one.")

    product = Product.objects.select_for_update().get(pk=product.pk)
    if product.product_type != "RAW" or not product.is_active or not product.requires_preparation:
        raise ValidationError("Select an active RAW ingredient configured to require preparation.")
    if product.hotel_id != department.hotel_id:
        raise ValidationError("The ingredient and Kitchen must belong to the same hotel.")
    if not product.departments.filter(pk=department.pk).exists():
        raise PermissionDenied("This ingredient is not assigned to the selected Kitchen.")
    if getattr(user, "role", None) != "KITCHEN" or getattr(user, "department_id", None) != department.pk or department.department_type != "KITCHEN":
        raise PermissionDenied("Only staff assigned to this Kitchen can prepare its ingredients.")

    batch = IngredientPreparationBatch(
        product=product, department=department, input_quantity=input_quantity,
        portion_count=portion_count, prepared_by=user, notes=(notes or "").strip(),
    )
    batch.full_clean()
    batch.save()

    result = stock_out(
        product=product, department=department, quantity=input_quantity, user=user,
        reason=f"Ingredient preparation #{batch.pk} - bulk issue",
        reference=f"PREP-{batch.pk}-INPUT", allow_negative=False,
        allow_uncosted_shortage=False,
    )
    if Decimal(str(result.get("uncosted_quantity", "0"))) > 0:
        raise ValidationError("Bulk input is not fully covered by FIFO cost layers.")
    total_cost = Decimal(str(result.get("total_cost") or "0")).quantize(Decimal("0.01"))
    if total_cost <= 0:
        raise ValidationError("Preparation requires a positive, traceable FIFO cost.")
    unit_cost = (total_cost / Decimal(portion_count)).quantize(Decimal("0.0001"))

    balance, _ = PreparedIngredientStock.objects.select_for_update().get_or_create(
        product=product, department=department,
        defaults={"quantity": Decimal("0.000"), "legacy_quantity": Decimal("0.000")},
    )
    balance.quantity += Decimal(portion_count)
    balance.save(update_fields=["quantity", "updated_at"])
    PreparedIngredientCostLayer.objects.create(
        product=product, department=department, preparation_batch=batch,
        quantity_received=Decimal(portion_count), quantity_remaining=Decimal(portion_count),
        unit_cost=unit_cost, received_at=timezone.now(),
    )
    PreparedIngredientMovement.objects.create(
        product=product, department=department, preparation_batch=batch,
        movement_type="IN", quantity=Decimal(portion_count),
        reference=f"PREP-{batch.pk}-PORTIONS-IN", created_by=user,
    )
    IngredientPreparationBatch.objects.filter(pk=batch.pk).update(
        input_movement=result["movement"], total_cost=total_cost,
        output_unit_cost=unit_cost, is_completed=True,
    )
    batch.refresh_from_db()
    return batch
