from django import forms

from accounts.models import User
from accounts.services.employee_accounts import eligible_employee_account_roles


class EmployeeAccountProvisionForm(forms.Form):
    username = forms.CharField(
        max_length=150,
        label="Username",
        help_text="This will be the employee's HMS login username.",
    )
    role = forms.ChoiceField(label="HMS access role")
    is_department_head = forms.BooleanField(
        required=False,
        label="Assign Head of Department permissions",
        help_text="Enable only when this employee has formally been appointed Head of Department.",
    )

    def __init__(self, *args, employee, actor=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.employee = employee
        self.actor = actor
        self.fields["role"].choices = eligible_employee_account_roles(employee, actor=actor)
        if not self.fields["role"].choices:
            self.fields["role"].disabled = True

    def clean_username(self):
        username = self.cleaned_data["username"].strip()
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError("This username is already in use. Choose another username.")
        return username

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("is_department_head") and not self.employee.department_id:
            self.add_error(
                "is_department_head",
                "A department head must belong to a department.",
            )
        return cleaned


class EmployeeAccountReconciliationForm(forms.Form):
    employee = forms.ModelChoiceField(
        queryset=None,
        label="Employee record",
        help_text="Select the HR employee who owns this existing login.",
    )
    user = forms.ModelChoiceField(
        queryset=None,
        label="Existing HMS account",
        help_text="This account's password and permissions will not be changed.",
    )

    def __init__(self, *args, employees, users, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["employee"].queryset = employees
        self.fields["user"].queryset = users
