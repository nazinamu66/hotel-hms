from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("restaurant", "0027_pos_food_fulfillment_quantities"),
    ]

    operations = [
        migrations.AlterField(
            model_name="menuitem",
            name="category",
            field=models.CharField(
                choices=[
                    ("DRINK", "Drink"),
                    ("FOOD", "Food"),
                    ("SERVICE", "Service"),
                ],
                default="DRINK",
                max_length=10,
            ),
        ),
    ]
