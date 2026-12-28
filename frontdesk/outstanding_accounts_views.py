from decimal import Decimal

from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.shortcuts import render
from django.utils import timezone

from accounts.decorators import role_required
from accounts.services.access import get_accessible_hotels
from billing.models import Charge, CompanyInvoice, Folio


ALLOWED_ROLES = (
    "FRONTDESK",
    "MANAGER",
    "ACCOUNTANT",
    "CHIEF_ACCOUNTANT",
    "DIRECTOR",
    "ADMIN",
)


@role_required(*ALLOWED_ROLES)
def outstanding_accounts(request):
    """Central, read-only view of individual and corporate receivables."""
    user = request.user
    if user.role == "FRONTDESK" and not (
        user.is_department_head
        and user.department_id
        and user.department.department_type == "FRONTDESK"
    ):
        raise PermissionDenied

    hotels = get_accessible_hotels(user)
    if not hotels.exists():
        raise PermissionDenied

    folios = (
        Folio.objects.filter(hotel__in=hotels)
        .select_related("hotel", "guest", "room")
        .prefetch_related("charges", "payments", "balance_waivers")
        .order_by("hotel__name", "room__room_number", "-created_at")
    )
    individual_rows = []
    for folio in folios:
        balance = folio.balance
        if balance > Decimal("0.00"):
            individual_rows.append({
                "folio": folio,
                "hotel": folio.hotel,
                "guest": folio.guest,
                "room": folio.room,
                "balance": balance,
                "individual_charges": [charge for charge in folio.charges.all() if charge.billing_party == "INDIVIDUAL" and charge.amount > 0],
                "status": "Checked out" if folio.is_closed else "In house",
                "due_since": folio.check_in_at,
            })

    invoices = (
        CompanyInvoice.objects.filter(
            hotel__in=hotels,
            status="ISSUED",
        )
        .select_related("hotel", "company")
        .prefetch_related("payments", "deposit_applications")
        .order_by("hotel__name", "due_date", "invoice_number")
    )
    corporate_rows = []
    for invoice in invoices:
        balance = invoice.balance_due
        if balance > Decimal("0.00"):
            corporate_rows.append({
                "kind": "invoice",
                "invoice": invoice,
                "hotel": invoice.hotel,
                "company": invoice.company_name_snapshot or invoice.company.name,
                "reference": invoice.invoice_number,
                "balance": balance,
                "due_date": invoice.due_date,
                "url_name": "frontdesk_company_invoice_detail",
                "url_id": invoice.pk,
            })

    unbilled = (
        Charge.objects.filter(
            folio__hotel__in=hotels,
            billing_party="COMPANY",
            amount__gt=0,
            company_invoice_link__isnull=True,
        )
        .filter(
            Q(group_room_allocation__isnull=False)
            | Q(folio__reservation__isnull=False)
        )
        .select_related(
            "folio__hotel",
            "folio__guest",
            "folio__room",
            "group_room_allocation__group_reservation__company",
        )
        .order_by("folio__hotel__name", "-created_at")
    )
    unbilled_rows = []
    for charge in unbilled:
        allocation = charge.group_room_allocation
        group = allocation.group_reservation if allocation else None
        company = getattr(group, "company", None)
        unbilled_rows.append({
            "charge": charge,
            "hotel": charge.folio.hotel,
            "guest": charge.folio.guest,
            "room": charge.folio.room,
            "company": company.name if company else "Corporate account",
            "balance": charge.amount,
            "created_at": charge.created_at,
        })

    individual_total = sum(
        (row["balance"] for row in individual_rows), Decimal("0.00")
    )
    invoice_total = sum(
        (row["balance"] for row in corporate_rows), Decimal("0.00")
    )
    unbilled_total = sum(
        (row["balance"] for row in unbilled_rows), Decimal("0.00")
    )

    context = {
        "individual_rows": individual_rows,
        "corporate_rows": corporate_rows,
        "unbilled_rows": unbilled_rows,
        "individual_total": individual_total,
        "invoice_total": invoice_total,
        "unbilled_total": unbilled_total,
        "corporate_total": invoice_total + unbilled_total,
        "grand_total": individual_total + invoice_total + unbilled_total,
        "generated_at": timezone.localtime(),
    }
    return render(request, "frontdesk/outstanding_accounts.html", context)
