from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("billing", "0057_reservation_booked_nightly_rate"),
        ("billing", "0059_merge_pos_charge_destination_and_guest_deposit"),
    ]

    operations = []
