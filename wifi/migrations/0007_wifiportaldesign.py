import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0001_initial"),
        ("wifi", "0006_room_stay_wifi"),
    ]

    operations = [
        migrations.CreateModel(
            name="WiFiPortalDesign",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("brand_name", models.CharField(default="City Center Hotels", max_length=120)),
                ("welcome_heading", models.CharField(default="Welcome to CCH", max_length=120)),
                ("welcome_message", models.CharField(default="Enjoy fast, reliable internet during your stay.", max_length=300)),
                ("voucher_label", models.CharField(default="Wi-Fi voucher code", max_length=80)),
                ("connect_button_text", models.CharField(default="Connect to Guest Wi-Fi", max_length=60)),
                ("assistance_message", models.CharField(default="For assistance, please contact the Front Desk.", max_length=180)),
                ("footer_text", models.CharField(blank=True, default="", max_length=180)),
                ("logo_url", models.URLField(blank=True, max_length=500)),
                ("primary_color", models.CharField(default="#C99A4E", max_length=7)),
                ("background_color", models.CharField(default="#241D16", max_length=7)),
                ("is_published", models.BooleanField(default=False)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("hotel", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="wifi_portal_design", to="inventory.hotel")),
            ],
        ),
    ]
