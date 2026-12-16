from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.core.exceptions import PermissionDenied, ValidationError
from inventory.models import StockMovement
from django.db import models
from kitchen.models import IngredientRestockItem
from decimal import Decimal, InvalidOperation
from core.utils import get_user_hotels
from django.utils.timezone import now
from inventory.models import StockMovement,Product
from django.db.models import Q
from accounts.decorators import role_required
from linen.models import LinenItem
from kitchen.models import PreparedIngredientStock, PreparedIngredientMovement, IngredientPreparationBatch
from store.services.preparation import prepare_housekeeping_supply
from accounting.services.journal import record_transaction
from inventory.models import (
    Stock,
    Department,
    StockTransfer,
    LowStockRequest,
    PurchaseOrder,
    PurchaseItem,
    stock_out,
)

# =========================
# STORE DASHBOARD
# =========================

@role_required("STORE")
def store_receiving(request):
    """Unified Store workspace for pending deliveries and completed receipts."""
    store = request.user.department
    if not store or store.department_type != "STORE":
        raise PermissionDenied("This account is not assigned to the Store department.")

    tab = request.GET.get("tab", "pending")
    if tab not in {"pending", "history"}:
        tab = "pending"

    pending_pos = (
        PurchaseOrder.objects
        .filter(department=store, status__in=("APPROVED", "PARTIALLY_RECEIVED"))
        .select_related("supplier", "maintenance_direct_request__ticket")
        .prefetch_related("items__product", "items__receipt_lines")
        .order_by("approved_at", "id")
    )

    date_from = request.GET.get("from", "")
    date_to = request.GET.get("to", "")
    search = request.GET.get("q", "").strip()
    sort = request.GET.get("sort", "-date")
    allowed_sorts = {
        "date": "created_at", "-date": "-created_at",
        "product": "product__name", "-product": "-product__name",
        "quantity": "quantity", "-quantity": "-quantity",
        "user": "created_by__username", "-user": "-created_by__username",
        "reference": "reference", "-reference": "-reference",
    }
    movements = StockMovement.objects.filter(movement_type="IN", to_department=store)
    if date_from:
        movements = movements.filter(created_at__date__gte=date_from)
    if date_to:
        movements = movements.filter(created_at__date__lte=date_to)
    if search:
        movements = movements.filter(
            Q(product__name__icontains=search)
            | Q(reference__icontains=search)
            | Q(created_by__username__icontains=search)
        )
    movements = movements.select_related("product", "created_by").order_by(
        allowed_sorts.get(sort, "-created_at")
    )

    return render(request, "store/receiving.html", {
        "department": store,
        "tab": tab,
        "pending_pos": pending_pos,
        "movements": movements,
        "date_from": date_from,
        "date_to": date_to,
        "search": search,
        "current_sort": sort,
    })


@role_required("STORE")
@transaction.atomic
def store_housekeeping_preparation(request):
    store = request.user.department
    if not store or store.department_type != "STORE":
        raise PermissionDenied("This account is not assigned to the Store department.")

    products = Product.objects.filter(
        hotel=store.hotel, departments=store, product_type="HOUSEKEEPING",
        requires_preparation=True, is_active=True,
    ).order_by("name")
    if request.method == "POST":
        product = get_object_or_404(products, pk=request.POST.get("product_id"))
        try:
            quantity = Decimal(request.POST.get("input_quantity", "0"))
            portions = int(request.POST.get("portion_count", "0"))
            # Preparation consumes the on-hand base unit (e.g. boxes), not
            # the purchase unit used when receiving a carton.
            batch = prepare_housekeeping_supply(
                product=product, store=store, input_quantity=quantity,
                portion_count=portions, user=request.user,
                notes=request.POST.get("notes", ""),
            )
        except (InvalidOperation, TypeError, ValueError, ValidationError) as exc:
            message = "; ".join(getattr(exc, "messages", [str(exc)]))
            messages.error(request, message)
        else:
            messages.success(
                request,
                f"Preparation #{batch.pk} completed: {batch.input_quantity} {product.base_unit} used; "
                f"{batch.portion_count} {product.portion_unit} created. "
                f"Cost per portion: ₦{batch.output_unit_cost:,.2f}.",
            )
            return redirect("store_housekeeping_preparation")

    balances = {
        row.product_id: row.quantity
        for row in PreparedIngredientStock.objects.filter(department=store, product__in=products)
    }
    bulk_balances = {
        row.product_id: row.quantity
        for row in Stock.objects.filter(department=store, product__in=products)
    }
    batches = IngredientPreparationBatch.objects.filter(
        department=store, product__product_type="HOUSEKEEPING", is_completed=True,
    ).select_related("product", "prepared_by")[:40]
    prepared_movements = PreparedIngredientMovement.objects.filter(
        department=store, product__product_type="HOUSEKEEPING",
    ).select_related("product", "created_by").order_by("-created_at", "-pk")[:60]
    return render(request, "store/housekeeping_preparation.html", {
        "department": store, "products": products, "balances": balances,
        "bulk_balances": bulk_balances, "batches": batches,
        "prepared_movements": prepared_movements,
    })


@role_required("STORE")
def store_dashboard(request):
    store = request.user.department
    if not store or store.department_type != "STORE":
        raise PermissionDenied("This account is not assigned to the Store department.")

    products = Product.objects.filter(
        hotel=store.hotel,
        departments=store,
        is_active=True,
    ).exclude(product_type__in=("FOOD", "SNACK")).order_by("name").distinct()

    stock_map = {
        stock.product_id: stock
        for stock in Stock.objects.filter(
            department=store,
            product__in=products,
        )
    }
    prepared_map = {
        balance.product_id: balance.quantity
        for balance in PreparedIngredientStock.objects.filter(
            department=store,
            product__in=products,
        )
    }

    # A missing Stock row represents zero bulk stock. Count it consistently
    # with the "No Stock" state shown in the inventory table.
    stock_rows = []
    low_stock_count = 0
    for product in products:
        stock = stock_map.get(product.pk)
        bulk_quantity = stock.quantity if stock else Decimal("0")
        reorder_level = stock.reorder_level if stock else product.reorder_level
        is_low = bulk_quantity <= reorder_level
        if is_low:
            low_stock_count += 1
        stock_rows.append({
            "product": product,
            "bulk_quantity": bulk_quantity,
            "prepared_quantity": prepared_map.get(product.pk, Decimal("0")),
            "has_prepared_stock": product.requires_preparation,
            "reorder_level": reorder_level,
            "is_low": is_low,
            "has_stock_record": stock is not None,
        })

    recent_movements = (
        StockMovement.objects
        .filter(
            models.Q(from_department=store) |
            models.Q(to_department=store)
        )
        .select_related("product", "from_department", "to_department")
        .order_by("-created_at")[:10]
    )

    return render(
        request,
        "store/dashboard.html",
        {
            "stock_rows": stock_rows,
            "low_stock_count": low_stock_count,
            "recent_movements": recent_movements,
            "total_items": products.count(),
        }
    )

# =========================
# STORE REPLENISHMENT REQUEST
# =========================

@role_required("STORE")
@transaction.atomic
def store_request_stock(request):

    store = request.user.department

    if not store:
        raise PermissionDenied(
            "You are not assigned to a department."
        )

    if store.department_type != "STORE":
        raise PermissionDenied(
            "This account is not assigned to the Store department."
        )

    # Store can request from the products already authorized
    # for the Store department.
    products = (
        Product.objects
        .filter(
            hotel=store.hotel,
            departments=store,
            is_active=True,
        )
        .exclude(product_type__in=("FOOD", "SNACK"))
        .order_by("name")
        .distinct()
    )

    stock_map = {
        stock.product_id: stock.quantity
        for stock in Stock.objects.filter(
            department=store,
            product__in=products,
        )
    }

    if request.method == "POST":
        product_ids = request.POST.getlist("product_id")
        quantities = request.POST.getlist("quantity")
        if len(product_ids) != len(quantities):
            messages.error(request, "Each requested product must have a quantity.")
            return redirect(request.path)

        requested_items = []
        seen_product_ids = set()
        try:
            for raw_product_id, raw_quantity in zip(product_ids, quantities):
                product_id = (raw_product_id or "").strip()
                quantity_raw = (raw_quantity or "").strip()
                if not product_id and not quantity_raw:
                    continue
                if not product_id:
                    raise ValidationError("Select a product for every request row.")
                if not quantity_raw:
                    raise ValidationError("Enter a quantity for every selected product.")
                if product_id in seen_product_ids:
                    raise ValidationError("Each product can only appear once in a request. Adjust its quantity in the existing row.")
                seen_product_ids.add(product_id)
                try:
                    quantity = int(quantity_raw)
                except (TypeError, ValueError):
                    quantity = 0
                if quantity <= 0:
                    raise ValidationError("All request quantities must be whole numbers greater than zero.")
                product = products.filter(pk=product_id).first()
                if product is None:
                    raise ValidationError("One or more selected products are not authorized for this Store.")
                requested_items.append((product, quantity))

            if not requested_items:
                raise ValidationError("Add at least one product before submitting the replenishment request.")

            for product, quantity in requested_items:
                LowStockRequest.objects.create(
                    product=product,
                    department=store,
                    requested_quantity=quantity,
                    requested_in_purchase_units=True,
                    fulfillment_type="PURCHASE",
                    requested_by=request.user,
                )
        except ValidationError as exc:
            messages.error(request, "; ".join(exc.messages))
            return redirect(request.path)

        summary = ", ".join(
            f"{quantity} {product.purchase_unit or product.base_unit} × {product.name}"
            for product, quantity in requested_items
        )
        messages.success(
            request,
            f"{len(requested_items)} Store replenishment item(s) submitted: {summary}.",
        )
        return redirect(request.path)

    return render(
        request,
        "store/request_low_stock.html",
        {
            "store": store,
            "products": products,
            "stock_map": stock_map,
        },
    )

@role_required("STORE")
@role_required("STORE")
def store_linen_stock_requests(request):
    store = request.user.department
    if not store or store.department_type != "STORE":
        raise PermissionDenied("You must be assigned to the Store department.")

    requests = (
        LowStockRequest.objects
        .filter(
            department__hotel=store.hotel,
            department__department_type="LAUNDRY",
            product__linen_item__isnull=False,
            fulfillment_type="STORE",
        )
        .select_related("product", "department", "requested_by")
        .prefetch_related("transfers")
        .order_by("-created_at", "-id")
    )

    for stock_request in requests:
        stock_request.total_issued = sum(
            transfer.quantity for transfer in stock_request.transfers.all()
        )
        stock_request.remaining_quantity = max(
            Decimal(stock_request.requested_quantity) - stock_request.total_issued,
            Decimal("0"),
        )

    open_count = sum(1 for item in requests if item.remaining_quantity > 0 and item.status != "REJECTED")
    fulfilled_count = sum(1 for item in requests if item.remaining_quantity <= 0)

    return render(
        request,
        "store/linen_stock_requests.html",
        {
            "requests": requests,
            "open_count": open_count,
            "fulfilled_count": fulfilled_count,
        },
    )


@role_required("STORE")
def store_stock_requests(request):

    store = request.user.department

    if not store:
        raise PermissionDenied(
            "You are not assigned to a department."
        )

    hotel = store.hotel

    requests = (
        LowStockRequest.objects
        .filter(
            department__hotel=hotel,
            department__department_type__in=[
                "HOUSEKEEPING",
                "MAINTENANCE",
                "LAUNDRY",
                "RESTAURANT"
            ],
            fulfillment_type="STORE",
            product__linen_item__isnull=True,
        )
        .select_related(
            "product",
            "department",
            "department__hotel",
            "requested_by",
        )
        .prefetch_related(
            "transfers",
        )
    )

    # ============================================================
    # SEARCH
    # ============================================================

    search = request.GET.get(
        "search",
        "",
    ).strip()

    if search:

        if search.isdigit():

            requests = requests.filter(
                Q(id=int(search))
                | Q(product__name__icontains=search)
                | Q(department__name__icontains=search)
            )

        else:

            requests = requests.filter(
                Q(product__name__icontains=search)
                | Q(department__name__icontains=search)
            )

    # ============================================================
    # STATUS FILTER
    # ============================================================

    status = request.GET.get(
        "status",
        "",
    ).strip()

    if status in (
        "PENDING",
        "PARTIALLY_FULFILLED",
        "FULFILLED",
        "APPROVED",
        "REJECTED",
    ):

        requests = requests.filter(
            status=status
        )

    # ============================================================
    # DEPARTMENT FILTER
    # ============================================================

    department_type = request.GET.get(
        "department",
        "",
    ).strip()

    if department_type in (
        "HOUSEKEEPING",
        "MAINTENANCE",
        "LAUNDRY",
        "RESTAURANT"
    ):

        requests = requests.filter(
            department__department_type=department_type
        )

    # ============================================================
    # DATE FILTER
    # ============================================================

    date_from = request.GET.get(
        "from",
        "",
    ).strip()

    date_to = request.GET.get(
        "to",
        "",
    ).strip()

    if date_from:

        requests = requests.filter(
            created_at__date__gte=date_from
        )

    if date_to:

        requests = requests.filter(
            created_at__date__lte=date_to
        )

    # ============================================================
    # SORT
    # ============================================================

    sort = request.GET.get(
        "sort",
        "-created_at",
    ).strip()

    allowed_sorts = {
        "newest": "-created_at",
        "oldest": "created_at",
        "product": "product__name",
        "-product": "-product__name",
        "department": "department__name",
        "-department": "-department__name",
        "status": "status",
        "-status": "-status",
        "quantity": "requested_quantity",
        "-quantity": "-requested_quantity",
    }

    requests = requests.order_by(
        allowed_sorts.get(
            sort,
            "-created_at",
        ),
        "-id",
    )

    # ============================================================
    # CALCULATE FULFILLMENT
    # ============================================================

    for req in requests:

        total_issued = sum(
            Decimal(t.quantity)
            for t in req.transfers.all()
        )

        req.total_issued = total_issued

        req.remaining_quantity = max(
            Decimal(req.requested_quantity) - total_issued,
            Decimal("0"),
        )

    return render(
        request,
        "store/stock_requests.html",
        {
            "requests": requests,
            "search": search,
            "status_filter": status,
            "department_filter": department_type,
            "date_from": date_from,
            "date_to": date_to,
            "sort": sort,
        },
    )

@role_required("STORE")
@transaction.atomic
def store_issue_stock_request(request, pk):

    store = request.user.department

    if not store:
        raise PermissionDenied(
            "You are not assigned to a department."
        )

    # ---------------------------------------------------------
    # REQUEST
    # ---------------------------------------------------------

    stock_request = get_object_or_404(
        LowStockRequest.objects
        .select_for_update()
        .select_related(
            "product",
            "department",
            "department__hotel",
            "requested_by",
        ),
        pk=pk,
        department__hotel=store.hotel,
        department__department_type__in=[
            "HOUSEKEEPING",
            "MAINTENANCE",
            "LAUNDRY",
            "RESTAURANT"
        ],
        status__in=[
            "PENDING",
            "APPROVED",
            "PARTIALLY_FULFILLED",
        ],
    )

    # ---------------------------------------------------------
    # CALCULATE ALREADY FULFILLED
    # ---------------------------------------------------------

    total_issued = sum(
        StockTransfer.objects.filter(
            stock_request=stock_request
        ).values_list("quantity", flat=True),
        Decimal("0"),
    )

    requested_quantity = Decimal(
        stock_request.requested_quantity
    )

    remaining_quantity = (
        requested_quantity - total_issued
    )

    if remaining_quantity <= 0:

        stock_request.status = "FULFILLED"
        stock_request.save(
            update_fields=["status"]
        )

        messages.info(
            request,
            "This stock request has already been fulfilled."
        )

        return redirect(
            "store_stock_requests"
        )

    # ---------------------------------------------------------
    # STORE STOCK
    # ---------------------------------------------------------

    if stock_request.prepared_unit:
        stock = PreparedIngredientStock.objects.select_for_update().filter(
            product=stock_request.product, department=store,
        ).first()
        available_quantity = stock.quantity if stock else Decimal("0")
    else:
        stock = Stock.objects.select_for_update().filter(
            product=stock_request.product, department=store,
        ).first()
        available_quantity = stock.quantity if stock else Decimal("0")

    # ---------------------------------------------------------
    # POST — ISSUE STOCK
    # ---------------------------------------------------------

    if request.method == "POST":

        try:
            issue_quantity = Decimal(
                request.POST.get(
                    "quantity",
                    "0",
                )
            )

        except (TypeError, InvalidOperation):

            messages.error(
                request,
                "Invalid quantity."
            )

            return redirect(
                request.path
            )

        if not issue_quantity.is_finite() or issue_quantity <= 0:

            messages.error(
                request,
                "Quantity must be a finite number greater than zero."
            )

            return redirect(
                request.path
            )

        if issue_quantity.as_tuple().exponent < -3:

            messages.error(
                request,
                "Quantity can have at most three decimal places."
            )

            return redirect(
                request.path
            )

        if issue_quantity > remaining_quantity:

            messages.error(
                request,
                (
                    "You cannot issue more than the "
                    f"remaining requested quantity "
                    f"({remaining_quantity})."
                )
            )

            return redirect(
                request.path
            )

        if issue_quantity > available_quantity:

            messages.error(
                request,
                (
                    "Insufficient Store stock. "
                    f"Available: {available_quantity}."
                )
            )

            return redirect(
                request.path
            )

        # -----------------------------------------------------
        # CREATE TRANSFER
        # -----------------------------------------------------

        transfer = StockTransfer.objects.create(
            product=stock_request.product,
            from_department=store,
            to_department=stock_request.department,
            quantity=issue_quantity,
            created_by=request.user,
            stock_request=stock_request,
            prepared_unit=stock_request.prepared_unit,
            note=(
                f"Fulfillment of stock request "
                f"#{stock_request.id}"
            ),
        )

        # -----------------------------------------------------
        # EXECUTE FULFILLMENT
        # -----------------------------------------------------

        is_restaurant_internal = (
            stock_request.department.department_type == "RESTAURANT"
            and stock_request.product.is_operational_stock_item()
        )

        if is_restaurant_internal:
            # Restaurant INTERNAL supplies are operational consumption.
            # They leave Store stock, but are NOT added to Restaurant stock.
            result = stock_out(
                product=stock_request.product,
                department=store,
                quantity=issue_quantity,
                user=request.user,
                reason=(
                    f"Restaurant operational issue for "
                    f"stock request #{stock_request.id}"
                ),
                reference=f"RESTAURANT-INTERNAL-TRANSFER-{transfer.id}",
            )

            total_cost = result["total_cost"]

            record_transaction(
                debit_system_key="restaurant_expense",
                credit_system_key="inventory_asset",
                amount=total_cost,
                description=(
                    f"Restaurant operational stock issue "
                    f"for request #{stock_request.id}"
                ),
                hotel=store.hotel,
                created_by=request.user,
                entry_type="NORMAL",
                reference=f"RESTAURANT-EXPENSE-TRANSFER-{transfer.id}",
            )

        else:
            # Existing physical transfer flow remains unchanged.
            transfer.execute()

        # -----------------------------------------------------
        # UPDATE REQUEST STATUS
        # -----------------------------------------------------

        new_total_issued = (
            total_issued + issue_quantity
        )

        if new_total_issued >= requested_quantity:

            stock_request.status = "FULFILLED"

        else:

            stock_request.status = "PARTIALLY_FULFILLED"

        stock_request.save(
            update_fields=["status"]
        )

        messages.success(
            request,
            (
                f"Issued {issue_quantity} "
                f"{stock_request.product.portion_unit if stock_request.prepared_unit else stock_request.product.base_unit} of "
                f"{stock_request.product.name}."
            )
        )

        if LinenItem.objects.filter(product_id=stock_request.product_id).exists():
            return redirect("store_linen_stock_requests")

        return redirect(
            "store_stock_requests"
        )

    # ---------------------------------------------------------
    # DISPLAY
    # ---------------------------------------------------------

    return render(
        request,
        "store/issue_stock_request.html",
        {
            "stock_request": stock_request,
            "total_issued": total_issued,
            "remaining_quantity": remaining_quantity,
            "available_quantity": available_quantity,
            "stock": stock,
            "request_unit": stock_request.product.portion_unit if stock_request.prepared_unit else stock_request.product.base_unit,
        },
    )

# =========================
# ISSUE STOCK (STORE → OPS)
# =========================


from decimal import Decimal, InvalidOperation
from django.utils import timezone

@role_required("STORE")
@transaction.atomic
def issue_stock(request):
    store = request.user.department

    stocks = (
        Stock.objects
        .filter(
            department=store,
            product__supply_source="STORE"
        )
        .select_related("product")
    )

    store = request.user.department
    hotel = store.hotel

    departments = Department.objects.filter(
        hotel=hotel
    ).exclude(department_type="STORE")

    if request.method == "POST":
        product_id = request.POST.get("product_id")
        department_id = request.POST.get("department_id")
        note = request.POST.get("note", "").strip()

        try:
            quantity = Decimal(request.POST.get("quantity", "").strip())
        except (TypeError, InvalidOperation, ValueError):
            messages.error(request, "Invalid quantity.")
            return redirect("store_issue_stock")

        if not quantity.is_finite() or quantity <= 0:
            messages.error(request, "Quantity must be a finite number greater than zero.")
            return redirect("store_issue_stock")

        # Stock quantities are tracked to three decimal places.
        if quantity.as_tuple().exponent < -3:
            messages.error(request, "Quantity can have at most three decimal places.")
            return redirect("store_issue_stock")

        stock = Stock.objects.select_for_update().filter(
            product_id=product_id,
            department=store
        ).first()

        if not stock:
            messages.error(request, "Item does not exist in store stock.")
            return redirect("store_issue_stock")

        if stock.quantity < quantity:
            messages.error(request, "Insufficient stock available.")
            return redirect("store_issue_stock")

        to_department = get_object_or_404(
            Department,
            pk=department_id,
            hotel=store.hotel,
        )

        if to_department == store:
            messages.error(request, "Cannot issue to same department.")
            return redirect("store_issue_stock")

        if stock.product.hotel_id != store.hotel_id:
            raise PermissionDenied("The product must belong to your hotel's inventory.")

        transfer = StockTransfer.objects.create(
            product=stock.product,
            from_department=store,
            to_department=to_department,
            quantity=quantity,
            created_by=request.user,
            note=note,
        )

        transfer.execute()

        messages.success(request, "Stock issued successfully.")
        return redirect("store_issue_stock")

    return render(
        request,
        "store/issue_stock.html",
        {
            "stocks": stocks,
            "departments": departments,
        }
    )

@role_required("STORE")
def store_issue_history(request):
    store = request.user.department
    if not store or store.department_type != "STORE":
        raise PermissionDenied("This account is not assigned to the Store department.")

    movements = StockMovement.objects.filter(
        movement_type="TRANSFER",
        from_department=store,
    )

    date_from = request.GET.get("from", "").strip()
    date_to = request.GET.get("to", "").strip()
    department_id = request.GET.get("department", "").strip()
    user_id = request.GET.get("user", "").strip()
    search = request.GET.get("q", "").strip()
    sort = request.GET.get("sort", "-date")

    if date_from:
        movements = movements.filter(created_at__date__gte=date_from)
    if date_to:
        movements = movements.filter(created_at__date__lte=date_to)
    if department_id:
        movements = movements.filter(to_department_id=department_id)
    if user_id:
        movements = movements.filter(created_by_id=user_id)
    if search:
        movements = movements.filter(
            Q(product__name__icontains=search)
            | Q(product__sku__icontains=search)
            | Q(reference__icontains=search)
            | Q(to_department__name__icontains=search)
            | Q(created_by__username__icontains=search)
        )

    allowed_sorts = {
        "date": "created_at",
        "-date": "-created_at",
        "product": "product__name",
        "-product": "-product__name",
        "quantity": "quantity",
        "-quantity": "-quantity",
        "department": "to_department__name",
        "-department": "-to_department__name",
        "user": "created_by__username",
        "-user": "-created_by__username",
    }
    movements = movements.select_related(
        "product", "to_department", "created_by"
    ).order_by(allowed_sorts.get(sort, "-created_at"))

    # Derive filter options from this Store's own transfer history.
    transfer_history = StockMovement.objects.filter(
        movement_type="TRANSFER", from_department=store
    )
    departments = Department.objects.filter(
        pk__in=transfer_history.values("to_department_id"),
        hotel=store.hotel,
    ).order_by("name")
    users = request.user.__class__.objects.filter(
        pk__in=transfer_history.values("created_by_id")
    ).order_by("username")

    return render(request, "store/issue_history.html", {
        "movements": movements,
        "date_from": date_from,
        "date_to": date_to,
        "selected_department": department_id,
        "selected_user": user_id,
        "search": search,
        "departments": departments,
        "users": users,
        "current_sort": sort,
        "result_count": movements.count(),
    })


@role_required("STORE")
def store_receive_history(request):
    """Keep old bookmarks working while directing users to unified Receiving."""
    return redirect("/store/receiving/?tab=history")


@role_required("STORE")
@require_POST
@transaction.atomic
def issue_request_item(request, item_id):
    store = request.user.department

    # Lock the request line before calculating the remaining quantity so
    # two simultaneous issue attempts cannot both fulfil the same quantity.
    item = get_object_or_404(
        IngredientRestockItem.objects
        .select_for_update()
        .select_related(
            "request",
            "request__requested_by",
            "request__requested_by__department",
            "ingredient",
        ),
        pk=item_id,
        source="STORE",
        request__requested_by__department__hotel=store.hotel,
        ingredient__hotel=store.hotel,
    )
    req = item.request

    # Lock and refresh the request status as part of the same transaction.
    req = req.__class__.objects.select_for_update().get(pk=req.pk)
    if req.status not in ["APPROVED", "PARTIALLY_ISSUED"]:
        messages.error(request, "Request not approved for issuing.")
        return redirect("store_ingredient_requests")

    destination = req.requested_by.department
    if not destination or destination.hotel_id != store.hotel_id:
        raise PermissionDenied("The request destination must belong to this hotel.")

    stock = Stock.objects.select_for_update().filter(
        product=item.ingredient,
        department=store,
    ).first()

    if not stock or stock.quantity <= 0:
        messages.error(request, "No stock available.")
        return redirect("store_ingredient_requests")

    # Sum as Decimal and never issue more than the remaining request quantity.
    total_issued = sum(
        (Decimal(str(t.quantity)) for t in item.transfers.all()),
        Decimal("0.000"),
    )
    remaining = Decimal(str(item.quantity)) - total_issued

    if remaining <= 0:
        messages.info(request, "Already fully issued.")
        return redirect("store_ingredient_requests")

    issue_quantity = min(Decimal(str(stock.quantity)), remaining)
    if issue_quantity <= 0:
        messages.error(request, "No positive quantity remains to issue.")
        return redirect("store_ingredient_requests")

    transfer = StockTransfer.objects.create(
        product=item.ingredient,
        from_department=store,
        to_department=destination,
        quantity=issue_quantity,
        created_by=request.user,
        ingredient_request_item=item,
    )

    transfer.execute()

    messages.success(
        request,
        f"Issued {issue_quantity} of {item.ingredient.name}"
    )

    return redirect("store_ingredient_requests")


from kitchen.models import IngredientRestockRequest
from inventory.models import Stock

@role_required("STORE")
def store_ingredient_requests(request):
    store = request.user.department
    hotel = store.hotel

    requests = (
        IngredientRestockRequest.objects
        .filter(
            status__in=["APPROVED", "PARTIALLY_ISSUED"],
            requested_by__department__hotel=hotel
        )
        .prefetch_related("items__ingredient", "items__transfers")
        .order_by("-created_at")
    )

    for req in requests:
        # attach only STORE items explicitly
        store_items = []

        for item in req.items.filter(source="STORE"):
            total_issued = sum(
                t.quantity for t in item.transfers.all()
            )

            item.total_issued = total_issued
            item.remaining = max(item.quantity - total_issued, 0)

            store_items.append(item)

        # attach computed list to request
        req.store_items = store_items

    return render(
        request,
        "store/ingredient_requests.html",
        {"requests": requests}
    )


@role_required("STORE")
def stock_request_detail(request, pk):
    req = get_object_or_404(
        LowStockRequest,
        pk=pk,
        department=request.user.department,
        requested_by=request.user
    )

    return render(
        request,
        "store/request_detail.html",
        {"request_obj": req}
    )


@role_required("STORE", "ADMIN")
def stock_movement_log(request):

    # --------------------------------------------------------
    # ACCESSIBLE HOTELS
    # --------------------------------------------------------

    hotels = get_user_hotels(
        request.user
    )

    if not hotels.exists():
        raise PermissionDenied

    # --------------------------------------------------------
    # BASE MOVEMENT QUERY
    #
    # STORE:
    #     Only movements involving its own Store department.
    #
    # MANAGEMENT:
    #     Movements involving departments in accessible hotels.
    # --------------------------------------------------------

    if request.user.role == "STORE":

        department = request.user.department

        if not department:
            raise PermissionDenied(
                "You are not assigned to a department."
            )

        movements = StockMovement.objects.filter(
            models.Q(
                from_department=department
            )
            |
            models.Q(
                to_department=department
            )
        )

    else:

        movements = StockMovement.objects.filter(
            models.Q(
                from_department__hotel__in=hotels
            )
            |
            models.Q(
                to_department__hotel__in=hotels
            )
        )

    # --------------------------------------------------------
    # SEARCH
    # --------------------------------------------------------

    search = request.GET.get(
        "search",
        "",
    ).strip()

    if search:

        movements = movements.filter(
            Q(product__name__icontains=search)
            |
            Q(product__sku__icontains=search)
            |
            Q(reference__icontains=search)
            |
            Q(from_department__name__icontains=search)
            |
            Q(to_department__name__icontains=search)
            |
            Q(created_by__username__icontains=search)
        )

    # --------------------------------------------------------
    # DATE FILTER
    # --------------------------------------------------------

    date_from = request.GET.get(
        "from",
        "",
    ).strip()

    date_to = request.GET.get(
        "to",
        "",
    ).strip()

    if date_from:

        movements = movements.filter(
            created_at__date__gte=date_from
        )

    if date_to:

        movements = movements.filter(
            created_at__date__lte=date_to
        )

    # --------------------------------------------------------
    # MOVEMENT TYPE
    # --------------------------------------------------------

    movement_type = request.GET.get(
        "type",
        "",
    ).strip()

    if movement_type in (
        "IN",
        "OUT",
        "TRANSFER",
    ):

        movements = movements.filter(
            movement_type=movement_type
        )

    # --------------------------------------------------------
    # SORTING
    # --------------------------------------------------------

    sort = request.GET.get(
        "sort",
        "-date",
    ).strip()

    allowed_sorts = {
        "-date": "-created_at",
        "date": "created_at",

        "product": "product__name",
        "-product": "-product__name",

        "quantity": "quantity",
        "-quantity": "-quantity",

        "type": "movement_type",
        "-type": "-movement_type",
    }

    order_by = allowed_sorts.get(
        sort,
        "-created_at",
    )

    movements = list(
        movements
        .select_related(
            "product",
            "from_department",
            "from_department__hotel",
            "to_department",
            "to_department__hotel",
            "created_by",
        )
        .order_by(
            order_by,
            "-id",
        )
    )

    # Receipt movements use references such as PO-6-REC-6.
    # Resolve the actual PO primary key separately so templates never
    # pass the full receipt reference (6-REC-6) to the integer URL.
    purchase_order_ids = set()
    for movement in movements:
        movement.purchase_order_id = None
        reference = movement.reference or ""
        if movement.movement_type == "IN" and reference.startswith("PO-"):
            po_token = reference[3:].split("-", 1)[0]
            if po_token.isdigit():
                purchase_order_ids.add(int(po_token))
                movement.purchase_order_id = int(po_token)

    valid_purchase_order_ids = set(
        PurchaseOrder.objects.filter(
            pk__in=purchase_order_ids,
            department__hotel__in=hotels,
        ).values_list("pk", flat=True)
    )
    for movement in movements:
        if movement.purchase_order_id not in valid_purchase_order_ids:
            movement.purchase_order_id = None

    return render(
        request,
        "store/stock_movement_log.html",
        {
            "movements": movements,

            "search": search,
            "date_from": date_from,
            "date_to": date_to,
            "movement_type": movement_type,
            "current_sort": sort,
        }
    )

@role_required("STORE", "ADMIN")
def transfer_detail(request, pk):
    hotels = get_user_hotels(request.user)

    if not hotels.exists():
        raise PermissionDenied

    transfers = StockTransfer.objects.select_related(
        "product",
        "from_department",
        "from_department__hotel",
        "to_department",
        "to_department__hotel",
        "created_by",
    )

    if request.user.role == "STORE":
        store = request.user.department
        if not store or store.department_type != "STORE":
            raise PermissionDenied(
                "You are not assigned to the Store department."
            )
        transfers = transfers.filter(
            models.Q(from_department=store)
            | models.Q(to_department=store)
        )
    else:
        transfers = transfers.filter(
            models.Q(from_department__hotel__in=hotels)
            | models.Q(to_department__hotel__in=hotels)
        )

    transfer = get_object_or_404(transfers, pk=pk)

    return render(
        request,
        "store/transfer_detail.html",
        {"transfer": transfer}
    )

@role_required("STORE", "ADMIN")
def daily_stock_report(request):
    today = now().date()

    date_from = request.GET.get("from", today)
    date_to = request.GET.get("to", today)

    hotel = get_user_hotels(request.user)
    movements = StockMovement.objects.filter(
        created_at__date__range=[date_from, date_to]
    )

    if hotel:
        movements = movements.filter(
            models.Q(from_department__hotel=hotel) |
            models.Q(to_department__hotel=hotel)
        )

    return render(
        request,
        "reports/daily_stock_report.html",
        {
            "movements": movements,
            "date_from": date_from,
            "date_to": date_to,
        }
    )

# ============================================================
