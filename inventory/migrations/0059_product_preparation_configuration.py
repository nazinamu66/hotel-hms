from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0058_alter_hotelfeature_feature"),
    ]

    operations = [
        migrations.AddField(
            model_name="product",
            name="requires_preparation",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="product",
            name="standard_portion_size",
            field=models.DecimalField(blank=True, decimal_places=3, max_digits=12, null=True),
        ),
        migrations.AddField(
            model_name="product",
            name="portion_unit",
            field=models.CharField(blank=True, default="portion", max_length=20),
        ),
    ]
