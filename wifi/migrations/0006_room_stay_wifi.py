import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("billing", "0061_reservation_first_night_guarantee"),
        ("wifi", "0005_wifiusage"),
    ]

    operations = [
        migrations.CreateModel(
            name="WiFiSettings",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("default_guest_profile", models.ForeignKey(
                    blank=True, help_text="Profile automatically assigned to checked-in room guests.",
                    null=True, on_delete=django.db.models.deletion.PROTECT,
                    related_name="hotel_guest_wifi_settings", to="wifi.wifiprofile",
                )),
                ("hotel", models.OneToOneField(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name="wifi_settings", to="inventory.hotel",
                )),
            ],
        ),
        migrations.AddField(
            model_name="wifivoucher",
            name="folio",
            field=models.OneToOneField(
                blank=True, help_text="Room stay that owns this automatically issued voucher.",
                null=True, on_delete=django.db.models.deletion.SET_NULL,
                related_name="wifi_voucher", to="billing.folio",
            ),
        ),
    ]
