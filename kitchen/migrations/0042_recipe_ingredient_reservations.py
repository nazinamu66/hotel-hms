import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
import django.utils.timezone
from decimal import Decimal


class Migration(migrations.Migration):
    dependencies = [
        ("kitchen", "0041_ingredient_preparation_batch"),
        ("restaurant", "0026_menuitem_is_breakfast_item"),
        ("inventory", "0058_alter_hotelfeature_feature"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="kitchenticketitem",
            name="fulfillment_source",
            field=models.CharField(
                choices=[("PRECOOKED", "Precooked"), ("MADE_TO_ORDER", "Fresh made-to-order")],
                default="PRECOOKED",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="kitchenticketitem",
            name="recipe_version",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="pos_kitchen_ticket_items",
                to="kitchen.recipeversion",
            ),
        ),
        migrations.CreateModel(
            name="RecipeIngredientReservation",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("quantity_reserved", models.DecimalField(decimal_places=3, max_digits=14)),
                ("quantity_consumed", models.DecimalField(decimal_places=3, default=Decimal("0.000"), max_digits=14)),
                ("status", models.CharField(choices=[("RESERVED", "Reserved"), ("CONSUMED", "Consumed"), ("RELEASED", "Released")], default="RESERVED", max_length=12)),
                ("total_cost", models.DecimalField(decimal_places=2, default=Decimal("0.00"), max_digits=14)),
                ("reserved_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("resolved_at", models.DateTimeField(blank=True, null=True)),
                ("department", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="pos_ingredient_reservations", to="inventory.department")),
                ("ingredient", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="pos_ingredient_reservations", to="inventory.product")),
                ("recipe_version", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="pos_ingredient_reservations", to="kitchen.recipeversion")),
                ("stock_movement", models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="pos_ingredient_reservation", to="inventory.stockmovement")),
                ("ticket_item", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="ingredient_reservations", to="kitchen.kitchenticketitem")),
            ],
            options={"ordering": ["ingredient__name", "pk"]},
        ),
        migrations.AddIndex(
            model_name="recipeingredientreservation",
            index=models.Index(fields=["ingredient", "department", "status"], name="kitch_pos_reserve_idx"),
        ),
        migrations.AddIndex(
            model_name="recipeingredientreservation",
            index=models.Index(fields=["ticket_item", "status"], name="kitch_pos_ticket_res_idx"),
        ),
        migrations.AddConstraint(
            model_name="recipeingredientreservation",
            constraint=models.CheckConstraint(condition=models.Q(("quantity_reserved__gt", 0)), name="kitch_pos_reserve_qty_positive"),
        ),
        migrations.AddConstraint(
            model_name="recipeingredientreservation",
            constraint=models.CheckConstraint(condition=models.Q(("quantity_consumed__gte", 0)), name="kitch_pos_consume_qty_nonnegative"),
        ),
    ]
