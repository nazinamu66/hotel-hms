from django.contrib import messages
from django.shortcuts import render, redirect, get_object_or_404
from django.http import JsonResponse
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.forms import formset_factory
from decimal import Decimal, InvalidOperation
from datetime import date, timedelta
from accounts.services.access import (
    get_accessible_hotels,)

from django.core.exceptions import ValidationError

from accounts.decorators import role_required

from inventory.models import (
    Stock,
    Department,
    Product,
    Supplier,
    StockMovement,
    StockCostLayer,
    StockMovementCostAllocation,
    StockTransfer,
    stock_out,
    transfer_stock,
)

from .models import (
    Recipe,
    RecipeItem,
    RecipeVersion,
    RecipeVersionItem,
    ProductionBatch,
    IngredientRestockRequest,
    IngredientRestockItem,
    DirectPurchase,
    DirectPurchaseItem,
    KitchenTicket,
    KitchenTicketItem,
    KitchenSpoilageRecord,
    IngredientPreparationBatch,
    PreparedIngredientStock,
    KitchenRestaurantTransfer,
    KitchenStorageLocation,
    KitchenShiftHandover,
    KitchenShiftHandoverLine,
    KitchenRestrictedStockRecord,
    KitchenRestrictedStockLayer,
    StaffFoodProduction,
    MealCombination,
    MealCombinationComponent,
)

from kitchen.services.preparation import prepare_raw_ingredient
from .forms import IngredientPreparationForm, AdditionalPreparationIngredientFormSet

from .forms import (
    ProductionBatchForm,
    IngredientUsageForm,
    RecipeItemForm,
    RecipeForm,
    IngredientRestockRequestForm,
    IngredientRestockItemFormSet,
    StaffFoodProductionForm,
    StaffFoodIngredientForm,
    MealCombinationSetupForm,
)

from django.contrib.auth import get_user_model
User = get_user_model()
    
@role_required("KITCHEN", "MANAGER", "ADMIN", "DIRECTOR")
def kitchen_ingredient_requests(request):
    requests = (
        IngredientRestockRequest.objects
        .filter(requested_by=request.user)
        .prefetch_related("items__ingredient")
        .select_related("direct_purchase")  # 🔥 updated
        .order_by("-created_at")
    )

    return render(
        request,
        "kitchen/ingredients/requests.html",
        {"requests": requests}
    )

@role_required("MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR")
@require_POST
@transaction.atomic
def direct_purchase_update(request, pk):
    hotels = get_accessible_hotels(request.user)
    dp = get_object_or_404(
        DirectPurchase.objects.select_for_update().select_related("supplier"),
        pk=pk,
        status="APPROVED",
        supplier__hotel__in=hotels,
    )

    items = list(dp.items.select_for_update().all())
    if not items:
        messages.error(request, "This direct purchase has no items.")
        return redirect("direct_purchase_detail", pk=dp.pk)

    total = Decimal("0.00")
    for item in items:
        raw_cost = request.POST.get(f"cost_{item.pk}", "").strip()
        try:
            cost = Decimal(raw_cost)
        except (InvalidOperation, TypeError):
            messages.error(request, f"Enter a valid unit cost for {item.product.name}.")
            return redirect("direct_purchase_detail", pk=dp.pk)

        if not cost.is_finite() or cost < 0:
            messages.error(request, f"Unit cost for {item.product.name} cannot be negative.")
            return redirect("direct_purchase_detail", pk=dp.pk)

        item.unit_cost = cost
        item.save(update_fields=["unit_cost"])
        total += item.total_cost

    # The current model workflow is APPROVED -> PAID -> RECEIVED.
    # Do not write the removed PURCHASED/vendor_name/purchased_at fields.
    dp.total_cost = total
    dp.save(update_fields=["total_cost"])

    messages.success(request, "Direct purchase costs recorded.")
    return redirect("direct_purchase_detail", pk=dp.pk)


@role_required("MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR")
def manager_ingredient_requests(request):
    hotels = get_accessible_hotels(request.user)
    requests = (
        IngredientRestockRequest.objects
        .filter(requested_by__department__hotel__in=hotels)
        .exclude(status="APPROVED", direct_purchase__isnull=False)
        .prefetch_related("items__ingredient")
        .select_related("requested_by", "requested_by__department", "direct_purchase")
        .order_by("-created_at")
    )

    # ----------------------------
    # SEARCH
    # ----------------------------
    search = request.GET.get("q", "").strip()

    if search:
        requests = requests.filter(
            Q(requested_by__username__icontains=search)
            | Q(requested_by__first_name__icontains=search)
            | Q(requested_by__last_name__icontains=search)
            | Q(items__ingredient__name__icontains=search)
        ).distinct()

    # ----------------------------
    # STATUS FILTER
    # ----------------------------
    status = request.GET.get("status", "").strip()

    if status:
        requests = requests.filter(status=status)

    # ----------------------------
    # SOURCE FILTER
    # ----------------------------
    source = request.GET.get("source", "").strip()

    if source:
        requests = requests.filter(items__source=source).distinct()

    # ----------------------------
    # SUMMARY COUNTS
    # ----------------------------
    all_requests = IngredientRestockRequest.objects.filter(requested_by__department__hotel__in=hotels)

    total_count = all_requests.count()
    pending_count = all_requests.filter(status="PENDING").count()
    approved_count = all_requests.filter(status="APPROVED").count()
    rejected_count = all_requests.filter(status="REJECTED").count()

    return render(
        request,
        "kitchen/manager/ingredient_requests.html",
        {
            "requests": requests,
            "search": search,
            "status": status,
            "source": source,
            "total_count": total_count,
            "pending_count": pending_count,
            "approved_count": approved_count,
            "rejected_count": rejected_count,
        },
    )


@role_required("KITCHEN", "MANAGER", "ADMIN", "DIRECTOR")
@transaction.atomic
def kitchen_ingredient_request_create(request):

    if request.user.role == "KITCHEN" and (
        not request.user.department
        or request.user.department.department_type != "KITCHEN"
    ):
        raise PermissionDenied("Kitchen staff must be assigned to a Kitchen department.")

    if request.method == "POST":
        # Validate the request and all line items before persisting anything.
        # Invalid submissions must not leave empty/orphaned requests behind.
        req = IngredientRestockRequest(
            requested_by=request.user,
            note=request.POST.get("note", ""),
        )
        formset = IngredientRestockItemFormSet(
            request.POST,
            instance=req,
            prefix="items",
        )

        if formset.is_valid():
            req.save()
            formset.instance = req
            formset.save()
            messages.success(request, "Ingredient request submitted.")
            return redirect("kitchen_ingredient_requests")

        request_form = IngredientRestockRequestForm(
            initial={"note": request.POST.get("note", "")}
        )
    else:
        req = IngredientRestockRequest(requested_by=request.user)
        formset = IngredientRestockItemFormSet(instance=req, prefix="items")
        request_form = IngredientRestockRequestForm()

    return render(
        request,
        "kitchen/ingredients/request_create.html",
        {
            "formset": formset,
            "request_form": request_form,
        }
    )


@role_required("KITCHEN", "MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR", "ACCOUNTANT")
@transaction.atomic
def kitchen_ingredient_request_detail(request, pk):
    hotels = get_accessible_hotels(request.user)
    req = get_object_or_404(
        IngredientRestockRequest.objects.select_for_update().select_related(
            "requested_by", "requested_by__department", "requested_by__hotel",
        ).prefetch_related("items__ingredient").filter(
            Q(requested_by__hotel__in=hotels)
            | Q(requested_by__department__hotel__in=hotels)
        ),
        pk=pk,
    )

    is_manager = request.user.role in {"MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR"}
    is_kitchen = request.user.role == "KITCHEN"

    if is_kitchen and req.requested_by_id != request.user.id:
        raise PermissionDenied

    requester_hotel_id = None
    if req.requested_by and req.requested_by.department_id:
        requester_hotel_id = req.requested_by.department.hotel_id
    elif req.requested_by:
        requester_hotel_id = req.requested_by.hotel_id

    if request.method == "POST" and is_kitchen:
        if request.POST.get("action") != "create_draft":
            raise PermissionDenied
        if req.status != "PENDING" or not req.has_direct_items():
            messages.error(request, "Only a pending direct-purchase request can create a draft PO.")
            return redirect(request.path)
        if getattr(req, "direct_purchase", None):
            messages.error(request, "A draft or existing purchase order already exists for this request.")
            return redirect(request.path)
        if not requester_hotel_id:
            raise PermissionDenied("The requester must belong to a hotel.")

        supplier = get_object_or_404(
            Supplier,
            pk=request.POST.get("supplier", "").strip(),
            hotel_id=requester_hotel_id,
            hotel__in=hotels,
            is_active=True,
        )
        purchase_items = list(
            req.items.select_related("ingredient").filter(source="DIRECT")
        )
        validated_costs = []
        for item in purchase_items:
            raw_cost = request.POST.get(f"cost_{item.pk}", "").strip()
            raw_purchase_quantity = request.POST.get(f"purchase_quantity_{item.pk}", "").strip()
            try:
                purchase_unit_cost = Decimal(raw_cost)
                purchase_quantity = Decimal(raw_purchase_quantity)
            except (InvalidOperation, TypeError, ValueError):
                messages.error(request, f"Enter a valid purchase quantity and unit price for {item.ingredient.name}.")
                return redirect(request.path)
            if (
                not purchase_unit_cost.is_finite() or purchase_unit_cost < 0
                or not purchase_quantity.is_finite() or purchase_quantity <= 0
            ):
                messages.error(request, f"Purchase quantity must be positive and the price for {item.ingredient.name} must be non-negative.")
                return redirect(request.path)
            multiplier = Decimal(str(item.ingredient.unit_multiplier or 1))
            if multiplier < 1:
                messages.error(request, f"Purchase-unit conversion is not configured for {item.ingredient.name}.")
                return redirect(request.path)
            base_quantity = (purchase_quantity * multiplier).quantize(Decimal("0.001"))
            if base_quantity < item.quantity:
                messages.error(
                    request,
                    f"{purchase_quantity} {item.ingredient.purchase_unit or item.ingredient.base_unit} "
                    f"covers only {base_quantity} {item.ingredient.base_unit}; "
                    f"the request requires {item.quantity} {item.ingredient.base_unit}.",
                )
                return redirect(request.path)
            base_unit_cost = (purchase_unit_cost / multiplier).quantize(Decimal("0.0001"))
            validated_costs.append((
                item, purchase_quantity, purchase_unit_cost,
                base_quantity, base_unit_cost, multiplier,
                item.ingredient.purchase_unit or item.ingredient.base_unit,
            ))

        draft = DirectPurchase.objects.create(
            ingredient_request=req,
            supplier=supplier,
            requested_by=request.user,
            status="DRAFT",
            note=request.POST.get("purchase_note", "").strip(),
        )
        total = Decimal("0.00")
        for item, purchase_quantity, purchase_unit_cost, base_quantity, base_unit_cost, multiplier, purchase_unit in validated_costs:
            purchase_item = DirectPurchaseItem.objects.create(
                purchase=draft,
                product=item.ingredient,
                purchase_quantity=purchase_quantity,
                purchase_unit=purchase_unit,
                purchase_unit_multiplier=multiplier,
                purchase_unit_cost=purchase_unit_cost,
                quantity=base_quantity,
                unit_cost=base_unit_cost,
            )
            total += purchase_item.total_cost
        draft.total_cost = total.quantize(Decimal("0.01"))
        draft.save(update_fields=["total_cost"])
        messages.success(request, f"Draft purchase order DP-{draft.pk} created. It is awaiting management approval.")
        return redirect("direct_purchase_detail", pk=draft.pk)

    if request.method == "POST" and is_manager:
        if req.status != "PENDING":
            messages.warning(request, "This request is already processed.")
            return redirect(request.path)

        action = request.POST.get("action", "").strip()
        note = request.POST.get("manager_note", "").strip()

        if action == "reject":
            draft = getattr(req, "direct_purchase", None)
            if draft and draft.status == "DRAFT":
                draft.status = "REJECTED"
                draft.note = note or draft.note
                draft.save(update_fields=["status", "note"])
            req.status = "REJECTED"
            req.note = note
            req.approved_by = request.user
            req.save(update_fields=["status", "note", "approved_by"])
            messages.info(request, "Ingredient request rejected.")
            return redirect("manager_ingredient_requests")

        if action != "approve":
            messages.error(request, "Choose a valid approval action.")
            return redirect(request.path)

        items = list(req.items.select_related("ingredient"))
        if not items:
            messages.error(request, "This request has no ingredient items.")
            return redirect(request.path)
        if (
            not requester_hotel_id
            or any(item.ingredient.hotel_id != requester_hotel_id for item in items)
        ):
            raise PermissionDenied("The request contains ingredients outside the requester's hotel.")
        if req.requested_by_id == request.user.pk:
            raise PermissionDenied("A requester cannot approve their own ingredient request.")

        if req.has_direct_items():
            draft = getattr(req, "direct_purchase", None)
            if draft:
                if draft.status != "DRAFT":
                    messages.error(request, "The linked purchase order is no longer awaiting approval.")
                    return redirect(request.path)
                draft.status = "APPROVED"
                draft.approved_by = request.user
                draft.approved_at = timezone.now()
                draft.note = note or draft.note
                draft.save(update_fields=["status", "approved_by", "approved_at", "note"])
            else:
                # Backward compatibility for older requests that predate
                # requester-created draft purchase orders.
                supplier_id = request.POST.get("supplier", "").strip()
                if not supplier_id:
                    messages.error(request, "Supplier is required for this legacy direct-purchase request.")
                    return redirect(request.path)
                supplier = get_object_or_404(
                    Supplier,
                    pk=supplier_id,
                    hotel_id=requester_hotel_id,
                    hotel__in=hotels,
                    is_active=True,
                )
                purchase_items = [item for item in items if item.source == "DIRECT"]
                validated_costs = []
                for item in purchase_items:
                    raw_cost = request.POST.get(f"cost_{item.pk}", "0").strip()
                    raw_purchase_quantity = request.POST.get(f"purchase_quantity_{item.pk}", "").strip()
                    try:
                        purchase_unit_cost = Decimal(raw_cost)
                        purchase_quantity = Decimal(raw_purchase_quantity)
                    except (InvalidOperation, TypeError, ValueError):
                        messages.error(request, f"Enter a valid purchase quantity and unit price for {item.ingredient.name}.")
                        return redirect(request.path)
                    if (
                        not purchase_unit_cost.is_finite() or purchase_unit_cost < 0
                        or not purchase_quantity.is_finite() or purchase_quantity <= 0
                    ):
                        messages.error(request, f"Purchase quantity must be positive and the price for {item.ingredient.name} must be non-negative.")
                        return redirect(request.path)
                    multiplier = Decimal(str(item.ingredient.unit_multiplier or 1))
                    if multiplier < 1:
                        messages.error(request, f"Purchase-unit conversion is not configured for {item.ingredient.name}.")
                        return redirect(request.path)
                    base_quantity = (purchase_quantity * multiplier).quantize(Decimal("0.001"))
                    if base_quantity < item.quantity:
                        messages.error(
                            request,
                            f"{purchase_quantity} {item.ingredient.purchase_unit or item.ingredient.base_unit} "
                            f"covers only {base_quantity} {item.ingredient.base_unit}; "
                            f"the request requires {item.quantity} {item.ingredient.base_unit}.",
                        )
                        return redirect(request.path)
                    base_unit_cost = (purchase_unit_cost / multiplier).quantize(Decimal("0.0001"))
                    validated_costs.append((
                        item, purchase_quantity, purchase_unit_cost,
                        base_quantity, base_unit_cost, multiplier,
                        item.ingredient.purchase_unit or item.ingredient.base_unit,
                    ))

                draft = DirectPurchase.objects.create(
                    ingredient_request=req,
                    supplier=supplier,
                    requested_by=req.requested_by,
                    approved_by=request.user,
                    status="APPROVED",
                    note=note,
                    approved_at=timezone.now(),
                )
                total = Decimal("0.00")
                for item, purchase_quantity, purchase_unit_cost, base_quantity, base_unit_cost, multiplier, purchase_unit in validated_costs:
                    purchase_item = DirectPurchaseItem.objects.create(
                        purchase=draft,
                        product=item.ingredient,
                        purchase_quantity=purchase_quantity,
                        purchase_unit=purchase_unit,
                        purchase_unit_multiplier=multiplier,
                        purchase_unit_cost=purchase_unit_cost,
                        quantity=base_quantity,
                        unit_cost=base_unit_cost,
                    )
                    total += purchase_item.total_cost
                draft.total_cost = total.quantize(Decimal("0.01"))
                draft.save(update_fields=["total_cost"])

        req.status = "APPROVED"
        req.note = note
        req.approved_by = request.user
        req.save(update_fields=["status", "note", "approved_by"])
        messages.success(request, "Ingredient request approved.")
        if req.has_direct_items() and getattr(req, "direct_purchase", None):
            return redirect("direct_purchase_detail", pk=req.direct_purchase.pk)
        return redirect("manager_ingredient_requests")

    return render(
        request,
        "kitchen/ingredients/request_detail.html",
        {
            "request_obj": req,
            "is_manager": is_manager,
            "is_kitchen": is_kitchen,
            "has_direct_items": req.has_direct_items(),
            "suppliers": Supplier.objects.filter(
                hotel__in=hotels, is_active=True
            ).order_by("name"),
        },
    )

@role_required("KITCHEN")
@require_POST
def kitchen_confirm_direct_ingredients(request, pk):
    hotels = get_accessible_hotels(request.user)
    req = get_object_or_404(
        IngredientRestockRequest.objects.select_related(
            "requested_by", "requested_by__hotel", "requested_by__department",
        ).filter(
            Q(requested_by__hotel__in=hotels)
            | Q(requested_by__department__hotel__in=hotels)
        ),
        pk=pk,
        requested_by=request.user,
    )

    # The OneToOneField's related_name is "direct_purchase".
    direct_purchase = getattr(req, "direct_purchase", None)
    if direct_purchase is None:
        messages.error(request, "Direct purchase not created yet.")
        return redirect("kitchen_ingredient_requests")

    return redirect("kitchen_incoming_deliveries")


@role_required("ACCOUNTANT", "CHIEF_ACCOUNTANT", "DIRECTOR", "ADMIN")
@require_POST
@transaction.atomic
def direct_purchase_pay(request, pk):
    messages.info(request, "Supplier payments are now recorded through Accounting → Supplier & Vendor Payments.")
    return redirect("accounting:supplier_payments")

    dp = get_object_or_404(
        DirectPurchase,
        pk=pk,
        status="APPROVED"
    )

    if request.method == "POST":
        dp.status = "PAID"
        dp.paid_by = request.user
        dp.paid_at = timezone.now()
        dp.payment_reference = request.POST.get("payment_reference", "")
        dp.save(update_fields=["status", "paid_by", "paid_at", "payment_reference"])

        messages.success(
            request,
            f"Direct Purchase #{dp.id} marked as PAID."
        )
        return redirect("direct_purchase_detail", pk=dp.pk)

    return render(
        request,
        "kitchen/direct_purchase/pay.html",
        {"dp": dp}
    )


@role_required("KITCHEN")
def kitchen_incoming_deliveries(request):
    """Kitchen-only queue for eligible regular and reconciled urgent purchases."""
    kitchen = request.user.department
    if not kitchen or kitchen.department_type != "KITCHEN":
        raise PermissionDenied("You must be assigned to a Kitchen department.")

    purchases = DirectPurchase.objects.filter(
        supplier__hotel__in=get_accessible_hotels(request.user),
        requested_by__department=kitchen,
    ).filter(
        Q(
            urgent_purchase=False,
            status__in=("APPROVED", "PAID", "PARTIALLY_RECEIVED"),
        )
        | Q(urgent_purchase=True, status="APPROVED")
    )

    # Kitchen staff see their own purchases. The Head Chef can coordinate
    # receiving for all eligible purchases requested by this Kitchen.
    if not request.user.is_department_head:
        purchases = purchases.filter(requested_by=request.user)

    purchases = (
        purchases.select_related("supplier", "ingredient_request", "requested_by")
        .prefetch_related("items__product")
        .order_by("-created_at")
    )
    return render(
        request,
        "kitchen/incoming_deliveries.html",
        {
            "purchases": purchases,
            "can_view_purchase_orders": request.user.is_department_head,
        },
    )


@role_required("KITCHEN")
def urgent_purchase_history(request):
    """History of urgent purchases submitted by the current kitchen head."""
    if not request.user.is_department_head:
        raise PermissionDenied("Only the Kitchen Department Head can view this register.")
    purchases = DirectPurchase.objects.filter(
        urgent_purchase=True, requested_by=request.user,
        supplier__hotel__in=get_accessible_hotels(request.user),
    ).select_related("supplier", "reconciled_by").prefetch_related("items__product").order_by("-created_at")
    return render(request, "kitchen/direct_purchase/urgent_history.html", {"purchases": purchases})


@role_required("KITCHEN")
def urgent_purchase_create(request):
    """Record an already-made urgent purchase for management reconciliation."""
    if not request.user.is_department_head:
        raise PermissionDenied("Only the Kitchen Department Head can record urgent purchases.")

    hotels = get_accessible_hotels(request.user)
    suppliers = Supplier.objects.filter(hotel__in=hotels, is_active=True).order_by("name")
    ingredients = Product.objects.filter(hotel__in=hotels, product_type="RAW", is_active=True).order_by("name") if hasattr(Product, "is_active") else Product.objects.filter(hotel__in=hotels, product_type="RAW").order_by("name")

    if request.method == "POST":
        supplier_id = request.POST.get("supplier", "")
        purchase_date = request.POST.get("purchase_date") or timezone.localdate().isoformat()
        payment_source = request.POST.get("payment_source", "")
        reason = request.POST.get("urgent_reason", "").strip()
        receipt_reference = request.POST.get("receipt_reference", "").strip()
        note = request.POST.get("note", "").strip()
        goods_received = request.POST.get("goods_already_received") == "on"
        try:
            supplier = suppliers.get(pk=supplier_id)
        except (Supplier.DoesNotExist, ValueError, TypeError):
            messages.error(request, "Select a valid supplier for this hotel.")
            return redirect("urgent_purchase_create")
        if payment_source not in {"HOTEL_FUNDS", "STAFF_FUNDS", "UNPAID"} or not reason:
            messages.error(request, "Choose a payment source and explain why the purchase was urgent.")
            return redirect("urgent_purchase_create")

        rows = []
        total = Decimal("0.00")
        index = 0
        while f"product_{index}" in request.POST:
            product_id = request.POST.get(f"product_{index}")
            quantity_raw = request.POST.get(f"quantity_{index}", "")
            cost_raw = request.POST.get(f"unit_cost_{index}", "")
            try:
                product = ingredients.get(pk=product_id)
                quantity = Decimal(quantity_raw)
                unit_cost = Decimal(cost_raw)
            except (Product.DoesNotExist, ValueError, TypeError, InvalidOperation):
                messages.error(request, f"Check ingredient, quantity, and unit cost on line {index + 1}.")
                return redirect("urgent_purchase_create")
            if not quantity.is_finite() or quantity <= 0 or not unit_cost.is_finite() or unit_cost < 0:
                messages.error(request, f"Line {index + 1} must have a positive quantity and a valid non-negative cost.")
                return redirect("urgent_purchase_create")
            multiplier = Decimal(str(product.unit_multiplier or 1))
            if multiplier < 1:
                messages.error(request, f"Purchase-unit conversion is not configured for {product.name}.")
                return redirect("urgent_purchase_create")
            # Persist quantity and FIFO unit cost in inventory base units.
            base_quantity = (quantity * multiplier).quantize(Decimal("0.001"))
            base_unit_cost = (unit_cost / multiplier).quantize(Decimal("0.0001"))
            rows.append((product, base_quantity, base_unit_cost))
            total += quantity * unit_cost
            index += 1

        if not rows:
            messages.error(request, "Add at least one ingredient to the urgent purchase.")
            return redirect("urgent_purchase_create")

        from datetime import date
        try:
            parsed_date = date.fromisoformat(purchase_date)
        except ValueError:
            messages.error(request, "Enter a valid purchase date.")
            return redirect("urgent_purchase_create")

        with transaction.atomic():
            purchase = DirectPurchase.objects.create(
                ingredient_request=None,
                supplier=supplier,
                requested_by=request.user,
                total_cost=total.quantize(Decimal("0.01")),
                status="RECONCILIATION_PENDING",
                note=note,
                purchase_date=parsed_date,
                payment_source=payment_source,
                receipt_reference=receipt_reference,
                urgent_reason=reason,
                urgent_purchase=True,
                goods_already_received=goods_received,
            )
            DirectPurchaseItem.objects.bulk_create([
                DirectPurchaseItem(purchase=purchase, product=product, quantity=quantity, unit_cost=cost)
                for product, quantity, cost in rows
            ])
        messages.success(request, f"Urgent purchase DP-{purchase.pk} submitted for reconciliation. No stock or accounting entries have been posted yet.")
        return redirect("urgent_purchase_history")

    return render(request, "kitchen/direct_purchase/urgent_create.html", {
        "suppliers": suppliers,
        "ingredients": ingredients,
        "today": timezone.localdate().isoformat(),
    })


@role_required("MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR", "ACCOUNTANT", "CHIEF_ACCOUNTANT")
@require_POST
@transaction.atomic
def urgent_purchase_reconcile(request, pk):
    """Approve or reject an urgent purchase; this action does not post payment or accounting."""
    purchase = get_object_or_404(
        DirectPurchase.objects.select_for_update().select_related("supplier"),
        pk=pk,
        urgent_purchase=True,
        supplier__hotel__in=get_accessible_hotels(request.user),
    )
    if purchase.status != "RECONCILIATION_PENDING":
        messages.error(request, "Only purchases awaiting reconciliation can be reviewed.")
        return redirect("urgent_purchase_review")

    decision = request.POST.get("decision", "").strip().upper()
    note = request.POST.get("reconciliation_note", "").strip()
    if decision not in {"APPROVE", "REJECT"}:
        messages.error(request, "Choose approve or reject.")
        return redirect("urgent_purchase_review")
    if not note:
        messages.error(request, "A reconciliation note is required for the audit trail.")
        return redirect("urgent_purchase_review")
    if decision == "REJECT":
        purchase.status = "REJECTED"
        message = f"Urgent purchase DP-{purchase.pk} rejected."
    else:
        # Approval authorizes receipt processing only. Supplier payment,
        # reimbursement and journal posting remain separate controls.
        purchase.status = "APPROVED"
        purchase.approved_at = timezone.now()
        message = f"Urgent purchase DP-{purchase.pk} approved for controlled receiving."
    purchase.reconciliation_note = note
    purchase.reconciled_by = request.user
    purchase.reconciled_at = timezone.now()
    purchase.save(update_fields=[
        "status", "approved_at", "reconciliation_note", "reconciled_by", "reconciled_at"
    ])
    messages.success(request, message)
    return redirect("urgent_purchase_review")


@role_required("MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR", "ACCOUNTANT", "CHIEF_ACCOUNTANT")
def urgent_purchase_review(request):
    purchases = DirectPurchase.objects.filter(
        urgent_purchase=True,
        supplier__hotel__in=get_accessible_hotels(request.user),
    ).select_related("supplier", "requested_by").prefetch_related("items__product").order_by("-created_at")
    return render(request, "kitchen/direct_purchase/urgent_review.html", {"purchases": purchases})


@role_required("MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR", "ACCOUNTANT", "CHIEF_ACCOUNTANT")
def direct_purchase_list(request):
    from maintenance.models import MaintenanceDirectPurchaseRequest

    hotels = get_accessible_hotels(request.user)
    qs = DirectPurchase.objects.select_related(
        "supplier", "requested_by", "supplier__hotel"
    ).filter(supplier__hotel__in=hotels).order_by("-created_at")

    from django.db.models import Sum, F, DecimalField, ExpressionWrapper
    purchases = qs.annotate(
        computed_total=Sum(
            ExpressionWrapper(
                F("items__quantity") * F("items__unit_cost"),
                output_field=DecimalField()
            )
        )
    )

    maintenance_requests = MaintenanceDirectPurchaseRequest.objects.filter(
        Q(ticket__room__hotel__in=hotels) | Q(ticket__location__hotel__in=hotels)
    ).select_related(
        "ticket", "ticket__room", "ticket__location", "product",
        "requested_by", "purchase_order",
    ).order_by("-created_at")

    if request.user.role == "KITCHEN":
        purchases = purchases.filter(requested_by=request.user)
        maintenance_requests = maintenance_requests.none()

    return render(
        request,
        "kitchen/direct_purchase/list.html",
        {
            "purchases": purchases,
            "maintenance_requests": maintenance_requests,
            "maintenance_pending_count": maintenance_requests.filter(status="PENDING").count(),
        }
    )

@role_required("KITCHEN", "MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR")
def recipe_ingredients_api(request, recipe_id):
    hotels = get_accessible_hotels(request.user)
    recipe = get_object_or_404(
        Recipe.objects.select_related("product"),
        id=recipe_id,
        product__hotel__in=hotels,
    )
    try:
        qty = Decimal(request.GET.get("qty", "1"))
    except (ArithmeticError, ValueError):
        return JsonResponse({"error": "Invalid quantity."}, status=400)
    if not qty.is_finite() or qty <= 0 or qty > Decimal("10000"):
        return JsonResponse({"error": "Quantity must be positive and within the allowed range."}, status=400)

    # Event production must load the exact recipe snapshot agreed for
    # that event, even if a newer version has since become active.
    event_line_id = request.GET.get("event_line", "").strip()
    if event_line_id:
        from billing.models import EventOrderLine
        event_line = get_object_or_404(
            EventOrderLine.objects.select_related("event", "recipe_version"),
            pk=event_line_id,
            event__hotel__in=hotels,
            event__status="RELEASED",
            line_type="FOOD",
            recipe=recipe,
        )
        version = event_line.recipe_version
        if not version or version.recipe_id != recipe.pk:
            return JsonResponse({"error": "This event has no valid agreed recipe snapshot."}, status=409)
    else:
        version = recipe.active_version

    allowed_statuses = ("APPROVED", "SUPERSEDED") if event_line_id else ("APPROVED",)
    if not version or version.status not in allowed_statuses:
        return JsonResponse(
            {"error": "This food has no valid approved recipe version. Ask the Kitchen Head to approve one."},
            status=409,
        )

    data = [
        {
            "ingredient_id": item.ingredient.id,
            "ingredient": item.ingredient.name,
            "expected_quantity": float(item.quantity) * float(qty),
            "per_unit_quantity": float(item.quantity),
            "control_mode": item.control_mode,
            "unit": item.unit or item.ingredient.base_unit,
            "tolerance_percent": float(item.tolerance_percent),
        }
        for item in version.items.select_related("ingredient")
    ]

    return JsonResponse(data, safe=False)




@role_required("KITCHEN")
def kitchen_staff_food(request):
    """Record internal staff meals without creating saleable finished-food stock."""
    kitchen = _current_kitchen(request.user)
    recipes = (
        Recipe.objects.filter(
            product__hotel_id=kitchen.hotel_id,
            is_active=True,
            active_version__status="APPROVED",
            active_version__items__isnull=False,
        )
        .distinct()
        .order_by("name")
    )
    ingredients = Product.objects.filter(
        hotel_id=kitchen.hotel_id,
        product_type="RAW",
        is_active=True,
        departments=kitchen,
    ).order_by("name").distinct()

    IngredientFormSet = formset_factory(
        StaffFoodIngredientForm, extra=0, can_delete=True
    )
    if request.method == "POST":
        form = StaffFoodProductionForm(request.POST)
        form.fields["recipe"].queryset = recipes
        formset = IngredientFormSet(
            request.POST,
            prefix="ingredients",
            form_kwargs={"ingredient_queryset": ingredients},
        )

        if form.is_valid() and formset.is_valid():
            data = form.cleaned_data
            mode = data["mode"]
            entries = [
                {
                    "ingredient_id": row.cleaned_data["ingredient"].pk,
                    "actual_quantity": row.cleaned_data["actual_quantity"],
                    "variance_reason": row.cleaned_data.get("variance_reason", ""),
                    "unit": row.cleaned_data.get("unit", ""),
                }
                for row in formset.forms
                if row.cleaned_data and not row.cleaned_data.get("DELETE")
            ]
            if mode != "NO_MEAL" and not entries:
                form.add_error(None, "Add at least one ingredient used in the staff meal.")
            else:
                try:
                    with transaction.atomic():
                        recipe = data.get("recipe") if mode == "RECIPE" else None
                        version = recipe.active_version if recipe else None
                        production = StaffFoodProduction.objects.create(
                            department=kitchen,
                            production_date=data["production_date"],
                            meal_name=data.get("meal_name", "").strip(),
                            status="NOT_PREPARED" if mode == "NO_MEAL" else "PREPARED",
                            recipe=recipe,
                            recipe_version=version,
                            portions_prepared=data.get("portions_prepared") or 0,
                            portions_served=data.get("portions_served") or 0,
                            notes=data.get("notes", "").strip(),
                            recorded_by=request.user,
                        )
                        from kitchen.services.staff_food import execute_staff_food_production
                        execute_staff_food_production(
                            production=production,
                            ingredient_entries=entries,
                            user=request.user,
                        )
                        production.refresh_from_db()
                    if mode == "NO_MEAL":
                        messages.success(request, "No-staff-meal day recorded.")
                    else:
                        messages.success(
                            request,
                            f"Staff food recorded. FIFO ingredient cost: ₦{production.total_cost:,.2f}.",
                        )
                    return redirect("kitchen_staff_food")
                except ValidationError as exc:
                    for message in exc.messages:
                        form.add_error(None, message)
    else:
        form = StaffFoodProductionForm(initial={
            "production_date": timezone.localdate(),
            "mode": "MANUAL",
        })
        form.fields["recipe"].queryset = recipes
        formset = IngredientFormSet(
            prefix="ingredients",
            form_kwargs={"ingredient_queryset": ingredients},
        )

    history = (
        StaffFoodProduction.objects.filter(department=kitchen)
        .select_related("recorded_by", "recipe")
        .prefetch_related("ingredient_usages__ingredient")
        .order_by("-production_date", "-created_at")[:60]
    )
    return render(request, "kitchen/staff_food.html", {
        "form": form,
        "formset": formset,
        "history": history,
        "recipes": recipes,
        "ingredients": ingredients,
    })


@role_required("KITCHEN")
def kitchen_quick_production(request):
    from billing.models import EventOrderLine

    IngredientFormSet = formset_factory(IngredientUsageForm, extra=0)
    kitchen = _current_kitchen(request.user)
    event_lines = EventOrderLine.objects.filter(
        event__hotel_id=kitchen.hotel_id,
        event__status="RELEASED",
        line_type="FOOD",
        recipe__isnull=False,
    ).select_related("event", "recipe", "recipe_version").order_by("event__event_date", "event__service_time", "id")

    if request.method == "POST":
        batch_form = ProductionBatchForm(request.POST)
        batch_form.fields["event_order_line"].queryset = event_lines
        formset = IngredientFormSet(request.POST, prefix="ingredients")

        if batch_form.is_valid() and formset.is_valid():
            recipe = batch_form.cleaned_data["recipe"]
            qty = batch_form.cleaned_data["quantity_produced"]
            event_order_line = batch_form.cleaned_data.get("event_order_line")
            version = (
                event_order_line.recipe_version
                if event_order_line else recipe.active_version
            )

            if not version or version.recipe_id != recipe.pk or not version.items.exists():
                messages.error(request, f"{recipe.name} needs an approved recipe version with ingredients.")
                return redirect("kitchen_quick_production")

            # Do not trust ingredient IDs supplied by the browser. They must
            # exactly match the approved snapshot for this recipe.
            expected_ids = set(version.items.values_list("ingredient_id", flat=True))
            submitted_ids = [f.cleaned_data["ingredient_id"] for f in formset]
            if len(submitted_ids) != len(set(submitted_ids)) or set(submitted_ids) != expected_ids:
                messages.error(request, "Ingredient list changed or is incomplete. Reload the recipe and try again.")
                return redirect("kitchen_quick_production")

            actual_quantities = {
                str(f.cleaned_data["ingredient_id"]): {
                    "quantity": f.cleaned_data["actual_quantity"],
                    "reason": f.cleaned_data.get("variance_reason", ""),
                }
                for f in formset
            }
            strict_variances = []
            for item in version.items.select_related("ingredient"):
                entry = actual_quantities[str(item.ingredient_id)]
                actual = Decimal(str(entry["quantity"]))
                expected = Decimal(item.quantity) * Decimal(qty)
                if item.control_mode == "STRICT" and actual != expected:
                    reason = str(entry.get("reason", "")).strip()
                    if not reason:
                        messages.error(request, f"Provide a reason for the STRICT variance on {item.ingredient}.")
                        return redirect("kitchen_quick_production")
                    strict_variances.append(item.ingredient.name)

            batch = ProductionBatch.objects.create(
                recipe=recipe,
                recipe_version=version,
                quantity_produced=qty,
                produced_by=request.user,
                event_order_line=event_order_line,
            )
            try:
                batch.execute(actual_quantities=actual_quantities)
                messages.success(request, f"{qty} portions of {recipe.name} produced successfully.")
            except ValidationError as exc:
                if any("STRICT recipe requires exactly" in message for message in exc.messages) and strict_variances:
                    batch.override_status = "PENDING"
                    batch.pending_actual_quantities = {
                        ingredient_id: {
                            "quantity": str(entry["quantity"]),
                            "reason": str(entry.get("reason", "")),
                        }
                        for ingredient_id, entry in actual_quantities.items()
                    }
                    batch.override_requested_by = request.user
                    batch.override_reason = "; ".join(
                        f"{name}: {actual_quantities[str(item.ingredient_id)].get('reason', '').strip()}"
                        for item in version.items.select_related("ingredient")
                        if item.ingredient.name in strict_variances
                    )
                    batch.save(update_fields=[
                        "override_status", "pending_actual_quantities",
                        "override_requested_by", "override_reason",
                    ])
                    messages.warning(
                        request,
                        f"Production #{batch.pk} is awaiting manager approval for STRICT recipe variance. "
                        "No stock has been deducted yet."
                    )
                else:
                    messages.error(request, "Production failed: " + ", ".join(exc.messages))
                    batch.delete()
            return redirect("kitchen_quick_production")
        messages.error(request, "Invalid production data.")
    else:
        batch_form = ProductionBatchForm()
        batch_form.fields["event_order_line"].queryset = event_lines
        formset = IngredientFormSet(prefix="ingredients")

    return render(request, "kitchen/quick_production.html", {
        "batch_form": batch_form,
        "formset": formset,
    })


@role_required("MANAGER", "GENERAL_MANAGER", "DIRECTOR", "ADMIN")
def production_override_queue(request):
    hotels = get_accessible_hotels(request.user)
    pending_overrides = (
        ProductionBatch.objects
        .filter(
            override_status="PENDING",
            is_executed=False,
            recipe__product__hotel__in=hotels,
        )
        .select_related(
            "recipe", "recipe__product", "produced_by",
            "override_requested_by", "produced_by__department__hotel",
        )
        .order_by("created_at")
    )
    return render(
        request,
        "kitchen/production/override_queue.html",
        {"pending_overrides": pending_overrides},
    )


@role_required("MANAGER", "GENERAL_MANAGER", "DIRECTOR", "ADMIN")
@require_POST
@transaction.atomic
def production_override_approve(request, pk):
    hotels = get_accessible_hotels(request.user)
    batch = get_object_or_404(
        ProductionBatch.objects.select_for_update().select_related(
            "recipe__product", "recipe_version", "produced_by",
            "produced_by__department__hotel",
        ),
        pk=pk,
        override_status="PENDING",
        is_executed=False,
        recipe__product__hotel__in=hotels,
    )

    if batch.override_requested_by_id == request.user.pk or batch.produced_by_id == request.user.pk:
        messages.error(request, "You cannot approve your own production variance request.")
        return redirect("production_override_queue")

    if not batch.pending_actual_quantities:
        messages.error(request, "This request has no saved ingredient quantities.")
        return redirect("production_override_queue")

    batch.override_status = "APPROVED"
    batch.override_approved_by = request.user
    batch.override_approved_at = timezone.now()
    batch.save(update_fields=["override_status", "override_approved_by", "override_approved_at"])

    try:
        batch.execute(
            actual_quantities=batch.pending_actual_quantities,
            allow_strict_override=True,
        )
    except ValidationError as exc:
        # Atomic transaction ensures the approval and any stock/accounting
        # changes are rolled back together if execution cannot complete.
        batch.override_status = "PENDING"
        batch.override_approved_by = None
        batch.override_approved_at = None
        batch.save(update_fields=["override_status", "override_approved_by", "override_approved_at"])
        messages.error(request, "Approval could not be executed: " + ", ".join(exc.messages))
        return redirect("production_override_queue")

    messages.success(request, f"Production #{batch.pk} approved and completed.")
    return redirect("kitchen_production_detail", pk=batch.pk)


@role_required("MANAGER", "GENERAL_MANAGER", "DIRECTOR", "ADMIN")
@require_POST
@transaction.atomic
def production_override_reject(request, pk):
    hotels = get_accessible_hotels(request.user)
    batch = get_object_or_404(
        ProductionBatch.objects.select_for_update().select_related(
            "recipe__product", "produced_by"
        ),
        pk=pk,
        override_status="PENDING",
        is_executed=False,
        recipe__product__hotel__in=hotels,
    )
    if batch.override_requested_by_id == request.user.pk or batch.produced_by_id == request.user.pk:
        messages.error(request, "You cannot reject your own production variance request.")
        return redirect("production_override_queue")
    batch.override_status = "REJECTED"
    batch.override_rejected_by = request.user
    batch.override_rejected_at = timezone.now()
    batch.save(update_fields=["override_status", "override_rejected_by", "override_rejected_at"])
    messages.warning(request, f"Production #{batch.pk} variance request rejected. No stock was deducted.")
    return redirect("production_override_queue")



@role_required("KITCHEN", "MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR")
def kitchen_spoilage(request):
    """Record kitchen stock spoilage immediately and retain it for manager review."""
    kitchen = request.user.department
    is_kitchen_user = request.user.role == "KITCHEN"
    hotels = get_accessible_hotels(request.user)
    if is_kitchen_user and (not kitchen or kitchen.department_type != "KITCHEN"):
        raise PermissionDenied("You must be assigned to a Kitchen department.")
    if request.method == "POST" and not is_kitchen_user:
        raise PermissionDenied("Only Kitchen staff can record spoilage.")

    products = Product.objects.filter(
        hotel_id=kitchen.hotel_id if is_kitchen_user else None,
        product_type__in=("RAW", "FOOD", "SNACK"),
        is_active=True,
    ).order_by("name") if is_kitchen_user else Product.objects.filter(
        hotel__in=hotels,
        product_type__in=("RAW", "FOOD", "SNACK"),
        is_active=True,
    ).order_by("name")
    records = KitchenSpoilageRecord.objects.filter(
        department=kitchen,
    ).select_related("product", "recorded_by", "reviewed_by", "stock_movement") if is_kitchen_user else KitchenSpoilageRecord.objects.filter(
        department__hotel__in=hotels,
    ).select_related("product", "department", "recorded_by", "reviewed_by", "stock_movement")

    if request.method == "POST":
        try:
            product = products.get(pk=request.POST.get("product", ""))
        except (Product.DoesNotExist, ValueError, TypeError):
            messages.error(request, "Select a valid Kitchen ingredient, prepared food or snack.")
            return redirect("kitchen_spoilage")

        try:
            quantity = Decimal(request.POST.get("quantity", "").strip())
        except (InvalidOperation, TypeError, ValueError):
            messages.error(request, "Enter a valid spoilage quantity.")
            return redirect("kitchen_spoilage")
        if not quantity.is_finite() or quantity <= 0:
            messages.error(request, "Spoilage quantity must be greater than zero.")
            return redirect("kitchen_spoilage")

        reason_code = request.POST.get("reason_code", "").strip()
        valid_reasons = {value for value, _label in KitchenSpoilageRecord.REASON_CHOICES}
        if reason_code not in valid_reasons:
            messages.error(request, "Choose a valid spoilage reason.")
            return redirect("kitchen_spoilage")
        notes = request.POST.get("notes", "").strip()

        try:
            with transaction.atomic():
                record = KitchenSpoilageRecord.objects.create(
                    product=product,
                    department=kitchen,
                    quantity=quantity,
                    reason_code=reason_code,
                    notes=notes,
                    recorded_by=request.user,
                )
                result = stock_out(
                    product=product,
                    department=kitchen,
                    quantity=quantity,
                    user=request.user,
                    reason=f"Kitchen spoilage #{record.pk}",
                    reference=f"SPOILAGE-{record.pk}",
                    allow_negative=False,
                    allow_uncosted_shortage=True,
                )
                uncosted_quantity = Decimal(
                    str(result.get("uncosted_quantity", "0"))
                )
                if uncosted_quantity > 0:
                    raise ValidationError(
                        f"Cannot record spoilage: {uncosted_quantity} {product.base_unit} "
                        "has no FIFO cost-layer coverage. Reconcile inventory costing first; "
                        "no stock or spoilage record was changed."
                    )
                cost = Decimal(str(result["total_cost"] or "0.00")).quantize(Decimal("0.01"))
                record.stock_movement = result["movement"]
                record.cost_amount = cost
                record.save(update_fields=["stock_movement", "cost_amount"])

                if cost > 0:
                    from accounting.services.journal import get_system_account, post_journal_entry
                    hotel = kitchen.hotel
                    expense = get_system_account(hotel, "spoilage_expense")
                    inventory_key = "finished_goods_inventory" if product.product_type in ("FOOD", "SNACK") else "inventory_asset"
                    inventory_account = get_system_account(hotel, inventory_key)
                    post_journal_entry(
                        hotel=hotel,
                        description=f"Kitchen spoilage #{record.pk} - {product.name}",
                        created_by=request.user,
                        entry_type="NORMAL",
                        reference=f"SPOILAGE-{record.pk}",
                        lines=[
                            {"account": expense, "debit": cost},
                            {"account": inventory_account, "credit": cost},
                        ],
                    )
        except ValidationError as exc:
            messages.error(request, str(exc))
            return redirect("kitchen_spoilage")

        messages.success(
            request,
            f"Logged {quantity} {product.base_unit} of {product.name} as spoilage. Stock was deducted and the record is pending management review.",
        )
        return redirect("kitchen_spoilage")

    return render(
        request,
        "kitchen/spoilage.html",
        {
            "products": products,
            "records": records,
            "reason_choices": KitchenSpoilageRecord.REASON_CHOICES,
            "can_review": (
                request.user.role in {"MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR"}
                or (
                    is_kitchen_user
                    and request.user.is_department_head
                    and kitchen is not None
                    and kitchen.department_type == "KITCHEN"
                )
            ),
        },
    )


@role_required("KITCHEN", "MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR")
@require_POST
@transaction.atomic
def kitchen_spoilage_review(request, pk):
    hotels = get_accessible_hotels(request.user)
    record = get_object_or_404(
        KitchenSpoilageRecord.objects.select_for_update().select_related("department"),
        pk=pk,
        department__hotel__in=hotels,
    )
    if request.user.role == "KITCHEN":
        kitchen = request.user.department
        if (
            not request.user.is_department_head
            or not kitchen
            or kitchen.department_type != "KITCHEN"
            or record.department_id != kitchen.pk
        ):
            raise PermissionDenied(
                "Only your Kitchen Head can review spoilage records for this kitchen."
            )
    if record.review_status == "REVIEWED":
        messages.info(request, "This spoilage record has already been reviewed.")
        return redirect("kitchen_spoilage")
    record.review_status = "REVIEWED"
    record.reviewed_by = request.user
    record.reviewed_at = timezone.now()
    record.review_note = request.POST.get("review_note", "").strip()
    record.save(update_fields=["review_status", "reviewed_by", "reviewed_at", "review_note"])
    messages.success(request, f"Spoilage record #{record.pk} marked as reviewed.")
    return redirect("kitchen_spoilage")


def _build_batch_profitability_rows(batches, scoped_hotels):
    """Trace production batches through FIFO sales and spoilage allocations."""
    from restaurant.models import POSOrder, POSOrderItem
    from django.db.models import Sum
    batch_profitability_rows = []
    # Batch-level traceability: follow the finished-food FIFO layer created
    # by each production batch through later POS sales and normal spoilage.
    spoilage_movement_ids = set(
        KitchenSpoilageRecord.objects.filter(
            department__hotel__in=scoped_hotels,
            stock_movement__isnull=False,
        ).values_list("stock_movement_id", flat=True)
    )
    for batch in batches:
        product = batch.recipe.product
        source_ref = f"PROD-{batch.pk}"
        layers = StockCostLayer.objects.filter(
            source_reference=source_ref,
            product=product,
        )
        layer_ids = list(layers.values_list("pk", flat=True))
        layer_allocations = list(
            StockMovementCostAllocation.objects
            .filter(cost_layer_id__in=layer_ids)
            .select_related("movement", "cost_layer")
        ) if layer_ids else []

        sold_qty = Decimal("0.000")
        sold_cogs = Decimal("0.00")
        spoiled_qty = Decimal("0.000")
        spoiled_cost = Decimal("0.00")
        complimentary_qty = Decimal("0.000")
        complimentary_cost = Decimal("0.00")
        sales_by_order = {}

        for allocation in layer_allocations:
            movement = allocation.movement
            if movement.movement_type != "OUT":
                continue
            if movement.reference.startswith("COMP-BREAKFAST-"):
                try:
                    order_id = int(movement.reference[len("COMP-BREAKFAST-"):])
                except ValueError:
                    continue
                sales_by_order.setdefault(order_id, []).append(allocation)
            elif movement.reference.startswith("POS-"):
                try:
                    order_id = int(movement.reference[4:])
                except ValueError:
                    continue
                sales_by_order.setdefault(order_id, []).append(allocation)
            elif movement.pk in spoilage_movement_ids:
                spoiled_qty += allocation.quantity
                spoiled_cost += allocation.total_cost

        if sales_by_order:
            valid_orders = {
                order.pk: order
                for order in POSOrder.objects.filter(
                    pk__in=sales_by_order,
                    department__hotel__in=scoped_hotels,
                    status__in=("CHARGED", "PAID"),
                    is_refunded=False,
                )
            }
            for order_id, allocations in sales_by_order.items():
                order = valid_orders.get(order_id)
                if not order:
                    continue
                allocated_qty = sum(
                    (allocation.quantity for allocation in allocations),
                    Decimal("0.000"),
                )
                if allocated_qty <= 0:
                    continue
                # MenuItem is unique per product, so an order has one line
                # per product. Allocate that line's revenue in proportion
                # to the FIFO quantity sourced from this production batch.
                line = POSOrderItem.objects.filter(
                    order_id=order_id,
                    menu_item__product=product,
                ).first()
                if not line:
                    continue
                allocated_cost = sum(
                    (allocation.total_cost for allocation in allocations),
                    Decimal("0.00"),
                )
                if order.is_complimentary_breakfast:
                    complimentary_qty += allocated_qty
                    complimentary_cost += allocated_cost
                else:
                    sold_qty += allocated_qty
                    sold_cogs += allocated_cost
                total_product_allocated = StockMovementCostAllocation.objects.filter(
                    movement__reference__in=(f"POS-{order_id}", f"COMP-BREAKFAST-{order_id}"),
                    movement__product=product,
                    movement__movement_type="OUT",
                ).aggregate(total=Sum("quantity"))["total"] or Decimal("0.000")
                if total_product_allocated > 0:
                    batch_profit_revenue = (
                        line.price * line.quantity * allocated_qty
                        / total_product_allocated
                    )
                else:
                    batch_profit_revenue = Decimal("0.00")
                sales_by_order[order_id] = (allocations, batch_profit_revenue)

        sales_revenue = sum(
            (value[1] for value in sales_by_order.values() if isinstance(value, tuple)),
            Decimal("0.00"),
        )
        remaining_qty = sum(
            (layer.quantity_remaining for layer in layers),
            Decimal("0.000"),
        )
        remaining_value = sum(
            (
                layer.quantity_remaining * layer.unit_cost
                for layer in layers
            ),
            Decimal("0.00"),
        )
        actual_production_cost = batch.total_cost()
        # A batch without a confidently identified finished-goods FIFO layer
        # cannot be reconciled from allocations. This is common in legacy
        # records created before production provenance was recorded; do not
        # present the full batch quantity as a stock discrepancy.
        traceability_status = "TRACEABLE" if layers.exists() else "UNATTRIBUTED"
        reconciliation_gap = (
            Decimal(batch.quantity_produced)
            - sold_qty - complimentary_qty - spoiled_qty - remaining_qty
            if traceability_status == "TRACEABLE"
            else None
        )
        batch_profitability_rows.append({
            "batch_id": batch.pk,
            "food_item": product.name,
            "produced_at": batch.created_at,
            "quantity_produced": batch.quantity_produced,
            "production_cost": actual_production_cost,
            "quantity_sold": sold_qty,
            "quantity_complimentary": complimentary_qty,
            "complimentary_cost": complimentary_cost,
            "sales_revenue": sales_revenue,
            "sales_cogs": sold_cogs,
            "gross_profit": sales_revenue - sold_cogs,
            "quantity_spoiled": spoiled_qty,
            "spoilage_cost": spoiled_cost,
            "remaining_quantity": remaining_qty,
            "remaining_value": remaining_value,
            "reconciliation_gap": reconciliation_gap,
            "traceability_status": traceability_status,
        })


    return batch_profitability_rows


@role_required("MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR", "ACCOUNTANT", "CHIEF_ACCOUNTANT")
def kitchen_management_report(request):
    """Management-only overview of Kitchen sales, production, waste and fulfillment."""
    from restaurant.models import POSOrder, POSOrderItem
    from django.db.models import Sum

    hotels = get_accessible_hotels(request.user)
    if not hotels.exists():
        raise PermissionDenied("You do not have access to Kitchen management reports.")

    today = timezone.localdate()
    date_from_raw = request.GET.get("from", "").strip()
    date_to_raw = request.GET.get("to", "").strip()
    try:
        date_from = date.fromisoformat(date_from_raw) if date_from_raw else today.replace(day=1)
    except ValueError:
        date_from = today.replace(day=1)
    try:
        date_to = date.fromisoformat(date_to_raw) if date_to_raw else today
    except ValueError:
        date_to = today
    if date_from > date_to:
        date_from, date_to = date_to, date_from

    selected_hotel = request.GET.get("hotel", "").strip()
    if selected_hotel.isdigit():
        scoped_hotels = hotels.filter(pk=int(selected_hotel))
        if not scoped_hotels.exists():
            raise PermissionDenied("You do not have access to that hotel.")
    else:
        scoped_hotels = hotels
        selected_hotel = ""

    sales_items = POSOrderItem.objects.filter(
        order__department__hotel__in=scoped_hotels,
        order__created_at__date__gte=date_from,
        order__created_at__date__lte=date_to,
        order__status__in=("CHARGED", "PAID"),
        order__is_refunded=False,
        order__is_complimentary_breakfast=False,
        menu_item__product__product_type__in=("FOOD", "SNACK"),
    ).select_related("order", "menu_item", "menu_item__product", "order__department__hotel")

    complimentary_items = POSOrderItem.objects.filter(
        order__department__hotel__in=scoped_hotels,
        order__created_at__date__gte=date_from,
        order__created_at__date__lte=date_to,
        order__status__in=("CHARGED", "PAID"),
        order__is_refunded=False,
        order__is_complimentary_breakfast=True,
        menu_item__product__product_type__in=("FOOD", "SNACK", "DRINK"),
    ).select_related("order", "menu_item__product")
    complimentary_breakfast_quantity = sum((item.quantity for item in complimentary_items), 0)
    complimentary_breakfast_cost = sum(
        ((item.cost_at_sale or Decimal("0")) * item.quantity for item in complimentary_items),
        Decimal("0.00"),
    )

    total_sales = Decimal("0.00")
    sales_cogs = Decimal("0.00")
    total_sold = 0
    for item in sales_items:
        total_sold += item.quantity
        total_sales += item.price * item.quantity
        sales_cogs += (item.cost_at_sale or Decimal("0")) * item.quantity

    # Keep the overview chart readable even when users select a long period:
    # show the latest 14 calendar days within the selected range.
    trend_end = date_to
    trend_start = max(date_from, trend_end - timezone.timedelta(days=13))
    trend_days = []
    cursor_day = trend_start
    while cursor_day <= trend_end:
        trend_days.append(cursor_day)
        cursor_day += timezone.timedelta(days=1)
    daily = {
        day: {"sales": Decimal("0.00"), "production": 0, "spoilage": Decimal("0.00")}
        for day in trend_days
    }
    for item in sales_items:
        day = item.order.created_at.date()
        if day in daily:
            daily[day]["sales"] += item.price * item.quantity

    batches = ProductionBatch.objects.filter(
        produced_by__department__hotel__in=scoped_hotels,
        created_at__date__gte=date_from,
        created_at__date__lte=date_to,
        is_executed=True,
    ).select_related("recipe", "produced_by", "produced_by__department__hotel")
    production_count = batches.count()
    portions_produced = batches.aggregate(total=Sum("quantity_produced"))["total"] or 0
    production_cost = sum((batch.total_cost() for batch in batches), Decimal("0.00"))
    for batch in batches:
        day = batch.created_at.date()
        if day in daily:
            daily[day]["production"] += batch.quantity_produced

    spoilage_records = KitchenSpoilageRecord.objects.filter(
        department__hotel__in=scoped_hotels,
        recorded_at__date__gte=date_from,
        recorded_at__date__lte=date_to,
    )
    spoilage_cost = spoilage_records.aggregate(total=Sum("cost_amount"))["total"] or Decimal("0.00")
    spoilage_quantity = spoilage_records.aggregate(total=Sum("quantity"))["total"] or Decimal("0.000")
    pending_spoilage = spoilage_records.filter(review_status="PENDING").count()
    for record in spoilage_records:
        day = record.recorded_at.date()
        if day in daily:
            daily[day]["spoilage"] += record.cost_amount

    trend_rows = []
    max_sales = max((row["sales"] for row in daily.values()), default=Decimal("0.00"))
    max_production = max((row["production"] for row in daily.values()), default=0)
    max_spoilage = max((row["spoilage"] for row in daily.values()), default=Decimal("0.00"))
    for day, values in daily.items():
        trend_rows.append({
            "date": day,
            "label": day.strftime("%b %d"),
            "sales": values["sales"],
            "production": values["production"],
            "spoilage": values["spoilage"],
            "sales_width": int(values["sales"] / max_sales * 100) if max_sales else 0,
            "production_width": int(values["production"] / max_production * 100) if max_production else 0,
            "spoilage_width": int(values["spoilage"] / max_spoilage * 100) if max_spoilage else 0,
        })

    requests = IngredientRestockRequest.objects.filter(
        (
            Q(requested_by__hotel__in=scoped_hotels)
            | Q(requested_by__department__hotel__in=scoped_hotels)
        ),
        created_at__date__gte=date_from,
        created_at__date__lte=date_to,
    )
    pending_requests = requests.filter(status__in=("PENDING", "APPROVED", "RECONCILIATION_PENDING", "PARTIALLY_ISSUED")).count()

    direct_purchases = DirectPurchase.objects.filter(
        supplier__hotel__in=scoped_hotels,
        created_at__date__gte=date_from,
        created_at__date__lte=date_to,
    )
    pending_purchases = direct_purchases.filter(
        status__in=("RECONCILIATION_PENDING", "APPROVED", "PAID", "PARTIALLY_RECEIVED")
    ).count()
    outstanding_delivery_quantity = sum(
        (item.outstanding_quantity for item in DirectPurchaseItem.objects.filter(
            purchase__in=direct_purchases,
            purchase__status__in=("APPROVED", "PAID", "PARTIALLY_RECEIVED"),
        )),
        Decimal("0.000"),
    )

    return render(request, "kitchen/management_report.html", {
        "hotels": hotels.order_by("name"),
        "selected_hotel": selected_hotel,
        "date_from": date_from.isoformat(),
        "date_to": date_to.isoformat(),
        "total_sales": total_sales,
        "sales_cogs": sales_cogs,
        "estimated_gross_profit": total_sales - sales_cogs,
        "total_sold": total_sold,
        "complimentary_breakfast_quantity": complimentary_breakfast_quantity,
        "complimentary_breakfast_cost": complimentary_breakfast_cost,
        "production_count": production_count,
        "portions_produced": portions_produced,
        "production_cost": production_cost,
        "spoilage_cost": spoilage_cost,
        "spoilage_quantity": spoilage_quantity,
        "pending_spoilage": pending_spoilage,
        "pending_requests": pending_requests,
        "pending_purchases": pending_purchases,
        "outstanding_delivery_quantity": outstanding_delivery_quantity,
        "uncosted_sales_items": sales_items.filter(cost_at_sale__lte=0).count(),
        "trend_rows": trend_rows,
    })


@role_required("MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR", "ACCOUNTANT", "CHIEF_ACCOUNTANT")
def kitchen_purchasing_report(request):
    """Management audit of Kitchen requests, executed Store issues, direct purchases and settlement."""
    from django.db.models import Q, Sum
    from accounting.models import SupplierPayment, StaffReimbursement

    hotels = get_accessible_hotels(request.user).order_by("name", "pk")
    if not hotels.exists():
        raise PermissionDenied("You do not have access to Kitchen purchasing reports.")

    selected_hotel = request.GET.get("hotel", "").strip()
    if selected_hotel:
        if not selected_hotel.isdigit():
            raise PermissionDenied("Invalid hotel selection.")
        scoped_hotels = hotels.filter(pk=int(selected_hotel))
        if not scoped_hotels.exists():
            raise PermissionDenied("You do not have access to that hotel.")
    else:
        scoped_hotels = hotels

    today = timezone.localdate()
    try:
        date_from = date.fromisoformat(request.GET.get("from", "").strip()) if request.GET.get("from") else today.replace(day=1)
    except ValueError:
        date_from = today.replace(day=1)
    try:
        date_to = date.fromisoformat(request.GET.get("to", "").strip()) if request.GET.get("to") else today
    except ValueError:
        date_to = today
    if date_from > date_to:
        date_from, date_to = date_to, date_from

    requests_qs = IngredientRestockRequest.objects.filter(
        Q(requested_by__hotel__in=scoped_hotels)
        | Q(requested_by__department__hotel__in=scoped_hotels),
        created_at__date__gte=date_from,
        created_at__date__lte=date_to,
    ).select_related(
        "requested_by", "requested_by__department", "requested_by__hotel", "approved_by"
    ).prefetch_related("items__ingredient", "items__transfers").order_by("-created_at", "-pk")

    request_rows = []
    request_count = 0
    request_quantity = Decimal("0.000")
    store_requested = Decimal("0.000")
    store_issued = Decimal("0.000")
    store_outstanding = Decimal("0.000")
    for req in requests_qs:
        items = []
        req_store_requested = Decimal("0.000")
        req_store_issued = Decimal("0.000")
        for item in req.items.all():
            item_issued = Decimal("0.000")
            if item.source == "STORE":
                for transfer in item.transfers.all():
                    if StockMovement.objects.filter(
                        reference=f"TRANSFER-{transfer.pk}",
                        movement_type="TRANSFER",
                    ).exists():
                        item_issued += transfer.quantity
                req_store_requested += item.quantity
                req_store_issued += item_issued
                store_requested += item.quantity
                store_issued += item_issued
            request_quantity += item.quantity
            items.append({
                "item": item,
                "issued": item_issued,
                "outstanding": max(item.quantity - item_issued, Decimal("0.000")) if item.source == "STORE" else None,
            })
        store_outstanding += max(req_store_requested - req_store_issued, Decimal("0.000"))
        requester_hotel = None
        if req.requested_by:
            requester_hotel = (
                getattr(req.requested_by, "hotel", None)
                or getattr(getattr(req.requested_by, "department", None), "hotel", None)
            )

        request_rows.append({
            "request": req,
            "requester_hotel": requester_hotel,
            "items": items,
            "store_requested": req_store_requested,
            "store_issued": req_store_issued,
            "store_outstanding": max(req_store_requested - req_store_issued, Decimal("0.000")),
        })
        request_count += 1

    purchases = DirectPurchase.objects.filter(
        supplier__hotel__in=scoped_hotels,
        created_at__date__gte=date_from,
        created_at__date__lte=date_to,
    ).select_related(
        "supplier", "requested_by", "approved_by", "reconciled_by", "ingredient_request"
    ).prefetch_related("items__product").order_by("-created_at", "-pk")

    purchase_rows = []
    purchase_count = 0
    ordered_value = Decimal("0.00")
    received_value = Decimal("0.00")
    outstanding_delivery_value = Decimal("0.00")
    paid_value = Decimal("0.00")
    supplier_balance = Decimal("0.00")
    reimbursement_pending = Decimal("0.00")
    for purchase in purchases:
        payments = SupplierPayment.objects.filter(
            hotel=purchase.supplier.hotel,
            supplier=purchase.supplier,
            source_type="DIRECT",
            source_id=purchase.pk,
        )
        paid = payments.aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
        items = list(purchase.items.select_related("product").all())
        purchase_ordered = sum((item.total_cost for item in items), Decimal("0.00"))
        purchase_received = sum(
            (item.quantity_received * item.unit_cost for item in items),
            Decimal("0.00"),
        )
        outstanding = sum(
            (item.outstanding_quantity * item.unit_cost for item in items),
            Decimal("0.00"),
        )
        # Preserve negative balances: payments ahead of receipts are supplier advances/credits.
        balance = purchase_received - paid
        reimbursement = getattr(purchase, "staff_reimbursement", None)
        if purchase.status == "REJECTED":
            # Rejected reconciliation is retained in the audit register but is
            # not counted as approved procurement or outstanding delivery.
            outstanding = Decimal("0.00")
        if reimbursement and reimbursement.status == "PENDING":
            reimbursement_pending += reimbursement.amount

        ordered_value += purchase_ordered if purchase.status != "REJECTED" else Decimal("0.00")
        received_value += purchase_received if purchase.status != "REJECTED" else Decimal("0.00")
        outstanding_delivery_value += outstanding
        paid_value += paid
        supplier_balance += balance
        purchase_rows.append({
            "purchase": purchase,
            "items": items,
            "ordered_value": purchase_ordered,
            "received_value": purchase_received,
            "outstanding_value": outstanding,
            "paid_value": paid,
            "supplier_balance": balance,
            "payments": payments.order_by("-payment_date", "-pk"),
            "reimbursement": reimbursement,
        })
        purchase_count += 1

    pending_reconciliation_count = purchases.filter(status="RECONCILIATION_PENDING").count()

    # Optional read-only drill-down: retain the exact date and hotel scope,
    # and narrow the registers to the records contributing to the selected KPI.
    drill = request.GET.get("drill", "").strip()
    drill_labels = {
        "requests": "Ingredient request register",
        "requested_qty": "Ingredient lines contributing to requested quantity",
        "store_issued": "Requests with executed Store issues",
        "store_outstanding": "Requests with outstanding Store quantities",
        "purchases": "Direct purchase register",
        "ordered": "Purchases contributing to ordered value",
        "received": "Purchases with received goods",
        "delivery": "Purchases with outstanding deliveries",
        "payments": "Purchases with supplier payments",
        "balance": "Purchases with received-value / payment differences",
        "reconciliation": "Purchases awaiting reconciliation",
        "reimbursement": "Purchases with pending staff reimbursement",
    }
    valid_drills = set(drill_labels)
    if drill not in valid_drills:
        drill = ""

    if drill in {"requests", "requested_qty", "store_issued", "store_outstanding"}:
        narrowed_requests = []
        for row in request_rows:
            if drill == "store_issued":
                row_items = [line for line in row["items"] if line["item"].source == "STORE" and line["issued"] > 0]
            elif drill == "store_outstanding":
                row_items = [line for line in row["items"] if line["item"].source == "STORE" and line["outstanding"] > 0]
            else:
                row_items = list(row["items"])
            if row_items:
                narrowed_requests.append({**row, "items": row_items})
        request_rows = narrowed_requests

    if drill in {"purchases", "ordered", "received", "delivery", "payments", "balance", "reconciliation", "reimbursement"}:
        narrowed_purchases = []
        for row in purchase_rows:
            purchase = row["purchase"]
            include = (
                drill == "purchases"
                or (drill == "ordered" and purchase.status != "REJECTED" and row["ordered_value"] > 0)
                or (drill == "received" and purchase.status != "REJECTED" and row["received_value"] > 0)
                or (drill == "delivery" and row["outstanding_value"] > 0)
                or (drill == "payments" and row["paid_value"] > 0)
                or (drill == "balance" and row["supplier_balance"] != 0)
                or (drill == "reconciliation" and purchase.status == "RECONCILIATION_PENDING")
                or (drill == "reimbursement" and row["reimbursement"] and row["reimbursement"].status == "PENDING")
            )
            if include:
                narrowed_purchases.append(row)
        purchase_rows = narrowed_purchases

    partial_delivery_count = purchases.filter(status="PARTIALLY_RECEIVED").count()
    unpaid_or_balance_count = sum(1 for row in purchase_rows if row["supplier_balance"] > 0)

    return render(request, "kitchen/reports/purchasing_report.html", {
        "drill": drill,
        "drill_label": drill_labels.get(drill, ""),
        "hotels": hotels,
        "selected_hotel": selected_hotel,
        "date_from": date_from.isoformat(),
        "date_to": date_to.isoformat(),
        "request_rows": request_rows,
        "purchase_rows": purchase_rows,
        "request_count": request_count,
        "request_quantity": request_quantity,
        "store_requested": store_requested,
        "store_issued": store_issued,
        "store_outstanding": store_outstanding,
        "purchase_count": purchase_count,
        "ordered_value": ordered_value,
        "received_value": received_value,
        "outstanding_delivery_value": outstanding_delivery_value,
        "paid_value": paid_value,
        "supplier_balance": supplier_balance,
        "reimbursement_pending": reimbursement_pending,
        "pending_reconciliation_count": pending_reconciliation_count,
        "partial_delivery_count": partial_delivery_count,
        "unpaid_or_balance_count": unpaid_or_balance_count,
    })


@role_required("MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR", "ACCOUNTANT", "CHIEF_ACCOUNTANT")
def kitchen_batch_profitability_report(request):
    """Dedicated FIFO batch profitability and traceability register."""
    hotels = get_accessible_hotels(request.user)
    if not hotels.exists():
        raise PermissionDenied("You do not have access to Kitchen management reports.")
    today = timezone.localdate()
    try:
        date_from = date.fromisoformat(request.GET.get("from", "").strip()) if request.GET.get("from") else today.replace(day=1)
    except ValueError:
        date_from = today.replace(day=1)
    try:
        date_to = date.fromisoformat(request.GET.get("to", "").strip()) if request.GET.get("to") else today
    except ValueError:
        date_to = today
    if date_from > date_to:
        date_from, date_to = date_to, date_from
    selected_hotel = request.GET.get("hotel", "").strip()
    if selected_hotel.isdigit():
        scoped_hotels = hotels.filter(pk=int(selected_hotel))
        if not scoped_hotels.exists():
            raise PermissionDenied("You do not have access to that hotel.")
    else:
        scoped_hotels, selected_hotel = hotels, ""
    batches = ProductionBatch.objects.filter(
        produced_by__department__hotel__in=scoped_hotels,
        created_at__date__gte=date_from,
        created_at__date__lte=date_to,
        is_executed=True,
    ).select_related("recipe", "recipe__product", "produced_by", "produced_by__department__hotel").order_by("-created_at", "-pk")
    rows = _build_batch_profitability_rows(batches, scoped_hotels)
    totals = {
        "produced": sum((Decimal(row["quantity_produced"]) for row in rows), Decimal("0.000")),
        "production_cost": sum((row["production_cost"] for row in rows), Decimal("0.00")),
        "sold": sum((row["quantity_sold"] for row in rows), Decimal("0.000")),
        "complimentary": sum((row["quantity_complimentary"] for row in rows), Decimal("0.000")),
        "complimentary_cost": sum((row["complimentary_cost"] for row in rows), Decimal("0.00")),
        "revenue": sum((row["sales_revenue"] for row in rows), Decimal("0.00")),
        "cogs": sum((row["sales_cogs"] for row in rows), Decimal("0.00")),
        "gross_profit": sum((row["gross_profit"] for row in rows), Decimal("0.00")),
        "spoiled": sum((row["quantity_spoiled"] for row in rows), Decimal("0.000")),
        "spoilage_cost": sum((row["spoilage_cost"] for row in rows), Decimal("0.00")),
        "remaining": sum((row["remaining_quantity"] for row in rows), Decimal("0.000")),
        "remaining_value": sum((row["remaining_value"] for row in rows), Decimal("0.00")),
    }
    # Presentation-only chart widths are derived from the same FIFO-attributed rows
    # shown in the register; no second financial calculation is introduced.
    max_batch_revenue = max((row["sales_revenue"] for row in rows), default=Decimal("0.00"))
    max_batch_quantity = max((Decimal(row["quantity_produced"]) for row in rows), default=Decimal("0.000"))
    profitability_chart_rows = []
    quantity_flow_rows = []
    for row in rows:
        profitability_chart_rows.append({
            **row,
            "revenue_width": float(row["sales_revenue"] / max_batch_revenue * 100) if max_batch_revenue else 0,
            "cogs_width": float(row["sales_cogs"] / max_batch_revenue * 100) if max_batch_revenue else 0,
            "profit_width": float(row["gross_profit"] / max_batch_revenue * 100) if max_batch_revenue else 0,
        })
        produced = Decimal(row["quantity_produced"])
        quantity_flow_rows.append({
            **row,
            "sold_width": float(row["quantity_sold"] / max_batch_quantity * 100) if max_batch_quantity else 0,
            "complimentary_width": float(row["quantity_complimentary"] / max_batch_quantity * 100) if max_batch_quantity else 0,
            "spoiled_width": float(row["quantity_spoiled"] / max_batch_quantity * 100) if max_batch_quantity else 0,
            "remaining_width": float(row["remaining_quantity"] / max_batch_quantity * 100) if max_batch_quantity else 0,
        })
    return render(request, "kitchen/reports/batch_profitability_report.html", {
        "hotels": hotels.order_by("name"), "selected_hotel": selected_hotel,
        "date_from": date_from.isoformat(), "date_to": date_to.isoformat(),
        "batch_rows": rows, "totals": totals, "batch_count": len(rows),
        "profitability_chart_rows": profitability_chart_rows,
        "quantity_flow_rows": quantity_flow_rows,
    })

@role_required("MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR", "ACCOUNTANT", "CHIEF_ACCOUNTANT")
def kitchen_inventory_report(request):
    """Current Kitchen stock position and FIFO valuation with a dated movement register."""
    from django.db.models import Q

    hotels = get_accessible_hotels(request.user)
    if not hotels.exists():
        raise PermissionDenied("You do not have access to Kitchen inventory reports.")

    selected_hotel = request.GET.get("hotel", "").strip()
    if selected_hotel.isdigit():
        scoped_hotels = hotels.filter(pk=int(selected_hotel))
        if not scoped_hotels.exists():
            raise PermissionDenied("You do not have access to that hotel.")
    else:
        scoped_hotels, selected_hotel = hotels, ""

    today = timezone.localdate()
    try:
        date_from = date.fromisoformat(request.GET.get("from", "").strip()) if request.GET.get("from") else today.replace(day=1)
    except ValueError:
        date_from = today.replace(day=1)
    try:
        date_to = date.fromisoformat(request.GET.get("to", "").strip()) if request.GET.get("to") else today
    except ValueError:
        date_to = today
    if date_from > date_to:
        date_from, date_to = date_to, date_from

    kitchen_departments = Department.objects.filter(
        hotel__in=scoped_hotels, department_type="KITCHEN"
    ).select_related("hotel").order_by("hotel__name", "name")
    department_ids = list(kitchen_departments.values_list("pk", flat=True))

    stock_records = Stock.objects.filter(
        department_id__in=department_ids,
        product__hotel__in=scoped_hotels,
        product__product_type__in=("RAW", "FOOD", "SNACK"),
    ).select_related("product", "department", "department__hotel")

    rows_by_key = {}
    for stock in stock_records:
        rows_by_key[(stock.product_id, stock.department_id)] = {
            "product": stock.product,
            "department": stock.department,
            "physical_quantity": stock.quantity,
            "reorder_level": stock.reorder_level,
            "layer_quantity": Decimal("0.000"),
            "fifo_value": Decimal("0.00"),
        }

    layers = StockCostLayer.objects.filter(
        department_id__in=department_ids,
        product__hotel__in=scoped_hotels,
        product__product_type__in=("RAW", "FOOD", "SNACK"),
        quantity_remaining__gt=0,
    ).select_related("product", "department", "department__hotel")

    for layer in layers:
        key = (layer.product_id, layer.department_id)
        if key not in rows_by_key:
            rows_by_key[key] = {
                "product": layer.product,
                "department": layer.department,
                "physical_quantity": Decimal("0.000"),
                "reorder_level": layer.product.reorder_level,
                "layer_quantity": Decimal("0.000"),
                "fifo_value": Decimal("0.00"),
            }
        rows_by_key[key]["layer_quantity"] += layer.quantity_remaining
        rows_by_key[key]["fifo_value"] += layer.quantity_remaining * layer.unit_cost

    inventory_rows = []
    total_physical_quantity = Decimal("0.000")
    total_layer_quantity = Decimal("0.000")
    total_fifo_value = Decimal("0.00")
    low_stock_count = 0
    discrepancy_count = 0
    unvalued_quantity = Decimal("0.000")
    raw_fifo_value = Decimal("0.00")
    food_fifo_value = Decimal("0.00")
    raw_unvalued_quantity = Decimal("0.000")
    food_unvalued_quantity = Decimal("0.000")

    for row in rows_by_key.values():
        physical = row["physical_quantity"]
        layer_qty = row["layer_quantity"]
        difference = physical - layer_qty
        if difference == 0:
            status = "MATCH"
        elif difference > 0:
            status = "MISSING_LAYERS"
        else:
            status = "LAYERS_EXCEED_STOCK"
        row.update({
            "difference": difference,
            "unvalued_quantity": max(difference, Decimal("0.000")),
            "reconciliation_status": status,
            "is_low_stock": physical <= row["reorder_level"],
        })
        low_stock_count += int(row["is_low_stock"])
        discrepancy_count += int(status != "MATCH")
        total_physical_quantity += physical
        total_layer_quantity += layer_qty
        total_fifo_value += row["fifo_value"]
        unvalued_quantity += row["unvalued_quantity"]
        if row["product"].product_type == "RAW":
            raw_fifo_value += row["fifo_value"]
            raw_unvalued_quantity += row["unvalued_quantity"]
        elif row["product"].product_type in ("FOOD", "SNACK"):
            food_fifo_value += row["fifo_value"]
            food_unvalued_quantity += row["unvalued_quantity"]
        inventory_rows.append(row)

    inventory_rows.sort(key=lambda item: (
        item["department"].hotel.name,
        item["department"].name,
        item["product"].name,
    ))

    movement_records = StockMovement.objects.filter(
        Q(from_department_id__in=department_ids) | Q(to_department_id__in=department_ids),
        created_at__date__gte=date_from,
        created_at__date__lte=date_to,
        product__hotel__in=scoped_hotels,
        product__product_type__in=("RAW", "FOOD", "SNACK"),
    ).select_related(
        "product", "from_department", "to_department",
        "from_department__hotel", "to_department__hotel", "created_by",
    ).prefetch_related("cost_allocations").order_by("-created_at", "-pk")

    movement_rows = []
    for movement in movement_records:
        from_is_kitchen = movement.from_department_id in department_ids
        if movement.movement_type == "TRANSFER":
            direction = "TRANSFER OUT" if from_is_kitchen else "TRANSFER IN"
            department = movement.from_department if from_is_kitchen else movement.to_department
        elif movement.movement_type == "IN":
            direction, department = "RECEIPT", movement.to_department
        else:
            direction, department = "ISSUE / CONSUMPTION", movement.from_department
        movement_cost = sum(
            (allocation.total_cost for allocation in movement.cost_allocations.all()),
            Decimal("0.00"),
        )
        movement_rows.append({
            "movement": movement,
            "direction": direction,
            "department": department,
            "fifo_cost": movement_cost,
        })

    return render(request, "kitchen/reports/inventory_report.html", {
        "hotels": hotels.order_by("name"),
        "selected_hotel": selected_hotel,
        "date_from": date_from.isoformat(),
        "date_to": date_to.isoformat(),
        "inventory_rows": inventory_rows,
        "movement_rows": movement_rows,
        "total_products": len(inventory_rows),
        "total_physical_quantity": total_physical_quantity,
        "total_layer_quantity": total_layer_quantity,
        "total_fifo_value": total_fifo_value,
        "raw_fifo_value": raw_fifo_value,
        "food_fifo_value": food_fifo_value,
        "raw_unvalued_quantity": raw_unvalued_quantity,
        "food_unvalued_quantity": food_unvalued_quantity,
        "low_stock_count": low_stock_count,
        "discrepancy_count": discrepancy_count,
        "unvalued_quantity": unvalued_quantity,
        "movement_count": len(movement_rows),
    })


@role_required("MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR", "ACCOUNTANT", "CHIEF_ACCOUNTANT")
def kitchen_inventory_product_detail(request, product_id, department_id):
    """Read-only product/department drill-down for Kitchen physical stock and FIFO traceability."""
    from django.db.models import Q

    hotels = get_accessible_hotels(request.user)
    if not hotels.exists():
        raise PermissionDenied("You do not have access to Kitchen inventory reports.")

    department = get_object_or_404(
        Department.objects.select_related("hotel"),
        pk=department_id,
        hotel__in=hotels,
        department_type="KITCHEN",
    )
    product = get_object_or_404(
        Product,
        pk=product_id,
        hotel_id=department.hotel_id,
        product_type__in=("RAW", "FOOD", "SNACK"),
    )

    stock = Stock.objects.filter(product=product, department=department).first()
    physical_quantity = stock.quantity if stock else Decimal("0.000")
    reorder_level = stock.reorder_level if stock else product.reorder_level

    layers = StockCostLayer.objects.filter(
        product=product,
        department=department,
    ).order_by("received_at", "pk")
    remaining_layers = layers.filter(quantity_remaining__gt=0)
    layer_quantity = remaining_layers.aggregate(total=Sum("quantity_remaining"))["total"] or Decimal("0.000")
    fifo_value = sum(
        (layer.quantity_remaining * layer.unit_cost for layer in remaining_layers),
        Decimal("0.00"),
    )
    layer_rows = [{
        "layer": layer,
        "remaining_value": layer.quantity_remaining * layer.unit_cost,
    } for layer in layers]
    difference = physical_quantity - layer_quantity

    today = timezone.localdate()
    try:
        date_from = date.fromisoformat(request.GET.get("from", "").strip()) if request.GET.get("from") else today.replace(day=1)
    except ValueError:
        date_from = today.replace(day=1)
    try:
        date_to = date.fromisoformat(request.GET.get("to", "").strip()) if request.GET.get("to") else today
    except ValueError:
        date_to = today
    if date_from > date_to:
        date_from, date_to = date_to, date_from

    movements = StockMovement.objects.filter(
        product=product,
    ).filter(
        Q(from_department=department) | Q(to_department=department),
        created_at__date__gte=date_from,
        created_at__date__lte=date_to,
    ).select_related(
        "from_department", "to_department", "created_by",
    ).prefetch_related("cost_allocations").order_by("-created_at", "-pk")

    movement_rows = []
    for movement in movements:
        if movement.movement_type == "TRANSFER":
            direction = "TRANSFER OUT" if movement.from_department_id == department.pk else "TRANSFER IN"
        elif movement.movement_type == "IN":
            direction = "RECEIPT"
        else:
            direction = "ISSUE / CONSUMPTION"
        cost = sum(
            (allocation.total_cost for allocation in movement.cost_allocations.all()),
            Decimal("0.00"),
        )
        movement_rows.append({"movement": movement, "direction": direction, "fifo_cost": cost})

    return render(request, "kitchen/reports/inventory_product_detail.html", {
        "product": product,
        "department": department,
        "physical_quantity": physical_quantity,
        "reorder_level": reorder_level,
        "layer_quantity": layer_quantity,
        "fifo_value": fifo_value,
        "difference": difference,
        "reconciliation_status": (
            "MATCH" if difference == 0 else
            "MISSING_LAYERS" if difference > 0 else
            "LAYERS_EXCEED_STOCK"
        ),
        "layer_rows": layer_rows,
        "movement_rows": movement_rows,
        "date_from": date_from.isoformat(),
        "date_to": date_to.isoformat(),
    })


@role_required("MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR", "ACCOUNTANT", "CHIEF_ACCOUNTANT")
def kitchen_spoilage_report(request):
    """Management audit register for recorded Kitchen spoilage within authorized hotel scope."""
    from django.db.models import Count, Sum
    from django.db.models.functions import TruncMonth, TruncWeek

    hotels = get_accessible_hotels(request.user)
    if not hotels.exists():
        raise PermissionDenied("You do not have access to Kitchen reports.")

    today = timezone.localdate()
    try:
        date_from = date.fromisoformat(request.GET.get("from", "").strip()) if request.GET.get("from") else today.replace(day=1)
    except ValueError:
        date_from = today.replace(day=1)
    try:
        date_to = date.fromisoformat(request.GET.get("to", "").strip()) if request.GET.get("to") else today
    except ValueError:
        date_to = today
    if date_from > date_to:
        date_from, date_to = date_to, date_from

    selected_hotel = request.GET.get("hotel", "").strip()
    if selected_hotel.isdigit():
        scoped_hotels = hotels.filter(pk=int(selected_hotel))
        if not scoped_hotels.exists():
            raise PermissionDenied("You do not have access to that hotel.")
    else:
        scoped_hotels, selected_hotel = hotels, ""

    records = KitchenSpoilageRecord.objects.filter(
        department__hotel__in=scoped_hotels,
        recorded_at__date__gte=date_from,
        recorded_at__date__lte=date_to,
    ).select_related(
        "product", "department", "department__hotel",
        "recorded_by", "reviewed_by", "stock_movement",
    )

    status_filter = request.GET.get("status", "").strip()
    valid_statuses = {value for value, _ in KitchenSpoilageRecord.REVIEW_STATUS_CHOICES}
    if status_filter in valid_statuses:
        records = records.filter(review_status=status_filter)
    else:
        status_filter = ""

    reason_filter = request.GET.get("reason", "").strip()
    valid_reasons = {value for value, _ in KitchenSpoilageRecord.REASON_CHOICES}
    if reason_filter in valid_reasons:
        records = records.filter(reason_code=reason_filter)
    else:
        reason_filter = ""

    product_filter = request.GET.get("product", "").strip()
    if product_filter.isdigit():
        records = records.filter(product_id=int(product_filter))
    else:
        product_filter = ""

    summary = records.aggregate(total_cost=Sum("cost_amount"), total_quantity=Sum("quantity"))

    # Both comparisons use the exact same authorized and user-filtered
    # record set as the audit register. Quantity is deliberately not charted:
    # products can use different base units.
    def build_spoilage_period_rows(truncator):
        grouped = list(
            records.annotate(period=truncator("recorded_at", tzinfo=timezone.get_current_timezone()))
            .values("period")
            .annotate(
                total_cost=Sum("cost_amount"),
                record_count=Count("pk"),
            )
            .order_by("period")
        )
        maximum = max((row["total_cost"] or Decimal("0.00") for row in grouped), default=Decimal("0.00"))
        rows = []
        for row in grouped:
            period = row["period"]
            cost = row["total_cost"] or Decimal("0.00")
            if truncator == TruncMonth:
                label = period.strftime("%b %Y")
            else:
                week_end = (period + timedelta(days=6)).date()
                label = f"{period:%d %b} – {week_end:%d %b %Y}"
            rows.append({
                "label": label,
                "cost": cost,
                "record_count": row["record_count"],
                "bar_width": round(float(cost / maximum * 100), 1) if maximum else 0,
            })
        return rows

    monthly_spoilage_rows = build_spoilage_period_rows(TruncMonth)
    weekly_spoilage_rows = build_spoilage_period_rows(TruncWeek)

    return render(request, "kitchen/reports/spoilage_report.html", {
        "hotels": hotels.order_by("name"),
        "selected_hotel": selected_hotel,
        "date_from": date_from.isoformat(),
        "date_to": date_to.isoformat(),
        "records": records.order_by("-recorded_at", "-id"),
        "total_records": records.count(),
        "monthly_spoilage_rows": monthly_spoilage_rows,
        "weekly_spoilage_rows": weekly_spoilage_rows,
        "total_cost": summary["total_cost"] or Decimal("0.00"),
        "total_quantity": summary["total_quantity"] or Decimal("0.000"),
        "pending_count": records.filter(review_status="PENDING").count(),
        "status_filter": status_filter,
        "reason_filter": reason_filter,
        "product_filter": product_filter,
        "status_choices": KitchenSpoilageRecord.REVIEW_STATUS_CHOICES,
        "reason_choices": KitchenSpoilageRecord.REASON_CHOICES,
        "products": Product.objects.filter(hotel__in=scoped_hotels, product_type__in=("RAW", "FOOD", "SNACK")).order_by("name").distinct(),
    })


def kitchen_food_sales_report(request):
    """Food sales audit for management and Kitchen department heads."""
    import csv
    from django.http import HttpResponse
    from django.contrib.auth import get_user_model
    from restaurant.models import POSOrderItem, MenuItem, Shift

    user = request.user
    if user.role not in {"MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR", "ACCOUNTANT", "CHIEF_ACCOUNTANT"} and not (user.role == "KITCHEN" and user.is_department_head):
        raise PermissionDenied("Kitchen sales audit is restricted to management, accounting and Kitchen department heads.")

    UserModel = get_user_model()
    hotels = get_accessible_hotels(user)
    if not hotels.exists():
        raise PermissionDenied("No authorized hotel is available for this report.")
    selected_hotel = request.GET.get("hotel", "").strip()
    if selected_hotel.isdigit():
        scoped_hotels = hotels.filter(pk=int(selected_hotel))
        if not scoped_hotels.exists():
            raise PermissionDenied("You do not have access to that hotel.")
    else:
        scoped_hotels, selected_hotel = hotels, ""

    rows = POSOrderItem.objects.filter(
        order__department__hotel__in=scoped_hotels,
        menu_item__product__product_type="FOOD",
        order__status__in=["CHARGED", "PAID"],
        order__is_refunded=False,
        order__is_complimentary_breakfast=False,
    ).select_related(
        "order", "order__created_by", "order__shift",
        "menu_item", "menu_item__product",
        "order__kitchen_ticket", "order__kitchen_ticket__accepted_by",
    ).order_by("-order__created_at", "-order_id", "menu_item__name")

    date_from = request.GET.get("from", "").strip()
    date_to = request.GET.get("to", "").strip()
    restaurant_staff_id = request.GET.get("restaurant_staff", "").strip()
    kitchen_staff_id = request.GET.get("kitchen_staff", "").strip()
    food_item_id = request.GET.get("food_item", "").strip()
    order_number = request.GET.get("order_number", "").strip()
    shift_id = request.GET.get("shift", "").strip()

    if date_from:
        try:
            rows = rows.filter(order__created_at__date__gte=date.fromisoformat(date_from))
        except ValueError:
            date_from = ""
    if date_to:
        try:
            rows = rows.filter(order__created_at__date__lte=date.fromisoformat(date_to))
        except ValueError:
            date_to = ""

    restaurant_staff = UserModel.objects.filter(
        role="RESTAURANT", department__hotel__in=scoped_hotels
    ).order_by("first_name", "last_name", "username")
    kitchen_staff = UserModel.objects.filter(
        role="KITCHEN", department__hotel__in=scoped_hotels
    ).order_by("first_name", "last_name", "username")
    food_items = MenuItem.objects.filter(
        product__hotel__in=scoped_hotels,
        product__product_type="FOOD",
    ).order_by("name")

    if restaurant_staff_id.isdigit():
        rows = rows.filter(order__created_by_id=int(restaurant_staff_id))
    else:
        restaurant_staff_id = ""

    if kitchen_staff_id == "unrecorded":
        rows = rows.filter(order__kitchen_ticket__accepted_by__isnull=True)
    elif kitchen_staff_id.isdigit():
        rows = rows.filter(order__kitchen_ticket__accepted_by_id=int(kitchen_staff_id))
    else:
        kitchen_staff_id = ""

    if food_item_id.isdigit():
        rows = rows.filter(menu_item_id=int(food_item_id))
    else:
        food_item_id = ""

    if order_number:
        if order_number.isdigit():
            rows = rows.filter(order_id=int(order_number))
        else:
            rows = rows.none()

    # Build shift options from the current hotel/date/staff/item/order scope,
    # before applying the selected shift.
    available_shift_ids = rows.order_by().values_list("order__shift_id", flat=True).distinct()
    shift_options = (
        Shift.objects.filter(pk__in=available_shift_ids)
        .select_related("user", "department", "department__hotel")
        .order_by("-opened_at", "-pk")
    )
    if shift_id == "unassigned":
        rows = rows.filter(order__shift__isnull=True)
    elif shift_id.isdigit():
        selected_shift_id = int(shift_id)
        if shift_options.filter(pk=selected_shift_id).exists():
            rows = rows.filter(order__shift_id=selected_shift_id)
        else:
            shift_id = ""
    else:
        shift_id = ""

    sales_rows = []
    total_quantity = 0
    total_revenue = Decimal("0.00")
    for row in rows:
        ticket = getattr(row.order, "kitchen_ticket", None)
        kitchen_person = ticket.accepted_by if ticket and ticket.accepted_by_id else None
        revenue = row.quantity * row.price
        total_quantity += row.quantity
        total_revenue += revenue
        sales_rows.append({
            "item": row.menu_item.name,
            "quantity": row.quantity,
            "unit_price": row.price,
            "revenue": revenue,
            "order": row.order,
            "restaurant_staff": row.order.created_by,
            "kitchen_staff": kitchen_person,
        })

    shift_summary_map = {}
    for row in sales_rows:
        shift = row["order"].shift
        key = shift.pk if shift else None
        if key not in shift_summary_map:
            shift_summary_map[key] = {
                "shift": shift,
                "shift_id": key,
                "cashier": (shift.user.get_full_name() or shift.user.username) if shift else "No shift recorded",
                "status": shift.get_status_display() if shift else "Unassigned",
                "opened_at": shift.opened_at if shift else None,
                "quantity": 0,
                "revenue": Decimal("0.00"),
                "sale_lines": 0,
            }
        shift_summary_map[key]["quantity"] += row["quantity"]
        shift_summary_map[key]["revenue"] += row["revenue"]
        shift_summary_map[key]["sale_lines"] += 1
    shift_summaries = sorted(
        shift_summary_map.values(),
        key=lambda item: item["opened_at"].timestamp() if item["opened_at"] else 0,
        reverse=True,
    )

    if request.GET.get("export") == "pdf":
        from io import BytesIO
        from django.http import HttpResponse
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_CENTER, TA_LEFT
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image

        response = HttpResponse(content_type="application/pdf")
        response["Content-Disposition"] = 'attachment; filename="restaurant-food-sales-audit.pdf"'
        buffer = BytesIO()
        doc = SimpleDocTemplate(
            buffer, pagesize=landscape(A4),
            rightMargin=12 * mm, leftMargin=12 * mm,
            topMargin=10 * mm, bottomMargin=12 * mm,
            title="Restaurant Food Sales Audit",
        )
        styles = getSampleStyleSheet()
        styles.add(ParagraphStyle(
            name="AuditHotel", parent=styles["Title"], fontName="Helvetica-Bold",
            fontSize=17, leading=20, alignment=TA_LEFT, textColor=colors.HexColor("#172033"),
            spaceAfter=3,
        ))
        styles.add(ParagraphStyle(
            name="AuditSmall", parent=styles["Normal"], fontSize=8, leading=10,
            textColor=colors.HexColor("#475569"),
        ))
        styles.add(ParagraphStyle(
            name="AuditCell", parent=styles["Normal"], fontSize=7, leading=8,
        ))
        styles.add(ParagraphStyle(
            name="AuditCellBold", parent=styles["Normal"], fontName="Helvetica-Bold",
            fontSize=7, leading=8,
        ))
        story = []
        hotel = scoped_hotels.order_by("name").first()
        organization = hotel.organization if scoped_hotels.count() == 1 else None
        header_left = []
        if organization and organization.logo:
            try:
                organization.logo.open("rb")
                logo_bytes = organization.logo.read()
                organization.logo.close()
                logo = Image(BytesIO(logo_bytes), width=24 * mm, height=18 * mm, kind="proportional")
                header_left.append(logo)
            except Exception:
                pass
        header_left.extend([
            Paragraph(hotel.name if scoped_hotels.count() == 1 else "Authorized Hotels", styles["AuditHotel"]),
            Paragraph((hotel.location or "Hotel address/location not configured") if scoped_hotels.count() == 1 else "Combined food sales audit", styles["AuditSmall"]),
            Paragraph(organization.name if organization else "", styles["AuditSmall"]),
        ])
        header = Table([[header_left]], colWidths=[doc.width])
        header.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LINEBELOW", (0, 0), (-1, -1), 1, colors.HexColor("#cbd5e1")),
        ]))
        story.append(header)
        story.append(Spacer(1, 5 * mm))
        story.append(Paragraph("RESTAURANT FOOD SALES AUDIT", styles["Heading1"]))
        story.append(Paragraph(
            f"Generated {timezone.localtime().strftime('%d %b %Y, %H:%M')} · "
            f"Reporting period: {date_from or 'Beginning'} to {date_to or 'Today'}",
            styles["AuditSmall"],
        ))
        filter_parts = []
        if restaurant_staff_id:
            selected = restaurant_staff.filter(pk=restaurant_staff_id).first()
            filter_parts.append("Restaurant staff: " + (selected.get_full_name() or selected.username if selected else restaurant_staff_id))
        if kitchen_staff_id:
            if kitchen_staff_id == "unrecorded":
                filter_parts.append("Kitchen staff: Not recorded")
            else:
                selected = kitchen_staff.filter(pk=kitchen_staff_id).first()
                filter_parts.append("Kitchen staff: " + (selected.get_full_name() or selected.username if selected else kitchen_staff_id))
        if food_item_id:
            selected = food_items.filter(pk=food_item_id).first()
            filter_parts.append("Food item: " + (selected.name if selected else food_item_id))
        if order_number:
            filter_parts.append("Order: #" + order_number)
        if shift_id == "unassigned":
            filter_parts.append("Shift: No shift recorded")
        elif shift_id.isdigit():
            selected_shift = shift_options.filter(pk=int(shift_id)).first()
            if selected_shift:
                filter_parts.append(
                    f"Shift: #{selected_shift.pk} - "
                    f"{selected_shift.user.get_full_name() or selected_shift.user.username}"
                )
        story.append(Paragraph(
            "Applied filters: " + (" · ".join(filter_parts) if filter_parts else "None"),
            styles["AuditSmall"],
        ))
        story.append(Spacer(1, 4 * mm))
        summary = Table(
            [[
                Paragraph(f"<b>Food portions sold</b><br/>{total_quantity}", styles["Normal"]),
                Paragraph(f"<b>Food sales revenue</b><br/>NGN {total_revenue:,.2f}", styles["Normal"]),
                Paragraph(f"<b>Sale lines</b><br/>{len(sales_rows)}", styles["Normal"]),
            ]],
            colWidths=[doc.width / 3] * 3,
        )
        summary.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f1f5f9")),
            ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
            ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
            ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ("TOPPADDING", (0, 0), (-1, -1), 7),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ]))
        story.append(summary)
        story.append(Spacer(1, 4 * mm))
        story.append(Paragraph("SALES BY SHIFT", styles["Heading2"]))
        shift_data = [[
            Paragraph("<b>Shift</b>", styles["AuditCell"]),
            Paragraph("<b>Cashier</b>", styles["AuditCell"]),
            Paragraph("<b>Status</b>", styles["AuditCell"]),
            Paragraph("<b>Food portions</b>", styles["AuditCell"]),
            Paragraph("<b>Revenue (NGN)</b>", styles["AuditCell"]),
            Paragraph("<b>Sale lines</b>", styles["AuditCell"]),
        ]]
        for summary_row in shift_summaries:
            cashier_label = (
                str(summary_row["cashier"])
                .replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
            )
            shift_data.append([
                Paragraph(f"#{summary_row['shift_id']}" if summary_row["shift_id"] else "-", styles["AuditCell"]),
                Paragraph(cashier_label, styles["AuditCell"]),
                Paragraph(str(summary_row["status"]), styles["AuditCell"]),
                str(summary_row["quantity"]),
                f"{summary_row['revenue']:,.2f}",
                str(summary_row["sale_lines"]),
            ])
        shift_table = Table(
            shift_data,
            colWidths=[20*mm, 45*mm, 25*mm, 25*mm, 35*mm, 20*mm],
            repeatRows=1,
            hAlign="LEFT",
        )
        shift_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e2e8f0")),
            ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#cbd5e1")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(shift_table)
        story.append(Spacer(1, 5 * mm))
        headers = ["Date / time", "Order", "Shift", "Food item", "Qty", "Unit price", "Revenue", "Restaurant staff", "Kitchen staff recorded"]
        data = [[Paragraph(f"<b>{h}</b>", styles["AuditCell"]) for h in headers]]
        for row in sales_rows:
            restaurant_person = row["restaurant_staff"]
            kitchen_person = row["kitchen_staff"]
            restaurant_name = (restaurant_person.get_full_name() or restaurant_person.username) if restaurant_person else "Account unavailable"
            kitchen_name = (kitchen_person.get_full_name() or kitchen_person.username) if kitchen_person else "Not recorded"
            values = [
                row["order"].created_at.strftime("%d %b %Y %H:%M"),
                f"#{row['order'].id} ({row['order'].get_status_display()})",
                f"#{row['order'].shift_id}" if row["order"].shift_id else "—",
                row["item"], str(row["quantity"]),
                f"NGN {row['unit_price']:,.2f}", f"NGN {row['revenue']:,.2f}",
                restaurant_name, kitchen_name,
            ]
            data.append([Paragraph(str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"), styles["AuditCell"]) for value in values])
        widths = [25*mm, 22*mm, 13*mm, 27*mm, 10*mm, 22*mm, 23*mm, 35*mm, 35*mm]
        table = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e2e8f0")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#334155")),
            ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#cbd5e1")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
        ]))
        story.append(table)
        story.append(Spacer(1, 3 * mm))
        story.append(Paragraph(
            "Audit note: Kitchen staff identifies the person recorded as accepting/starting the ticket. "
            "It is not proof that this person alone cooked every item. Historical records may not contain attribution.",
            styles["AuditSmall"],
        ))
        doc.build(story)
        response.write(buffer.getvalue())
        return response

    if request.GET.get("export") == "csv":
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="restaurant-food-sales-audit.csv"'
        response.write("\\ufeff")
        writer = csv.writer(response)
        writer.writerow(["Applied shift filter", shift_id or "All shifts"])
        writer.writerow([])
        writer.writerow(["Sales by shift"])
        writer.writerow(["Shift ID", "Cashier", "Status", "Food portions", "Revenue", "Sale lines"])
        for summary_row in shift_summaries:
            writer.writerow([
                summary_row["shift_id"] or "",
                summary_row["cashier"],
                summary_row["status"],
                summary_row["quantity"],
                summary_row["revenue"],
                summary_row["sale_lines"],
            ])
        writer.writerow([])
        writer.writerow([
            "Date/time", "Order number", "Order status", "Shift ID",
            "Food item", "Quantity", "Unit price", "Revenue",
            "Restaurant staff", "Kitchen staff recorded",
        ])
        for row in sales_rows:
            restaurant_person = row["restaurant_staff"]
            kitchen_person = row["kitchen_staff"]
            writer.writerow([
                row["order"].created_at.strftime("%Y-%m-%d %H:%M"),
                row["order"].id,
                row["order"].get_status_display(),
                row["order"].shift_id or "",
                row["item"],
                row["quantity"],
                row["unit_price"],
                row["revenue"],
                (restaurant_person.get_full_name() or restaurant_person.username)
                if restaurant_person else "User account unavailable",
                (kitchen_person.get_full_name() or kitchen_person.username)
                if kitchen_person else "Not recorded",
            ])
        return response

    return render(request, "kitchen/food_sales_report.html", {
        "sales_rows": sales_rows,
        "hotels": hotels.order_by("name"),
        "selected_hotel": selected_hotel,
        "date_from": date_from,
        "date_to": date_to,
        "restaurant_staff_options": restaurant_staff,
        "kitchen_staff_options": kitchen_staff,
        "food_item_options": food_items,
        "selected_restaurant_staff": restaurant_staff_id,
        "selected_kitchen_staff": kitchen_staff_id,
        "selected_food_item": food_item_id,
        "order_number": order_number,
        "shift_options": shift_options,
        "selected_shift": shift_id,
        "shift_summaries": shift_summaries,
        "total_quantity": total_quantity,
        "total_revenue": total_revenue,
    })


@role_required("KITCHEN")
def kitchen_dashboard(request):

    from .models import KitchenOpeningStockBatch
    hotels = get_accessible_hotels(request.user)
    if request.user.role == "KITCHEN":
        opening_kitchen = request.user.department
    else:
        opening_kitchen = Department.objects.filter(
            hotel__in=hotels, department_type="KITCHEN", is_active=True
        ).order_by("hotel__name", "name").first()
    opening_stock_pending = bool(
        opening_kitchen
        and not KitchenOpeningStockBatch.objects.filter(department=opening_kitchen).exists()
    )
    tickets = (
        KitchenTicket.objects
        .select_related("order", "order__department", "room")
        .prefetch_related("items__menu_item")
        .filter(
            order__department__hotel__in=hotels,
            status__in=["NEW", "PREPARING", "READY"],
        )
        .order_by("created_at")
    )

    context = {
        "new_tickets": tickets.filter(status="NEW"),
        "preparing_tickets": tickets.filter(status="PREPARING"),
        "ready_tickets": tickets.filter(status="READY"),
        "kitchen_opening_stock_pending": opening_stock_pending,
    }

    return render(
        request,
        "kitchen/dashboard.html",
        context
    )


@role_required("KITCHEN", "MANAGER", "ADMIN", "DIRECTOR")
def kitchen_ingredients(request):
    user = request.user

    # Resolve the relevant Kitchen department
    if user.role == "KITCHEN":
        kitchen = user.department

    elif user.department:
        kitchen = Department.objects.filter(
            hotel=user.department.hotel,
            department_type="KITCHEN",
            is_active=True,
        ).first()

    else:
        kitchen = Department.objects.filter(
            department_type="KITCHEN",
            is_active=True,
        ).first()

    if not kitchen:
        raise PermissionDenied("No active Kitchen department found.")

    # Product Master is the source of which ingredients belong to Kitchen.
    products = (
        Product.objects
        .filter(
            hotel=kitchen.hotel,
            product_type="RAW",
            is_active=True,
            departments=kitchen,
        )
        .order_by("name")
    )

    stock_map = {
        row.product_id: row
        for row in Stock.objects.filter(department=kitchen, product__in=products)
    }
    prepared_map = {
        row.product_id: row
        for row in PreparedIngredientStock.objects.filter(department=kitchen, product__in=products)
    }
    ingredients = []
    for product in products:
        stock = stock_map.get(product.pk)
        prepared = prepared_map.get(product.pk)
        bulk_quantity = stock.quantity if stock else 0
        prepared_quantity = prepared.quantity if prepared else 0
        legacy_quantity = prepared.legacy_quantity if prepared else 0
        reorder_level = stock.reorder_level if stock else product.reorder_level
        if product.requires_preparation:
            # Bulk stock is not directly usable in recipes that require preparation.
            # Only the prepared portion balance determines operational availability.
            status = "OK" if prepared_quantity > 0 else "OUT"
            is_available = prepared_quantity > 0
        else:
            status = "OUT" if bulk_quantity <= 0 else ("LOW" if bulk_quantity <= reorder_level else "OK")
            is_available = bulk_quantity > 0
        purchase_multiplier = Decimal(str(product.unit_multiplier or 1))
        purchase_quantity = (
            bulk_quantity / purchase_multiplier
            if purchase_multiplier > 0 else bulk_quantity
        )
        ingredients.append({
            "product": product, "stock": stock, "quantity": bulk_quantity,
            "bulk_quantity": bulk_quantity,
            "bulk_purchase_quantity": purchase_quantity,
            "prepared_quantity": prepared_quantity,
            "legacy_quantity": legacy_quantity, "status": status, "is_available": is_available,
            "reorder_level": reorder_level,
        })
    available_count = sum(
        1 for item in ingredients
        if item["is_available"]
    )

    can_request = (
        user.role in ("MANAGER", "ADMIN", "DIRECTOR")
        or (
            user.role == "KITCHEN"
            and user.is_department_head
        )
    )

    return render(
        request,
        "kitchen/ingredients.html",
        {
            "ingredients": ingredients,
            "kitchen": kitchen,
            "can_request": can_request,
            "available_count": available_count,

        },
    )

@role_required("KITCHEN", "MANAGER", "ADMIN", "DIRECTOR")
@transaction.atomic
def meal_combination_setup(request, product_id):
    """Configure a fixed-portion combination from existing prepared foods."""
    hotels = get_accessible_hotels(request.user)
    product = get_object_or_404(
        Product.objects.select_related("hotel"),
        pk=product_id,
        hotel__in=hotels,
        product_type="FOOD",
        is_active=True,
    )

    if request.user.role == "KITCHEN":
        department = request.user.department
        if (
            not request.user.is_department_head
            or not department
            or department.department_type != "KITCHEN"
            or department.hotel_id != product.hotel_id
            or not product.departments.filter(pk=department.pk).exists()
        ):
            raise PermissionDenied("Only your hotel's Kitchen Head can configure meal combinations.")

    if Recipe.objects.filter(product=product).exists():
        messages.error(
            request,
            "This product already has a recipe. A meal combination must be configured instead of a recipe; remove the recipe through the approved recipe workflow first.",
        )
        return redirect("kitchen_food_list")

    combination = MealCombination.objects.filter(product=product).first()
    form = MealCombinationSetupForm(
        request.POST or None,
        hotel=product.hotel,
        combination=combination,
    )
    if request.method == "POST" and form.is_valid():
        if combination is None:
            combination = MealCombination.objects.create(
                product=product,
                created_by=request.user,
            )
        combination.components.all().delete()
        for order, component in enumerate(form.cleaned_data["components"], start=1):
            row = MealCombinationComponent(
                combination=combination,
                component_product=component,
                display_order=order,
            )
            row.full_clean()
            row.save()
        messages.success(
            request,
            f"Meal combination for {product.name} saved. Each selected component represents one portion.",
        )
        return redirect("kitchen_food_list")

    return render(
        request,
        "kitchen/foods/meal_combination_setup.html",
        {
            "product": product,
            "combination": combination,
            "form": form,
            "components": combination.components.select_related("component_product") if combination else [],
        },
    )


@role_required("KITCHEN", "MANAGER", "ADMIN", "DIRECTOR")
def recipe_manage_for_food(request, product_id):
    """Open the versioned recipe workspace directly from Prepared Foods."""
    hotels = get_accessible_hotels(request.user)
    food = get_object_or_404(
        Product.objects.select_related("hotel"), pk=product_id, hotel__in=hotels,
        product_type__in=("FOOD", "SNACK"), is_active=True,
    )
    if request.user.role == "KITCHEN":
        department = request.user.department
        if (
            not request.user.is_department_head or not department
            or department.department_type != "KITCHEN"
            or department.hotel_id != food.hotel_id
            or not food.departments.filter(pk=department.pk).exists()
        ):
            raise PermissionDenied("Only your hotel's Kitchen Head can manage recipes.")
    if MealCombination.objects.filter(product=food).exists():
        messages.info(request, "This product is configured as a meal combination, so it does not use a raw-ingredient recipe.")
        return redirect("kitchen_food_list")
    recipe, _ = Recipe.objects.get_or_create(product=food, defaults={"name": food.name})
    return redirect("kitchen_recipe_version_history", recipe_id=recipe.pk)


@role_required("KITCHEN", "MANAGER", "ADMIN", "DIRECTOR")
def prepared_food_list(request):

    user = request.user

    # -----------------------------
    # Resolve Kitchen Department
    # -----------------------------
    if user.role == "KITCHEN":
        kitchen = user.department

    elif user.department:
        kitchen = Department.objects.filter(
            hotel=user.department.hotel,
            department_type="KITCHEN",
            is_active=True,
        ).first()

    else:
        kitchen = Department.objects.filter(
            department_type="KITCHEN",
            is_active=True,
        ).first()

    if not kitchen:
        raise PermissionDenied("No active Kitchen department found.")

    # -----------------------------
    # Prepared foods for this hotel
    # and Kitchen department only
    # -----------------------------
    foods = (
        Product.objects
        .filter(
            hotel=kitchen.hotel,
            product_type__in=("FOOD", "SNACK"),
            is_active=True,
            departments=kitchen,
        )
        .order_by("name")
    )

    # -----------------------------
    # Kitchen stock map
    # -----------------------------
    stock_map = {
        stock.product_id: stock.quantity
        for stock in Stock.objects.filter(
            department=kitchen,
            product__in=foods,
        )
    }

    combinations = {
        combo.product_id: combo
        for combo in MealCombination.objects.filter(product__in=foods).prefetch_related(
            "components__component_product"
        )
    }
    recipe_product_ids = set(
        Recipe.objects.filter(product__in=foods, is_active=True).values_list("product_id", flat=True)
    )

    prepared_foods = []

    for food in foods:
        combination = combinations.get(food.pk)
        if combination:
            from kitchen.services.meal_combinations import meal_combination_availability
            quantity = meal_combination_availability(
                product=food, department=kitchen
            )["available_quantity"]
            display_unit = "combos"
        else:
            quantity = stock_map.get(food.id, 0)
            display_unit = food.base_unit

        if quantity > 0:
            status = "AVAILABLE"
        else:
            status = "OUT"

        prepared_foods.append({
            "product": food,
            "quantity": quantity,
            "status": status,
            "is_combination": combination is not None,
            "display_unit": display_unit,
            "has_recipe": food.pk in recipe_product_ids,
        })

    available_count = sum(
        1 for food in prepared_foods
        if food["quantity"] > 0
    )

    available_snack_count = sum(
        1 for food in prepared_foods
        if food["product"].product_type == "SNACK"
        and food["quantity"] > 0
    )

    can_edit_recipe = (
        user.role in ("MANAGER", "ADMIN", "DIRECTOR")
        or (
            user.role == "KITCHEN"
            and user.is_department_head
        )
    )

    return render(
        request,
        "kitchen/foods/list.html",
        {
            "prepared_foods": prepared_foods,
            "kitchen": kitchen,
            "available_count": available_count,
            "available_snack_count": available_snack_count,
            "can_edit_recipe": can_edit_recipe,
        },
    )


@role_required("KITCHEN")
@require_POST
@transaction.atomic
def direct_purchase_receive(request, pk):
    dp = get_object_or_404(
        DirectPurchase.objects.select_for_update().select_related(
            "supplier", "requested_by", "requested_by__department",
            "ingredient_request",
        ),
        pk=pk,
        status__in=["APPROVED", "PAID", "PARTIALLY_RECEIVED"],
        supplier__hotel__in=get_accessible_hotels(request.user),
    )

    kitchen = request.user.department
    if (
        not kitchen
        or kitchen.department_type != "KITCHEN"
        or kitchen.hotel_id != dp.supplier.hotel_id
        or not dp.requested_by
        or dp.requested_by.department_id != kitchen.id
    ):
        raise PermissionDenied

    if dp.requested_by_id != request.user.id and not request.user.is_department_head:
        raise PermissionDenied

    items = list(dp.items.select_for_update().select_related("product"))
    if not items:
        messages.error(request, "This direct purchase has no items to receive.")
        return redirect("kitchen_incoming_deliveries")

    from accounting.services.direct_purchase_accounting import (
        direct_purchase_paid_value,
        direct_purchase_received_value,
        post_direct_purchase_receipt,
    )
    prior_received_value = direct_purchase_received_value(dp)
    paid_to_date = direct_purchase_paid_value(dp.supplier.hotel, dp)
    advance_remaining = max(
        paid_to_date - prior_received_value,
        Decimal("0.00"),
    )

    # Validate every submitted quantity before changing any stock.
    receipt_quantities = {}
    total_to_receive = Decimal("0.000")
    for item in items:
        if item.quantity <= 0:
            raise ValidationError(
                f"Ordered quantity for {item.product.name} must be greater than zero."
            )
        if not item.unit_cost.is_finite() or item.unit_cost < 0:
            raise ValidationError(
                f"Unit cost for {item.product.name} cannot be negative."
            )
        if item.product.hotel_id != kitchen.hotel_id:
            raise PermissionDenied

        # New receiving forms submit supplier purchase units. Accept the old
        # base-unit field only for compatibility with older bookmarked forms.
        purchase_field = f"received_purchase_{item.pk}"
        base_field = f"received_{item.pk}"
        if purchase_field in request.POST:
            raw_quantity = request.POST.get(purchase_field, "0").strip()
            input_is_purchase_unit = True
        else:
            raw_quantity = request.POST.get(base_field, "0").strip()
            input_is_purchase_unit = False
        try:
            entered_quantity = Decimal(raw_quantity)
        except (InvalidOperation, TypeError, ValueError):
            messages.error(request, f"Enter a valid received quantity for {item.product.name}.")
            return redirect("kitchen_incoming_deliveries")

        if not entered_quantity.is_finite() or entered_quantity < 0:
            messages.error(request, f"Received quantity for {item.product.name} must be zero or greater.")
            return redirect("kitchen_incoming_deliveries")

        received_now = (
            (entered_quantity * item.conversion_multiplier).quantize(Decimal("0.001"))
            if input_is_purchase_unit else entered_quantity
        )
        if received_now > item.outstanding_quantity:
            maximum = item.outstanding_purchase_quantity if input_is_purchase_unit else item.outstanding_quantity
            unit = (item.purchase_unit or item.product.base_unit) if input_is_purchase_unit else item.product.base_unit
            messages.error(
                request,
                f"Received quantity for {item.product.name} exceeds the outstanding "
                f"quantity ({maximum} {unit}).",
            )
            return redirect("kitchen_incoming_deliveries")

        receipt_quantities[item.pk] = received_now
        total_to_receive += received_now

    if total_to_receive <= 0:
        messages.error(request, "Enter a positive quantity for at least one item to receive.")
        return redirect("kitchen_incoming_deliveries")

    for item in items:
        received_now = receipt_quantities[item.pk]
        if received_now == 0:
            continue

        stock, _ = Stock.objects.select_for_update().get_or_create(
            product=item.product,
            department=kitchen,
            defaults={"quantity": 0},
        )
        stock.quantity += received_now
        stock.save(update_fields=["quantity"])

        new_total_received = item.quantity_received + received_now
        StockMovement.objects.create(
            product=item.product,
            to_department=kitchen,
            quantity=received_now,
            movement_type="IN",
            created_by=request.user,
            reference=f"DP-{dp.id}-ITEM-{item.pk}-TOTAL-{new_total_received}",
        )

        # Preserve the purchase's unit cost in a separate FIFO layer for
        # each partial delivery. Quantities are already in the base unit.
        StockCostLayer.objects.create(
            product=item.product,
            department=kitchen,
            purchase_item=None,
            source_reference=f"DP-{dp.id}-ITEM-{item.pk}",
            quantity_received=received_now,
            quantity_remaining=received_now,
            unit_cost=item.unit_cost,
            is_opening_balance=False,
        )

        # Recognize only goods physically received. If the supplier was paid
        # in advance, apply that asset first; any remaining value becomes AP.
        advance_applied = post_direct_purchase_receipt(
            purchase=dp,
            item=item,
            received_now=received_now,
            advance_available=advance_remaining,
            created_by=request.user,
        )
        advance_remaining = max(
            advance_remaining - advance_applied,
            Decimal("0.00"),
        )

        item.quantity_received = new_total_received
        item.save(update_fields=["quantity_received"])

    all_received = all(
        item.quantity_received >= item.quantity
        for item in items
    )
    dp.status = "RECEIVED" if all_received else "PARTIALLY_RECEIVED"
    update_fields = ["status"]
    if all_received:
        dp.received_at = timezone.now()
        update_fields.append("received_at")

        # Recognize staff-funded urgent purchases only after all goods are verified.
        if dp.urgent_purchase and dp.payment_source == "STAFF_FUNDS":
            from accounting.models import JournalEntry, StaffReimbursement
            from accounting.services.journal import get_system_account, record_transaction

            hotel = dp.supplier.hotel
            reimbursement = StaffReimbursement.objects.select_for_update().filter(
                direct_purchase=dp, hotel=hotel
            ).first()
            if reimbursement is None and dp.requested_by_id:
                reimbursement = StaffReimbursement.objects.create(
                    hotel=hotel, direct_purchase=dp, claimant=dp.requested_by,
                    amount=dp.total_cost, status="PENDING",
                )
            if reimbursement is not None:
                amount = Decimal(str(dp.total_cost or "0.00"))
                if amount <= 0:
                    raise ValidationError("The verified purchase total must be positive before accounting recognition.")
                reference = f"STAFF-REIMB-{reimbursement.pk}-OBL"
                liability = JournalEntry.objects.filter(
                    hotel=hotel, reference=reference, entry_type="PURCHASE"
                ).first()
                if liability is None:
                    inventory_account = get_system_account(hotel, "inventory_asset")
                    payable_account = get_system_account(hotel, "accounts_payable")
                    liability = record_transaction(
                        debit_account=inventory_account, credit_account=payable_account,
                        amount=amount, description=f"Verified staff-funded urgent purchase DP-{dp.pk}",
                        hotel=hotel, created_by=request.user, entry_type="PURCHASE", reference=reference,
                    )
                reimbursement.liability_journal = liability
                reimbursement.save(update_fields=["liability_journal"])
    else:
        dp.received_at = None
        update_fields.append("received_at")
    dp.save(update_fields=update_fields)

    req = dp.ingredient_request
    if req:
        req.update_issue_status()

    if all_received:
        messages.success(request, f"Direct Purchase #{dp.id} fully received.")
    else:
        outstanding = sum(
            (item.outstanding_quantity for item in items),
            Decimal("0.000"),
        )
        messages.success(
            request,
            f"Partial delivery recorded for Direct Purchase #{dp.id}. "
            f"{outstanding} unit(s) remain outstanding.",
        )
    return redirect("kitchen_incoming_deliveries")


@role_required("KITCHEN", "MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR", "ACCOUNTANT", "CHIEF_ACCOUNTANT")

def direct_purchase_detail(request, pk):
    from accounting.models import SupplierPayment
    from decimal import Decimal

    dp = get_object_or_404(
        DirectPurchase.objects
        .select_related("supplier", "supplier__hotel", "ingredient_request", "requested_by", "approved_by", "paid_by")
        .prefetch_related("items__product"),
        pk=pk,
        supplier__hotel__in=get_accessible_hotels(request.user),
    )

    if request.user.role == "KITCHEN" and (
        dp.requested_by_id != request.user.id
        or dp.status != "DRAFT"
    ):
        # Kitchen requesters may inspect their own unapproved draft only.
        # Once management approves it, fulfilment moves to the delivery queue;
        # financial purchase details remain restricted to management/finance.
        raise PermissionDenied

    payments = SupplierPayment.objects.filter(
        hotel_id=dp.supplier.hotel_id,
        source_type="DIRECT",
        source_id=dp.pk,
    ).select_related("payment_account", "created_by", "journal_entry").order_by("-payment_date", "-pk")
    paid_to_date = payments.aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    purchase_total = Decimal(str(dp.total_cost or "0.00"))
    payment_outstanding = max(Decimal("0.00"), purchase_total - paid_to_date)
    can_manage_payment = (
        request.user.role == "DIRECTOR"
        and dp.status in {"APPROVED", "PAID", "PARTIALLY_RECEIVED", "RECEIVED"}
    )

    return render(
        request,
        "kitchen/direct_purchase/detail.html",
        {
            "dp": dp,
            "payments": payments,
            "paid_to_date": paid_to_date,
            "payment_outstanding": payment_outstanding,
            "payment_complete": purchase_total > 0 and payment_outstanding == 0,
            "can_manage_payment": can_manage_payment,
            "payment_url": f"/accounting/supplier-payments/?hotel={dp.supplier.hotel_id}",
            "can_receive": (
                request.user.role == "KITCHEN"
                and dp.status in ("APPROVED", "PAID", "PARTIALLY_RECEIVED")
            ),
        },
    )

@role_required("KITCHEN")
def production_history(request):

    hotels = get_accessible_hotels(request.user)

    batches = (
        ProductionBatch.objects
        .select_related(
            "recipe",
            "recipe__product",
            "produced_by",
            "produced_by__department",
        )
    )

    # Kitchen staff can only see their own production history.
    if request.user.role == "KITCHEN":
        batches = batches.filter(
            produced_by=request.user
        )

    # Management can only see production belonging to accessible hotels.
    else:
        batches = batches.filter(
            produced_by__department__hotel__in=hotels
        )

    # -----------------------------
    # Filters
    # -----------------------------
    date_from = request.GET.get("from")
    date_to = request.GET.get("to")
    recipe_id = request.GET.get("recipe")
    produced_by = request.GET.get("user")

    ordering = request.GET.get("sort", "-created_at")

    allowed_sort = ["created_at", "-created_at"]

    if ordering not in allowed_sort:
        ordering = "-created_at"

    if date_from:
        batches = batches.filter(
            created_at__date__gte=date_from
        )

    if date_to:
        batches = batches.filter(
            created_at__date__lte=date_to
        )

    if recipe_id:
        batches = batches.filter(
            recipe_id=recipe_id
        )

    if produced_by:
        batches = batches.filter(
            produced_by_id=produced_by
        )

    batches = batches.order_by(ordering)

    # -----------------------------
    # Filter options must follow
    # the same hotel scope.
    # -----------------------------
    recipes = Recipe.objects.filter(
        is_active=True,
        product__hotel__in=hotels,
    ).order_by("name")

    users = User.objects.filter(
        role="KITCHEN",
        department__hotel__in=hotels,
        is_active=True,
    ).order_by("username")

    return render(
        request,
        "kitchen/production/history.html",
        {
            "batches": batches,
            "recipes": recipes,
            "users": users,
            "filters": request.GET,
            "ordering": ordering,
        }
    )

@role_required("KITCHEN")
@require_POST
@transaction.atomic
def recipe_version_draft_create(request, recipe_id):
    if not request.user.is_department_head:
        raise PermissionDenied("Only the Kitchen Department Head can create recipe versions.")

    hotels = get_accessible_hotels(request.user)
    recipe = get_object_or_404(
        Recipe.objects.select_for_update().select_related("product"),
        pk=recipe_id,
        product__hotel__in=hotels,
    )
    if not request.user.department or request.user.department.department_type != "KITCHEN":
        raise PermissionDenied("A Kitchen Department Head is required.")

    latest_number = recipe.versions.order_by("-version_number").values_list(
        "version_number", flat=True
    ).first() or 0
    version = RecipeVersion.objects.create(
        recipe=recipe,
        version_number=latest_number + 1,
        status="DRAFT",
        created_by=request.user,
        change_note=request.POST.get("change_note", "").strip(),
    )

    # Once a recipe has an approved snapshot, that snapshot is the source
    # of truth for the next draft. Legacy RecipeItem rows are only the
    # bootstrap source for recipes that have never been versioned.
    if recipe.active_version_id:
        source_items = recipe.active_version.items.select_related("ingredient").all()
    else:
        source_items = recipe.items.select_related("ingredient").all()

    for item in source_items:
        # New drafts adopt the current product preparation configuration.
        # Approved snapshots remain unchanged and immutable.
        prep_required = bool(item.ingredient.requires_preparation)
        portion_size = item.ingredient.standard_portion_size
        portion_unit = item.ingredient.portion_unit or "portion"
        was_prepared = bool(getattr(item, "requires_preparation", False))
        snapshot_quantity = Decimal(item.quantity)
        if prep_required and not was_prepared:
            if not portion_size or Decimal(portion_size) <= 0:
                raise ValidationError(f"Configure a standard portion size for {item.ingredient}.")
            snapshot_quantity = (snapshot_quantity / Decimal(portion_size)).quantize(Decimal("0.001"))
        elif was_prepared and not prep_required:
            old_size = getattr(item, "portion_size", None)
            if old_size:
                snapshot_quantity = snapshot_quantity * Decimal(old_size)
        snapshot_tolerance = item.tolerance_quantity
        if snapshot_tolerance is not None and prep_required and not was_prepared:
            snapshot_tolerance = (Decimal(snapshot_tolerance) / Decimal(portion_size)).quantize(Decimal("0.001"))
        elif snapshot_tolerance is not None and was_prepared and not prep_required:
            snapshot_tolerance = Decimal(snapshot_tolerance) * Decimal(getattr(item, "portion_size", None) or 1)
        snapshot_unit = portion_unit if prep_required else item.ingredient.base_unit
        RecipeVersionItem.objects.create(
            recipe_version=version,
            ingredient=item.ingredient,
            quantity=snapshot_quantity,
            unit=snapshot_unit,
            requires_preparation=prep_required,
            portion_size=portion_size if prep_required else None,
            portion_unit=portion_unit,
            control_mode=item.control_mode,
            tolerance_percent=item.tolerance_percent,
            tolerance_quantity=snapshot_tolerance,
        )

    messages.success(
        request,
        f"Draft version {version.version_number} created. Review it before approval."
    )
    return redirect("kitchen_recipe_version_history", recipe_id=recipe.pk)


@role_required("KITCHEN")
@require_POST
@transaction.atomic
def recipe_version_item_update(request, version_id, item_id):
    """Edit one ingredient on a draft only; persist converted base-unit quantity."""
    if not request.user.is_department_head:
        raise PermissionDenied("Only the Kitchen Department Head can edit recipe drafts.")

    hotels = get_accessible_hotels(request.user)
    version = get_object_or_404(
        RecipeVersion.objects.select_for_update().select_related("recipe__product"),
        pk=version_id,
        recipe__product__hotel__in=hotels,
    )
    if (
        version.status != "DRAFT"
        or not request.user.department
        or request.user.department.department_type != "KITCHEN"
        or request.user.department.hotel_id != version.recipe.product.hotel_id
    ):
        raise PermissionDenied("Only your hotel's Kitchen Head can edit draft recipe versions.")

    item = get_object_or_404(
        RecipeVersionItem.objects.select_for_update().select_related("ingredient"),
        pk=item_id,
        recipe_version=version,
    )
    try:
        quantity = Decimal(request.POST.get("quantity", ""))
        if not quantity.is_finite() or quantity <= 0:
            raise ValidationError("Quantity must be a finite number greater than zero.")
        entered_unit = request.POST.get("unit", "").strip()
        if item.requires_preparation:
            if entered_unit and entered_unit.lower() != item.portion_unit.lower():
                raise ValidationError(f"Use {item.portion_unit} for this prepared ingredient.")
            base_quantity, target_unit = quantity, item.portion_unit
        else:
            base_unit = item.ingredient.base_unit.strip()
            from .unit_conversion import convert_quantity
            base_quantity, target_unit = convert_quantity(quantity, entered_unit, base_unit), base_unit
        if base_quantity <= 0:
            raise ValidationError("Converted quantity must be greater than zero.")
    except (InvalidOperation, TypeError, ValueError, ValidationError) as exc:
        messages.error(request, str(exc) or "Enter a valid quantity and unit.")
        return redirect("kitchen_recipe_version_history", recipe_id=version.recipe_id)

    update_fields = ["quantity", "unit"]
    item.quantity = base_quantity
    item.unit = target_unit

    # Keep compatibility with existing quantity-only forms, while allowing
    # the recipe editor to update variance controls when those fields are posted.
    if "control_mode" in request.POST:
        control_mode = request.POST.get("control_mode", "").strip()
        if control_mode not in {"STRICT", "TOLERANCE", "FLEXIBLE"}:
            messages.error(request, "Choose a valid recipe control mode.")
            return redirect("kitchen_recipe_version_history", recipe_id=version.recipe_id)
        item.control_mode = control_mode
        update_fields.append("control_mode")
    if "tolerance_percent" in request.POST:
        try:
            tolerance = Decimal(request.POST.get("tolerance_percent", "0"))
            if not tolerance.is_finite() or tolerance < 0 or tolerance > 100:
                raise ValidationError("Percentage tolerance must be between 0 and 100.")
        except (InvalidOperation, TypeError, ValueError, ValidationError) as exc:
            messages.error(request, str(exc) or "Enter a valid percentage tolerance.")
            return redirect("kitchen_recipe_version_history", recipe_id=version.recipe_id)
        item.tolerance_percent = tolerance
        update_fields.append("tolerance_percent")
    if "tolerance_quantity" in request.POST:
        try:
            absolute_raw = request.POST.get("tolerance_quantity", "").strip()
            absolute_tolerance = Decimal(absolute_raw) if absolute_raw else None
            if absolute_tolerance is not None and (
                not absolute_tolerance.is_finite() or absolute_tolerance < 0
            ):
                raise ValidationError("Absolute quantity tolerance must be finite and non-negative.")
        except (InvalidOperation, TypeError, ValueError, ValidationError) as exc:
            messages.error(request, str(exc) or "Enter a valid absolute tolerance.")
            return redirect("kitchen_recipe_version_history", recipe_id=version.recipe_id)
        item.tolerance_quantity = absolute_tolerance
        update_fields.append("tolerance_quantity")

    item.save(update_fields=update_fields)
    messages.success(
        request,
        f"Updated {item.ingredient.name}: {base_quantity} {target_unit} per portion."
    )
    return redirect("kitchen_recipe_version_history", recipe_id=version.recipe_id)


@role_required("KITCHEN")
@require_POST
@transaction.atomic
def recipe_version_item_add(request, version_id):
    """Add one or more ingredients to a draft snapshot in a single atomic submission."""
    if not request.user.is_department_head:
        raise PermissionDenied("Only the Kitchen Department Head can edit recipe drafts.")
    hotels = get_accessible_hotels(request.user)
    version = get_object_or_404(
        RecipeVersion.objects.select_for_update().select_related("recipe__product"),
        pk=version_id, recipe__product__hotel__in=hotels,
    )
    if (
        version.status != "DRAFT" or not request.user.department
        or request.user.department.department_type != "KITCHEN"
        or request.user.department.hotel_id != version.recipe.product.hotel_id
    ):
        raise PermissionDenied("Only your hotel's Kitchen Head can edit draft recipe versions.")

    ingredient_ids = request.POST.getlist("ingredient_id")
    quantities = request.POST.getlist("quantity")
    units = request.POST.getlist("unit")
    modes = request.POST.getlist("control_mode")
    tolerances = request.POST.getlist("tolerance_percent")
    absolute_values = request.POST.getlist("tolerance_quantity")
    existing_ids = set(version.items.values_list("ingredient_id", flat=True))
    submitted_ids, rows = set(), []

    try:
        if not ingredient_ids:
            raise ValidationError("Add at least one ingredient row.")
        for index, raw_id in enumerate(ingredient_ids):
            raw_id = (raw_id or "").strip()
            raw_quantity = quantities[index] if index < len(quantities) else ""
            if not raw_id and not raw_quantity.strip():
                continue
            if not raw_id:
                raise ValidationError(f"Row {index + 1}: choose an ingredient.")
            if not raw_quantity.strip():
                raise ValidationError(f"Row {index + 1}: enter a quantity.")
            try:
                ingredient = Product.objects.get(
                    pk=raw_id, hotel_id=version.recipe.product.hotel_id, product_type="RAW",
                )
            except (Product.DoesNotExist, ValueError, TypeError):
                raise ValidationError(f"Row {index + 1}: choose a valid raw ingredient from this hotel.")
            if ingredient.pk in existing_ids or ingredient.pk in submitted_ids:
                raise ValidationError(f"{ingredient.name} is already in this recipe draft. Combine it into one row.")

            quantity = Decimal(raw_quantity)
            if not quantity.is_finite() or quantity <= 0:
                raise ValidationError(f"Row {index + 1}: quantity must be greater than zero.")
            entered_unit = (units[index] if index < len(units) else "").strip()
            if ingredient.requires_preparation:
                recipe_unit = ingredient.portion_unit or "portion"
                if entered_unit and entered_unit.lower() != recipe_unit.lower():
                    raise ValidationError(f"Row {index + 1}: use {recipe_unit} for {ingredient.name}.")
                saved_quantity = quantity
            else:
                from .unit_conversion import convert_quantity
                recipe_unit = (ingredient.base_unit or "").strip()
                saved_quantity = convert_quantity(quantity, entered_unit, recipe_unit)
            if saved_quantity <= 0:
                raise ValidationError(f"Row {index + 1}: quantity must be greater than zero.")

            mode = (modes[index] if index < len(modes) else "STRICT").strip() or "STRICT"
            if mode not in {"STRICT", "TOLERANCE", "FLEXIBLE"}:
                raise ValidationError(f"Row {index + 1}: choose a valid control mode.")
            tolerance = Decimal((tolerances[index] if index < len(tolerances) else "0") or "0")
            if not tolerance.is_finite() or tolerance < 0 or tolerance > 100:
                raise ValidationError(f"Row {index + 1}: tolerance must be between 0 and 100.")
            absolute_raw = absolute_values[index].strip() if index < len(absolute_values) else ""
            absolute_tolerance = Decimal(absolute_raw) if absolute_raw else None
            if absolute_tolerance is not None and (
                not absolute_tolerance.is_finite() or absolute_tolerance < 0
            ):
                raise ValidationError(f"Row {index + 1}: absolute tolerance must be non-negative.")
            rows.append((ingredient, saved_quantity, recipe_unit, mode, tolerance, absolute_tolerance))
            submitted_ids.add(ingredient.pk)

        if not rows:
            raise ValidationError("Add at least one complete ingredient row.")
    except (InvalidOperation, TypeError, ValueError, ValidationError) as exc:
        messages.error(request, str(exc) or "Check the ingredient rows and quantities.")
        return redirect("kitchen_recipe_version_history", recipe_id=version.recipe_id)

    RecipeVersionItem.objects.bulk_create([
        RecipeVersionItem(
            recipe_version=version, ingredient=ingredient, quantity=quantity, unit=unit,
            requires_preparation=ingredient.requires_preparation,
            portion_size=ingredient.standard_portion_size if ingredient.requires_preparation else None,
            portion_unit=ingredient.portion_unit or "portion",
            control_mode=mode, tolerance_percent=tolerance, tolerance_quantity=absolute,
        )
        for ingredient, quantity, unit, mode, tolerance, absolute in rows
    ])
    messages.success(request, f"Added {len(rows)} ingredient{'s' if len(rows) != 1 else ''} to draft version {version.version_number}.")
    return redirect("kitchen_recipe_version_history", recipe_id=version.recipe_id)

@role_required("KITCHEN")
@require_POST
@transaction.atomic
def recipe_version_item_remove(request, version_id, item_id):
    """Remove an ingredient from a draft snapshot only."""
    if not request.user.is_department_head:
        raise PermissionDenied("Only the Kitchen Department Head can edit recipe drafts.")

    hotels = get_accessible_hotels(request.user)
    version = get_object_or_404(
        RecipeVersion.objects.select_for_update().select_related("recipe__product"),
        pk=version_id,
        recipe__product__hotel__in=hotels,
    )
    if (
        version.status != "DRAFT"
        or not request.user.department
        or request.user.department.department_type != "KITCHEN"
        or request.user.department.hotel_id != version.recipe.product.hotel_id
    ):
        raise PermissionDenied("Only your hotel's Kitchen Head can edit draft recipe versions.")

    item = get_object_or_404(
        RecipeVersionItem.objects.select_for_update(),
        pk=item_id,
        recipe_version=version,
    )
    ingredient_name = item.ingredient.name
    item.delete()
    messages.success(request, f"Removed {ingredient_name} from draft version {version.version_number}.")
    return redirect("kitchen_recipe_version_history", recipe_id=version.recipe_id)


@role_required("KITCHEN")
@require_POST
@transaction.atomic
def recipe_version_approve(request, version_id):
    if not request.user.is_department_head:
        raise PermissionDenied("Only the Kitchen Department Head can approve recipe versions.")

    hotels = get_accessible_hotels(request.user)
    version = get_object_or_404(
        RecipeVersion.objects.select_for_update().select_related("recipe__product"),
        pk=version_id,
        recipe__product__hotel__in=hotels,
    )
    if (
        not request.user.department
        or request.user.department.department_type != "KITCHEN"
        or request.user.department.hotel_id != version.recipe.product.hotel_id
    ):
        raise PermissionDenied("You can only approve recipes for your own hotel's kitchen.")

    if version.status != "DRAFT":
        messages.error(request, "Only draft recipe versions can be approved.")
        return redirect("kitchen_recipe_version_history", recipe_id=version.recipe_id)

    items = list(version.items.select_related("ingredient"))
    if not items:
        messages.error(request, "A recipe version must contain at least one ingredient.")
        return redirect("kitchen_recipe_version_history", recipe_id=version.recipe_id)

    for item in items:
        if item.quantity <= 0:
            messages.error(request, f"Quantity for {item.ingredient.name} must be greater than zero.")
            return redirect("kitchen_recipe_version_history", recipe_id=version.recipe_id)
        if item.ingredient.product_type != "RAW":
            messages.error(request, f"{item.ingredient.name} is not a RAW ingredient.")
            return redirect("kitchen_recipe_version_history", recipe_id=version.recipe_id)
        if item.ingredient.hotel_id != version.recipe.product.hotel_id:
            messages.error(request, "Recipe ingredients and finished food must belong to the same hotel.")
            return redirect("kitchen_recipe_version_history", recipe_id=version.recipe_id)
        if not item.ingredient.departments.filter(pk=request.user.department_id).exists():
            messages.error(
                request,
                f"{item.ingredient.name} is not assigned to this kitchen.",
            )
            return redirect("kitchen_recipe_version_history", recipe_id=version.recipe_id)

    now = timezone.now()
    RecipeVersion.objects.filter(
        recipe=version.recipe,
        status="APPROVED",
    ).exclude(pk=version.pk).update(status="SUPERSEDED")

    version.status = "APPROVED"
    version.approved_by = request.user
    version.approved_at = now
    version.save(update_fields=["status", "approved_by", "approved_at"])

    version.recipe.active_version = version
    version.recipe.version = version.version_number
    version.recipe.save(update_fields=["active_version", "version"])

    messages.success(request, f"Recipe version {version.version_number} approved and activated.")
    return redirect("kitchen_recipe_version_history", recipe_id=version.recipe_id)


@role_required("KITCHEN", "MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR")
def recipe_version_history(request, recipe_id):
    hotels = get_accessible_hotels(request.user)
    recipe = get_object_or_404(
        Recipe.objects.select_related("product", "active_version"),
        pk=recipe_id,
        product__hotel__in=hotels,
    )

    # Kitchen users can only view recipes belonging to their own hotel.
    if request.user.role == "KITCHEN":
        department = request.user.department
        if not department or department.hotel_id != recipe.product.hotel_id:
            raise PermissionDenied

    versions = (
        recipe.versions
        .select_related("created_by", "approved_by")
        .prefetch_related("items__ingredient")
        .order_by("-version_number")
    )
    available_ingredients = Product.objects.filter(
        hotel_id=recipe.product.hotel_id,
        product_type="RAW",
    ).order_by("name")
    if hasattr(Product, "is_active"):
        available_ingredients = available_ingredients.filter(is_active=True)

    return render(
        request,
        "kitchen/recipe_version_history.html",
        {
            "recipe": recipe,
            "versions": versions,
            "available_ingredients": available_ingredients,
        },
    )


@role_required("KITCHEN", "MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR", "ACCOUNTANT", "CHIEF_ACCOUNTANT")
def production_detail(request, pk):

    hotels = get_accessible_hotels(request.user)

    batch = get_object_or_404(
        ProductionBatch.objects
        .select_related(
            "recipe",
            "recipe__product",
            "produced_by",
            "produced_by__department",
        )
        .prefetch_related(
            "ingredient_usages__ingredient"
        ),
        pk=pk,
        produced_by__department__hotel__in=hotels,
    )

    if (
        request.user.role == "KITCHEN"
        and batch.produced_by != request.user
    ):
        raise PermissionDenied

    from django.db.models import Sum

    production_cost = batch.total_cost()
    variance_cost_estimate = batch.calculate_variance_cost()
    allocations = (
        StockMovementCostAllocation.objects
        .filter(
            movement__reference=f"PROD-{batch.pk}",
            movement__movement_type="OUT",
        )
        .values("cost_layer__product_id")
        .annotate(total_cost=Sum("total_cost"), total_quantity=Sum("quantity"))
    )
    allocations_by_ingredient = {
        row["cost_layer__product_id"]: row
        for row in allocations
    }

    ingredient_cost_rows = []
    for usage in batch.ingredient_usages.all():
        allocation = allocations_by_ingredient.get(usage.ingredient_id, {})
        ingredient_cost_rows.append({
            "usage": usage,
            "fifo_cost": allocation.get("total_cost") or Decimal("0.00"),
            "costed_quantity": allocation.get("total_quantity") or Decimal("0.000"),
            "estimated_variance_cost": (
                max(usage.variance, Decimal("0.000")) * usage.ingredient.cost_price
            ),
        })

    return render(
        request,
        "kitchen/production/detail.html",
        {
            "batch": batch,
            "production_cost": production_cost,
            "cost_per_portion": (
                production_cost / Decimal(batch.quantity_produced)
                if batch.quantity_produced else Decimal("0.00")
            ),
            "variance_cost_estimate": variance_cost_estimate,
            "ingredient_cost_rows": ingredient_cost_rows,
            "has_uncosted_usage": batch.ingredient_usages.filter(uncosted_quantity__gt=0).exists(),
            "is_management_view": request.user.role in {"MANAGER", "ADMIN", "DIRECTOR"},
        }
    )


@role_required("KITCHEN")
@require_POST
@transaction.atomic
def kitchen_ticket_start(request, ticket_id):

    ticket = get_object_or_404(
        KitchenTicket.objects.select_for_update().select_related("order__department"),
        id=ticket_id,
        order__department__hotel__in=get_accessible_hotels(request.user),
    )

    if ticket.status != "NEW":
        messages.error(request, "Ticket already started.")
        return redirect("kitchen_dashboard")

    try:
        eta_minutes = int(request.POST.get("eta_minutes", ""))
        if eta_minutes < 1:
            raise ValueError
    except (TypeError, ValueError):
        messages.error(request, "Enter a valid cooking time of at least one minute.")
        return redirect("kitchen_dashboard")

    # Fresh-made ticket lines consume their held raw ingredients through FIFO
    # at the moment preparation starts. The transaction makes stock, reservation
    # status and the corresponding journal posting all-or-nothing.
    fresh_lines = ticket.items.filter(fulfillment_source="MADE_TO_ORDER").select_related(
        "menu_item__product", "recipe_version"
    )
    for ticket_item in fresh_lines:
        from kitchen.services.pos_fulfillment import consume_recipe_reservations
        result = consume_recipe_reservations(ticket_item=ticket_item, user=request.user)
        cost = Decimal(str(result["total_cost"])).quantize(Decimal("0.01"))
        if cost <= 0:
            continue

        from accounting.services.journal import record_transaction
        if ticket.order.is_complimentary_breakfast:
            from accounting.models import Account
            from accounting.constants import COMPLIMENTARY_MEALS_EXPENSE
            expense, _ = Account.objects.get_or_create(
                hotel=ticket.order.department.hotel,
                code="5310",
                defaults={
                    "name": "Complimentary Meals Expense",
                    "account_type": "expense",
                    "system_key": COMPLIMENTARY_MEALS_EXPENSE,
                    "is_system": True,
                    "allow_posting": True,
                    "allow_manual_entries": False,
                    "is_active": True,
                },
            )
            if (
                expense.system_key != COMPLIMENTARY_MEALS_EXPENSE
                or expense.account_type != "expense"
                or not expense.is_system
                or not expense.is_active
                or not expense.allow_posting
            ):
                raise ValidationError("Configure the Complimentary Meals Expense account before preparing this order.")
            record_transaction(
                debit_account=expense,
                credit_system_key="inventory_asset",
                amount=cost,
                description=f"Fresh complimentary food ingredients for POS Order #{ticket.order_id}",
                hotel=ticket.order.department.hotel,
                created_by=request.user,
                entry_type="COMPLIMENTARY_MEAL",
                reference=f"FRESH-FOOD-COGS-{ticket_item.pk}",
            )
        else:
            record_transaction(
                debit_system_key="cost_of_goods_sold",
                credit_system_key="inventory_asset",
                amount=cost,
                description=f"Fresh food ingredient COGS for POS Order #{ticket.order_id}",
                hotel=ticket.order.department.hotel,
                created_by=request.user,
                entry_type="COGS",
                reference=f"FRESH-FOOD-COGS-{ticket_item.pk}",
            )

    ticket.status = "PREPARING"
    ticket.eta_minutes = eta_minutes
    ticket.started_at = timezone.now()
    ticket.accepted_by = request.user

    ticket.save(update_fields=["status", "eta_minutes", "started_at", "accepted_by"])

    return redirect("kitchen_dashboard")



@role_required("KITCHEN")
@require_POST
@transaction.atomic
def kitchen_ticket_ready(request, ticket_id):

    ticket = get_object_or_404(
        KitchenTicket.objects.select_for_update().select_related("order__department"),
        id=ticket_id,
        order__department__hotel__in=get_accessible_hotels(request.user),
    )

    if ticket.status != "PREPARING":
        messages.warning(request, "Only a ticket currently being prepared can be marked ready.")
        return redirect("kitchen_dashboard")

    ticket.status = "READY"
    ticket.save(update_fields=["status"])

    return redirect("kitchen_dashboard")

@role_required("KITCHEN")
@require_POST
@transaction.atomic
def kitchen_ticket_served(request, ticket_id):

    ticket = get_object_or_404(
        KitchenTicket.objects.select_for_update().select_related("order__department"),
        id=ticket_id,
        order__department__hotel__in=get_accessible_hotels(request.user),
    )

    if ticket.status == "SERVED":
        messages.warning(
            request,
            "Ticket already served."
        )
        return redirect("kitchen_dashboard")

    if ticket.status != "READY":
        messages.warning(
            request,
            "Only ready tickets can be served."
        )
        return redirect("kitchen_dashboard")

    ticket.status = "SERVED"
    ticket.save(update_fields=["status"])

    messages.success(
        request,
        "Order served."
    )

    return redirect("kitchen_dashboard")

@role_required("KITCHEN")
def kitchen_stock(request):
    """Unified Kitchen stock view: shared stock for staff, all stock for Head Chef."""
    department = _current_kitchen(request.user)
    is_head = _is_head_chef(request.user, department)

    scope = request.GET.get("scope", "ALL" if is_head else "GENERAL").upper()
    if not is_head or scope not in {"ALL", "GENERAL", "RESTRICTED"}:
        scope = "GENERAL"

    product_type = request.GET.get("type", "").upper()
    valid_types = {value for value, _label in Product.PRODUCT_TYPE}
    if product_type not in valid_types:
        product_type = ""

    products = Product.objects.filter(
        hotel_id=department.hotel_id,
        is_active=True,
        product_type__in=("RAW", "FOOD", "SNACK", "DRINK"),
    ).filter(
        Q(departments=department)
        | Q(restricted_stock_layers__department=department)
    ).distinct().order_by("product_type", "name")

    if product_type:
        products = products.filter(product_type=product_type)

    general_rows = Stock.objects.filter(
        department=department,
        product__in=products,
    ).values("product_id", "quantity")

    general_balances = {
        row["product_id"]: row["quantity"]
        for row in general_rows
    }

    restricted_balances = {}
    if is_head:
        restricted_rows = (
            KitchenRestrictedStockLayer.objects.filter(
                department=department,
                product__in=products,
                quantity_remaining__gt=0,
            )
            .values("product_id")
            .annotate(quantity=Sum("quantity_remaining"))
        )
        restricted_balances = {
            row["product_id"]: row["quantity"]
            for row in restricted_rows
        }

    # Ingredients that require preparation are operationally usable only as
    # prepared portions. Keep their raw bulk balance separate and never add
    # quantities expressed in different units.
    prepared_balances = {
        row.product_id: row.quantity
        for row in PreparedIngredientStock.objects.filter(
            department=department,
            product__in=products,
        )
    }

    stock_rows = []
    for product in products:
        bulk_quantity = general_balances.get(product.pk, Decimal("0.000"))
        prepared_quantity = prepared_balances.get(product.pk, Decimal("0.000"))
        requires_preparation = bool(
            product.product_type == "RAW" and product.requires_preparation
        )
        general_quantity = prepared_quantity if requires_preparation else bulk_quantity
        restricted_quantity = restricted_balances.get(product.pk, Decimal("0.000"))
        if scope == "GENERAL" and general_quantity <= 0:
            continue
        if scope == "RESTRICTED" and restricted_quantity <= 0:
            continue
        if scope == "ALL" and general_quantity <= 0 and restricted_quantity <= 0:
            continue
        stock_rows.append({
            "product": product,
            "general_quantity": general_quantity,
            "bulk_quantity": bulk_quantity,
            "prepared_quantity": prepared_quantity,
            "requires_preparation": requires_preparation,
            "display_unit": product.portion_unit if requires_preparation else product.base_unit,
            "restricted_quantity": restricted_quantity if is_head else None,
            "total_quantity": (
                None if requires_preparation
                else general_quantity + restricted_quantity if is_head
                else general_quantity
            ),
        })

    return render(request, "kitchen/stock/list.html", {
        "stock_rows": stock_rows,
        "is_head": is_head,
        "selected_scope": scope,
        "selected_type": product_type,
        "product_types": Product.PRODUCT_TYPE,
        "general_count": sum(1 for row in stock_rows if row["general_quantity"] > 0),
        "restricted_count": sum(1 for row in stock_rows if row["restricted_quantity"] and row["restricted_quantity"] > 0),
    })


def _current_kitchen(user):
    department = getattr(user, "department", None)
    if user.role != "KITCHEN" or not department or department.department_type != "KITCHEN":
        raise PermissionDenied("You must be assigned to a Kitchen department.")
    return department


def _is_head_chef(user, department):
    return bool(user.role == "KITCHEN" and user.department_id == department.pk and user.is_department_head)


@role_required("KITCHEN")
def kitchen_handover_list(request):
    department = _current_kitchen(request.user)
    handovers = KitchenShiftHandover.objects.filter(department=department).select_related(
        "outgoing_user", "incoming_user"
    ).prefetch_related("lines__location").order_by("-created_at")
    if not _is_head_chef(request.user, department):
        handovers = handovers.exclude(lines__location__access_level="RESTRICTED").distinct()
    return render(request, "kitchen/handover/list.html", {"handovers": handovers})


@role_required("KITCHEN")
def kitchen_handover_create(request):
    department = _current_kitchen(request.user)
    shared_locations = KitchenStorageLocation.objects.filter(
        department=department, access_level="SHARED", is_active=True
    )
    colleagues = User.objects.filter(
        role="KITCHEN", department=department, is_active=True
    ).exclude(pk=request.user.pk).order_by("first_name", "username")

    general_stock = (
        Stock.objects.filter(
            department=department,
            quantity__gt=0,
            product__is_active=True,
            product__product_type__in=("RAW", "FOOD", "SNACK", "DRINK"),
        )
        .select_related("product")
        .order_by("product__product_type", "product__name")
    )
    prepared_stock = (
        PreparedIngredientStock.objects.filter(
            department=department, quantity__gt=0,
            product__is_active=True, product__requires_preparation=True,
        ).select_related("product").order_by("product__name")
    )

    if request.method == "POST":
        incoming = get_object_or_404(colleagues, pk=request.POST.get("incoming_user"))
        rows = []
        try:
            # Registered products: the balance is read again from the database,
            # never trusted from a browser-submitted quantity.
            product_index = 0
            while f"product_id_{product_index}" in request.POST:
                product_id = request.POST.get(f"product_id_{product_index}", "").strip()
                location_id = request.POST.get(f"product_location_{product_index}", "").strip()
                if not product_id:
                    product_index += 1
                    continue
                stock = get_object_or_404(
                    Stock.objects.select_related("product"),
                    product_id=product_id,
                    department=department,
                    product__hotel_id=department.hotel_id,
                    product__is_active=True,
                    product__product_type__in=("RAW", "FOOD", "SNACK", "DRINK"),
                )
                location = shared_locations.get(pk=location_id)
                system_quantity = stock.quantity
                if request.POST.get(f"matches_system_{product_index}") == "on":
                    physical_quantity = system_quantity
                else:
                    raw_actual = request.POST.get(f"actual_quantity_{product_index}", "").strip()
                    physical_quantity = Decimal(raw_actual)
                    if not physical_quantity.is_finite() or physical_quantity < 0:
                        raise ValueError(f"Enter a valid physical count for {stock.product.name}.")
                rows.append({
                    "location": location, "product": stock.product,
                    "name": stock.product.name, "unit": stock.product.base_unit,
                    "system_quantity": system_quantity,
                    "quantity": physical_quantity,
                })
                product_index += 1

            # Prepared portions are held in a separate balance, not bulk Stock.
            prepared_index = 0
            while f"prepared_product_id_{prepared_index}" in request.POST:
                product_id = request.POST.get(f"prepared_product_id_{prepared_index}", "").strip()
                location_id = request.POST.get(f"prepared_product_location_{prepared_index}", "").strip()
                if not product_id:
                    prepared_index += 1
                    continue
                balance = get_object_or_404(
                    PreparedIngredientStock.objects.select_related("product"),
                    product_id=product_id, department=department,
                    product__hotel_id=department.hotel_id,
                    product__is_active=True, product__requires_preparation=True,
                )
                location = shared_locations.get(pk=location_id)
                system_quantity = balance.quantity
                if request.POST.get(f"matches_prepared_system_{prepared_index}") == "on":
                    physical_quantity = system_quantity
                else:
                    raw_actual = request.POST.get(
                        f"prepared_actual_quantity_{prepared_index}", ""
                    ).strip()
                    physical_quantity = Decimal(raw_actual)
                    if not physical_quantity.is_finite() or physical_quantity < 0:
                        raise ValueError(
                            f"Enter a valid physical portion count for {balance.product.name}."
                        )
                rows.append({
                    "location": location, "product": balance.product,
                    "name": balance.product.name, "unit": balance.product.portion_unit,
                    "system_quantity": system_quantity, "quantity": physical_quantity,
                    "stock_kind": "PREPARED",
                })
                prepared_index += 1

            # Manual lines remain available for unregistered items.
            manual_index = 0
            while f"manual_item_name_{manual_index}" in request.POST:
                name = request.POST.get(f"manual_item_name_{manual_index}", "").strip()
                quantity_raw = request.POST.get(f"manual_quantity_{manual_index}", "").strip()
                unit = request.POST.get(f"manual_unit_{manual_index}", "").strip()
                location_id = request.POST.get(f"manual_location_{manual_index}", "").strip()
                if name or quantity_raw or unit or location_id:
                    location = shared_locations.get(pk=location_id)
                    quantity = Decimal(quantity_raw)
                    if not name or not unit or not quantity.is_finite() or quantity < 0:
                        raise ValueError(f"Check the name, unit and physical quantity on manual line {manual_index + 1}.")
                    rows.append({
                        "location": location, "product": None, "name": name,
                        "unit": unit, "system_quantity": None, "quantity": quantity,
                        "stock_kind": "MANUAL",
                    })
                manual_index += 1

            # Backward compatibility for clients posting the previous manual-line names.
            if not rows and "item_name_0" in request.POST:
                legacy_index = 0
                while f"item_name_{legacy_index}" in request.POST:
                    name = request.POST.get(f"item_name_{legacy_index}", "").strip()
                    quantity_raw = request.POST.get(f"quantity_{legacy_index}", "").strip()
                    unit = request.POST.get(f"unit_{legacy_index}", "").strip()
                    location_id = request.POST.get(f"location_{legacy_index}", "").strip()
                    if name or quantity_raw or unit or location_id:
                        location = shared_locations.get(pk=location_id)
                        quantity = Decimal(quantity_raw)
                        if not name or not unit or not quantity.is_finite() or quantity < 0:
                            raise ValueError(f"Check item, unit and quantity on line {legacy_index + 1}.")
                        rows.append({
                            "location": location, "product": None, "name": name,
                            "unit": unit, "system_quantity": None, "quantity": quantity,
                            "stock_kind": "MANUAL",
                        })
                    legacy_index += 1
        except (KitchenStorageLocation.DoesNotExist, Stock.DoesNotExist, InvalidOperation, TypeError, ValueError) as exc:
            messages.error(request, str(exc) or "Check the product, storage location and physical quantity.")
            return redirect("kitchen_handover_create")

        if request.POST.get("outgoing_acknowledged") != "on":
            messages.error(request, "The outgoing staff member must acknowledge the physical count before submitting.")
            return redirect("kitchen_handover_create")
        if not rows:
            messages.error(request, "There are no stock items to hand over. Add a registered stock item or a manual item.")
            return redirect("kitchen_handover_create")

        with transaction.atomic():
            acknowledged_at = timezone.now()
            handover = KitchenShiftHandover.objects.create(
                department=department, outgoing_user=request.user, incoming_user=incoming,
                status="AWAITING_RECEIPT", outgoing_note=request.POST.get("outgoing_note", "").strip(),
                outgoing_acknowledged=True, outgoing_acknowledged_at=acknowledged_at,
                submitted_at=acknowledged_at,
            )
            KitchenShiftHandoverLine.objects.bulk_create([
                KitchenShiftHandoverLine(
                    handover=handover, location=row["location"], product=row["product"],
                    item_name=row["name"], unit=row["unit"],
                    stock_kind=row.get("stock_kind", "BULK"),
                    system_quantity=row["system_quantity"],
                    outgoing_quantity=row["quantity"],
                )
                for row in rows
            ])
        messages.success(request, "Kitchen handover submitted to the incoming staff member.")
        return redirect("kitchen_handover_list")

    return render(request, "kitchen/handover/create.html", {
        "locations": shared_locations,
        "colleagues": colleagues,
        "general_stock": general_stock,
        "prepared_stock": prepared_stock,
    })


@role_required("KITCHEN")
@transaction.atomic
def kitchen_handover_detail(request, pk):
    department = _current_kitchen(request.user)
    handover = get_object_or_404(
        KitchenShiftHandover.objects.select_for_update().select_related(
            "department", "outgoing_user", "incoming_user"
        ).prefetch_related("lines__location"), pk=pk, department=department
    )
    is_head = _is_head_chef(request.user, department)
    if not is_head and handover.lines.filter(location__access_level="RESTRICTED").exists():
        raise PermissionDenied("Restricted storage handovers are visible only to the Head Chef.")
    can_confirm = request.user.pk == handover.incoming_user_id and handover.status == "AWAITING_RECEIPT"
    if request.method == "POST":
        if not can_confirm:
            raise PermissionDenied("Only the designated incoming staff member can confirm this handover.")
        if request.POST.get("incoming_acknowledged") != "on":
            messages.error(request, "The incoming staff member must acknowledge the physical count before confirming receipt.")
            return redirect("kitchen_handover_detail", pk=handover.pk)
        discrepancy = False
        for line in handover.lines.select_for_update().all():
            if request.POST.get(f"matches_outgoing_{line.pk}") == "on":
                received = line.outgoing_quantity
            else:
                try:
                    received = Decimal(request.POST.get(f"received_{line.pk}", "").strip())
                except (InvalidOperation, TypeError, ValueError):
                    messages.error(request, f"Enter the actual physical count for {line.item_name}, or confirm that it matches the outgoing count.")
                    return redirect("kitchen_handover_detail", pk=handover.pk)
            if not received.is_finite() or received < 0:
                messages.error(request, f"Received quantity for {line.item_name} cannot be negative.")
                return redirect("kitchen_handover_detail", pk=handover.pk)
            note = request.POST.get(f"note_{line.pk}", "").strip()
            if received != line.outgoing_quantity:
                discrepancy = True
                if not note:
                    messages.error(request, f"Explain the difference for {line.item_name}.")
                    return redirect("kitchen_handover_detail", pk=handover.pk)
            line.incoming_quantity, line.discrepancy_note = received, note
            line.save(update_fields=["incoming_quantity", "discrepancy_note"])
        acknowledged_at = timezone.now()
        handover.incoming_note = request.POST.get("incoming_note", "").strip()
        handover.incoming_acknowledged = True
        handover.incoming_acknowledged_at = acknowledged_at
        handover.confirmed_at = acknowledged_at
        handover.status = "VARIANCE" if discrepancy else "CONFIRMED"
        handover.save(update_fields=[
            "incoming_note", "incoming_acknowledged", "incoming_acknowledged_at",
            "confirmed_at", "status",
        ])
        messages.success(request, "Handover confirmation recorded.")
        return redirect("kitchen_handover_detail", pk=handover.pk)
    return render(request, "kitchen/handover/detail.html", {
        "handover": handover, "can_confirm": can_confirm, "is_head": is_head,
    })


@role_required("KITCHEN")
def kitchen_storage_register(request):
    department = _current_kitchen(request.user)
    if not _is_head_chef(request.user, department):
        raise PermissionDenied("Only the Head Chef can access restricted storage.")
    locations = KitchenStorageLocation.objects.filter(department=department).order_by("access_level", "name")
    if request.method == "POST":
        name, access = request.POST.get("name", "").strip(), request.POST.get("access_level", "")
        if not name or access not in {"SHARED", "RESTRICTED"}:
            messages.error(request, "Enter a storage name and valid access level.")
        else:
            KitchenStorageLocation.objects.get_or_create(
                department=department, name=name,
                defaults={"access_level": access, "created_by": request.user},
            )
            messages.success(request, "Storage location saved.")
        return redirect("kitchen_storage_register")
    return render(request, "kitchen/handover/storage.html", {"locations": locations})



@role_required("KITCHEN")
@transaction.atomic
def kitchen_restricted_stock(request):
    department = _current_kitchen(request.user)
    if not _is_head_chef(request.user, department):
        raise PermissionDenied("Only the Head Chef can access restricted stock records.")

    from .services.restricted_stock import (
        transfer_general_to_restricted,
        release_restricted_to_general,
        STOCK_PRODUCT_TYPES,
    )

    restricted_locations = KitchenStorageLocation.objects.filter(
        department=department, access_level="RESTRICTED", is_active=True
    )
    shared_locations = KitchenStorageLocation.objects.filter(
        department=department, access_level="SHARED", is_active=True
    )
    records = KitchenRestrictedStockRecord.objects.filter(
        department=department
    ).select_related("source_location", "destination_location", "recorded_by", "product")

    if request.method == "POST":
        action = request.POST.get("action", "").strip()
        reason = request.POST.get("reason", "").strip()
        raw_quantity = request.POST.get("quantity", "").strip()
        try:
            quantity = Decimal(raw_quantity)
            if not quantity.is_finite() or quantity <= 0:
                raise InvalidOperation
        except (InvalidOperation, TypeError, ValueError):
            messages.error(request, "Enter a valid positive quantity.")
            return redirect("kitchen_restricted_stock")

        if not reason:
            messages.error(request, "A reason is required for every restricted-stock entry.")
            return redirect("kitchen_restricted_stock")

        product = None
        product_id = request.POST.get("product", "").strip()
        if product_id:
            try:
                product = Product.objects.get(
                    pk=product_id, hotel_id=department.hotel_id,
                    product_type__in=STOCK_PRODUCT_TYPES,
                )
            except (Product.DoesNotExist, ValueError, TypeError):
                messages.error(request, "Choose a stock product belonging to this hotel's inventory.")
                return redirect("kitchen_restricted_stock")

        try:
            if action == "TO_RESTRICTED":
                if product is None:
                    raise ValidationError("Choose a product to move into restricted storage.")
                source = shared_locations.get(pk=request.POST.get("source_location"))
                destination = restricted_locations.get(pk=request.POST.get("destination_location"))
                transfer_general_to_restricted(
                    product=product, department=department, source_location=source,
                    location=destination, quantity=quantity, user=request.user, reason=reason,
                )
                messages.success(request, f"{quantity} {product.base_unit} of {product.name} moved into {destination.name}.")

            elif action == "RELEASE":
                if product is None:
                    raise ValidationError("Choose a product to release.")
                source = restricted_locations.get(pk=request.POST.get("source_location"))
                destination = shared_locations.get(pk=request.POST.get("destination_location"))
                release_restricted_to_general(
                    product=product, department=department, location=source,
                    destination=destination, quantity=quantity,
                    user=request.user, reason=reason,
                )
                messages.success(request, f"{quantity} {product.base_unit} of {product.name} released to {destination.name}.")

            elif action == "COUNT":
                source = restricted_locations.get(pk=request.POST.get("source_location"))
                item_name = product.name if product else request.POST.get("item_name", "").strip()
                unit = product.base_unit if product else request.POST.get("unit", "").strip()
                if not item_name or not unit:
                    raise ValidationError("Enter an item name and unit, or select a product.")
                KitchenRestrictedStockRecord.objects.create(
                    department=department, record_type="COUNT", source_location=source,
                    product=product, item_name=item_name, quantity=quantity,
                    unit=unit, reason=reason, recorded_by=request.user,
                )
                messages.success(request, "Physical count snapshot recorded. It does not change the stock balance.")
            else:
                raise ValidationError("Choose a valid restricted-stock action.")

        except (
            ValidationError, KitchenStorageLocation.DoesNotExist,
            ValueError, TypeError,
        ) as exc:
            messages.error(request, "; ".join(exc.messages) if hasattr(exc, "messages") else str(exc))
        return redirect("kitchen_restricted_stock")

    products = Product.objects.filter(
        hotel_id=department.hotel_id, product_type__in=STOCK_PRODUCT_TYPES,
        is_active=True,
    ).order_by("name")
    general_stock = (
        Stock.objects.filter(
            department=department, quantity__gt=0,
            product__product_type__in=STOCK_PRODUCT_TYPES,
        ).select_related("product").order_by("product__name")
    )
    restricted_stock = (
        KitchenRestrictedStockLayer.objects.filter(
            department=department, quantity_remaining__gt=0
        )
        .values(
            "location_id", "location__name", "product_id",
            "product__name", "product__base_unit",
        )
        .annotate(quantity=Sum("quantity_remaining"))
        .order_by("location__name", "product__name")
    )
    return render(request, "kitchen/handover/restricted_stock.html", {
        "restricted_locations": restricted_locations,
        "shared_locations": shared_locations, "records": records,
        "products": products, "general_stock": general_stock,
        "restricted_stock": restricted_stock,
    })

@role_required("KITCHEN", "RESTAURANT", "MANAGER", "GENERAL_MANAGER", "ADMIN", "DIRECTOR")
@transaction.atomic
def kitchen_restaurant_transfers(request):
    """Kitchen requests snack handovers; Restaurant confirms physical receipt."""
    user = request.user
    department = user.department
    if user.role in ("KITCHEN", "RESTAURANT"):
        expected_type = "KITCHEN" if user.role == "KITCHEN" else "RESTAURANT"
        if not department or department.department_type != expected_type:
            raise PermissionDenied(f"Your account must be assigned to a {expected_type.title()} department.")
        hotel_ids = [department.hotel_id]
    else:
        hotel_ids = list(get_accessible_hotels(user).values_list("pk", flat=True))

    transfers = KitchenRestaurantTransfer.objects.filter(
        product__hotel_id__in=hotel_ids,
    ).select_related(
        "product", "from_department", "to_department", "requested_by", "received_by", "rejected_by",
    )
    if user.role == "KITCHEN":
        transfers = transfers.filter(from_department=department)
    elif user.role == "RESTAURANT":
        transfers = transfers.filter(from_department__hotel_id=department.hotel_id)

    # Server-side register filters. Invalid dates are ignored safely.
    search_query = request.GET.get("q", "").strip()
    status_filter = request.GET.get("status", "").strip().upper()
    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()

    if search_query:
        transfers = transfers.filter(
            Q(product__name__icontains=search_query)
            | Q(note__icontains=search_query)
            | Q(rejection_note__icontains=search_query)
            | Q(requested_by__username__icontains=search_query)
            | Q(requested_by__first_name__icontains=search_query)
            | Q(requested_by__last_name__icontains=search_query)
            | Q(received_by__username__icontains=search_query)
            | Q(from_department__name__icontains=search_query)
            | Q(to_department__name__icontains=search_query)
        )
        if search_query.isdigit():
            transfers = transfers | KitchenRestaurantTransfer.objects.filter(
                pk=int(search_query),
                product__hotel_id__in=hotel_ids,
            ).select_related(
                "product", "from_department", "to_department",
                "requested_by", "received_by", "rejected_by",
            )
            if user.role == "KITCHEN":
                transfers = transfers.filter(from_department=department)
            elif user.role == "RESTAURANT":
                transfers = transfers.filter(from_department__hotel_id=department.hotel_id)

    if status_filter in {"PENDING", "RECEIVED", "REJECTED"}:
        transfers = transfers.filter(status=status_filter)
    else:
        status_filter = ""

    try:
        if date_from:
            date.fromisoformat(date_from)
            transfers = transfers.filter(requested_at__date__gte=date_from)
    except ValueError:
        date_from = ""

    try:
        if date_to:
            date.fromisoformat(date_to)
            transfers = transfers.filter(requested_at__date__lte=date_to)
    except ValueError:
        date_to = ""

    available_products = Stock.objects.filter(
        department=department,
        quantity__gt=0,
        product__hotel_id=department.hotel_id,
        product__product_type="SNACK",
        product__usage_type="RESALE",
        product__is_active=True,
    ).select_related("product").order_by("product__name") if user.role == "KITCHEN" else Stock.objects.none()

    if request.method == "POST":
        if user.role != "KITCHEN":
            raise PermissionDenied("Only Kitchen staff can request a snack transfer.")
        try:
            product = Product.objects.get(
                pk=request.POST.get("product"),
                hotel_id=department.hotel_id,
                product_type="SNACK",
                usage_type="RESALE",
                is_active=True,
            )
            quantity = Decimal(request.POST.get("quantity", "").strip())
            if not quantity.is_finite() or quantity <= 0:
                raise ValidationError("Enter a valid quantity greater than zero.")
            kitchen_stock = Stock.objects.select_for_update().filter(
                product=product, department=department
            ).first()
            available = kitchen_stock.quantity if kitchen_stock else Decimal("0")
            pending = KitchenRestaurantTransfer.objects.filter(
                product=product,
                from_department=department,
                status="PENDING",
            ).aggregate(total=Sum("quantity"))["total"] or Decimal("0")
            available_to_request = max(available - pending, Decimal("0"))
            if quantity > available_to_request:
                raise ValidationError(
                    f"Only {available_to_request} {product.base_unit} is available "
                    "for a new handover after pending requests."
                )
            transfer = KitchenRestaurantTransfer(
                product=product,
                from_department=department,
                quantity=quantity,
                note=request.POST.get("note", "").strip(),
                requested_by=user,
            )
            transfer.full_clean()
            transfer.save()
            messages.success(request, f"Snack transfer #{transfer.pk} sent to Restaurant for receipt confirmation.")
        except (Product.DoesNotExist, ValueError, InvalidOperation, ValidationError) as exc:
            message = "; ".join(exc.messages) if isinstance(exc, ValidationError) else "Select a valid snack and quantity."
            messages.error(request, message)
        return redirect("kitchen_restaurant_transfers")

    return render(request, "kitchen/production/restaurant_transfers.html", {
        "transfers": transfers.order_by("-requested_at", "-pk"),
        "available_products": available_products,
        "can_request": user.role == "KITCHEN",
        "can_receive": user.role == "RESTAURANT",
        "search_query": search_query,
        "status_filter": status_filter,
        "date_from": date_from,
        "date_to": date_to,
        "result_count": transfers.count(),
    })


def kitchen_restaurant_transfer_detail(request, pk):
    """Show one transfer within the viewer's existing hotel/department scope."""
    user = request.user
    department = user.department

    if user.role in ("KITCHEN", "RESTAURANT"):
        expected_type = "KITCHEN" if user.role == "KITCHEN" else "RESTAURANT"
        if not department or department.department_type != expected_type:
            raise PermissionDenied(
                f"Your account must be assigned to a {expected_type.title()} department."
            )
        hotel_ids = [department.hotel_id]
    else:
        hotel_ids = list(get_accessible_hotels(user).values_list("pk", flat=True))

    transfer = get_object_or_404(
        KitchenRestaurantTransfer.objects.select_related(
            "product", "from_department", "to_department",
            "requested_by", "received_by", "rejected_by",
        ),
        pk=pk,
        product__hotel_id__in=hotel_ids,
    )

    if user.role == "KITCHEN" and transfer.from_department_id != department.id:
        raise PermissionDenied
    if user.role == "RESTAURANT" and transfer.from_department.hotel_id != department.hotel_id:
        raise PermissionDenied

    return render(
        request,
        "kitchen/production/restaurant_transfer_detail.html",
        {"transfer": transfer},
    )


@role_required("RESTAURANT")
@require_POST
@transaction.atomic
def kitchen_restaurant_transfer_receive(request, pk):
    restaurant = request.user.department
    if not restaurant or restaurant.department_type != "RESTAURANT":
        raise PermissionDenied("Restaurant department access is required.")
    transfer = get_object_or_404(
        KitchenRestaurantTransfer.objects.select_for_update().select_related(
            "product", "from_department",
        ),
        pk=pk,
        status="PENDING",
        from_department__hotel_id=restaurant.hotel_id,
    )
    product = transfer.product
    if product.product_type != "SNACK" or product.usage_type != "RESALE":
        raise PermissionDenied("Only recipe-produced SNACK resale products can be received.")
    try:
        # A nested savepoint guarantees that a FIFO validation failure cannot
        # leave partially moved cost layers behind when we display the error.
        with transaction.atomic():
            transfer_stock(
                product=product,
                from_department=transfer.from_department,
                to_department=restaurant,
                quantity=transfer.quantity,
                user=request.user,
                reference=f"KITCHEN-RESTAURANT-SNACK-{transfer.pk}",
            )
    except ValidationError as exc:
        messages.error(request, "; ".join(exc.messages))
        return redirect("kitchen_restaurant_transfers")
    transfer.status = "RECEIVED"
    transfer.to_department = restaurant
    transfer.received_by = request.user
    transfer.received_at = timezone.now()
    transfer.save(update_fields=["status", "to_department", "received_by", "received_at"])
    messages.success(request, f"Received {transfer.quantity} {product.base_unit} of {product.name}. Restaurant stock and FIFO cost layers are updated.")
    return redirect("kitchen_restaurant_transfers")


@role_required("RESTAURANT")
@require_POST
@transaction.atomic
def kitchen_restaurant_transfer_reject(request, pk):
    restaurant = request.user.department
    if not restaurant or restaurant.department_type != "RESTAURANT":
        raise PermissionDenied("Restaurant department access is required.")
    transfer = get_object_or_404(
        KitchenRestaurantTransfer.objects.select_for_update().select_related("from_department"),
        pk=pk,
        status="PENDING",
        from_department__hotel_id=restaurant.hotel_id,
    )
    reason = request.POST.get("rejection_note", "").strip()
    if not reason:
        messages.error(request, "Enter a reason for rejecting this delivery.")
        return redirect("kitchen_restaurant_transfers")
    transfer.status = "REJECTED"
    transfer.rejected_by = request.user
    transfer.rejected_at = timezone.now()
    transfer.rejection_note = reason
    transfer.save(update_fields=["status", "rejected_by", "rejected_at", "rejection_note"])
    messages.warning(request, f"Snack transfer #{transfer.pk} rejected. Kitchen stock was not changed.")
    return redirect("kitchen_restaurant_transfers")


@role_required("KITCHEN")
def kitchen_ingredient_preparation(request):
    """Head Chef workflow for converting bulk raw stock into measured portions."""
    department = _current_kitchen(request.user)
    if not _is_head_chef(request.user, department):
        raise PermissionDenied("Only the Head Chef can record bulk ingredient preparation.")

    stocked_product_ids = Stock.objects.filter(
        department=department, quantity__gt=0,
    ).values_list("product_id", flat=True)
    products = Product.objects.filter(
        hotel_id=department.hotel_id, departments=department,
        product_type="RAW", requires_preparation=True, is_active=True,
        pk__in=stocked_product_ids,
    ).order_by("name")

    additional_product_ids = Stock.objects.filter(
        department=department, quantity__gt=0,
    ).values_list("product_id", flat=True)
    additional_products = Product.objects.filter(
        hotel_id=department.hotel_id, departments=department,
        product_type="RAW", is_active=True,
        pk__in=additional_product_ids,
    ).order_by("name")

    form = IngredientPreparationForm(request.POST or None, product_queryset=products)

    # Keep compatibility with existing/simple POST clients that submit only
    # the original preparation fields. The rendered page always submits the
    # management form when additional ingredient rows are used.
    additional_formset_data = request.POST or None
    if request.method == "POST" and "additional-TOTAL_FORMS" not in request.POST:
        additional_formset_data = {
            "additional-TOTAL_FORMS": "0",
            "additional-INITIAL_FORMS": "0",
        }
    additional_formset = AdditionalPreparationIngredientFormSet(
        additional_formset_data,
        prefix="additional",
        form_kwargs={"ingredient_queryset": additional_products},
    )
    if request.method == "POST" and form.is_valid() and additional_formset.is_valid():
        try:
            batch = prepare_raw_ingredient(
                product=form.cleaned_data["product"],
                department=department,
                input_quantity=(
                    form.cleaned_data["input_quantity"]
                    * Decimal(form.cleaned_data["product"].unit_multiplier or 1)
                    if form.cleaned_data["product"].purchase_unit
                    and (form.cleaned_data["product"].unit_multiplier or 1) > 1
                    else form.cleaned_data["input_quantity"]
                ),
                portion_count=form.cleaned_data["portion_count"],
                user=request.user,
                notes=form.cleaned_data.get("notes", ""),
                additional_ingredients=[
                    row.cleaned_data
                    for row in additional_formset.forms
                    if row.cleaned_data
                    and row.cleaned_data.get("ingredient")
                    and not row.cleaned_data.get("DELETE")
                ],
            )
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
        else:
            additional_count = batch.additional_ingredients.count()
            additional_label = (
                "additional ingredient" if additional_count == 1
                else "additional ingredients"
            )
            messages.success(
                request,
                (
                    f"Preparation #{batch.pk} completed successfully. "
                    f"{batch.portion_count:,} portions recorded. "
                    f"Bulk stock issued: {batch.input_quantity} {batch.product.base_unit}. "
                    f"{additional_count} {additional_label} issued. "
                    f"Total batch cost: ₦{batch.total_cost:,.2f}; "
                    f"cost per portion: ₦{batch.output_unit_cost:,.2f}."
                ),
            )
            return redirect("kitchen_ingredient_preparation")

    batches = (
        IngredientPreparationBatch.objects
        .filter(department=department, is_completed=True)
        .select_related("product", "prepared_by")
        .prefetch_related("additional_ingredients__ingredient")
        .order_by("-created_at", "-pk")[:50]
    )
    return render(
        request,
        "kitchen/preparation.html",
        {
            "form": form,
            "additional_formset": additional_formset,
            "additional_products": additional_products,
            "batches": batches,
            "department": department,
        },
    )
