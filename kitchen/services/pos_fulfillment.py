"""Transactional ingredient reservation and FIFO consumption for fresh POS food."""
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from inventory.models import Stock, StockCostLayer, stock_out
from kitchen.models import RecipeIngredientReservation, RecipeVersion
from kitchen.unit_conversion import convert_quantity


@transaction.atomic
def reserve_recipe_ingredients(*, ticket_item, recipe_version, department):
    """Reserve every approved-recipe ingredient for a ticket line without moving stock."""
    ticket_item = (
        ticket_item.__class__.objects.select_for_update()
        .select_related("ticket__order__department", "menu_item__product")
        .get(pk=ticket_item.pk)
    )
    if ticket_item.fulfillment_source != "MADE_TO_ORDER":
        raise ValidationError("Only fresh-made ticket items can reserve recipe ingredients.")
    recipe_version = (
        RecipeVersion.objects.select_for_update()
        .select_related("recipe")
        .get(pk=recipe_version.pk)
    )
    if ticket_item.ingredient_reservations.filter(status__in=("RESERVED", "CONSUMED")).exists():
        raise ValidationError("This ticket item already has ingredient reservations.")
    if (
        recipe_version.status != "APPROVED"
        or recipe_version.recipe.product_id != ticket_item.menu_item.product_id
        or ticket_item.recipe_version_id != recipe_version.pk
    ):
        raise ValidationError("The approved recipe does not match this menu item or ticket snapshot.")
    if department.department_type != "KITCHEN" or department.hotel_id != ticket_item.ticket.order.department.hotel_id:
        raise ValidationError("The reservation Kitchen must belong to the POS order's hotel.")

    recipe_items = list(recipe_version.items.select_related("ingredient").order_by("ingredient_id"))
    if not recipe_items:
        raise ValidationError("The approved recipe has no ingredients.")

    requirements = []
    for recipe_item in recipe_items:
        ingredient = recipe_item.ingredient
        if ingredient.product_type != "RAW" or ingredient.hotel_id != department.hotel_id:
            raise ValidationError("The approved recipe contains an invalid raw ingredient.")
        if not ingredient.departments.filter(pk=department.pk).exists():
            raise ValidationError(f"{ingredient.name} is not assigned to this Kitchen.")
        required = convert_quantity(
            recipe_item.quantity, recipe_item.unit, ingredient.base_unit
        ) * Decimal(ticket_item.quantity)
        if required <= 0:
            raise ValidationError(f"{ingredient.name} has an invalid recipe quantity.")
        requirements.append((ingredient, required))

    ingredient_ids = [ingredient.pk for ingredient, _required in requirements]
    stocks = {
        row.product_id: row
        for row in Stock.objects.select_for_update().filter(
            department=department, product_id__in=ingredient_ids
        ).order_by("product_id")
    }
    costed_balances = {
        row["product_id"]: row["quantity"]
        for row in StockCostLayer.objects.filter(
            department=department,
            product_id__in=ingredient_ids,
            quantity_remaining__gt=0,
        ).values("product_id").annotate(quantity=Sum("quantity_remaining"))
    }
    active_reserved = {
        row["ingredient_id"]: row["quantity"]
        for row in RecipeIngredientReservation.objects.filter(
            department=department,
            ingredient_id__in=ingredient_ids,
            status="RESERVED",
        ).values("ingredient_id").annotate(quantity=Sum("quantity_reserved"))
    }

    for ingredient, required in requirements:
        stock = stocks.get(ingredient.pk)
        physical = stock.quantity if stock else Decimal("0.000")
        costed = costed_balances.get(ingredient.pk, Decimal("0.000"))
        available = min(physical, costed) - active_reserved.get(
            ingredient.pk, Decimal("0.000")
        )
        if available < required:
            raise ValidationError(
                f"Insufficient available ingredients to prepare {ticket_item.menu_item.name}."
            )

    reservations = [
        RecipeIngredientReservation.objects.create(
            ticket_item=ticket_item,
            recipe_version=recipe_version,
            ingredient=ingredient,
            department=department,
            quantity_reserved=required,
        )
        for ingredient, required in requirements
    ]
    return reservations


@transaction.atomic
def consume_recipe_reservations(*, ticket_item, user):
    """Consume held ingredients through the inventory FIFO engine exactly once."""
    ticket_item = ticket_item.__class__.objects.select_for_update().get(pk=ticket_item.pk)
    reservations = list(
        RecipeIngredientReservation.objects.select_for_update()
        .filter(ticket_item=ticket_item, status="RESERVED")
        .select_related("ingredient", "department")
        .order_by("ingredient_id", "pk")
    )
    if not reservations:
        if ticket_item.fulfillment_source == "MADE_TO_ORDER":
            raise ValidationError("Fresh-made ticket item has no active ingredient reservations.")
        return {"total_cost": Decimal("0.00"), "reservations": []}

    total_cost = Decimal("0.00")
    for reservation in reservations:
        result = stock_out(
            product=reservation.ingredient,
            department=reservation.department,
            quantity=reservation.quantity_reserved,
            user=user,
            reason="Fresh made-to-order POS preparation",
            reference=f"POS-FRESH-{ticket_item.pk}",
            allow_negative=False,
            allow_uncosted_shortage=False,
            respect_reservations=False,
        )
        if result.get("uncosted_quantity", Decimal("0")) > 0:
            raise ValidationError(
                f"{reservation.ingredient.name} has uncosted stock; fresh preparation cannot proceed."
            )
        reservation.quantity_consumed = reservation.quantity_reserved
        reservation.stock_movement = result["movement"]
        reservation.total_cost = result["total_cost"]
        reservation.status = "CONSUMED"
        reservation.resolved_at = timezone.now()
        reservation.save(update_fields=[
            "quantity_consumed", "stock_movement", "total_cost", "status", "resolved_at"
        ])
        total_cost += result["total_cost"]

    return {"total_cost": total_cost, "reservations": reservations}


@transaction.atomic
def release_recipe_reservations(*, ticket_item):
    """Release held quantities only while they remain unconsumed."""
    ticket_item = ticket_item.__class__.objects.select_for_update().get(pk=ticket_item.pk)
    reservations = list(
        RecipeIngredientReservation.objects.select_for_update().filter(
            ticket_item=ticket_item, status="RESERVED"
        )
    )
    for reservation in reservations:
        reservation.status = "RELEASED"
        reservation.resolved_at = timezone.now()
        reservation.save(update_fields=["status", "resolved_at"])
    return len(reservations)
