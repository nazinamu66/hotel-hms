# Generated for Security gate-to-Store receipt reconciliation.
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0067_lowstockrequest_shared_purchase_order"),
        ("security", "0012_security_employeeprofile_identity"),
    ]

    operations = [
        migrations.AddField(
            model_name="securitydeliveryvisit",
            name="gate_checked_quantities",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="securitydeliveryvisit",
            name="purchase_receipt",
            field=models.OneToOneField(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="security_delivery_visit",
                to="inventory.purchasereceipt",
            ),
        ),
    ]
