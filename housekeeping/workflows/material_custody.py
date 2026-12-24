from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from accounts.services.access import can_manage_department
from inventory.models import Product, Stock, stock_out
from kitchen.models import PreparedIngredientStock, consume_prepared_ingredient

from housekeeping.models import (
    CleaningAssignment,
    CleaningMaterialIssue,
    CleaningMaterialReturn,
    CleaningMaterialUsage,
    StaffMaterialCustody,
    StaffMaterialCustodyLine,
    StaffMaterialCustodyReturn,
)


ZERO = Decimal("0.000")
ACTIVE_ASSIGNMENT_STATES = ("ASSIGNED", "IN_PROGRESS")
RETURNABLE_ASSIGNMENT_STATES = ("ASSIGNED", "IN_PROGRESS", "INSPECTION")
ALLOWED_USAGE_TYPES = ("INTERNAL", "CONSUMABLE")


def housekeeping_department_for(assignment):
    department = assignment.room.hotel.departments.filter(
        department_type="HOUSEKEEPING",
        is_active=True,
    ).first()
    if not department:
        raise ValidationError("No active Housekeeping department exists for this hotel.")
    return department


def validate_housekeeping_product(product, department):
    if not product.is_active:
        raise ValidationError("This product is inactive.")
    if product.hotel_id != department.hotel_id:
        raise ValidationError("This product belongs to another hotel.")
    if product.usage_type not in ALLOWED_USAGE_TYPES and not (
        product.usage_type == "RESALE"
        and (product.housekeeping_issue_eligible or product.is_guest_amenity)
    ):
        raise ValidationError(
            "Housekeeping can issue INTERNAL and CONSUMABLE products, plus "
            "RESALE products explicitly approved for Housekeeping. ASSET products are not permitted."
        )
    if not product.departments.filter(pk=department.pk).exists():
        raise PermissionDenied("Housekeeping is not authorized to use this product.")


def validate_positive_quantity(quantity):
    try:
        quantity = Decimal(str(quantity))
    except Exception as exc:
        raise ValidationError("Enter a valid quantity.") from exc
    if not quantity.is_finite() or quantity <= 0:
        raise ValidationError("Quantity must be greater than zero.")
    if quantity != quantity.quantize(Decimal("0.001")):
        raise ValidationError("Quantity supports a maximum of three decimal places.")
    return quantity


def validate_assignment_for_staff(assignment, user, allowed_states=ACTIVE_ASSIGNMENT_STATES):
    if assignment.assigned_to_id != user.pk:
        raise PermissionDenied("You can only manage materials for your own cleaning assignment.")
    if assignment.status not in allowed_states:
        raise ValidationError("This cleaning assignment is not open for material activity.")


def _sum_usage(issue):
    return issue.usages.aggregate(total=Sum("quantity"))["total"] or ZERO


def _sum_confirmed_returns(issue):
    return issue.returns.filter(status="CONFIRMED").aggregate(
        total=Sum("quantity")
    )["total"] or ZERO


def issue_remaining(issue):
    """Quantity still held by the assigned housekeeper on this issue line."""
    return max(issue.quantity - _sum_usage(issue) - _sum_confirmed_returns(issue), ZERO)


@transaction.atomic
def issue_material_to_assignment(*, assignment, product, quantity, issued_by):
    """Reserve department stock against one specific housekeeper assignment."""
    assignment = CleaningAssignment.objects.select_for_update().select_related(
        "room__hotel", "assigned_to"
    ).get(pk=assignment.pk)
    if assignment.status not in ACTIVE_ASSIGNMENT_STATES:
        raise ValidationError("Materials can only be issued to an active cleaning assignment.")

    department = housekeeping_department_for(assignment)
    if not can_manage_department(issued_by, department):
        raise PermissionDenied("Only Housekeeping management or an authorized department head can issue materials.")

    validate_housekeeping_product(product, department)
    quantity = validate_positive_quantity(quantity)

    if product.product_type == "HOUSEKEEPING" and product.requires_preparation:
        stock = PreparedIngredientStock.objects.select_for_update().filter(
            product=product, department=department
        ).first()
        if stock is None:
            raise ValidationError("This product has no prepared Housekeeping stock record.")
    else:
        stock = Stock.objects.select_for_update().filter(
            product=product, department=department
        ).first()
        if stock is None:
            raise ValidationError("This product has no Housekeeping stock record.")

    issued = CleaningMaterialIssue.objects.filter(
        product=product,
        assignment__room__hotel=assignment.room.hotel,
    ).aggregate(total=Sum("quantity"))["total"] or ZERO
    used = CleaningMaterialUsage.objects.filter(
        issue__product=product,
        issue__assignment__room__hotel=assignment.room.hotel,
    ).aggregate(total=Sum("quantity"))["total"] or ZERO
    returned = CleaningMaterialReturn.objects.filter(
        issue__product=product,
        issue__assignment__room__hotel=assignment.room.hotel,
        status="CONFIRMED",
    ).aggregate(total=Sum("quantity"))["total"] or ZERO

    reserved_custody = max(issued - used - returned, ZERO)
    available_to_issue = stock.quantity - reserved_custody
    if quantity > available_to_issue:
        raise ValidationError(
            f"Insufficient unallocated Housekeeping stock for {product.name}. "
            f"Available to issue: {max(available_to_issue, ZERO)} {product.portion_unit if product.product_type == 'HOUSEKEEPING' and product.requires_preparation else product.base_unit}."
        )

    return CleaningMaterialIssue.objects.create(
        assignment=assignment,
        product=product,
        quantity=quantity,
        issued_by=issued_by,
    )


@transaction.atomic
def consume_assigned_material(
    *,
    assignment,
    product,
    quantity,
    user,
    purpose="CLEANING",
    notes="",
    entered_quantity=None,
    entered_unit="",
):
    """Consume material from the housekeeper's assignment allocation, using FIFO stock costing."""
    assignment = CleaningAssignment.objects.select_for_update().select_related(
        "room__hotel"
    ).get(pk=assignment.pk)
    validate_assignment_for_staff(assignment, user)
    if purpose not in ("CLEANING", "ROOM_REPLENISHMENT"):
        raise ValidationError("Invalid material usage purpose.")

    department = housekeeping_department_for(assignment)
    validate_housekeeping_product(product, department)
    if purpose == "ROOM_REPLENISHMENT" and not product.is_guest_amenity:
        raise ValidationError(
            f"{product.name} is not classified as a Guest Room Amenity and cannot be recorded as room replenishment."
        )
    if purpose == "CLEANING" and product.is_guest_amenity:
        raise ValidationError(
            f"{product.name} is classified as a Guest Room Amenity and cannot be recorded as cleaning-material usage."
        )
    quantity = validate_positive_quantity(quantity)

    if product.product_type == "HOUSEKEEPING" and product.requires_preparation:
        stock = PreparedIngredientStock.objects.select_for_update().filter(
            product=product, department=department
        ).first()
    else:
        stock = Stock.objects.select_for_update().filter(
            product=product, department=department
        ).first()
    if stock is None or stock.quantity < quantity:
        unit = product.portion_unit if product.product_type == 'HOUSEKEEPING' and product.requires_preparation else product.base_unit
        raise ValidationError(
            f"Insufficient Housekeeping stock for {product.name} ({unit})."
        )

    issues = list(
        CleaningMaterialIssue.objects.select_for_update()
        .filter(assignment=assignment, product=product)
        .order_by("issued_at", "id")
    )
    remaining_by_issue = []
    total_custody = ZERO
    for issue in issues:
        pending_return = issue.returns.filter(status="PENDING").aggregate(
            total=Sum("quantity")
        )["total"] or ZERO
        remaining = max(issue_remaining(issue) - pending_return, ZERO)
        if remaining > 0:
            remaining_by_issue.append((issue, remaining))
            total_custody += remaining

    staff_lines = list(
        StaffMaterialCustodyLine.objects.select_for_update()
        .filter(custody__staff=assignment.assigned_to, custody__hotel=assignment.room.hotel,
                custody__status="ACCEPTED", product=product)
        .order_by("custody__accepted_at", "id")
    )
    remaining_by_staff_line = []
    for line in staff_lines:
        pending_return = line.returns.filter(status="PENDING").aggregate(
            total=Sum("quantity")
        )["total"] or ZERO
        remaining = max(staff_custody_line_remaining(line) - pending_return, ZERO)
        if remaining > 0:
            remaining_by_staff_line.append((line, remaining))
            total_custody += remaining

    if quantity > total_custody:
        raise ValidationError(
            f"You have only {total_custody} {product.portion_unit if product.product_type == 'HOUSEKEEPING' and product.requires_preparation else product.base_unit} of {product.name} "
            "issued to you for this room."
        )

    # The existing stock_out service deducts physical department stock and consumes
    # the department's FIFO layers atomically. This is deliberately immediate.
    if product.product_type == "HOUSEKEEPING" and product.requires_preparation:
        stock_result = consume_prepared_ingredient(
            product=product, department=department, portion_quantity=quantity,
            user=user, reference=f"HK-MATERIAL-ASSIGNMENT-{assignment.pk}",
        )
    else:
        stock_result = stock_out(
            product=product, department=department, quantity=quantity, user=user,
            reason=(
                f"Housekeeping {purpose.lower().replace('_', ' ')} "
                f"Room {assignment.room.room_number}"
            ),
            reference=f"HK-MATERIAL-ASSIGNMENT-{assignment.pk}",
        )

    left_to_allocate = quantity
    usages = []
    for issue, balance in remaining_by_issue:
        if left_to_allocate <= 0:
            break
        allocated = min(balance, left_to_allocate)
        usages.append(CleaningMaterialUsage.objects.create(
            assignment=assignment,
            product=product,
            issue=issue,
            quantity=allocated,
            purpose=purpose,
            notes=notes,
            recorded_by=user,
            entered_quantity=entered_quantity,
            entered_unit=entered_unit,
        ))
        left_to_allocate -= allocated
    for line, balance in remaining_by_staff_line:
        if left_to_allocate <= 0:
            break
        allocated = min(balance, left_to_allocate)
        usages.append(CleaningMaterialUsage.objects.create(
            assignment=assignment,
            product=product,
            staff_custody_line=line,
            quantity=allocated,
            purpose=purpose,
            notes=notes,
            recorded_by=user,
            entered_quantity=entered_quantity,
            entered_unit=entered_unit,
        ))
        left_to_allocate -= allocated

    # Post the same FIFO cost used by the physical stock deduction. Because
    # this function is atomic, a failed journal post rolls back stock, cost
    # layers, movement, and usage records together.
    from accounting.services.postings.housekeeping import (
        post_housekeeping_material_consumption,
    )
    post_housekeeping_material_consumption(
        assignment=assignment,
        product=product,
        purpose=purpose,
        stock_result=stock_result,
        user=user,
    )

    return usages


@transaction.atomic
def request_unused_material_return(
    *, issue, quantity, returned_by, notes="", entered_quantity=None, entered_unit=""
):
    issue = CleaningMaterialIssue.objects.select_for_update().select_related(
        "assignment__room__hotel", "product"
    ).get(pk=issue.pk)
    validate_assignment_for_staff(
        issue.assignment,
        returned_by,
        allowed_states=RETURNABLE_ASSIGNMENT_STATES,
    )
    quantity = validate_positive_quantity(quantity)

    already_pending = issue.returns.filter(status="PENDING").aggregate(
        total=Sum("quantity")
    )["total"] or ZERO
    available_to_return = issue_remaining(issue) - already_pending
    if quantity > available_to_return:
        raise ValidationError(
            f"Only {max(available_to_return, ZERO)} {issue.product.portion_unit if issue.product.product_type == 'HOUSEKEEPING' and issue.product.requires_preparation else issue.product.base_unit} "
            f"of {issue.product.name} can be submitted for return."
        )

    return CleaningMaterialReturn.objects.create(
        issue=issue,
        quantity=quantity,
        returned_by=returned_by,
        notes=notes,
        entered_quantity=entered_quantity,
        entered_unit=entered_unit,
    )


@transaction.atomic
def confirm_unused_material_return(*, material_return, confirmed_by):
    material_return = CleaningMaterialReturn.objects.select_for_update().select_related(
        "issue__assignment__room__hotel", "issue__product"
    ).get(pk=material_return.pk)
    department = housekeeping_department_for(material_return.issue.assignment)
    if not can_manage_department(confirmed_by, department):
        raise PermissionDenied("Only Housekeeping management or an authorized department head can confirm returns.")
    if material_return.status != "PENDING":
        raise ValidationError("Only pending material returns can be confirmed.")

    issue = CleaningMaterialIssue.objects.select_for_update().get(
        pk=material_return.issue_id
    )
    total_confirmed = issue.returns.filter(status="CONFIRMED").aggregate(
        total=Sum("quantity")
    )["total"] or ZERO
    total_used = issue.usages.aggregate(total=Sum("quantity"))["total"] or ZERO
    if total_used + total_confirmed + material_return.quantity > issue.quantity:
        raise ValidationError("This return exceeds the unused quantity remaining on the issue.")

    material_return.status = "CONFIRMED"
    material_return.confirmed_by = confirmed_by
    material_return.confirmed_at = timezone.now()
    material_return.save(update_fields=("status", "confirmed_by", "confirmed_at"))
    return material_return


@transaction.atomic
def reject_unused_material_return(*, material_return, rejected_by, notes=""):
    material_return = CleaningMaterialReturn.objects.select_for_update().select_related(
        "issue__assignment__room__hotel"
    ).get(pk=material_return.pk)
    department = housekeeping_department_for(material_return.issue.assignment)
    if not can_manage_department(rejected_by, department):
        raise PermissionDenied("Only Housekeeping management or an authorized department head can reject returns.")
    if material_return.status != "PENDING":
        raise ValidationError("Only pending material returns can be rejected.")

    material_return.status = "REJECTED"
    material_return.confirmed_by = rejected_by
    material_return.confirmed_at = timezone.now()
    if notes:
        material_return.notes = notes
    material_return.save(update_fields=("status", "confirmed_by", "confirmed_at", "notes"))
    return material_return

def staff_custody_line_remaining(line):
    used = line.usages.aggregate(total=Sum("quantity"))["total"] or ZERO
    returned = line.returns.filter(status="CONFIRMED").aggregate(total=Sum("quantity"))["total"] or ZERO
    return max(line.quantity - used - returned, ZERO)


@transaction.atomic
def create_staff_material_custody(*, hotel, staff, items, issued_by, notes=""):
    department = hotel.departments.filter(department_type="HOUSEKEEPING", is_active=True).first()
    if not department:
        raise ValidationError("No active Housekeeping department exists for this hotel.")
    if not can_manage_department(issued_by, department):
        raise PermissionDenied("Only Housekeeping management can issue staff custody.")
    if staff.role != "HOUSEKEEPING" or staff.department_id != department.pk or not staff.is_active:
        raise ValidationError("Select an active Housekeeping staff member in this hotel.")
    normalized = {}
    for item in items:
        product, raw_quantity = item[0], item[1]
        unit = item[2] if len(item) > 2 and item[2] else (
            product.portion_unit if product.product_type == "HOUSEKEEPING" and product.requires_preparation
            else (product.operational_unit_name or product.base_unit)
        )
        validate_housekeeping_product(product, department)
        entered = validate_positive_quantity(raw_quantity)
        prepared = product.product_type == "HOUSEKEEPING" and product.requires_preparation
        if prepared:
            expected_unit = product.portion_unit
            quantity = entered
        elif product.operational_unit_name and product.operational_units_per_base_unit:
            expected_unit = product.operational_unit_name
            if unit == expected_unit:
                quantity = validate_positive_quantity(product.from_operational_unit(entered))
            elif unit == product.base_unit:
                quantity = entered
            else:
                raise ValidationError(f"Choose {expected_unit} or {product.base_unit} for {product.name}.")
        else:
            expected_unit = product.base_unit
            if unit != expected_unit:
                raise ValidationError(f"Use {expected_unit} for {product.name}.")
            quantity = entered
        previous = normalized.get(product.pk)
        if previous:
            old_product, old_base, old_display, old_unit = previous
            if old_unit != unit:
                raise ValidationError(f"Choose one unit for each product ({product.name}).")
            normalized[product.pk] = (product, old_base + quantity, old_display + entered, unit)
        else:
            normalized[product.pk] = (product, quantity, entered, unit)
    if not normalized:
        raise ValidationError("Add at least one stock item.")

    for product, quantity, display_quantity, display_unit in normalized.values():
        if product.product_type == "HOUSEKEEPING" and product.requires_preparation:
            stock = PreparedIngredientStock.objects.select_for_update().filter(product=product, department=department).first()
        else:
            stock = Stock.objects.select_for_update().filter(product=product, department=department).first()
        if stock is None:
            raise ValidationError(f"No Housekeeping stock record exists for {product.name}.")
        old_issued = CleaningMaterialIssue.objects.filter(product=product, assignment__room__hotel=hotel).aggregate(total=Sum("quantity"))["total"] or ZERO
        old_used = CleaningMaterialUsage.objects.filter(issue__product=product, issue__assignment__room__hotel=hotel).aggregate(total=Sum("quantity"))["total"] or ZERO
        old_returned = CleaningMaterialReturn.objects.filter(issue__product=product, issue__assignment__room__hotel=hotel, status="CONFIRMED").aggregate(total=Sum("quantity"))["total"] or ZERO
        staff_issued = StaffMaterialCustodyLine.objects.filter(product=product, custody__hotel=hotel, custody__status__in=("PENDING", "ACCEPTED")).aggregate(total=Sum("quantity"))["total"] or ZERO
        staff_used = CleaningMaterialUsage.objects.filter(staff_custody_line__product=product, staff_custody_line__custody__hotel=hotel).aggregate(total=Sum("quantity"))["total"] or ZERO
        staff_returned = StaffMaterialCustodyReturn.objects.filter(line__product=product, line__custody__hotel=hotel, status="CONFIRMED").aggregate(total=Sum("quantity"))["total"] or ZERO
        reserved = max(old_issued - old_used - old_returned, ZERO) + max(staff_issued - staff_used - staff_returned, ZERO)
        available = stock.quantity - reserved
        if quantity > available:
            if product.product_type == "HOUSEKEEPING" and product.requires_preparation:
                available_display = max(available, ZERO)
                unit = product.portion_unit
            elif product.operational_unit_name and product.operational_units_per_base_unit:
                available_display = product.to_operational_unit(max(available, ZERO))
                unit = product.operational_unit_name
            else:
                available_display = max(available, ZERO)
                unit = product.base_unit
            raise ValidationError(
                f"Insufficient unallocated stock for {product.name}. "
                f"Available: {available_display} {unit}."
            )
    # Issuance is immediate: there is no separate staff acceptance step.
    issued_at = timezone.now()
    custody = StaffMaterialCustody.objects.create(
        hotel=hotel, staff=staff, issued_by=issued_by, notes=notes,
        status="ACCEPTED", accepted_by=staff, accepted_at=issued_at,
    )
    StaffMaterialCustodyLine.objects.bulk_create([
        StaffMaterialCustodyLine(
            custody=custody, product=product, quantity=quantity,
            issued_quantity=display_quantity,
            issued_unit=display_unit,
            issued_units_per_base_unit=(
                product.operational_units_per_base_unit
                if product.operational_unit_name and display_unit == product.operational_unit_name
                else None
            ),
        )
        for product, quantity, display_quantity, display_unit in normalized.values()
    ])
    return custody


@transaction.atomic
def accept_staff_material_custody(*, custody, accepted_by):
    custody = StaffMaterialCustody.objects.select_for_update().get(pk=custody.pk)
    if custody.staff_id != accepted_by.pk:
        raise PermissionDenied("Only the selected staff member can accept this custody.")
    if custody.status != "PENDING":
        raise ValidationError("Only pending custody can be accepted.")
    custody.status, custody.accepted_by, custody.accepted_at = "ACCEPTED", accepted_by, timezone.now()
    custody.save(update_fields=("status", "accepted_by", "accepted_at"))
    return custody


@transaction.atomic
def cancel_staff_material_custody(*, custody, cancelled_by):
    custody = StaffMaterialCustody.objects.select_for_update().select_related("hotel").get(pk=custody.pk)
    department = custody.hotel.departments.filter(department_type="HOUSEKEEPING", is_active=True).first()
    if not department or not can_manage_department(cancelled_by, department):
        raise PermissionDenied("Only Housekeeping management can cancel a custody handover.")
    if custody.status != "ACCEPTED":
        raise ValidationError("Only an active staff custody can be cancelled.")
    if CleaningMaterialUsage.objects.filter(staff_custody_line__custody=custody).exists():
        raise ValidationError("This custody has already been used and cannot be cancelled.")
    if StaffMaterialCustodyReturn.objects.filter(line__custody=custody).exists():
        raise ValidationError("This custody has return activity and cannot be cancelled.")
    custody.status, custody.cancelled_by, custody.cancelled_at = "CANCELLED", cancelled_by, timezone.now()
    custody.save(update_fields=("status", "cancelled_by", "cancelled_at"))
    return custody


@transaction.atomic
def request_staff_material_return(*, line, quantity, returned_by, notes="", entered_quantity=None, entered_unit=""):
    line = StaffMaterialCustodyLine.objects.select_for_update().select_related("custody", "product").get(pk=line.pk)
    if line.custody.staff_id != returned_by.pk:
        raise PermissionDenied("You can only return materials issued to you.")
    if line.custody.status != "ACCEPTED":
        raise ValidationError("Only accepted custody can be returned.")
    quantity = validate_positive_quantity(quantity)
    pending = line.returns.filter(status="PENDING").aggregate(total=Sum("quantity"))["total"] or ZERO
    available = staff_custody_line_remaining(line) - pending
    if quantity > available:
        if line.issued_units_per_base_unit and line.issued_unit:
            available_display = max(available, ZERO) * line.issued_units_per_base_unit
            display_unit = line.issued_unit
        else:
            available_display = line.product.to_operational_unit(max(available, ZERO))
            display_unit = line.issued_unit or line.product.base_unit
        raise ValidationError(
            f"Only {available_display} {display_unit} is available to return."
        )
    return StaffMaterialCustodyReturn.objects.create(
        line=line, quantity=quantity, returned_by=returned_by, notes=notes,
        entered_quantity=entered_quantity, entered_unit=entered_unit,
    )


@transaction.atomic
def process_staff_material_return(*, material_return, processed_by, action, notes=""):
    material_return = StaffMaterialCustodyReturn.objects.select_for_update().select_related("line__custody__hotel").get(pk=material_return.pk)
    department = material_return.line.custody.hotel.departments.filter(department_type="HOUSEKEEPING", is_active=True).first()
    if not department or not can_manage_department(processed_by, department):
        raise PermissionDenied("Only Housekeeping management can process staff returns.")
    if material_return.status != "PENDING":
        raise ValidationError("Only pending returns can be processed.")
    if action not in ("confirm", "reject"):
        raise ValidationError("Choose confirm or reject.")
    material_return.status = "CONFIRMED" if action == "confirm" else "REJECTED"
    material_return.confirmed_by, material_return.confirmed_at = processed_by, timezone.now()
    if notes:
        material_return.notes = notes
    material_return.save(update_fields=("status", "confirmed_by", "confirmed_at", "notes"))
    return material_return
