from django.db import transaction
from django.core.exceptions import ValidationError
from django.utils import timezone
from inventory.models import (
    Department,
    Stock,
    StockMovement,
    StockCostLayer,
)
from billing.models import (Charge,Payment,)
from accounting.models import Account
from accounting.services.journal import record_transaction, get_system_account
from accounting.services.postings.cogs_reversal import (reverse_cogs_for_order,)

def validate_refund(order, user):

    if getattr(order, "is_complimentary_breakfast", False):
        raise ValidationError("Complimentary breakfast redemptions are not guest sales and cannot be refunded.")

    if order.is_refunded:
        raise ValidationError("Order already refunded.")

    if order.status not in ["CHARGED", "PAID"]:
        raise ValidationError(
            "Only charged or paid orders can be refunded."
        )

    if order.charge_correction_requests.filter(status="COMPLETED").exists():
        raise ValidationError("This POS order has a completed charge correction. Management must reconcile both folios before a refund can be processed.")

    if order.status == "CHARGED":
        from billing.services.charge_allocations import charge_outstanding
        current_charge = Charge.objects.filter(folio=order.folio, reference=f"POS-{order.pk}").first()
        if current_charge:
            outstanding = charge_outstanding(current_charge)
            if outstanding != order.total_amount:
                raise ValidationError("This POS order has payment allocations or is already settled. Reconcile its payment activity before reversing it as an unpaid room charge.")

    if not user:
        raise ValidationError("Refund user required.")
    
def get_kitchen_department(restaurant):
    kitchen = (
        Department.objects
        .filter(
            hotel=restaurant.hotel,
            department_type="KITCHEN",
            is_active=True,
        )
        .first()
    )
    if not kitchen:
        raise ValidationError(
            "Kitchen department not found."
        )
    return kitchen

def restore_inventory(order, user, kitchen, restaurant, *, include_food=True):

    for item in order.items.select_related("menu_item__product"):

        product = item.menu_item.product
        qty = item.quantity

        if not product.is_stock_item():
            continue

        if product.product_type == "FOOD":
            from kitchen.models import MealCombination
            if MealCombination.objects.filter(product=product).exists():
                if not include_food:
                    continue
                if not hasattr(order, "kitchen_ticket"):
                    raise ValidationError(
                        f"Cannot restore {product.name}: its Kitchen combination ticket is missing."
                    )
                combination_ticket_items = order.kitchen_ticket.items.filter(
                    menu_item__product=product,
                    fulfillment_source="COMBINATION",
                ).prefetch_related("combination_components__cost_allocations")
                snapshots = [
                    snapshot
                    for ticket_item in combination_ticket_items
                    for snapshot in ticket_item.combination_components.all()
                ]
                if not snapshots:
                    raise ValidationError(
                        f"Cannot restore {product.name}: its sale-time component record is missing."
                    )
                for snapshot in snapshots:
                    # Fresh component ingredients are only reserved at sale;
                    # their child ticket lines release untouched holds below.
                    # Only prepared component stock is restored here.
                    if snapshot.prepared_quantity <= 0:
                        continue
                    component = snapshot.component_product
                    target_department = kitchen
                    component_stock, _ = (
                        Stock.objects.select_for_update().get_or_create(
                            product=component,
                            department=target_department,
                            defaults={"quantity": 0},
                        )
                    )
                    component_stock.quantity += snapshot.prepared_quantity
                    component_stock.save(update_fields=["quantity"])
                    movement = StockMovement.objects.create(
                        product=component,
                        to_department=target_department,
                        quantity=snapshot.prepared_quantity,
                        movement_type="IN",
                        created_by=user,
                        reference=f"POS-REFUND-{order.id}-COMBO-{snapshot.pk}",
                    )
                    allocations = list(snapshot.cost_allocations.all())
                    if not allocations:
                        raise ValidationError(
                            f"Cannot restore the original FIFO valuation for {component.name}: allocation history is missing."
                        )
                    for allocation in allocations:
                        StockCostLayer.objects.create(
                            product=component,
                            department=target_department,
                            purchase_item=None,
                            source_reference=f"POS-REFUND-{order.id}-COMBO-{snapshot.pk}",
                            quantity_received=allocation.quantity,
                            quantity_remaining=allocation.quantity,
                            unit_cost=allocation.unit_cost,
                            is_opening_balance=False,
                        )
                continue

        if product.product_type == "FOOD":
            if not include_food:
                continue
            # New orders restore only the precooked quantity: fresh ingredients
            # were reserved separately and are released/handled below.
            qty = (
                item.precooked_quantity
                if getattr(item, "precooked_quantity", None) is not None
                else item.quantity
            )
            if qty <= 0:
                continue

        if product.product_type in ("DRINK", "SNACK"):
            if product.product_type == "SNACK" and not include_food:
                continue
            target_department = restaurant

        elif product.product_type == "FOOD":
            if not include_food:
                continue
            target_department = kitchen

        else:
            continue

        stock, _ = (
            Stock.objects
            .select_for_update()
            .get_or_create(
                product=product,
                department=target_department,
                defaults={"quantity": 0},
            )
        )

        stock.quantity += qty
        stock.save(update_fields=["quantity"])

        StockMovement.objects.create(
            product=product,
            to_department=target_department,
            quantity=qty,
            movement_type="IN",
            created_by=user,
            reference=f"POS-REFUND-{order.id}",
        )

        # Restore valuation only when a reliable historical cost exists.
        # Never create a synthetic zero-cost layer for uncosted stock.
        if item.cost_at_sale > 0:
            StockCostLayer.objects.create(
                product=product,
                department=target_department,
                purchase_item=None,
                quantity_received=qty,
                quantity_remaining=qty,
                unit_cost=item.cost_at_sale,
                is_opening_balance=False,
            )

def reverse_revenue(order, hotel, user, refund_account=None, amount=None, refund_method="TRANSFER"):
    # A CHARGED order was settled to the room folio: reverse the
    # receivable, not cash. A PAID order requires the Director's
    # selected payout account so the journal reflects the real outflow.
    if order.status == "CHARGED":
        try:
            credit_account = get_system_account(hotel, "accounts_receivable")
        except Account.DoesNotExist as exc:
            raise ValidationError("The hotel Accounts Receivable account is not configured.") from exc
    else:
        if refund_account is None:
            raise ValidationError(
                "Select the bank account the refund will be paid from."
            )
        expected_account_type = "cash" if refund_method == "CASH" else "bank"
        if (
            refund_account.hotel_id != hotel.id
            or refund_account.account_type != expected_account_type
            or not refund_account.is_active
            or not refund_account.allow_posting
        ):
            raise ValidationError(
                f"The refund must be paid from an active, postable {expected_account_type} account belonging to this hotel."
            )
        credit_account = refund_account

    reversal_amount = order.total_amount if amount is None else amount
    record_transaction(
        debit_system_key="restaurant_revenue",
        credit_account=credit_account,
        amount=reversal_amount,
        description=f"Refund for POS Order #{order.id}",
        hotel=hotel,
        created_by=user,
        entry_type="REFUND",
        reference=f"POS-REFUND-{order.id}",
    )


def reverse_payment(order, user, *, amount=None, method="TRANSFER", account=None,
                    reference="", note=""):
    if order.status != "PAID":
        return

    # Management payout: deliberately excluded from Restaurant shift reconciliation.
    refund_amount = order.total_amount if amount is None else amount
    Payment.objects.create(
        folio=order.folio,
        amount=-refund_amount,
        method=method,
        account=account,
        shift=order.shift if method == "CASH" else None,
        collected_by=user,
        reference=reference or f"POS-REFUND-{order.id}",
        note=note,
    )

def reverse_folio(order, amount=None):
    reversal_amount = order.total_amount if amount is None else amount
    Charge.objects.create(
        folio=order.folio,
        description=f"Refund for POS Order #{order.id}",
        department=order.department,
        amount=-reversal_amount,
        reference=f"POS-REFUND-{order.id}",
    )

def finalize_refund(order, user, reason):

    order.is_refunded = True
    order.refunded_at = timezone.now()
    order.refunded_by = user
    order.refund_reason = reason
    order.status = "CANCELLED"

    order.save(
        update_fields=[
            "is_refunded",
            "refunded_at",
            "refunded_by",
            "refund_reason",
            "status",
        ]
    )

    if hasattr(order, "kitchen_ticket"):
        order.kitchen_ticket.status = "CANCELLED"
        order.kitchen_ticket.save(update_fields=["status"])

def record_refunded_food_waste(order, user, kitchen, reason, restaurant=None):
    """
    Audit prepared food retained as waste and post its accounting treatment.

    If sale-time COGS was already posted, reclassify that food cost from COGS
    to Spoilage Expense. Otherwise, recognize the loss against finished-goods
    inventory. The stock was already deducted when the POS order was charged,
    so never credit inventory a second time when COGS exists.
    """
    from decimal import Decimal, ROUND_HALF_UP
    from kitchen.models import KitchenSpoilageRecord

    hotel = kitchen.hotel
    cogs_was_posted = order.is_cogs_posted

    for item in order.items.select_related("menu_item__product"):
        product = item.menu_item.product
        if product.product_type not in ("FOOD", "SNACK") or not product.is_stock_item():
            continue

        if product.product_type == "FOOD":
            waste_quantity = (
                item.precooked_quantity
                if getattr(item, "precooked_quantity", None) is not None
                else item.quantity
            )
        else:
            waste_quantity = item.quantity
        if waste_quantity <= 0:
            continue
        cost = (
            Decimal(str(item.cost_at_sale or "0"))
            * Decimal(str(waste_quantity))
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        record_department = (
            restaurant
            if product.product_type == "SNACK" and restaurant is not None
            else kitchen
        )
        record = KitchenSpoilageRecord.objects.create(
            product=product,
            department=record_department,
            quantity=waste_quantity,
            reason_code="OTHER",
            notes=(
                f"Refunded POS Order #{order.id}; prepared {product.product_type.lower()} was not "
                f"returned to usable stock. {reason}".strip()
            ),
            recorded_by=user,
            cost_amount=cost,
            stock_movement=None,
        )

        if cost <= 0:
            continue

        credit_key = (
            "cost_of_goods_sold"
            if cogs_was_posted
            else "finished_goods_inventory"
        )
        record_transaction(
            debit_system_key="spoilage_expense",
            credit_system_key=credit_key,
            amount=cost,
            description=(
                f"Refunded POS Order #{order.id} - prepared {product.product_type.lower()} spoilage "
                f"#{record.pk} - {product.name}"
            ),
            hotel=hotel,
            created_by=user,
            entry_type="NORMAL",
            reference=f"SPOILAGE-REFUND-{order.id}-{item.pk}",
        )

    # Fresh-made lines consumed raw ingredients at Kitchen start. Their FIFO
    # cost was posted separately against raw-material inventory; reclassify it
    # from COGS to spoilage expense without restoring consumed ingredients.
    if hasattr(order, "kitchen_ticket"):
        for ticket_item in order.kitchen_ticket.items.filter(
            fulfillment_source="MADE_TO_ORDER"
        ).select_related("menu_item__product"):
            reservations = list(
                ticket_item.ingredient_reservations.filter(status="CONSUMED")
            )
            if not reservations:
                continue
            fresh_cost = sum(
                (Decimal(str(row.total_cost or "0")) for row in reservations),
                Decimal("0.00"),
            ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            fresh_record = KitchenSpoilageRecord.objects.create(
                product=ticket_item.menu_item.product,
                department=kitchen,
                quantity=ticket_item.quantity,
                reason_code="OTHER",
                notes=f"Refunded POS Order #{order.id}; fresh-made food ingredients already consumed. {reason}".strip(),
                recorded_by=user,
                cost_amount=fresh_cost,
                stock_movement=None,
            )
            if fresh_cost > 0:
                record_transaction(
                    debit_system_key="spoilage_expense",
                    credit_system_key="cost_of_goods_sold",
                    amount=fresh_cost,
                    description=f"Fresh food spoilage for refunded POS Order #{order.id} — record #{fresh_record.pk}",
                    hotel=hotel,
                    created_by=user,
                    entry_type="NORMAL",
                    reference=f"FRESH-SPOILAGE-REFUND-{order.id}-{ticket_item.pk}",
                )


@transaction.atomic
def refund_order(order, user, reason="", *, kitchen_outcome="UNPREPARED_RESTOCK", refund_amount=None, refund_method="TRANSFER", refund_account=None, refund_reference="", refund_note=""):

    validate_refund(order, user)
    if order.status == "PAID" and refund_method not in ("TRANSFER", "CASH"):
        raise ValidationError("Paid Restaurant refunds must use an approved transfer or an explicitly traced cashier cash refund.")
    if kitchen_outcome not in {"UNPREPARED_RESTOCK", "PREPARED_WASTE"}:
        raise ValidationError("A valid Kitchen outcome is required.")

    hotel = order._validate_hotel_integrity()

    restaurant = order.department
    kitchen = get_kitchen_department(restaurant)

    # Resolve fresh ingredient holds before restoring inventory. Consumed
    # ingredients cannot be represented as untouched stock on a refund.
    fresh_lines = []
    if getattr(order, "pk", None):
        from kitchen.models import KitchenTicket
        locked_ticket = (
            KitchenTicket.objects.select_for_update()
            .filter(order_id=order.pk)
            .first()
        )
        if locked_ticket:
            fresh_lines = list(
                locked_ticket.items.select_for_update().filter(
                    fulfillment_source="MADE_TO_ORDER"
                )
            )
    has_consumed_fresh = any(
        line.ingredient_reservations.filter(status="CONSUMED").exists()
        for line in fresh_lines
    )
    if has_consumed_fresh and kitchen_outcome != "PREPARED_WASTE":
        raise ValidationError(
            "Fresh preparation has already started. Select the prepared-food waste outcome for this refund."
        )
    from kitchen.services.pos_fulfillment import release_recipe_reservations
    for line in fresh_lines:
        release_recipe_reservations(ticket_item=line)

    # Precooked stock is restored only for the unprepared-restock outcome.
    # Fresh ingredient reservations are handled independently above.
    include_food = kitchen_outcome == "UNPREPARED_RESTOCK"
    restore_inventory(
        order, user, kitchen, restaurant, include_food=include_food
    )
    if kitchen_outcome == "PREPARED_WASTE":
        record_refunded_food_waste(order, user, kitchen, reason, restaurant=restaurant)
    if order.is_cogs_posted:
        reverse_cogs_for_order(order, include_food=include_food)

    if order.status == "PAID":
        if refund_amount is None or refund_amount <= 0 or refund_amount > order.total_amount:
            raise ValidationError("Enter a valid refund amount not exceeding the original POS charge.")
        reversal_amount = refund_amount
    else:
        reversal_amount = order.total_amount

    reverse_revenue(
        order, hotel, user, refund_account=refund_account,
        amount=reversal_amount, refund_method=refund_method,
    )
    reverse_payment(
        order, user, amount=reversal_amount, method=refund_method, account=refund_account,
        reference=f"POS-REFUND-{order.id}",
        note=(f"Bank transfer reference: {refund_reference}. {refund_note}").strip(),
    )
    reverse_folio(order, amount=reversal_amount)

    finalize_refund(order, user, reason)

    return order
