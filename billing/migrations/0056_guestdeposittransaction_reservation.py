from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("billing", "0055_reservationguaranteereview"),
    ]

    operations = [
        migrations.AddField(
            model_name="guestdeposittransaction",
            name="reservation",
            field=models.ForeignKey(
                blank=True,
                help_text="Optional booking this deposit receipt was explicitly paid against.",
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="deposit_transactions",
                to="billing.reservation",
            ),
        ),
    ]
