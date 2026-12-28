from django.db import models, transaction
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.text import slugify
from decimal import Decimal
from datetime import date



# from inventory.models import Department




User = settings.AUTH_USER_MODEL

class Organization(models.Model):

    name = models.CharField(
        max_length=150,
        unique=True,
    )

    logo = models.ImageField(
        upload_to="organization_logos/",
        blank=True,
        null=True,
    )

    slug = models.SlugField(
        max_length=150,
        unique=True,
        blank=True,
    )

    is_active = models.BooleanField(
        default=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    def save(self, *args, **kwargs):

        if not self.slug:
            self.slug = slugify(self.name)

        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


# =========================
# CORE STRUCTURE
# =========================

from django.db import models
from django.utils.text import slugify


class Hotel(models.Model):

    organization = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        related_name="hotels",
        null=True,
        blank=True,
    )

    name = models.CharField(
        max_length=150,
        unique=True,
    )

    slug = models.SlugField(
        unique=True,
        blank=True,
    )

    location = models.CharField(
        max_length=150,
        blank=True,
    )

    is_active = models.BooleanField(
        default=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    def save(self, *args, **kwargs):

        if not self.slug:
            self.slug = slugify(self.name)

        super().save(*args, **kwargs)

    def __str__(self):
        return self.name

class HotelFeature(models.Model):

    FEATURE_CHOICES = (
        ("FRONTDESK", "Front Desk"),
        ("RESTAURANT", "Restaurant"),
        ("KITCHEN", "Kitchen"),
        ("STORE", "Store"),
        ("HOUSEKEEPING", "Housekeeping"),
        ("LAUNDRY", "Laundry"),
        ("GYM", "Gym"),
        ("SALON", "Salon"),
        ("POOL", "Swimming Pool"),
        ("SPA", "Spa"),
        ("BOUTIQUE", "Boutique Shop"),
        ("WIFI", "Wi-Fi Management"),
    )

    hotel = models.ForeignKey(
        "inventory.Hotel",
        on_delete=models.CASCADE,
        related_name="features"
    )

    feature = models.CharField(
        max_length=30,
        choices=FEATURE_CHOICES
    )

    is_active = models.BooleanField(default=True)

    class Meta:
        unique_together = ("hotel", "feature")

    def __str__(self):
        return f"{self.hotel.name} - {self.feature}"
    
from django.db import models
from django.utils.text import slugify


class Department(models.Model):

    DEPARTMENT_TYPES = (

        # ---------------- Operations ----------------

        ("FRONTDESK", "Front Desk"),
        ("HOUSEKEEPING", "Housekeeping"),
        ("RESTAURANT", "Restaurant"),
        ("KITCHEN", "Kitchen"),
        ("STORE", "Store"),
        ("LAUNDRY", "Laundry"),
        ("GYM", "Gym"),
        ("SALON", "Salon"),

        # ---------------- Administration ----------------

        ("ACCOUNTING", "Accounting"),
        ("ADMINISTRATION", "Administration"),
        ("HUMAN_RESOURCES", "Human Resources"),
        ("MAINTENANCE", "Maintenance"),
        ("SECURITY", "Security"),
        ("IT", "Information Technology"),
    )

    hotel = models.ForeignKey(
        Hotel,
        on_delete=models.CASCADE,
        related_name="departments",
    )

    code = models.CharField(
        max_length=10,
    )

    name = models.CharField(max_length=100)

    slug = models.SlugField(blank=True)

    department_type = models.CharField(
        max_length=30,
        choices=DEPARTMENT_TYPES,
    )
    def __str__(self):
        return self.name

    is_active = models.BooleanField(default=True)
    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["hotel", "code"],
                name="unique_department_code_per_hotel",
            ),
            models.UniqueConstraint(
                fields=["hotel", "name"],
                name="unique_department_name_per_hotel",
            ),
        ]
        ordering = ["hotel__name", "name"]

class Supplier(models.Model):

    hotel = models.ForeignKey(
        Hotel,
        on_delete=models.PROTECT,
        related_name="suppliers",
    )

    name = models.CharField(max_length=150)
    phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Product(models.Model):

    # -----------------------------
    # PRODUCT CLASSIFICATION
    # -----------------------------
    PRODUCT_TYPE = (
        ("RAW", "Raw Material"),
        ("FOOD", "Prepared Food"),
        ("SNACK", "Prepared Snack"),
        ("DRINK", "Beverage"),
        ("HOUSEKEEPING", "Housekeeping Supply"),
        ("LAUNDRY", "Laundry Supply"),
        ("BOUTIQUE", "Boutique Item"),
        ("EQUIPMENT", "Equipment"),
        ("SERVICE", "Service"),
    )

    # 🔥 NEW (CRITICAL)
    USAGE_TYPE = (
        ("CONSUMABLE", "Consumable"),     # sugar, soap, tea
        ("RESALE", "Resale Item"),        # drinks, boutique
        ("INTERNAL", "Internal Use"),     # cleaning, ops
        ("ASSET", "Asset"),               # linen and individually tracked equipment
    )

    SUPPLY_SOURCE_CHOICES = (
        ("STORE", "From Store"),
        ("DIRECT", "Direct Purchase"),
    )

    # -----------------------------
    # BASIC INFO
    # -----------------------------
    name = models.CharField(max_length=150)

    sku = models.CharField(
        max_length=50,
    )

    barcode = models.CharField(
        max_length=50,
        blank=True,
        null=True,
    )
    hotel = models.ForeignKey(
        Hotel,
        on_delete=models.PROTECT,
        related_name="products",
    )

    # -----------------------------
    # CLASSIFICATION
    # -----------------------------
    product_type = models.CharField(
        max_length=20,
        choices=PRODUCT_TYPE,
        default="RAW"
    )

    usage_type = models.CharField(
        max_length=20,
        choices=USAGE_TYPE,
        default="CONSUMABLE"
    )
    requires_preparation = models.BooleanField(default=False)
    standard_portion_size = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    portion_unit = models.CharField(max_length=20, default="portion", blank=True)

    supply_source = models.CharField(
        max_length=10,
        choices=SUPPLY_SOURCE_CHOICES,
        default="STORE"
    )

    # -----------------------------
    # UNITS & PRICING
    # -----------------------------
    base_unit = models.CharField(
        max_length=20,
        help_text="Internal unit (kg, pcs, litre)"
    )

    operational_unit_name = models.CharField(
        max_length=20,
        blank=True,
        help_text="Optional working unit used by staff, e.g. ml or gram.",
    )
    operational_units_per_base_unit = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Number of operational units in one base unit, e.g. 1000 ml per bottle.",
    )

    purchase_unit = models.CharField(
        max_length=20,
        blank=True,
        help_text="Purchase unit (bag, carton, crate)"
    )

    purchase_cost = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
        help_text="Cost per purchase unit (carton, bag, crate)"
    )

    unit_multiplier = models.PositiveIntegerField(
        default=1,
        help_text="How many base units in purchase unit"
    )

    price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0
    )

    cost_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0
    )
    # -----------------------------
    # CONTROL
    # -----------------------------
    reorder_level = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    housekeeping_issue_eligible = models.BooleanField(
        default=False,
        help_text=(
            "Allow this resale product to be issued to Housekeeping. "
            "Guest-room amenity classification is controlled separately."
        ),
    )
    is_guest_amenity = models.BooleanField(
        default=False,
        help_text=(
            "Classify this item as a guest-room amenity placed in rooms by "
            "Housekeeping, rather than a cleaning material."
        ),
    )

    departments = models.ManyToManyField(
        "inventory.Department",
        blank=True,
        help_text="Departments allowed to use/request this product"
    )

    created_at = models.DateTimeField(auto_now_add=True)

    # -----------------------------
    # META
    # -----------------------------
    class Meta:
        ordering = ["name"]

        constraints = [
            models.UniqueConstraint(
                fields=["hotel", "name"],
                name="unique_hotel_product_name",
            ),
            models.UniqueConstraint(
                fields=["hotel", "sku"],
                name="unique_hotel_product_sku",
            ),
            models.UniqueConstraint(
                fields=["hotel", "barcode"],
                name="unique_hotel_product_barcode",
            ),
        ]

    # -----------------------------
    # VALIDATION
    # -----------------------------
    def clean(self):

        if self.unit_multiplier is None or self.unit_multiplier < 1:
            raise ValidationError({
                "unit_multiplier": "Purchase unit conversion must be at least 1 base unit."
            })

        operational_name = (self.operational_unit_name or "").strip()
        operational_factor = self.operational_units_per_base_unit
        if operational_name and operational_factor is None:
            raise ValidationError({
                "operational_units_per_base_unit": "Enter a positive number of operational units per base unit."
            })
        if operational_factor is not None and operational_factor <= 0:
            raise ValidationError({
                "operational_units_per_base_unit": "Operational units per base unit must be greater than zero."
            })
        if operational_factor is not None and not operational_name:
            raise ValidationError({
                "operational_unit_name": "Enter the operational unit name for this conversion."
            })
        self.operational_unit_name = operational_name

        if self.requires_preparation and self.operational_unit_name:
            raise ValidationError({
                "operational_unit_name": "Prepared products already use their configured portion unit. Do not add a second operational conversion."
            })

        if self.requires_preparation:
            if self.product_type not in ("RAW", "HOUSEKEEPING"):
                raise ValidationError({"requires_preparation": "Only raw ingredients and Housekeeping supplies can require preparation."})
            if self.product_type == "HOUSEKEEPING" and self.usage_type not in ("INTERNAL", "CONSUMABLE"):
                raise ValidationError({"requires_preparation": "Prepared Housekeeping supplies must be Internal or Consumable."})
            if self.standard_portion_size is None or self.standard_portion_size <= 0:
                raise ValidationError({"standard_portion_size": "Enter a positive standard portion size."})
            if not (self.portion_unit or "").strip():
                raise ValidationError({"portion_unit": "Enter a portion unit label."})
        else:
            self.standard_portion_size = None
            self.portion_unit = (self.portion_unit or "portion").strip() or "portion"

        # ----------------------------------
        # RAW MATERIAL RULES
        # ----------------------------------
        if self.product_type == "RAW":

            if self.supply_source == "DIRECT":
                raise ValidationError("Raw materials should normally come from store.")

            if self.cost_price <= 0:
                raise ValidationError("Raw materials must have cost price.")

        # ----------------------------------
        # FINISHED FOOD RULES
        # ----------------------------------
        if self.product_type in ("FOOD", "SNACK"):

            # 🔥 FOOD is always produced, not purchased
            self.supply_source = "STORE"

            # 🔥 cost comes from recipe, NOT manual
            self.cost_price = 0

            # 🔥 must be resale
            if self.usage_type != "RESALE":
                raise ValidationError("Prepared food and snacks must be RESALE.")
            if self.product_type == "SNACK" and self.price <= 0:
                raise ValidationError("Prepared snacks must have a selling price.")

        # ----------------------------------
        # DRINK / BOUTIQUE RULES
        # ----------------------------------
        if self.product_type in ["DRINK", "BOUTIQUE"]:

            if self.usage_type != "RESALE":
                raise ValidationError("Sellable items must be RESALE.")

            if self.cost_price <= 0:
                raise ValidationError("Resale items must have cost price.")

        # ----------------------------------
        # EQUIPMENT RULES
        # ----------------------------------
        if self.product_type == "EQUIPMENT":
            if self.usage_type != "ASSET":
                raise ValidationError("Equipment products must use usage type ASSET.")
            if self.unit_multiplier != 1:
                raise ValidationError("Equipment must use one base unit per purchased unit.")
            if self.purchase_cost <= 0:
                raise ValidationError("Equipment must have a purchase cost.")

        # ----------------------------------
        # SERVICE RULES
        # ----------------------------------
        if self.product_type == "SERVICE":

            if self.usage_type != "INTERNAL":
                raise ValidationError("Service items must be INTERNAL.")
            if self.price <= 0:
                raise ValidationError("Service items must have a positive selling price.")

    # -----------------------------
    # SAVE
    # -----------------------------
    def save(self, *args, **kwargs):

        if self.name:
            self.name = self.name.strip().title()

        if self.sku:
            self.sku = self.sku.strip().upper()

        if self.barcode:
            self.barcode = self.barcode.strip() or None
        else:
            self.barcode = None

        # 🔥 AUTO COST NORMALIZATION
        if self.unit_multiplier > 0 and self.purchase_cost:
            self.cost_price = self.purchase_cost / self.unit_multiplier

        super().save(*args, **kwargs)

    # -----------------------------
    # HELPERS
    # -----------------------------
    def is_stock_item(self):
        """
        Only consumable + resale affect stock
        """
        return self.usage_type in ["CONSUMABLE", "RESALE"]
    def is_operational_stock_item(self):
        """
        INTERNAL products are hotel operating supplies
        consumed by departments rather than sold through POS.
        """
        return self.usage_type == "INTERNAL"
    def to_base_unit(self, quantity):
        """
        Convert purchase unit → base unit.
        Refuse invalid legacy/configuration values rather than silently
        creating stock and FIFO quantities that disagree.
        """
        if self.unit_multiplier is None or self.unit_multiplier < 1:
            raise ValidationError(
                f"{self.name} has an invalid purchase-unit conversion. "
                "Configure at least 1 base unit per purchase unit."
            )
        return quantity * self.unit_multiplier


    def from_base_unit(self, quantity):
        """
        Convert base unit → purchase unit
        """
        if self.unit_multiplier == 0:
            return quantity
        return quantity / self.unit_multiplier

    def to_operational_unit(self, base_quantity):
        """Convert a stored base-unit quantity to the configured staff unit."""
        if not self.operational_unit_name or not self.operational_units_per_base_unit:
            return base_quantity
        return base_quantity * self.operational_units_per_base_unit

    def from_operational_unit(self, operational_quantity):
        """Convert a staff-entered operational quantity to stored base units."""
        if not self.operational_unit_name or not self.operational_units_per_base_unit:
            return operational_quantity
        return operational_quantity / self.operational_units_per_base_unit

    def is_sellable(self):
        return self.usage_type == "RESALE"

    def is_asset(self):
        return self.usage_type == "ASSET"

    def __str__(self):
        return self.name
    
  

class Stock(models.Model):

    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT
    )

    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT
    )

    quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        default=0
    )

    reorder_level = models.PositiveIntegerField(default=5)

    class Meta:
        unique_together = ("product", "department")

    # -----------------------------
    # LOGIC
    # -----------------------------
    def is_low(self):
        return self.quantity <= self.reorder_level

    def can_consume(self, qty):
        return self.quantity >= qty

    def __str__(self):
        return f"{self.product} - {self.department}"

# =========================
# PURCHASE ORDERS
# =========================

class StockCostLayer(models.Model):
    """
    Cost layer for inventory held by a specific department.

    Quantity is always expressed in the product's BASE UNIT.
    Layers are consumed FIFO so inventory consumption uses the
    actual historical acquisition cost.
    """

    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="cost_layers",
    )

    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="stock_cost_layers",
    )

    purchase_item = models.ForeignKey(
        "PurchaseItem",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="cost_layers",
    )

    # Stable origin identifier for traceability across production, transfers,
    # refunds, and other inventory workflows. Examples: PROD-42, PO-18.
    source_reference = models.CharField(
        max_length=100,
        blank=True,
        default="",
        db_index=True,
        help_text="Originating workflow reference for this FIFO cost layer.",
    )

    quantity_received = models.DecimalField(
        max_digits=12,
        decimal_places=3,
    )

    quantity_remaining = models.DecimalField(
        max_digits=12,
        decimal_places=3,
    )

    unit_cost = models.DecimalField(
        max_digits=12,
        decimal_places=4,
        help_text="Cost per product base unit.",
    )

    is_opening_balance = models.BooleanField(
        default=False,
        help_text="True when this layer represents stock that existed before cost-layer tracking.",
    )

    received_at = models.DateTimeField(
        default=timezone.now,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        ordering = ["received_at", "id"]
        indexes = [
            models.Index(
                fields=[
                    "product",
                    "department",
                    "quantity_remaining",
                    "received_at",
                ]
            ),
        ]

    def __str__(self):
        return (
            f"{self.product} - "
            f"{self.department} - "
            f"{self.quantity_remaining} @ {self.unit_cost}"
        )

class PurchaseOrder(models.Model):

    STATUS_CHOICES = (
        ("DRAFT", "Draft"),
        ("SUBMITTED", "Submitted"),
        ("APPROVED", "Approved"),
        ("PARTIALLY_RECEIVED", "Partially Received"),
        ("RECEIVED", "Received"),
        ("REJECTED", "Rejected"),
    )

    PAYMENT_STATUS_CHOICES = (
        ("UNPAID", "Unpaid"),
        ("PARTIAL", "Partially Paid"),
        ("PAID", "Paid"),
    )

    supplier = models.ForeignKey(
        Supplier,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )

    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="DRAFT",
    )

    payment_status = models.CharField(
        max_length=20,
        choices=PAYMENT_STATUS_CHOICES,
        default="UNPAID",
    )

    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
    )

    approved_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_pos",
    )

    paid_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="paid_pos",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    approved_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    paid_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    received_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    payment_reference = models.CharField(
        max_length=100,
        blank=True,
    )

    @transaction.atomic
    def receive(self, user, quantities, notes="", asset_details=None, security_delivery_visit=None):
        """Record one partial or complete physical delivery against this PO."""
        from maintenance.models import MaintenanceAsset, MaintenanceLocation
        from rooms.models import Room
        from accounting.services.postings.purchase import post_inventory_receipt

        asset_details = asset_details or {}

        po = PurchaseOrder.objects.select_for_update().get(pk=self.pk)
        if po.status not in ("APPROVED", "PARTIALLY_RECEIVED"):
            raise ValidationError("Only approved or partially received purchase orders can be received.")

        items = list(
            po.items.select_for_update().select_related("product").order_by("id")
        )
        if not items:
            raise ValidationError("This purchase order has no items to receive.")

        # Finished foods and snacks are Kitchen production outputs, not
        # purchased Store inventory. Enforce this at receipt time too, so
        # legacy or forged Store PO lines cannot create Store stock.
        if po.department.department_type == "STORE":
            prepared_food_names = [
                item.product.name
                for item in items
                if item.product.product_type in ("FOOD", "SNACK")
            ]
            if prepared_food_names:
                raise ValidationError(
                    "Prepared foods and snacks are produced by the Kitchen and "
                    "cannot be received into Store: "
                    + ", ".join(prepared_food_names)
                )

        # Registered linen is acquired only through a Hotel Store PO.
        # Reject any attempt to receive it directly into another department.
        from linen.models import LinenItem, LinenTransaction
        linen_items_by_product = {
            row.product_id: row
            for row in LinenItem.objects.filter(
                product_id__in=[item.product_id for item in items],
            )
        }
        unregistered_linen_products = [
            item.product.name
            for item in items
            if item.product.product_type == "HOUSEKEEPING"
            and item.product.usage_type == "ASSET"
            and item.product_id not in linen_items_by_product
        ]
        if unregistered_linen_products:
            raise ValidationError(
                "Register these linen products in the Linen catalogue before PO receipt: "
                + ", ".join(unregistered_linen_products)
            )

        if linen_items_by_product:
            if po.department.department_type != "STORE":
                raise ValidationError(
                    "New linen can only be received against a Hotel Store purchase order."
                )
            for item in items:
                if item.product_id in linen_items_by_product and item.product.hotel_id != po.department.hotel_id:
                    raise ValidationError(
                        "Linen purchase products and the Store department must belong to the same hotel."
                    )

        normalized = {}
        for item in items:
            raw_quantity = quantities.get(str(item.pk), quantities.get(item.pk, 0))
            try:
                quantity = int(raw_quantity or 0)
            except (TypeError, ValueError):
                raise ValidationError(f"Enter a whole-number quantity for {item.product.name}.")
            if quantity < 0:
                raise ValidationError(f"Received quantity for {item.product.name} cannot be negative.")
            if quantity > item.outstanding_quantity:
                raise ValidationError(
                    f"Received quantity for {item.product.name} exceeds the outstanding "
                    f"quantity of {item.outstanding_quantity}."
                )
            normalized[item.pk] = quantity

        if not any(normalized.values()):
            raise ValidationError("Enter at least one quantity received.")

        # If Security has registered this PO at the gate, reconcile Store's
        # receipt against one inspected and departed visit.
        from security.delivery_models import SecurityDeliveryVisit
        if SecurityDeliveryVisit.objects.filter(purchase_order=po).exists() and security_delivery_visit is None:
            raise ValidationError("Select the completed Security gate visit for this delivery.")
        visit = None
        if security_delivery_visit is not None:
            visit = SecurityDeliveryVisit.objects.select_for_update().get(
                pk=getattr(security_delivery_visit, "pk", security_delivery_visit),
                purchase_order=po, hotel=po.department.hotel,
            )
            if visit.status != SecurityDeliveryVisit.DEPARTED or not visit.gate_checked_at:
                raise ValidationError("Security must inspect the delivery and record gate departure before Store receives it.")
            if visit.purchase_receipt_id:
                raise ValidationError("This Security delivery has already been reconciled.")
            observed = visit.gate_checked_quantities or {}
            for item in items:
                gate_quantity = int(observed.get(str(item.pk), 0))
                if normalized[item.pk] != gate_quantity:
                    raise ValidationError(
                        f"{item.product.name}: Store entered {normalized[item.pk]}, "
                        f"but Security recorded {gate_quantity} at the gate."
                    )

        receipt = PurchaseReceipt.objects.create(
            purchase_order=po,
            received_by=user,
            notes=(notes or "").strip(),
        )
        if visit:
            visit.purchase_receipt = receipt
            visit.save(update_fields=["purchase_receipt"])
        receipt_reference = f"PO-{po.pk}-REC-{receipt.pk}"

        # A maintenance direct-purchase PO is expensed against its work order.
        # It must never increase department stock or create FIFO cost layers.
        from maintenance.models import MaintenanceDirectPurchaseRequest, MaintenanceMaterial
        direct_request = MaintenanceDirectPurchaseRequest.objects.select_related(
            "ticket", "product"
        ).filter(purchase_order_id=po.pk).first()

        for item in items:
            quantity = normalized[item.pk]
            if quantity <= 0:
                continue

            receipt_line = PurchaseReceiptItem.objects.create(
                receipt=receipt,
                purchase_item=item,
                quantity=quantity,
                unit_cost=item.unit_cost,
            )

            product = item.product
            if direct_request:
                if product.pk != direct_request.product_id or product.product_type == "EQUIPMENT" or product.usage_type != "INTERNAL":
                    raise ValidationError("Direct maintenance purchase orders may contain only the requested internal consumable.")
                if not po.supplier_id or po.supplier.hotel_id != po.department.hotel_id:
                    raise ValidationError("Select a supplier belonging to this hotel before receiving a direct purchase.")
                multiplier = Decimal(product.unit_multiplier or 1)
                if multiplier <= 0 or item.unit_cost <= 0:
                    raise ValidationError(f"{product.name} must have a positive unit cost and valid unit conversion.")
                base_quantity = Decimal(quantity) * multiplier
                material = MaintenanceMaterial.objects.create(
                    ticket=direct_request.ticket,
                    product=product,
                    source="DIRECT",
                    quantity=Decimal("0.00"),
                    received_quantity=base_quantity,
                    unit_cost=Decimal(item.unit_cost) / multiplier,
                    supplier=po.supplier,
                    description=f"Direct purchase receipt {receipt_reference}",
                    created_by=user,
                )
                from accounting.services.postings.maintenance import post_maintenance_direct_material_receipt
                post_maintenance_direct_material_receipt(material, user=user)
                continue

            if product.product_type == "EQUIPMENT":
                if product.usage_type != "ASSET" or product.unit_multiplier != 1:
                    raise ValidationError(
                        f"{product.name} must be configured as an ASSET with unit multiplier 1."
                    )
                if item.unit_cost <= 0:
                    raise ValidationError(
                        f"Equipment {product.name} must have a positive unit cost."
                    )
                unit_details = asset_details.get(str(item.pk), [])
                if len(unit_details) != quantity:
                    raise ValidationError(
                        f"Enter equipment details for all {quantity} unit(s) of {product.name}."
                    )

                for unit_number, details in enumerate(unit_details, start=1):
                    details = details or {}
                    serial_number = (details.get("serial_number") or "").strip()
                    manufacturer = (details.get("manufacturer") or "").strip()
                    model_number = (details.get("model_number") or "").strip()
                    warranty_raw = (details.get("warranty_expiry") or "").strip()
                    condition = (details.get("condition") or "NEW").strip().upper()
                    room_id = (details.get("room") or "").strip()
                    location_id = (details.get("location") or "").strip()

                    if room_id and location_id:
                        raise ValidationError(
                            f"Equipment unit {unit_number} of {product.name}: choose a room or a location, not both."
                        )
                    try:
                        warranty_expiry = date.fromisoformat(warranty_raw) if warranty_raw else None
                    except ValueError:
                        raise ValidationError(
                            f"Equipment unit {unit_number} of {product.name} has an invalid warranty expiry date."
                        )

                    room = None
                    location = None
                    if room_id:
                        room = Room.objects.filter(pk=room_id, hotel=po.department.hotel).first()
                        if room is None:
                            raise ValidationError(
                                f"Equipment unit {unit_number} of {product.name} has an invalid room."
                            )
                    if location_id:
                        location = MaintenanceLocation.objects.filter(
                            pk=location_id, hotel=po.department.hotel, is_active=True, status="ACTIVE"
                        ).first()
                        if location is None:
                            raise ValidationError(
                                f"Equipment unit {unit_number} of {product.name} has an invalid location."
                            )

                    asset = MaintenanceAsset(
                        hotel=po.department.hotel,
                        product=product,
                        purchase_item=item,
                        name=f"{product.name} {unit_number}" if quantity > 1 else product.name,
                        asset_type=product.name,
                        serial_number=serial_number,
                        manufacturer=manufacturer,
                        model_number=model_number,
                        purchase_date=timezone.localdate(),
                        purchase_cost=item.unit_cost,
                        warranty_expiry=warranty_expiry,
                        condition=condition,
                        room=room,
                        location=location,
                    )
                    asset.full_clean()
                    asset.save()
                continue

            stock_in(
                product=product,
                department=po.department,
                quantity=quantity,
                user=user,
                reference=receipt_reference,
            )

            base_quantity = Decimal(quantity) * Decimal(product.unit_multiplier or 1)
            if base_quantity <= 0:
                raise ValidationError(f"Invalid base quantity for {product.name}.")

            unit_cost = Decimal(item.unit_cost) / Decimal(product.unit_multiplier or 1)
            StockCostLayer.objects.create(
                product=product,
                department=po.department,
                purchase_item=item,
                source_reference=receipt_reference,
                quantity_received=base_quantity,
                quantity_remaining=base_quantity,
                unit_cost=unit_cost,
                is_opening_balance=False,
            )

            linen_item = linen_items_by_product.get(product.pk)
            if linen_item:
                if base_quantity != base_quantity.to_integral_value():
                    raise ValidationError(
                        f"{product.name} must be received in whole linen units."
                    )
                LinenTransaction.objects.create(
                    linen_item=linen_item,
                    quantity=int(base_quantity),
                    condition="CLEAN",
                    event_type="RECEIVED",
                    to_location="STORE",
                    performed_by=user,
                    reference=receipt_reference,
                    note=(
                        f"Received through Hotel Store PO #{po.pk}, "
                        f"receipt #{receipt.pk}."
                    ),
                )

        all_received = all(
            item.received_quantity >= item.purchase_quantity
            for item in items
        )
        po.status = "RECEIVED" if all_received else "PARTIALLY_RECEIVED"
        if all_received:
            po.received_at = timezone.now()
        po.save(update_fields=["status", "received_at"])

        if direct_request:
            direct_request.status = "FULFILLED" if all_received else "PARTIALLY_RECEIVED"
            direct_request.save(update_fields=["status"])
        else:
            post_inventory_receipt(receipt)
        self.status = po.status
        self.received_at = po.received_at
        return receipt


class PurchaseReceipt(models.Model):
    """A dated, auditable delivery against an approved purchase order."""

    purchase_order = models.ForeignKey(
        PurchaseOrder,
        on_delete=models.PROTECT,
        related_name="receipts",
    )
    received_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="purchase_receipts",
    )
    received_at = models.DateTimeField(default=timezone.now)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["received_at", "id"]

    def __str__(self):
        return f"Receipt #{self.pk} · PO #{self.purchase_order_id}"


class PurchaseReceiptItem(models.Model):
    """Immutable quantity and unit-cost snapshot for one PO line delivery."""

    receipt = models.ForeignKey(
        PurchaseReceipt,
        on_delete=models.PROTECT,
        related_name="items",
    )
    purchase_item = models.ForeignKey(
        "PurchaseItem",
        on_delete=models.PROTECT,
        related_name="receipt_lines",
    )
    quantity = models.PositiveIntegerField()
    unit_cost = models.DecimalField(max_digits=10, decimal_places=2)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["receipt", "purchase_item"],
                name="unique_purchase_item_per_receipt",
            ),
        ]

    @property
    def total_cost(self):
        return Decimal(self.quantity) * self.unit_cost

    def __str__(self):
        return f"{self.purchase_item.product} · {self.quantity}"


class PurchaseItem(models.Model):
    purchase_order = models.ForeignKey(
        PurchaseOrder, related_name="items", on_delete=models.CASCADE
    )
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    purchase_quantity = models.PositiveIntegerField()
    unit_cost = models.DecimalField(max_digits=10, decimal_places=2)

    @property
    def total_cost(self):
        return self.purchase_quantity * self.unit_cost

    @property
    def base_quantity(self):
        return self.purchase_quantity * self.product.unit_multiplier

    @property
    def received_quantity(self):
        total = self.receipt_lines.aggregate(total=models.Sum("quantity"))["total"]
        return total or 0

    @property
    def outstanding_quantity(self):
        return max(self.purchase_quantity - self.received_quantity, 0)

    @property
    def is_fully_received(self):
        return self.outstanding_quantity == 0


# =========================
# STOCK MOVEMENTS
# =========================

class StockMovement(models.Model):
    MOVEMENT_TYPE = (
        ("IN", "Stock In"),
        ("OUT", "Stock Out"),
        ("TRANSFER", "Transfer"),
    )

    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    from_department = models.ForeignKey(
        Department, related_name="stock_out",
        on_delete=models.SET_NULL, null=True, blank=True
    )
    to_department = models.ForeignKey(
        Department, related_name="stock_in",
        on_delete=models.SET_NULL, null=True, blank=True
    )

    quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3,
    )
    movement_type = models.CharField(max_length=10, choices=MOVEMENT_TYPE)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    reference = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.movement_type} - {self.product}"

class StockMovementCostAllocation(models.Model):
    """
    Records the FIFO cost allocation behind a stock movement.

    One StockMovement may consume multiple FIFO cost layers.
    Quantity is always expressed in the product's BASE UNIT.
    """

    movement = models.ForeignKey(
        StockMovement,
        on_delete=models.CASCADE,
        related_name="cost_allocations",
    )

    cost_layer = models.ForeignKey(
        StockCostLayer,
        on_delete=models.PROTECT,
        related_name="movement_allocations",
    )

    quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3,
    )

    unit_cost = models.DecimalField(
        max_digits=12,
        decimal_places=4,
    )

    total_cost = models.DecimalField(
        max_digits=14,
        decimal_places=2,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return (
            f"{self.movement} - "
            f"{self.quantity} @ {self.unit_cost}"
        )

# =========================
# TRANSFERS & STOCK OUT
# =========================

@transaction.atomic
def transfer_stock(
    product,
    from_department,
    to_department,
    quantity,
    user,
    reference="",
):
    """
    Transfer stock between departments.

    Quantity is always expressed in the product's BASE UNIT.

    Physical stock and historical FIFO cost layers are moved
    atomically.
    """

    from inventory.workflows.cost_layers import transfer_cost_layers

    if quantity <= 0:
        raise ValidationError(
            "Quantity must be greater than zero."
        )

    if from_department == to_department:
        raise ValidationError(
            "Source and destination cannot be the same."
        )

    if from_department.hotel_id != to_department.hotel_id:
        raise ValidationError(
            "Cross-hotel transfers are not allowed."
        )

    from_stock = (
        Stock.objects
        .select_for_update()
        .filter(
            product=product,
            department=from_department,
        )
        .first()
    )

    if not from_stock:
        raise ValidationError(
            f"No stock record exists for {product.name} "
            f"in {from_department.name}."
        )

    if from_stock.quantity < quantity:
        raise ValidationError(
            f"Insufficient stock for {product.name}."
        )

    to_stock, _ = (
        Stock.objects
        .select_for_update()
        .get_or_create(
            product=product,
            department=to_department,
            defaults={"quantity": 0},
        )
    )

    # --------------------------------------------------
    # Move historical FIFO cost FIRST.
    #
    # If this fails, the entire transaction rolls back
    # and physical stock remains untouched.
    # --------------------------------------------------

    allocations = transfer_cost_layers(
        product=product,
        from_department=from_department,
        to_department=to_department,
        quantity=quantity,
    )

    # --------------------------------------------------
    # Move physical stock
    # --------------------------------------------------

    from_stock.quantity -= quantity
    to_stock.quantity += quantity

    from_stock.save(
        update_fields=["quantity"]
    )

    to_stock.save(
        update_fields=["quantity"]
    )

    # --------------------------------------------------
    # Record physical movement
    # --------------------------------------------------

    StockMovement.objects.create(
        product=product,
        from_department=from_department,
        to_department=to_department,
        quantity=quantity,
        movement_type="TRANSFER",
        created_by=user,
        reference=reference,
    )

    return allocations


class StockTransfer(models.Model):
    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT
    )

    from_department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="transfer_out"
    )

    to_department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="transfer_in"
    )

    quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3,
    )

    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    note = models.TextField(
        blank=True
    )

    ingredient_request_item = models.ForeignKey(
        "kitchen.IngredientRestockItem",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="transfers"
    )

    stock_request = models.ForeignKey(
        "LowStockRequest",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="transfers",
    )

    prepared_unit = models.BooleanField(
        default=False,
        help_text="Transfer prepared portions using the prepared-stock ledger.",
    )

    @transaction.atomic
    def execute(self):
        transfer = (
            self.__class__.objects
            .select_for_update()
            .select_related("product", "from_department", "to_department")
            .get(pk=self.pk)
        )

        if transfer.quantity <= 0:
            raise ValidationError("Transfer quantity must be greater than zero.")

        if transfer.product.hotel_id != transfer.from_department.hotel_id:
            raise ValidationError("The product must belong to the source department's hotel.")

        if transfer.product.hotel_id != transfer.to_department.hotel_id:
            raise ValidationError("The product must belong to the destination department's hotel.")

        if StockMovement.objects.filter(
            reference=f"TRANSFER-{transfer.id}",
            movement_type="TRANSFER",
        ).exists():
            raise ValidationError("This stock transfer has already been executed.")

        if transfer.prepared_unit:
            from kitchen.models import (
                PreparedIngredientStock, PreparedIngredientCostLayer,
                PreparedIngredientMovement,
            )
            if not transfer.stock_request_id or not transfer.stock_request.prepared_unit:
                raise ValidationError("Prepared transfers must fulfill a prepared-unit stock request.")
            request_obj = transfer.stock_request
            if (
                request_obj.product_id != transfer.product_id
                or request_obj.department_id != transfer.to_department_id
                or request_obj.fulfillment_type != "STORE"
                or request_obj.status not in ("PENDING", "APPROVED", "PARTIALLY_FULFILLED")
            ):
                raise ValidationError("Prepared transfer does not match an open Housekeeping stock request.")
            if transfer.from_department.department_type != "STORE" or transfer.to_department.department_type != "HOUSEKEEPING":
                raise ValidationError("Prepared supply transfers are only supported from Store to Housekeeping.")
            if transfer.product.product_type != "HOUSEKEEPING" or not transfer.product.requires_preparation:
                raise ValidationError("Only Housekeeping products configured for preparation can use prepared transfers.")
            if not transfer.product.departments.filter(pk=transfer.from_department_id).exists() or not transfer.product.departments.filter(pk=transfer.to_department_id).exists():
                raise ValidationError("The prepared supply must be assigned to both Store and Housekeeping.")
            previously_issued = sum(
                (row.quantity for row in StockTransfer.objects.filter(
                    stock_request=request_obj, prepared_unit=True
                ).exclude(pk=transfer.pk)
                if PreparedIngredientMovement.objects.filter(reference=f"TRANSFER-{row.pk}").exists()),
                Decimal("0.000"),
            )
            if previously_issued + transfer.quantity > Decimal(request_obj.requested_quantity):
                raise ValidationError("Prepared transfer quantity exceeds the remaining requested portions.")
            if PreparedIngredientMovement.objects.filter(reference=f"TRANSFER-{transfer.id}").exists():
                raise ValidationError("This prepared stock transfer has already been executed.")
            source = PreparedIngredientStock.objects.select_for_update().filter(
                product=transfer.product, department=transfer.from_department
            ).first()
            available = source.quantity if source else Decimal("0.000")
            if available < transfer.quantity:
                raise ValidationError(
                    f"Insufficient prepared stock. Available: {available} {transfer.product.portion_unit}."
                )
            layers = list(PreparedIngredientCostLayer.objects.select_for_update().filter(
                product=transfer.product, department=transfer.from_department, quantity_remaining__gt=0
            ).order_by("received_at", "id"))
            remaining = transfer.quantity
            allocations = []
            for layer in layers:
                if remaining <= 0:
                    break
                amount = min(layer.quantity_remaining, remaining)
                layer.quantity_remaining -= amount
                layer.save(update_fields=["quantity_remaining"])
                allocations.append((layer, amount))
                remaining -= amount
            if remaining > 0:
                raise ValidationError("Prepared FIFO layers do not cover the available prepared balance.")
            source.quantity -= transfer.quantity
            source.save(update_fields=["quantity", "updated_at"])
            destination, _ = PreparedIngredientStock.objects.select_for_update().get_or_create(
                product=transfer.product, department=transfer.to_department,
                defaults={"quantity": Decimal("0.000"), "legacy_quantity": Decimal("0.000")},
            )
            destination.quantity += transfer.quantity
            destination.save(update_fields=["quantity", "updated_at"])
            for layer, amount in allocations:
                PreparedIngredientCostLayer.objects.create(
                    product=transfer.product, department=transfer.to_department,
                    preparation_batch=layer.preparation_batch, opening_batch=layer.opening_batch,
                    quantity_received=amount, quantity_remaining=amount,
                    unit_cost=layer.unit_cost,
                )
            PreparedIngredientMovement.objects.create(
                product=transfer.product, department=transfer.from_department,
                movement_type="OUT", quantity=transfer.quantity,
                reference=f"TRANSFER-{transfer.id}", created_by=transfer.created_by,
            )
            PreparedIngredientMovement.objects.create(
                product=transfer.product, department=transfer.to_department,
                movement_type="IN", quantity=transfer.quantity,
                reference=f"TRANSFER-{transfer.id}", created_by=transfer.created_by,
            )
            if transfer.stock_request_id:
                transfer.stock_request.update_fulfillment_status()
            return transfer

        request_item = None
        if transfer.ingredient_request_item_id:
            request_item = (
                transfer.ingredient_request_item.__class__.objects
                .select_for_update()
                .select_related("request", "ingredient")
                .get(pk=transfer.ingredient_request_item_id)
            )
            request_obj = request_item.request

            if request_item.source != "STORE":
                raise ValidationError("Only store-sourced request items can be fulfilled by a stock transfer.")

            if request_item.ingredient_id != transfer.product_id:
                raise ValidationError("Transfer product must match the requested ingredient.")

            if request_obj.status not in ("APPROVED", "PARTIALLY_ISSUED"):
                raise ValidationError("Only approved ingredient requests can receive store transfers.")

            if transfer.to_department.department_type != "KITCHEN":
                raise ValidationError("Ingredient request transfers must be sent to a kitchen department.")

            if transfer.to_department.hotel_id != request_obj.requested_by.department.hotel_id:
                raise ValidationError("The transfer destination must belong to the requester's hotel.")

            issued_quantity = Decimal("0")
            for previous in request_item.transfers.exclude(pk=transfer.pk):
                if StockMovement.objects.filter(
                    reference=f"TRANSFER-{previous.pk}",
                    movement_type="TRANSFER",
                ).exists():
                    issued_quantity += previous.quantity

            remaining_quantity = request_item.quantity - issued_quantity
            if transfer.quantity > remaining_quantity:
                raise ValidationError(
                    f"Transfer quantity exceeds the remaining requested quantity "
                    f"({remaining_quantity})."
                )

        from linen.models import LinenItem, LinenTransaction

        linen_item = LinenItem.objects.filter(
            product_id=transfer.product_id,
        ).first()
        if linen_item:
            if (
                transfer.from_department.department_type != "STORE"
                or transfer.to_department.department_type != "LAUNDRY"
            ):
                raise ValidationError(
                    "Registered linen stock transfers must move from the Hotel Store to Laundry. "
                    "Use the Linen workflows for Housekeeping issues and returns."
                )
            if transfer.quantity != transfer.quantity.to_integral_value():
                raise ValidationError("Linen transfers must use whole-piece quantities.")

        transfer_stock(
            product=transfer.product,
            from_department=transfer.from_department,
            to_department=transfer.to_department,
            quantity=transfer.quantity,
            user=transfer.created_by,
            reference=f"TRANSFER-{transfer.id}",
        )

        # Store -> Laundry is a movement between linen locations, not a
        # second receipt. Record both sides in one ledger transaction.
        if linen_item:
            LinenTransaction.objects.create(
                linen_item=linen_item,
                quantity=int(transfer.quantity),
                condition="CLEAN",
                event_type="ISSUED",
                from_location="STORE",
                to_location="LAUNDRY",
                performed_by=transfer.created_by,
                reference=f"TRANSFER-{transfer.id}",
                note=transfer.note or (
                    f"Store transfer #{transfer.id} issued to Laundry."
                ),
            )

        if request_item:
            request_item.request.update_issue_status()

    def clean(self):
            if self.from_department.hotel_id != self.to_department.hotel_id:
                raise ValidationError("Cross-hotel transfers are not allowed.")


@transaction.atomic
def stock_out(
    product,
    department,
    quantity,
    user,
    reason="",
    reference="",
    allow_negative=False,
    allow_uncosted_shortage=False,
    respect_reservations=True,
):
    """
    Remove stock from a department.

    Quantity is always expressed in the product's BASE UNIT.

    Physical stock and FIFO cost layers are consumed atomically.
    Each FIFO allocation is recorded against the resulting
    StockMovement for audit purposes.

    Returns:
        {
            "movement": StockMovement,
            "allocations": [...],
            "total_cost": Decimal(...),
        }
    """

    from inventory.workflows.cost_layers import consume_cost_layers

    if quantity <= 0:
        raise ValidationError(
            "Quantity must be greater than zero."
        )

    stock = (
        Stock.objects
        .select_for_update()
        .filter(
            product=product,
            department=department,
        )
        .first()
    )

    if not stock and not allow_negative:
        raise ValidationError(
            f"No stock record exists for {product.name} "
            f"in {department.name}."
        )

    if not stock:
        stock = Stock.objects.create(
            product=product, department=department, quantity=Decimal("0")
        )

    if stock.quantity < quantity and not allow_negative:
        raise ValidationError(f"Insufficient stock for {product.name}.")

    # Kitchen raw ingredients held for fresh POS tickets are unavailable to
    # other stock-outs until the ticket consumes or releases its reservation.
    if (
        respect_reservations
        and product.product_type == "RAW"
        and department.department_type == "KITCHEN"
    ):
        from django.db.models import Sum
        from kitchen.models import RecipeIngredientReservation

        reserved_quantity = RecipeIngredientReservation.objects.filter(
            ingredient=product,
            department=department,
            status="RESERVED",
        ).aggregate(total=Sum("quantity_reserved"))["total"] or Decimal("0.000")
        unreserved_quantity = stock.quantity - reserved_quantity
        if unreserved_quantity < quantity and not allow_negative:
            raise ValidationError(
                f"Insufficient unreserved stock for {product.name}; some quantity is held for active Kitchen tickets."
            )

    # --------------------------------------------------
    # Determine and consume FIFO cost layers.
    # --------------------------------------------------

    cost_result = consume_cost_layers(
        product=product,
        department=department,
        quantity=quantity,
        allow_uncosted_shortage=allow_uncosted_shortage,
    )

    # --------------------------------------------------
    # Deduct physical stock.
    # --------------------------------------------------

    stock.quantity -= quantity

    stock.save(
        update_fields=["quantity"]
    )

    # --------------------------------------------------
    # Create the physical movement.
    # --------------------------------------------------

    movement = StockMovement.objects.create(
        product=product,
        from_department=department,
        quantity=quantity,
        movement_type="OUT",
        created_by=user,
        reference=reference or reason,
    )

    # --------------------------------------------------
    # Record exactly which FIFO layers supplied this
    # movement.
    # --------------------------------------------------


    for allocation in cost_result["allocations"]:
        StockMovementCostAllocation.objects.create(
            movement=movement,
            cost_layer=allocation["layer"],
            quantity=allocation["quantity"],
            unit_cost=allocation["unit_cost"],
            total_cost=allocation["total_cost"],
        )

    return {
        "movement": movement,
        "allocations": cost_result["allocations"],
        "total_cost": cost_result["total_cost"],
        "uncosted_quantity": cost_result.get("uncosted_quantity", Decimal("0")),
    }

@transaction.atomic
def stock_in(
    product,
    department,
    quantity,
    user,
    reason="",
    reference="",
):

    if quantity <= 0:
        raise ValidationError(
            "Quantity must be greater than zero."
        )

    stock, _ = Stock.objects.select_for_update().get_or_create(
        product=product,
        department=department,
        defaults={"quantity": 0},
    )

    base_qty = product.to_base_unit(
        quantity,
    )

    stock.quantity += base_qty

    stock.save(
        update_fields=[
            "quantity",
        ]
    )

    print(
        "DEBUG STOCK IN:",
        "quantity=", quantity,
        "base_qty=", base_qty,
        "multiplier=", product.unit_multiplier,
    )

    StockMovement.objects.create(
        product=product,
        to_department=department,
        quantity=base_qty,
        movement_type="IN",
        created_by=user,
        reference=reference or reason,
    )

class StockOut(models.Model):
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    department = models.ForeignKey(Department, on_delete=models.PROTECT)
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    reason = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def execute(self):
        stock_out(
            product=self.product,
            department=self.department,
            quantity=self.quantity,
            user=self.created_by,
            reason=self.reason,
            reference=f"OUT-{self.id}"
        )


# =========================
# LOW STOCK REQUESTS
# =========================

class LowStockRequest(models.Model):

    FULFILLMENT_CHOICES = (
        ("STORE", "From Store"),
        ("PURCHASE", "Purchase"),
    )

    STATUS_CHOICES = (
        ("PENDING", "Pending"),
        ("APPROVED", "Approved"),
        ("PARTIALLY_FULFILLED", "Partially Fulfilled"),
        ("FULFILLED", "Fulfilled"),
        ("REJECTED", "Rejected"),
    )

    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT
    )

    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT
    )

    requested_quantity = models.PositiveIntegerField()

    requested_in_purchase_units = models.BooleanField(
        default=False,
        help_text="True when a PURCHASE request quantity is expressed in the product's purchase unit. Existing requests retain base-unit semantics.",
    )

    fulfillment_type = models.CharField(
        max_length=10,
        choices=FULFILLMENT_CHOICES,
        default="STORE",
    )

    requested_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        related_name="stock_requests"
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="PENDING"
    )

    # Kept for compatibility with the existing
    # PO / manager workflow.
    manager_note = models.TextField(
        blank=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    # Kept for the existing PO workflow.
    reviewed_at = models.DateTimeField(
        null=True,
        blank=True
    )

    reviewed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reviewed_stock_requests"
    )

    # Existing PO capability remains intact.
    prepared_unit = models.BooleanField(
        default=False,
        help_text="Request and fulfill this item in its prepared portion unit rather than its bulk base unit.",
    )

    purchase_order = models.ForeignKey(
        PurchaseOrder,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="source_requests",
    )

    def update_fulfillment_status(self):
        """
        Update Store fulfillment status based on the quantity
        transferred against this request.

        Only STORE requests use StockTransfer-based fulfillment.
        PURCHASE requests continue through the existing PO workflow.
        """

        if self.fulfillment_type != "STORE":
            return

        total_issued = sum(
            Decimal(t.quantity)
            for t in StockTransfer.objects.filter(
                stock_request=self
            )
        )

        requested = Decimal(
            self.requested_quantity
        )

        if total_issued <= 0:
            new_status = "PENDING"

        elif total_issued < requested:
            new_status = "PARTIALLY_FULFILLED"

        else:
            new_status = "FULFILLED"

        if self.status != new_status:
            self.status = new_status
            self.save(
                update_fields=["status"]
            )

    def mark_fulfilled(self):
        self.status = "FULFILLED"

        self.save(
            update_fields=["status"]
        )

    def __str__(self):
        return (
            f"{self.product} "
            f"({self.requested_quantity}) "
            f"- {self.status}"
        )
class StockAdjustment(models.Model):

    ADJUSTMENT_TYPE = (
        ("LOSS", "Loss / Spoilage"),
        ("DAMAGE", "Damage"),
        ("COUNT", "Stock Count Correction"),
    )

    product = models.ForeignKey("Product", on_delete=models.CASCADE)
    department = models.ForeignKey("Department", on_delete=models.CASCADE)

    quantity = models.DecimalField(max_digits=12, decimal_places=3)

    adjustment_type = models.CharField(max_length=10, choices=ADJUSTMENT_TYPE)

    reason = models.TextField(blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True
    )

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.product.name} - {self.quantity} ({self.adjustment_type})"


class StockCorrection(models.Model):
    """Immutable audit record for a Director/Admin physical stock correction."""

    reference = models.CharField(max_length=100, unique=True)
    product = models.ForeignKey(
        Product, on_delete=models.PROTECT, related_name="stock_corrections"
    )
    department = models.ForeignKey(
        Department, on_delete=models.PROTECT, related_name="stock_corrections"
    )
    system_quantity = models.DecimalField(max_digits=12, decimal_places=3)
    counted_quantity = models.DecimalField(max_digits=12, decimal_places=3)
    variance_quantity = models.DecimalField(max_digits=12, decimal_places=3)
    unit_cost = models.DecimalField(max_digits=12, decimal_places=4)
    variance_value = models.DecimalField(max_digits=14, decimal_places=2)
    reason = models.TextField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="stock_corrections_created",
    )
    movement = models.OneToOneField(
        StockMovement, on_delete=models.PROTECT, related_name="stock_correction"
    )
    journal_entry = models.OneToOneField(
        "accounting.JournalEntry", on_delete=models.PROTECT,
        related_name="stock_correction",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    reversed_at = models.DateTimeField(null=True, blank=True)
    reversed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True,
        related_name="stock_corrections_reversed",
    )
    reversal_reason = models.TextField(blank=True)
    reversal_movement = models.OneToOneField(
        StockMovement, on_delete=models.PROTECT, null=True, blank=True,
        related_name="reversed_stock_correction",
    )
    reversal_journal_entry = models.OneToOneField(
        "accounting.JournalEntry", on_delete=models.PROTECT, null=True, blank=True,
        related_name="stock_correction_reversal",
    )

    class Meta:
        ordering = ["-created_at", "-id"]

    @property
    def is_reversed(self):
        return self.reversed_at is not None

    def __str__(self):
        return f"{self.reference} · {self.product.name} · {self.variance_quantity}"
