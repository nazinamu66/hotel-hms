"""Availability and mixed prepared/fresh fulfilment for fixed-portion meal combinations."""
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from inventory.models import Stock, StockCostLayer, stock_out
from kitchen.models import (
    MealCombination, MealCombinationTicketComponent,
    MealCombinationTicketCostAllocation, KitchenTicketItem, Recipe,
)
from kitchen.services.availability import calculate_recipe_makeable_portions


def meal_combination_availability(*, product, department):
    """Return complete combo capacity using prepared component stock plus fresh recipes."""
    combination = (
        MealCombination.objects.filter(product=product)
        .prefetch_related("components__component_product")
        .first()
    )
    if combination is None or department is None:
        return {"available_quantity": 0, "components": []}

    rows = []
    maximum = None
    for component in combination.components.all():
        component_product = component.component_product
        stock = Stock.objects.filter(
            product=component_product, department=department
        ).first()
        physical = stock.quantity if stock else Decimal("0")
        costed = sum(
            StockCostLayer.objects.filter(
                product=component_product,
                department=department,
                quantity_remaining__gt=0,
            ).values_list("quantity_remaining", flat=True),
            Decimal("0"),
        )
        prepared_available = max(min(physical, costed), Decimal("0"))
        prepared_quantity = int(prepared_available)

        recipe = (
            Recipe.objects.select_related("active_version")
            .filter(product=component_product, is_active=True)
            .first()
        )
        fresh_quantity = 0
        recipe_version_id = None
        if recipe:
            try:
                fresh = calculate_recipe_makeable_portions(
                    recipe=recipe, department=department
                )
            except ValidationError:
                fresh = {"max_portions": 0, "recipe_version_id": None}
            fresh_quantity = int(fresh["max_portions"])
            recipe_version_id = fresh.get("recipe_version_id")

        component_total = prepared_quantity + fresh_quantity
        maximum = component_total if maximum is None else min(maximum, component_total)
        rows.append({
            "product": component_product,
            "physical_quantity": physical,
            "costed_quantity": costed,
            "prepared_quantity": prepared_quantity,
            "fresh_quantity": fresh_quantity,
            "available_quantity": component_total,
            "recipe_version_id": recipe_version_id,
        })

    if len(rows) < 2:
        return {"available_quantity": 0, "components": rows}
    return {"available_quantity": max(maximum or 0, 0), "components": rows}


@transaction.atomic
def consume_meal_combination(*, ticket_item, combination, department, user, reference):
    """Consume prepared component stock and reserve recipe ingredients for fresh components."""
    ticket_item = (
        ticket_item.__class__.objects.select_for_update()
        .select_related("menu_item__product", "ticket")
        .get(pk=ticket_item.pk)
    )
    if ticket_item.fulfillment_source != "COMBINATION":
        raise ValidationError("Only combination ticket items can fulfil combination components.")
    if ticket_item.menu_item.product_id != combination.product_id:
        raise ValidationError("The configured combination does not match this Kitchen ticket item.")
    if combination.product.hotel_id != department.hotel_id:
        raise ValidationError("Combination and Kitchen must belong to the same hotel.")

    components = list(
        combination.components.select_related("component_product").order_by(
            "component_product_id"
        )
    )
    if len(components) < 2:
        raise ValidationError("This meal combination needs at least two configured components.")

    availability = meal_combination_availability(
        product=combination.product, department=department
    )
    if availability["available_quantity"] < ticket_item.quantity:
        raise ValidationError(
            f"Insufficient component stock or ingredients for {combination.product.name}. "
            f"Complete combinations available: {availability['available_quantity']}."
        )
    rows_by_product = {row["product"].pk: row for row in availability["components"]}
    prepared_total_cost = Decimal("0.000000")

    for component in components:
        product = component.component_product
        row = rows_by_product[product.pk]
        required = Decimal(ticket_item.quantity)
        prepared_quantity = min(required, Decimal(row["prepared_quantity"]))
        fresh_quantity = required - prepared_quantity
        movement = None
        allocations = []
        prepared_cost = Decimal("0.000000")
        fresh_ticket_item = None

        if prepared_quantity > 0:
            result = stock_out(
                product=product,
                department=department,
                quantity=prepared_quantity,
                user=user,
                reason=f"Prepared component for {combination.product.name}",
                reference=reference,
                allow_negative=False,
                allow_uncosted_shortage=False,
            )
            if result.get("uncosted_quantity", Decimal("0")) > 0:
                raise ValidationError(
                    f"{product.name} has uncosted prepared stock and cannot fulfil this combination."
                )
            movement = result["movement"]
            allocations = result["allocations"]
            prepared_cost = result["total_cost"]
            prepared_total_cost += prepared_cost

        if fresh_quantity > 0:
            if not row["recipe_version_id"]:
                raise ValidationError(
                    f"{product.name} has insufficient prepared stock and no approved fresh recipe."
                )
            from restaurant.models import MenuItem
            menu_item = MenuItem.objects.filter(
                product=product, is_active=True
            ).first()
            if not menu_item:
                raise ValidationError(
                    f"{product.name} is not registered as an active Kitchen menu item."
                )
            from kitchen.models import RecipeVersion
            recipe_version = RecipeVersion.objects.select_related("recipe").get(
                pk=row["recipe_version_id"], status="APPROVED"
            )
            fresh_ticket_item = KitchenTicketItem.objects.create(
                ticket=ticket_item.ticket,
                menu_item=menu_item,
                quantity=int(fresh_quantity),
                fulfillment_source="MADE_TO_ORDER",
                recipe_version=recipe_version,
                parent_combination_item=ticket_item,
            )
            from kitchen.services.pos_fulfillment import reserve_recipe_ingredients
            reserve_recipe_ingredients(
                ticket_item=fresh_ticket_item,
                recipe_version=recipe_version,
                department=department,
            )

        source = (
            "MIXED" if prepared_quantity and fresh_quantity
            else "PRECOOKED" if prepared_quantity
            else "FRESH"
        )
        snapshot = MealCombinationTicketComponent.objects.create(
            ticket_item=ticket_item,
            component_product=product,
            quantity=required,
            prepared_quantity=prepared_quantity,
            fresh_quantity=fresh_quantity,
            source=source,
            unit_cost=(
                prepared_cost / prepared_quantity
                if prepared_quantity else Decimal("0.000000")
            ),
            total_cost=prepared_cost,
            stock_movement=movement,
            fresh_ticket_item=fresh_ticket_item,
        )
        for allocation in allocations:
            MealCombinationTicketCostAllocation.objects.create(
                component_snapshot=snapshot,
                original_cost_layer=allocation["layer"],
                quantity=allocation["quantity"],
                unit_cost=allocation["unit_cost"],
                total_cost=allocation["total_cost"],
            )

    return {
        "prepared_total_cost": prepared_total_cost,
        "components": list(ticket_item.combination_components.select_related("component_product")),
    }
