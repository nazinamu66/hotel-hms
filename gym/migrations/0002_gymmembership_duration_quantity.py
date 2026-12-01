from django.db import migrations, models
from django.db.models import Q


class Migration(migrations.Migration):

    dependencies = [
        ("gym", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="gymmembership",
            name="duration_quantity",
            field=models.PositiveSmallIntegerField(default=1),
        ),
        migrations.AddConstraint(
            model_name="gymmembership",
            constraint=models.CheckConstraint(
                condition=Q(duration_quantity__gte=1, duration_quantity__lte=31),
                name="gym_membership_duration_quantity_range",
            ),
        ),
    ]
