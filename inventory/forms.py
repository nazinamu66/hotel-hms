
from .models import (
    Supplier,
    PurchaseOrder,
    PurchaseItem,
    Product,
    Department,
)
from django import forms
from django.core.exceptions import ValidationError
from linen.models import LinenItem


class ProductForm(forms.ModelForm):

    register_as_linen = forms.BooleanField(
        required=False,
        label="Register as linen",
        help_text=(
            "Enable linen circulation for reusable items "
            "such as bedsheets, towels, and pillowcases."
        ),
    )

    linen_par_level = forms.IntegerField(
        required=False,
        min_value=0,
        initial=0,
        label="Linen par level",
    )

    linen_minimum_level = forms.IntegerField(
        required=False,
        min_value=0,
        initial=0,
        label="Linen minimum level",
    )

    def __init__(
        self,
        *args,
        hotel=None,
        maintenance_mode=False,
        allowed_product_types=None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)

        self.hotel = hotel
        self.maintenance_mode = maintenance_mode
        self.allowed_product_types = (
            set(allowed_product_types)
            if allowed_product_types is not None
            else {value for value, _label in Product.PRODUCT_TYPE}
        )

        # Product-type access is enforced by the form as well as the view.
        # This prevents a forged POST from selecting a hidden category.
        self.fields["product_type"].choices = [
            choice for choice in Product.PRODUCT_TYPE
            if choice[0] in self.allowed_product_types
        ]
        if not (self.instance and self.instance.pk) and not self.is_bound and self.fields["product_type"].choices:
            self.fields["product_type"].initial = self.fields["product_type"].choices[0][0]

        # A purchase unit must contain at least one base unit.
        self.fields["unit_multiplier"].widget.attrs["min"] = 1

        # ----------------------------------------------------
        # Department queryset
        # ----------------------------------------------------

        if hotel:
            self.fields["departments"].queryset = (
                Department.objects
                .filter(
                    hotel=hotel,
                    is_active=True,
                )
                .order_by("name")
            )
        else:
            self.fields["departments"].queryset = (
                Department.objects.none()
            )

        # ----------------------------------------------------
        # Maintenance mode
        # ----------------------------------------------------

        if maintenance_mode:
            self.fields["usage_type"].initial = "INTERNAL"
            self.fields["usage_type"].disabled = True

            maintenance_department = (
                Department.objects
                .filter(
                    hotel=hotel,
                    code="MNT",
                    department_type="MAINTENANCE",
                    is_active=True,
                )
                .first()
            )

            if maintenance_department:
                self.fields["departments"].initial = [
                    maintenance_department.pk
                ]

            self.fields["departments"].disabled = True

        # ----------------------------------------------------
        # Sensible department recommendations for a new product.
        # These are initial selections only; management may change them.
        # The view still applies the user's department permissions.
        # ----------------------------------------------------
        if not self.is_bound and not (self.instance and self.instance.pk) and hotel:
            recommended_types = {
                "RAW": {"STORE", "KITCHEN"},
                "FOOD": {"KITCHEN", "RESTAURANT"},
                "SNACK": {"KITCHEN", "RESTAURANT"},
                "DRINK": {"STORE", "RESTAURANT"},
                "HOUSEKEEPING": {"STORE", "HOUSEKEEPING"},
                "LAUNDRY": {"STORE", "LAUNDRY"},
                "BOUTIQUE": {"STORE"},
            }
            selected_type = self.fields["product_type"].initial
            department_types = recommended_types.get(selected_type, set())
            recommended_ids = list(
                Department.objects.filter(
                    hotel=hotel, is_active=True,
                    department_type__in=department_types,
                ).values_list("pk", flat=True)
            )
            if recommended_ids:
                self.fields["departments"].initial = recommended_ids

        # ----------------------------------------------------
        # Existing linen registration
        # ----------------------------------------------------

        existing_linen = None

        if self.instance and self.instance.pk:
            existing_linen = (
                LinenItem.objects
                .filter(product=self.instance)
                .first()
            )

        self.fields["register_as_linen"].initial = bool(
            existing_linen
        )

        self.fields["linen_par_level"].initial = (
            existing_linen.par_level
            if existing_linen
            else 0
        )

        self.fields["linen_minimum_level"].initial = (
            existing_linen.minimum_level
            if existing_linen
            else 0
        )

    class Meta:
        model = Product
        fields = [
            "name",
            "sku",
            "barcode",
            "product_type",
            "requires_preparation",
            "standard_portion_size",
            "portion_unit",
            "base_unit",
            "purchase_unit",
            "unit_multiplier",
            "supply_source",
            "departments",
            "usage_type",
            "housekeeping_issue_eligible",
            "reorder_level",
            "price",
            "purchase_cost",
        ]

        widgets = {
            "departments": forms.CheckboxSelectMultiple(),
        }

    def clean(self):
        cleaned_data = super().clean()

        # ----------------------------------------------------
        # Department security
        # ----------------------------------------------------

        departments = cleaned_data.get("departments")

        if self.hotel and departments:
            invalid_departments = departments.exclude(
                hotel=self.hotel,
            )

            if invalid_departments.exists():
                raise forms.ValidationError(
                    "Products can only be assigned to "
                    "departments belonging to the selected hotel."
                )

        product_type = cleaned_data.get("product_type")
        if product_type not in self.allowed_product_types:
            self.add_error(
                "product_type",
                "You are not authorised to create or edit this product category.",
            )
        usage_type = cleaned_data.get("usage_type")
        price = cleaned_data.get("price")
        purchase_cost = cleaned_data.get("purchase_cost")
        unit_multiplier = cleaned_data.get("unit_multiplier")

        # ----------------------------------------------------
        # Hotel-scoped identifier uniqueness
        # ----------------------------------------------------

        sku = cleaned_data.get("sku")
        if self.hotel and sku:
            duplicate_sku = Product.objects.filter(
                hotel=self.hotel,
                sku__iexact=sku.strip(),
            )
            if self.instance and self.instance.pk:
                duplicate_sku = duplicate_sku.exclude(pk=self.instance.pk)
            if duplicate_sku.exists():
                self.add_error(
                    "sku",
                    "This SKU is already in use for this hotel. Please choose another SKU.",
                )

        barcode = cleaned_data.get("barcode")
        if self.hotel and barcode and barcode.strip():
            duplicate_barcode = Product.objects.filter(
                hotel=self.hotel,
                barcode__iexact=barcode.strip(),
            )
            if self.instance and self.instance.pk:
                duplicate_barcode = duplicate_barcode.exclude(pk=self.instance.pk)
            if duplicate_barcode.exists():
                self.add_error(
                    "barcode",
                    "This barcode is already registered for this hotel.",
                )

        # ----------------------------------------------------
        # Cost calculation
        # ----------------------------------------------------

        if purchase_cost and unit_multiplier:
            cost_price = purchase_cost / unit_multiplier
            cleaned_data["cost_price"] = cost_price
            self.instance.cost_price = cost_price

        # ----------------------------------------------------
        # FOOD rules
        # ----------------------------------------------------

        if product_type in ("FOOD", "SNACK"): 
            cleaned_data["usage_type"] = "RESALE"
            cleaned_data["purchase_cost"] = 0
            cleaned_data["cost_price"] = 0

            self.instance.cost_price = 0

            if product_type == "SNACK" and (not price or price <= 0):
                raise forms.ValidationError("Prepared snacks must have a selling price.")

        # ----------------------------------------------------
        # SERVICE rules: services are sold through POS but never stocked.
        # ----------------------------------------------------

        if product_type == "SERVICE":
            cleaned_data["usage_type"] = "INTERNAL"
            usage_type = "INTERNAL"
            cleaned_data["purchase_cost"] = 0
            cleaned_data["cost_price"] = 0
            cleaned_data["requires_preparation"] = False
            self.instance.usage_type = "INTERNAL"
            self.instance.cost_price = 0
            if not price or price <= 0:
                raise forms.ValidationError("Services must have a positive selling price.")

        # ----------------------------------------------------
        # EQUIPMENT validation
        # ----------------------------------------------------

        if product_type == "EQUIPMENT":
            cleaned_data["usage_type"] = "ASSET"
            if not purchase_cost or purchase_cost <= 0:
                raise forms.ValidationError("Equipment must have a purchase cost.")
            if unit_multiplier != 1:
                raise forms.ValidationError("Equipment must use one base unit per purchased unit (unit multiplier = 1).")
            if not cleaned_data.get("base_unit"):
                raise forms.ValidationError("Choose a base unit such as pcs for equipment.")

        # ----------------------------------------------------
        # RESALE validation
        # ----------------------------------------------------

        elif usage_type == "RESALE" and product_type not in ("FOOD", "SNACK"):
            if not price:
                raise forms.ValidationError(
                    "Resale products must have a selling price."
                )

            if not purchase_cost:
                raise forms.ValidationError(
                    "Resale products must have a purchase cost."
                )

        if cleaned_data.get("housekeeping_issue_eligible") and cleaned_data.get("usage_type") != "RESALE":
            self.add_error(
                "housekeeping_issue_eligible",
                "This opt-in is only available for resale products.",
            )

        # ----------------------------------------------------
        # Linen validation
        # ----------------------------------------------------

        if cleaned_data.get("register_as_linen"):
            if product_type == "EQUIPMENT":
                raise forms.ValidationError("Equipment cannot be registered as linen.")
            # Use the final usage type after applying FOOD rules.
            final_usage_type = cleaned_data.get("usage_type")

            if final_usage_type != "ASSET":
                raise forms.ValidationError(
                    "Only products with usage type ASSET "
                    "can be registered as linen."
                )

            par_level = cleaned_data.get("linen_par_level")
            minimum_level = cleaned_data.get(
                "linen_minimum_level"
            )

            if par_level is None or minimum_level is None:
                raise forms.ValidationError(
                    "Enter both the linen par level "
                    "and minimum level."
                )

            if minimum_level > par_level:
                raise forms.ValidationError(
                    "Linen minimum level cannot exceed "
                    "the par level."
                )

        return cleaned_data

    def save(self, commit=True):
        instance = super().save(commit=False)

        purchase_cost = self.cleaned_data.get("purchase_cost")
        unit_multiplier = self.cleaned_data.get("unit_multiplier")

        if purchase_cost and unit_multiplier:
            instance.cost_price = (
                purchase_cost / unit_multiplier
            )

        if commit:
            instance.save()
            self.save_m2m()

        return instance


class SupplierForm(forms.ModelForm):

    class Meta:
        model = Supplier
        fields = [
            "name",
            "phone",
            "email",
            "address",
        ]


class PurchaseOrderForm(forms.ModelForm):

    class Meta:
        model = PurchaseOrder
        fields = [
            "supplier",
            "department",
        ]

    def __init__(self, *args, hotels=None, **kwargs):
        super().__init__(*args, **kwargs)

        suppliers = Supplier.objects.filter(is_active=True)
        if hotels is not None:
            suppliers = suppliers.filter(hotel__in=hotels)

        self.fields["supplier"].queryset = suppliers.order_by("name")

    def clean(self):
        cleaned_data = super().clean()
        supplier = cleaned_data.get("supplier")
        department = cleaned_data.get("department")

        if supplier and department and supplier.hotel_id != department.hotel_id:
            self.add_error(
                "supplier",
                "The supplier and destination department must belong to the same hotel.",
            )

        return cleaned_data


class PurchaseItemForm(forms.ModelForm):

    def __init__(self, *args, hotel=None, department=None, **kwargs):
        super().__init__(*args, **kwargs)

        products = Product.objects.filter(is_active=True)
        if hotel is not None:
            products = products.filter(hotel=hotel)

        # Prepared foods and snacks are produced by the Kitchen. They must
        # never be added to a Store purchase order as purchased stock.
        if department is not None and department.department_type == "STORE":
            products = products.exclude(product_type__in=("FOOD", "SNACK"))

        self.fields["product"].queryset = products.order_by("name")

    class Meta:
        model = PurchaseItem
        fields = [
            "product",
            "purchase_quantity",
            "unit_cost",
        ]
