from decimal import Decimal, InvalidOperation
from django.shortcuts import render, redirect
from django.contrib import messages
from django.core.exceptions import ValidationError
from accounts.decorators import role_required
from .models import MenuItem, POSOrder, POSOrderItem, RestaurantTable, RestaurantSpoilageRecord, ComplimentaryBreakfastRedemption
from django.views.decorators.http import require_POST
from django.http import JsonResponse
from inventory.models import Stock, Product, stock_out
from django.shortcuts import get_object_or_404
from rooms.models import Room
from billing.models import Folio, Payment, Charge
from datetime import date, timedelta
from inventory.models import Department
from accounts.models import User
from django.db import models, transaction
from kitchen.models import KitchenTicketItem,KitchenTicket
from restaurant.models import Shift
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone
from django.db.models import OuterRef, Subquery, Sum, DecimalField, Value,Q
from django.db.models.functions import Coalesce
from core.models import CashHandover
from core.services.cash.handover import create_handover, cancel_handover
from accounting.models import BankAccount
from accounts.services.access import get_accessible_hotels





from billing.services.folio_factory import (
    get_active_room_folio_or_fail,
    get_or_create_walkin_folio,
)


from django.contrib.auth.decorators import user_passes_test

def is_manager(user):
    return user.role in ["MANAGER", "ADMIN"]



def _pos_order_payment_summary(order):
    """Return one allocation-based settlement summary for POS order screens."""
    from billing.services.charge_allocations import charge_outstanding

    charge = Charge.objects.filter(
        folio=order.folio,
        reference=f"POS-{order.pk}",
        department=order.department,
    ).first()
    if charge:
        outstanding = max(charge_outstanding(charge), Decimal("0.00"))
        paid = max(Decimal(order.total_amount) - outstanding, Decimal("0.00"))
    elif order.status == "PAID":
        outstanding = Decimal("0.00")
        paid = Decimal(order.total_amount)
    elif order.status == "CHARGED":
        outstanding = Decimal(order.total_amount)
        paid = Decimal("0.00")
    else:
        outstanding = Decimal("0.00")
        paid = Decimal(order.total_amount) if order.status == "PAID" else Decimal("0.00")

    if order.status == "CANCELLED":
        display_status = "CANCELLED"
    elif order.status == "OPEN":
        display_status = "OPEN"
    elif outstanding <= 0:
        display_status = "PAID"
    elif paid > 0:
        display_status = "PARTIALLY PAID"
    else:
        display_status = "CHARGED"

    return {
        "charge": charge,
        "paid_amount": paid,
        "outstanding_amount": outstanding,
        "display_status": display_status,
    }


@role_required("RESTAURANT", "ADMIN")
def pos_order_list(request):
    user = request.user
    orders = POSOrder.objects.select_related(
        "created_by", "department", "department__hotel", "folio", "shift"
    )

    # Enforce hotel/department boundaries before applying user-supplied filters.
    if user.role == "RESTAURANT":
        if not user.department_id:
            raise PermissionDenied("Restaurant staff must be assigned to a department.")
        orders = orders.filter(department_id=user.department_id)
        staff_list = User.objects.filter(
            role="RESTAURANT", department_id=user.department_id, is_active=True
        )
    else:
        accessible_hotels = get_accessible_hotels(user)
        orders = orders.filter(department__hotel__in=accessible_hotels)
        staff_list = User.objects.filter(
            role="RESTAURANT", department__hotel__in=accessible_hotels, is_active=True
        )

    selected_date = request.GET.get("date", "").strip()
    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()
    staff_id = request.GET.get("staff", "").strip()
    order_number = request.GET.get("order", "").strip()
    status = request.GET.get("status", "").strip()

    if selected_date:
        try:
            orders = orders.filter(created_at__date=date.fromisoformat(selected_date))
        except ValueError:
            selected_date = ""

    if date_from:
        try:
            orders = orders.filter(created_at__date__gte=date.fromisoformat(date_from))
        except ValueError:
            date_from = ""

    if date_to:
        try:
            orders = orders.filter(created_at__date__lte=date.fromisoformat(date_to))
        except ValueError:
            date_to = ""

    if staff_id and staff_id.isdigit():
        orders = orders.filter(created_by_id=int(staff_id))
    else:
        staff_id = ""

    if order_number:
        if order_number.isdigit():
            orders = orders.filter(id=int(order_number))
        else:
            order_number = ""

    valid_statuses = {choice[0] for choice in POSOrder.STATUS_CHOICES}
    if status in valid_statuses:
        orders = orders.filter(status=status)
    else:
        status = ""

    orders = list(orders.order_by("-created_at", "-id"))
    for order in orders:
        summary = _pos_order_payment_summary(order)
        order.payment_paid_amount = summary["paid_amount"]
        order.payment_outstanding_amount = summary["outstanding_amount"]
        order.payment_display_status = summary["display_status"]

    return render(
        request,
        "restaurant/order_list.html",
        {
            "orders": orders,
            "selected_date": selected_date,
            "date_from": date_from,
            "date_to": date_to,
            "staff_list": staff_list.order_by("username"),
            "selected_staff": staff_id,
            "order_number": order_number,
            "selected_status": status,
            "status_choices": POSOrder.STATUS_CHOICES,
            "result_count": len(orders),
        },
    )

def get_cart(session):
    if "pos_cart" not in session:
        session["pos_cart"] = {
            "items": {},
            "charge_type": "WALKIN",
            "room_id": None
        }
    return session["pos_cart"]


@role_required("RESTAURANT")
def ready_food_alerts(request):
    department = request.user.department
    if not department or department.department_type != "RESTAURANT":
        raise PermissionDenied("Restaurant department access is required.")
    tickets = KitchenTicket.objects.filter(status="READY", order__department__hotel_id=department.hotel_id, items__menu_item__product__product_type="FOOD").select_related("order", "order__table", "room").prefetch_related("items__menu_item__product").distinct().order_by("created_at")
    payload = []
    for ticket in tickets:
        payload.append({"id": ticket.id, "order_id": ticket.order_id, "location": (f"Table {ticket.order.table.name}" if ticket.order.table_id else f"Room {ticket.room.room_number}" if ticket.room_id else "Walk-in"), "items": [{"name": item.menu_item.name, "quantity": item.quantity} for item in ticket.items.all() if item.menu_item.product.product_type == "FOOD"]})
    return JsonResponse({"tickets": payload})


@role_required("RESTAURANT", "KITCHEN")
def ready_food_ticket_print(request, ticket_id):
    """Printable 80mm kitchen collection slip, scoped to the user's hotel."""
    department = request.user.department
    allowed_department = (
        department.department_type in ("RESTAURANT", "KITCHEN")
        if department else False
    )
    if not department or not allowed_department:
        raise PermissionDenied("Restaurant or Kitchen department access is required.")
    ticket = get_object_or_404(
        KitchenTicket.objects.select_related(
            "order", "order__department__hotel", "order__table", "room", "accepted_by"
        ).prefetch_related("items__menu_item__product").filter(
            pk=ticket_id,
            status="READY",
            order__department__hotel_id=department.hotel_id,
            items__menu_item__product__product_type="FOOD",
        ).distinct()
    )
    food_items = [
        item for item in ticket.items.all()
        if item.menu_item.product.product_type == "FOOD"
    ]
    location = (
        f"Table {ticket.order.table.name}" if ticket.order.table_id
        else f"Room {ticket.room.room_number}" if ticket.room_id
        else "Walk-in"
    )
    return render(request, "restaurant/ready_food_ticket_print.html", {
        "ticket": ticket,
        "order": ticket.order,
        "hotel": ticket.order.department.hotel,
        "food_items": food_items,
        "location": location,
        "printed_by": request.user,
    })


def _food_sellable_availability(menu_item, kitchen):
    """Return combined guest-facing availability without exposing recipe details."""
    from kitchen.models import Recipe, MealCombination
    from kitchen.services.availability import calculate_recipe_makeable_portions
    from kitchen.services.meal_combinations import meal_combination_availability

    if kitchen is None:
        return {
            "precooked_quantity": 0, "fresh_quantity": 0,
            "combined_quantity": 0, "status": "UNAVAILABLE",
        }
    combination = MealCombination.objects.filter(product=menu_item.product).first()
    if combination:
        combination_availability = meal_combination_availability(
            product=menu_item.product, department=kitchen
        )
        available = combination_availability["available_quantity"]
        has_prepared = any(
            row["prepared_quantity"] > 0
            for row in combination_availability["components"]
        )
        has_fresh = any(
            row["fresh_quantity"] > 0
            for row in combination_availability["components"]
        )
        return {
            "precooked_quantity": available if has_prepared and not has_fresh else 0,
            "fresh_quantity": available if has_fresh else 0,
            "combined_quantity": available,
            "status": (
                "READY_FRESH" if has_prepared and has_fresh
                else "READY" if has_prepared
                else "FRESH" if has_fresh
                else "UNAVAILABLE"
            ),
            "is_combination": True,
        }

    stock = Stock.objects.filter(product=menu_item.product, department=kitchen).first()
    precooked = max(int(stock.quantity), 0) if stock else 0
    recipe = Recipe.objects.select_related("active_version").filter(
        product=menu_item.product, is_active=True
    ).first()
    fresh = 0
    if recipe:
        try:
            fresh = calculate_recipe_makeable_portions(
                recipe=recipe, department=kitchen
            )["max_portions"]
        except ValidationError:
            fresh = 0
    combined = precooked + fresh
    if precooked and fresh:
        status = "READY_FRESH"
    elif precooked:
        status = "READY"
    elif fresh:
        status = "FRESH"
    else:
        status = "UNAVAILABLE"
    return {
        "precooked_quantity": precooked,
        "fresh_quantity": fresh,
        "combined_quantity": combined,
        "status": status,
    }


@role_required("RESTAURANT")
def pos_v2(request):

    user = request.user
    restaurant = user.department

    # --------------------------------
    # Pending shift handover guard
    # --------------------------------
    pending_shift_handover = CashHandover.objects.filter(
        to_user=user,
        custody_type="SHIFT",
        status="PENDING",
    ).order_by("-created_at").first()

    if pending_shift_handover:
        messages.info(
            request,
            "You have a pending shift handover. Accept it before starting a new shift."
        )
        return redirect("cash_handover_list")

    # --------------------------------
    # Shift guard
    # --------------------------------
    shift = Shift.objects.filter(
        user=user,
        department=restaurant,
        status="OPEN",
    ).first()

    if not shift:
        messages.info(
            request,
            "You do not have an open shift. Please open a shift before using the POS."
        )
        return redirect("restaurant_shift_open")

    # The sender must not continue trading after submitting this shift for handover.
    if CashHandover.objects.filter(
        shift=shift,
        from_user=user,
        status="PENDING",
    ).exists():
        messages.info(
            request,
            "A cash handover is pending for this shift. Complete or cancel it before using the POS."
        )
        return redirect("restaurant_shift_detail", shift_id=shift.id)

    request.session["shift_id"] = shift.id

    # --------------------------------
    # Kitchen department
    # --------------------------------
    kitchen = Department.objects.filter(
        hotel=restaurant.hotel,
        department_type="KITCHEN",
        is_active=True
    ).first()

    # Kitchen is optional for service-only orders; food availability
    # will be zero when no active Kitchen department exists.

    # --------------------------------
    # FOOD MENU
    # --------------------------------
    food_items = (
        MenuItem.objects
        .filter(
            is_active=True,
            category="FOOD",
            product__product_type="FOOD",
            product__hotel_id=restaurant.hotel_id,
            product__usage_type="RESALE",
        )
        .select_related("product")
        .order_by("name")
    )

    # --------------------------------
    # SNACK MENU (already prepared and transferred to Restaurant)
    # --------------------------------
    snack_items = (
        MenuItem.objects
        .filter(
            is_active=True,
            category="FOOD",
            product__product_type="SNACK",
            product__hotel_id=restaurant.hotel_id,
            product__usage_type="RESALE",
        )
        .select_related("product")
        .order_by("name")
    )

    # --------------------------------
    # DRINK MENU
    # --------------------------------
    drink_items = (
        MenuItem.objects
        .filter(
            is_active=True,
            category="DRINK",
            product__hotel_id=restaurant.hotel_id,
            product__usage_type="RESALE",
        )
        .select_related("product")
        .order_by("name")
    )

    # --------------------------------
    # Restaurant stock
    # --------------------------------
    restaurant_stock_map = {
        stock.product_id: stock.quantity
        for stock in Stock.objects.filter(
            department=restaurant
        )
    }

    # --------------------------------
    # Kitchen stock
    # --------------------------------
    kitchen_stock_map = {
        stock.product_id: stock.quantity
        for stock in Stock.objects.filter(
            department=kitchen
        )
    }

    food_availability_map = {
        item.pk: _food_sellable_availability(item, kitchen)
        for item in food_items
    }

    # --------------------------------
    # Occupied rooms
    # --------------------------------
    occupied_rooms = (
        Room.objects
        .filter(
            hotel=restaurant.hotel,
            folio__folio_type="ROOM",
            folio__is_closed=False
        )
        .distinct()
    )

    # --------------------------------
    # Bank accounts
    # --------------------------------
    bank_accounts = (
        BankAccount.objects
        .filter(
            hotel=restaurant.hotel,
            is_active=True,
            account__is_active=True,
        )
        .select_related("account")
        .order_by(
            "bank_name",
            "account_name"
        )
    )

    # --------------------------------
    # Cart
    # --------------------------------
    cart = get_cart(request.session)

    total = sum(
        Decimal(item["price"]) * item["qty"]
        for item in cart["items"].values()
    )

    # --------------------------------
    # Render
    # --------------------------------
    return render(
        request,
        "restaurant/pos_v2.html",
        {
            "food_items": food_items,
            "snack_items": snack_items,
            "drink_items": drink_items,
            "service_items": MenuItem.objects.filter(
                is_active=True,
                category="SERVICE",
                product__product_type="SERVICE",
                product__usage_type="INTERNAL",
                product__is_active=True,
                product__hotel_id=restaurant.hotel_id,
                product__departments=restaurant,
            ).select_related("product").order_by("name").distinct(),

            "shift": shift,
            "cart": cart,
            "total": total,

            "restaurant_stock_map": restaurant_stock_map,
            "kitchen_stock_map": kitchen_stock_map,
            "food_availability_map": food_availability_map,

            "occupied_rooms": occupied_rooms,
            "bank_accounts": bank_accounts,
        }
    )

@role_required("RESTAURANT")
@require_POST
def cart_add(request, item_id):

    user = request.user
    restaurant = user.department

    # --------------------------------
    # Shift guard
    # --------------------------------
    shift_id = request.session.get("shift_id")

    if not shift_id:
        return JsonResponse({
            "success": False,
            "error": "No active shift."
        })

    shift = Shift.objects.filter(
        id=shift_id,
        user=user,
        department=restaurant,
        status="OPEN"
    ).first()

    if not shift:
        return JsonResponse({
            "success": False,
            "error": "Shift is closed."
        })

    # --------------------------------
    # Cart
    # --------------------------------
    cart = get_cart(request.session)

    if not restaurant or not restaurant.hotel_id:
        return JsonResponse({"success": False, "error": "Your account is not assigned to a hotel restaurant."}, status=403)

    menu_item = get_object_or_404(
        MenuItem.objects.select_related("product", "product__hotel"),
        id=item_id,
        is_active=True,
        product__hotel_id=restaurant.hotel_id,
    )

    is_service = (
        menu_item.product.product_type == "SERVICE"
        and menu_item.product.usage_type == "INTERNAL"
        and menu_item.product.departments.filter(pk=restaurant.pk).exists()
    )
    if is_service:
        available_qty = None
    elif menu_item.product.product_type == "FOOD":
        stock_department = Department.objects.filter(
            hotel=restaurant.hotel, department_type="KITCHEN", is_active=True
        ).first()
        available_qty = _food_sellable_availability(menu_item, stock_department)["combined_quantity"]
    else:
        stock_department = restaurant
        stock = Stock.objects.filter(
            product=menu_item.product, department=stock_department
        ).first()
        available_qty = stock.quantity if stock else 0

    item_id = str(item_id)
    current_qty = cart["items"].get(item_id, {}).get("qty", 0)

    if not is_service and available_qty <= 0:
        return JsonResponse({"success": False, "error": "Item not available"})

    response = {"success": True}

    if not is_service and current_qty + 1 > available_qty:
        response["warning"] = f"Low stock ({available_qty} left)"

    # Add to cart
    if item_id not in cart["items"]:
        cart["items"][item_id] = {
            "name": menu_item.name,
            "price": str(menu_item.price),
            "qty": 1,
        }
    else:
        cart["items"][item_id]["qty"] += 1

    request.session.modified = True

    return JsonResponse(response)


@role_required("RESTAURANT")
@require_POST
def cart_update(request, item_id):

    cart = get_cart(request.session)
    restaurant = request.user.department

    item_id = str(item_id)
    qty = int(request.POST.get("qty", 1))

    if item_id not in cart["items"]:
        return JsonResponse({"success": False})

    if not restaurant or not restaurant.hotel_id:
        return JsonResponse({"success": False, "error": "Your account is not assigned to a hotel restaurant."}, status=403)

    menu_item = get_object_or_404(
        MenuItem.objects.select_related("product", "product__hotel"),
        id=item_id,
        is_active=True,
        product__hotel_id=restaurant.hotel_id,
    )

    is_service = (
        menu_item.product.product_type == "SERVICE"
        and menu_item.product.usage_type == "INTERNAL"
        and menu_item.product.departments.filter(pk=restaurant.pk).exists()
    )
    if is_service:
        available_qty = None
    elif menu_item.product.product_type == "FOOD":
        stock_department = Department.objects.filter(
            hotel=restaurant.hotel, department_type="KITCHEN", is_active=True
        ).first()
        available_qty = _food_sellable_availability(menu_item, stock_department)["combined_quantity"]
    else:
        stock = Stock.objects.filter(
            product=menu_item.product, department=restaurant,
        ).first()
        available_qty = stock.quantity if stock else 0

    if qty <= 0:
        del cart["items"][item_id]

    elif not is_service and qty > available_qty:
        return JsonResponse({
            "success": False,
            "error": "Quantity exceeds available stock"
        })

    else:
        cart["items"][item_id]["qty"] = qty

    request.session.modified = True
    return JsonResponse({"success": True})


@role_required("RESTAURANT")
@require_POST
def cart_clear(request):
    request.session["pos_cart"] = {
        "items": {},
        "charge_type": "WALKIN",
        "room_id": None
    }
    return JsonResponse({"success": True})



from django.db import transaction
from decimal import Decimal
from core.services.operations.pos_flow import process_pos_order

@role_required("RESTAURANT")
@require_POST
@transaction.atomic
def pos_commit(request):

    cart = request.session.get("pos_cart")

    try:
        order = process_pos_order(
        user=request.user,
        cart=cart,
        settlement=request.POST.get("settlement"),
        payment_method=request.POST.get("payment_method"),
        room_id=request.POST.get("room"),
        bank_account_id=request.POST.get("bank_account"),
    )

        request.session.pop("pos_cart", None)

        messages.success(request, f"Order #{order.id} processed successfully.")
        return redirect("restaurant_order_detail", order_id=order.id)

    except Exception as e:
        messages.error(request, str(e))
        return redirect("/restaurant/pos-v2/")



@role_required("RESTAURANT", "ADMIN")
def pos_order_receipt(request, order_id):
    if request.user.role == "RESTAURANT":
        if not request.user.department_id:
            raise PermissionDenied("Restaurant staff must be assigned to a department.")
        order = get_object_or_404(
            POSOrder.objects.select_related(
                "department__hotel", "created_by", "folio__room", "folio__guest", "shift",
            ).prefetch_related("items__menu_item"),
            id=order_id,
            department=request.user.department,
        )
    else:
        order = get_object_or_404(
            POSOrder.objects.select_related(
                "department__hotel", "created_by", "folio__room", "folio__guest", "shift",
            ).prefetch_related("items__menu_item"),
            id=order_id,
            department__hotel__in=get_accessible_hotels(request.user),
        )

    hotel = order.department.hotel
    from core.models import BusinessProfile
    business_profile = BusinessProfile.objects.filter(hotel=hotel).first()
    organization = hotel.organization
    receipt_items = [
        {
            "name": item.menu_item.name,
            "quantity": item.quantity,
            "unit_price": item.price,
            "line_total": item.quantity * item.price,
        }
        for item in order.items.all()
    ]

    payment = Payment.objects.filter(
        reference=f"POS-{order.id}",
    ).order_by("-collected_at").first()
    if order.is_complimentary_breakfast:
        payment_label = "COMPLIMENTARY BREAKFAST"
    elif order.folio.folio_type == "ROOM":
        payment_label = "ROOM CHARGE"
    elif payment:
        payment_label = payment.get_method_display()
    else:
        payment_label = "NOT RECORDED"

    if order.status == "OPEN":
        payment_label = "UNSETTLED"
    elif order.status == "CANCELLED":
        payment_label = "CANCELLED"

    return render(request, "restaurant/receipt.html", {
        "order": order,
        "hotel": hotel,
        "organization": organization,
        "business_profile": business_profile,
        "receipt_items": receipt_items,
        "payment_label": payment_label,
        "generated_at": timezone.now(),
        "currency": business_profile.currency if business_profile else "₦",
    })



@role_required("RESTAURANT")
@require_POST
@transaction.atomic
def collect_room_order_payment(request, order_id):
    """Collect an outstanding room-charged POS order against its original charge."""
    user = request.user
    department = user.department
    if not department or department.department_type != "RESTAURANT":
        raise PermissionDenied("Restaurant department access is required.")

    order = get_object_or_404(
        POSOrder.objects.select_for_update().select_related("folio", "department__hotel"),
        pk=order_id, department=department, status__in=("CHARGED", "PAID"), folio__folio_type__in=("ROOM", "WALKIN"),
    )
    if order.is_refunded:
        messages.error(request, "A refunded order cannot receive payment.")
        return redirect("restaurant_order_detail", order_id=order.pk)

    shift = Shift.objects.select_for_update().filter(
        user=user, department=department, status="OPEN",
    ).first()
    if not shift:
        messages.error(request, "Open your Restaurant shift before collecting payment.")
        return redirect("restaurant_order_detail", order_id=order.pk)
    if CashHandover.objects.filter(shift=shift, from_user=user, status="PENDING").exists():
        messages.error(request, "A cash handover is pending for this shift.")
        return redirect("restaurant_order_detail", order_id=order.pk)

    charge = get_object_or_404(
        Charge.objects.select_for_update(),
        folio=order.folio, reference=f"POS-{order.pk}",
        department=department,
    )
    from billing.services.charge_allocations import charge_outstanding
    outstanding = charge_outstanding(charge)
    if outstanding <= 0:
        messages.info(request, "This order has already been fully settled.")
        return redirect("restaurant_order_detail", order_id=order.pk)

    try:
        amount = Decimal(request.POST.get("amount", "").strip())
    except (InvalidOperation, TypeError, ValueError):
        messages.error(request, "Enter a valid payment amount.")
        return redirect("restaurant_order_detail", order_id=order.pk)
    if not amount.is_finite() or amount <= 0 or amount > outstanding:
        messages.error(request, f"Payment must be greater than zero and no more than ₦{outstanding:,.2f}.")
        return redirect("restaurant_order_detail", order_id=order.pk)
    if amount != amount.quantize(Decimal("0.01")):
        messages.error(request, "Payment can have no more than two decimal places.")
        return redirect("restaurant_order_detail", order_id=order.pk)
    if order.folio.folio_type == "WALKIN" and amount != outstanding:
        messages.error(
            request,
            "Deferred walk-in orders must be settled in full. Partial collections are only available for room orders.",
        )
        return redirect("restaurant_order_detail", order_id=order.pk)

    method = request.POST.get("method", "").strip().upper()
    if method not in ("CASH", "POS", "TRANSFER"):
        messages.error(request, "Select a valid payment method.")
        return redirect("restaurant_order_detail", order_id=order.pk)
    # Generate a unique receipt reference for every collection. Staff should
    # not have to invent or manually type an identifier for POS/Transfer.
    import uuid
    reference = f"POS-COLLECTION-{order.pk}-{timezone.now():%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6].upper()}"

    account = None
    if method in ("POS", "TRANSFER"):
        bank = get_object_or_404(
            BankAccount.objects.select_related("account"),
            pk=request.POST.get("bank_account"),
            hotel=department.hotel, is_active=True, account__is_active=True,
        )
        account = bank.account

    payment = Payment.objects.create(
        folio=order.folio,
        account=account,
        allocation_tracking_enabled=True,
        applied_amount=amount,
        amount=amount,
        method=method,
        shift=shift,
        collected_by=user,
        reference=reference,
        note=f"Collection against charged Restaurant Order #{order.pk}",
    )
    from accounting.services.postings.payment import post_payment
    from billing.services.charge_allocations import allocate_payment_to_charge
    post_payment(payment)
    allocate_payment_to_charge(payment, charge)

    if charge_outstanding(charge) == 0:
        order.status = "PAID"
        order.save(update_fields=["status"])
    elif order.status != "CHARGED":
        order.status = "CHARGED"
        order.save(update_fields=["status"])
    messages.success(request, f"₦{amount:,.2f} collected against Restaurant Order #{order.pk}.")
    return redirect("restaurant_order_detail", order_id=order.pk)


@role_required("RESTAURANT")
@require_POST
@transaction.atomic
def cancel_waiting_order(request, order_id):
    """Cancel a Kitchen-waiting order using settlement-aware reversal rules."""
    user = request.user
    if not user.department_id or user.department.department_type != "RESTAURANT":
        raise PermissionDenied("You must be assigned to a Restaurant department.")

    order = get_object_or_404(
        POSOrder.objects.select_for_update().select_related(
            "department__hotel", "folio", "shift",
        ),
        pk=order_id,
        department=user.department,
    )
    ticket = get_object_or_404(
        KitchenTicket.objects.select_for_update(),
        order=order,
    )
    if ticket.status != "NEW" or ticket.started_at:
        messages.error(request, "This order can only be cancelled while it is still Waiting in Kitchen.")
        return redirect("restaurant_order_detail", order_id=order.pk)
    if order.status not in ("CHARGED", "PAID") or order.is_refunded:
        messages.error(request, "Only an active charged or paid order can be cancelled.")
        return redirect("restaurant_order_detail", order_id=order.pk)

    reason = request.POST.get("reason", "").strip()
    if not reason:
        messages.error(request, "Enter a reason for cancelling this order.")
        return redirect("restaurant_order_detail", order_id=order.pk)

    from billing.models import Payment, RefundRequest
    from billing.workflows.refunds import create_refund_request
    from restaurant.workflows.refund_order import refund_order

    existing_request = RefundRequest.objects.filter(
        source_type="POS_ORDER",
        pos_order=order,
        status__in=("PENDING", "APPROVED", "KITCHEN_CONFIRMATION", "COMPLETED"),
    ).first()
    if existing_request:
        messages.error(request, f"Refund request #{existing_request.pk} already exists for this order.")
        return redirect("restaurant_order_detail", order_id=order.pk)

    if order.status == "CHARGED" and order.folio.folio_type == "ROOM":
        from billing.services.charge_allocations import charge_outstanding
        room_charge = Charge.objects.filter(
            folio=order.folio,
            reference=f"POS-{order.pk}",
            department=order.department,
        ).first()
        is_fully_unpaid = (
            room_charge is not None
            and charge_outstanding(room_charge) == order.total_amount
        )
        if is_fully_unpaid:
            refund_order(
                order=order,
                user=user,
                reason=reason,
                kitchen_outcome="UNPREPARED_RESTOCK",
            )
            messages.success(request, f"Order #{order.pk} cancelled and its room charge reversed.")
            return redirect("restaurant_order_detail", order_id=order.pk)

    if order.status == "PAID":
        direct_receipts = list(
            Payment.objects.select_for_update().filter(
                folio=order.folio,
                reference=f"POS-{order.pk}",
                amount__gt=0,
            ).order_by("collected_at", "pk")
        )
        from billing.models import ChargePaymentAllocation
        order_charge = Charge.objects.filter(
            folio=order.folio,
            reference=f"POS-{order.pk}",
            department=order.department,
        ).first()
        order_allocations = (
            list(ChargePaymentAllocation.objects.filter(charge=order_charge))
            if order_charge else []
        )
        is_cashier_cash = (
            len(direct_receipts) == 1
            and direct_receipts[0].method == "CASH"
            and direct_receipts[0].collected_by_id == user.pk
            and order.shift_id is not None
            and direct_receipts[0].shift_id == order.shift_id
            and order.shift.user_id == user.pk
            and order.shift.status == "OPEN"
            and direct_receipts[0].amount == order.total_amount
            and len(order_allocations) == 1
            and order_allocations[0].payment_id == direct_receipts[0].pk
            and order_allocations[0].amount == order.total_amount
        )
        if is_cashier_cash:
            from accounting.services.journal import get_system_account
            cash_account = get_system_account(order.department.hotel, "cash")
            refund_order(
                order=order,
                user=user,
                reason=reason,
                kitchen_outcome="UNPREPARED_RESTOCK",
                refund_amount=order.total_amount,
                refund_method="CASH",
                refund_account=cash_account,
                refund_reference=f"CASH-REFUND-POS-{order.pk}",
                refund_note="Cash refund deducted from the original Restaurant shift.",
            )
            messages.success(
                request,
                f"Order #{order.pk} cancelled. ₦{order.total_amount:,.2f} cash refund has been recorded against your shift.",
            )
            return redirect("restaurant_order_detail", order_id=order.pk)

    # Stop Kitchen work immediately. The financial refund may remain pending
    # approval, but a cancelled order must never remain startable on the board.
    ticket.status = "CANCELLED"
    ticket.save(update_fields=["status"])

    refund_request = create_refund_request(
        source_type="POS_ORDER",
        requested_by=user,
        reason=reason,
        pos_order=order,
    )
    messages.success(
        request,
        f"Cancellation/refund request #{refund_request.pk} submitted for management approval.",
    )
    return redirect("restaurant_order_detail", order_id=order.pk)


@role_required("RESTAURANT", "MANAGER", "GENERAL_MANAGER", "DIRECTOR", "ACCOUNTANT", "CHIEF_ACCOUNTANT", "ADMIN")
def pos_order_detail(request, order_id):
    if request.user.role == "RESTAURANT":
        order = get_object_or_404(
            POSOrder,
            id=order_id,
            department=request.user.department,
        )
    else:
        order = get_object_or_404(
            POSOrder.objects.select_related("department__hotel"),
            id=order_id,
            department__hotel__in=get_accessible_hotels(request.user),
        )

    ticket = KitchenTicket.objects.filter(
        order=order
    ).first()

    from billing.models import RefundRequest

    refund_request = (
        RefundRequest.objects
        .filter(
            source_type="POS_ORDER",
            pos_order=order,
        )
        .order_by("-requested_at")
        .first()
    )

    payment_summary = _pos_order_payment_summary(order)
    room_charge = payment_summary["charge"]
    room_charge_outstanding = payment_summary["outstanding_amount"]
    paid_amount = payment_summary["paid_amount"]
    correction_history = list(
        order.charge_correction_requests.select_related(
            "original_charge", "destination_charge", "from_folio__room",
            "to_folio__room", "requested_by", "reviewed_by", "executed_by",
        ).order_by("-requested_at")
    )
    audit_charge_ids = set()
    for correction in correction_history:
        audit_charge_ids.add(correction.original_charge_id)
        if correction.destination_charge_id:
            audit_charge_ids.add(correction.destination_charge_id)
    if room_charge:
        audit_charge_ids.add(room_charge.pk)

    from billing.models import ChargePaymentAllocation, FolioCheckoutAuthorization, Payment
    audit_folio_ids = {order.folio_id}
    for correction in correction_history:
        audit_folio_ids.add(correction.from_folio_id)
        if correction.to_folio_id:
            audit_folio_ids.add(correction.to_folio_id)
    checkout_authorizations = FolioCheckoutAuthorization.objects.filter(
        folio_id__in=audit_folio_ids,
    ).select_related("folio__room", "approved_by").order_by("-approved_at")
    payment_allocations = ChargePaymentAllocation.objects.filter(
        charge_id__in=audit_charge_ids,
    ).select_related(
        "charge__folio__room", "payment__folio__room",
        "payment__collected_by", "payment__account", "created_by",
    ).order_by("created_at", "pk")
    pos_receipts = Payment.objects.filter(
        reference=f"POS-{order.pk}",
        folio__hotel=order.department.hotel,
    ).select_related("folio__room", "collected_by", "account").order_by("collected_at", "pk")

    return render(
        request,
        "restaurant/order_detail.html",
        {
            "order": order,
            "ticket": ticket,
            "refund_request": refund_request,
            "charge_correction_request": correction_history[0] if correction_history else None,
            "correction_history": correction_history,
            "payment_allocations": payment_allocations,
            "pos_receipts": pos_receipts,
            "checkout_authorizations": checkout_authorizations,
            "paid_amount": paid_amount,
            "payment_display_status": payment_summary["display_status"],
            "room_charge": room_charge,
            "can_request_charge_correction": (request.user.role == "RESTAURANT" and room_charge_outstanding > 0 and order.folio.folio_type == "ROOM" and not order.is_refunded),
            "can_cancel_waiting_order": (
                request.user.role == "RESTAURANT"
                and ticket is not None
                and ticket.status == "NEW"
                and ticket.started_at is None
                and order.status in ("CHARGED", "PAID")
                and not order.is_refunded
                and (refund_request is None or refund_request.status == "REJECTED")
            ),
            "room_charge_outstanding": room_charge_outstanding,
            "collection_bank_accounts": BankAccount.objects.filter(
                hotel=order.department.hotel, is_active=True, account__is_active=True
            ).select_related("account").order_by("-is_default", "bank_name"),
        },
    )


def _partial_cash_handed_over_total(shift):
    """Cash already removed from this shift's till through partial handovers."""
    total = CashHandover.objects.filter(
        shift=shift,
        custody_type="PARTIAL",
        status__in=("PENDING", "VARIANCE", "ACCEPTED", "RESOLVED"),
    ).aggregate(total=Sum("sender_count"))["total"]
    return total or Decimal("0.00")


@role_required("RESTAURANT")
@transaction.atomic
def partial_cash_handover(request, shift_id):
    """Transfer part of a cashier's physical cash without closing the shift."""
    user = request.user
    department = user.department
    if not department or department.department_type != "RESTAURANT":
        raise PermissionDenied("You must be assigned to a Restaurant department.")

    shift = get_object_or_404(
        Shift.objects.select_for_update(),
        pk=shift_id,
        user=user,
        department=department,
        status="OPEN",
    )

    pending_handover = CashHandover.objects.filter(
        shift=shift,
        status="PENDING",
    ).first()
    unresolved_variance = CashHandover.objects.filter(
        shift=shift,
        custody_type="PARTIAL",
        status="VARIANCE",
    ).exists()

    cash_collected = Payment.objects.filter(
        shift=shift,
        method="CASH",
    ).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    partial_cash_handed_over = _partial_cash_handed_over_total(shift)
    expected_cash = max(
        shift.opening_cash + cash_collected - partial_cash_handed_over,
        Decimal("0.00"),
    )

    recipients = User.objects.filter(
        is_active=True,
        role__in=("MANAGER", "ACCOUNTANT"),
        hotel=department.hotel,
    ).order_by("role", "username")

    context = {
        "shift": shift,
        "expected_cash": expected_cash,
        "partial_cash_handed_over": partial_cash_handed_over,
        "recipients": recipients,
        "pending_handover": pending_handover,
        "unresolved_variance": unresolved_variance,
    }

    if request.method == "POST":
        if pending_handover:
            messages.error(
                request,
                "Resolve the pending cash handover before starting another handover.",
            )
            return redirect("restaurant_shift_detail", shift_id=shift.pk)

        if unresolved_variance:
            messages.error(
                request,
                "Resolve the previous partial cash handover variance before handing over more cash.",
            )
            return redirect("restaurant_shift_detail", shift_id=shift.pk)

        try:
            amount = Decimal(request.POST.get("handover_amount", "").strip())
        except (InvalidOperation, TypeError, ValueError):
            messages.error(request, "Enter a valid amount to hand over.")
            return render(request, "restaurant/partial_cash_handover.html", context)

        if not amount.is_finite() or amount <= 0:
            messages.error(request, "The handover amount must be greater than zero.")
            return render(request, "restaurant/partial_cash_handover.html", context)

        if amount != amount.quantize(Decimal("0.01")):
            messages.error(request, "Enter the handover amount to no more than two decimal places.")
            return render(request, "restaurant/partial_cash_handover.html", context)

        if amount > expected_cash:
            messages.error(
                request,
                f"You can hand over at most the available expected till cash of ₦{expected_cash:,.2f}.",
            )
            return render(request, "restaurant/partial_cash_handover.html", context)

        recipient_id = request.POST.get("recipient", "").strip()
        if not recipient_id.isdigit():
            messages.error(request, "Select a valid Manager or Accountant to receive the cash.")
            return render(request, "restaurant/partial_cash_handover.html", context)

        recipient = get_object_or_404(
            recipients,
            pk=int(recipient_id),
        )

        try:
            handover = create_handover(
                from_user=user,
                to_user=recipient,
                department=department,
                expected_amount=amount,
                sender_count=amount,
                shift=shift,
                custody_type="PARTIAL",
            )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return render(request, "restaurant/partial_cash_handover.html", context)

        messages.success(
            request,
            f"Partial cash handover #{handover.pk} created. "
            f"The shift remains open after the recipient confirms the amount.",
        )
        return redirect("restaurant_shift_detail", shift_id=shift.pk)

    return render(request, "restaurant/partial_cash_handover.html", context)


@role_required("RESTAURANT")
@require_POST
@transaction.atomic
def cancel_partial_cash_handover(request, handover_id):
    handover = get_object_or_404(
        CashHandover.objects.select_for_update().select_related("shift"),
        pk=handover_id,
        from_user=request.user,
        custody_type="PARTIAL",
        status="PENDING",
        shift__status="OPEN",
    )
    try:
        cancel_handover(handover_id=handover.pk, user=request.user)
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
    else:
        messages.success(
            request,
            f"Partial cash handover #{handover.pk} cancelled. The amount is restored to the shift's expected till balance.",
        )
    return redirect("restaurant_shift_detail", shift_id=handover.shift_id)


@role_required("RESTAURANT")
@transaction.atomic
def close_shift(request):
    user = request.user
    department = user.department

    shift = (
        Shift.objects
        .select_for_update()
        .filter(
            user=user,
            department=department,
            status="OPEN",
        )
        .first()
    )

    if not shift:
        messages.error(request, "No open shift found.")
        return redirect("/restaurant/pos-v2/")

    # --------------------------------------------------
    # Prevent duplicate pending handovers
    # --------------------------------------------------
    pending_handover = (
        CashHandover.objects
        .filter(
            shift=shift,
            status="PENDING",
        )
        .first()
    )

    # --------------------------------------------------
    # Orders
    # --------------------------------------------------
    orders = shift.orders.all()

    order_count = orders.count()

    settled_orders = orders.filter(status__in=["CHARGED", "PAID"])

    total_sales = (
        settled_orders.aggregate(total=Sum("total_amount"))["total"]
        or Decimal("0.00")
    )
    walkin_sales = (
        settled_orders.filter(folio__folio_type="WALKIN")
        .aggregate(total=Sum("total_amount"))["total"]
        or Decimal("0.00")
    )
    room_charge_sales = (
        settled_orders.filter(folio__folio_type="ROOM")
        .aggregate(total=Sum("total_amount"))["total"]
        or Decimal("0.00")
    )
    unsettled_orders = orders.filter(status="OPEN").count()

    # --------------------------------------------------
    # Payments
    # --------------------------------------------------
    payments = (
        Payment.objects
        .filter(shift=shift)
        .order_by("-collected_at")
    )

    payment_summary = {
        "CASH": Decimal("0.00"),
        "POS": Decimal("0.00"),
        "TRANSFER": Decimal("0.00"),
        "REFUND": Decimal("0.00"),
    }

    for payment in payments:
        if payment.method in payment_summary:
            payment_summary[payment.method] += payment.amount

    partial_cash_handed_over = _partial_cash_handed_over_total(shift)
    expected_cash = max(
        shift.opening_cash + payment_summary["CASH"] - partial_cash_handed_over,
        Decimal("0.00"),
    )
    unresolved_partial_variance = CashHandover.objects.filter(
        shift=shift,
        custody_type="PARTIAL",
        status="VARIANCE",
    ).exists()

    # --------------------------------------------------
    # Recipient options
    # --------------------------------------------------
    recipients = (
        User.objects
        .filter(
            is_active=True,
        )
        .filter(
            Q(
                role="RESTAURANT",
                department=department,
            )
            |
            Q(
                role__in=["MANAGER", "ACCOUNTANT"],
                hotel=department.hotel,
            )
        )
        .exclude(id=user.id)
        .order_by("role", "username")
    )

    # --------------------------------------------------
    # Create cash handover
    # --------------------------------------------------
    if request.method == "POST":

        if unsettled_orders:
            messages.error(
                request,
                f"Cannot hand over this shift while {unsettled_orders} order(s) remain open. Resolve them first."
            )
            return render(
                request,
                "restaurant/close_shift.html",
                {
                    "shift": shift,
                    "order_count": order_count,
                    "total_sales": total_sales,
                    "walkin_sales": walkin_sales,
                    "room_charge_sales": room_charge_sales,
                    "unsettled_orders": unsettled_orders,
                    "payment_summary": payment_summary,
                    "expected_cash": expected_cash,
                    "partial_cash_handed_over": partial_cash_handed_over,
                    "unresolved_partial_variance": unresolved_partial_variance,
                    "recipients": recipients,
                    "pending_handover": pending_handover,
                },
            )

        if pending_handover:
            messages.error(
                request,
                "This shift already has a pending cash handover."
            )
            return redirect(
                "restaurant_shift_detail",
                shift_id=shift.id,
            )

        if unresolved_partial_variance:
            messages.error(
                request,
                "Resolve the partial cash handover variance before closing this shift.",
            )
            return redirect("restaurant_shift_detail", shift_id=shift.id)

        recipient_id = request.POST.get("recipient")
        sender_count_raw = request.POST.get("sender_count", "").strip()

        if not recipient_id:
            messages.error(
                request,
                "Please select the person receiving the cash."
            )
            return render(
                request,
                "restaurant/close_shift.html",
                {
                    "shift": shift,
                    "order_count": order_count,
                    "total_sales": total_sales,
                    "walkin_sales": walkin_sales,
                    "room_charge_sales": room_charge_sales,
                    "unsettled_orders": unsettled_orders,
                    "payment_summary": payment_summary,
                    "expected_cash": expected_cash,
                    "partial_cash_handed_over": partial_cash_handed_over,
                    "unresolved_partial_variance": unresolved_partial_variance,
                    "recipients": recipients,
                },
            )

        if not sender_count_raw:
            messages.error(
                request,
                "Please enter the cash amount you counted."
            )
            return render(
                request,
                "restaurant/close_shift.html",
                {
                    "shift": shift,
                    "order_count": order_count,
                    "total_sales": total_sales,
                    "payment_summary": payment_summary,
                    "expected_cash": expected_cash,
                    "partial_cash_handed_over": partial_cash_handed_over,
                    "unresolved_partial_variance": unresolved_partial_variance,
                    "recipients": recipients,
                },
            )

        try:
            sender_count = Decimal(sender_count_raw)
        except Exception:
            messages.error(
                request,
                "Please enter a valid cash amount."
            )
            return render(
                request,
                "restaurant/close_shift.html",
                {
                    "shift": shift,
                    "order_count": order_count,
                    "total_sales": total_sales,
                    "payment_summary": payment_summary,
                    "expected_cash": expected_cash,
                    "partial_cash_handed_over": partial_cash_handed_over,
                    "unresolved_partial_variance": unresolved_partial_variance,
                    "recipients": recipients,
                },
            )

        if sender_count < 0:
            messages.error(
                request,
                "Cash counted cannot be negative."
            )
            return render(
                request,
                "restaurant/close_shift.html",
                {
                    "shift": shift,
                    "order_count": order_count,
                    "total_sales": total_sales,
                    "payment_summary": payment_summary,
                    "expected_cash": expected_cash,
                    "partial_cash_handed_over": partial_cash_handed_over,
                    "unresolved_partial_variance": unresolved_partial_variance,
                    "recipients": recipients,
                },
            )

        recipient = get_object_or_404(
            User,
            id=recipient_id,
            is_active=True,
        )

        if recipient.role == "RESTAURANT":
            custody_type = "SHIFT"
        else:
            custody_type = "CUSTODY"

        try:
            handover = create_handover(
            from_user=user,
            to_user=recipient,
            department=department,
            expected_amount=expected_cash,
            sender_count=sender_count,
            shift=shift,
            custody_type=custody_type,
        )
        except Exception as e:
            messages.error(request, str(e))
            return render(
                request,
                "restaurant/close_shift.html",
                {
                    "shift": shift,
                    "order_count": order_count,
                    "total_sales": total_sales,
                    "payment_summary": payment_summary,
                    "expected_cash": expected_cash,
                    "partial_cash_handed_over": partial_cash_handed_over,
                    "unresolved_partial_variance": unresolved_partial_variance,
                    "recipients": recipients,
                },
            )

        messages.success(
            request,
            f"Cash handover #{handover.id} created. "
            f"{recipient.get_full_name() or recipient.username} "
            "must independently count and accept the cash before the shift closes."
        )

        return redirect(
            "restaurant_shift_detail",
            shift_id=shift.id,
        )

    return render(
        request,
        "restaurant/close_shift.html",
        {
            "shift": shift,
            "order_count": order_count,
            "total_sales": total_sales,
            "walkin_sales": walkin_sales,
            "room_charge_sales": room_charge_sales,
            "unsettled_orders": unsettled_orders,
            "payment_summary": payment_summary,
            "expected_cash": expected_cash,
            "partial_cash_handed_over": partial_cash_handed_over,
            "unresolved_partial_variance": unresolved_partial_variance,
            "recipients": recipients,
            "pending_handover": pending_handover,
        },
    )

@role_required("RESTAURANT")
@transaction.atomic
def open_shift(request):
    user = request.user
    department = user.department

    if not department:
        messages.error(request, "You are not assigned to a department.")
        return redirect("dashboard")

    # Restaurant only
    if department.department_type != "RESTAURANT":
        messages.error(request, "This action is only available to Restaurant staff.")
        return redirect("dashboard")

    # --------------------------------------------------
    # Pending shift handover guard
    # --------------------------------------------------
    pending_handover = (
        CashHandover.objects
        .filter(
            to_user=user,
            custody_type="SHIFT",
            status="PENDING",
        )
        .first()
    )

    if pending_handover:
        messages.info(
            request,
            "You have a pending shift handover. Accept it before opening a shift."
        )
        return redirect("cash_handover_list")

    # --------------------------------------------------
    # User already has an open shift
    # --------------------------------------------------
    existing_user_shift = (
        Shift.objects
        .filter(
            user=user,
            department=department,
            status="OPEN",
        )
        .first()
    )

    if existing_user_shift:
        messages.info(request, "You already have an open shift.")
        return redirect("restaurant_pos")

    # --------------------------------------------------
    # Restaurant allows only ONE open shift
    # --------------------------------------------------
    existing_shift = (
        Shift.objects
        .select_related("user")
        .filter(
            department=department,
            status="OPEN",
        )
        .first()
    )

    if existing_shift:
        messages.error(
            request,
            f"Restaurant already has an open shift handled by "
            f"{existing_shift.user.username}."
        )
        return redirect("restaurant_shift_list")

    # --------------------------------------------------
    # Open shift
    # --------------------------------------------------
    if request.method == "POST":
        opening_cash_raw = request.POST.get("opening_cash", "").strip()

        try:
            opening_cash = Decimal(opening_cash_raw)
        except Exception:
            messages.error(request, "Enter a valid opening cash amount.")
            return render(
                request,
                "restaurant/open_shift.html",
                {"opening_cash": opening_cash_raw},
            )

        if opening_cash < 0:
            messages.error(request, "Opening cash cannot be negative.")
            return render(
                request,
                "restaurant/open_shift.html",
                {"opening_cash": opening_cash_raw},
            )

        shift = Shift.objects.create(
            user=user,
            department=department,
            opening_cash=opening_cash,
            status="OPEN",
        )

        request.session["shift_id"] = shift.id

        messages.success(
            request,
            f"Shift opened successfully with ₦{opening_cash:,.2f} opening cash."
        )

        return redirect("restaurant_pos")

    return render(
        request,
        "restaurant/open_shift.html",
        {
            "opening_cash": "0.00",
        },
    )

@role_required("RESTAURANT")
def table_list(request):

    restaurant = request.user.department

    tables = RestaurantTable.objects.filter(
        department=restaurant,
        is_active=True
    ).order_by("name")

    open_orders = POSOrder.objects.filter(
        department=restaurant,
        status="OPEN"
    )

    open_table_ids = set(open_orders.values_list("table_id", flat=True))

    return render(
        request,
        "restaurant/table_list.html",
        {
            "tables": tables,
            "open_table_ids": open_table_ids
        }
    )
@role_required("RESTAURANT")
def restaurant_select_table(request, table_id):

    request.session["table_id"] = table_id

    return redirect("restaurant_pos")


@role_required("RESTAURANT", "MANAGER", "GENERAL_MANAGER", "DIRECTOR", "ACCOUNTANT", "CHIEF_ACCOUNTANT", "ADMIN")
def shift_list(request):
    user = request.user

    decimal_field = DecimalField(
        max_digits=12,
        decimal_places=2,
    )

    sales_subquery = (
        POSOrder.objects
        .filter(
            shift_id=OuterRef("pk"),
            status__in=["CHARGED", "PAID"],
        )
        .values("shift_id")
        .annotate(
            total=Sum("total_amount")
        )
        .values("total")[:1]
    )

    cash_subquery = (
        Payment.objects
        .filter(
            shift_id=OuterRef("pk"),
            method="CASH",
        )
        .values("shift_id")
        .annotate(
            total=Sum("amount")
        )
        .values("total")[:1]
    )

    pos_subquery = (
        Payment.objects
        .filter(
            shift_id=OuterRef("pk"),
            method="POS",
        )
        .values("shift_id")
        .annotate(
            total=Sum("amount")
        )
        .values("total")[:1]
    )

    transfer_subquery = (
        Payment.objects
        .filter(
            shift_id=OuterRef("pk"),
            method="TRANSFER",
        )
        .values("shift_id")
        .annotate(
            total=Sum("amount")
        )
        .values("total")[:1]
    )

    shifts = (
        Shift.objects
        .select_related(
            "user",
            "department",
            "department__hotel",
        )
        .annotate(
            total_sales=Coalesce(
                Subquery(
                    sales_subquery,
                    output_field=decimal_field,
                ),
                Value(0, output_field=decimal_field),
            ),
            cash_total=Coalesce(
                Subquery(
                    cash_subquery,
                    output_field=decimal_field,
                ),
                Value(0, output_field=decimal_field),
            ),
            pos_total=Coalesce(
                Subquery(
                    pos_subquery,
                    output_field=decimal_field,
                ),
                Value(0, output_field=decimal_field),
            ),
            transfer_total=Coalesce(
                Subquery(
                    transfer_subquery,
                    output_field=decimal_field,
                ),
                Value(0, output_field=decimal_field),
            ),
        )
    )

    if user.role == "RESTAURANT":
        shifts = shifts.filter(user=user)

    elif user.role in {"MANAGER", "GENERAL_MANAGER", "DIRECTOR", "ACCOUNTANT", "CHIEF_ACCOUNTANT", "ADMIN"}:
        hotels = get_accessible_hotels(user)
        shifts = shifts.filter(
            department__hotel__in=hotels
        )

    else:
        shifts = Shift.objects.none()

    shifts = shifts.order_by("-opened_at")

    return render(
        request,
        "restaurant/shift_list.html",
        {
            "shifts": shifts,
        },
    )

@role_required("RESTAURANT", "MANAGER", "GENERAL_MANAGER", "DIRECTOR", "ACCOUNTANT", "CHIEF_ACCOUNTANT", "ADMIN")
def shift_detail(request, shift_id):
    user = request.user

    shift = get_object_or_404(
        Shift.objects.select_related(
            "user",
            "department",
            "department__hotel",
        ),
        id=shift_id,
    )

    if user.role == "RESTAURANT":
        if shift.user_id != user.id:
            raise PermissionDenied("You cannot access this shift.")

    elif user.role in {"MANAGER", "GENERAL_MANAGER", "DIRECTOR", "ACCOUNTANT", "CHIEF_ACCOUNTANT", "ADMIN"}:
        hotels = get_accessible_hotels(user)

        if not hotels.filter(id=shift.department.hotel_id).exists():
            raise PermissionDenied("You cannot access this shift.")

    else:
        raise PermissionDenied("You cannot access this shift.")

    orders = (
        shift.orders
        .select_related("created_by", "folio")
        .prefetch_related("items__menu_item")
        .order_by("-created_at")
    )

    payments = (
        shift.payments
        .select_related("account", "folio", "collected_by")
        .order_by("-collected_at")
    )

    handovers = (
        shift.cash_handovers
        .select_related("from_user", "to_user")
        .order_by("-created_at")
    )

    sales_orders = orders.filter(
        status__in=["CHARGED", "PAID"]
    )

    total_sales = (
        sales_orders.aggregate(
            total=Sum("total_amount")
        )["total"]
        or Decimal("0.00")
    )

    payment_summary = {
        "CASH": Decimal("0.00"),
        "POS": Decimal("0.00"),
        "TRANSFER": Decimal("0.00"),
    }

    for payment in payments:
        if payment.method in payment_summary:
            payment_summary[payment.method] += payment.amount

    partial_cash_handed_over = _partial_cash_handed_over_total(shift)
    expected_cash = max(
        shift.opening_cash + payment_summary["CASH"] - partial_cash_handed_over,
        Decimal("0.00"),
    )

    return render(
        request,
        "restaurant/shift_detail.html",
        {
            "shift": shift,
            "orders": orders,
            "payments": payments,
            "handovers": handovers,
            "total_sales": total_sales,
            "payment_summary": payment_summary,
            "expected_cash": expected_cash,
            "partial_cash_handed_over": partial_cash_handed_over,
            "can_partial_handover": user.role == "RESTAURANT" and shift.status == "OPEN",
            "current_user_id": user.pk,
        },
    )

# ---------------------------------------------------------------------------
# Restaurant spoilage: report first; physical and accounting write-off only
# after an authorized manager approves.
# ---------------------------------------------------------------------------

RESTAURANT_SPOILAGE_APPROVER_ROLES = {"MANAGER", "GENERAL_MANAGER", "DIRECTOR", "ADMIN"}


def _restaurant_spoilage_scope(user):
    if user.role == "RESTAURANT":
        department = user.department
        if not department or department.department_type != "RESTAURANT":
            raise PermissionDenied("You must be assigned to a Restaurant department.")
        return RestaurantSpoilageRecord.objects.filter(department=department), department.hotel_id
    hotels = get_accessible_hotels(user)
    return RestaurantSpoilageRecord.objects.filter(department__hotel__in=hotels), None


@role_required("RESTAURANT", "MANAGER", "GENERAL_MANAGER", "DIRECTOR", "ADMIN")
def restaurant_spoilage(request):
    user = request.user
    records, restaurant_hotel_id = _restaurant_spoilage_scope(user)
    can_report = user.role == "RESTAURANT"
    can_approve = user.role in RESTAURANT_SPOILAGE_APPROVER_ROLES

    if request.method == "POST":
        if not can_report:
            raise PermissionDenied("Only Restaurant staff can report spoilage.")
        try:
            product = Product.objects.get(
                pk=request.POST.get("product"),
                hotel_id=restaurant_hotel_id,
                product_type__in=("DRINK", "SNACK"),
                is_active=True,
            )
        except (Product.DoesNotExist, ValueError, TypeError):
            messages.error(request, "Select a valid Restaurant drink or prepared snack.")
            return redirect("restaurant_spoilage")

        try:
            quantity = Decimal(request.POST.get("quantity", "").strip())
        except (InvalidOperation, AttributeError, TypeError, ValueError):
            messages.error(request, "Enter a valid spoilage quantity.")
            return redirect("restaurant_spoilage")
        if not quantity.is_finite() or quantity <= 0:
            messages.error(request, "Spoilage quantity must be greater than zero.")
            return redirect("restaurant_spoilage")

        reason_code = request.POST.get("reason_code", "").strip()
        valid_reasons = {value for value, _label in RestaurantSpoilageRecord.REASON_CHOICES}
        if reason_code not in valid_reasons:
            messages.error(request, "Choose a valid spoilage reason.")
            return redirect("restaurant_spoilage")

        department = user.department
        stock = Stock.objects.filter(product=product, department=department).first()
        pending_quantity = records.filter(
            product=product, department=department, status="PENDING"
        ).aggregate(total=models.Sum("quantity"))["total"] or Decimal("0")
        available = (stock.quantity if stock else Decimal("0")) - pending_quantity
        if quantity > available:
            messages.error(
                request,
                f"Only {available} {product.base_unit} is available after pending reports.",
            )
            return redirect("restaurant_spoilage")

        RestaurantSpoilageRecord.objects.create(
            product=product,
            department=department,
            quantity=quantity,
            reason_code=reason_code,
            notes=request.POST.get("notes", "").strip(),
            reported_by=user,
        )
        messages.success(
            request,
            "Spoilage report submitted for management approval. No stock or accounting balances have changed.",
        )
        return redirect("restaurant_spoilage")

    search = request.GET.get("q", "").strip()
    status = request.GET.get("status", "").strip().upper()
    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()
    if search:
        records = records.filter(
            Q(product__name__icontains=search)
            | Q(notes__icontains=search)
            | Q(review_note__icontains=search)
            | Q(reported_by__username__icontains=search)
            | Q(reported_by__first_name__icontains=search)
            | Q(reported_by__last_name__icontains=search)
        )
    if status in {"PENDING", "APPROVED", "REJECTED"}:
        records = records.filter(status=status)
    else:
        status = ""
    if date_from:
        try:
            date.fromisoformat(date_from)
            records = records.filter(reported_at__date__gte=date_from)
        except ValueError:
            date_from = ""
    if date_to:
        try:
            date.fromisoformat(date_to)
            records = records.filter(reported_at__date__lte=date_to)
        except ValueError:
            date_to = ""

    stocked_product_ids = Stock.objects.filter(
        department=user.department, quantity__gt=0,
        product__product_type__in=("DRINK", "SNACK"),
        product__is_active=True,
    ).values_list("product_id", flat=True) if can_report else []
    products = Product.objects.filter(
        pk__in=stocked_product_ids,
        hotel_id=restaurant_hotel_id,
    ).order_by("name") if can_report else Product.objects.none()

    return render(request, "restaurant/spoilage.html", {
        "records": records.select_related(
            "product", "department", "reported_by", "approved_by", "rejected_by", "stock_movement"
        ).order_by("-reported_at", "-pk"),
        "products": products,
        "reason_choices": RestaurantSpoilageRecord.REASON_CHOICES,
        "can_report": can_report,
        "can_approve": can_approve,
        "search": search,
        "status_filter": status,
        "date_from": date_from,
        "date_to": date_to,
        "result_count": records.count(),
    })


@role_required("MANAGER", "GENERAL_MANAGER", "DIRECTOR", "ADMIN")
@require_POST
@transaction.atomic
def restaurant_spoilage_review(request, pk):
    records, _ = _restaurant_spoilage_scope(request.user)
    record = get_object_or_404(
        records.select_for_update().select_related("department", "product"),
        pk=pk,
    )
    if record.status != "PENDING":
        messages.info(request, "This spoilage report has already been processed.")
        return redirect("restaurant_spoilage")
    if record.reported_by_id == request.user.pk:
        raise PermissionDenied("You cannot approve or reject your own spoilage report.")

    decision = request.POST.get("decision", "").strip().upper()
    review_note = request.POST.get("review_note", "").strip()
    if decision == "REJECT":
        record.status = "REJECTED"
        record.rejected_by = request.user
        record.rejected_at = timezone.now()
        record.review_note = review_note
        record.save(update_fields=["status", "rejected_by", "rejected_at", "review_note"])
        messages.success(request, f"Spoilage report #{record.pk} rejected. No stock or accounting entries were changed.")
        return redirect("restaurant_spoilage")
    if decision != "APPROVE":
        messages.error(request, "Choose approve or reject.")
        return redirect("restaurant_spoilage")

    try:
        with transaction.atomic():
            result = stock_out(
                product=record.product,
                department=record.department,
                quantity=record.quantity,
                user=request.user,
                reason=f"Approved Restaurant spoilage #{record.pk}",
                reference=f"RESTAURANT-SPOILAGE-{record.pk}",
                allow_negative=False,
                allow_uncosted_shortage=False,
            )
            cost = Decimal(str(result["total_cost"] or "0")).quantize(Decimal("0.01"))
            record.stock_movement = result["movement"]
            record.cost_amount = cost
            record.status = "APPROVED"
            record.approved_by = request.user
            record.approved_at = timezone.now()
            record.review_note = review_note
            record.save(update_fields=[
                "stock_movement", "cost_amount", "status", "approved_by", "approved_at", "review_note"
            ])

            if cost > 0:
                from accounting.services.journal import get_system_account, post_journal_entry
                hotel = record.department.hotel
                expense = get_system_account(hotel, "spoilage_expense")
                inventory_key = (
                    "finished_goods_inventory"
                    if record.product.product_type == "SNACK"
                    else "inventory_asset"
                )
                inventory_account = get_system_account(hotel, inventory_key)
                journal = post_journal_entry(
                    hotel=hotel,
                    description=f"Approved Restaurant spoilage #{record.pk} - {record.product.name}",
                    created_by=request.user,
                    entry_type="NORMAL",
                    reference=f"RESTAURANT-SPOILAGE-{record.pk}",
                    lines=[
                        {"account": expense, "debit": cost},
                        {"account": inventory_account, "credit": cost},
                    ],
                )
                record.journal_entry = journal
                record.save(update_fields=["journal_entry"])
    except (ValidationError, ValueError) as exc:
        messages.error(request, f"Approval failed; no stock or accounting changes were committed: {exc}")
        return redirect("restaurant_spoilage")

    messages.success(request, f"Spoilage report #{record.pk} approved. {record.quantity} {record.product.base_unit} deducted and accounting posted.")
    return redirect("restaurant_spoilage")


@role_required("RESTAURANT")
def complimentary_breakfast(request):
    """Redeem today's one-per-room breakfast entitlement against actual menu items."""
    from restaurant.workflows.complimentary_breakfast import (
        eligible_breakfast_charges,
        redeem_complimentary_breakfast,
    )

    user = request.user
    restaurant = user.department
    if not restaurant or restaurant.department_type != "RESTAURANT" or not restaurant.hotel_id:
        raise PermissionDenied("Restaurant department access is required.")

    breakfast_date = timezone.localdate()
    if request.method == "POST":
        cart = {}
        for key, value in request.POST.items():
            if key.startswith("item_"):
                item_id = key[5:]
                if item_id.isdigit() and value.strip():
                    cart[item_id] = value.strip()
        try:
            redemption = redeem_complimentary_breakfast(
                user=user,
                source_charge_id=request.POST.get("source_charge"),
                cart=cart,
            )
        except (ValidationError, ValueError) as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                "Complimentary breakfast redeemed for Room %s. Kitchen order #%s created."
                % (redemption.folio.room.room_number, redemption.order_id),
            )
            return redirect("restaurant_complimentary_breakfast")

    qualifying_charges = eligible_breakfast_charges(
        restaurant.hotel, breakfast_date=breakfast_date
    )
    menu_items = (
        MenuItem.objects.filter(
            is_active=True,
            is_breakfast_item=True,
            product__hotel_id=restaurant.hotel_id,
            product__usage_type="RESALE",
            product__product_type__in=("FOOD", "SNACK", "DRINK"),
        )
        .select_related("product")
        .order_by("category", "name")
    )
    return render(
        request,
        "restaurant/complimentary_breakfast.html",
        {
            "breakfast_date": breakfast_date,
            "room_night_date": breakfast_date - timedelta(days=1),
            "qualifying_charges": qualifying_charges,
            "menu_items": menu_items,
            "today_redemptions": ComplimentaryBreakfastRedemption.objects.filter(
                room__hotel=restaurant.hotel,
                breakfast_date=breakfast_date,
            ).select_related("room", "folio__guest", "redeemed_by", "order").order_by("redeemed_at"),
        },
    )



@role_required("ADMIN", "DIRECTOR", "GENERAL_MANAGER", "MANAGER")
def restaurant_menu_management(request):
    """
    Hotel-scoped management screen for existing Restaurant MenuItems.
    Management users can configure breakfast eligibility without Django Admin.
    """
    from accounts.services.access import get_accessible_hotels

    hotels = (
        get_accessible_hotels(request.user)
        .filter(is_active=True)
        .order_by("name")
    )

    hotel_id = (
        request.POST.get("hotel")
        if request.method == "POST"
        else request.GET.get("hotel")
    )
    hotel = None

    if hotel_id:
        hotel = get_object_or_404(hotels, pk=hotel_id)
    elif hotels.count() == 1:
        hotel = hotels.first()

    if request.method == "POST":
        if not hotel:
            messages.error(request, "Select a hotel before updating its menu.")
            return redirect("restaurant_menu_management")

        item = get_object_or_404(
            MenuItem.objects.select_related("product"),
            pk=request.POST.get("item_id"),
            product__hotel=hotel,
        )
        value = request.POST.get("is_breakfast_item", "").strip()
        if value not in {"0", "1"}:
            messages.error(request, "Invalid breakfast eligibility value.")
        else:
            item.is_breakfast_item = value == "1"
            item.save(update_fields=["is_breakfast_item"])
            messages.success(
                request,
                f"{item.name} "
                + ("is now eligible for complimentary breakfast." if item.is_breakfast_item
                   else "has been removed from complimentary breakfast eligibility."),
            )
        return redirect(f"/restaurant/menu-management/?hotel={hotel.pk}")

    eligible_product_scope = {
        "product__hotel__in": hotels,
        "product__usage_type": "RESALE",
        "product__product_type__in": ("FOOD", "SNACK", "DRINK"),
    }
    menu_items = MenuItem.objects.filter(
        **eligible_product_scope,
    ).select_related("product", "product__hotel")

    if hotel:
        menu_items = menu_items.filter(product__hotel=hotel)

    search_query = request.GET.get("q", "").strip()
    if search_query:
        menu_items = menu_items.filter(
            models.Q(name__icontains=search_query)
            | models.Q(product__name__icontains=search_query)
            | models.Q(product__sku__icontains=search_query)
        )

    category = request.GET.get("category", "").strip().upper()
    if category in {"FOOD", "DRINK"}:
        menu_items = menu_items.filter(category=category)
    else:
        category = ""

    breakfast_filter = request.GET.get("breakfast", "").strip()
    if breakfast_filter == "yes":
        menu_items = menu_items.filter(is_breakfast_item=True)
    elif breakfast_filter == "no":
        menu_items = menu_items.filter(is_breakfast_item=False)
    else:
        breakfast_filter = ""

    menu_items = menu_items.order_by("category", "name")
    context = {
        "hotels": hotels,
        "hotel": hotel,
        "menu_items": menu_items,
        "search_query": search_query,
        "selected_category": category,
        "breakfast_filter": breakfast_filter,
        "total_items": MenuItem.objects.filter(
            product__hotel=hotel,
            product__usage_type="RESALE",
            product__product_type__in=("FOOD", "SNACK", "DRINK"),
        ).count() if hotel else 0,
        "breakfast_items": MenuItem.objects.filter(
            product__hotel=hotel,
            product__usage_type="RESALE",
            product__product_type__in=("FOOD", "SNACK", "DRINK"),
            is_breakfast_item=True,
        ).count() if hotel else 0,
        "result_count": menu_items.count(),
    }
    return render(request, "restaurant/menu_management.html", context)
