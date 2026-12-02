from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("restaurant", "0026_menuitem_is_breakfast_item"),
        ("kitchen", "0042_recipe_ingredient_reservations"),
    ]

    operations = [
        migrations.AddField(
            model_name="posorderitem",
            name="precooked_quantity",
            field=models.PositiveIntegerField(blank=True, default=None, null=True),
        ),
        migrations.AddField(
            model_name="posorderitem",
            name="fresh_quantity",
            field=models.PositiveIntegerField(default=0),
        ),
    ]
