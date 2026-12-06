from decimal import Decimal, ROUND_HALF_UP
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import transaction

from accounting.constants import INVENTORY_ASSET, INVENTORY_VARIANCE_EXPENSE, INVENTORY_VARIANCE_GAIN
from accounting.services.journal import get_system_account, post_journal_entry
from inventory.models import Stock, StockCorrection, StockMovement, StockCostLayer, stock_out


CENT = Decimal("0.01")


def _required_system_account(hotel, key):
    try:
        return get_system_account(hotel, key)
    except Exception as exc:
        from accounting.models import Account
        if isinstance(exc, Account.DoesNotExist):
            raise ValidationError(
                f"Required system account '{key}' is missing for {hotel.name}. "
                "Run the hotel's Chart of Accounts setup before posting corrections."
            ) from exc
        raise


@transaction.atomic
def post_stock_correction(*, hotel, product, department, counted_quantity, unit_cost, reason, user):
    if user.role not in {"ADMIN", "DIRECTOR"}:
        raise PermissionError("Only Admin and Director can post stock corrections.")
    counted_quantity = Decimal(str(counted_quantity))
    unit_cost = Decimal(str(unit_cost or 0))
    reason = (reason or "").strip()
    if counted_quantity < 0:
        raise ValidationError("Counted quantity cannot be negative.")
    if not reason:
        raise ValidationError("A reason is required.")
    if product.hotel_id != hotel.pk or department.hotel_id != hotel.pk:
        raise ValidationError("Product and department must belong to the selected hotel.")
    if not product.departments.filter(pk=department.pk).exists():
        raise ValidationError("This product is not assigned to the selected department.")

    stock, _ = Stock.objects.select_for_update().get_or_create(
        product=product, department=department, defaults={"quantity": Decimal("0.000")}
    )
    stock.refresh_from_db()
    system_quantity = stock.quantity
    variance = counted_quantity - system_quantity
    if variance == 0:
        raise ValidationError("The physical count matches the recorded stock. No correction is needed.")

    reference = f"STK-CORR-{hotel.pk}-{uuid4().hex[:12].upper()}"
    if variance > 0:
        if unit_cost <= 0:
            raise ValidationError("Enter a valid unit cost for an increase; the system will not invent an inventory cost.")
        value = (variance * unit_cost).quantize(CENT, rounding=ROUND_HALF_UP)
        StockCostLayer.objects.create(
            product=product,
            department=department,
            source_reference=reference,
            quantity_received=variance,
            quantity_remaining=variance,
            unit_cost=unit_cost,
            is_opening_balance=False,
        )
        stock.quantity += variance
        stock.save(update_fields=["quantity"])
        movement = StockMovement.objects.create(
            product=product, to_department=department, quantity=variance,
            movement_type="IN", created_by=user, reference=reference,
        )
        debit = _required_system_account(hotel, INVENTORY_ASSET)
        credit = _required_system_account(hotel, INVENTORY_VARIANCE_GAIN)
    else:
        quantity_out = abs(variance)
        result = stock_out(
            product=product, department=department, quantity=quantity_out,
            user=user, reason=reason, reference=reference,
            allow_negative=False, allow_uncosted_shortage=False,
            respect_reservations=False,
        )
        movement = result["movement"]
        value = Decimal(result["total_cost"]).quantize(CENT, rounding=ROUND_HALF_UP)
        if value <= 0:
            raise ValidationError("The removed stock has no reliable FIFO cost. Correction was not posted.")
        debit = _required_system_account(hotel, INVENTORY_VARIANCE_EXPENSE)
        credit = get_system_account(hotel, INVENTORY_ASSET)

    if value <= 0:
        raise ValidationError("The correction must have a positive inventory value.")
    journal = post_journal_entry(
        hotel=hotel,
        description=f"Stock count correction: {product.name} · {department.name}",
        reference=reference,
        created_by=user,
        entry_type="NORMAL",
        lines=[
            {"account": debit, "debit": value},
            {"account": credit, "credit": value},
        ],
    )
    correction = StockCorrection.objects.create(
        reference=reference, product=product, department=department,
        system_quantity=system_quantity, counted_quantity=counted_quantity,
        variance_quantity=variance, unit_cost=(value / abs(variance)).quantize(Decimal("0.0001")) if variance < 0 else unit_cost,
        variance_value=value, reason=reason, created_by=user,
        movement=movement, journal_entry=journal,
    )
    return correction
