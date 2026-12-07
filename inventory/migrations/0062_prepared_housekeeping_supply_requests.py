from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0061_stockcorrection_reversal"),
    ]

    operations = [
        migrations.AddField(
            model_name="lowstockrequest",
            name="prepared_unit",
            field=models.BooleanField(
                default=False,
                help_text="Request and fulfill this item in its prepared portion unit rather than its bulk base unit.",
            ),
        ),
        migrations.AddField(
            model_name="stocktransfer",
            name="prepared_unit",
            field=models.BooleanField(
                default=False,
                help_text="Transfer prepared portions using the prepared-stock ledger.",
            ),
        ),
    ]
