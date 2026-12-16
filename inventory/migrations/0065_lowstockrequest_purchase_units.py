from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0064_alter_product_housekeeping_issue_eligible"),
    ]

    operations = [
        migrations.AddField(
            model_name="lowstockrequest",
            name="requested_in_purchase_units",
            field=models.BooleanField(
                default=False,
                help_text="True when a PURCHASE request quantity is expressed in the product's purchase unit. Existing requests retain base-unit semantics.",
            ),
        ),
    ]
