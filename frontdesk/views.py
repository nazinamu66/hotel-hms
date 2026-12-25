from accounts.decorators import role_required
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.contrib import messages
from rooms.models import Room, RoomCategory
from django.db import transaction
from billing.models import Guest, Folio
from collections import defaultdict
from decimal import Decimal
from core.models import BusinessProfile
from django.utils import timezone
from django.db.models import Q
from frontdesk.services import get_available_rooms
from datetime import timedelta, datetime
from maintenance.models import MaintenanceTicket
from django.core.exceptions import ValidationError
from frontdesk.workflows.check_in import check_in_guest
from django.http import JsonResponse, FileResponse, HttpResponse, HttpResponseNotAllowed
from django.views.decorators.http import require_POST
from io import BytesIO
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image as PDFImage
from xml.sax.saxutils import escape

from billing.models import (
    Payment,
    Guest,
    Folio,
    Reservation,
    GuestDeposit,
    GuestDepositTransaction,
    ReservationRoomAllocation,
    GroupReservationRoom,
)




@role_required("FRONTDESK", "MANAGER", "ADMIN")
def guest_search(request):

    hotel = request.user.department.hotel
    query = request.GET.get("q", "").strip()

    guests = Guest.objects.filter(hotel=hotel)

    if query:
        guests = guests.filter(
            Q(first_name__icontains=query) |
            Q(last_name__icontains=query) |
            Q(phone__icontains=query) |
            Q(email__icontains=query) |
            Q(id_number__icontains=query)
        )

    guests = guests.order_by("-created_at")[:50]

    return render(
        request,
        "frontdesk/guest_search.html",
        {
            "guests": guests,
            "query": query,
        }
    )

@role_required("FRONTDESK", "MANAGER", "ADMIN")
def guest_search_api(request):

    hotel = request.user.department.hotel
    query = request.GET.get("q", "").strip()

    if not query:
        return JsonResponse({"results": []})

    guests = (
        Guest.objects
        .filter(hotel=hotel)
        .filter(
            Q(first_name__icontains=query) |
            Q(last_name__icontains=query) |
            Q(phone__icontains=query) |
            Q(email__icontains=query) |
            Q(id_number__icontains=query)
        )
        .order_by("first_name", "last_name")[:20]
    )

    results = []

    for guest in guests:
        results.append({
            "id": guest.id,
            "name": guest.full_name,
            "phone": guest.phone or "",
            "email": guest.email or "",
            "id_number": guest.id_number or "",
        })

    return JsonResponse({
        "results": results
    })


@role_required("FRONTDESK", "MANAGER", "ADMIN")
def guest_profile(request, guest_id):

    hotel = request.user.department.hotel

    guest = get_object_or_404(
        Guest,
        id=guest_id,
        hotel=hotel,
    )

    folios = (
        Folio.objects
        .filter(guest=guest)
        .select_related("room")
        .order_by("-created_at")
    )

    total_spent = sum(
        f.total_charges for f in folios
    )

    active_folio = folios.filter(
        is_closed=False
    ).first()

    guest_deposit = (
        GuestDeposit.objects
        .filter(
            guest=guest,
            hotel=hotel,
        )
        .first()
    )

    deposit_transactions = []

    if guest_deposit:
        deposit_transactions = (
            guest_deposit.transactions
            .select_related("created_by", "folio", "reservation")
            .order_by("-created_at")[:20]
        )

    context = {
        "guest": guest,
        "folios": folios,
        "active_folio": active_folio,
        "total_spent": total_spent,
        "guest_deposit": guest_deposit,
        "deposit_transactions": deposit_transactions,
    }

    return render(
        request,
        "frontdesk/guest_profile.html",
        context
    )

@role_required("FRONTDESK", "MANAGER", "ADMIN")
def guest_id_document(request, guest_id):

    hotel = request.user.department.hotel

    guest = get_object_or_404(
        Guest,
        id=guest_id,
        hotel=hotel,
    )

    if not guest.id_document:
        return JsonResponse(
            {"error": "No identity document uploaded."},
            status=404,
        )

    response = FileResponse(
        guest.id_document.open("rb"),
        content_type="image/jpeg",
    )

    filename = guest.id_document.name.rsplit("/", 1)[-1]

    response["Content-Disposition"] = (
        f'inline; filename="{filename}"'
    )

    return response


@role_required("FRONTDESK", "ADMIN")
def guest_deposit_receive(request, guest_id):

    from accounting.models import BankAccount
    from billing.models import GuestDeposit, Reservation
    from billing.services.guest_deposit import receive_guest_deposit

    hotel = request.user.department.hotel
    guest = get_object_or_404(Guest, id=guest_id, hotel=hotel)
    deposit = GuestDeposit.objects.filter(guest=guest, hotel=hotel).first()
    reservations = Reservation.objects.filter(
        guest=guest,
        hotel=hotel,
        status__in=["RESERVED", "CHECKED_IN"],
    ).order_by("check_in_date", "id")

    if request.method == "POST":
        from decimal import Decimal, InvalidOperation

        try:
            amount = Decimal(request.POST.get("amount", "0"))
            method = request.POST.get("method", "").strip().upper()
            reference = request.POST.get("reference", "").strip()
            note = request.POST.get("note", "").strip()
            bank_account_id = request.POST.get("bank_account", "").strip()
            reservation_id = request.POST.get("reservation", "").strip()
            reservation = None
            if reservation_id:
                reservation = get_object_or_404(reservations, pk=reservation_id)

            bank_account = None
            if method in ("POS", "TRANSFER"):
                bank_account = get_object_or_404(
                    BankAccount.objects.select_related("account"),
                    id=bank_account_id,
                    hotel=hotel,
                    is_active=True,
                )

            _deposit, transaction_record = receive_guest_deposit(
                guest=guest,
                hotel=hotel,
                amount=amount,
                method=method,
                user=request.user,
                reference=reference,
                note=note,
                bank_account=bank_account,
                reservation=reservation,
            )
        except (ValidationError, InvalidOperation, ValueError) as exc:
            messages.error(request, str(exc))
            return redirect(request.path)
        except Exception as exc:
            messages.error(request, str(exc))
            return redirect(request.path)

        messages.success(request, f"Guest deposit of ₦{amount:,.2f} recorded successfully.")
        return redirect("frontdesk_guest_deposit_receipt_pdf", transaction_id=transaction_record.pk)

    bank_accounts = BankAccount.objects.select_related("account").filter(
        hotel=hotel, is_active=True,
    ).order_by("-is_default", "bank_name")

    return render(request, "frontdesk/guest_deposit_receive.html", {
        "guest": guest,
        "deposit": deposit,
        "bank_accounts": bank_accounts,
        "reservations": reservations,
        "selected_reservation_id": request.GET.get("reservation", ""),
    })


@role_required("FRONTDESK", "MANAGER", "ADMIN")
def guest_deposit_receipt_pdf(request, transaction_id):
    """Reprintable acknowledgement for one immutable guest deposit receipt."""
    transaction_record = get_object_or_404(
        GuestDepositTransaction.objects.select_related(
            "deposit__guest",
            "deposit__hotel",
            "created_by",
            "reservation",
            "reservation__room_category",
            "reservation__reservation_deposit",
        ),
        pk=transaction_id,
        transaction_type="RECEIVED",
        deposit__hotel=request.user.department.hotel,
    )
    hotel = transaction_record.deposit.hotel
    guest = transaction_record.deposit.guest
    reservation = transaction_record.reservation
    business = BusinessProfile.objects.filter(hotel=hotel).first()
    generated_at = timezone.localtime()

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=18 * mm,
        leftMargin=18 * mm,
        topMargin=15 * mm,
        bottomMargin=15 * mm,
        title=f"Guest Deposit Acknowledgement #{transaction_record.pk}",
        author=business.name if business else hotel.name,
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "DepositReceiptTitle", parent=styles["Title"],
        fontName="Helvetica-Bold", fontSize=16, leading=19,
        alignment=1, textColor=colors.HexColor("#172033"), spaceAfter=5,
    )
    sub_style = ParagraphStyle(
        "DepositReceiptSub", parent=styles["Normal"],
        fontSize=8, leading=11, alignment=1,
        textColor=colors.HexColor("#475569"),
    )
    body_style = ParagraphStyle(
        "DepositReceiptBody", parent=styles["Normal"],
        fontSize=9, leading=13, textColor=colors.HexColor("#1f2937"),
    )
    small_style = ParagraphStyle(
        "DepositReceiptSmall", parent=styles["Normal"],
        fontSize=7.5, leading=10, textColor=colors.HexColor("#475569"),
    )

    story = []
    brand_name = business.name if business else hotel.name
    if business and business.logo:
        try:
            business.logo.open("rb")
            logo = PDFImage(business.logo, width=24 * mm, height=20 * mm, kind="proportional")
            business.logo.close()
            brand = Table(
                [[logo, Paragraph(f"<b>{escape(brand_name)}</b>", title_style)]],
                colWidths=[30 * mm, 145 * mm],
            )
            brand.setStyle(TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ALIGN", (1, 0), (1, 0), "CENTER"),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]))
            story.append(brand)
        except Exception:
            story.append(Paragraph(escape(brand_name), title_style))
    else:
        story.append(Paragraph(f"<b>{escape(brand_name)}</b>", title_style))

    address_parts = []
    if business:
        if business.address:
            address_parts.append(business.address.replace("\n", ", "))
        locality = ", ".join(part for part in [business.city, business.state, business.country] if part)
        if locality:
            address_parts.append(locality)
    elif hotel.location:
        address_parts.append(hotel.location)
    if address_parts:
        story.append(Paragraph(escape(" · ".join(address_parts)), sub_style))

    story.extend([
        Spacer(1, 9 * mm),
        Paragraph("GUEST DEPOSIT ACKNOWLEDGEMENT", title_style),
        Paragraph(f"Receipt No: <b>GD-{transaction_record.pk:06d}</b>", sub_style),
        Spacer(1, 7 * mm),
    ])

    details = [
        ["Guest", guest.full_name],
        ["Guest phone", guest.phone or "—"],
        ["Receipt date", timezone.localtime(transaction_record.created_at).strftime("%d %b %Y, %H:%M")],
        ["Amount received", f"NGN {transaction_record.amount:,.2f}"],
        ["Payment method", transaction_record.get_payment_method_display() if hasattr(transaction_record, "get_payment_method_display") else transaction_record.payment_method or "—"],
        ["Payment reference", transaction_record.reference or "—"],
        ["Received by", str(transaction_record.created_by or "—")],
        ["Deposit note", transaction_record.note or "—"],
    ]
    if reservation:
        details.extend([
            ["Reservation", f"#{reservation.pk}"],
            ["Stay dates", f"{reservation.check_in_date:%d %b %Y} to {reservation.check_out_date:%d %b %Y}"],
            ["Room category", str(reservation.room_category)],
        ])
        if hasattr(reservation, "reservation_deposit"):
            details.append(["Required guarantee", f"NGN {reservation.reservation_deposit.required_amount:,.2f}"])
            details.append(["Guarantee status", reservation.reservation_deposit.get_status_display()])

    rows = [[Paragraph(f"<b>{escape(label)}</b>", body_style), Paragraph(escape(str(value)), body_style)] for label, value in details]
    table = Table(rows, colWidths=[48 * mm, 125 * mm], hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#f1f5f9")),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d7e0ea")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    story.append(table)
    story.extend([
        Spacer(1, 7 * mm),
        Paragraph("<b>Important acknowledgement</b>", body_style),
        Paragraph(
            "This document acknowledges the deposit transaction recorded above. "
            "It is not a room invoice, proof of full settlement, or confirmation of check-in. "
            "Any reservation guarantee shown is an allocation of guest deposit and is governed "
            "by the reservation terms recorded in the hotel system.",
            small_style,
        ),
        Spacer(1, 4 * mm),
        Paragraph(
            "Standard hotel check-out is 12:00 noon. Guests should confirm any approved "
            "extension or special arrangement with Front Desk.",
            small_style,
        ),
        Spacer(1, 9 * mm),
        Paragraph(f"Reprinted: {generated_at:%d %b %Y, %H:%M}", small_style),
    ])

    doc.build(story)
    response = HttpResponse(buffer.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = (
        f'attachment; filename="guest-deposit-receipt-{transaction_record.pk}.pdf"'
    )
    return response

@role_required("FRONTDESK", "ADMIN")
def guest_create(request):

    hotel = request.user.department.hotel

    next_page = request.GET.get("next", "").strip()

    if request.method == "POST":

        first_name = request.POST.get("first_name", "").strip()
        last_name = request.POST.get("last_name", "").strip()
        phone = request.POST.get("phone", "").strip()
        email = request.POST.get("email", "").strip()
        nationality = request.POST.get("nationality", "").strip()
        id_number = request.POST.get("id_number", "").strip()

        id_document = request.FILES.get("id_document")

        if not first_name or not last_name:
            messages.error(
                request,
                "First and last name are required."
            )
            return redirect(request.path)

        from billing.services.guest_profiles import (
            find_similar_guest_names,
            normalize_guest_phone,
        )
        try:
            normalized_phone = normalize_guest_phone(phone)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect(request.path)

        if Guest.objects.filter(
            hotel=hotel,
            phone_normalized=normalized_phone,
        ).exists():
            messages.error(
                request,
                "A guest profile with this phone number already exists. "
                "Open the existing profile instead of creating another one.",
            )
            return redirect(request.path)

        similar_guests = find_similar_guest_names(
            hotel=hotel,
            first_name=first_name,
            last_name=last_name,
        )
        guest = Guest.objects.create(
            hotel=hotel,
            first_name=first_name,
            last_name=last_name,
            phone=normalized_phone,
            phone_normalized=normalized_phone,
            email=email,
            nationality=nationality,
            id_number=id_number,
            id_document=id_document,
        )
        if similar_guests:
            names = ", ".join(
                f"{match.full_name} (Guest #{match.pk})"
                for match in similar_guests
            )
            messages.warning(
                request,
                f"Guest profile created. Please check these similar existing names before creating another profile: {names}.",
            )

        if next_page == "reservation":

            messages.success(
                request,
                "Guest created successfully. "
                "Please complete the reservation."
            )

            return redirect(
                f"/frontdesk/reservations/create/?guest={guest.id}"
            )

        messages.success(
            request,
            "Guest created successfully."
        )

        return redirect(
            "frontdesk_guest_profile",
            guest.id,
        )

    return render(
        request,
        "frontdesk/guest_create.html",
        {
            "next_page": next_page,
        },
    )

@role_required("FRONTDESK", "ADMIN")
def guest_edit(request, guest_id):

    hotel = request.user.department.hotel

    guest = get_object_or_404(
        Guest,
        id=guest_id,
        hotel=hotel,
    )

    if request.method == "POST":

        first_name = request.POST.get("first_name", "").strip()
        last_name = request.POST.get("last_name", "").strip()
        phone = request.POST.get("phone", "").strip()
        email = request.POST.get("email", "").strip()
        nationality = request.POST.get("nationality", "").strip()
        id_number = request.POST.get("id_number", "").strip()

        if not first_name or not last_name:
            messages.error(
                request,
                "First and last name are required."
            )
            return redirect("frontdesk_guest_edit", guest.id)

        from billing.services.guest_profiles import (
            find_similar_guest_names,
            normalize_guest_phone,
        )
        try:
            normalized_phone = normalize_guest_phone(phone)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect("frontdesk_guest_edit", guest.id)

        if Guest.objects.filter(
            hotel=hotel,
            phone_normalized=normalized_phone,
        ).exclude(pk=guest.pk).exists():
            messages.error(
                request,
                "Another guest profile already uses this phone number. "
                "Review the existing profile before saving.",
            )
            return redirect("frontdesk_guest_edit", guest.id)

        similar_guests = find_similar_guest_names(
            hotel=hotel,
            first_name=first_name,
            last_name=last_name,
            exclude_guest_id=guest.pk,
        )
        guest.first_name = first_name
        guest.last_name = last_name
        guest.phone = normalized_phone
        guest.phone_normalized = normalized_phone
        guest.email = email
        guest.nationality = nationality
        guest.id_number = id_number

        id_document = request.FILES.get("id_document")

        if id_document:
            guest.id_document = id_document

        guest.save()

        if similar_guests:
            names = ", ".join(
                f"{match.full_name} (Guest #{match.pk})"
                for match in similar_guests
            )
            messages.warning(
                request,
                f"Guest information updated. Please check these similar existing names: {names}.",
            )
        else:
            messages.success(
                request,
                "Guest information updated successfully."
            )

        return redirect(
            "frontdesk_guest_profile",
            guest.id
        )

    return render(
        request,
        "frontdesk/guest_edit.html",
        {
            "guest": guest,
        },
    )

def build_invoice_context(folio):
    room = folio.room
    guest = folio.guest
    payments = folio.payments.all().order_by("collected_at")

    charges_by_department = defaultdict(
        lambda: {
            "charges": [],
            "subtotal": Decimal("0.00"),
        }
    )

    for charge in folio.charges.filter(billing_party="INDIVIDUAL").select_related("department"):
        dept = charge.department.name

        charges_by_department[dept]["charges"].append(charge)
        charges_by_department[dept]["subtotal"] += charge.amount

    business = BusinessProfile.objects.filter(
        hotel_id=folio.hotel_id
    ).first()

    return {
        "business": business,
        "folio": folio,
        "room": room,
        "guest": guest,
        "payments": payments,
        "charges_by_department": dict(charges_by_department),
        "total_charges": folio.total_charges,
        "total_payments": folio.total_payments,
        "balance": folio.balance,
        "total_waivers": folio.total_waivers,
        "balance_waivers": folio.balance_waivers.select_related("waived_by").all(),
        "checkout_authorizations": folio.checkout_authorizations.select_related("approved_by").all(),
    }


def _invoice_pdf_response(context):
    """Render a downloadable folio invoice PDF."""
    buffer = BytesIO()
    folio = context["folio"]
    business = context["business"]
    doc = SimpleDocTemplate(
        buffer, pagesize=A4, rightMargin=12*mm, leftMargin=12*mm,
        topMargin=10*mm, bottomMargin=13*mm,
        title=f"Invoice {folio.pk}",
        author=business.name if business else "Hotel",
    )
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name="HotelTitle", parent=styles["Title"],
        fontSize=15, leading=17, textColor=colors.HexColor("#17365D"),
        alignment=0, spaceAfter=3))
    styles.add(ParagraphStyle(name="InvoiceHeading", parent=styles["Heading1"],
        fontSize=16, leading=18, textColor=colors.HexColor("#17365D")))
    styles.add(ParagraphStyle(name="SectionHeading", parent=styles["Heading2"],
        fontSize=9, leading=10, textColor=colors.HexColor("#294766"),
        spaceBefore=6, spaceAfter=3))
    styles.add(ParagraphStyle(name="SmallMuted", parent=styles["BodyText"],
        fontSize=7, leading=8, textColor=colors.HexColor("#64748B")))
    styles.add(ParagraphStyle(name="CellText", parent=styles["BodyText"],
        fontSize=7, leading=8, wordWrap="CJK"))
    styles.add(ParagraphStyle(name="CellRight", parent=styles["CellText"], alignment=TA_RIGHT))
    styles.add(ParagraphStyle(name="CellBold", parent=styles["CellText"], fontName="Helvetica-Bold"))
    styles.add(ParagraphStyle(name="CellBoldRight", parent=styles["CellBold"], alignment=TA_RIGHT))

    def p(value, style="CellText"):
        return Paragraph(escape(str(value if value is not None else "—")), styles[style])

    def amount(value):
        return f"NGN {Decimal(value or 0):,.2f}"

    story = []
    brand_cells = []
    if business and business.logo:
        try:
            brand_cells.append(PDFImage(business.logo.path, width=21*mm, height=16*mm, kind="proportional"))
        except (AttributeError, OSError, ValueError):
            pass
    company = [Paragraph(escape(business.name if business else "Hotel Management System"), styles["HotelTitle"])]
    if business:
        for line in (business.address, f"Phone: {business.phone}" if business.phone else "",
                     f"Email: {business.email}" if business.email else ""):
            if line:
                company.append(Paragraph(escape(str(line)), styles["SmallMuted"]))
    brand_cells.append(company)
    brand = Table([brand_cells], colWidths=[30*mm, 148*mm] if len(brand_cells) == 2 else [178*mm])
    brand.setStyle(TableStyle([
        ("VALIGN",(0,0),(-1,-1),"MIDDLE"), ("LINEBELOW",(0,0),(-1,-1),1.5,colors.HexColor("#244F7E")),
        ("BOTTOMPADDING",(0,0),(-1,-1),10), ("LEFTPADDING",(0,0),(-1,-1),0),
        ("RIGHTPADDING",(0,0),(-1,-1),0),
    ]))
    story += [brand, Spacer(1, 4*mm)]

    guest, room = context["guest"], context["room"]
    guest_name = f"{guest.first_name} {guest.last_name}" if guest else "Guest information unavailable"
    title = Table([[
        Paragraph("FINAL INVOICE", styles["InvoiceHeading"]),
        Paragraph(f"<b>INVOICE #{folio.pk}</b><br/>Issued {folio.created_at:%d %b %Y}",
                  ParagraphStyle("InvoiceMeta", parent=styles["SmallMuted"], alignment=TA_RIGHT)),
    ]], colWidths=[100*mm, 78*mm])
    title.setStyle(TableStyle([("VALIGN",(0,0),(-1,-1),"BOTTOM"),
        ("LEFTPADDING",(0,0),(-1,-1),0),("RIGHTPADDING",(0,0),(-1,-1),0)]))
    story += [title, Spacer(1, 3*mm)]

    details = [
        [p("BILLED TO","CellBold"), p("STAY DETAILS","CellBold")],
        [p(guest_name), p(f"Room {room.room_number}" if room else "Room —")],
        [p(guest.phone if guest else "—"), p(f"Folio reference: {folio.pk}")],
        [p(guest.email if guest else "—"), p(f"Invoice date: {folio.created_at:%d %b %Y}")],
    ]
    meta = Table(details, colWidths=[89*mm,89*mm])
    meta.setStyle(TableStyle([
        ("BACKGROUND",(0,0),(-1,-1),colors.HexColor("#F5F8FC")),
        ("BOX",(0,0),(-1,-1),0.5,colors.HexColor("#DCE5EF")),
        ("INNERGRID",(0,0),(-1,-1),0.25,colors.HexColor("#E4EAF1")),
        ("VALIGN",(0,0),(-1,-1),"TOP"),("LEFTPADDING",(0,0),(-1,-1),9),
        ("RIGHTPADDING",(0,0),(-1,-1),9),("TOPPADDING",(0,0),(-1,-1),6),
        ("BOTTOMPADDING",(0,0),(-1,-1),4),
    ]))
    story.append(meta)

    for department, data in context["charges_by_department"].items():
        story.append(Paragraph(escape(str(department)), styles["SectionHeading"]))
        rows = [[p("Description","CellBold"),p("Amount","CellBoldRight")]]
        for charge in data["charges"]:
            rows.append([p(charge.description),p(amount(charge.amount),"CellRight")])
        rows.append([p("Department subtotal","CellBoldRight"),p(amount(data["subtotal"]),"CellBoldRight")])
        table = Table(rows,colWidths=[128*mm,50*mm],repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#EEF3F8")),
            ("BACKGROUND",(0,-1),(-1,-1),colors.HexColor("#F5F8FC")),
            ("LINEBELOW",(0,0),(-1,0),0.7,colors.HexColor("#CFD9E5")),
            ("LINEABOVE",(0,-1),(-1,-1),0.7,colors.HexColor("#CFD9E5")),
            ("LINEBELOW",(0,1),(-1,-2),0.25,colors.HexColor("#E6EBF1")),
            ("VALIGN",(0,0),(-1,-1),"TOP"),("LEFTPADDING",(0,0),(-1,-1),8),
            ("RIGHTPADDING",(0,0),(-1,-1),8),("TOPPADDING",(0,0),(-1,-1),3),
            ("BOTTOMPADDING",(0,0),(-1,-1),3),
        ]))
        story.append(table)

    story.append(Paragraph("Payments received",styles["SectionHeading"]))
    payment_rows=[[p("Payment method","CellBold"),p("Date received","CellBold"),p("Amount","CellBoldRight")]]
    for payment in context["payments"]:
        payment_rows.append([p(payment.method),p(payment.collected_at.strftime("%d %b %Y, %H:%M")),
                             p(amount(payment.amount),"CellRight")])
    if not context["payments"]:
        payment_rows.append([p("No payments recorded"),"", ""])
    payment_table=Table(payment_rows,colWidths=[60*mm,68*mm,50*mm],repeatRows=1)
    payment_table.setStyle(TableStyle([
        ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#EEF3F8")),
        ("LINEBELOW",(0,0),(-1,0),0.7,colors.HexColor("#CFD9E5")),
        ("LINEBELOW",(0,1),(-1,-1),0.25,colors.HexColor("#E6EBF1")),
        ("VALIGN",(0,0),(-1,-1),"TOP"),("LEFTPADDING",(0,0),(-1,-1),8),
        ("RIGHTPADDING",(0,0),(-1,-1),8),("TOPPADDING",(0,0),(-1,-1),3),
        ("BOTTOMPADDING",(0,0),(-1,-1),3),
    ]))
    story.append(payment_table)

    if context.get("balance_waivers"):
        story.append(Paragraph("Approved balance waivers", styles["SectionHeading"]))
        waiver_rows = [[p("Date","CellBold"), p("Reason / authorised by","CellBold"), p("Amount","CellBoldRight")]]
        for waiver in context["balance_waivers"]:
            approver = waiver.waived_by.get_full_name() or waiver.waived_by.username
            waiver_rows.append([
                p(waiver.waived_at.strftime("%d %b %Y, %H:%M")),
                p(f"{waiver.reason} — {approver}"),
                p(amount(waiver.amount), "CellRight"),
            ])
        story.append(Table(waiver_rows, colWidths=[42*mm, 94*mm, 42*mm], repeatRows=1))

    totals=[
        [p("Total charges","CellBold"),p(amount(context["total_charges"]),"CellBoldRight")],
        [p("Total payments","CellBold"),p(amount(context["total_payments"]),"CellBoldRight")],
        [p("Total balance waivers","CellBold"),p(amount(context.get("total_waivers", 0)),"CellBoldRight")],
        [p("Outstanding balance","CellBold"),p(amount(context["balance"]),"CellBoldRight")],
    ]
    summary=Table(totals,colWidths=[65*mm,48*mm],hAlign="RIGHT")
    summary.setStyle(TableStyle([
        ("BACKGROUND",(0,0),(-1,-2),colors.HexColor("#F5F8FC")),
        ("BACKGROUND",(0,-1),(-1,-1),colors.HexColor("#EAF1F8")),
        ("BOX",(0,0),(-1,-1),0.6,colors.HexColor("#D5DFEA")),
        ("INNERGRID",(0,0),(-1,-1),0.25,colors.HexColor("#E0E7EF")),
        ("LEFTPADDING",(0,0),(-1,-1),9),("RIGHTPADDING",(0,0),(-1,-1),9),
        ("TOPPADDING",(0,0),(-1,-1),4),("BOTTOMPADDING",(0,0),(-1,-1),4),
    ]))
    story += [Spacer(1,3*mm),summary]

    def page_footer(canvas, document):
        canvas.saveState()
        canvas.setFont("Helvetica",8)
        canvas.setFillColor(colors.HexColor("#718096"))
        canvas.drawString(16*mm,9*mm,f"{business.name if business else 'Hotel'} · Invoice #{folio.pk}")
        canvas.drawRightString(A4[0]-16*mm,9*mm,f"Page {document.page}")
        canvas.restoreState()

    doc.build(story,onFirstPage=page_footer,onLaterPages=page_footer)
    pdf=buffer.getvalue()
    buffer.close()
    response=HttpResponse(pdf,content_type="application/pdf")
    response["Content-Disposition"]=f'attachment; filename="invoice-{folio.pk}.pdf"'
    response["Content-Length"]=str(len(pdf))
    return response


@role_required("FRONTDESK", "MANAGER", "DIRECTOR", "ADMIN")
def invoice_pdf_view(request, folio_id):
    from accounts.services.access import get_accessible_hotels
    folio = get_object_or_404(
        Folio.objects.filter(hotel__in=get_accessible_hotels(request.user)),
        pk=folio_id,
    )
    return _invoice_pdf_response(build_invoice_context(folio))


@role_required("FRONTDESK", "MANAGER", "DIRECTOR", "ADMIN")
def invoice_view(request, folio_id):
    from accounts.services.access import get_accessible_hotels
    folio = get_object_or_404(
        Folio.objects.filter(hotel__in=get_accessible_hotels(request.user)),
        pk=folio_id,
    )
    context = build_invoice_context(folio)
    context["can_waive_balance"] = request.user.role in {"DIRECTOR", "ADMIN"}
    return render(request, "frontdesk/invoice.html", context)


@role_required("FRONTDESK", "MANAGER", "ADMIN")
def folio_invoice(request, folio_id):
    folio = get_object_or_404(Folio, id=folio_id)

    grouped = defaultdict(lambda: {
        "charges": [],
        "subtotal": Decimal("0.00")
    })

    for charge in folio.charges.filter(billing_party="INDIVIDUAL").select_related("department"):
        dept = charge.department.name
        grouped[dept]["charges"].append(charge)
        grouped[dept]["subtotal"] += charge.amount

    context = {
        "folio": folio,
        "room": folio.room,
        "guest": folio.guest,
        "grouped_charges": dict(grouped),
        "payments": folio.payments.all().order_by("collected_at"),
        "total_charges": folio.total_charges,
        "total_payments": folio.total_payments,
        "balance": folio.balance,
    }

    return render(
        request,
        "frontdesk/invoice.html",
        context
    )


@role_required("FRONTDESK", "MANAGER", "ADMIN")
def police_guest_register(request):
    """Printable, hotel-scoped snapshot of guests with active room stays."""
    from django.utils import timezone

    hotel = request.user.department.hotel
    generated_at = timezone.localtime()
    today = timezone.localdate()

    active_stays = (
        Folio.objects.filter(
            hotel=hotel,
            folio_type="ROOM",
            is_closed=False,
        )
        .select_related("guest", "room")
        .order_by("room__room_number", "guest__last_name", "guest__first_name")
    )

    rows = []
    missing_identity_count = 0
    for folio in active_stays:
        guest = folio.guest
        if not guest or not guest.id_number:
            missing_identity_count += 1
        rows.append({
            "guest": guest,
            "room": folio.room,
            "check_in_at": folio.check_in_at,
            "expected_departure": folio.check_out_at,
            "missing_identity": not bool(guest and guest.id_number),
        })

    return render(
        request,
        "frontdesk/police_guest_register.html",
        {
            "hotel": hotel,
            "business": BusinessProfile.objects.filter(hotel=hotel).first(),
            "report_date": today,
            "generated_at": generated_at,
            "rows": rows,
            "guest_count": len(rows),
            "missing_identity_count": missing_identity_count,
        },
    )


@role_required("FRONTDESK", "MANAGER", "ADMIN")
def police_guest_register_pdf(request):
    """Generate the official PDF version of the current in-house guest register."""
    from django.utils import timezone

    hotel = request.user.department.hotel
    business = BusinessProfile.objects.filter(hotel=hotel).first()
    generated_at = timezone.localtime()
    stays = (
        Folio.objects.filter(
            hotel=hotel,
            folio_type="ROOM",
            is_closed=False,
        )
        .select_related("guest", "room")
        .order_by("room__room_number", "guest__last_name", "guest__first_name")
    )

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=(A4[1], A4[0]),
        rightMargin=10 * mm,
        leftMargin=10 * mm,
        topMargin=10 * mm,
        bottomMargin=12 * mm,
        title=f"Daily Police Guest Register - {hotel.name}",
        author=(business.name if business else hotel.name),
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "PoliceRegisterTitle", parent=styles["Title"],
        fontName="Helvetica-Bold", fontSize=15, leading=18,
        alignment=1, textColor=colors.HexColor("#172033"), spaceAfter=4,
    )
    sub_style = ParagraphStyle(
        "PoliceRegisterSub", parent=styles["Normal"],
        fontSize=8, leading=11, alignment=1,
        textColor=colors.HexColor("#475569"),
    )
    cell_style = ParagraphStyle(
        "PoliceRegisterCell", parent=styles["Normal"],
        fontSize=7, leading=9, wordWrap="CJK",
    )
    head_style = ParagraphStyle(
        "PoliceRegisterHead", parent=cell_style,
        fontName="Helvetica-Bold", textColor=colors.white,
    )

    story = []
    if business and business.logo:
        try:
            business.logo.open("rb")
            logo = PDFImage(business.logo, width=25 * mm, height=22 * mm, kind="proportional")
            business.logo.close()
            # Keep the logo anchored in the left margin while centering
            # the hotel name on the physical page, not in the remaining space.
            brand = Table(
                [[logo, Paragraph(f"<b>{escape(business.name)}</b>", title_style), ""]],
                colWidths=[32 * mm, 208 * mm, 32 * mm],
                hAlign="CENTER",
            )
            brand.setStyle(TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ALIGN", (1, 0), (1, 0), "CENTER"),
                ("LEFTPADDING", (0, 0), (-1, -1), 2),
                ("RIGHTPADDING", (0, 0), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]))
            story.append(brand)
        except Exception:
            story.append(Paragraph(escape(business.name), title_style))
    else:
        story.append(Paragraph(escape(business.name if business else hotel.name), title_style))

    address_parts = []
    if business:
        if business.address:
            address_parts.append(business.address.replace("\n", ", "))
        locality = ", ".join(part for part in [business.city, business.state, business.country] if part)
        if locality:
            address_parts.append(locality)
    elif hotel.location:
        address_parts.append(hotel.location)
    if address_parts:
        story.append(Paragraph(escape(" · ".join(address_parts)), sub_style))
    story.append(Spacer(1, 3 * mm))
    story.append(Paragraph("DAILY POLICE GUEST REGISTER", title_style))
    story.append(Paragraph(
        f"Report date: {generated_at.strftime('%d %b %Y')} &nbsp;&nbsp; "
        f"Generated: {generated_at.strftime('%d %b %Y, %H:%M')} &nbsp;&nbsp; "
        f"Total guests: {stays.count()}",
        sub_style,
    ))
    story.append(Spacer(1, 5 * mm))

    headers = ["S/N", "Guest full name", "Nationality", "ID / Passport number",
               "Phone number", "Room", "Check-in date", "Expected departure"]
    table_data = [[Paragraph(escape(value), head_style) for value in headers]]
    missing_identity_count = 0
    for index, folio in enumerate(stays, 1):
        guest = folio.guest
        if not guest or not guest.id_number:
            missing_identity_count += 1
        values = [
            str(index),
            guest.full_name if guest else "Guest record missing",
            (guest.nationality or "Not recorded") if guest else "Not recorded",
            (guest.id_number or "Not recorded") if guest else "Not recorded",
            (guest.phone or "Not recorded") if guest else "Not recorded",
            folio.room.room_number if folio.room else "Not assigned",
            timezone.localtime(folio.check_in_at).strftime("%d %b %Y") if folio.check_in_at else "—",
            timezone.localtime(folio.check_out_at).strftime("%d %b %Y") if folio.check_out_at else "Not set",
        ]
        table_data.append([Paragraph(escape(value), cell_style) for value in values[:2]] +
                          [Paragraph(escape(value), cell_style) for value in values[2:]])
    col_widths = [9*mm, 47*mm, 27*mm, 42*mm, 31*mm, 19*mm, 34*mm, 36*mm]
    table = Table(table_data, colWidths=col_widths, repeatRows=1, hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#24364b")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#d7e0ea")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(table)
    if missing_identity_count:
        story.append(Spacer(1, 3 * mm))
        story.append(Paragraph(
            f"Attention: {missing_identity_count} active stay(s) have no recorded identity number.",
            styles["Italic"],
        ))
    story.append(Spacer(1, 18 * mm))
    signatures = Table(
        [["____________________________________", "____________________________________"],
         ["Prepared by / Front Desk Officer", "Received by / Police Officer"]],
        colWidths=[130 * mm, 130 * mm],
    )
    signatures.setStyle(TableStyle([
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("FONTSIZE", (0, 1), (-1, 1), 8),
        ("TEXTCOLOR", (0, 1), (-1, 1), colors.HexColor("#475569")),
    ]))
    story.append(signatures)
    story.append(Spacer(1, 4 * mm))
    story.append(Paragraph(
        "Confidential guest information. Handle and submit only through the hotel's authorised reporting process.",
        sub_style,
    ))

    doc.build(story)
    pdf = buffer.getvalue()
    buffer.close()
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = 'inline; filename="daily-police-guest-register.pdf"'
    return response


@role_required("FRONTDESK")
def room_board(request):

    hotel = request.user.department.hotel

    rooms = (
        Room.objects
        .filter(hotel=hotel)
        .select_related("category")
        .order_by("category__name", "room_number")
    )

    # Use the active hotel-local date; UTC .date() can still be yesterday after local midnight.
    today = timezone.localdate()
    tomorrow = today + timedelta(days=1)

    expected_departures_today = set(
        Folio.objects.filter(
            hotel=hotel,
            folio_type="ROOM",
            is_closed=False,
            check_out_at__date=today,
        ).values_list("room_id", flat=True)
    )

    # Legacy one-room reservations and new room allocations are listed
    # separately so partially checked-in multi-room bookings keep showing
    # their remaining rooms even when the master reservation is CHECKED_IN.
    arrivals_today_qs = (
        Reservation.objects.filter(
            hotel=hotel,
            check_in_date=today,
            status="RESERVED",
        )
        .exclude(room_allocations__isnull=False)
        .select_related("guest", "room_category", "room")
        .order_by("check_in_date", "guest__last_name", "guest__first_name")
    )
    allocation_arrivals_today = (
        ReservationRoomAllocation.objects.filter(
            reservation__hotel=hotel,
            check_in_date=today,
            status="RESERVED",
        )
        .select_related("reservation", "guest", "room", "reservation__room_category")
        .order_by("reservation_id", "allocation_number")
    )
    reservations_today = set(
        arrivals_today_qs.values_list("room_id", flat=True)
    )
    reservations_today.update(
        allocation_arrivals_today.exclude(room__isnull=True).values_list("room_id", flat=True)
    )

    arrivals_tomorrow = set(
        Reservation.objects.filter(
            hotel=hotel,
            check_in_date=tomorrow,
            status="RESERVED",
        ).exclude(room_allocations__isnull=False).values_list("room_id", flat=True)
    )
    arrivals_tomorrow.update(
        ReservationRoomAllocation.objects.filter(
            reservation__hotel=hotel,
            check_in_date=tomorrow,
            status="RESERVED",
        ).exclude(room__isnull=True).values_list("room_id", flat=True)
    )

    # Today's expected departures, including the current folio balance.
    departures_today_qs = (
        Folio.objects.filter(
            hotel=hotel,
            folio_type="ROOM",
            is_closed=False,
            check_out_at__date=today,
        )
        .select_related("guest", "room", "reservation")
        .order_by("check_out_at", "room__room_number")
    )

    # Active folios
    active_folios = Folio.objects.filter(
        hotel=hotel,
        folio_type="ROOM",
        is_closed=False,
    ).select_related("guest", "room")

    folio_map = {f.room_id: f for f in active_folios}

    # Maintenance rooms
    maintenance_rooms = set(
        MaintenanceTicket.objects.exclude(
            status="RESOLVED"
        ).values_list("room_id", flat=True)
    )

    total_rooms = rooms.count()
    # Occupied-dirty rooms still contain checked-in guests and count toward occupancy.
    occupied_rooms = rooms.filter(
        status__in=["OCCUPIED", "OCCUPIED_DIRTY"]
    ).count()
    stats = {
        "total": total_rooms,
        "available": rooms.filter(status="AVAILABLE").count(),
        "occupied": occupied_rooms,
        "dirty": rooms.filter(
            status__in=["VACANT_DIRTY", "OCCUPIED_DIRTY"]
        ).count(),
        "arrivals": arrivals_today_qs.count() + allocation_arrivals_today.count(),
        "departures": departures_today_qs.count(),
        "occupancy_percent": round((occupied_rooms / total_rooms) * 100) if total_rooms else 0,
    }

    categories = {}

    for room in rooms:
        categories.setdefault(room.category, []).append(room)

    return render(
        request,
        "frontdesk/room_board.html",
        {
            "categories": categories,
            "stats": stats,
            "arrivals_today": arrivals_today_qs,
            "allocation_arrivals_today": allocation_arrivals_today,
            "departures_today": departures_today_qs,
            "folio_map": folio_map,
            "reservations_today": reservations_today,
            "arrivals_tomorrow": arrivals_tomorrow,
            "maintenance_rooms": maintenance_rooms,
            "expected_departures_today": expected_departures_today,
            "today": today
        }
    )


@role_required("FRONTDESK", "ADMIN")
def mark_room_occupied_dirty(request, room_id):
    """Send an occupied room to Housekeeping for stayover cleaning."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])

    hotel = getattr(
        getattr(request.user, "department", None),
        "hotel",
        None,
    ) or getattr(request.user, "hotel", None)

    if hotel is None:
        messages.error(request, "Your account is not linked to a hotel.")
        return redirect("frontdesk_room_board")

    room = get_object_or_404(
        Room.objects.select_related("hotel"),
        pk=room_id,
        hotel=hotel,
    )

    if room.status == "OCCUPIED_DIRTY":
        messages.info(request, f"Room {room.room_number} is already marked for cleaning.")
        return redirect("frontdesk_active_stay", room.id)

    if room.status != "OCCUPIED":
        messages.error(
            request,
            "Only an occupied room can be marked as occupied-dirty.",
        )
        return redirect("frontdesk_active_stay", room.id)

    has_active_stay = Folio.objects.filter(
        hotel=hotel,
        room=room,
        folio_type="ROOM",
        is_closed=False,
    ).exists()

    if not has_active_stay:
        messages.error(
            request,
            "This room has no active guest folio. Please refresh the room board.",
        )
        return redirect("frontdesk_active_stay", room.id)

    room.status = "OCCUPIED_DIRTY"
    room.save(update_fields=["status"])

    messages.success(
        request,
        f"Room {room.room_number} marked as occupied-dirty and is now available for Housekeeping assignment.",
    )
    return redirect("frontdesk_active_stay", room.id)


@role_required("FRONTDESK")
def check_in(request, room_id):
    from accounts.services.access import get_accessible_hotels

    room = get_object_or_404(
        Room.objects.select_related("hotel", "category"),
        id=room_id,
        hotel__in=get_accessible_hotels(request.user),
    )

    if request.method == "POST":
        data = {
            "first_name": request.POST.get("first_name", "").strip(),
            "last_name": request.POST.get("last_name", "").strip(),
            "phone": request.POST.get("phone", "").strip(),
            "email": request.POST.get("email", "").strip(),
            "nationality": request.POST.get("nationality", "").strip(),
            "id_number": request.POST.get("id_number", "").strip(),
            "id_document": request.FILES.get("id_document"),
            "expected_checkout": request.POST.get("expected_checkout", "").strip(),
            "room_discount_percent": request.POST.get("room_discount_percent", "0"),
            "room_discount_reason": request.POST.get("room_discount_reason", "").strip(),
            "negotiated_nightly_rate": request.POST.get("negotiated_nightly_rate", "").strip(),
            "negotiated_rate_reason": request.POST.get("negotiated_rate_reason", "").strip(),
        }
        selected_guest_id = request.POST.get("guest_id", "").strip()
        selected_guest = None

        try:
            if not room.category.nightly_rate:
                raise ValidationError("No active rate for this room category. Please ask a manager to configure the rate before check-in.")
            if selected_guest_id:
                selected_guest = Guest.objects.filter(
                    pk=selected_guest_id,
                    hotel=room.hotel,
                ).first()
                if selected_guest is None:
                    raise ValidationError("The selected guest could not be found in this hotel.")
            elif not data["first_name"] or not data["last_name"]:
                raise ValidationError(
                    "Select an existing guest or enter the first and last name of a new guest."
                )

            folio = check_in_guest(
                room=room,
                user=request.user,
                guest=selected_guest,
                data=data,
            )

            messages.success(
                request,
                f"{folio.guest.full_name} checked into Room {room.room_number}.",
            )
            return redirect("frontdesk_active_stay", room.id)

        except (ValidationError, ValueError) as exc:
            messages.error(request, str(exc))
        except Exception as exc:
            messages.error(request, str(exc))

        return render(
            request,
            "frontdesk/check_in.html",
            {
                "room": room,
                "nightly_rate": room.category.nightly_rate,
                "selected_guest_id": selected_guest_id,
                "selected_guest": selected_guest,
                "form_data": data,
            },
        )

    if room.status != "AVAILABLE":
        messages.error(request, "This room is no longer available for check-in.")
        return redirect("frontdesk_room_board")

    return render(
        request,
        "frontdesk/check_in.html",
        {
            "room": room,
            "nightly_rate": room.category.nightly_rate,
        },
    )

@role_required("FRONTDESK", "DIRECTOR", "ADMIN")
def active_stay(request, room_id):
    from accounts.services.access import get_accessible_hotels
    room = get_object_or_404(
        Room.objects.filter(hotel__in=get_accessible_hotels(request.user)),
        id=room_id,
    )

    folio = (
        Folio.objects
        .filter(
            folio_type="ROOM",
            room=room,
            hotel=room.hotel,
            is_closed=False,
        )
        .select_related("guest", "room", "room__category")
        .prefetch_related("charges__department", "payments", "room_history__room")
        .first()
    )

    if not folio:
        messages.error(request, "No active stay for this room.")
        return redirect('/frontdesk/')

    guest = folio.guest

    room_history = (
        folio.room_history
        .select_related(
            "room",
            "assigned_by",
        )
        .order_by("assigned_at")
    )

    if not guest:
        messages.warning(
            request,
            "This stay has no guest record. Please update guest details."
        )

    # ================= TIMELINE =================
    timeline = []

    # 🟢 Check-in event
    timeline.append({
        "time": folio.created_at,
        "type": "checkin",
        "label": "Check-in",
        "description": (f"{guest.first_name} {guest.last_name} checked in" if guest else "Guest details have not been recorded"),
        "amount": None,
    })

    # 🍽 Charges
    for charge in folio.charges.select_related("department"):
        timeline.append({
            "time": charge.created_at,
            "type": "charge",
            "label": charge.department.name if charge.department else "Other",
            "description": (
                f"Company billed — {charge.description}"
                if charge.billing_party == "COMPANY"
                else f"Occupant billed — {charge.description}"
            ),
            "amount": charge.amount,
        })

    # 💳 Payments
    for payment in folio.payments.all():
        timeline.append({
            "time": payment.collected_at,
            "type": "payment",
            "label": payment.method,
            "description": "Payment received",
            "amount": -payment.amount,
        })

    # Approved write-offs remain visible in the stay activity audit trail.
    for waiver in folio.balance_waivers.select_related("waived_by"):
        timeline.append({
            "time": waiver.waived_at,
            "type": "waiver",
            "label": "Balance waiver",
            "description": f"₦{waiver.amount:,.2f} waived by {waiver.waived_by.get_full_name() or waiver.waived_by.username}: {waiver.reason}",
            "amount": -waiver.amount,
        })

    # 🚪 Checkout (if closed)
    if folio.is_closed:
        timeline.append({
            "time": folio.updated_at if hasattr(folio, "updated_at") else folio.created_at,
            "type": "checkout",
            "label": "Checkout",
            "description": "Guest checked out",
            "amount": None,
        })

    # 🔽 Newest → Oldest
    timeline.sort(key=lambda x: x["time"], reverse=True)

    # ================= CHARGES BY DEPARTMENT =================
    charges_by_department = {}

    for charge in folio.charges.select_related("department").order_by("created_at"):
        department_name = (
            charge.department.name
            if charge.department
            else "Other"
        )

        if department_name not in charges_by_department:
            charges_by_department[department_name] = {
                "charges": [],
                "total": 0,
            }

        charges_by_department[department_name]["charges"].append(charge)
        charges_by_department[department_name]["total"] += charge.amount

    from frontdesk.workflows.checkout import can_authorise_outstanding_checkout

    context = {
        "room": room,
        "folio": folio,
        "guest": guest,
        "timeline": timeline,
        "room_history": room_history,
        "payments": folio.payments.all(),
        "charges_by_department": charges_by_department,
        "can_force_checkout": can_authorise_outstanding_checkout(request.user),
        "can_waive_balance": request.user.role in ["DIRECTOR", "ADMIN"],
    }

    return render(
        request,
        "frontdesk/active_stay.html",
        context
    )


@role_required("FRONTDESK", "ADMIN")
def extend_stay(request, room_id):

    from frontdesk.workflows.extend_stay import (
        extend_guest_stay,
        get_active_folio,
    )

    room = get_object_or_404(
        Room,
        id=room_id,
        hotel=request.user.department.hotel,
    )

    try:
        folio = get_active_folio(room)
    except ValidationError as e:
        messages.error(request, str(e))
        return redirect("/frontdesk/")

    if request.method == "POST":

        try:

            extend_guest_stay(
                room=room,
                new_checkout=request.POST.get("new_checkout"),
                charged_by=request.user,

            )

        except ValidationError as e:

            messages.error(request, str(e))
            return redirect(request.path)

        messages.success(
            request,
            "Stay extended successfully.",
        )

        return redirect(
            "frontdesk_active_stay",
            room.id,
        )

    return render(
        request,
        "frontdesk/extend_stay.html",
        {
            "room": room,
            "folio": folio,
        },
    )
@role_required("FRONTDESK", "ADMIN")
def change_room(request, room_id):

    from frontdesk.workflows.change_room import (
        change_guest_room,
        get_active_folio,
    )

    room = get_object_or_404(
        Room,
        id=room_id,
        hotel=request.user.department.hotel,
    )

    try:
        folio = get_active_folio(room)

    except ValidationError as e:

        messages.error(
            request,
            str(e),
        )

        return redirect("/frontdesk/")

    active_room_ids = Folio.objects.filter(
        hotel=room.hotel,
        folio_type="ROOM",
        is_closed=False,
    ).values_list(
        "room_id",
        flat=True,
    )

    available_rooms = (
        Room.objects
        .filter(
            hotel=room.hotel,
            status="AVAILABLE",
        )
        .exclude(
            id=room.id,
        )
        .exclude(
            id__in=active_room_ids,
        )
    )

    if request.method == "POST":

        try:

            old_room, new_room = change_guest_room(
                room=room,
                new_room_id=request.POST.get("new_room"),
                user=request.user,
            )

        except ValidationError as e:

            messages.error(
                request,
                str(e),
            )

            return redirect(request.path)

        except Exception as e:

            messages.error(
                request,
                str(e),
            )

            return redirect(request.path)

        messages.success(
            request,
            f"Guest moved from Room "
            f"{old_room.room_number} "
            f"to Room "
            f"{new_room.room_number}",
        )

        return redirect(
            "frontdesk_active_stay",
            new_room.id,
        )

    return render(
        request,
        "frontdesk/change_room.html",
        {
            "room": room,
            "folio": folio,
            "available_rooms": available_rooms,
        },
    )

def take_payment(request, room_id):

    from decimal import Decimal, InvalidOperation
    from accounting.models import BankAccount

    from frontdesk.workflows.payment import (
        take_payment as process_payment,
    )

    room = get_object_or_404(
        Room,
        id=room_id,
        hotel=request.user.department.hotel,
    )

    folio = Folio.get_active_room_folio(room)
    guest_deposit = GuestDeposit.objects.filter(
        guest=folio.guest, hotel=room.hotel
    ).first() if folio and folio.guest_id else None

    if request.method == "POST":

        try:
            amount = Decimal(
                request.POST.get("amount", "0")
            )

            method = request.POST.get(
                "method",
                "",
            ).strip().upper()

            reference = request.POST.get(
                "reference",
                "",
            ).strip()

            note = request.POST.get(
                "note",
                "",
            ).strip()

            bank_account = None

            if method in ("POS", "TRANSFER"):

                bank_account_id = request.POST.get(
                    "bank_account",
                    "",
                ).strip()

                bank_account = get_object_or_404(
                    BankAccount.objects.select_related("account"),
                    id=bank_account_id,
                    hotel=request.user.department.hotel,
                    is_active=True,
                )

            process_payment(
                room=room,
                user=request.user,
                amount=amount,
                method=method,
                reference=reference,
                note=note,
                bank_account=bank_account,
            )

        except (
            ValidationError,
            InvalidOperation,
            ValueError,
        ) as e:

            messages.error(
                request,
                str(e),
            )

            return redirect(request.path)

        except Exception as e:

            messages.error(
                request,
                str(e),
            )

            return redirect(request.path)

        messages.success(
            request,
            "Payment recorded successfully.",
        )

        return redirect(
            "frontdesk_active_stay",
            room.id,
        )


    bank_accounts = (
        BankAccount.objects
        .select_related("account")
        .filter(
            hotel=request.user.department.hotel,
            is_active=True,
        )
        .order_by(
            "-is_default",
            "bank_name",
        )
    )

    return render(
        request,
        "frontdesk/payment.html",
        {
            "room": room,
            "folio": folio,
            "balance": folio.balance,
            "bank_accounts": bank_accounts,
            "guest_deposit": guest_deposit,
            "cancel_url": reverse("frontdesk_active_stay", args=[room.id]),
        },
    )


@role_required("FRONTDESK", "ADMIN")
@transaction.atomic
def take_folio_payment(request, folio_id):
    """Receive a payment against a guest's selected folio from Guest Profile."""
    from decimal import Decimal, InvalidOperation
    from accounting.models import BankAccount
    from frontdesk.workflows.payment import take_payment_for_folio

    hotel = request.user.department.hotel
    folio = get_object_or_404(
        Folio.objects.select_for_update().select_related("guest", "room", "hotel"),
        pk=folio_id,
        hotel=hotel,
    )

    guest_profile_url = (
        reverse("frontdesk_guest_profile", args=[folio.guest_id])
        if folio.guest_id else reverse("frontdesk_room_board")
    )

    if folio.is_closed:
        messages.error(request, "This folio is closed and cannot receive payments.")
        return redirect(guest_profile_url)

    if request.method == "POST":
        try:
            amount = Decimal(request.POST.get("amount", "0"))
            method = request.POST.get("method", "").strip().upper()
            reference = request.POST.get("reference", "").strip()
            note = request.POST.get("note", "").strip()
            bank_account = None

            if method in ("POS", "TRANSFER"):
                bank_account = get_object_or_404(
                    BankAccount.objects.select_related("account"),
                    id=request.POST.get("bank_account", "").strip(),
                    hotel=hotel,
                    is_active=True,
                )

            take_payment_for_folio(
                folio=folio,
                user=request.user,
                amount=amount,
                method=method,
                reference=reference,
                note=note,
                bank_account=bank_account,
            )
        except (ValidationError, InvalidOperation, ValueError) as exc:
            messages.error(request, str(exc))
            return redirect(request.path)
        except Exception as exc:
            messages.error(request, str(exc))
            return redirect(request.path)

        messages.success(request, "Payment recorded successfully.")
        return redirect(guest_profile_url)

    bank_accounts = (
        BankAccount.objects.select_related("account")
        .filter(hotel=hotel, is_active=True)
        .order_by("-is_default", "bank_name")
    )
    guest_deposit = (
        GuestDeposit.objects.filter(guest=folio.guest, hotel=hotel).first()
        if folio.guest_id else None
    )

    return render(
        request,
        "frontdesk/payment.html",
        {
            "room": folio.room,
            "folio": folio,
            "balance": folio.balance,
            "bank_accounts": bank_accounts,
            "guest_deposit": guest_deposit,
            "cancel_url": guest_profile_url,
        },
    )


@role_required("DIRECTOR", "ADMIN")
def waive_folio_balance_view(request, folio_id):
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])

    from accounts.services.access import get_accessible_hotels
    from billing.services.folio_waiver import waive_folio_balance

    folio = get_object_or_404(
        Folio.objects.filter(hotel__in=get_accessible_hotels(request.user)),
        pk=folio_id,
    )
    try:
        waiver = waive_folio_balance(
            folio_id=folio.pk,
            amount=request.POST.get("amount", ""),
            reason=request.POST.get("reason", ""),
            user=request.user,
        )
    except (ValidationError, ValueError) as exc:
        messages.error(request, str(exc))
    except Exception as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            f"Balance waiver of ₦{waiver.amount:,.2f} recorded successfully.",
        )

    if folio.room_id and not folio.is_closed:
        return redirect("frontdesk_active_stay", folio.room_id)
    return redirect("frontdesk_invoice", folio.pk)


@role_required("FRONTDESK", "DIRECTOR", "ADMIN")
def checkout(request, room_id):
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])

    from accounts.services.access import get_accessible_hotels
    from frontdesk.workflows.checkout import checkout_guest

    room = get_object_or_404(
        Room.objects.filter(hotel__in=get_accessible_hotels(request.user)),
        id=room_id,
    )
    reason = request.POST.get("reason", "").strip()

    try:
        folio = checkout_guest(room=room, user=request.user, reason=reason)

    except ValidationError as e:

        messages.error(
            request,
            str(e),
        )

        return redirect(
            "frontdesk_active_stay",
            room.id,
        )

    except Exception as e:

        messages.error(
            request,
            str(e),
        )

        return redirect(
            "frontdesk_active_stay",
            room.id,
        )

    messages.success(
        request,
        f"Room {room.room_number} checked out successfully.",
    )

    return redirect("frontdesk_invoice", folio.pk)

@role_required("MANAGER", "ADMIN", "DIRECTOR", "FRONTDESK")
@transaction.atomic
def night_audit(request):

    from frontdesk.workflows.night_audit import (
        run_night_audit,
    )

    hotel = request.user.department.hotel

    if request.method == "POST":

        try:

            result = run_night_audit(
                hotel=hotel,
                user=request.user,
            )

        except ValidationError as e:

            messages.error(
                request,
                str(e),
            )

            return redirect(
                "frontdesk_room_board",
            )

        except Exception as e:

            messages.error(
                request,
                str(e),
            )

            return redirect(
                "frontdesk_room_board",
            )

        room_result = result["room_charges"]

        messages.success(
            request,
            (
                "Night Audit complete. "
                f"{room_result['charged']} room charges applied. "
                f"{room_result['failed']} failed."
            ),
        )

        return redirect(
            "frontdesk_room_board",
        )

    return render(
        request,
        "frontdesk/night_audit.html",
    )

@role_required("FRONTDESK", "ADMIN")
def reservation_list(request):

    hotel = request.user.department.hotel
    reservations = (
        Reservation.objects
        .filter(hotel=hotel)
        .select_related("guest", "room_category", "reservation_deposit", "room")
    )

    search = request.GET.get("q", "").strip()
    status = request.GET.get("status", "").strip()
    date_from = request.GET.get("from", "").strip()
    date_to = request.GET.get("to", "").strip()

    if search:
        search_filter = (
            Q(guest__first_name__icontains=search)
            | Q(guest__last_name__icontains=search)
            | Q(guest__phone__icontains=search)
            | Q(guest__email__icontains=search)
        )
        if search.isdigit():
            search_filter |= Q(id=int(search))
        reservations = reservations.filter(search_filter)

    valid_statuses = {choice[0] for choice in Reservation._meta.get_field("status").choices}
    if status in valid_statuses:
        reservations = reservations.filter(status=status)

    if date_from:
        try:
            reservations = reservations.filter(check_in_date__gte=datetime.strptime(date_from, "%Y-%m-%d").date())
        except ValueError:
            date_from = ""

    if date_to:
        try:
            reservations = reservations.filter(check_in_date__lte=datetime.strptime(date_to, "%Y-%m-%d").date())
        except ValueError:
            date_to = ""

    reservations = reservations.order_by("-check_in_date", "-created_at")

    return render(
        request,
        "frontdesk/reservations.html",
        {
            "reservations": reservations,
            "search": search,
            "selected_status": status,
            "date_from": date_from,
            "date_to": date_to,
            "status_choices": Reservation._meta.get_field("status").choices,
        },
    )


@role_required("FRONTDESK", "ADMIN")
def reservation_detail(request, reservation_id):
    from accounts.services.access import get_accessible_hotels

    reservation = get_object_or_404(
        Reservation.objects.select_related(
            "guest",
            "room_category",
            "reservation_deposit",
            "room",
        ).prefetch_related(
            "complimentary_room_nights__requested_by",
            "complimentary_room_nights__approved_by",
            "complimentary_room_nights__allocation__room",
            "room_allocations__guest",
            "room_allocations__room",
            "room_allocations__folio",
            "reschedule_history__changed_by",
        ),
        id=reservation_id,
        hotel__in=get_accessible_hotels(request.user),
    )

    # Legacy ordinary reservations are backfilled by migration 0044. This
    # also safely initializes any newly-created ordinary booking if needed.
    if not hasattr(reservation, "group_allocation"):
        from frontdesk.workflows.reservation_allocations import ensure_ordinary_allocations
        ensure_ordinary_allocations(reservation)
        reservation._prefetched_objects_cache.pop("room_allocations", None)

    guests = Guest.objects.filter(hotel=reservation.hotel).order_by("first_name", "last_name")
    rooms = Room.objects.filter(
        hotel=reservation.hotel,
        category=reservation.room_category,
    ).order_by("room_number")

    return render(
        request,
        "frontdesk/reservation_detail.html",
        {
            "reservation": reservation,
            "allocation_guests": guests,
            "allocation_rooms": rooms,
        },
    )


@role_required("FRONTDESK", "ADMIN")
def create_reservation(request):

    from frontdesk.workflows.reservation import (
        create_reservation as create_reservation_workflow,
    )

    hotel = request.user.department.hotel

    categories = (
        RoomCategory.objects
        .filter(rooms__hotel=hotel)
        .distinct()
        .order_by("name")
    )

    if request.method == "POST":

        try:

            create_reservation_workflow(
                hotel=hotel,
                user=request.user,
                guest_id=request.POST.get("guest"),
                category_id=request.POST.get("category"),
                number_of_rooms=request.POST.get("number_of_rooms", 1),
                check_in=request.POST.get("check_in"),
                check_out=request.POST.get("check_out"),
                discount_percent=request.POST.get("room_discount_percent", "0"),
                discount_reason=request.POST.get("room_discount_reason", ""),
                negotiated_rate=request.POST.get("negotiated_nightly_rate") or None,
                negotiated_rate_reason=request.POST.get("negotiated_rate_reason", ""),
            )

        except ValidationError as e:

            messages.error(
                request,
                str(e),
            )

            return redirect(request.path)

        except Exception as e:

            messages.error(
                request,
                str(e),
            )

            return redirect(request.path)

        messages.success(
            request,
            "Reservation created.",
        )

        return redirect(
            "frontdesk_reservations",
        )
    

    selected_guest_id = request.GET.get("guest", "").strip()
    guests = (
        Guest.objects
        .filter(hotel=hotel)
        .order_by("-created_at")[:50]
    )

    return render(
        request,
        "frontdesk/create_reservation.html",
        {
            "guests": guests,
            "categories": categories,
            "selected_guest_id": selected_guest_id,

        },
    )

@role_required("FRONTDESK", "ADMIN")
def reservation_checkin(request, reservation_id):

    if request.method != "POST":
        messages.error(request, "Check-in must be confirmed using the Check-in button.")
        return redirect("frontdesk_reservation_detail", reservation_id=reservation_id)

    from frontdesk.workflows.reservation_checkin import (
        check_in_reservation,
    )

    reservation = get_object_or_404(
        Reservation,
        id=reservation_id,
        hotel=request.user.department.hotel,
    )

    try:

        room, folio = check_in_reservation(
            reservation=reservation,
            user=request.user,
        )

    except ValidationError as e:

        messages.error(
            request,
            str(e),
        )

        return redirect(
            "frontdesk_reservations",
        )

    except Exception as e:

        messages.error(
            request,
            str(e),
        )

        return redirect(
            "frontdesk_reservations",
        )

    messages.success(
        request,
        "Guest checked in.",
    )

    return redirect(
        "frontdesk_active_stay",
        room.id,
    )

@role_required("FRONTDESK", "ADMIN")
def reservation_allocation_update(request, reservation_id, allocation_id):
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])

    reservation = get_object_or_404(
        Reservation,
        pk=reservation_id,
        hotel=request.user.department.hotel,
    )
    from frontdesk.workflows.reservation_allocations import update_room_allocation
    try:
        update_room_allocation(
            allocation_id=allocation_id,
            hotel=reservation.hotel,
            guest_id=request.POST.get("guest_id"),
            room_id=request.POST.get("room_id"),
        )
        messages.success(request, "Room allocation updated.")
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    return redirect("frontdesk_reservation_detail", reservation_id=reservation_id)


@role_required("FRONTDESK", "ADMIN")
def reservation_allocation_checkin(request, reservation_id, allocation_id):
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])

    reservation = get_object_or_404(
        Reservation,
        pk=reservation_id,
        hotel=request.user.department.hotel,
    )
    from frontdesk.workflows.reservation_allocations import check_in_room_allocation
    try:
        allocation, room, folio = check_in_room_allocation(
            allocation_id=allocation_id,
            hotel=reservation.hotel,
            user=request.user,
        )
        messages.success(
            request,
            f"{allocation.guest.full_name} checked into Room {room.room_number}.",
        )
        return redirect("frontdesk_active_stay", room_id=room.id)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect("frontdesk_reservation_detail", reservation_id=reservation_id)


@role_required("FRONTDESK", "ADMIN")
def reservation_allocation_no_show(request, reservation_id, allocation_id):
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])

    reservation = get_object_or_404(
        Reservation,
        pk=reservation_id,
        hotel=request.user.department.hotel,
    )
    from frontdesk.workflows.reservation_allocations import mark_room_allocation_no_show
    try:
        allocation = mark_room_allocation_no_show(
            allocation_id=allocation_id,
            hotel=reservation.hotel,
        )
        messages.success(
            request,
            f"Room allocation {allocation.allocation_number} marked No-Show. "
            "The room has been released; the reservation guarantee was not changed.",
        )
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    return redirect("frontdesk_reservation_detail", reservation_id=reservation_id)


@role_required("FRONTDESK", "ADMIN")
def reservation_allocation_restore_no_show(request, reservation_id, allocation_id):
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])

    reservation = get_object_or_404(
        Reservation,
        pk=reservation_id,
        hotel=request.user.department.hotel,
    )
    from frontdesk.workflows.reservation_allocations import restore_room_allocation_from_no_show
    try:
        allocation = restore_room_allocation_from_no_show(
            allocation_id=allocation_id,
            hotel=reservation.hotel,
        )
        messages.success(
            request,
            f"Room allocation {allocation.allocation_number} restored to Reserved. "
            "The reservation guarantee and guest deposit were not changed.",
        )
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    return redirect("frontdesk_reservation_detail", reservation_id=reservation_id)


@role_required("FRONTDESK", "ADMIN")
def reservation_cancel(request, reservation_id):

    from billing.services.reservation_deposit import (
        cancel_reservation,
    )

    if request.method != "POST":
        messages.error(
            request,
            "Reservation cancellation must be submitted as a POST request.",
        )
        return redirect(
            "frontdesk_reservations",
        )

    reservation = get_object_or_404(
        Reservation,
        id=reservation_id,
        hotel=request.user.department.hotel,
    )

    try:

        result = cancel_reservation(
            reservation=reservation,
            user=request.user,
        )

    except ValidationError as e:

        messages.error(
            request,
            str(e),
        )

        return redirect(
            "frontdesk_reservations",
        )

    except Exception as e:

        messages.error(
            request,
            str(e),
        )

        return redirect(
            "frontdesk_reservations",
        )

    forfeited_amount = result.get(
        "forfeited_amount",
        Decimal("0.00"),
    )

    released_amount = result.get(
        "released_amount",
        Decimal("0.00"),
    )

    if result.get("forfeiture_review_required"):
        messages.warning(
            request,
            f"Reservation #{reservation.id} cancelled and its room released. "
            "The guarantee remains protected pending management review.",
        )

    elif forfeited_amount > 0:

        messages.success(
            request,
            f"Reservation #{reservation.id} cancelled. "
            f"₦{forfeited_amount:,.2f} was forfeited.",
        )

    elif released_amount > 0:

        messages.success(
            request,
            f"Reservation #{reservation.id} cancelled. "
            f"₦{released_amount:,.2f} guarantee was released.",
        )

    else:

        messages.success(
            request,
            f"Reservation #{reservation.id} cancelled.",
        )

    return redirect(
        "frontdesk_reservations",
    )


@role_required("FRONTDESK", "ADMIN")
def reservation_calendar(request):
    hotel = request.user.department.hotel

    start = request.GET.get("start")
    category_id = request.GET.get("category")
    room_number = request.GET.get("room")

    if start:
        try:
            start_date = datetime.strptime(start[:10], "%Y-%m-%d").date()
        except (TypeError, ValueError):
            start_date = timezone.now().date()
    else:
        start_date = timezone.now().date()

    days = [start_date + timedelta(days=i) for i in range(14)]
    prev_week = start_date - timedelta(days=7)
    next_week = start_date + timedelta(days=7)

    categories = (
        RoomCategory.objects
        .filter(rooms__hotel=hotel)
        .distinct()
        .order_by("name")
    )

    # Ignore stale or cross-hotel category filters rather than applying
    # an arbitrary category ID to the room and reservation queries.
    selected_category_id = None
    if category_id:
        try:
            if categories.filter(pk=category_id).exists():
                selected_category_id = category_id
        except (TypeError, ValueError):
            selected_category_id = None

    rooms = Room.objects.filter(hotel=hotel).select_related("category")
    if selected_category_id:
        rooms = rooms.filter(category_id=selected_category_id)
    if room_number:
        rooms = rooms.filter(room_number__icontains=room_number)
    rooms = list(rooms.order_by("room_number"))

    # Load reservations overlapping the visible window. Checked-in stays
    # remain visible even if their original deposit guarantee is no longer
    # relevant after arrival.
    reservations = list(
        Reservation.objects.filter(
            hotel=hotel,
            check_in_date__lt=days[-1] + timedelta(days=1),
            check_out_date__gt=start_date,
        ).filter(
            Q(status="CHECKED_IN")
            | Q(status="RESERVED", reservation_deposit__status="GUARANTEED")
        )
        .select_related("guest", "room_category", "reservation_deposit", "room")
        .order_by("check_in_date", "id")
        .distinct()
    )

    reservation_by_room_day = {}

    def index_booking(room_id, first_date, last_date, reservation=None, label="RES", guest=None):
        if not room_id or not first_date or not last_date:
            return
        first_day = max(start_date, first_date)
        last_day = min(days[-1], last_date - timedelta(days=1))
        current_day = first_day
        while current_day <= last_day:
            reservation_by_room_day.setdefault(
                (room_id, current_day),
                {
                    "reservation": reservation,
                    "booking_label": label,
                    "booking_guest": guest or (reservation.guest if reservation else None),
                },
            )
            current_day += timedelta(days=1)

    # Ordinary reservations: per-room allocations are authoritative where
    # present; legacy single-room reservations retain their parent assignment.
    for reservation in reservations:
        allocations = list(
            reservation.room_allocations.exclude(
                status__in=["CANCELLED", "NO_SHOW", "CHECKED_OUT"]
            ).select_related("room", "guest")
        )
        if allocations:
            for allocation in allocations:
                if allocation.room_id:
                    index_booking(
                        allocation.room_id,
                        allocation.check_in_date,
                        allocation.check_out_date,
                        reservation=reservation,
                        guest=allocation.guest,
                    )
        elif reservation.room_id:
            index_booking(
                reservation.room_id,
                reservation.check_in_date,
                reservation.check_out_date,
                reservation=reservation,
            )

    # Corporate occupants are tracked independently from personal deposits.
    group_allocations = GroupReservationRoom.objects.filter(
        group_reservation__hotel=hotel,
        status__in=["RESERVED", "CHECKED_IN"],
        check_in_date__lt=days[-1] + timedelta(days=1),
        check_out_date__gt=start_date,
    ).select_related("room", "guest", "reservation")
    for allocation in group_allocations:
        if allocation.room_id:
            index_booking(
                allocation.room_id,
                allocation.check_in_date,
                allocation.check_out_date,
                reservation=allocation.reservation,
                label="GROUP",
                guest=allocation.guest,
            )

    # Open room folios are the operational source for walk-in/in-house stays.
    active_folios = Folio.objects.filter(
        hotel=hotel,
        folio_type="ROOM",
        is_closed=False,
        check_in_at__date__lt=days[-1] + timedelta(days=1),
    ).filter(
        Q(check_out_at__isnull=True)
        | Q(check_out_at__date__gt=start_date)
    ).select_related("room", "guest", "reservation")
    for folio in active_folios:
        if folio.room_id:
            folio_start = timezone.localdate(folio.check_in_at)
            folio_end = (
                timezone.localdate(folio.check_out_at)
                if folio.check_out_at else days[-1] + timedelta(days=1)
            )
            index_booking(
                folio.room_id,
                folio_start,
                folio_end,
                reservation=folio.reservation,
                label="IN HOUSE",
                guest=folio.guest,
            )

    # Availability is category/day based. Calculate it once for each
    # distinct category and date, not once for every physical room cell.
    available_room_ids_by_category_day = {}
    calendar = []

    for room in rooms:
        row = {"room": room, "days": []}

        for day in days:
            cache_key = (room.category_id, day)
            if cache_key not in available_room_ids_by_category_day:
                available_room_ids_by_category_day[cache_key] = set(
                    get_available_rooms(
                        hotel=hotel,
                        category=room.category,
                        check_in=day,
                        check_out=day + timedelta(days=1),
                    ).values_list("id", flat=True)
                )

            booking = reservation_by_room_day.get((room.id, day), {})
            reservation = booking.get("reservation")
            is_available = (
                room.id in available_room_ids_by_category_day[cache_key]
                and not booking
            )
            row["days"].append({
                "date": day,
                "reservation": reservation,
                "booking_label": booking.get("booking_label"),
                "booking_guest": booking.get("booking_guest"),
                "room_id": room.id,
                "is_available": is_available,
            })

        calendar.append(row)

    category_reservations = [
        reservation for reservation in reservations
        if reservation.room_id is None
        and not reservation.room_allocations.exists()
        and (
            not selected_category_id
            or str(reservation.room_category_id) == str(selected_category_id)
        )
    ]

    context = {
        "calendar": calendar,
        "days": days,
        "start_date": start_date,
        "today": timezone.localdate(),
        "prev_week": prev_week,
        "next_week": next_week,
        "categories": categories,
        "category_reservations": category_reservations,
        "filters": {
            "start": start,
            "category": selected_category_id or "",
            "room": room_number or "",
        },
    }

    return render(request, "frontdesk/reservation_calendar.html", context)

def calendar_create_reservation(request):
    from frontdesk.workflows.reservation import create_reservation

    hotel = request.user.department.hotel

    room_id = request.GET.get("room")
    check_in = request.GET.get("date")

    room = get_object_or_404(
        Room,
        id=room_id,
        hotel=hotel,
    )

    guests = Guest.objects.filter(hotel=hotel)[:50]

    form_data = {
        "selected_guest": request.POST.get("guest", ""),
        "check_out": request.POST.get("check_out", ""),
    }

    if request.method == "POST":
        try:
            create_reservation(
                hotel=hotel,
                user=request.user,
                guest_id=request.POST.get("guest"),
                room=room,
                check_in=check_in,
                check_out=request.POST.get("check_out"),
                discount_percent=request.POST.get("room_discount_percent", "0"),
                discount_reason=request.POST.get("room_discount_reason", ""),
                negotiated_rate=request.POST.get("negotiated_nightly_rate") or None,
                negotiated_rate_reason=request.POST.get("negotiated_rate_reason", ""),
            )
        except ValidationError as e:
            messages.error(request, " ".join(e.messages))
            return render(
                request,
                "frontdesk/calendar_reservation.html",
                {
                    "room": room,
                    "check_in": check_in,
                    "guests": guests,
                    **form_data,
                },
                status=400,
            )

        messages.success(request, "Reservation created.")
        return redirect("frontdesk_reservation_calendar")

    return render(
        request,
        "frontdesk/calendar_reservation.html",
        {
            "room": room,
            "check_in": check_in,
            "guests": guests,
            **form_data,
        },
    )


@role_required("FRONTDESK", "ADMIN")
def arrivals_departures_today(request):

    hotel = request.user.department.hotel
    today = timezone.localdate()

    # Keep the legacy Reservation queryset for existing screens and callers.
    # New ordinary multi-room bookings are shown separately, one row per
    # still-reserved room allocation (including siblings after partial check-in).
    arrivals = (
        Reservation.objects
        .filter(hotel=hotel, check_in_date=today, status="RESERVED")
        .exclude(room_allocations__isnull=False)
        .select_related("guest", "room_category", "room")
    )
    allocation_arrivals = (
        ReservationRoomAllocation.objects
        .filter(
            reservation__hotel=hotel,
            check_in_date=today,
            status="RESERVED",
        )
        .select_related(
            "reservation",
            "reservation__guest",
            "reservation__room_category",
            "guest",
            "room",
        )
        .order_by("reservation_id", "allocation_number")
    )
    arrival_count = arrivals.count() + allocation_arrivals.count()

    departures = Folio.objects.filter(
        hotel=hotel,
        folio_type="ROOM",
        check_out_at__date=today,
        is_closed=False,
    ).select_related("guest", "room")

    in_house = Folio.objects.filter(
        hotel=hotel,
        folio_type="ROOM",
        is_closed=False,
    ).select_related("guest", "room")

    return render(
        request,
        "frontdesk/today_board.html",
        {
            "arrivals": arrivals,
            "allocation_arrivals": allocation_arrivals,
            "arrival_count": arrival_count,
            "departures": departures,
            "in_house": in_house
        }
    )


@role_required("FRONTDESK", "ADMIN")
def request_complimentary_room_nights(request, reservation_id, allocation_id=None):
    from datetime import datetime
    from billing.services.complimentary_rooms import request_complimentary_nights

    if request.method != "POST":
        return redirect("frontdesk_reservation_detail", reservation_id=reservation_id)

    from accounts.services.access import get_accessible_hotels
    reservation = get_object_or_404(
        Reservation,
        pk=reservation_id,
        hotel__in=get_accessible_hotels(request.user),
    )
    try:
        start_date = datetime.strptime(request.POST.get("start_date", ""), "%Y-%m-%d").date()
        end_date = datetime.strptime(request.POST.get("end_date", ""), "%Y-%m-%d").date()
        allocation = None
        if allocation_id is not None:
            from billing.models import ReservationRoomAllocation
            allocation = get_object_or_404(
                ReservationRoomAllocation,
                pk=allocation_id,
                reservation=reservation,
            )
        created = request_complimentary_nights(
            reservation=reservation,
            allocation=allocation,
            start_date=start_date,
            end_date=end_date,
            reason=request.POST.get("reason", ""),
            user=request.user,
        )
        messages.success(request, f"Submitted {len(created)} complimentary room-night request(s) for approval.")
    except (ValueError, ValidationError) as exc:
        messages.error(request, str(exc) or "Enter valid dates.")
    return redirect("frontdesk_reservation_detail", reservation_id=reservation_id)


@role_required("MANAGER", "GENERAL_MANAGER", "DIRECTOR", "ADMIN")
def complimentary_room_night_queue(request):
    from billing.models import ComplimentaryRoomNight

    from accounts.services.access import get_accessible_hotels
    accessible_hotels = get_accessible_hotels(request.user)
    requests_qs = ComplimentaryRoomNight.objects.select_related(
        "reservation", "reservation__guest", "reservation__hotel",
        "requested_by", "folio", "folio__room", "allocation", "allocation__room",
    ).filter(status="PENDING").order_by("requested_at")
    requests_qs = requests_qs.filter(reservation__hotel__in=accessible_hotels)
    return render(
        request,
        "frontdesk/complimentary_room_night_queue.html",
        {"complimentary_requests": requests_qs},
    )


@role_required("MANAGER", "GENERAL_MANAGER", "DIRECTOR", "ADMIN")
def bulk_decide_complimentary_room_nights(request):
    """Approve or reject a selected batch of pending room-night waivers atomically."""
    from billing.models import ComplimentaryRoomNight
    from billing.services.complimentary_rooms import decide_complimentary_night
    from accounts.services.access import get_accessible_hotels

    if request.method != "POST":
        return redirect("frontdesk_complimentary_room_night_queue")

    decision = request.POST.get("decision", "").strip().lower()
    waiver_ids = list(dict.fromkeys(request.POST.getlist("waiver_ids")))
    rejection_reason = request.POST.get("rejection_reason", "").strip()

    if decision not in ("approve", "reject") or not waiver_ids:
        messages.error(request, "Select at least one pending room-night request and choose an action.")
        return redirect("frontdesk_complimentary_room_night_queue")
    if decision == "reject" and not rejection_reason:
        messages.error(request, "A rejection reason is required for the selected requests.")
        return redirect("frontdesk_complimentary_room_night_queue")

    accessible_hotels = get_accessible_hotels(request.user)
    waivers = list(
        ComplimentaryRoomNight.objects.select_related("reservation", "folio")
        .filter(
            pk__in=waiver_ids,
            status="PENDING",
            reservation__hotel__in=accessible_hotels,
        )
        .order_by("id")
    )
    if len(waivers) != len(waiver_ids):
        messages.error(request, "One or more selected requests are no longer pending or are outside your hotel access. No changes were made.")
        return redirect("frontdesk_complimentary_room_night_queue")

    try:
        with transaction.atomic():
            for waiver in waivers:
                decide_complimentary_night(
                    waiver=waiver,
                    user=request.user,
                    approve=(decision == "approve"),
                    rejection_reason=rejection_reason,
                )
    except ValidationError as exc:
        messages.error(request, f"No requests were changed. {exc}")
        return redirect("frontdesk_complimentary_room_night_queue")

    action_label = "approved" if decision == "approve" else "rejected"
    messages.success(request, f"{len(waivers)} complimentary room-night request(s) {action_label}.")
    return redirect("frontdesk_complimentary_room_night_queue")


@role_required("MANAGER", "GENERAL_MANAGER", "DIRECTOR", "ADMIN")
def decide_complimentary_room_night(request, waiver_id, decision):
    from billing.models import ComplimentaryRoomNight
    from billing.services.complimentary_rooms import decide_complimentary_night

    if request.method != "POST" or decision not in ("approve", "reject"):
        messages.error(request, "Invalid complimentary-night decision.")
        return redirect("frontdesk_complimentary_room_night_queue")

    waiver = get_object_or_404(
        ComplimentaryRoomNight.objects.select_related("reservation"),
        pk=waiver_id,
    )
    from accounts.services.access import user_can_access_hotel
    if not user_can_access_hotel(request.user, waiver.reservation.hotel):
        messages.error(request, "You do not have access to this hotel's request.")
        return redirect("frontdesk_complimentary_room_night_queue")

    try:
        decide_complimentary_night(
            waiver=waiver,
            user=request.user,
            approve=(decision == "approve"),
            rejection_reason=request.POST.get("rejection_reason", ""),
        )
        messages.success(request, "Complimentary room-night request " + ("approved." if decision == "approve" else "rejected."))
    except ValidationError as exc:
        messages.error(request, str(exc))
    return redirect("frontdesk_complimentary_room_night_queue")



@role_required("MANAGER", "GENERAL_MANAGER", "DIRECTOR", "ADMIN", "CHIEF_ACCOUNTANT")
def complimentary_register(request):
    """Read-only management register for complimentary room nights and food."""
    from billing.models import ComplimentaryRoomNight
    from restaurant.models import ComplimentaryBreakfastRedemption
    from accounts.services.access import get_accessible_hotels
    from django.utils.dateparse import parse_date

    hotels = get_accessible_hotels(request.user)
    hotel_id = request.GET.get("hotel", "").strip()
    date_from_raw = request.GET.get("date_from", "").strip()
    date_to_raw = request.GET.get("date_to", "").strip()
    register_type = request.GET.get("type", "all").strip().lower()
    status = request.GET.get("status", "").strip().upper()

    if register_type not in ("all", "rooms", "food"):
        register_type = "all"

    date_from = parse_date(date_from_raw) if date_from_raw else None
    date_to = parse_date(date_to_raw) if date_to_raw else None
    if date_from_raw and not date_from:
        date_from_raw = ""
    if date_to_raw and not date_to:
        date_to_raw = ""

    selected_hotel = None
    if hotel_id:
        selected_hotel = hotels.filter(pk=hotel_id).first()

    room_records = ComplimentaryRoomNight.objects.select_related(
        "reservation", "reservation__guest", "reservation__hotel",
        "reservation__room", "folio", "folio__room",
        "requested_by", "approved_by", "allocation", "allocation__room",
    ).filter(reservation__hotel__in=hotels)
    food_records = ComplimentaryBreakfastRedemption.objects.select_related(
        "folio", "folio__guest", "folio__hotel", "room",
        "source_charge", "order", "redeemed_by",
    ).prefetch_related("order__items__menu_item").filter(folio__hotel__in=hotels)

    if selected_hotel:
        room_records = room_records.filter(reservation__hotel=selected_hotel)
        food_records = food_records.filter(folio__hotel=selected_hotel)
    if date_from:
        room_records = room_records.filter(room_night_date__gte=date_from)
        food_records = food_records.filter(breakfast_date__gte=date_from)
    if date_to:
        room_records = room_records.filter(room_night_date__lte=date_to)
        food_records = food_records.filter(breakfast_date__lte=date_to)
    if status and status in ("PENDING", "APPROVED", "REJECTED", "CONSUMED"):
        room_records = room_records.filter(status=status)

    room_records = room_records.order_by("-room_night_date", "-requested_at")
    food_records = food_records.order_by("-breakfast_date", "-redeemed_at")

    if register_type == "rooms":
        food_records = food_records.none()
    elif register_type == "food":
        room_records = room_records.none()

    room_value = sum(
        (record.waived_amount or Decimal("0.00"))
        for record in room_records
        if record.status in ("APPROVED", "CONSUMED")
    )
    food_rows = []
    food_cost = Decimal("0.00")
    for redemption in food_records:
        redemption_cost = sum(
            ((item.cost_at_sale or Decimal("0.00")) * item.quantity)
            for item in redemption.order.items.all()
        )
        food_cost += redemption_cost
        food_rows.append({"redemption": redemption, "food_cost": redemption_cost})


    return render(request, "frontdesk/complimentary_register.html", {
        "hotels": hotels,
        "selected_hotel": selected_hotel,
        "room_records": room_records,
        "food_records": food_records,
        "food_rows": food_rows,
        "room_status_choices": ComplimentaryRoomNight.STATUS_CHOICES,
        "pending_room_count": ComplimentaryRoomNight.objects.filter(status="PENDING", reservation__hotel__in=hotels).count(),
        "room_value": room_value,
        "food_cost": food_cost,
        "room_count": room_records.count(),
        "food_count": len(food_rows),
        "register_type": register_type,
        "status_filter": status,
        "date_from": date_from_raw,
        "date_to": date_to_raw,
    })



@role_required("MANAGER", "GENERAL_MANAGER", "DIRECTOR", "ADMIN")
@transaction.atomic
def individual_room_rate_exceptions(request):
    """Management review queue for individual room-rate concessions only."""
    from accounts.services.access import get_accessible_hotels
    from billing.models import IndividualRoomRateException
    from django.utils import timezone

    hotels = get_accessible_hotels(request.user)
    records = IndividualRoomRateException.objects.filter(
        hotel__in=hotels,
    ).select_related(
        "hotel", "guest", "room", "reservation", "folio",
        "applied_by", "reviewed_by",
    )

    status = request.GET.get("status", "PENDING").strip().upper()
    if status in dict(IndividualRoomRateException.STATUS_CHOICES):
        records = records.filter(status=status)
    else:
        status = "ALL"
    search = request.GET.get("q", "").strip()
    if search:
        records = records.filter(
            Q(guest__first_name__icontains=search)
            | Q(guest__last_name__icontains=search)
            | Q(room__room_number__icontains=search)
            | Q(reason__icontains=search)
            | Q(applied_by__username__icontains=search)
        )

    if request.method == "POST":
        exception_id = request.POST.get("exception_id")
        record = get_object_or_404(
            IndividualRoomRateException.objects.select_for_update(),
            pk=exception_id,
            hotel__in=hotels,
        )
        decision = request.POST.get("decision", "").strip().upper()
        notes = request.POST.get("review_notes", "").strip()
        if decision not in {"REVIEWED", "REFERRED", "CLOSED"}:
            messages.error(request, "Select a valid review outcome.")
        elif not notes:
            messages.error(request, "Management review notes are required.")
        else:
            record.status = decision
            record.review_notes = notes
            record.reviewed_by = request.user
            record.reviewed_at = timezone.now()
            record.save(update_fields=[
                "status", "review_notes", "reviewed_by", "reviewed_at",
            ])
            messages.success(request, "Room-rate exception review saved.")
        return redirect("frontdesk_individual_rate_exceptions")

    summary = {
        "pending": IndividualRoomRateException.objects.filter(
            hotel__in=hotels, status="PENDING"
        ).count(),
        "reviewed": IndividualRoomRateException.objects.filter(
            hotel__in=hotels, status="REVIEWED"
        ).count(),
        "referred": IndividualRoomRateException.objects.filter(
            hotel__in=hotels, status="REFERRED"
        ).count(),
        "closed": IndividualRoomRateException.objects.filter(
            hotel__in=hotels, status="CLOSED"
        ).count(),
    }
    return render(request, "frontdesk/individual_rate_exceptions.html", {
        "records": records.order_by("-created_at"),
        "summary": summary,
        "selected_status": status,
        "search": search,
        "status_choices": IndividualRoomRateException.STATUS_CHOICES,
    })

@role_required("FRONTDESK", "MANAGER", "ADMIN")
@require_POST
@transaction.atomic
def reservation_reschedule(request, reservation_id):
    """Reschedule all reserved rooms under an ordinary reservation."""
    from accounts.services.access import get_accessible_hotels
    from frontdesk.workflows.reschedule import reschedule_ordinary_reservation

    reservation = get_object_or_404(
        Reservation,
        pk=reservation_id,
        hotel__in=get_accessible_hotels(request.user),
    )
    try:
        updated, audit = reschedule_ordinary_reservation(
            reservation_id=reservation.pk,
            hotel=reservation.hotel,
            user=request.user,
            check_in=request.POST.get("check_in_date"),
            check_out=request.POST.get("check_out_date"),
            reason=request.POST.get("reason", ""),
        )
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        messages.success(
            request,
            f"Reservation #{updated.pk} rescheduled to "
            f"{audit.new_check_in_date:%d %b %Y} – {audit.new_check_out_date:%d %b %Y}.",
        )
    return redirect("frontdesk_reservation_detail", reservation_id=reservation_id)



@role_required("MANAGER", "GENERAL_MANAGER", "DIRECTOR", "ADMIN")
@transaction.atomic
def reservation_guarantee_review_queue(request):
    """Management-only queue for guarantees retained after late cancellation."""
    from accounts.services.access import get_accessible_hotels
    from billing.models import ReservationGuaranteeReview
    from billing.services.reservation_deposit import decide_reservation_guarantee_review

    hotels = get_accessible_hotels(request.user)
    if request.method == "POST":
        review = get_object_or_404(
            ReservationGuaranteeReview.objects.select_for_update().select_related(
                "reservation_deposit__reservation"
            ),
            pk=request.POST.get("review_id"),
            reservation_deposit__reservation__hotel__in=hotels,
        )
        try:
            decide_reservation_guarantee_review(
                review=review,
                user=request.user,
                decision=request.POST.get("decision", "").strip().upper(),
                reason=request.POST.get("reason", "").strip(),
            )
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            messages.success(request, "Reservation guarantee decision recorded.")
        return redirect("frontdesk_reservation_guarantee_reviews")

    reviews = (
        ReservationGuaranteeReview.objects
        .filter(
            status="PENDING",
            reservation_deposit__reservation__hotel__in=hotels,
            reservation_deposit__reservation__status="CANCELLED",
        )
        .select_related(
            "reservation_deposit__reservation",
            "reservation_deposit__reservation__guest",
            "reservation_deposit__reservation__hotel",
            "reservation_deposit__guest_deposit",
            "requested_by",
        )
        .order_by("requested_at")
    )
    return render(
        request,
        "frontdesk/reservation_guarantee_review_queue.html",
        {"reviews": reviews},
    )

@role_required("MANAGER", "GENERAL_MANAGER", "DIRECTOR", "ADMIN")
@transaction.atomic
def reservation_guarantee_forfeiture_register(request):
    """Management register of forfeitures with auditable one-time reversal."""
    from accounts.services.access import get_accessible_hotels
    from billing.models import GuestDepositTransaction
    from billing.services.reservation_deposit import reverse_reservation_guarantee_forfeiture

    hotels = get_accessible_hotels(request.user)
    if request.method == "POST":
        original = get_object_or_404(
            GuestDepositTransaction.objects.select_for_update().select_related(
                "deposit__guest", "deposit__hotel", "reservation"
            ),
            pk=request.POST.get("transaction_id"),
            transaction_type="FORFEITED",
            deposit__hotel__in=hotels,
        )
        try:
            reversal = reverse_reservation_guarantee_forfeiture(
                original_transaction=original,
                user=request.user,
                reason=request.POST.get("reason", "").strip(),
            )
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            messages.success(request, f"Forfeiture reversal of ₦{reversal.amount:,.2f} posted to the guest deposit.")
        return redirect("frontdesk_reservation_guarantee_forfeiture_register")

    transactions = (
        GuestDepositTransaction.objects
        .filter(transaction_type="FORFEITED", deposit__hotel__in=hotels)
        .select_related("deposit__guest", "deposit__hotel", "reservation", "created_by")
        .order_by("-created_at", "-id")
    )
    forfeitures = []
    for original in transactions:
        reservation = original.reservation
        if reservation is None:
            prefix, suffix = "RESERVATION-", "-FORFEIT"
            reference = original.reference or ""
            if reference.startswith(prefix) and reference.endswith(suffix):
                reservation_id = reference[len(prefix):-len(suffix)]
                if reservation_id.isdigit():
                    reservation = Reservation.objects.filter(
                        pk=int(reservation_id),
                        hotel_id=original.deposit.hotel_id,
                        guest_id=original.deposit.guest_id,
                    ).first()
        reversal = GuestDepositTransaction.objects.filter(reverses=original).first()
        forfeitures.append({"transaction": original, "reservation": reservation, "reversal": reversal})

    return render(
        request,
        "frontdesk/reservation_guarantee_forfeiture_register.html",
        {"forfeitures": forfeitures},
    )

