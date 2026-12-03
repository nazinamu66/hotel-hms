# Add an auditable many-to-many relationship between company invoices and group bookings.
import django.db.models.deletion
from django.db import migrations, models


def backfill_invoice_groups(apps, schema_editor):
    CompanyInvoice = apps.get_model("billing", "CompanyInvoice")
    CompanyInvoiceGroupReservation = apps.get_model(
        "billing", "CompanyInvoiceGroupReservation"
    )
    db_alias = schema_editor.connection.alias

    for invoice in (
        CompanyInvoice.objects.using(db_alias)
        .select_related("group_reservation")
        .iterator()
    ):
        group = invoice.group_reservation
        CompanyInvoiceGroupReservation.objects.using(db_alias).get_or_create(
            invoice_id=invoice.pk,
            group_reservation_id=group.pk,
            defaults={
                "group_reference_snapshot": group.reference,
                "group_name_snapshot": group.name or "",
                "stay_check_in": group.check_in_date,
                "stay_check_out": group.check_out_date,
            },
        )


class Migration(migrations.Migration):
    dependencies = [
        ("billing", "0051_reservation_reschedule_audit"),
    ]

    operations = [
        migrations.CreateModel(
            name="CompanyInvoiceGroupReservation",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("group_reference_snapshot", models.CharField(max_length=40)),
                ("group_name_snapshot", models.CharField(blank=True, max_length=200)),
                ("stay_check_in", models.DateField()),
                ("stay_check_out", models.DateField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "group_reservation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="company_invoice_links",
                        to="billing.groupreservation",
                    ),
                ),
                (
                    "invoice",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="group_links",
                        to="billing.companyinvoice",
                    ),
                ),
            ],
            options={
                "ordering": ["stay_check_in", "group_reference_snapshot", "id"],
            },
        ),
        migrations.AddConstraint(
            model_name="companyinvoicegroupreservation",
            constraint=models.UniqueConstraint(
                fields=("invoice", "group_reservation"),
                name="unique_company_invoice_group",
            ),
        ),
        migrations.AddField(
            model_name="companyinvoice",
            name="covered_groups",
            field=models.ManyToManyField(
                blank=True,
                related_name="consolidated_company_invoices",
                through="billing.CompanyInvoiceGroupReservation",
                to="billing.groupreservation",
            ),
        ),
        migrations.RunPython(
            backfill_invoice_groups,
            migrations.RunPython.noop,
        ),
    ]
