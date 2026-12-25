from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("billing", "0056_guestdeposittransaction_reservation"),
    ]

    operations = [
        migrations.AddField(
            model_name="guestdeposittransaction",
            name="reverses",
            field=models.OneToOneField(
                blank=True,
                help_text="Original forfeiture transaction reversed by this auditable credit.",
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="reversal",
                to="billing.guestdeposittransaction",
            ),
        ),
    ]
