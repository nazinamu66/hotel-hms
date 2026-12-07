from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("kitchen", "0055_mixed_meal_combination_fulfilment"),
    ]

    operations = [
        migrations.AddField(
            model_name="kitchenshifthandoverline",
            name="stock_kind",
            field=models.CharField(
                choices=[
                    ("BULK", "Bulk stock"),
                    ("PREPARED", "Prepared portions"),
                    ("MANUAL", "Unregistered item"),
                ],
                default="BULK",
                max_length=12,
            ),
        ),
    ]
