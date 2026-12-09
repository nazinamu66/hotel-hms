from collections import defaultdict
from decimal import Decimal

from linen.models import LinenTransaction


ACTIVE_LOCATIONS = (
    "STORE",
    "HOUSEKEEPING",
    "LAUNDRY",
    "IN_TRANSIT",
    "DISCREPANCY",
)


def get_linen_balance(linen_item):
    """
    Calculate the current physical balance of a LinenItem.

    Transactions are the source of truth.

    Returns quantities grouped by operational location/state.
    """

    balances = defaultdict(Decimal)

    transactions = (
        LinenTransaction.objects
        .filter(linen_item=linen_item)
        .order_by("created_at", "id")
    )

    for transaction in transactions:

        quantity = Decimal(transaction.quantity)

        event = transaction.event_type

        # --------------------------------------------------
        # LOCATION MOVEMENTS
        # --------------------------------------------------

        if event in (
            "RECEIVED",
            "ADJUSTMENT",
        ):

            if transaction.to_location:
                balances[
                    transaction.to_location
                ] += quantity

        elif event in (
            "ISSUED",
            "SENT_TO_LAUNDRY",
            "ISSUED_FROM_LAUNDRY",
            "RETURNED",
        ):

            if transaction.from_location:
                balances[
                    transaction.from_location
                ] -= quantity

            if transaction.to_location:
                balances[
                    transaction.to_location
                ] += quantity
        
        # --------------------------------------------------
        # CONDITION TRANSFORMATION
        # --------------------------------------------------

        elif event == "PROCESSED":
            # Linen remains at the same physical location.
            # Only its condition changes (DIRTY -> CLEAN).
            pass

        # --------------------------------------------------
        # ROOM-LEVEL CUSTODY
        # --------------------------------------------------
        elif event == "ROOM_OPENING":
            # Initial physical count: linen starts in the room.
            balances["ROOMS"] += quantity

        elif event == "ROOM_REPLENISHED":
            # Clean linen moves from Housekeeping custody into a room.
            balances["HOUSEKEEPING"] -= quantity
            balances["ROOMS"] += quantity

        elif event == "DIRTY_COLLECTED":
            # Dirty linen leaves the room and returns to Housekeeping custody.
            balances["ROOMS"] -= quantity
            balances["HOUSEKEEPING"] += quantity

        # --------------------------------------------------
        # LOSS / DAMAGE / WRITE-OFF
        # --------------------------------------------------

        elif event in (
            "DAMAGED",
            "LOST",
            "WRITTEN_OFF",
        ):

            if transaction.from_location:
                balances[
                    transaction.from_location
                ] -= quantity

            balances[event] += quantity

    return dict(balances)

def get_linen_condition_balance(linen_item, location):
    """
    Calculate current linen quantities by condition
    at a specific operational location.

    Returns:
        {
            "CLEAN": Decimal(...),
            "DIRTY": Decimal(...),
        }

    Transactions remain the source of truth.
    """

    balances = defaultdict(Decimal)

    transactions = (
        LinenTransaction.objects
        .filter(
            linen_item=linen_item,
        )
        .order_by("created_at", "id")
    )

    for transaction in transactions:

        quantity = Decimal(transaction.quantity)
        condition = transaction.condition
        event = transaction.event_type

        # --------------------------------------------------
        # LOCATION MOVEMENTS
        # --------------------------------------------------

        if event in (
            "RECEIVED",
            "ADJUSTMENT",
        ):

            if transaction.to_location == location:
                balances[condition] += quantity

        elif event in (
            "ISSUED",
            "SENT_TO_LAUNDRY",
            "ISSUED_FROM_LAUNDRY",
            "RETURNED",
        ):

            if transaction.from_location == location:
                balances[condition] -= quantity

            if transaction.to_location == location:
                balances[condition] += quantity
        

        # --------------------------------------------------
        # CONDITION TRANSFORMATION
        # --------------------------------------------------

        elif event == "PROCESSED":

            if transaction.from_location == location:
                balances["DIRTY"] -= quantity

            if transaction.to_location == location:
                balances["CLEAN"] += quantity

        # --------------------------------------------------
        # LOSS / DAMAGE / WRITE-OFF
        # --------------------------------------------------

        elif event in (
            "DAMAGED",
            "LOST",
            "WRITTEN_OFF",
        ):

            if transaction.from_location == location:
                balances[condition] -= quantity

    return {
        "CLEAN": balances["CLEAN"],
        "DIRTY": balances["DIRTY"],
    }


def get_linen_condition_balances(linen_item_ids, location):
    """
    Calculate clean/dirty balances for multiple linen items using one
    transaction-history query. The calculation mirrors
    get_linen_condition_balance() and keeps LinenTransaction as source of truth.
    """
    item_ids = set(linen_item_ids)
    balances = defaultdict(lambda: defaultdict(Decimal))
    if not item_ids:
        return {}

    transactions = (
        LinenTransaction.objects
        .filter(linen_item_id__in=item_ids)
        .order_by("linen_item_id", "created_at", "id")
        .only(
            "linen_item_id",
            "quantity",
            "condition",
            "event_type",
            "from_location",
            "to_location",
        )
    )

    for transaction in transactions:
        item_balance = balances[transaction.linen_item_id]
        quantity = Decimal(transaction.quantity)
        condition = transaction.condition
        event = transaction.event_type

        if event in ("RECEIVED", "ADJUSTMENT"):
            if transaction.to_location == location:
                item_balance[condition] += quantity

        elif event in (
            "ISSUED",
            "SENT_TO_LAUNDRY",
            "ISSUED_FROM_LAUNDRY",
            "RETURNED",
        ):
            if transaction.from_location == location:
                item_balance[condition] -= quantity
            if transaction.to_location == location:
                item_balance[condition] += quantity

        elif event == "PROCESSED":
            if transaction.from_location == location:
                item_balance["DIRTY"] -= quantity
            if transaction.to_location == location:
                item_balance["CLEAN"] += quantity

        elif event in ("DAMAGED", "LOST", "WRITTEN_OFF"):
            if transaction.from_location == location:
                item_balance[condition] -= quantity

    return {
        item_id: {
            "CLEAN": item_balance["CLEAN"],
            "DIRTY": item_balance["DIRTY"],
        }
        for item_id, item_balance in balances.items()
    }

def get_linen_summary(linen_item):
    """
    Return a clean operational summary for a LinenItem.
    """

    balance = get_linen_balance(linen_item)

    store = balance.get(
        "STORE",
        Decimal("0"),
    )

    housekeeping = balance.get(
        "HOUSEKEEPING",
        Decimal("0"),
    )

    laundry = balance.get(
        "LAUNDRY",
        Decimal("0"),
    )

    in_transit = balance.get(
        "IN_TRANSIT",
        Decimal("0"),
    )

    damaged = balance.get(
        "DAMAGED",
        Decimal("0"),
    )

    lost = balance.get(
        "LOST",
        Decimal("0"),
    )

    written_off = balance.get(
        "WRITTEN_OFF",
        Decimal("0"),
    )

    discrepancy = balance.get(
        "DISCREPANCY",
        Decimal("0"),
    )

    rooms = balance.get(
        "ROOMS",
        Decimal("0"),
    )

    owned = (
        store
        + housekeeping
        + laundry
        + in_transit
        + rooms
        + damaged
        + lost
        + discrepancy
    )

    available = (
        store
        + housekeeping
        + laundry
        + rooms
    )

    return {
        "store": store,
        "housekeeping": housekeeping,
        "laundry": laundry,
        "rooms": rooms,
        "in_transit": in_transit,
        "discrepancy": discrepancy,
        "damaged": damaged,
        "lost": lost,
        "written_off": written_off,
        "owned": owned,
        "available": available,
    }