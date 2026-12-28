from django.conf import settings
from django.db import migrations, models
from decimal import Decimal
import django.db.models.deletion
import django.utils.timezone


class Migration(migrations.Migration):

    dependencies = [
        ("billing", "0054_guest_phone_normalization"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ReservationGuaranteeReview",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("status", models.CharField(
                    choices=[
                        ("PENDING", "Pending management review"),
                        ("RELEASED", "Released without forfeiture"),
                        ("FORFEITED", "Forfeited"),
                    ],
                    default="PENDING",
                    max_length=12,
                )),
                ("requested_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("reviewed_at", models.DateTimeField(blank=True, null=True)),
                ("decision_reason", models.TextField(blank=True)),
                ("forfeited_amount", models.DecimalField(decimal_places=2, default=Decimal("0.00"), max_digits=12)),
                ("requested_by", models.ForeignKey(
                    blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                    related_name="reservation_guarantee_reviews_requested",
                    to=settings.AUTH_USER_MODEL,
                )),
                ("reservation_deposit", models.ForeignKey(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="management_reviews",
                    to="billing.reservationdeposit",
                )),
                ("reviewed_by", models.ForeignKey(
                    blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                    related_name="reservation_guarantee_reviews_decided",
                    to=settings.AUTH_USER_MODEL,
                )),
            ],
            options={"ordering": ["-requested_at", "-id"]},
        ),
    ]
