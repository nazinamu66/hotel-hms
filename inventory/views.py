from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.utils import timezone
from django.db import transaction
from django.views.decorators.http import require_POST
from django.core.exceptions import PermissionDenied, ValidationError
from accounts.decorators import role_required
from accounts.forms import HotelBusinessProfileForm
from core.models import BusinessProfile
from decimal import Decimal, InvalidOperation
from .services.setup_hotel import setup_new_hotel
from .models import (
    Supplier,
    PurchaseOrder,
    PurchaseItem,
    Department,
    LowStockRequest,
    StockMovement,
    Stock,
    Product,
    HotelFeature,
    Hotel,
)
from .forms import SupplierForm, PurchaseOrderForm, PurchaseItemForm,ProductForm
from .permissions import is_admin, is_manager, is_store
from inventory.models import transfer_stock
from kitchen.models import PreparedIngredientStock
from accounting.models import Account
from kitchen.forms import (
    PreparedFoodForm,
    RecipeItemForm,

)
from django.db.models import Q, Sum
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from accounts.services.access import (
    get_accessible_hotels,
    can_view_product_master,
    can_create_product,
    can_edit_product,
    can_archive_product,
    is_department_head,

)


def sync_product_service_menu_registration(product):
    """Register INTERNAL service products as menu items for assigned Restaurants."""
    from restaurant.models import MenuItem

    restaurant_assigned = (
        product.product_type == "SERVICE"
        and product.is_active
        and product.departments.filter(
            department_type="RESTAURANT",
            hotel_id=product.hotel_id,
            is_active=True,
        ).exists()
    )
    menu_item = MenuItem.objects.filter(product=product).first()

    if restaurant_assigned:
        if menu_item is None:
            MenuItem.objects.create(
                product=product, name=product.name, price=product.price,
                category="SERVICE", is_active=True,
            )
        else:
            menu_item.name = product.name
            menu_item.price = product.price
            menu_item.category = "SERVICE"
            menu_item.is_active = True
            menu_item.save()
    elif menu_item is not None and (
        product.product_type == "SERVICE" or product.usage_type != "RESALE"
    ):
        menu_item.is_active = False
        menu_item.save(update_fields=["is_active"])


def sync_product_linen_registration(product, form):
    from linen.models import LinenItem

    register_as_linen = form.cleaned_data.get(
        "register_as_linen",
        False,
    )

    linen_item = (
        LinenItem.objects
        .select_for_update()
        .filter(product=product)
        .first()
    )

    if register_as_linen:
        if product.usage_type != "ASSET":
            raise ValidationError(
                "Only products with usage type ASSET "
                "can be registered as linen."
            )

        linen_item, _ = LinenItem.objects.get_or_create(
            product=product,
            defaults={
                "par_level": form.cleaned_data["linen_par_level"],
                "minimum_level": form.cleaned_data[
                    "linen_minimum_level"
                ],
            },
        )

        linen_item.par_level = form.cleaned_data["linen_par_level"]
        linen_item.minimum_level = form.cleaned_data[
            "linen_minimum_level"
        ]
        linen_item.is_active = True
        linen_item.full_clean()
        linen_item.save()
        return

    if linen_item is not None:
        if linen_item.transactions.exists():
            raise ValidationError(
                "This linen item cannot be unregistered because "
                "it has transaction history. Keep registration "
                "enabled to preserve the linen ledger."
            )

        linen_item.delete()


from restaurant.models import MenuItem


from kitchen.models import (
    Recipe,
    RecipeItem,
)
# =========================
# SUPPLIERS
# =========================

@role_required("ADMIN", "DIRECTOR", "MANAGER", "ACCOUNTANT", "CHIEF_ACCOUNTANT")
def supplier_list(request):
    from django.db.models import Sum
    from django.utils import timezone
    from accounting.models import SupplierPayment

    accessible_hotels = get_accessible_hotels(request.user).filter(is_active=True).order_by("name")
    selected_hotel_id = (request.GET.get("hotel") or "").strip()
    selected_hotel = accessible_hotels.filter(pk=selected_hotel_id).first() if selected_hotel_id else None
    base_scope = Supplier.objects.filter(hotel=selected_hotel) if selected_hotel else Supplier.objects.filter(hotel__in=accessible_hotels)
    query = (request.GET.get("q") or "").strip()
    status = (request.GET.get("status") or "active").strip().lower()
    if status not in {"active", "archived", "all"}:
        status = "active"
    supplier_scope = base_scope
    if status == "active":
        supplier_scope = supplier_scope.filter(is_active=True)
    elif status == "archived":
        supplier_scope = supplier_scope.filter(is_active=False)
    if query:
        supplier_scope = supplier_scope.filter(Q(name__icontains=query) | Q(phone__icontains=query) | Q(email__icontains=query) | Q(address__icontains=query))
    suppliers = supplier_scope.select_related("hotel").order_by("hotel__name", "name")
    active_count = base_scope.filter(is_active=True).count()
    archived_count = base_scope.filter(is_active=False).count()
    month_start = timezone.localdate().replace(day=1)
    payments = SupplierPayment.objects.filter(hotel__in=accessible_hotels, payment_date__gte=month_start)
    if selected_hotel:
        payments = payments.filter(hotel=selected_hotel)
    paid_this_month = payments.aggregate(total=Sum("amount"))["total"] or Decimal("0.00")
    top_query = SupplierPayment.objects.filter(hotel__in=accessible_hotels)
    if selected_hotel:
        top_query = top_query.filter(hotel=selected_hotel)
    top_suppliers = list(top_query.values("supplier_id", "supplier__name").annotate(total=Sum("amount")).order_by("-total")[:5])
    top_total = max([row["total"] for row in top_suppliers] or [Decimal("1.00")])
    for row in top_suppliers:
        row["pct"] = min(100, float(row["total"] / top_total * 100))
    return render(request, "inventory/supplier_list.html", {
        "suppliers": suppliers, "hotels": accessible_hotels, "selected_hotel": selected_hotel,
        "query": query, "status": status, "active_count": active_count, "archived_count": archived_count,
        "paid_this_month": paid_this_month, "top_suppliers": top_suppliers,
    })

@role_required("ADMIN", "DIRECTOR", "MANAGER", "ACCOUNTANT", "CHIEF_ACCOUNTANT")
def supplier_detail(request, pk):

    accessible_hotels = (
        get_accessible_hotels(
            request.user,
        )
        .filter(
            is_active=True,
        )
    )

    supplier = get_object_or_404(
        Supplier.objects.select_related("hotel"),
        pk=pk,
        hotel__in=accessible_hotels,
    )

    pos = (
        PurchaseOrder.objects
        .filter(
            supplier=supplier,
            status__in=[
                "APPROVED",
                "PARTIALLY_RECEIVED",
                "RECEIVED",
            ],
        )
        .select_related(
            "department",
            "department__hotel",
        )
        .prefetch_related(
            "items__product",
        )
        .order_by(
            "-created_at",
            "-id",
        )
    )

    total_purchases = Decimal("0.00")
    total_paid = Decimal("0.00")
    outstanding_balance = Decimal("0.00")
    partial_orders = 0

    for po in pos:

        po_total = sum(
            (
                item.purchase_quantity * item.unit_cost
                for item in po.items.all()
            ),
            Decimal("0.00"),
        )

        po.calculated_total = po_total

        total_purchases += po_total

        if po.payment_status == "PAID":

            total_paid += po_total

        elif po.payment_status == "UNPAID":

            outstanding_balance += po_total

        elif po.payment_status == "PARTIAL":

            partial_orders += 1

    return render(
        request,
        "inventory/supplier_detail.html",
        {
            "supplier": supplier,
            "pos": pos,
            "total_purchases": total_purchases,
            "total_paid": total_paid,
            "outstanding_balance": outstanding_balance,
            "partial_orders": partial_orders,
        },
    )

@role_required("ADMIN", "DIRECTOR", "MANAGER", "ACCOUNTANT", "CHIEF_ACCOUNTANT")
def supplier_create(request):

    accessible_hotels = (
        get_accessible_hotels(
            request.user,
        )
        .filter(
            is_active=True,
        )
        .order_by("name")
    )

    hotel_id = (
        request.POST.get("hotel")
        if request.method == "POST"
        else request.GET.get("hotel")
    )

    hotel = None

    if hotel_id:
        hotel = get_object_or_404(
            accessible_hotels,
            pk=hotel_id,
        )

    elif accessible_hotels.count() == 1:
        hotel = accessible_hotels.first()

    if request.method == "POST" and not hotel:

        messages.error(
            request,
            "Please select a hotel.",
        )

        return redirect(
            request.path,
        )

    form = SupplierForm(
        request.POST or None,
    )

    if form.is_valid():

        supplier = form.save(
            commit=False,
        )

        # ----------------------------------------------------
        # Server-side hotel ownership
        # ----------------------------------------------------

        supplier.hotel = hotel

        supplier.save()

        messages.success(
            request,
            "Supplier created successfully.",
        )

        return redirect(
            "inventory:supplier_list",
        )

    return render(
        request,
        "inventory/supplier_form.html",
        {
            "form": form,
            "hotels": accessible_hotels,
            "selected_hotel": hotel,
        },
    )

@role_required("ADMIN", "DIRECTOR", "MANAGER", "ACCOUNTANT", "CHIEF_ACCOUNTANT")
def supplier_edit(request, pk):

    accessible_hotels = (
        get_accessible_hotels(
            request.user,
        )
        .filter(
            is_active=True,
        )
    )

    supplier = get_object_or_404(
        Supplier,
        pk=pk,
        hotel__in=accessible_hotels,
    )

    form = SupplierForm(
        request.POST or None,
        instance=supplier,
    )

    if form.is_valid():

        form.save()

        messages.success(
            request,
            "Supplier updated successfully.",
        )

        return redirect(
            "inventory:supplier_detail",
            pk=supplier.pk,
        )

    return render(
        request,
        "inventory/supplier_form.html",
        {
            "form": form,
            "supplier": supplier,
            "hotels": accessible_hotels,
            "selected_hotel": supplier.hotel,
            "is_edit": True,
        },
    )


@role_required("ADMIN", "DIRECTOR")
@transaction.atomic
def supplier_archive(request, pk):

    if request.method != "POST":
        raise PermissionDenied

    accessible_hotels = get_accessible_hotels(
        request.user,
    )

    supplier = get_object_or_404(
        Supplier,
        pk=pk,
        hotel__in=accessible_hotels,
    )

    if supplier.is_active:

        supplier.is_active = False
        supplier.save(
            update_fields=["is_active"]
        )

        messages.success(
            request,
            f"Supplier '{supplier.name}' archived.",
        )

    else:

        supplier.is_active = True
        supplier.save(
            update_fields=["is_active"]
        )

        messages.success(
            request,
            f"Supplier '{supplier.name}' restored.",
        )

    return redirect(
        "inventory:supplier_detail",
        pk=supplier.pk,
    )


def product_list(request):

    if not can_view_product_master(request.user):
        raise PermissionDenied

    product_type = request.GET.get("type", "").strip()
    search_query = request.GET.get("q", "").strip()

    accessible_hotels = get_accessible_hotels(
        request.user,
    ).filter(
        is_active=True,
    )

    base_products = Product.objects.filter(
        hotel__in=accessible_hotels,
        is_active=True,
    )

    # Department heads see only products associated with their department.
    if is_department_head(request.user):
        base_products = base_products.filter(
            departments=request.user.department_id,
        )

    valid_product_types = {value for value, _label in Product.PRODUCT_TYPE}
    if product_type not in valid_product_types:
        product_type = ""

    products = base_products
    if product_type:
        products = products.filter(product_type=product_type)

    if search_query:
        products = products.filter(
            Q(name__icontains=search_query)
            | Q(sku__icontains=search_query)
            | Q(barcode__icontains=search_query)
        )

    products = products.order_by("product_type", "name")

    context = {
        "products": products,
        "product_types": Product.PRODUCT_TYPE,
        "selected_type": product_type,
        "search_query": search_query,
        "total_products": base_products.count(),
        "result_count": products.count(),
        "can_manage_products": request.user.role in {
            "ADMIN",
            "DIRECTOR",
            "GENERAL_MANAGER",
            "MANAGER",
        } or is_department_head(request.user),
    }

    return render(
        request,
        "inventory/product_list.html",
        context
    )

from django.db import IntegrityError



def _safe_product_return_url(request):
    candidate = (request.POST.get('next', '') if request.method == 'POST' else request.GET.get('next', '')).strip()
    if candidate and url_has_allowed_host_and_scheme(candidate, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return candidate
    return reverse('inventory:product_list')

def product_create(request):
    from restaurant.models import MenuItem

    hotels = (
        get_accessible_hotels(request.user)
        .filter(is_active=True)
        .order_by("name")
    )

    if not can_view_product_master(request.user):
        raise PermissionDenied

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

    if request.method == "POST" and not hotel:
        messages.error(request, "Please select a hotel.")
        return redirect(request.path)

    allowed_product_types = (
        {"RAW", "FOOD", "SNACK"}
        if request.user.role == "KITCHEN"
        else {value for value, _label in Product.PRODUCT_TYPE}
    )

    form = ProductForm(
        request.POST or None,
        hotel=hotel,
        allowed_product_types=allowed_product_types,
    )

    if is_department_head(request.user):
        allowed_departments = Department.objects.filter(
            pk=request.user.department_id,
            is_active=True,
        )

        # Kitchen Heads need to assign RAW ingredients to Store as
        # well as Kitchen, because Store is the issuing department.
        if request.user.role == "KITCHEN":
            allowed_departments = (
                allowed_departments
                | Department.objects.filter(
                    hotel_id=request.user.department.hotel_id,
                    department_type="STORE",
                    is_active=True,
                )
            )

        form.fields["departments"].queryset = (
            form.fields["departments"].queryset.filter(
                pk__in=allowed_departments.values("pk"),
            )
        )

    if form.is_valid():
        # RAW products are kitchen ingredients. Their creation is owned by
        # the Kitchen Department Head; other product types retain the normal
        # product-master permissions.
        if (
            form.cleaned_data.get("product_type") == "RAW"
            and request.user.role not in {
                "ADMIN",
                "DIRECTOR",
                "GENERAL_MANAGER",
                "MANAGER",
            }
            and not (
                request.user.role == "KITCHEN"
                and is_department_head(request.user)
            )
        ):
            raise PermissionDenied(
                "Only management or the Kitchen Department Head can create ingredients."
            )

        selected_departments = form.cleaned_data.get(
            "departments"
        )

        if not selected_departments:
            form.add_error(
                "departments",
                "At least one department must be selected.",
            )
        else:
            for department in selected_departments:
                if not can_create_product(
                    request.user,
                    department,
                    product_type=form.cleaned_data.get("product_type"),
                ):
                    raise PermissionDenied

            try:
                with transaction.atomic():
                    product = form.save(commit=False)
                    product.hotel = hotel

                    if product.product_type == "FOOD":
                        product.base_unit = "portion"
                        product.purchase_unit = "portion"
                        product.unit_multiplier = 1
                        product.cost_price = 0
                        product.usage_type = "RESALE"

                    product.save()
                    form.save_m2m()

                    sync_product_linen_registration(
                        product,
                        form,
                    )

                    if product.usage_type == "RESALE":
                        MenuItem.objects.get_or_create(
                            product=product,
                            defaults={
                                "name": product.name,
                                "price": product.price or 0,
                                "is_active": True,
                            },
                        )

                    sync_product_service_menu_registration(product)

            except ValidationError as exc:
                form.add_error(None, exc)
            except IntegrityError:
                # The form checks identifiers before saving. This final guard
                # handles a concurrent request that claims the same identifier
                # between validation and the database insert.
                form.add_error(
                    None,
                    "A product with this SKU or barcode was created at the same time. "
                    "Please review the identifiers and try again.",
                )
            else:
                messages.success(
                    request,
                    "Product created successfully.",
                )
                return redirect(_safe_product_return_url(request))

    return render(
        request,
        "inventory/product_form.html",
        {
            "form": form,
            "hotels": hotels,
            "selected_hotel": hotel,
            "return_url": _safe_product_return_url(request),
        },
    )


@role_required("ADMIN", "DIRECTOR")
def hotel_feature_setup(request):

    hotels = (
        get_accessible_hotels(
            request.user,
        )
        .filter(
            is_active=True,
        )
        .order_by(
            "name",
        )
    )

    features = dict(
        HotelFeature.FEATURE_CHOICES
    )

    hotel_id = request.POST.get(
        "hotel",
    ) if request.method == "POST" else request.GET.get(
        "hotel",
    )

    hotel = None

    if hotel_id:
        hotel = get_object_or_404(
            hotels,
            pk=hotel_id,
        )

    elif hotels.count() == 1:
        hotel = hotels.first()

    if request.method == "POST":

        if not hotel:
            messages.error(
                request,
                "Please select a hotel.",
            )

            return redirect(
                "inventory:hotel_feature_setup",
            )

        selected = request.POST.getlist(
            "features",
        )

        HotelFeature.objects.filter(
            hotel=hotel,
        ).delete()

        HotelFeature.objects.bulk_create(
            [
                HotelFeature(
                    hotel=hotel,
                    feature=feature,
                )
                for feature in selected
            ]
        )

        messages.success(
            request,
            f"Hotel features updated for {hotel.name}.",
        )

        return redirect(
            f"{request.path}?hotel={hotel.pk}",
        )

    active_features = set()

    if hotel:
        active_features = set(
            HotelFeature.objects.filter(
                hotel=hotel,
                is_active=True,
            ).values_list(
                "feature",
                flat=True,
            )
        )

    return render(
        request,
        "inventory/hotel_features.html",
        {
            "hotels": hotels,
            "hotel": hotel,
            "features": features,
            "active_features": active_features,
        },
    )

# =========================
# HOTEL & DEPARTMENT SETUP
# =========================

@role_required("ADMIN", "DIRECTOR")
def hotel_list(request):

    hotels = (
        get_accessible_hotels(request.user)
        .order_by("name")
    )

    return render(
        request,
        "inventory/hotel_list.html",
        {
            "hotels": hotels,
        },
    )


@role_required("ADMIN", "DIRECTOR")
@transaction.atomic
def hotel_create(request):
    if request.user.role not in {"ADMIN", "DIRECTOR"}:
        raise PermissionDenied

    if not request.user.organization_id:
        raise PermissionDenied(
            "Your account must be assigned to an organization before creating a hotel."
        )

    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        location = request.POST.get("location", "").strip()

        if not name:
            messages.error(request, "Hotel name is required.")
            return redirect(request.path)

        if Hotel.objects.filter(name__iexact=name).exists():
            messages.error(request, "A hotel with this name already exists.")
            return redirect(request.path)

        # Validate the complete hotel business profile before persisting
        # the hotel, so a bad email/URL/image does not leave a partial record.
        hotel = Hotel(
            organization=request.user.organization,
            name=name,
            location=location,
        )
        profile = BusinessProfile(
            hotel=hotel,
            name=name,
            country="Nigeria",
            currency="₦",
        )
        form = HotelBusinessProfileForm(
            request.POST,
            request.FILES,
            instance=profile,
        )
        # Hotel name is collected once above; the profile uses that same name.
        form.fields["name"].required = False

        if form.is_valid():
            hotel.save()
            profile = form.save(commit=False)
            profile.hotel = hotel
            profile.name = name
            profile.save()
            setup_new_hotel(hotel)

            messages.success(
                request,
                f"Hotel '{hotel.name}' and its business profile were created successfully.",
            )
            return redirect("inventory:hotel_list")
    else:
        form = HotelBusinessProfileForm(initial={
            "country": "Nigeria",
            "currency": "₦",
        })

    return render(
        request,
        "inventory/hotel_form.html",
        {
            "form": form,
        },
    )


@role_required("ADMIN", "DIRECTOR")
def department_list(request):

    hotels = (
        get_accessible_hotels(request.user)
        .filter(is_active=True)
        .order_by("name")
    )

    departments = Department.objects.filter(
        hotel__in=get_accessible_hotels(request.user),
    )

    # ---------------------------------------------------------
    # FILTERS
    # ---------------------------------------------------------

    search = request.GET.get("search", "").strip()
    hotel_id = request.GET.get("hotel", "").strip()
    department_type = request.GET.get("type", "").strip()
    status = request.GET.get("status", "").strip()

    if search:
        departments = departments.filter(
            Q(name__icontains=search)
            | Q(code__icontains=search)
        )

    if hotel_id:
        departments = departments.filter(
            hotel_id=hotel_id,
        )

    if department_type:
        departments = departments.filter(
            department_type=department_type,
        )

    if status == "active":
        departments = departments.filter(
            is_active=True,
        )
    elif status == "inactive":
        departments = departments.filter(
            is_active=False,
        )

    departments = (
        departments
        .select_related("hotel")
        .order_by(
            "hotel__name",
            "name",
        )
    )

    return render(
        request,
        "inventory/department_list.html",
        {
            "departments": departments,
            "hotels": hotels,
            "department_types": Department.DEPARTMENT_TYPES,
            "filter_search": search,
            "filter_hotel": hotel_id,
            "filter_type": department_type,
            "filter_status": status,
        },
    )

@role_required("ADMIN", "DIRECTOR")
def department_create(request):

    hotels = (
        get_accessible_hotels(
            request.user,
        )
        .filter(
            is_active=True,
        )
        .order_by(
            "name",
        )
    )

    valid_types = {
        value
        for value, label in Department.DEPARTMENT_TYPES
    }

    if request.method == "POST":

        hotel_id = request.POST.get(
            "hotel",
        )

        code = request.POST.get(
            "code",
            "",
        ).strip().upper()

        name = request.POST.get(
            "name",
            "",
        ).strip()

        dept_type = request.POST.get(
            "department_type",
            "",
        ).strip()

        is_active = request.POST.get(
            "is_active",
            "on",
        ) == "on"

        if not hotel_id or not code or not name or not dept_type:

            messages.error(
                request,
                "Hotel, department code, name and type are required.",
            )

            return redirect(
                request.path,
            )

        hotel = get_object_or_404(
            hotels,
            pk=hotel_id,
        )

        if dept_type not in valid_types:

            messages.error(
                request,
                "Invalid department type selected.",
            )

            return redirect(
                request.path,
            )

        if Department.objects.filter(
            hotel=hotel,
            code=code,
        ).exists():

            messages.error(
                request,
                f"A department with code '{code}' already exists in "
                f"{hotel.name}.",
            )

            return redirect(
                request.path,
            )

        if Department.objects.filter(
            hotel=hotel,
            name__iexact=name,
        ).exists():

            messages.error(
                request,
                f"A department named '{name}' already exists in "
                f"{hotel.name}.",
            )

            return redirect(
                request.path,
            )

        Department.objects.create(
            hotel=hotel,
            code=code,
            name=name,
            department_type=dept_type,
            is_active=is_active,
        )

        messages.success(
            request,
            "Department created successfully.",
        )

        return redirect(
            "inventory:department_list",
        )

    return render(
        request,
        "inventory/department_form.html",
        {
            "hotels": hotels,
            "types": Department.DEPARTMENT_TYPES,
        },
    )


@role_required("ADMIN", "DIRECTOR")
def department_edit(
    request,
    dept_id,
):

    hotels = (
        get_accessible_hotels(
            request.user,
        )
        .filter(
            is_active=True,
        )
        .order_by(
            "name",
        )
    )

    dept = get_object_or_404(
        Department.objects.select_related(
            "hotel",
        ),
        id=dept_id,
        hotel__in=get_accessible_hotels(
            request.user,
        ),
    )

    valid_types = {
        value
        for value, label in Department.DEPARTMENT_TYPES
    }

    if request.method == "POST":

        hotel_id = request.POST.get(
            "hotel",
        )

        code = request.POST.get(
            "code",
            "",
        ).strip().upper()

        name = request.POST.get(
            "name",
            "",
        ).strip()

        dept_type = request.POST.get(
            "department_type",
            "",
        ).strip()

        is_active = request.POST.get(
            "is_active",
        ) == "on"

        if not hotel_id or not code or not name or not dept_type:

            messages.error(
                request,
                "Hotel, department code, name and type are required.",
            )

            return redirect(
                "inventory:department_edit",
                dept_id=dept.pk,
            )

        hotel = get_object_or_404(
            hotels,
            pk=hotel_id,
        )

        if dept_type not in valid_types:

            messages.error(
                request,
                "Invalid department type selected.",
            )

            return redirect(
                "inventory:department_edit",
                dept_id=dept.pk,
            )

        if Department.objects.filter(
            hotel=hotel,
            code=code,
        ).exclude(
            pk=dept.pk,
        ).exists():

            messages.error(
                request,
                f"A department with code '{code}' already exists in "
                f"{hotel.name}.",
            )

            return redirect(
                "inventory:department_edit",
                dept_id=dept.pk,
            )

        if Department.objects.filter(
            hotel=hotel,
            name__iexact=name,
        ).exclude(
            pk=dept.pk,
        ).exists():

            messages.error(
                request,
                f"A department named '{name}' already exists in "
                f"{hotel.name}.",
            )

            return redirect(
                "inventory:department_edit",
                dept_id=dept.pk,
            )

        dept.hotel = hotel
        dept.code = code
        dept.name = name
        dept.department_type = dept_type
        dept.is_active = is_active

        dept.save()

        messages.success(
            request,
            "Department updated successfully.",
        )

        return redirect(
            "inventory:department_list",
        )

    return render(
        request,
        "inventory/department_form.html",
        {
            "dept": dept,
            "hotels": hotels,
            "types": Department.DEPARTMENT_TYPES,
            "edit_mode": True,
        },
    )
@role_required("ADMIN", "DIRECTOR")
def department_toggle_active(request, dept_id):

    if request.method != "POST":
        raise PermissionDenied

    department = get_object_or_404(
        Department,
        pk=dept_id,
        hotel__in=get_accessible_hotels(request.user),
    )

    department.is_active = not department.is_active
    department.save(update_fields=["is_active"])

    if department.is_active:
        messages.success(
            request,
            f"Department '{department.name}' has been activated.",
        )
    else:
        messages.success(
            request,
            f"Department '{department.name}' has been made inactive.",
        )

    return redirect("inventory:department_list")

@role_required("KITCHEN", "MANAGER", "ADMIN", "DIRECTOR")
def recipe_edit(request, food_id):

    if request.user.role == "KITCHEN" and not request.user.is_department_head:
        raise PermissionDenied("Only the Head Chef can manage recipes.")

    food = get_object_or_404(Product, id=food_id)

    recipe, _ = Recipe.objects.get_or_create(
        product=food,
        defaults={"name": food.name}
    )

    items = recipe.items.select_related(
        "ingredient"
    ).order_by("ingredient__name")

    return render(
        request,
        "inventory/setup/recipes/edit.html",
        {
            "food": food,
            "recipe": recipe,
            "items": items,
        }
    )

@role_required("KITCHEN", "MANAGER", "ADMIN", "DIRECTOR")
@transaction.atomic
def recipe_item_delete(request, item_id):

    if request.user.role == "KITCHEN" and not request.user.is_department_head:
        raise PermissionDenied("Only the Head Chef can manage recipes.")

    item = get_object_or_404(RecipeItem, id=item_id)
    recipe = item.recipe

    # 🔒 Soft Lock
    if recipe.productionbatch_set.exists() and not recipe.active_version_id:
        messages.error(
            request,
            "This recipe has production history but no approved snapshot. "
            "An approved version must be established before editing the recipe."
        )
        return redirect("inventory:kitchen_recipe_edit", food_id=recipe.product.id)

    item.delete()

    messages.success(
        request,
        f"{item.ingredient.name} removed from recipe."
    )

    return redirect("inventory:kitchen_recipe_edit", food_id=recipe.product.id)


@role_required("KITCHEN", "MANAGER", "ADMIN", "DIRECTOR")
def recipe_item_add(request, recipe_id):

    if request.user.role == "KITCHEN" and not request.user.is_department_head:
        raise PermissionDenied("Only the Head Chef can manage recipes.")

    recipe = get_object_or_404(Recipe, id=recipe_id)

    if recipe.productionbatch_set.exists():
        messages.error(
            request,
            "This recipe has production history. "
            "Create a new version instead of modifying it."
        )
        return redirect("inventory:kitchen_recipe_edit", food_id=recipe.product.id)
    if request.method == "POST":
        form = RecipeItemForm(request.POST)

        if form.is_valid():
            item = form.save(commit=False)
            item.recipe = recipe
            item.created_by = request.user
            item.save()

            messages.success(request, "Ingredient added.")
            return redirect("inventory:kitchen_recipe_edit", food_id=recipe.product.id)

    else:
        form = RecipeItemForm()

    return render(
        request,
        "inventory/setup/recipes/add_item.html",
        {
            "recipe": recipe,
            "form": form,
        }
    )
# =========================
# PURCHASE ORDERS
# =========================

@role_required(
    "STORE",
    "MANAGER",
    "ADMIN",
    "DIRECTOR",
    "ACCOUNTANT",
)
def po_list(request):

    hotels = get_accessible_hotels(request.user)

    qs = (
        PurchaseOrder.objects
        .select_related(
            "supplier",
            "department",
        )
        .order_by("-created_at")
    )

    if request.user.role == "STORE":

        qs = qs.filter(
            department=request.user.department,
            status__in=[
                "APPROVED",
                "PARTIALLY_RECEIVED",
                "RECEIVED",
            ],
        )

    else:

        qs = qs.filter(
            department__hotel__in=hotels,
        )

    return render(
        request,
        "inventory/po_list.html",
        {"pos": qs},
    )

@role_required(
    "MANAGER",
    "ADMIN",
    "DIRECTOR",
)
def po_create(request):

    hotels = get_accessible_hotels(request.user)

    if not hotels.exists():
        raise PermissionDenied(
            "No hotel is associated with this account."
        )

    form = PurchaseOrderForm(
        request.POST or None,
        hotels=hotels,
    )

    # Only allow departments belonging to hotels
    # this user is authorized to access.
    form.fields["department"].queryset = (
        Department.objects
        .filter(
            hotel__in=hotels,
            is_active=True,
        )
        .order_by("name")
    )

    if form.is_valid():

        po = form.save(
            commit=False,
        )

        po.created_by = request.user
        po.status = "DRAFT"
        po.payment_status = "UNPAID"

        po.save()

        messages.success(
            request,
            "Draft Purchase Order created.",
        )

        return redirect(
            "inventory:po_detail",
            pk=po.pk,
        )

    return render(
        request,
        "inventory/po_form.html",
        {
            "form": form,
        },
    )


@role_required(
    "STORE",
    "MANAGER",
    "ADMIN",
    "DIRECTOR",
    "ACCOUNTANT",
    "MAINTENANCE"
)
def po_detail(request, pk):

    accessible_hotels = get_accessible_hotels(
        request.user,
    )

    po = get_object_or_404(
        PurchaseOrder.objects.select_related(
            "supplier",
            "department__hotel",
            "created_by",
            "approved_by",
            "paid_by",
        ),
        pk=pk,
        department__hotel__in=accessible_hotels,
    )

    # --------------------------------------------------------
    # STORE restriction
    # --------------------------------------------------------

    if request.user.role == "STORE":

        if po.department_id != request.user.department_id:
            raise PermissionDenied

        if po.status not in (
            "APPROVED",
            "RECEIVED",
        ):
            raise PermissionDenied

    # --------------------------------------------------------
    # Item form
    # --------------------------------------------------------

    item_form = PurchaseItemForm(
        request.POST or None,
        hotel=po.department.hotel,
        department=po.department,
    )

    # --------------------------------------------------------
    # Add item to DRAFT PO
    # --------------------------------------------------------

    if request.method == "POST" and po.status == "DRAFT":

        if request.user.role not in (
            "MANAGER",
            "ADMIN",
            "DIRECTOR",
        ):
            raise PermissionDenied

        if item_form.is_valid():

            item = item_form.save(
                commit=False,
            )

            item.purchase_order = po
            item.save()

            messages.success(
                request,
                "Item added.",
            )

            return redirect(
                "inventory:po_detail",
                pk=po.pk,
            )

    # --------------------------------------------------------
    # Back navigation
    # --------------------------------------------------------

    if request.user.role == "MAINTENANCE":
        back_url = "maintenance_stock_requests"
        back_label = "← Back to Maintenance Stock Requests"

    else:
        back_url = "inventory:po_list"
        back_label = "← Back to Purchase Orders"

    # The PO detail page must show the value ordered even while the
    # order is still a draft. Received value is a separate figure used
    # for supplier settlement calculations after goods are received.
    ordered_total = sum(
        (
            item.purchase_quantity * item.unit_cost
            for item in po.items.all()
        ),
        Decimal("0.00"),
    )

    from accounting.services.supplier_payments import purchase_order_received_total
    received_total = purchase_order_received_total(po)

    from accounting.models import SupplierPayment
    supplier_paid = SupplierPayment.objects.filter(
        hotel=po.department.hotel,
        source_type="PO",
        source_id=po.pk,
    ).aggregate(total=Sum("amount"))["total"] or Decimal("0.00")

    # Legacy full payments predate SupplierPayment records. Preserve their
    # paid status for display instead of presenting them as unpaid.
    if po.payment_status == "PAID" and supplier_paid == 0:
        supplier_paid = received_total

    supplier_outstanding = max(received_total - supplier_paid, Decimal("0.00"))
    po_payments = SupplierPayment.objects.filter(
        hotel=po.department.hotel,
        source_type="PO",
        source_id=po.pk,
    ).select_related("payment_account", "created_by", "journal_entry")

    return render(
        request,
        "inventory/po_detail.html",
        {
            "po": po,
            "item_form": item_form,
            "back_url": back_url,
            "back_label": back_label,
            "po_total": ordered_total,
            "po_received_total": received_total,
            "supplier_paid": supplier_paid,
            "supplier_outstanding": supplier_outstanding,
            "po_payments": po_payments,
            "source_requests": po.source_requests.select_related(
                "product", "department", "requested_by", "reviewed_by"
            ).order_by("id"),
        },
    )

@role_required("MANAGER", "ADMIN", "DIRECTOR")
@require_POST
@transaction.atomic
def po_submit(request, pk):
    hotels = get_accessible_hotels(request.user)

    po = get_object_or_404(
        PurchaseOrder.objects.select_for_update(),
        pk=pk,
        status="DRAFT",
        department__hotel__in=hotels,
    )

    if not po.items.exists():
        messages.error(
            request,
            "Add at least one item.",
        )
        return redirect(
            "inventory:po_detail",
            pk=pk,
        )

    if not po.supplier_id:
        messages.error(
            request,
            "A supplier must be selected before "
            "the Purchase Order can be submitted.",
        )
        return redirect(
            "inventory:po_detail",
            pk=pk,
        )

    # --------------------------------------------------------
    # ADMIN / DIRECTOR
    # Direct approval — no further approval required.
    # --------------------------------------------------------

    if request.user.role in ("ADMIN", "DIRECTOR"):

        po.status = "APPROVED"
        po.approved_by = request.user
        po.approved_at = timezone.now()

        po.save(
            update_fields=[
                "status",
                "approved_by",
                "approved_at",
            ]
        )

        messages.success(
            request,
            f"Purchase Order #{po.id} approved.",
        )

    # --------------------------------------------------------
    # MANAGER
    # Requires Director approval.
    # --------------------------------------------------------

    else:

        po.status = "SUBMITTED"

        po.save(
            update_fields=[
                "status",
            ]
        )

        messages.success(
            request,
            "Purchase Order submitted for Director approval.",
        )

    return redirect(
        "inventory:po_detail",
        pk=pk,
    )

@role_required("DIRECTOR", "ADMIN")
@transaction.atomic
def po_approve(request, pk):

    hotels = get_accessible_hotels(request.user)

    po = get_object_or_404(
        PurchaseOrder.objects.select_related(
            "supplier",
            "department__hotel",
        ),
        pk=pk,
        status="SUBMITTED",
        department__hotel__in=hotels,
    )

    if not po.supplier_id:
        messages.error(
            request,
            "A supplier is required before approval.",
        )
        return redirect(
            "inventory:po_detail",
            pk=pk,
        )

    if not po.items.exists():
        messages.error(
            request,
            "Purchase Order has no items.",
        )
        return redirect(
            "inventory:po_detail",
            pk=pk,
        )

    if request.method == "POST":

        po.status = "APPROVED"
        po.approved_by = request.user
        po.approved_at = timezone.now()

        po.save(
            update_fields=[
                "status",
                "approved_by",
                "approved_at",
            ]
        )

        messages.success(
            request,
            f"Purchase Order #{po.id} approved.",
        )

        return redirect(
            "inventory:po_detail",
            pk=po.pk,
        )
    
    total = sum(
        (
            item.total_cost
            for item in po.items.all()
        ),
        Decimal("0.00"),
    )

    return render(
        request,
        "inventory/po_approve.html",
        {
            "po": po,
            "po_total": total,

        },
    )


@role_required("MANAGER", "ADMIN", "DIRECTOR")
@transaction.atomic
def po_finalize(request, pk):

    hotels = get_accessible_hotels(request.user)

    po = get_object_or_404(
        PurchaseOrder.objects.select_for_update(),
        pk=pk,
        status="DRAFT",
        department__hotel__in=hotels,
    )

    items = po.items.select_related("product")

    # --------------------------------------------------------
    # POST
    # --------------------------------------------------------

    if request.method == "POST":

        supplier_id = request.POST.get("supplier")

        if not supplier_id:
            messages.error(
                request,
                "Supplier is required.",
            )
            return redirect(request.path)

        po.supplier = get_object_or_404(
            Supplier,
            id=supplier_id,
            hotel=po.department.hotel,
            is_active=True,
        )

        for item in items:

            qty = int(
                request.POST.get(
                    f"qty_{item.id}",
                    0,
                )
            )

            cost = request.POST.get(
                f"cost_{item.id}",
                "0",
            )

            if qty <= 0:
                item.delete()
            else:
                item.purchase_quantity = qty
                item.unit_cost = cost

                item.save(
                    update_fields=[
                        "purchase_quantity",
                        "unit_cost",
                    ]
                )

        # ----------------------------------------------------
        # ENSURE AT LEAST ONE ITEM REMAINS
        # ----------------------------------------------------

        if not po.items.exists():

            messages.error(
                request,
                "PO must contain at least one item.",
            )

            return redirect(request.path)

        # ----------------------------------------------------
        # FINALIZE
        #
        # ADMIN / DIRECTOR -> AUTO-APPROVED
        # MANAGER -> SUBMITTED FOR DIRECTOR APPROVAL
        # ----------------------------------------------------

        if request.user.role in ("ADMIN", "DIRECTOR"):

            po.status = "APPROVED"
            po.approved_by = request.user
            po.approved_at = timezone.now()

            po.save(
                update_fields=[
                    "supplier",
                    "status",
                    "approved_by",
                    "approved_at",
                ]
            )

            messages.success(
                request,
                f"Purchase Order #{po.id} finalized and approved.",
            )

        else:

            po.status = "SUBMITTED"

            po.save(
                update_fields=[
                    "supplier",
                    "status",
                ]
            )

            messages.success(
                request,
                (
                    "Purchase Order finalized and submitted "
                    "for Director approval."
                ),
            )

        # ----------------------------------------------------
        # REDIRECT AFTER SUCCESS
        # ----------------------------------------------------

        return redirect(
            "inventory:po_detail",
            pk=po.pk,
        )

    # --------------------------------------------------------
    # GET
    # --------------------------------------------------------

    return render(
        request,
        "inventory/po_finalize.html",
        {
            "po": po,
            "items": items,
            "suppliers": Supplier.objects.filter(
                hotel=po.department.hotel,
                is_active=True,
            ),
        },
    )


@role_required("ACCOUNTANT", "CHIEF_ACCOUNTANT", "DIRECTOR", "ADMIN")
def po_pay(request, pk):
    """
    Keep the historical PO payment URL working, but route all new
    settlements through the centralized partial-payment workflow.
    Supplier liability is payable only after the goods are received.
    """
    hotels = get_accessible_hotels(request.user)
    po = get_object_or_404(
        PurchaseOrder.objects.select_related("department__hotel"),
        pk=pk,
        status__in=("PARTIALLY_RECEIVED", "RECEIVED"),
        department__hotel__in=hotels,
        supplier__isnull=False,
    )
    return redirect(
        f"{reverse('accounting:supplier_payments')}?hotel={po.department.hotel_id}"
    )

@role_required("STORE", "MAINTENANCE", "HOUSEKEEPING", "KITCHEN")
@transaction.atomic
def po_receive(request, pk):

    department = request.user.department

    if request.user.role == "KITCHEN" and not request.user.is_department_head:
        raise PermissionDenied(
            "Only the Head Chef can receive Kitchen deliveries."
        )

    if not department:
        raise PermissionDenied("You are not assigned to a department.")

    po = get_object_or_404(
        PurchaseOrder.objects.select_for_update().select_related(
            "supplier", "department__hotel"
        ).prefetch_related("items__product", "receipts__items"),
        pk=pk,
        department=department,
        status__in=("APPROVED", "PARTIALLY_RECEIVED"),
    )

    if request.method == "POST":
        quantities = {
            str(item.pk): request.POST.get(f"received_{item.pk}", "0")
            for item in po.items.all()
        }
        notes = request.POST.get("receipt_notes", "").strip()
        gate_visit_id = request.POST.get("security_delivery_visit", "").strip()
        asset_details = {}
        for item in po.items.select_related("product"):
            if item.product.product_type != "EQUIPMENT":
                continue
            try:
                unit_count = int(quantities[str(item.pk)] or 0)
            except (TypeError, ValueError):
                unit_count = 0
            asset_details[str(item.pk)] = [
                {
                    field: request.POST.get(
                        f"asset_{item.pk}_{unit_index}_{field}", ""
                    )
                    for field in (
                        "serial_number", "manufacturer", "model_number",
                        "warranty_expiry", "condition", "room", "location",
                    )
                }
                for unit_index in range(1, unit_count + 1)
            ]
        try:
            from security.delivery_models import SecurityDeliveryVisit
            gate_visit = None
            if gate_visit_id:
                gate_visit = get_object_or_404(
                    SecurityDeliveryVisit, pk=gate_visit_id,
                    purchase_order=po, hotel=po.department.hotel,
                )
            receipt = po.receive(
                request.user, quantities, notes=notes, asset_details=asset_details,
                security_delivery_visit=gate_visit,
            )
        except ValidationError as exc:
            messages.error(request, "Receipt was not recorded: " + "; ".join(exc.messages))
            return redirect("inventory:po_receive", pk=po.pk)

        if po.status == "RECEIVED":
            messages.success(
                request,
                f"Purchase Order #{po.pk} is now fully received. Receipt #{receipt.pk} recorded.",
            )
        else:
            messages.success(
                request,
                f"Partial delivery recorded as Receipt #{receipt.pk}. Outstanding quantities remain on PO #{po.pk}.",
            )

        if department.department_type == "HOUSEKEEPING":
            return redirect("housekeeping_incoming_pos")
        if department.department_type == "MAINTENANCE":
            return redirect("maintenance_incoming_pos")
        if department.department_type == "STORE":
            return redirect("store_dashboard")
        if department.department_type == "KITCHEN":
            return redirect("kitchen_dashboard")

        raise PermissionDenied(
            "This department does not have a valid stock receiving destination."
        )

    # Receipt quantities are computed from PurchaseReceiptItem rows.
    # Keep these properties read-only; the template reads them directly.
    items = list(po.items.select_related("product").all())
    from security.delivery_models import SecurityDeliveryVisit
    gate_visits = SecurityDeliveryVisit.objects.filter(
        purchase_order=po, status=SecurityDeliveryVisit.DEPARTED,
        gate_checked_at__isnull=False, purchase_receipt__isnull=True,
    ).order_by("-gate_out_at")

    from maintenance.models import MaintenanceLocation
    from rooms.models import Room
    rooms = Room.objects.filter(hotel=po.department.hotel).order_by("room_number")
    locations = MaintenanceLocation.objects.filter(
        hotel=po.department.hotel, is_active=True, status="ACTIVE"
    ).order_by("name")

    return render(
        request,
        "inventory/po_receive.html",
        {
            "po": po,
            "items": items,
            "rooms": rooms,
            "locations": locations,
            "receipt_history": po.receipts.prefetch_related(
                "items__purchase_item__product", "received_by"
            ),
            "gate_visits": gate_visits,
            "gate_visits_exist": SecurityDeliveryVisit.objects.filter(purchase_order=po).exists(),
        },
    )

# =========================
# STORE INBOX
# =========================

@role_required("STORE", "MAINTENANCE", "HOUSEKEEPING", "KITCHEN")
def department_incoming_pos(request):

    department = request.user.department

    if request.user.role == "KITCHEN" and not request.user.is_department_head:
        raise PermissionDenied(
            "Only the Head Chef can access Kitchen incoming deliveries."
        )

    if not department:
        raise PermissionDenied(
            "You are not assigned to a department."
        )

    pos = (
        PurchaseOrder.objects
        .filter(
            department=department,
            status__in=("APPROVED", "PARTIALLY_RECEIVED"),
        )
        .select_related("supplier", "maintenance_direct_request__ticket")
        .prefetch_related("items__product", "items__receipt_lines")
        .order_by("approved_at", "id")
    )

    if department.department_type == "HOUSEKEEPING":

        back_url = "housekeeping_dashboard"
        back_label = "Back to Housekeeping"

    elif department.department_type == "MAINTENANCE":

        back_url = "maintenance_dashboard"
        back_label = "Back to Maintenance"
    
    elif department.department_type == "KITCHEN":

        back_url = "kitchen_dashboard"
        back_label = "Back to Kitchen"

    elif department.department_type == "STORE":

        back_url = "store_dashboard"
        back_label = "Back to Store"

    else:

        raise PermissionDenied(
            "This department does not use the operational stock receiving workflow."
        )

    return render(
        request,
        "inventory/incoming_pos.html",
        {
            "department": department,
            "pos": pos,
            "back_url": back_url,
            "back_label": back_label,
        },
    )

@role_required("MANAGER", "ADMIN", "DIRECTOR")
def manager_stock_requests(request):

    hotels = get_accessible_hotels(request.user)

    requests = (
        LowStockRequest.objects
        .filter(
            status="PENDING",
            fulfillment_type="PURCHASE",
            department__hotel__in=hotels,
        )
        .select_related(
            "product",
            "department",
            "requested_by",
        )
        .order_by("-created_at")
    )

    suppliers = Supplier.objects.filter(
        hotel__in=hotels,
        is_active=True,
    ).select_related("hotel").order_by("hotel__name", "name")

    return render(
        request,
        "inventory/manager/stock_requests.html",
        {
            "requests": requests,
            "suppliers": suppliers,
        },
    )
@role_required("MANAGER", "ADMIN", "DIRECTOR")
@require_POST
@transaction.atomic
def manager_bulk_approve_stock_requests(request):
    hotels = get_accessible_hotels(request.user)
    request_ids = list(dict.fromkeys(request.POST.getlist("request_ids")))
    supplier_id = request.POST.get("supplier", "").strip()
    manager_note = request.POST.get("manager_note", "").strip()

    if len(request_ids) < 2:
        messages.error(request, "Select at least two Store purchase requests to consolidate.")
        return redirect("inventory:manager_stock_requests")

    supplier = get_object_or_404(
        Supplier,
        pk=supplier_id,
        hotel__in=hotels,
        is_active=True,
    )
    selected = list(
        LowStockRequest.objects.select_for_update()
        .filter(
            pk__in=request_ids,
            status="PENDING",
            fulfillment_type="PURCHASE",
            department__department_type="STORE",
            department__hotel__in=hotels,
        )
        .select_related("product", "department")
        .order_by("id")
    )
    if len(selected) != len(request_ids):
        messages.error(
            request,
            "One or more selected requests are no longer pending, are not Store purchase requests, or are outside your access.",
        )
        return redirect("inventory:manager_stock_requests")

    departments = {item.department_id for item in selected}
    if len(departments) != 1:
        messages.error(
            request,
            "A consolidated Purchase Order can contain requests for only one Store department.",
        )
        return redirect("inventory:manager_stock_requests")

    department = selected[0].department
    if supplier.hotel_id != department.hotel_id:
        messages.error(request, "The selected supplier belongs to another hotel.")
        return redirect("inventory:manager_stock_requests")

    purchase_lines = []
    for req in selected:
        if req.requested_in_purchase_units:
            purchase_quantity = req.requested_quantity
        else:
            multiplier = max(req.product.unit_multiplier, 1)
            if req.requested_quantity % multiplier:
                messages.error(
                    request,
                    f"Request #{req.pk} for {req.product.name} cannot be converted into whole purchase units. Review it individually.",
                )
                return redirect("inventory:manager_stock_requests")
            purchase_quantity = req.requested_quantity // multiplier

        if purchase_quantity <= 0:
            messages.error(
                request,
                f"Request #{req.pk} does not contain enough quantity for one whole purchase unit.",
            )
            return redirect("inventory:manager_stock_requests")
        purchase_lines.append((req, purchase_quantity))

    po = PurchaseOrder.objects.create(
        department=department,
        supplier=supplier,
        created_by=request.user,
        status="DRAFT",
    )
    for req, purchase_quantity in purchase_lines:
        PurchaseItem.objects.create(
            purchase_order=po,
            product=req.product,
            purchase_quantity=purchase_quantity,
            unit_cost=0,
        )
        req.status = "APPROVED"
        req.manager_note = manager_note
        req.reviewed_by = request.user
        req.reviewed_at = timezone.now()
        req.purchase_order = po
        req.save(update_fields=[
            "status", "manager_note", "reviewed_by", "reviewed_at", "purchase_order",
        ])

    messages.success(
        request,
        f"{len(selected)} Store requests consolidated into draft Purchase Order #{po.pk}.",
    )
    return redirect("inventory:po_detail", pk=po.pk)


# =========================
# DEPARTMENT STOCK REQUESTS
# =========================

@role_required("STORE", "MAINTENANCE", "HOUSEKEEPING", "LAUNDRY", "RESTAURANT",
)
def department_request_stock(request):

    department = request.user.department

    if not department:
        raise PermissionDenied(
            "You are not assigned to a department."
        )

    if department.department_type == "HOUSEKEEPING" and not is_department_head(request.user):
        raise PermissionDenied(
            "Housekeeping stock requests are managed by the Housekeeping Head. "
            "Staff receive supplies through direct staff custody issuance."
        )

    if department.department_type not in (
        "RESTAURANT",
        "MAINTENANCE",
        "HOUSEKEEPING",
        "LAUNDRY",
        "STORE"
    ):
        raise PermissionDenied(
            "This department does not use the operational stock request workflow."
        )

    products = (
        Product.objects
        .filter(
            hotel=department.hotel,
            departments=department,
            is_active=True,
        )
        .order_by("name")
        .distinct()
    )

    # Registered linen is managed through the dedicated Linen/Laundry
    # workflow, never through operational department stock requests.
    if department.department_type in ("HOUSEKEEPING", "LAUNDRY"):
        products = products.filter(linen_item__isnull=True)

    # Housekeeping may request its existing INTERNAL/CONSUMABLE supplies,
    # plus only resale products explicitly approved for Housekeeping.
    if department.department_type == "HOUSEKEEPING":
        products = products.filter(
            Q(usage_type__in=("INTERNAL", "CONSUMABLE"))
            | Q(usage_type="RESALE", housekeeping_issue_eligible=True)
            | Q(is_guest_amenity=True, usage_type="RESALE")
        )

    stock_map = {
        stock.product_id: stock.quantity
        for stock in Stock.objects.filter(department=department)
    }
    prepared_stock_map = {
        stock.product_id: stock.quantity
        for stock in PreparedIngredientStock.objects.filter(department=department)
    }

    if request.method == "POST":

        product_id = request.POST.get(
            "product_id",
            "",
        ).strip()

        if not product_id:
            messages.error(
                request,
                "Please select a product.",
            )
            return redirect(request.path)

        product = get_object_or_404(
            products,
            pk=product_id,
        )

        prepared_unit = bool(
            department.department_type == "HOUSEKEEPING" and product.product_type == "HOUSEKEEPING" and product.requires_preparation
        )
        if department.department_type == "RESTAURANT" or prepared_unit:
            fulfillment_type = "STORE"
        else:
            fulfillment_type = request.POST.get(
                "fulfillment_type",
                ""
            ).strip()

            if fulfillment_type not in (
                "STORE",
                "PURCHASE",
            ):
                messages.error(
                    request,
                    "Please select how this request should be fulfilled.",
                )
                return redirect(request.path)

        try:
            quantity = int(request.POST.get("quantity", 0))
        except (TypeError, ValueError):
            quantity = 0

        if quantity <= 0:
            messages.error(
                request,
                "Quantity must be greater than zero.",
            )
            return redirect(request.path)

        LowStockRequest.objects.create(
            product=product,
            department=department,
            requested_quantity=quantity,
            requested_in_purchase_units=(fulfillment_type == "PURCHASE"),
            fulfillment_type=fulfillment_type,
            requested_by=request.user,
            prepared_unit=prepared_unit,
        )

        messages.success(
            request,
            "Stock request submitted successfully.",
        )

        return redirect(request.path)

    if department.department_type == "HOUSEKEEPING":
        requests_url = "housekeeping_stock_requests"

    elif department.department_type == "MAINTENANCE":
        requests_url = "maintenance_stock_requests"

    elif department.department_type == "LAUNDRY":
        requests_url = "laundry:laundry_stock_requests"

    elif department.department_type == "STORE":
        requests_url = "store_requests"
        
    elif department.department_type == "RESTAURANT":
        requests_url = "restaurant_stock_requests"

    else:
        raise PermissionDenied(
            "This department does not have a valid stock request destination."
        )

    return render(
        request,
        "inventory/department_request_stock.html",
        {
            "department": department,
            "products": products,
            "stock_map": stock_map,
            "prepared_stock_map": prepared_stock_map,
            "requests_url": requests_url,
        },
    )


@role_required("STORE", "MAINTENANCE", "HOUSEKEEPING", "LAUNDRY",  "RESTAURANT",
 )
def department_stock_requests(request):

    department = request.user.department

    if not department:
        raise PermissionDenied(
            "You are not assigned to a department."
        )

    if department.department_type == "HOUSEKEEPING" and not is_department_head(request.user):
        raise PermissionDenied(
            "Housekeeping stock requests are managed by the Housekeeping Head. "
            "Staff receive supplies through direct staff custody issuance."
        )

    if department.department_type not in (
        "MAINTENANCE",
        "HOUSEKEEPING",
        "LAUNDRY",
        "STORE",
        "RESTAURANT",
        
    ):
        raise PermissionDenied(
            "This department does not use the operational stock request workflow."
        )

    date_from = request.GET.get("from")
    date_to = request.GET.get("to")
    sort = request.GET.get("sort", "-date")

    allowed_sorts = {
        "date": "created_at",
        "-date": "-created_at",
        "product": "product__name",
        "-product": "-product__name",
        "status": "status",
        "-status": "-status",
        "quantity": "requested_quantity",
        "-quantity": "-requested_quantity",
    }

    order_by = allowed_sorts.get(
        sort,
        "-created_at",
    )

    requests = (
        LowStockRequest.objects
        .filter(
            department=department,
            requested_by=request.user,
        )
        .select_related(
            "product",
            "purchase_order",
        )
        .prefetch_related(
            "transfers",
        )
    )

    if date_from and date_to:
        requests = requests.filter(
            created_at__date__range=[
                date_from,
                date_to,
            ]
        )

    requests = requests.order_by(order_by)
    for req in requests:

        if req.fulfillment_type == "STORE":

            req.total_issued = sum(
                t.quantity
                for t in req.transfers.all()
            )

            req.remaining_quantity = max(
                req.requested_quantity - req.total_issued,
                0,
            )

        else:

            req.total_issued = None
            req.remaining_quantity = None

    if department.department_type == "HOUSEKEEPING":
        request_stock_url = "housekeeping_request_stock"
        back_url = "housekeeping_dashboard"
        back_label = "Back to Housekeeping"
    
    elif department.department_type == "STORE":
        request_stock_url = "store_request_low_stock"
        back_url = "store_dashboard"
        back_label = "Back to Store"

    elif department.department_type == "MAINTENANCE":
        request_stock_url = "maintenance_request_stock"
        back_url = "maintenance_dashboard"
        back_label = "Back to Maintenance"
    
    elif department.department_type == "RESTAURANT":
        request_stock_url = "restaurant_request_stock"
        back_url = "restaurant_pos_v2"
        back_label = "Back to Restaurant"

    elif department.department_type == "LAUNDRY":
        request_stock_url = "laundry:laundry_request_stock"
        back_url = "laundry:dashboard"
        back_label = "Back to Laundry"

    else:
        raise PermissionDenied(
            "This department does not use the operational stock request workflow."
        )

    return render(
        request,
        "inventory/department_stock_requests.html",
        {
            "department": department,
            "requests": requests,
            "date_from": date_from,
            "date_to": date_to,
            "current_sort": sort,
            "request_stock_url": request_stock_url,
            "back_url": back_url,
            "back_label": back_label,
        },
    )

@role_required("MANAGER", "ADMIN", "DIRECTOR")
@transaction.atomic
def review_stock_request(request, pk):

    hotels = get_accessible_hotels(request.user)

    req = get_object_or_404(
        LowStockRequest,
        pk=pk,
        status="PENDING",
        fulfillment_type="PURCHASE",
        department__hotel__in=hotels,
    )

    request_unit_label = (
        req.product.purchase_unit or req.product.base_unit
        if req.requested_in_purchase_units
        else req.product.base_unit
    )
    approval_step = 1 if req.requested_in_purchase_units else max(req.product.unit_multiplier, 1)
    max_approvable_quantity = req.requested_quantity
    default_approved_quantity = (
        req.requested_quantity
        if req.requested_in_purchase_units
        else (req.requested_quantity // approval_step) * approval_step
    )

    if request.method == "POST":
        action = request.POST.get("action")
        note = request.POST.get("manager_note", "").strip()

        # ---- REJECT ----
        if action == "reject":
            req.status = "REJECTED"
            req.manager_note = note
            req.reviewed_by = request.user
            req.reviewed_at = timezone.now()
            req.save()

            messages.info(request, "Stock request rejected.")
            return redirect("inventory:manager_stock_requests")

        # ---- APPROVE ----
        if action == "approve":
            try:
                approved_qty = int(request.POST.get("approved_quantity", 0))
            except (TypeError, ValueError):
                approved_qty = 0

            if approved_qty <= 0:
                messages.error(request, "Approved quantity must be greater than zero.")
                return redirect(request.path)

            if approved_qty > req.requested_quantity:
                messages.error(
                    request,
                    "Approved quantity cannot exceed requested quantity."
                )
                return redirect(request.path)

            if req.requested_in_purchase_units:
                purchase_quantity = approved_qty
            else:
                multiplier = max(req.product.unit_multiplier, 1)
                if approved_qty % multiplier:
                    messages.error(
                        request,
                        f"This older request is recorded in {req.product.base_unit}. "
                        f"Approve a quantity divisible by {multiplier} so it converts to whole {req.product.purchase_unit or req.product.base_unit} units."
                    )
                    return redirect(request.path)
                purchase_quantity = approved_qty // multiplier

            if purchase_quantity <= 0:
                messages.error(
                    request,
                    "The approved quantity is not enough to create one whole purchase unit."
                )
                return redirect(request.path)

            # Create DRAFT Purchase Order in the product's purchase unit.
            po = PurchaseOrder.objects.create(
                department=req.department,
                created_by=request.user,
                status="DRAFT"
            )

            PurchaseItem.objects.create(
                purchase_order=po,
                product=req.product,
                purchase_quantity=purchase_quantity,
                unit_cost=0
            )

            # Link request → PO
            req.status = "APPROVED"
            req.manager_note = note
            req.reviewed_by = request.user
            req.reviewed_at = timezone.now()
            req.purchase_order = po
            req.save()

            messages.success(
                request,
                f"Approved. Draft Purchase Order #{po.id} created."
            )

            return redirect("inventory:po_detail", pk=po.pk)

    return render(
        request,
        "inventory/manager/review_request.html",
        {
            "request_obj": req,
            "request_unit_label": request_unit_label,
            "approval_step": approval_step,
            "max_approvable_quantity": max_approvable_quantity,
            "default_approved_quantity": default_approved_quantity,
            "is_legacy_base_unit_request": not req.requested_in_purchase_units,
        }
    )



def product_edit(request, pk):
    from restaurant.models import MenuItem

    accessible_hotels = get_accessible_hotels(request.user)

    product = get_object_or_404(
        Product.objects.select_related("hotel"),
        pk=pk,
        hotel__in=accessible_hotels,
    )

    if not can_edit_product(request.user, product):
        raise PermissionDenied

    allowed_product_types = (
        {"RAW", "FOOD", "SNACK"}
        if request.user.role == "KITCHEN"
        else {value for value, _label in Product.PRODUCT_TYPE}
    )
    if product.product_type not in allowed_product_types:
        raise PermissionDenied("You are not authorised to edit this product category.")

    form = ProductForm(
        request.POST or None,
        instance=product,
        hotel=product.hotel,
        allowed_product_types=allowed_product_types,
    )

    if is_department_head(request.user):
        form.fields["departments"].queryset = (
            form.fields["departments"].queryset.filter(
                pk=request.user.department_id,
            )
        )

    if form.is_valid():
        selected_departments = form.cleaned_data.get(
            "departments"
        )

        if not selected_departments:
            form.add_error(
                "departments",
                "At least one department must be selected.",
            )
        else:
            for department in selected_departments:
                if not can_create_product(
                    request.user,
                    department,
                ):
                    raise PermissionDenied

            try:
                with transaction.atomic():
                    product = form.save(commit=False)

                    if product.product_type == "FOOD":
                        product.base_unit = "portion"
                        product.purchase_unit = "portion"
                        product.unit_multiplier = 1
                        product.cost_price = 0
                        product.usage_type = "RESALE"

                    product.save()
                    form.save_m2m()

                    sync_product_linen_registration(
                        product,
                        form,
                    )

                    if product.usage_type == "RESALE":
                        menu_item, created = (
                            MenuItem.objects.get_or_create(
                                product=product,
                                defaults={
                                    "name": product.name,
                                    "price": product.price or 0,
                                    "is_active": True,
                                },
                            )
                        )

                        if not created:
                            menu_item.name = product.name
                            menu_item.price = product.price or 0
                            menu_item.is_active = True
                            menu_item.save()

                    sync_product_service_menu_registration(product)

            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                messages.success(
                    request,
                    "Product updated.",
                )
                return redirect("inventory:product_list")

    return render(
        request,
        "inventory/product_form.html",
        {
            "form": form,
            "product": product,
            "hotels": accessible_hotels,
            "selected_hotel": product.hotel,
        },
    )


@require_POST
def product_delete(request, pk):
    accessible_hotels = get_accessible_hotels(request.user)

    product = get_object_or_404(
        Product,
        pk=pk,
        hotel__in=accessible_hotels,
    )

    if not can_archive_product(
        request.user,
        product,
    ):
        raise PermissionDenied

    product.is_active = False

    product.save(
        update_fields=["is_active"],
    )

    messages.success(
        request,
        "Product archived.",
    )

    return redirect(
        "inventory:product_list",
    )

@role_required("ADMIN", "DIRECTOR")
def stock_corrections(request):
    from .forms_stock_correction import StockCorrectionForm
    from .models import StockCorrection
    from .services.stock_corrections import post_stock_correction

    hotels = get_accessible_hotels(request.user).filter(is_active=True).order_by("name")
    if not hotels.exists():
        raise PermissionDenied

    hotel_id = request.POST.get("hotel") if request.method == "POST" else request.GET.get("hotel")
    selected_hotel = hotels.filter(pk=hotel_id).first() if hotel_id else (
        hotels.first() if hotels.count() == 1 else None
    )
    if request.method == "POST":
        form = StockCorrectionForm(request.POST, hotels=hotels)
        if form.is_valid():
            try:
                correction = post_stock_correction(
                    hotel=form.cleaned_data["hotel"],
                    product=form.cleaned_data["product"],
                    department=form.cleaned_data["department"],
                    counted_quantity=form.cleaned_data["counted_quantity"],
                    unit_cost=(
                        form.cleaned_data["purchase_unit_cost"] / Decimal(form.cleaned_data["product"].unit_multiplier)
                        if form.cleaned_data.get("purchase_unit_cost") is not None
                        and form.cleaned_data["product"].unit_multiplier >= 1
                        else None
                    ),
                    reason=form.cleaned_data["reason"],
                    user=request.user,
                )
            except (ValidationError, ValueError, PermissionError) as exc:
                form.add_error(None, " ".join(getattr(exc, "messages", [str(exc)])))
            else:
                messages.success(
                    request,
                    f"Correction {correction.reference} posted. Journal entry #{correction.journal_entry_id}.",
                )
                return redirect(f"{reverse('inventory:stock_corrections')}?hotel={correction.department.hotel_id}")
    else:
        form = StockCorrectionForm(
            hotels=hotels,
            initial={
                "hotel": selected_hotel.pk if selected_hotel else "",
                "department": request.GET.get("department", ""),
            },
        )

    corrections = StockCorrection.objects.select_related(
        "product", "department__hotel", "created_by", "journal_entry"
    ).filter(department__hotel__in=hotels)
    if selected_hotel:
        corrections = corrections.filter(department__hotel=selected_hotel)

    return render(request, "inventory/stock_corrections.html", {
        "form": form,
        "hotels": hotels,
        "selected_hotel": selected_hotel,
        "corrections": corrections[:200],
    })


@role_required("ADMIN", "DIRECTOR")
@require_POST
@transaction.atomic
def stock_correction_reverse(request, pk):
    from .services.stock_corrections import reverse_stock_correction

    hotels = get_accessible_hotels(request.user).filter(is_active=True)
    try:
        correction = reverse_stock_correction(
            correction_id=pk,
            reason=request.POST.get("reversal_reason", ""),
            user=request.user,
            accessible_hotels=hotels,
        )
    except (ValidationError, ValueError, PermissionError) as exc:
        messages.error(request, " ".join(getattr(exc, "messages", [str(exc)])))
    else:
        messages.success(
            request,
            f"Correction {correction.reference} reversed. Reversal journal #{correction.reversal_journal_entry_id}.",
        )
    return redirect("inventory:stock_corrections")
