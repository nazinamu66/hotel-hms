from django.db import migrations, models


def preserve_existing_blocked_rooms(apps, schema_editor):
    MaintenanceTicket = apps.get_model("maintenance", "MaintenanceTicket")
    MaintenanceTicket.objects.filter(
        status__in=("OPEN", "IN_PROGRESS"),
        priority="HIGH",
        room__status="OUT_OF_ORDER",
    ).update(blocks_room_sale=True)


class Migration(migrations.Migration):

    dependencies = [
        ("maintenance", "0014_direct_material_receipt_usage"),
    ]

    operations = [
        migrations.AddField(
            model_name="maintenanceticket",
            name="blocks_room_sale",
            field=models.BooleanField(
                default=False,
                help_text="Only enable when the room is unsafe or unusable and must be removed from sale.",
            ),
        ),
        migrations.RunPython(
            preserve_existing_blocked_rooms,
            migrations.RunPython.noop,
        ),
    ]
