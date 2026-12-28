from django.urls import path

from .views import (
    dashboard,
    cleaning_history,
    assign_room,
    reassign_cleaning_assignment,
    lost_found_create,
    lost_found_list,
    start_cleaning,
    extend_cleaning_time,
    finish_cleaning,
    approve_cleaning,
    inspect_cleaning,
    lost_found_claim,
    lost_found_dispose,
    cleaning_material_add,
    cleaning_material_custody,
    housekeeping_material_returns,
    housekeeping_staff_material_custody,
    housekeeping_stock,
    housekeeping_stock_item_custody,
    housekeeping_stock_workspace,
    housekeeping_stock_movements,
    housekeeping_linen_requests,
    send_linen_to_laundry,
    housekeeping_linen_movements,
    cleaning_linen_check,
    request_laundry_linen,
    housekeeping_linen_request_queue,
    reassign_housekeeping_linen,
)
from inventory.views import (
    department_request_stock,
    department_stock_requests,
    department_incoming_pos,
)
urlpatterns = [

    # Dashboard
    path(
        "",
        dashboard,
        name="housekeeping_dashboard",
    ),

    

    # Cleaning history
    path(
        "history/",
        cleaning_history,
        name="housekeeping_cleaning_history",
    ),

    path(
        "cleaning/<int:assignment_id>/materials/",
        cleaning_material_add,
        name="housekeeping_cleaning_materials",
    ),
    path(
        "cleaning/<int:assignment_id>/material-custody/",
        cleaning_material_custody,
        name="housekeeping_material_custody",
    ),
    path(
        "stock/staff-custody/",
        housekeeping_staff_material_custody,
        name="housekeeping_staff_material_custody",
    ),
    path(
        "stock/material-returns/",
        housekeeping_material_returns,
        name="housekeeping_material_returns",
    ),

    # Assignment
    path(
        "rooms/<int:room_id>/assign/",
        assign_room,
        name="housekeeping_assign_room",
    ),
    path(
        "cleaning/<int:assignment_id>/reassign/",
        reassign_cleaning_assignment,
        name="housekeeping_reassign_cleaning_assignment",
    ),

    # Cleaning lifecycle
    path("cleaning/<int:assignment_id>/extend-time/", extend_cleaning_time, name="housekeeping_extend_cleaning_time"),
    path(
        "rooms/<int:room_id>/start-cleaning/",
        start_cleaning,
        name="housekeeping_start_cleaning",
    ),

    path(
        "rooms/<int:room_id>/finish-cleaning/",
        finish_cleaning,
        name="housekeeping_finish_cleaning",
    ),

    path(
        "rooms/<int:room_id>/approve-cleaning/",
        approve_cleaning,
        name="housekeeping_approve_cleaning",
    ),

    path(
        "rooms/<int:room_id>/inspect-cleaning/",
        inspect_cleaning,
        name="housekeeping_inspect_cleaning",
    ),

    # Lost & Found
    path(
        "lost-found/",
        lost_found_list,
        name="housekeeping_lost_found",
    ),

    path(
        "lost-found/create/",
        lost_found_create,
        name="housekeeping_lost_found_create",
    ),

    path(
        "lost-found/<int:item_id>/claim/",
        lost_found_claim,
        name="housekeeping_lost_found_claim",
    ),

    path(
        "lost-found/<int:item_id>/dispose/",
        lost_found_dispose,
        name="housekeeping_lost_found_dispose",
    ),

    # ============================================================
    # HOUSEKEEPING STOCK
    # ============================================================

    path(
        "stock/workspace/",
        housekeeping_stock_workspace,
        name="housekeeping_stock_workspace",
    ),

    path(
        "stock/request/",
        department_request_stock,
        name="housekeeping_request_stock",
    ),

    path(
        "stock/requests/",
        department_stock_requests,
        name="housekeeping_stock_requests",
    ),

    path(
        "stock/incoming/",
        department_incoming_pos,
        name="housekeeping_incoming_pos",
    ),
    path(
        "stock/",
        housekeeping_stock,
        name="housekeeping_stock",
    ),
    path(
        "stock/<int:product_id>/staff-custody/",
        housekeeping_stock_item_custody,
        name="housekeeping_stock_item_custody",
    ),
    path(
        "stock/movements/",
        housekeeping_stock_movements,
        name="housekeeping_stock_movements",
    ),

    # ============================================================
    # LINEN
    # ============================================================

    path(
        "linen/request-laundry/",
        request_laundry_linen,
        name="housekeeping_request_laundry",
    ),

    path(
        "linen/requests/",
        housekeeping_linen_requests,
        name="housekeeping_linen_requests",
    ),

    path(
        "linen/head-requests/",
        housekeeping_linen_request_queue,
        name="housekeeping_linen_request_queue",
    ),

    path(
        "linen/send-to-laundry/",
        send_linen_to_laundry,
        name="housekeeping_send_linen_to_laundry",
    ),

    path(
        "linen/reassign/",
        reassign_housekeeping_linen,
        name="housekeeping_linen_reassign",
    ),

    path(
        "linen/movements/",
        housekeeping_linen_movements,
        name="housekeeping_linen_movements",
    ),

    path(
        "cleaning/<int:assignment_id>/linen/",
        cleaning_linen_check,
        name="housekeeping_cleaning_linen",
    ),

]