from decimal import Decimal, InvalidOperation

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from inventory.models import Product, stock_out
from kitchen.models import (
    IngredientPreparationBatch,
    IngredientPreparationAdditionalItem,
    PreparedIngredientStock,
    PreparedIngredientCostLayer,
    PreparedIngredientMovement,
)


@transaction.atomic
def prepare_raw_ingredient(
    *, product, department, input_quantity, portion_count, user,
    notes="", additional_ingredients=None,
):
    """Issue bulk and optional additional ingredients, then record actual yield."""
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
    if (
        getattr(user, "role", None) != "KITCHEN"
        or getattr(user, "department_id", None) != department.pk
        or department.department_type != "KITCHEN"
    ):
        raise PermissionDenied("Only staff assigned to this Kitchen can prepare its ingredients.")

    rows = []
    seen = set()
    for row in additional_ingredients or []:
        ingredient = row.get("ingredient")
        quantity = row.get("quantity")
        if ingredient is None and quantity in (None, ""):
            continue
        if ingredient is None or quantity in (None, ""):
            raise ValidationError("Each additional ingredient needs a product and quantity.")
        try:
            quantity = Decimal(str(quantity))
        except (InvalidOperation, TypeError, ValueError):
            raise ValidationError("Enter a valid quantity for every additional ingredient.")
        if not quantity.is_finite() or quantity <= 0:
            raise ValidationError("Additional ingredient quantities must be greater than zero.")
        ingredient = Product.objects.select_for_update().get(pk=ingredient.pk)
        if ingredient.pk == product.pk:
            raise ValidationError("The main preparation ingredient cannot also be added as an additional ingredient.")
        if ingredient.pk in seen:
            raise ValidationError(f"{ingredient.name} was added more than once. Combine its quantity into one row.")
        seen.add(ingredient.pk)
        if ingredient.product_type != "RAW" or not ingredient.is_active:
            raise ValidationError(f"{ingredient.name} must be an active RAW ingredient.")
        if ingredient.hotel_id != department.hotel_id:
            raise ValidationError(f"{ingredient.name} does not belong to this hotel's inventory.")
        if not ingredient.departments.filter(pk=department.pk).exists():
            raise ValidationError(f"{ingredient.name} is not assigned to this Kitchen.")
        rows.append((ingredient, quantity))

    batch = IngredientPreparationBatch(
        product=product, department=department, input_quantity=input_quantity,
        portion_count=portion_count, prepared_by=user, notes=(notes or "").strip(),
    )
    batch.full_clean()
    batch.save()

    main_result = stock_out(
        product=product, department=department, quantity=input_quantity, user=user,
        reason=f"Ingredient preparation #{batch.pk} - bulk issue",
        reference=f"PREP-{batch.pk}-INPUT", allow_negative=False,
        allow_uncosted_shortage=False,
    )
    if Decimal(str(main_result.get("uncosted_quantity", "0"))) > 0:
        raise ValidationError("Bulk input is not fully covered by FIFO cost layers.")
    main_cost = Decimal(str(main_result.get("total_cost") or "0")).quantize(Decimal("0.01"))
    if main_cost <= 0:
        raise ValidationError("Preparation requires a positive, traceable FIFO cost.")

    total_cost = main_cost
    for index, (ingredient, quantity) in enumerate(rows, start=1):
        result = stock_out(
            product=ingredient, department=department, quantity=quantity, user=user,
            reason=f"Ingredient preparation #{batch.pk} - additional ingredient",
            reference=f"PREP-{batch.pk}-ADDITIONAL-{index}",
            allow_negative=False, allow_uncosted_shortage=False,
        )
        if Decimal(str(result.get("uncosted_quantity", "0"))) > 0:
            raise ValidationError(
                f"{ingredient.name} is not fully covered by FIFO cost layers."
            )
        line_cost = Decimal(str(result.get("total_cost") or "0")).quantize(Decimal("0.01"))
        if line_cost <= 0:
            raise ValidationError(f"{ingredient.name} requires a positive, traceable FIFO cost.")
        IngredientPreparationAdditionalItem.objects.create(
            preparation_batch=batch,
            ingredient=ingredient,
            quantity=quantity,
            unit=ingredient.base_unit,
            total_cost=line_cost,
            stock_movement=result["movement"],
        )
        total_cost += line_cost

    total_cost = total_cost.quantize(Decimal("0.01"))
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
        input_movement=main_result["movement"], total_cost=total_cost,
        output_unit_cost=unit_cost, is_completed=True,
    )
    batch.refresh_from_db()
    return batch
