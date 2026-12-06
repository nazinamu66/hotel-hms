from decimal import Decimal
from django import forms
from inventory.models import Product
from .models import Recipe, RecipeItem, MealCombination, MealCombinationComponent
from billing.models import EventOrderLine
from .models import IngredientRestockRequest, IngredientRestockItem
from django.forms import inlineformset_factory
from django.forms import inlineformset_factory, BaseInlineFormSet
from .models import IngredientRestockRequest, IngredientRestockItem


from django.forms import inlineformset_factory, BaseInlineFormSet
from django import forms
from .models import IngredientRestockRequest, IngredientRestockItem


class BaseIngredientRestockItemFormSet(BaseInlineFormSet):
    def add_fields(self, form, index):
        super().add_fields(form, index)
        ingredient_field = form.fields.get("ingredient")
        if ingredient_field:
            ingredient_field.label_from_instance = (
                lambda product: f"{product.name} — {product.base_unit}"
            )

    def clean(self):
        super().clean()

        sources = set()
        requester = getattr(self.instance, "requested_by", None)
        requester_department = (
            requester.department
            if requester and getattr(requester, "department_id", None)
            else None
        )
        requester_hotel_id = getattr(requester_department, "hotel_id", None)

        for form in self.forms:
            if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                continue

            ingredient = form.cleaned_data.get("ingredient")
            quantity = form.cleaned_data.get("quantity")
            source = form.cleaned_data.get("source")

            if ingredient is None and quantity is None and source is None:
                continue

            if quantity is None or quantity <= 0:
                raise forms.ValidationError(
                    "Requested ingredient quantities must be greater than zero."
                )

            if ingredient and requester_hotel_id is not None:
                if ingredient.hotel_id != requester_hotel_id:
                    raise forms.ValidationError(
                        "Requested ingredients must belong to your hotel's inventory."
                    )

            if source:
                sources.add(source)

        if len(sources) > 1:
            raise forms.ValidationError(
                "You cannot mix STORE and DIRECT items in one request."
            )



IngredientRestockItemFormSet = inlineformset_factory(
    IngredientRestockRequest,
    IngredientRestockItem,
    fields=["ingredient", "quantity", "source"],
    extra=1,
    can_delete=True,
    formset=BaseIngredientRestockItemFormSet
)

class IngredientRestockItemForm(forms.ModelForm):
    class Meta:
        model = IngredientRestockItem
        fields = ["ingredient", "quantity", "source"]



class IngredientRestockRequestForm(forms.ModelForm):
    class Meta:
        model = IngredientRestockRequest
        fields = ["note"]    # ✅ correct



class RecipeForm(forms.ModelForm):
    class Meta:
        model = Recipe
        fields = ["is_active"]


class RecipeItemForm(forms.ModelForm):
    class Meta:
        model = RecipeItem
        fields = [
            "ingredient",
            "quantity",
            "control_mode",
            "tolerance_percent",
        ]

    def clean(self):
        cleaned = super().clean()
        ingredient = cleaned.get("ingredient")
        quantity = cleaned.get("quantity")

        if quantity is None or quantity <= 0:
            raise forms.ValidationError(
                "Quantity per portion must be greater than 0."
            )

        if ingredient and ingredient.product_type != "RAW":
            raise forms.ValidationError(
                "Only RAW products can be used as ingredients."
            )

        control_mode = cleaned.get("control_mode")
        tolerance_percent = cleaned.get("tolerance_percent")
        if tolerance_percent is not None and tolerance_percent < 0:
            raise forms.ValidationError("Tolerance percentage cannot be negative.")
        if control_mode == "TOLERANCE" and (tolerance_percent is None or tolerance_percent <= 0):
            raise forms.ValidationError("Tolerance mode requires a tolerance percentage greater than zero.")

        return cleaned

class IngredientUsageForm(forms.Form):
    ingredient_id = forms.IntegerField(widget=forms.HiddenInput)
    actual_quantity = forms.DecimalField(
        min_value=0.001,
        decimal_places=3,
        max_digits=10
    )
    variance_reason = forms.CharField(required=False, max_length=1000)

class PreparedFoodForm(forms.ModelForm):
    class Meta:
        model = Product
        fields = ["name", "sku", "reorder_level","price",]

    def clean(self):
        cleaned_data = super().clean()
        return cleaned_data



class ProductionBatchForm(forms.Form):
    recipe = forms.ModelChoiceField(
        queryset=Recipe.objects.filter(is_active=True),
        label="Food / Snack Item"
    )

    quantity_produced = forms.IntegerField(
        min_value=1,
        label="Portions Produced"
    )
    event_order_line = forms.ModelChoiceField(
        queryset=EventOrderLine.objects.none(),
        required=False,
        label="Corporate event food line (optional)",
    )

    def clean(self):
        cleaned = super().clean()
        recipe = cleaned.get("recipe")
        event_line = cleaned.get("event_order_line")
        if event_line and event_line.recipe_id != getattr(recipe, "pk", None):
            self.add_error("event_order_line", "The selected event line must use the selected Kitchen recipe.")
        return cleaned


class StaffFoodProductionForm(forms.Form):
    MODE_CHOICES = (
        ("RECIPE", "Use an approved recipe"),
        ("MANUAL", "Enter ingredients manually"),
        ("NO_MEAL", "No staff meal prepared"),
    )

    production_date = forms.DateField(
        widget=forms.DateInput(attrs={"type": "date"}),
        label="Production date",
    )
    meal_name = forms.CharField(max_length=150, required=False, label="Meal / menu")
    mode = forms.ChoiceField(choices=MODE_CHOICES, initial="MANUAL", label="Production method")
    recipe = forms.ModelChoiceField(queryset=Recipe.objects.none(), required=False)
    portions_prepared = forms.IntegerField(min_value=1, required=False, label="Portions prepared")
    portions_served = forms.IntegerField(min_value=0, required=False, label="Portions served")
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 3}))

    def clean(self):
        cleaned = super().clean()
        mode = cleaned.get("mode")
        recipe = cleaned.get("recipe")
        prepared = cleaned.get("portions_prepared")
        served = cleaned.get("portions_served")
        if mode == "NO_MEAL":
            if not cleaned.get("notes", "").strip():
                self.add_error("notes", "Give a reason why no staff meal was prepared.")
            if recipe or prepared or served:
                self.add_error("mode", "A no-meal record cannot include a recipe or portions.")
        else:
            if not cleaned.get("meal_name", "").strip():
                self.add_error("meal_name", "Enter the staff meal description.")
            if not prepared:
                self.add_error("portions_prepared", "Enter the number of portions prepared.")
            if served is None:
                self.add_error("portions_served", "Enter the number of portions served.")
            elif prepared is not None and served > prepared:
                self.add_error("portions_served", "Portions served cannot exceed portions prepared.")
            if mode == "RECIPE" and not recipe:
                self.add_error("recipe", "Select an approved recipe.")
            if mode == "MANUAL" and recipe:
                self.add_error("recipe", "Choose manual entry when not using a recipe.")
        return cleaned


class StaffFoodIngredientForm(forms.Form):
    def __init__(self, *args, ingredient_queryset=None, **kwargs):
        super().__init__(*args, **kwargs)
        if ingredient_queryset is not None:
            self.fields["ingredient"].queryset = ingredient_queryset
            self.fields["ingredient"].label_from_instance = (
                lambda product: f"{product.name} ({product.base_unit})"
            )

    ingredient = forms.ModelChoiceField(
        queryset=Product.objects.none(),
        label="Ingredient",
    )
    actual_quantity = forms.DecimalField(
        min_value=Decimal("0.001"),
        max_digits=12,
        decimal_places=3,
        label="Actual quantity used",
    )
    variance_reason = forms.CharField(required=False, max_length=1000)
    unit = forms.CharField(required=False, widget=forms.HiddenInput)


class IngredientPreparationForm(forms.Form):
    product = forms.ModelChoiceField(queryset=Product.objects.none(), label="Ingredient")
    input_quantity = forms.DecimalField(
        min_value=Decimal("0.001"), max_digits=12, decimal_places=3,
        label="Bulk quantity used",
    )
    portion_count = forms.IntegerField(
        min_value=1, max_value=1000000, label="Actual equal portions created",
    )
    notes = forms.CharField(
        required=False, max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}), label="Preparation notes",
    )

    def __init__(self, *args, product_queryset=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = product_queryset or Product.objects.none()
        def ingredient_label(product):
            if product.purchase_unit and (product.unit_multiplier or 1) > 1:
                multiplier = product.unit_multiplier
                unit_label = product.purchase_unit.rstrip("s")
                return (
                    f"{product.name} — {product.purchase_unit} "
                    f"(1 {unit_label} = {multiplier} {product.base_unit})"
                )
            return f"{product.name} — {product.base_unit}"

        self.fields["product"].label_from_instance = ingredient_label
        self.fields["input_quantity"].label = "Quantity used"


class AdditionalPreparationIngredientForm(forms.Form):
    ingredient = forms.ModelChoiceField(
        queryset=Product.objects.none(),
        required=False,
        label="Additional ingredient",
    )
    quantity = forms.DecimalField(
        required=False,
        min_value=Decimal("0.001"),
        max_digits=12,
        decimal_places=3,
        label="Quantity used",
    )

    def __init__(self, *args, ingredient_queryset=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["ingredient"].queryset = ingredient_queryset or Product.objects.none()
        self.fields["ingredient"].label_from_instance = (
            lambda product: f"{product.name} — {product.base_unit}"
        )

    def clean(self):
        cleaned = super().clean()
        ingredient = cleaned.get("ingredient")
        quantity = cleaned.get("quantity")
        if bool(ingredient) != bool(quantity):
            raise forms.ValidationError(
                "Select an ingredient and enter its quantity, or leave both fields blank."
            )
        return cleaned


class BaseAdditionalPreparationIngredientFormSet(forms.BaseFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return
        seen = set()
        for form in self.forms:
            if not form.cleaned_data:
                continue
            ingredient = form.cleaned_data.get("ingredient")
            quantity = form.cleaned_data.get("quantity")
            if not ingredient and not quantity:
                continue
            if not ingredient or quantity is None or quantity <= 0:
                raise forms.ValidationError(
                    "Each additional ingredient row needs both an ingredient and a positive quantity."
                )
            if ingredient.pk in seen:
                raise forms.ValidationError(
                    f"{ingredient.name} has been added more than once. Combine its quantity into one row."
                )
            seen.add(ingredient.pk)


AdditionalPreparationIngredientFormSet = forms.formset_factory(
    AdditionalPreparationIngredientForm,
    formset=BaseAdditionalPreparationIngredientFormSet,
    extra=1,
    can_delete=True,
)


class MealCombinationSetupForm(forms.Form):
    """Select two or more prepared products; each contributes one portion."""

    components = forms.ModelMultipleChoiceField(
        queryset=Product.objects.none(),
        required=True,
        widget=forms.CheckboxSelectMultiple,
        label="Prepared food components",
        help_text="Select at least two items. The combination always consumes one portion of each selected item.",
    )

    def __init__(self, *args, hotel=None, combination=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.combination = combination
        products = Product.objects.filter(
            is_active=True,
            product_type="FOOD",
        )
        if hotel is not None:
            products = products.filter(hotel=hotel)
        products = products.filter(
            departments__department_type="KITCHEN",
            departments__is_active=True,
        ).exclude(
            meal_combination__isnull=False
        ).distinct().order_by("name")
        if combination:
            products = products.exclude(pk=combination.product_id)
            if not self.is_bound:
                self.fields["components"].initial = combination.components.values_list(
                    "component_product_id", flat=True
                )
        self.fields["components"].queryset = products

    def clean_components(self):
        components = self.cleaned_data["components"]
        if components.count() < 2:
            raise forms.ValidationError(
                "A meal combination must contain at least two prepared food components."
            )
        if self.combination and any(
            component.hotel_id != self.combination.product.hotel_id
            for component in components
        ):
            raise forms.ValidationError(
                "All components must belong to the same hotel as the combination."
            )
        return components
