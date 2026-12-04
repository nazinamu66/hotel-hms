"""System-assisted inventory snapshot for employee separation clearance."""
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum

from .models import EmployeeSeparationClearanceItem


ZERO = Decimal("0.000")


@transaction.atomic
def import_recorded_employee_holdings(clearance, *, actor):
    """
    Import current, traceable holdings once. Existing rows are never overwritten:
    this is a dated clearance snapshot, not a live mirror of operational records.
    """
    employee = clearance.action.employee
    user_id = employee.linked_user_id
    if not user_id:
        return 0

    created = 0

    # Individual linen custody is the most reliable current linen balance.
    from linen.models import LinenCustody
    for custody in LinenCustody.objects.select_related("linen_item__product").filter(user_id=user_id):
        product_name = custody.linen_item.product.name
        for condition, quantity in (
            ("CLEAN", custody.clean_quantity),
            ("DIRTY", custody.dirty_quantity),
        ):
            if quantity <= 0:
                continue
            source_id = f"{custody.pk}:{condition}"
            _, was_created = EmployeeSeparationClearanceItem.objects.get_or_create(
                clearance=clearance, source_type="LINEN_CUSTODY", source_id=source_id,
                defaults={
                    "category": "LINEN",
                    "description": f"{product_name} ({condition.lower()})",
                    "quantity": Decimal(quantity),
                    "unit": "pieces",
                    "source_snapshot": {
                        "custody_id": custody.pk,
                        "linen_item_id": custody.linen_item_id,
                        "condition": condition,
                        "quantity_at_snapshot": quantity,
                    },
                    "added_by": actor, "updated_by": actor,
                },
            )
            created += int(was_created)

    # Property passes still authorised or physically outside are not yet returned.
    from security.models import PropertyExitPass
    passes = PropertyExitPass.objects.filter(
        hotel_id=employee.hotel_id, staff_user_id=user_id,
        status__in=(PropertyExitPass.AUTHORIZED, PropertyExitPass.OUT),
    ).select_related("equipment_asset")
    for prop_pass in passes:
        _, was_created = EmployeeSeparationClearanceItem.objects.get_or_create(
            clearance=clearance, source_type="PROPERTY_EXIT_PASS", source_id=str(prop_pass.pk),
            defaults={
                "category": "EQUIPMENT" if prop_pass.item_is_equipment else "PROPERTY",
                "description": prop_pass.item_description,
                "quantity": Decimal(prop_pass.quantity),
                "unit": "units",
                "source_snapshot": {
                    "pass_number": prop_pass.pass_number,
                    "pass_type": prop_pass.pass_type,
                    "status": prop_pass.status,
                    "serial_number": prop_pass.serial_number,
                    "equipment_asset_id": prop_pass.equipment_asset_id,
                    "expected_return_date": prop_pass.expected_return_date.isoformat() if prop_pass.expected_return_date else None,
                },
                "added_by": actor, "updated_by": actor,
            },
        )
        created += int(was_created)

    # Housekeeping allocations are operational materials. Import only the
    # unconsumed/unconfirmed-returned balance, clearly labelled as such.
    from housekeeping.models import CleaningMaterialIssue
    issues = CleaningMaterialIssue.objects.filter(
        assignment__assigned_to_id=user_id,
        assignment__room__hotel_id=employee.hotel_id,
    ).select_related("product", "assignment__room")
    for issue in issues:
        used = issue.usages.aggregate(total=Sum("quantity"))["total"] or ZERO
        returned = issue.returns.filter(status="CONFIRMED").aggregate(total=Sum("quantity"))["total"] or ZERO
        remaining = max(Decimal(issue.quantity) - used - returned, ZERO)
        if remaining <= 0:
            continue
        _, was_created = EmployeeSeparationClearanceItem.objects.get_or_create(
            clearance=clearance, source_type="HK_MATERIAL_ISSUE", source_id=str(issue.pk),
            defaults={
                "category": "CONSUMABLE",
                "description": f"{issue.product.name} — Housekeeping allocation for Room {issue.assignment.room.room_number}",
                "quantity": remaining,
                "unit": issue.product.base_unit,
                "source_snapshot": {
                    "issue_id": issue.pk,
                    "assignment_id": issue.assignment_id,
                    "product_id": issue.product_id,
                    "issued_quantity": str(issue.quantity),
                    "consumed_quantity": str(used),
                    "confirmed_return_quantity": str(returned),
                    "balance_at_snapshot": str(remaining),
                },
                "added_by": actor, "updated_by": actor,
            },
        )
        created += int(was_created)

    return created
