from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("wifi", "0007_wifiportaldesign"),
    ]

    operations = [
        migrations.AddField(
            model_name="wifiportaldesign",
            name="logo_image",
            field=models.ImageField(blank=True, null=True, upload_to="wifi/portal_logos/%Y/%m/"),
        ),
        migrations.AlterField(
            model_name="wifiportaldesign",
            name="logo_url",
            field=models.URLField(blank=True, help_text="Optional external logo URL. Uploading a logo below is preferred.", max_length=500),
        ),
    ]
