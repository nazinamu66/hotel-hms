from django.urls import path

from . import views

urlpatterns = [
    path("operations/", views.salon_operations_dashboard, name="salon_operations_dashboard"),
    path("shifts/", views.salon_shift_list, name="salon_shift_list"),
    path("shifts/open/", views.salon_shift_open, name="salon_shift_open"),
    path("shifts/<int:shift_id>/", views.salon_shift_detail, name="salon_shift_detail"),
    path("shifts/<int:shift_id>/cash-handover/", views.salon_partial_cash_handover, name="salon_partial_cash_handover"),
    path("management/", views.salon_management_dashboard, name="salon_management_dashboard"),
    path("management/reports/", views.salon_reports, name="salon_reports"),
    path("orders/", views.salon_order_list, name="salon_order_list"),
    path("orders/<int:order_id>/", views.salon_order_detail, name="salon_order_detail"),
    path("management/services/", views.salon_service_catalogue, name="salon_service_catalogue"),
    path("management/discount-policy/", views.salon_discount_policy, name="salon_discount_policy"),
    path("", views.salon_pos, name="salon_pos"),
    path("orders/create/", views.salon_order_create, name="salon_order_create"),
    path("orders/<int:order_id>/checkout/", views.salon_checkout, name="salon_checkout"),
    path("orders/<int:order_id>/settle/", views.salon_order_settle, name="salon_order_settle"),
    path("orders/<int:order_id>/collect-payment/", views.salon_order_collect_payment, name="salon_order_collect_payment"),
    path("order-items/<int:order_item_id>/materials/", views.salon_order_record_materials, name="salon_order_record_materials"),
    path("orders/<int:order_id>/receipt/", views.salon_receipt, name="salon_receipt"),
    path("customers/lookup/", views.salon_customer_lookup, name="salon_customer_lookup"),
]
