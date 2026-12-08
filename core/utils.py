from inventory.models import Hotel


def get_user_hotel(user):
    """
    Returns a SINGLE hotel.
    Used in operational views.
    """

    hotel = getattr(user, "hotel", None)
    if hotel:
        return hotel

    department = getattr(user, "department", None)
    if department:
        return department.hotel

    return None


def get_user_hotels(user):
    """
    Returns ALL hotels the user can access.
    Used for dashboards and reports.
    """

    role = getattr(user, "role", None)
    organization_id = getattr(user, "organization_id", None)

    # The platform bootstrap assigns the first ADMIN to the newly
    # created organization. Their dashboards must use that organization
    # scope; an ADMIN with no organization has no hotel access yet.
    if role in ("ADMIN", "DIRECTOR"):
        if organization_id:
            return Hotel.objects.filter(organization_id=organization_id)
        return Hotel.objects.none()

    hotel = getattr(user, "hotel", None)
    if hotel:
        return Hotel.objects.filter(id=hotel.id)

    department = getattr(user, "department", None)
    if department:
        return Hotel.objects.filter(id=department.hotel.id)

    return Hotel.objects.none()
