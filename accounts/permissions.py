"""Central policy for staff account administration."""

def creatable_roles(actor_role, all_roles):
    """Return roles the actor is allowed to create or assign."""
    forbidden = {
        "ADMIN": set(),
        "DIRECTOR": {"ADMIN"},
        "MANAGER": {"MANAGER", "GENERAL_MANAGER", "CHIEF_ACCOUNTANT", "ADMIN", "DIRECTOR"},
        "HR": {"HR", "MANAGER", "GENERAL_MANAGER", "CHIEF_ACCOUNTANT", "ADMIN", "DIRECTOR"},
    }
    if actor_role not in forbidden:
        return set()
    return set(all_roles) - forbidden[actor_role]

def can_manage_user_role(actor_role, target_role):
    roles = {"ADMIN", "DIRECTOR", "GENERAL_MANAGER", "MANAGER", "CHIEF_ACCOUNTANT", "ACCOUNTANT", "FRONTDESK", "RESTAURANT", "STORE", "KITCHEN", "MAINTENANCE", "HOUSEKEEPING", "LAUNDRY", "GYM", "SALON", "BOUTIQUE", "SECURITY", "HR"}
    return target_role in creatable_roles(actor_role, roles)