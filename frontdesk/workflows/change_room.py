from django.db import transaction
from django.core.exceptions import ValidationError
from django.utils import timezone
from rooms.models import Room

from frontdesk.workflows.common import (
    get_active_folio,
)
from billing.models import (
    Folio,
    FolioRoomHistory,
)


def get_new_room(room, new_room_id):

    if not new_room_id:
        raise ValidationError(
            "Please select a room."
        )

    return Room.objects.get(
        id=new_room_id,
        hotel=room.hotel,
    )


def validate_room_change(
    folio,
    new_room,
):

    if folio.room == new_room:
        raise ValidationError(
            "Guest is already assigned to this room."
        )

    if new_room.category_id != folio.room.category_id:
        raise ValidationError(
            "Room changes must stay within the guest's booked room category. "
            "A category upgrade or downgrade requires an approved reservation "
            "rate change before moving the guest."
        )

    active_folio_exists = Folio.objects.filter(
        room=new_room,
        hotel=folio.hotel,
        folio_type="ROOM",
        is_closed=False,
    ).exclude(
        pk=folio.pk,
    ).exists()

    if active_folio_exists:
        raise ValidationError(
            "Selected room already has an active guest stay."
        )

    if new_room.status != "AVAILABLE":
        raise ValidationError(
            "Selected room is not available."
        )

    rate = getattr(
        new_room.category,
        "rate",
        None,
    )

    if not rate or not rate.is_active:
        raise ValidationError(
            "Selected room does not have an active room rate."
        )


def move_folio(
    folio,
    new_room,
):

    old_room = folio.room

    folio.room = new_room

    folio.save(
        update_fields=[
            "room",
        ]
    )

    return old_room


def close_old_room_history(
    folio,
):

    history = (
        folio.room_history
        .filter(
            ended_at__isnull=True,
        )
        .order_by("-assigned_at")
        .first()
    )

    if not history:
        raise ValidationError(
            "No active room history was found for this folio."
        )

    history.ended_at = timezone.now()

    history.save(
        update_fields=[
            "ended_at",
        ]
    )


def create_new_room_history(
    folio,
    room,
    user,
):

    FolioRoomHistory.objects.create(
        folio=folio,
        room=room,
        reason="ROOM_CHANGE",
        assigned_by=user,
    )


def update_old_room(
    old_room,
):

    old_room.status = "VACANT_DIRTY"

    old_room.save(
        update_fields=[
            "status",
        ]
    )


def update_new_room(
    new_room,
):

    new_room.refresh_status()


@transaction.atomic
def change_guest_room(
    room,
    new_room_id,
    user,
):

    room = Room.objects.select_for_update().get(pk=room.pk)
    folio = (
        Folio.objects.select_for_update()
        .filter(
            folio_type="ROOM",
            room=room,
            hotel=room.hotel,
            is_closed=False,
        )
        .first()
    )
    if folio is None:
        raise ValidationError("No active stay found.")

    new_room = Room.objects.select_for_update().get(
        pk=new_room_id,
        hotel=room.hotel,
    ) if new_room_id else None
    if new_room is None:
        raise ValidationError("Please select a room.")

    validate_room_change(
        folio,
        new_room,
    )

    old_room = move_folio(
        folio,
        new_room,
    )

    ordinary_allocation = getattr(folio, "ordinary_reservation_allocation", None)
    if ordinary_allocation is not None:
        ordinary_allocation.room = new_room
        ordinary_allocation.save(update_fields=["room"])

        reservation = ordinary_allocation.reservation
        if reservation.number_of_rooms == 1 or reservation.room_id == old_room.id:
            reservation.room = new_room
            reservation.save(update_fields=["room"])

    close_old_room_history(
        folio,
    )

    create_new_room_history(
        folio,
        new_room,
        user,
    )

    update_old_room(
        old_room,
    )

    update_new_room(
        new_room,
    )

    return old_room, new_room