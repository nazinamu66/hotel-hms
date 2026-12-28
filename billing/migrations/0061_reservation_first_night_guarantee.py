from decimal import Decimal, ROUND_DOWN

from django.db import migrations


def migrate_reservation_guarantees_to_first_night(apps, schema_editor):
    ReservationDeposit = apps.get_model("billing", "ReservationDeposit")
    GuestDeposit = apps.get_model("billing", "GuestDeposit")

    for deposit in GuestDeposit.objects.all().iterator():
        remaining_balance = deposit.balance or Decimal("0.00")
        allocations = (
            ReservationDeposit.objects
            .filter(
                guest_deposit_id=deposit.pk,
                reservation__status="RESERVED",
                status__in=("PENDING", "GUARANTEED"),
            )
            .select_related("reservation")
            .order_by("reservation__created_at", "reservation_id")
        )
        for allocation in allocations:
            first_night_amount = (
                Decimal(allocation.nightly_rate)
                * Decimal(allocation.number_of_rooms)
            ).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
            allocation.required_amount = first_night_amount
            if first_night_amount > 0 and remaining_balance >= first_night_amount:
                allocation.status = "GUARANTEED"
                allocation.allocated_amount = first_night_amount
                remaining_balance -= first_night_amount
            else:
                allocation.status = "PENDING"
                allocation.allocated_amount = Decimal("0.00")
            allocation.save(update_fields=[
                "required_amount", "allocated_amount", "status",
            ])


class Migration(migrations.Migration):
    dependencies = [
        ("billing", "0060_merge_booked_rate_and_deposit_reversal"),
    ]

    operations = [
        migrations.RunPython(
            migrate_reservation_guarantees_to_first_night,
            migrations.RunPython.noop,
        ),
    ]
