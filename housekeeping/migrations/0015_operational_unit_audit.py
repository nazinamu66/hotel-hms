from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("housekeeping", "0014_staffmaterialcustody"),
        ("inventory", "0066_product_operational_units"),
    ]

    operations = [
        migrations.AddField(
            model_name="staffmaterialcustodyline",
            name="issued_quantity",
            field=models.DecimalField(blank=True, decimal_places=3, max_digits=12, null=True),
        ),
        migrations.AddField(
            model_name="staffmaterialcustodyline",
            name="issued_unit",
            field=models.CharField(blank=True, max_length=20),
        ),
        migrations.AddField(
            model_name="staffmaterialcustodyreturn",
            name="entered_quantity",
            field=models.DecimalField(blank=True, decimal_places=3, max_digits=12, null=True),
        ),
        migrations.AddField(
            model_name="staffmaterialcustodyreturn",
            name="entered_unit",
            field=models.CharField(blank=True, max_length=20),
        ),
        migrations.AddField(
            model_name="cleaningmaterialusage",
            name="entered_quantity",
            field=models.DecimalField(blank=True, decimal_places=3, max_digits=12, null=True),
        ),
        migrations.AddField(
            model_name="cleaningmaterialusage",
            name="entered_unit",
            field=models.CharField(blank=True, max_length=20),
        ),
    ]
