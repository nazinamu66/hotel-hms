from django import forms

from .models import WiFiProfile

from billing.models import Guest
from django import forms

from .models import WiFiProfile, WiFiDevice, WiFiVoucher



class WiFiProfileForm(forms.ModelForm):

    class Meta:
        model = WiFiProfile

        fields = [
            "name",
            "description",
            "download_speed_mbps",
            "upload_speed_mbps",
            "max_devices",
            "session_timeout_minutes",
            "is_active",
        ]

        widgets = {
            "description": forms.TextInput(
                attrs={
                    "class": "form-control",
                }
            ),
            "download_speed_mbps": forms.NumberInput(
                attrs={
                    "class": "form-control",
                    "min": 1,
                }
            ),
            "upload_speed_mbps": forms.NumberInput(
                attrs={
                    "class": "form-control",
                    "min": 1,
                }
            ),
            "max_devices": forms.NumberInput(
                attrs={
                    "class": "form-control",
                    "min": 1,
                }
            ),
            "session_timeout_minutes": forms.NumberInput(
                attrs={
                    "class": "form-control",
                    "min": 1,
                }
            ),
        }


class WiFiProfileForm(forms.ModelForm):

    class Meta:
        model = WiFiProfile

        fields = [
            "name",
            "description",
            "download_speed_mbps",
            "upload_speed_mbps",
            "max_devices",
            "session_timeout_minutes",
            "is_active",
        ]

        widgets = {
            "description": forms.TextInput(
                attrs={
                    "class": "form-control",
                }
            ),
            "download_speed_mbps": forms.NumberInput(
                attrs={
                    "class": "form-control",
                    "min": 1,
                }
            ),
            "upload_speed_mbps": forms.NumberInput(
                attrs={
                    "class": "form-control",
                    "min": 1,
                }
            ),
            "max_devices": forms.NumberInput(
                attrs={
                    "class": "form-control",
                    "min": 1,
                }
            ),
            "session_timeout_minutes": forms.NumberInput(
                attrs={
                    "class": "form-control",
                    "min": 1,
                }
            ),
        }


class WiFiGuestAccountForm(forms.Form):

    guest = forms.ModelChoiceField(
        queryset=Guest.objects.none(),
        empty_label="Select guest",
        widget=forms.Select(
            attrs={
                "class": "form-control",
            }
        ),
    )

    profile = forms.ModelChoiceField(
        queryset=WiFiProfile.objects.none(),
        empty_label="Select Wi-Fi profile",
        widget=forms.Select(
            attrs={
                "class": "form-control",
            }
        ),
    )

    valid_from = forms.DateTimeField(
        widget=forms.DateTimeInput(
            attrs={
                "class": "form-control",
                "type": "datetime-local",
            }
        ),
    )

    valid_until = forms.DateTimeField(
        widget=forms.DateTimeInput(
            attrs={
                "class": "form-control",
                "type": "datetime-local",
            }
        ),
    )

    def __init__(self, *args, hotel=None, **kwargs):

        super().__init__(*args, **kwargs)

        if hotel is not None:

            self.fields["guest"].queryset = (
                Guest.objects
                .filter(hotel=hotel)
                .order_by("first_name", "last_name")
            )

            self.fields["profile"].queryset = (
                WiFiProfile.objects
                .filter(
                    hotel=hotel,
                    is_active=True,
                )
                .order_by("name")
            )

    def clean(self):

        cleaned_data = super().clean()

        guest = cleaned_data.get("guest")
        profile = cleaned_data.get("profile")
        valid_from = cleaned_data.get("valid_from")
        valid_until = cleaned_data.get("valid_until")

        if valid_from and valid_until:

            if valid_until <= valid_from:
                self.add_error(
                    "valid_until",
                    "Valid until must be later than valid from.",
                )

        if guest and profile:

            if guest.hotel_id != profile.hotel_id:
                raise forms.ValidationError(
                    "The selected guest and Wi-Fi profile "
                    "must belong to the same hotel."
                )

        return cleaned_data
from .models import WiFiDevice


class WiFiDeviceForm(forms.ModelForm):

    class Meta:
        model = WiFiDevice

        fields = [
            "name",
            "mac_address",
            "device_type",
            "is_exempt",
            "is_active",
            "description",
        ]

        widgets = {
            "name": forms.TextInput(
                attrs={
                    "class": "form-control",
                }
            ),
            "mac_address": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "AA:BB:CC:11:22:33",
                }
            ),
            "device_type": forms.Select(
                attrs={
                    "class": "form-control",
                }
            ),
            "is_exempt": forms.CheckboxInput(
                attrs={
                    "class": "form-check-input",
                }
            ),
            "is_active": forms.CheckboxInput(
                attrs={
                    "class": "form-check-input",
                }
            ),
            "description": forms.TextInput(
                attrs={
                    "class": "form-control",
                }
            ),
        }

    def clean_mac_address(self):
        import re
        from django.core.exceptions import ValidationError

        raw = self.cleaned_data["mac_address"].strip().upper()
        compact = raw.replace(":", "").replace("-", "").replace(".", "").replace(" ", "")
        if not re.fullmatch(r"[0-9A-F]{12}", compact):
            raise ValidationError(
                "Enter a valid 12-character MAC address, e.g. AA:BB:CC:11:22:33."
            )

        mac = ":".join(compact[index:index + 2] for index in range(0, 12, 2))
        octets = bytes.fromhex(compact)
        if compact == "000000000000" or compact == "FFFFFFFFFFFF":
            raise ValidationError("Enter a real device MAC address.")
        if octets[0] & 1:
            raise ValidationError("Multicast MAC addresses cannot be registered as devices.")
        return mac

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get("is_exempt") and cleaned_data.get("device_type") != "COMPANY":
            self.add_error(
                "is_exempt",
                "Only company-owned devices can be exempt from guest authentication.",
            )
        return cleaned_data


class WiFiVoucherForm(forms.Form):

    profile = forms.ModelChoiceField(
        queryset=WiFiProfile.objects.none(),
        empty_label="Select Wi-Fi profile",
        widget=forms.Select(
            attrs={
                "class": "form-control",
            }
        ),
    )

    valid_from = forms.DateTimeField(
        widget=forms.DateTimeInput(
            attrs={
                "class": "form-control",
                "type": "datetime-local",
            }
        )
    )

    valid_until = forms.DateTimeField(
        widget=forms.DateTimeInput(
            attrs={
                "class": "form-control",
                "type": "datetime-local",
            }
        )
    )

    max_devices = forms.IntegerField(
        min_value=1,
        initial=1,
        widget=forms.NumberInput(
            attrs={
                "class": "form-control",
                "min": 1,
            }
        ),
    )

    notes = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 3,
            }
        ),
    )

    def __init__(self, *args, hotel=None, **kwargs):

        super().__init__(*args, **kwargs)

        # IMPORTANT:
        # Keep the hotel available to clean()
        self.hotel = hotel

        if hotel is not None:

            self.fields["profile"].queryset = (
                WiFiProfile.objects
                .filter(
                    hotel=hotel,
                    is_active=True,
                )
                .order_by("name")
            )

    def clean(self):

        cleaned_data = super().clean()

        profile = cleaned_data.get("profile")
        valid_from = cleaned_data.get("valid_from")
        valid_until = cleaned_data.get("valid_until")

        if valid_from and valid_until:

            if valid_until <= valid_from:

                self.add_error(
                    "valid_until",
                    "Valid until must be later than valid from.",
                )

        if (
            profile
            and self.hotel is not None
            and profile.hotel_id != self.hotel.id
        ):

            raise forms.ValidationError(
                "The selected Wi-Fi profile does not belong "
                "to this hotel."
            )

        return cleaned_data

class WiFiSettingsForm(forms.ModelForm):
    class Meta:
        from .models import WiFiSettings
        model = WiFiSettings
        fields = ["default_guest_profile"]
        widgets = {"default_guest_profile": forms.Select(attrs={"class": "form-control"})}

    def __init__(self, *args, hotel=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.hotel = hotel
        self.fields["default_guest_profile"].queryset = (
            WiFiProfile.objects.filter(hotel=hotel, is_active=True).order_by("name")
            if hotel is not None else WiFiProfile.objects.none()
        )

    def clean_default_guest_profile(self):
        profile = self.cleaned_data.get("default_guest_profile")
        if profile and self.hotel and profile.hotel_id != self.hotel.id:
            raise forms.ValidationError("Choose a profile belonging to this hotel.")
        if profile and not profile.is_active:
            raise forms.ValidationError("The selected profile is inactive.")
        return profile


class WiFiPortalDesignForm(forms.ModelForm):
    class Meta:
        from .models import WiFiPortalDesign
        model = WiFiPortalDesign
        fields = [
            "brand_name", "welcome_heading", "welcome_message",
            "voucher_label", "connect_button_text", "assistance_message",
            "footer_text", "logo_url", "logo_image", "primary_color", "background_color",
            "is_published",
        ]
        widgets = {
            "brand_name": forms.TextInput(attrs={"class": "form-control"}),
            "welcome_heading": forms.TextInput(attrs={"class": "form-control"}),
            "welcome_message": forms.Textarea(attrs={"class": "form-control", "rows": 2}),
            "voucher_label": forms.TextInput(attrs={"class": "form-control"}),
            "connect_button_text": forms.TextInput(attrs={"class": "form-control"}),
            "assistance_message": forms.TextInput(attrs={"class": "form-control"}),
            "footer_text": forms.TextInput(attrs={"class": "form-control"}),
            "logo_url": forms.URLInput(attrs={"class": "form-control", "placeholder": "Optional external URL"}),
            "logo_image": forms.ClearableFileInput(attrs={"class": "form-control", "accept": "image/png,image/jpeg,image/webp"}),
            "primary_color": forms.TextInput(attrs={"class": "form-control", "type": "color"}),
            "background_color": forms.TextInput(attrs={"class": "form-control", "type": "color"}),
            "is_published": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def clean_logo_image(self):
        image = self.cleaned_data.get("logo_image")
        if not image or not hasattr(image, "content_type"):
            return image
        allowed = {"image/png", "image/jpeg", "image/webp"}
        if image.content_type not in allowed:
            raise forms.ValidationError("Upload a PNG, JPG or WEBP logo. SVG logos are supplied with the HMS portal assets.")
        if image.size > 2 * 1024 * 1024:
            raise forms.ValidationError("Logo must be 2 MB or smaller.")
        return image

    def clean(self):
        cleaned_data = super().clean()
        logo_image = cleaned_data.get("logo_image")
        logo_url = (cleaned_data.get("logo_url") or "").strip()

        # The two logo sources are alternatives. A newly uploaded file wins;
        # otherwise a supplied URL replaces any previously saved upload.
        if logo_image and hasattr(logo_image, "content_type"):
            cleaned_data["logo_url"] = ""
        elif logo_url:
            cleaned_data["logo_image"] = None

        return cleaned_data
