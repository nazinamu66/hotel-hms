"""Availability and FIFO consumption for fixed-portion meal combinations."""
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction

from inventory.models import Stock, StockCostLayer, stock_out
from kitchen.models import (\n    MealCombination, MealCombinationTicketComponent,\n    MealCombinationTicketCostAllocation,\n)


def meal_combination_availability(*, product, department):
    """Maximum complete combos supported by physical and FIFO-costed component stock."""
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
        available = max(min(physical, costed), Decimal("0"))
        # One portion of each component is required for every combo.
        possible = int(available)
        maximum = possible if maximum is None else min(maximum, possible)
        rows.append({
            "product": component_product,
            "physical_quantity": physical,
            "costed_quantity": costed,
            "available_quantity": possible,
        })

    if len(rows) < 2:
        return {"available_quantity": 0, "components": rows}
    return {"available_quantity": max(maximum or 0, 0), "components": rows}


@transaction.atomic
def consume_meal_combination(*, ticket_item, combination, department, user, reference):
    """Consume one portion of each component per combo and save immutable FIFO snapshots."""
    ticket_item = (
        ticket_item.__class__.objects.select_for_update()
        .select_related("menu_item__product")
        .get(pk=ticket_item.pk)
    )
    if ticket_item.fulfillment_source != "COMBINATION":
        raise ValidationError("Only combination ticket items can consume combination components.")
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
            f"Insufficient component stock to fulfil {combination.product.name}. "
            f"Complete combinations available: {availability['available_quantity']}."
        )

    snapshots = []
    total_cost = Decimal("0")
    for component in components:
        product = component.component_product
        result = stock_out(
            product=product,
            department=department,
            quantity=Decimal(ticket_item.quantity),
            user=user,
            reason=f"Meal combination component for {combination.product.name}",
            reference=reference,
            allow_negative=False,
            allow_uncosted_shortage=False,
        )
        if result.get("uncosted_quantity", Decimal("0")) > 0:
            raise ValidationError(
                f"{product.name} has uncosted stock and cannot be used in a meal combination."
            )
        component_cost = result["total_cost"]
        snapshots.append({
            "product": product,
            "quantity": Decimal(ticket_item.quantity),
            "unit_cost": component_cost / Decimal(ticket_item.quantity),
            "total_cost": component_cost,
            "movement": result["movement"],\n            "allocations": result["allocations"],
        })
        total_cost += component_cost

    for row in snapshots:
        component_snapshot = MealCombinationTicketComponent.objects.create(
            ticket_item=ticket_item,
            component_product=row["product"],
            quantity=row["quantity"],
            unit_cost=row["unit_cost"],
            total_cost=row["total_cost"],
            stock_movement=row["movement"],
        )
        for allocation in row["allocations"]:
            MealCombinationTicketCostAllocation.objects.create(
                component_snapshot=component_snapshot,
                original_cost_layer=allocation["layer"],
                quantity=allocation["quantity"],
                unit_cost=allocation["unit_cost"],
                total_cost=allocation["total_cost"],
            )

    return {"total_cost": total_cost, "components": snapshots}
