from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("kitchen", "0043_kitchenticket_cancelled_status"),
    ]

    operations = [
        migrations.AlterField(
            model_name="directpurchase",
            name="status",
            field=models.CharField(
                choices=[
                    ("DRAFT", "Draft — awaiting management approval"),
                    ("APPROVED", "Approved"),
                    ("RECONCILIATION_PENDING", "Awaiting Reconciliation"),
                    ("PAID", "Paid"),
                    ("PARTIALLY_RECEIVED", "Partially Received"),
                    ("RECEIVED", "Received"),
                    ("REJECTED", "Rejected"),
                ],
                default="APPROVED",
                max_length=24,
            ),
        ),
        migrations.AlterField(
            model_name="directpurchase",
            name="approved_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
