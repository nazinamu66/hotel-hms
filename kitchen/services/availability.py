from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Sum

from inventory.models import Stock, StockCostLayer
from kitchen.models import PreparedIngredientStock, PreparedIngredientCostLayer, RecipeIngredientReservation
from kitchen.unit_conversion import convert_quantity


def calculate_recipe_makeable_portions(*, recipe, department):
    """
    Calculate the maximum portions Kitchen can make from an approved recipe.

    Ordinary ingredients use department Stock. Prepared ingredients use
    their separate prepared balance and PREP FIFO layers, measured in the
    approved recipe version's snapshotted portion units.

    This is a read-only availability estimate. POS order reservations and
    final locked stock validation are handled by the POS fulfilment workflow.
    Do not expose ingredient-level data through the Restaurant POS.
    """
    unavailable = {
        "available": False,
        "max_portions": 0,
        "reason": None,
        "recipe_version_id": None,
    }

    if department.department_type != "KITCHEN":
        raise ValidationError("Recipe availability must be calculated for a Kitchen department.")
    if recipe.product.hotel_id != department.hotel_id:
        raise ValidationError("The recipe and Kitchen must belong to the same hotel.")
    if not recipe.is_active:
        unavailable["reason"] = "INACTIVE_RECIPE"
        return unavailable

    version = recipe.active_version
    if not version or version.status != "APPROVED" or version.recipe_id != recipe.pk:
        unavailable["reason"] = "NO_APPROVED_RECIPE"
        return unavailable

    items = list(version.items.select_related("ingredient").all())
    if not items:
        unavailable["reason"] = "EMPTY_RECIPE"
        return unavailable

    ingredient_ids = [item.ingredient_id for item in items]
    balances = {
        row["product_id"]: row["quantity"]
        for row in Stock.objects.filter(
            department=department, product_id__in=ingredient_ids,
        ).values("product_id", "quantity")
    }
    costed_balances = {
        row["product_id"]: row["quantity"]
        for row in StockCostLayer.objects.filter(
            department=department, product_id__in=ingredient_ids,
            quantity_remaining__gt=0,
        ).values("product_id").annotate(quantity=Sum("quantity_remaining"))
    }
    prepared_balances = {
        row["product_id"]: row["quantity"]
        for row in PreparedIngredientStock.objects.filter(
            department=department, product_id__in=ingredient_ids,
        ).values("product_id", "quantity")
    }
    prepared_costed_balances = {
        row["product_id"]: row["quantity"]
        for row in PreparedIngredientCostLayer.objects.filter(
            department=department, product_id__in=ingredient_ids,
            quantity_remaining__gt=0,
        ).values("product_id").annotate(quantity=Sum("quantity_remaining"))
    }
    reserved_bulk_balances = {
        row["ingredient_id"]: row["quantity"]
        for row in RecipeIngredientReservation.objects.filter(
            department=department, ingredient_id__in=ingredient_ids,
            status="RESERVED", requires_preparation=False,
        ).values("ingredient_id").annotate(quantity=Sum("quantity_reserved"))
    }
    reserved_prepared_balances = {
        row["ingredient_id"]: row["quantity"]
        for row in RecipeIngredientReservation.objects.filter(
            department=department, ingredient_id__in=ingredient_ids,
            status="RESERVED", requires_preparation=True,
        ).values("ingredient_id").annotate(quantity=Sum("quantity_reserved"))
    }

    makeable_portions = None
    for item in items:
        ingredient = item.ingredient
        if ingredient.product_type != "RAW":
            raise ValidationError(
                f"{ingredient.name} is not a raw ingredient in the approved recipe."
            )
        if ingredient.hotel_id != department.hotel_id:
            raise ValidationError(
                f"{ingredient.name} belongs to another hotel."
            )
        if not ingredient.departments.filter(pk=department.pk).exists():
            raise ValidationError(
                f"{ingredient.name} is not assigned to {department.name}."
            )

        if item.requires_preparation:
            if item.quantity <= 0:
                raise ValidationError(f"{ingredient.name} has an invalid prepared-portion quantity in the approved recipe.")
            available_quantity = max(
                min(
                    Decimal(str(prepared_balances.get(ingredient.pk, Decimal("0")))),
                    Decimal(str(prepared_costed_balances.get(ingredient.pk, Decimal("0")))),
                ) - Decimal(str(reserved_prepared_balances.get(ingredient.pk, Decimal("0")))),
                Decimal("0"),
            )
            required_per_portion = Decimal(str(item.quantity))
        else:
            required_per_portion = convert_quantity(
                item.quantity, item.unit, ingredient.base_unit,
            )
            if required_per_portion <= 0:
                raise ValidationError(
                    f"{ingredient.name} has an invalid quantity in the approved recipe."
                )
            available_quantity = max(
                min(
                    Decimal(str(balances.get(ingredient.pk, Decimal("0")))),
                    Decimal(str(costed_balances.get(ingredient.pk, Decimal("0")))),
                ) - Decimal(str(reserved_bulk_balances.get(ingredient.pk, Decimal("0")))),
                Decimal("0"),
            )
        ingredient_portions = int(available_quantity // required_per_portion)
        makeable_portions = (
            ingredient_portions
            if makeable_portions is None
            else min(makeable_portions, ingredient_portions)
        )

    return {
        "available": bool(makeable_portions and makeable_portions > 0),
        "max_portions": makeable_portions or 0,
        "reason": None if makeable_portions and makeable_portions > 0 else "INSUFFICIENT_INGREDIENTS",
        "recipe_version_id": version.pk,
    }
