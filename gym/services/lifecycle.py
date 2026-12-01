from django.db import transaction
from django.utils import timezone

from gym.models import GymMembership


@transaction.atomic
def expire_memberships(*, hotel=None, as_of=None):
    """Mark elapsed active memberships as expired, without changing other statuses."""
    as_of = as_of or timezone.localdate()
    memberships = GymMembership.objects.filter(status=GymMembership.ACTIVE, end_date__lt=as_of)
    if hotel is not None:
        memberships = memberships.filter(hotel=hotel)
    return memberships.update(status=GymMembership.EXPIRED, updated_at=timezone.now())
