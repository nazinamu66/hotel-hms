from django.urls import path

from billing import views


urlpatterns = [
    path("charge-corrections/", views.pos_charge_correction_list, name="pos_charge_correction_list"),
    path("charge-corrections/request/pos/<int:order_id>/", views.request_pos_charge_correction, name="request_pos_charge_correction"),
    path("charge-corrections/<int:request_id>/approve/", views.approve_pos_charge_correction, name="approve_pos_charge_correction"),
    path("charge-corrections/<int:request_id>/reject/", views.reject_pos_charge_correction, name="reject_pos_charge_correction"),
    path("charge-corrections/<int:request_id>/execute/", views.execute_pos_charge_correction_view, name="execute_pos_charge_correction"),
    path("refunds/kitchen/", views.kitchen_refund_queue, name="kitchen_refund_queue"),
    path("refunds/<int:request_id>/kitchen-confirm/", views.confirm_kitchen_refund_view, name="confirm_kitchen_refund"),
    path(
        "refunds/",
        views.refund_list,
        name="refund_list",
    ),
    path(
        "refunds/request/pos/<int:order_id>/",
        views.request_pos_refund,
        name="request_pos_refund",
    ),
    path(
        "refunds/request/charge/<int:charge_id>/",
        views.request_charge_refund,
        name="request_charge_refund",
    ),
    path(
        "refunds/<int:request_id>/approve/",
        views.approve_refund,
        name="approve_refund",
    ),
    path(
        "refunds/<int:request_id>/reject/",
        views.reject_refund,
        name="reject_refund",
    ),
    path(
        "refunds/<int:request_id>/execute/",
        views.execute_refund,
        name="execute_refund",
    ),
]
