from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("kitchen", "0048_prepared_portion_ledger"),
    ]

    operations = [
        migrations.AddField(
            model_name="recipeingredientreservation",
            name="requires_preparation",
            field=models.BooleanField(
                default=False,
                help_text="True when the reserved quantity is measured in prepared portions.",
            ),
        ),
        migrations.AddField(
            model_name="recipeingredientreservation",
            name="prepared_stock_movement",
            field=models.OneToOneField(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="pos_ingredient_reservation",
                to="kitchen.preparedingredientmovement",
            ),
        ),
    ]
