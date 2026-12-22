from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from accounts.decorators import role_required
from accounts.services.access import get_accessible_hotels
from inventory.models import Department, Product
from .models import KitchenOpeningStockBatch
from .services.opening_stock import post_kitchen_opening_stock


OPENING_ROLES = ("KITCHEN", "MANAGER", "ADMIN", "DIRECTOR", "ACCOUNTANT", "CHIEF_ACCOUNTANT")


def _kitchen_for_user(user):
    if user.role == "KITCHEN":
        kitchen = user.department
        if not kitchen or kitchen.department_type != "KITCHEN":
            raise PermissionDenied("Your account is not assigned to a Kitchen.")
        return kitchen
    hotels = get_accessible_hotels(user)
    return Department.objects.filter(
        hotel__in=hotels, department_type="KITCHEN", is_active=True
    ).select_related("hotel").order_by("hotel__name", "name").first()


@role_required(*OPENING_ROLES)
@require_http_methods(["GET", "POST"])
def kitchen_opening_stock(request):
    kitchen = _kitchen_for_user(request.user)
    if not kitchen:
        raise PermissionDenied("No accessible active Kitchen department was found.")

    posted = KitchenOpeningStockBatch.objects.filter(department=kitchen).select_related(
        "created_by", "journal_entry"
    ).first()
    if posted:
        return render(request, "kitchen/opening_stock_locked.html", {
            "kitchen": kitchen, "batch": posted,
        })

    products = list(Product.objects.filter(
        hotel=kitchen.hotel, is_active=True, departments=kitchen,
        product_type__in=("RAW", "FOOD", "SNACK"),
    ).order_by("product_type", "name"))

    if request.method == "POST":
        opening_date_raw = request.POST.get("opening_date") or timezone.localdate().isoformat()
        try:
            opening_date = date.fromisoformat(opening_date_raw)
            entries = []
            for product in products:
                fields = []
                if product.product_type == "RAW":
                    fields.append(("BULK", f"bulk_{product.pk}", f"bulk_cost_{product.pk}"))
                    if product.requires_preparation:
                        fields.append(("PREPARED", f"prepared_{product.pk}", f"prepared_cost_{product.pk}"))
                else:
                    fields.append(("FOOD", f"food_{product.pk}", f"food_cost_{product.pk}"))
                for kind, qty_key, cost_key in fields:
                    default_cost = (
                        product.purchase_cost or (product.cost_price * product.unit_multiplier)
                        if kind == "BULK" else product.cost_price
                    )
                    try:
                        quantity = Decimal(request.POST.get(qty_key, "0") or "0")
                        cost = Decimal(request.POST.get(cost_key, str(default_cost)) or "0")
                    except (InvalidOperation, TypeError):
                        raise ValidationError(f"Enter valid numbers for {product.name}.")
                    if not quantity.is_finite() or not cost.is_finite() or quantity < 0 or cost < 0:
                        raise ValidationError(f"Invalid quantity or unit cost for {product.name}.")
                    if kind == "BULK":
                        # Kitchen enters purchase units (e.g. crates); all stock,
                        # movements and FIFO layers remain in inventory base units.
                        quantity = product.to_base_unit(quantity)
                        cost = cost / Decimal(product.unit_multiplier)
                    entries.append({
                        "product_id": product.pk, "kind": kind,
                        "quantity": quantity, "unit_cost": cost,
                    })
            batch = post_kitchen_opening_stock(
                department=kitchen, opening_date=opening_date,
                entries=entries, user=request.user,
            )
        except (ValueError, ValidationError) as exc:
            messages.error(request, " ".join(getattr(exc, "messages", [str(exc)])))
        else:
            messages.success(request, f"Kitchen opening stock posted. Journal #{batch.journal_entry_id}.")
            return redirect("kitchen_opening_stock")

    rows = []
    for product in products:
        rows.append({
            "product": product,
            "default_cost": product.cost_price,
            "default_bulk_cost": product.purchase_cost or (product.cost_price * product.unit_multiplier),
            "default_food_cost": Decimal("2000.00"),
            "purchase_unit_display": product.purchase_unit or product.base_unit,
            "unit_multiplier": product.unit_multiplier,
            "prepared_unit_display": product.portion_unit or "portion",
            "is_prepared_raw": product.product_type == "RAW" and product.requires_preparation,
            "is_bulk_raw": product.product_type == "RAW",
            "is_food": product.product_type in ("FOOD", "SNACK"),
        })
    return render(request, "kitchen/opening_stock.html", {
        "kitchen": kitchen,
        "bulk_rows": [row for row in rows if row["is_bulk_raw"]],
        "prepared_rows": [row for row in rows if row["is_prepared_raw"]],
        "food_rows": [row for row in rows if row["is_food"]],
        "opening_date": timezone.localdate().isoformat(),
    })
