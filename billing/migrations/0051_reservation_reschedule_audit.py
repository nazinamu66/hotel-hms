# Generated for auditable ordinary reservation rescheduling.
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
import django.utils.timezone


class Migration(migrations.Migration):

    dependencies = [
        ("billing", "0050_folio_negotiated_nightly_rate_and_more"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ReservationRescheduleAudit",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("old_check_in_date", models.DateField()),
                ("old_check_out_date", models.DateField()),
                ("new_check_in_date", models.DateField()),
                ("new_check_out_date", models.DateField()),
                ("reason", models.TextField()),
                ("changed_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("changed_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="reservation_reschedules", to=settings.AUTH_USER_MODEL)),
                ("reservation", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="reschedule_history", to="billing.reservation")),
            ],
            options={"ordering": ["-changed_at", "-pk"]},
        ),
    ]
