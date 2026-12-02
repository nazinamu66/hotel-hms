from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("kitchen", "0042_recipe_ingredient_reservations"),
    ]

    operations = [
        migrations.AlterField(
            model_name="kitchenticket",
            name="status",
            field=models.CharField(
                choices=[
                    ("NEW", "New"),
                    ("PREPARING", "Preparing"),
                    ("READY", "Ready"),
                    ("SERVED", "Served"),
                    ("CANCELLED", "Cancelled"),
                ],
                default="NEW",
                max_length=20,
            ),
        ),
    ]
