from django import forms

from inventory.models import Department, Hotel, Product


class StockCorrectionForm(forms.Form):
    hotel = forms.ModelChoiceField(queryset=Hotel.objects.none(), label="Hotel")
    department = forms.ModelChoiceField(queryset=Department.objects.none())
    product = forms.ModelChoiceField(queryset=Product.objects.none())
    counted_quantity = forms.DecimalField(
        min_value=0, max_digits=12, decimal_places=3,
        label="Physical count (base unit)",
    )
    purchase_unit_cost = forms.DecimalField(
        min_value=0, required=False, max_digits=12, decimal_places=2,
        label="Cost per purchase unit (for stock increases)",
        help_text="Enter the cost of one full purchase unit (for example, one sachet or pack). The system converts it to base-unit cost using the product's configured purchase-unit multiplier.",
    )
    reason = forms.CharField(
        widget=forms.Textarea(attrs={"rows": 3}),
        label="Reason for correction",
        help_text="Explain the count discrepancy. This is retained in the audit history.",
    )

    def __init__(self, *args, hotels, **kwargs):
        super().__init__(*args, **kwargs)
        self.hotels = hotels
        self.fields["hotel"].queryset = hotels
        self.fields["department"].queryset = Department.objects.filter(
            hotel__in=hotels, is_active=True
        ).select_related("hotel").order_by("hotel__name", "name")
        hotel_value = self.data.get("hotel") or self.initial.get("hotel")
        hotel_id = getattr(hotel_value, "pk", hotel_value)
        product_qs = Product.objects.filter(
            hotel__in=hotels, is_active=True
        ).exclude(product_type__in=("EQUIPMENT", "SERVICE"))
        if hotel_id:
            product_qs = product_qs.filter(hotel_id=hotel_id)
        department_id = self.data.get("department") or self.initial.get("department")
        if department_id:
            product_qs = product_qs.filter(departments__pk=department_id)
        else:
            product_qs = product_qs.none()
        self.fields["product"].queryset = product_qs.distinct().order_by("name")

    def clean(self):
        cleaned = super().clean()
        hotel = cleaned.get("hotel")
        department = cleaned.get("department")
        product = cleaned.get("product")
        if hotel and not self.hotels.filter(pk=hotel.pk).exists():
            self.add_error("hotel", "You do not have access to this hotel.")
        if department and hotel and department.hotel_id != hotel.pk:
            self.add_error("department", "Department does not belong to the selected hotel.")
        if product and department and not product.departments.filter(pk=department.pk).exists():
            self.add_error("product", "Product is not assigned to this department.")
        return cleaned
