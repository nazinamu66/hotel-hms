from datetime import datetime, time
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from accounting.models import Account, BusinessDay, JournalEntry, JournalLine
from accounting.utils import is_date_locked
from inventory.models import Department, Product, Stock, StockCostLayer, StockMovement
from .models import (
    KitchenOpeningStockBatch, KitchenOpeningStockLine,
    PreparedIngredientStock, PreparedIngredientCostLayer, PreparedIngredientMovement,
)

CENT = Decimal("0.01")


def _money(value):
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def _system_account(hotel, key):
    account = Account.objects.filter(
        hotel=hotel, system_key=key, is_system=True, is_active=True
    ).first()
    if not account:
        raise ValidationError(f"Required accounting system account '{key}' is missing.")
    return account


@transaction.atomic
def post_kitchen_opening_stock(*, department, opening_date, entries, user):
    department = Department.objects.select_for_update().get(pk=department.pk)
    if department.department_type != "KITCHEN" or not department.is_active:
        raise ValidationError("Select an active Kitchen department.")
    if KitchenOpeningStockBatch.objects.filter(department=department).exists():
        raise ValidationError("Kitchen opening stock has already been posted. This operation is one-time only.")
    if opening_date > timezone.localdate():
        raise ValidationError("Opening date cannot be in the future.")
    if is_date_locked(department.hotel, opening_date):
        raise ValidationError("The selected date belongs to a closed accounting period.")

    business_day, _ = BusinessDay.objects.get_or_create(hotel=department.hotel, date=opening_date)
    business_day = BusinessDay.objects.select_for_update().get(pk=business_day.pk)
    if business_day.is_closed:
        raise ValidationError("The selected business day is closed.")

    products = {
        p.pk: p for p in Product.objects.filter(
            hotel=department.hotel, is_active=True, departments=department,
            product_type__in=("RAW", "FOOD", "SNACK"),
        )
    }
    normalized = []
    for entry in entries:
        product = products.get(entry["product_id"])
        if not product:
            raise ValidationError("An opening stock item is no longer assigned to this Kitchen.")
        kind = entry["kind"]
        qty = entry["quantity"]
        cost = entry["unit_cost"]
        expected = (
            ("BULK", product.product_type == "RAW" and not product.requires_preparation)
            or ("BULK", product.product_type == "RAW" and product.requires_preparation)
            or ("PREPARED", product.product_type == "RAW" and product.requires_preparation)
            or ("FOOD", product.product_type in ("FOOD", "SNACK"))
        )
        if (kind, True) not in expected:
            raise ValidationError(f"Invalid opening stock category for {product.name}.")
        if qty < 0 or cost < 0 or not qty.is_finite() or not cost.is_finite():
            raise ValidationError(f"Invalid quantity or cost for {product.name}.")
        if qty == 0:
            continue
        if cost <= 0:
            raise ValidationError(f"Enter a positive unit cost for {product.name}.")
        normalized.append((product, kind, qty, cost, _money(qty * cost)))

    if not normalized:
        raise ValidationError("Enter at least one positive opening quantity.")

    product_ids = [p.pk for p, *_ in normalized]
    for product in products.values():
        if product.pk not in product_ids:
            continue
        if product.product_type == "RAW":
            if product.requires_preparation:
                balance = PreparedIngredientStock.objects.filter(product=product, department=department).first()
                if balance and balance.quantity > 0:
                    raise ValidationError(f"{product.name} already has prepared stock. Reconcile it before opening balances.")
                if PreparedIngredientCostLayer.objects.filter(product=product, department=department, quantity_remaining__gt=0).exists():
                    raise ValidationError(f"{product.name} already has prepared FIFO layers.")
            else:
                stock = Stock.objects.filter(product=product, department=department).first()
                if stock and stock.quantity > 0:
                    raise ValidationError(f"{product.name} already has bulk stock.")
        else:
            stock = Stock.objects.filter(product=product, department=department).first()
            if stock and stock.quantity > 0:
                raise ValidationError(f"{product.name} already has stock.")

    reference = f"KITCHEN-OPENING-{department.hotel_id}-{department.pk}"
    batch = KitchenOpeningStockBatch.objects.create(
        department=department, opening_date=opening_date, reference=reference,
        created_by=user,
    )
    totals = {}
    total_value = Decimal("0.00")
    received_at = timezone.make_aware(datetime.combine(opening_date, time.min))

    for product, kind, qty, cost, value in normalized:
        line = KitchenOpeningStockLine.objects.create(
            batch=batch, product=product, line_type=kind,
            quantity=qty, unit_cost=cost, total_value=value,
        )
        total_value += value
        if kind in ("BULK", "FOOD"):
            stock, _ = Stock.objects.select_for_update().get_or_create(
                product=product, department=department,
                defaults={"quantity": Decimal("0.000")},
            )
            stock.quantity += qty
            stock.save(update_fields=["quantity"])
            movement = StockMovement.objects.create(
                product=product, to_department=department, quantity=qty,
                movement_type="IN", created_by=user,
                reference=f"{reference}-LINE-{line.pk}",
            )
            StockCostLayer.objects.create(
                product=product, department=department, purchase_item=None,
                source_reference=f"{reference}-LINE-{line.pk}",
                quantity_received=qty, quantity_remaining=qty,
                unit_cost=cost, is_opening_balance=True, received_at=received_at,
            )
            account_key = "finished_goods_inventory" if kind == "FOOD" else "inventory_asset"
        else:
            balance, _ = PreparedIngredientStock.objects.select_for_update().get_or_create(
                product=product, department=department,
                defaults={"quantity": Decimal("0.000")},
            )
            balance.quantity += qty
            balance.save(update_fields=["quantity", "updated_at"])
            PreparedIngredientCostLayer.objects.create(
                product=product, department=department, preparation_batch=None,
                opening_batch=batch, quantity_received=qty,
                quantity_remaining=qty, unit_cost=cost, received_at=received_at,
            )
            PreparedIngredientMovement.objects.create(
                product=product, department=department, opening_batch=batch,
                movement_type="IN", quantity=qty,
                reference=f"{reference}-LINE-{line.pk}", created_by=user,
                created_at=received_at,
            )
            account_key = "inventory_asset"
        account = _system_account(department.hotel, account_key)
        totals[account] = totals.get(account, Decimal("0.00")) + value

    equity = _system_account(department.hotel, "opening_balance_equity")
    journal = JournalEntry.objects.create(
        hotel=department.hotel, date=opening_date,
        description=f"Kitchen opening stock - {department.name}",
        reference=reference, entry_type="OPENING",
        created_by=user, business_day=business_day,
    )
    journal_lines = [
        JournalLine(journal=journal, account=account, debit=_money(amount), credit=Decimal("0.00"))
        for account, amount in totals.items() if amount > 0
    ]
    journal_lines.append(JournalLine(
        journal=journal, account=equity, debit=Decimal("0.00"), credit=_money(total_value)
    ))
    JournalLine.objects.bulk_create(journal_lines)
    batch.total_value = _money(total_value)
    batch.journal_entry = journal
    batch.save(update_fields=["total_value", "journal_entry"])
    return batch
