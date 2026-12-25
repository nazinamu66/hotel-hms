from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("billing", "0057_guestdeposittransaction_reverses"),
    ]

    operations = [
        migrations.AlterField(
            model_name="guestdeposittransaction",
            name="transaction_type",
            field=models.CharField(
                choices=[
                    ("RECEIVED", "Deposit Received"),
                    ("APPLIED", "Deposit Applied"),
                    ("UNAPPLIED_CREDIT", "Unapplied Folio Credit"),
                    ("REFUNDED", "Deposit Refunded"),
                    ("FORFEITED", "Reservation Guarantee Forfeited"),
                    ("FORFEITURE_REVERSAL", "Reservation Guarantee Forfeiture Reversed"),
                ],
                max_length=20,
            ),
        ),
    ]
