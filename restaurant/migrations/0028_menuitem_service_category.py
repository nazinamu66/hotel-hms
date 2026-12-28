from django.db import migrations, models


def classify_existing_service_menu_items(apps, schema_editor):
    MenuItem = apps.get_model("restaurant", "MenuItem")
    MenuItem.objects.filter(
        product__product_type="SERVICE"
    ).update(category="SERVICE")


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
        migrations.RunPython(
            classify_existing_service_menu_items,
            migrations.RunPython.noop,
        ),
    ]
