from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0065_lowstockrequest_purchase_units"),
    ]

    operations = [
        migrations.AddField(
            model_name="product",
            name="operational_unit_name",
            field=models.CharField(
                blank=True,
                help_text="Optional working unit used by staff, e.g. ml or gram.",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name="product",
            name="operational_units_per_base_unit",
            field=models.DecimalField(
                blank=True,
                decimal_places=3,
                help_text="Number of operational units in one base unit, e.g. 1000 ml per bottle.",
                max_digits=12,
                null=True,
            ),
        ),
    ]
