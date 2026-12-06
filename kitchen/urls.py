from django.urls import path
from . import views
from . import reconciliation_views
from . import management_reconciliation_views
from . import adjustment_views
from . import event_views
from . import opening_stock_views

urlpatterns = [
    path("", views.kitchen_dashboard, name="kitchen_dashboard"),
    path("handover/", views.kitchen_handover_list, name="kitchen_handover_list"),
    path("handover/new/", views.kitchen_handover_create, name="kitchen_handover_create"),
    path("handover/<int:pk>/", views.kitchen_handover_detail, name="kitchen_handover_detail"),
    path("handover/<int:handover_pk>/reconcile/", reconciliation_views.kitchen_handover_reconciliation_open, name="kitchen_handover_reconciliation_open"),
    path("handover/reconciliation/<int:pk>/", reconciliation_views.kitchen_handover_reconciliation_detail, name="kitchen_handover_reconciliation_detail"),
    path("management/handover-reconciliations/", management_reconciliation_views.kitchen_handover_reconciliation_queue, name="kitchen_handover_reconciliation_queue"),
    path("management/handover-reconciliations/<int:pk>/", management_reconciliation_views.kitchen_handover_reconciliation_review, name="kitchen_handover_reconciliation_review"),
    path("management/handover-reconciliations/<int:pk>/adjust/<int:line_pk>/", adjustment_views.kitchen_handover_reconciliation_adjust, name="kitchen_handover_reconciliation_adjust"),
    path("storage-register/", views.kitchen_storage_register, name="kitchen_storage_register"),
    path("restricted-stock/", views.kitchen_restricted_stock, name="kitchen_restricted_stock"),
    path("food-sales/", views.kitchen_food_sales_report, name="kitchen_food_sales_report"),
    path("management-reports/", views.kitchen_management_report, name="kitchen_management_report"),
    path("management-reports/spoilage/", views.kitchen_spoilage_report, name="kitchen_spoilage_report"),
    path("management-reports/inventory/", views.kitchen_inventory_report, name="kitchen_inventory_report"),
    path("management-reports/inventory/<int:product_id>/<int:department_id>/", views.kitchen_inventory_product_detail, name="kitchen_inventory_product_detail"),
    path("management-reports/batch-profitability/", views.kitchen_batch_profitability_report, name="kitchen_batch_profitability_report"),
    path("management-reports/purchasing/", views.kitchen_purchasing_report, name="kitchen_purchasing_report"),

    # Ingredients
    path("stock/", views.kitchen_stock, name="kitchen_stock"),
    path("preparation/", views.kitchen_ingredient_preparation, name="kitchen_ingredient_preparation"),
    path("ingredients/", views.kitchen_ingredients, name="kitchen_ingredients"),
    path("opening-stock/", opening_stock_views.kitchen_opening_stock, name="kitchen_opening_stock"),
    path("spoilage/", views.kitchen_spoilage, name="kitchen_spoilage"),
    path("spoilage/<int:pk>/review/", views.kitchen_spoilage_review, name="kitchen_spoilage_review"),

    # Ingredient Requests
    path("ingredients/request/", views.kitchen_ingredient_request_create, name="kitchen_ingredient_request_create"),
    path("ingredients/requests/", views.kitchen_ingredient_requests, name="kitchen_ingredient_requests"),
    path("ingredients/request/<int:pk>/", views.kitchen_ingredient_request_detail, name="kitchen_ingredient_request_detail"),

    # Temporary redirect shim (can be removed later)
    path("ingredients/request/<int:pk>/receive/",views.kitchen_confirm_direct_ingredients,name="kitchen_confirm_direct_ingredients"),

    # Manager
    path("manager/ingredient-requests/",views.manager_ingredient_requests,name="manager_ingredient_requests"),

    # Production
    path("produce/quick/", views.kitchen_quick_production, name="kitchen_quick_production"),
    path("staff-food/", views.kitchen_staff_food, name="kitchen_staff_food"),
    path("events/<int:event_id>/ingredient-plan/", event_views.kitchen_event_ingredient_plan, name="kitchen_event_ingredient_plan"),
    path("recipe/<int:recipe_id>/ingredients/", views.recipe_ingredients_api, name="kitchen_recipe_ingredients_api"),

    # Recipes
    path("foods/", views.prepared_food_list, name="kitchen_food_list"),
    path("foods/<int:product_id>/recipe/", views.recipe_manage_for_food, name="kitchen_recipe_manage_for_food"),
    path("foods/<int:product_id>/combination/", views.meal_combination_setup, name="kitchen_meal_combination_setup"),
    path("recipes/<int:recipe_id>/versions/", views.recipe_version_history, name="kitchen_recipe_version_history"),
    path("recipes/<int:recipe_id>/versions/draft/", views.recipe_version_draft_create, name="kitchen_recipe_version_draft_create"),
    path("recipe-versions/<int:version_id>/items/<int:item_id>/update/", views.recipe_version_item_update, name="kitchen_recipe_version_item_update"),
    path("recipe-versions/<int:version_id>/items/add/", views.recipe_version_item_add, name="kitchen_recipe_version_item_add"),
    path("recipe-versions/<int:version_id>/items/<int:item_id>/remove/", views.recipe_version_item_remove, name="kitchen_recipe_version_item_remove"),
    path("recipe-versions/<int:version_id>/approve/", views.recipe_version_approve, name="kitchen_recipe_version_approve"),

    path("incoming-deliveries/", views.kitchen_incoming_deliveries, name="kitchen_incoming_deliveries"),
    path("urgent-purchase/new/", views.urgent_purchase_create, name="urgent_purchase_create"),
    path("urgent-purchases/history/", views.urgent_purchase_history, name="urgent_purchase_history"),
    path("urgent-purchases/review/", views.urgent_purchase_review, name="urgent_purchase_review"),
    path("urgent-purchases/<int:pk>/reconcile/", views.urgent_purchase_reconcile, name="urgent_purchase_reconcile"),
    path("direct-purchases/",views.direct_purchase_list,name="direct_purchase_list"),
    path("direct-purchase/<int:pk>/", views.direct_purchase_detail, name="direct_purchase_detail"),
    path("direct-purchase/<int:pk>/pay/", views.direct_purchase_pay, name="direct_purchase_pay"),
    path("direct-purchase/<int:pk>/receive/", views.direct_purchase_receive, name="direct_purchase_receive"),


    path("production/history/", views.production_history, name="kitchen_production_history"),
    path("production/transfers/", views.kitchen_restaurant_transfers, name="kitchen_restaurant_transfers"),
    path("production/transfers/<int:pk>/", views.kitchen_restaurant_transfer_detail, name="kitchen_restaurant_transfer_detail"),
    path("production/transfers/<int:pk>/receive/", views.kitchen_restaurant_transfer_receive, name="kitchen_restaurant_transfer_receive"),
    path("production/transfers/<int:pk>/reject/", views.kitchen_restaurant_transfer_reject, name="kitchen_restaurant_transfer_reject"),
    path("production/overrides/", views.production_override_queue, name="production_override_queue"),
    path("production/<int:pk>/override/approve/", views.production_override_approve, name="production_override_approve"),
    path("production/<int:pk>/override/reject/", views.production_override_reject, name="production_override_reject"),
    path("production/<int:pk>/", views.production_detail, name="kitchen_production_detail"),

    path("ticket/<int:ticket_id>/start/",views.kitchen_ticket_start,name="kitchen_ticket_start"),
    path("ticket/<int:ticket_id>/ready/",views.kitchen_ticket_ready,name="kitchen_ticket_ready"),
    path("ticket/<int:ticket_id>/served/",views.kitchen_ticket_served,name="kitchen_ticket_served"),


]
