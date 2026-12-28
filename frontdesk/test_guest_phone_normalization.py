from django.contrib import messages
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from billing.models import Guest
from inventory.models import Department, Hotel, Organization


User = get_user_model()


class GuestPhoneNormalizationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        organization = Organization.objects.create(name="Guest Phone Test Org")
        cls.hotel = Hotel.objects.create(
            organization=organization,
            name="Guest Phone Test Hotel",
        )
        cls.department = Department.objects.filter(
            hotel=cls.hotel,
            department_type="FRONTDESK",
        ).first()
        if cls.department is None:
            cls.department = Department.objects.create(
                hotel=cls.hotel,
                name="Guest Phone Test Front Desk",
                code="GUEST-PHONE-FD",
                department_type="FRONTDESK",
            )
        cls.frontdesk = User.objects.create_user(
            username="guest-phone-frontdesk",
            password="test",
            role="FRONTDESK",
            hotel=cls.hotel,
            department=cls.department,
        )

    def test_new_guest_phone_is_required_and_normalized(self):
        self.client.force_login(self.frontdesk)
        missing = self.client.post(
            reverse("frontdesk_guest_create"),
            {"first_name": "Amina", "last_name": "Bello", "phone": ""},
        )
        self.assertEqual(missing.status_code, 302)
        self.assertFalse(Guest.objects.filter(hotel=self.hotel).exists())

        response = self.client.post(
            reverse("frontdesk_guest_create"),
            {
                "first_name": "Amina",
                "last_name": "Bello",
                "phone": "0803 123 4567",
            },
        )
        self.assertEqual(response.status_code, 302)
        guest = Guest.objects.get(hotel=self.hotel)
        self.assertEqual(guest.phone, "+2348031234567")
        self.assertEqual(guest.phone_normalized, "+2348031234567")

    def test_duplicate_normalized_phone_is_blocked(self):
        Guest.objects.create(
            hotel=self.hotel,
            first_name="Existing",
            last_name="Guest",
            phone="+2348031234567",
            phone_normalized="+2348031234567",
        )
        self.client.force_login(self.frontdesk)
        response = self.client.post(
            reverse("frontdesk_guest_create"),
            {
                "first_name": "Another",
                "last_name": "Person",
                "phone": "08031234567",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Guest.objects.filter(hotel=self.hotel).count(), 1)

    def test_similar_names_warn_but_do_not_block_creation(self):
        Guest.objects.create(
            hotel=self.hotel,
            first_name="Eng",
            last_name="Goni",
            phone="+2348031111111",
            phone_normalized="+2348031111111",
        )
        self.client.force_login(self.frontdesk)
        response = self.client.post(
            reverse("frontdesk_guest_create"),
            {
                "first_name": "Eng",
                "last_name": "Goni",
                "phone": "08032222222",
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Guest.objects.filter(hotel=self.hotel).count(), 2)
        stored_messages = [str(message) for message in messages.get_messages(response.wsgi_request)]
        self.assertTrue(any("similar existing names" in message for message in stored_messages))
