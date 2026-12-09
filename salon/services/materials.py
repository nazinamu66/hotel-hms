from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction

from accounting.services.journal import record_transaction
from inventory.models import Product, Stock, stock_out
from salon.models import SalonMaterialUsage, SalonOrder, SalonOrderItem


MONEY = Decimal("0.01")


def available_salon_materials(department):
    """Return stocked, department-authorized Salon consumables and internal supplies."""
    return (
        Product.objects.filter(
            hotel=department.hotel,
            departments=department,
            is_active=True,
            usage_type__in=("INTERNAL", "CONSUMABLE"),
            stock__department=department,
            stock__quantity__gt=0,
        )
        .select_related("stock")
        .distinct()
        .order_by("name")
    )


@transaction.atomic
def record_salon_material_usage(*, order_item_id, user, materials):
    """
    Record staff-entered actual consumption, deduct FIFO stock, and post COGS.
    One product can be recorded once against each performed service line.
    """
    department = getattr(user, "department", None)
    if (
        user.role != "SALON"
        or not department
        or department.department_type != "SALON"
        or not department.is_active
    ):
        raise ValidationError("Active Salon department access is required.")

    item = (
        SalonOrderItem.objects.select_for_update()
        .select_related("order__department__hotel", "order", "service")
        .get(pk=order_item_id, order__department=department)
    )
    order = item.order
    if order.status not in (SalonOrder.PAID, SalonOrder.CHARGED):
        raise ValidationError("Materials can only be recorded against a settled Salon order.")
    if not isinstance(materials, list) or not materials:
        raise ValidationError("Add at least one material and actual quantity.")

    if item.material_usages.exists():
        raise ValidationError(
            "Actual materials have already been recorded for this service line. "
            "Contact management if a correction is required."
        )

    allowed_products = {
        str(product.pk): product
        for product in available_salon_materials(department)
    }
    seen = set()
    parsed = []
    for row in materials:
        product_id = str(row.get("product_id", "")).strip()
        quantity_raw = str(row.get("quantity", "")).strip()
        notes = str(row.get("notes", "")).strip()[:250]
        if not product_id and not quantity_raw:
            continue
        if not product_id:
            raise ValidationError("Select a material for every row.")
        if not quantity_raw:
            raise ValidationError("Enter the actual quantity used for every selected material.")
        if product_id in seen:
            raise ValidationError("Each material can appear only once per service line.")
        seen.add(product_id)
        product = allowed_products.get(product_id)
        if product is None:
            raise ValidationError("One or more materials are not stocked or authorized for this Salon.")
        try:
            quantity = Decimal(quantity_raw)
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValidationError(f"Enter a valid quantity for {product.name}.") from exc
        if not quantity.is_finite() or quantity <= 0 or quantity != quantity.quantize(Decimal("0.001")):
            raise ValidationError(
                f"Quantity for {product.name} must be greater than zero, up to three decimal places."
            )
        parsed.append((product, quantity, notes))

    if not parsed:
        raise ValidationError("Add at least one valid material and quantity.")

    results = []
    for product, quantity, notes in parsed:
        result = stock_out(
            product=product,
            department=department,
            quantity=quantity,
            user=user,
            reason=f"Salon material usage · SAL-{order.pk}",
            reference=f"SALON-MATERIAL-ORDER-{order.pk}-LINE-{item.pk}",
            allow_negative=False,
            allow_uncosted_shortage=False,
            respect_reservations=False,
        )
        total_cost = Decimal(str(result["total_cost"])).quantize(
            MONEY, rounding=ROUND_HALF_UP
        )
        if total_cost <= 0:
            raise ValidationError(
                f"No valid FIFO cost is available for {product.name}. "
                "Check its Salon stock cost layers before recording usage."
            )

        usage = SalonMaterialUsage(
            order_item=item,
            product=product,
            stock_movement=result["movement"],
            quantity=quantity,
            total_cost=total_cost,
            notes=notes,
            recorded_by=user,
        )
        usage.full_clean()
        usage.save()

        record_transaction(
            debit_system_key="cost_of_goods_sold",
            credit_system_key="inventory_asset",
            amount=total_cost,
            description=(
                f"Salon materials consumed · Order SAL-{order.pk} · "
                f"{item.service_name_snapshot} · {product.name}"
            ),
            hotel=department.hotel,
            created_by=user,
            entry_type="COGS",
            reference=f"SALON-MATERIAL-COGS-{result['movement'].pk}",
        )
        results.append(usage)

    return results
