from datetime import date
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Q, Sum
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from accounts.decorators import role_required
from accounting.models import BankAccount
from billing.models import (
    Company, CompanyDeposit, CompanyDepositTransaction, CompanyInvoice,
    GroupReservation,
)
from billing.services.company_invoices import create_company_invoice
from .group_booking_views import _frontdesk_hotel


@role_required("FRONTDESK", "MANAGER", "ADMIN")
@require_http_methods(["GET", "POST"])
def company_billing_workspace(request, company_id):
    """Company-wide workspace for group bookings, invoices and deposit activity."""
    hotel = _frontdesk_hotel(request.user)
    if hotel is None:
        return HttpResponseForbidden("Your account is not linked to a hotel.")

    company = get_object_or_404(Company, pk=company_id, hotel=hotel)
    if request.method == "POST":
        selected_ids = list(dict.fromkeys(request.POST.getlist("group_ids")))
        try:
            if not selected_ids:
                raise ValidationError("Select at least one group booking to invoice.")
            try:
                parsed_ids = [int(value) for value in selected_ids]
            except (TypeError, ValueError):
                raise ValidationError("One or more selected group bookings are invalid.")

            selected_groups = list(
                GroupReservation.objects.filter(
                    hotel=hotel, company=company, pk__in=parsed_ids
                ).order_by("pk")
            )
            if len(selected_groups) != len(set(parsed_ids)):
                raise ValidationError("One or more selected bookings do not belong to this company and hotel.")

            due_date_raw = request.POST.get("due_date", "").strip()
            due_date = date.fromisoformat(due_date_raw) if due_date_raw else None
            invoice = create_company_invoice(
                groups=selected_groups,
                user=request.user,
                due_date=due_date,
                notes=request.POST.get("notes", "").strip(),
            )
        except (ValidationError, ValueError) as exc:
            detail = "; ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
            messages.error(request, detail)
        else:
            messages.success(
                request,
                f"Draft invoice {invoice.invoice_number} created for {len(selected_groups)} group booking(s).",
            )
            return redirect("frontdesk_company_invoice_detail", invoice_id=invoice.pk)
        return redirect("frontdesk_company_billing_workspace", company_id=company.pk)

    groups = list(
        GroupReservation.objects.filter(hotel=hotel, company=company)
        .annotate(
            unbilled_company_total=Sum(
                "room_allocations__charges__amount",
                filter=Q(
                    room_allocations__charges__billing_party="COMPANY",
                    room_allocations__charges__amount__gt=0,
                    room_allocations__charges__company_invoice_link__isnull=True,
                ),
            )
        )
        .order_by("-created_at")
    )
    for group in groups:
        group.unbilled_company_total = group.unbilled_company_total or Decimal("0.00")

    invoices = list(
        CompanyInvoice.objects.filter(hotel=hotel, company=company)
        .prefetch_related("covered_groups", "payments", "deposit_applications")
        .order_by("-created_at")
    )
    deposit = CompanyDeposit.objects.filter(hotel=hotel, company=company).first()
    transactions = (
        CompanyDepositTransaction.objects.filter(deposit=deposit)
        .select_related("created_by", "bank_account", "company_invoice")
        .order_by("-created_at")[:50]
        if deposit else []
    )
    bank_accounts = BankAccount.objects.select_related("account").filter(
        hotel=hotel, is_active=True
    ).order_by("-is_default", "bank_name")

    context = {
        "company": company,
        "groups": groups,
        "invoices": invoices,
        "deposit_balance": deposit.balance if deposit else Decimal("0.00"),
        "deposit_transactions": transactions,
        "bank_accounts": bank_accounts,
        "unbilled_total": sum(
            (group.unbilled_company_total for group in groups), Decimal("0.00")
        ),
        "invoice_outstanding_total": sum(
            (invoice.balance_due for invoice in invoices if invoice.status == "ISSUED"),
            Decimal("0.00"),
        ),
        "invoice_issued_total": sum(
            (invoice.total_amount for invoice in invoices if invoice.status == "ISSUED"),
            Decimal("0.00"),
        ),
    }
    return render(request, "frontdesk/company_billing_workspace.html", context)
