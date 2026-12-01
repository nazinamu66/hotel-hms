from django.core.exceptions import ValidationError
from django.db import transaction

from laundry.models import LaundryProcessing
from laundry.services.materials import consume_laundry_materials

from linen.models import LinenTransaction
from linen.services.balances import get_linen_condition_balance
from accounting.services.postings.laundry import (
    post_laundry_material_consumption,
)


def _process_dirty_linen(
    *,
    linen_item,
    quantity,
    user,
    reference="",
    note="",
):
    """
    Convert dirty linen in Laundry to clean linen.

    This is an internal operation.
    The caller is responsible for the surrounding transaction.
    """

    try:
        quantity = int(quantity)
    except (TypeError, ValueError):
        raise ValidationError(
            "Quantity must be a whole number."
        )

    if quantity <= 0:
        raise ValidationError(
            "Quantity must be greater than zero."
        )

    balance = get_linen_condition_balance(
        linen_item,
        "LAUNDRY",
    )

    dirty_balance = balance["DIRTY"]

    if quantity > dirty_balance:
        raise ValidationError(
            f"Insufficient dirty linen in Laundry. "
            f"Available: {dirty_balance}, requested: {quantity}."
        )

    transaction_record = LinenTransaction.objects.create(
        linen_item=linen_item,
        quantity=quantity,
        condition="CLEAN",
        event_type="PROCESSED",
        from_location="LAUNDRY",
        to_location="LAUNDRY",
        performed_by=user,
        reference=reference,
        note=note,
    )

    return transaction_record


@transaction.atomic
def process_laundry(
    *,
    hotel,
    processing_type,
    user,
    linen_item=None,
    guest_order=None,
    linen_quantity=None,
    materials,
    reference="",
    note="",
):
    """
    Create and complete a Laundry processing event atomically.

    For HOTEL_LINEN processing:
        - linen_item is required
        - linen_quantity is required
        - dirty linen is converted to clean linen
        - a LinenTransaction is created
        - the LinenTransaction is linked to the processing record

    For GUEST_LAUNDRY processing:
        - guest_order is required
        - no linen transaction is created

    In both cases:
        - a LaundryProcessing record is created
        - supplied materials are consumed from Laundry stock
        - FIFO historical cost is recorded
        - any failure rolls back the entire operation
    """

    if processing_type not in (
        "HOTEL_LINEN",
        "GUEST_LAUNDRY",
    ):
        raise ValidationError(
            "Invalid Laundry processing type."
        )

    if processing_type == "HOTEL_LINEN":
        if linen_item is None:
            raise ValidationError(
                "Hotel Linen processing requires a linen item."
            )

        if guest_order is not None:
            raise ValidationError(
                "Hotel Linen processing cannot have a Guest Laundry order."
            )

        if linen_quantity is None:
            raise ValidationError(
                "Hotel Linen processing requires a quantity."
            )

        if linen_item.product.hotel_id != hotel.id:
            raise ValidationError(
                "Linen item must belong to the selected hotel."
            )

    else:
        if guest_order is None:
            raise ValidationError(
                "Guest Laundry processing requires a Guest Laundry order."
            )

        if linen_item is not None:
            raise ValidationError(
                "Guest Laundry processing cannot have a linen item."
            )

        if guest_order.folio.hotel_id != hotel.id:
            raise ValidationError(
                "Guest Laundry order must belong to the selected hotel."
            )
        
        if guest_order.status != "PROCESSING":
            raise ValidationError(
                "Guest Laundry order must be in PROCESSING status."
            )

        if linen_quantity is not None:
            raise ValidationError(
                "Guest Laundry processing cannot have a linen quantity."
            )

    processing = LaundryProcessing.objects.create(
        hotel=hotel,
        processing_type=processing_type,
        linen_item=linen_item,
        guest_order=guest_order,
        performed_by=user,
        reference=reference,
        note=note,
    )

    linen_transaction = None

    if processing_type == "HOTEL_LINEN":
        linen_transaction = _process_dirty_linen(
            linen_item=linen_item,
            quantity=linen_quantity,
            user=user,
            reference=reference,
            note=note,
        )

    material_result = consume_laundry_materials(
        processing=processing,
        materials=materials,
        user=user,
    )

    journal_entry = None

    if material_result["total_cost"] > 0:
        journal_entry = post_laundry_material_consumption(
            processing=processing,
            amount=material_result["total_cost"],
            user=user,
        )

    if linen_transaction is not None:
        processing.linen_transaction = linen_transaction
        processing.save(
            update_fields=["linen_transaction"]
        )

    return {
        "processing": processing,
        "linen_transaction": linen_transaction,
        "materials": material_result["materials"],
        "total_cost": material_result["total_cost"],
        "journal_entry": journal_entry,
    }


# Backward-compatible wrapper for the existing Hotel Linen workflow.
@transaction.atomic
def process_dirty_linen(
    *,
    linen_item,
    quantity,
    user,
    reference="",
    note="",
):
    """
    Existing Hotel Linen processing entry point.

    Kept temporarily so the current UI continues to work
    while the new complete processing workflow is introduced.
    """

    return _process_dirty_linen(
        linen_item=linen_item,
        quantity=quantity,
        user=user,
        reference=reference,
        note=note,
    ).quantity

@transaction.atomic
def process_laundry_batch(
    *,
    hotel,
    user,
    linen_items,
    materials,
    reference="",
    note="",
):
    """
    Process several hotel-linen types as one atomic Laundry batch.

    Each linen type gets its own processing and linen-ledger record. The
    batch's materials are consumed once and attached to the first processing
    record as the accounting/material anchor.
    """
    linen_items = list(linen_items or [])
    if not linen_items:
        raise ValidationError("Select at least one linen type to process.")

    normalized = []
    seen_ids = set()
    for entry in linen_items:
        if isinstance(entry, dict):
            linen_item = entry.get("linen_item")
            raw_quantity = entry.get("quantity")
        else:
            try:
                linen_item, raw_quantity = entry
            except (TypeError, ValueError):
                raise ValidationError("Invalid linen batch entry.")

        if linen_item is None:
            raise ValidationError("Every selected linen type must be valid.")
        if linen_item.pk in seen_ids:
            raise ValidationError("A linen type can only appear once in a batch.")
        seen_ids.add(linen_item.pk)

        try:
            quantity = int(raw_quantity)
        except (TypeError, ValueError):
            raise ValidationError(
                f"Enter a whole-number quantity for {linen_item.product.name}."
            )
        if str(raw_quantity).strip() != str(quantity) or quantity <= 0:
            raise ValidationError(
                f"Quantity for {linen_item.product.name} must be a whole number greater than zero."
            )
        normalized.append((linen_item, quantity))

    # Lock the linen master rows in a consistent order before checking balances.
    from linen.models import LinenItem
    locked_items = {
        item.pk: item
        for item in LinenItem.objects.select_for_update()
        .select_related("product")
        .filter(pk__in=seen_ids, product__hotel=hotel, product__is_active=True)
        .order_by("pk")
    }
    if len(locked_items) != len(seen_ids):
        raise ValidationError(
            "One or more selected linen types do not belong to this hotel or are inactive."
        )

    # Validate all quantities before creating any records.
    for original_item, quantity in normalized:
        item = locked_items[original_item.pk]
        balance = get_linen_condition_balance(item, "LAUNDRY")
        if quantity > balance["DIRTY"]:
            raise ValidationError(
                f"Insufficient dirty {item.product.name} in Laundry. "
                f"Available: {balance['DIRTY']}, requested: {quantity}."
            )

    processings = []
    linen_transactions = []
    for original_item, quantity in normalized:
        item = locked_items[original_item.pk]
        processing = LaundryProcessing.objects.create(
            hotel=hotel,
            processing_type="HOTEL_LINEN",
            linen_item=item,
            performed_by=user,
            reference=reference,
            note=note,
        )
        linen_transaction = _process_dirty_linen(
            linen_item=item,
            quantity=quantity,
            user=user,
            reference=reference,
            note=note,
        )
        processing.linen_transaction = linen_transaction
        processing.save(update_fields=["linen_transaction"])
        processings.append(processing)
        linen_transactions.append(linen_transaction)

    material_result = consume_laundry_materials(
        processing=processings[0],
        materials=materials,
        user=user,
    )

    journal_entry = None
    if material_result["total_cost"] > 0:
        journal_entry = post_laundry_material_consumption(
            processing=processings[0],
            amount=material_result["total_cost"],
            user=user,
        )

    return {
        "processings": processings,
        "linen_transactions": linen_transactions,
        "materials": material_result["materials"],
        "total_cost": material_result["total_cost"],
        "journal_entry": journal_entry,
        "reference": reference,
    }
