from django import forms
from inventory.models import PurchaseItem, PurchaseOrder, Supplier
from .delivery_models import SecurityDeliveryVisit


class SupplierFilteredPurchaseOrderSelect(forms.Select):
    def __init__(self, *args, supplier_by_po=None, **kwargs):
        self.supplier_by_po = supplier_by_po or {}
        selected_supplier = kwargs.pop("selected_supplier", None)
        super().__init__(*args, **kwargs)

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        po_id = str(value) if value is not None else ""
        if po_id in self.supplier_by_po:
            option["attrs"]["data-supplier-id"] = str(self.supplier_by_po[po_id])
        return option


class SecurityDeliveryVisitForm(forms.ModelForm):
    class Meta:
        model = SecurityDeliveryVisit
        fields = [
            "supplier", "purchase_order", "delivery_reference",
            "vehicle_registration", "vehicle_description", "driver_name", "delivery_note",
        ]
        widgets = {
            "delivery_reference": forms.TextInput(attrs={"class": "form-control", "placeholder": "Supplier delivery note / reference"}),
            "vehicle_registration": forms.TextInput(attrs={"class": "form-control", "autocomplete": "off", "placeholder": "e.g. KAN 123 XY"}),
            "vehicle_description": forms.TextInput(attrs={"class": "form-control", "placeholder": "Truck, van, trailer…"}),
            "driver_name": forms.TextInput(attrs={"class": "form-control", "placeholder": "Driver's full name"}),
            "delivery_note": forms.Textarea(attrs={"class": "form-control", "rows": 3, "placeholder": "Optional arrival note"}),
        }

    def __init__(self, *args, hotel=None, selected_supplier=None, **kwargs):
        super().__init__(*args, **kwargs)
        active_delivery_po_ids = (
            SecurityDeliveryVisit.objects.filter(
                hotel=hotel,
                status=SecurityDeliveryVisit.ARRIVED,
                purchase_order__isnull=False,
            ).values_list("purchase_order_id", flat=True)
            if hotel else []
        )
        eligible_items = PurchaseItem.objects.filter(
            purchase_order__department__hotel=hotel,
            purchase_order__status__in=("APPROVED", "PARTIALLY_RECEIVED"),
        ).exclude(
            purchase_order_id__in=active_delivery_po_ids,
        ).select_related("purchase_order", "purchase_order__supplier", "purchase_order__department").prefetch_related("receipt_lines") if hotel else PurchaseItem.objects.none()
        eligible_po_ids, supplier_ids = set(), set()
        for item in eligible_items:
            if item.outstanding_quantity > 0 and item.purchase_order.supplier_id:
                eligible_po_ids.add(item.purchase_order_id)
                supplier_ids.add(item.purchase_order.supplier_id)
        self.fields["supplier"].queryset = Supplier.objects.filter(
            hotel=hotel, is_active=True, pk__in=supplier_ids
        ).order_by("name") if hotel else Supplier.objects.none()
        self.fields["supplier"].widget.attrs.update({"class": "form-select"})
        eligible_pos = PurchaseOrder.objects.filter(
            pk__in=eligible_po_ids
        ).select_related("supplier", "department").order_by("-created_at") if eligible_po_ids else PurchaseOrder.objects.none()
        self.fields["supplier"].initial = selected_supplier or self.initial.get("supplier")
        self.fields["purchase_order"].queryset = (
            eligible_pos.filter(supplier_id=selected_supplier)
            if selected_supplier else PurchaseOrder.objects.none()
        )
        self.fields["purchase_order"].required = True
        self.fields["purchase_order"].label = "Expected Purchase Order"
        self.fields["purchase_order"].help_text = "Only approved orders with outstanding quantities are listed."
        self.fields["purchase_order"].widget.attrs.update({"class": "form-select"})
        self.fields["purchase_order"].label_from_instance = lambda po: f"PO #{po.pk} · {po.supplier.name} · {po.department.name}"
        for name in ("delivery_reference", "vehicle_registration", "vehicle_description", "driver_name"):
            self.fields[name].widget.attrs.setdefault("class", "form-control")
        self.fields["delivery_note"].required = False
        self.fields["vehicle_description"].required = False
        self.fields["driver_name"].required = False

    def clean(self):
        cleaned = super().clean()
        po, supplier = cleaned.get("purchase_order"), cleaned.get("supplier")
        if not po:
            self.add_error("purchase_order", "Select an expected Purchase Order.")
        elif supplier and po.supplier_id != supplier.pk:
            self.add_error("purchase_order", "The selected Purchase Order belongs to another supplier.")
        elif SecurityDeliveryVisit.objects.filter(
            hotel=po.department.hotel,
            purchase_order=po,
            status=SecurityDeliveryVisit.ARRIVED,
        ).exists():
            self.add_error(
                "purchase_order",
                "A delivery visit for this Purchase Order is already on the premises. "
                "Complete its gate-out before registering another delivery visit.",
            )
        elif not any(item.outstanding_quantity > 0 for item in po.items.prefetch_related("receipt_lines")):
            self.add_error("purchase_order", "This Purchase Order has no outstanding quantities.")
        else:
            self.instance.department = po.department
        return cleaned


class SecurityDeliveryGateCheckForm(forms.Form):
    def __init__(self, *args, delivery=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.delivery = delivery
        self.quantity_fields = []
        if delivery and delivery.purchase_order_id:
            for item in delivery.purchase_order.items.select_related("product").prefetch_related("receipt_lines"):
                if item.outstanding_quantity <= 0:
                    continue
                name = f"quantity_{item.pk}"
                self.fields[name] = forms.IntegerField(
                    label=f"{item.product.name} ({item.product.purchase_unit or item.product.base_unit})",
                    min_value=0, max_value=item.outstanding_quantity, initial=0,
                    widget=forms.NumberInput(attrs={
                        "class": "form-control", "min": 0,
                        "max": item.outstanding_quantity, "step": 1,
                    }),
                )
                self.quantity_fields.append(self[name])

    gate_check_status = forms.ChoiceField(
        label="Inspection result",
        choices=SecurityDeliveryVisit.GATE_CHECK_CHOICES,
        widget=forms.RadioSelect(attrs={"class": "form-check-input"}),
    )
    gate_check_note = forms.CharField(
        label="Inspection note",
        required=False,
        widget=forms.Textarea(attrs={"class": "form-control", "rows": 3, "placeholder": "Describe missing quantities, damaged packages or other discrepancies"}),
    )

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("gate_check_status") == SecurityDeliveryVisit.CHECK_PARTIAL and not cleaned.get("gate_check_note", "").strip():
            self.add_error("gate_check_note", "Describe what is missing or discrepant before acknowledging a partial delivery.")
        quantities = {
            key.removeprefix("quantity_"): value
            for key, value in cleaned.items()
            if key.startswith("quantity_")
        }
        if not any(quantities.values()):
            self.add_error(None, "Enter the quantity physically presented for at least one PO item.")
        if self.delivery and cleaned.get("gate_check_status") == SecurityDeliveryVisit.CHECK_COMPLETE:
            for item in self.delivery.purchase_order.items.select_related("product").prefetch_related("receipt_lines"):
                expected = item.outstanding_quantity
                actual = quantities.get(str(item.pk), 0)
                if actual != expected:
                    self.add_error(
                        f"quantity_{item.pk}",
                        f"Complete delivery requires all {expected} outstanding units.",
                    )
        cleaned["gate_checked_quantities"] = quantities
        return cleaned
