from django.urls import path
from . import views

urlpatterns = [
    # Authentication
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),
    
    # POS
    path('', views.home, name='home'),
    path('pos/', views.pos_dashboard, name='pos_dashboard'),
    path('order/success/<int:order_id>/', views.order_success, name='order_success'),
    path('orders/', views.order_history, name='order_history'),
    path('admin/', views.admin_dashboard, name='admin_dashboard'),
    path('admin/employees/', views.employee_management, name='employee_management'),
    path('admin/employees/<int:employee_id>/position/', views.update_employee_position, name='update_employee_position'),
    path('admin/suppliers/', views.supplier_management, name='supplier_management'),
    path('admin/purchase-invoices/', views.purchase_invoice_management, name='purchase_invoice_management'),
    path('admin/purchase-invoices/create/', views.purchase_invoice_create, name='purchase_invoice_create'),
    path('admin/purchase-invoices/<int:invoice_id>/', views.purchase_invoice_detail, name='purchase_invoice_detail'),
    path(
        'admin/purchase-invoices/<int:invoice_id>/items/<int:item_id>/update/',
        views.update_purchase_invoice_item,
        name='update_purchase_invoice_item',
    ),
    path(
        'admin/purchase-invoices/<int:invoice_id>/payments/add/',
        views.add_purchase_invoice_payment,
        name='add_purchase_invoice_payment',
    ),
    path(
        'admin/purchase-invoices/<int:invoice_id>/payments/<int:payment_id>/cheque/',
        views.supplier_payment_cheque_image,
        name='supplier_payment_cheque_image',
    ),
    path('api/admin/purchase-invoice-products/', views.purchase_invoice_products, name='purchase_invoice_products'),
    path('api/pos/money-transactions/', views.pos_cash_transaction, name='pos_cash_transaction'),
    path('admin/ingredients/', views.ingredient_management, name='ingredient_management'),
    path('admin/ingredients/<int:ingredient_id>/update/', views.update_ingredient, name='update_ingredient'),
    path('admin/product-assignments/', views.product_assignments, name='product_assignments'),
    path('admin/product-assignments/<int:product_id>/', views.update_product_assignment, name='update_product_assignment'),
    path('admin/money-register/', views.money_register, name='money_register'),
    path('work/', views.worker_home, name='worker_home'),
    path('work/production/', views.record_production, name='record_production'),
    path('work/ingredients/', views.record_ingredients, name='record_ingredients'),
    path('work/operations/save/', views.save_operation_recipe, name='save_operation_recipe'),
    path('work/operations/register/', views.register_operation_run, name='register_operation_run'),
    path('todos/', views.employee_todos, name='employee_todos'),
    path('todos/<int:todo_id>/status/', views.update_todo_status, name='update_todo_status'),
    
    path('admin/stock-tracking/', views.stock_tracking, name='stock_tracking'),
    path('api/admin/stock-tracking/save/', views.save_stock_tracking, name='save_stock_tracking'),

    # Admin API endpoints
    path('api/admin/product/add/', views.add_product, name='add_product'),
    path('api/admin/product/edit/<int:product_id>/', views.edit_product, name='edit_product'),
    path('api/admin/product/delete/<int:product_id>/', views.delete_product, name='delete_product'),
    path('api/admin/product/toggle/<int:product_id>/', views.toggle_product_status, name='toggle_product_status'),
    path('api/admin/product/bulk-stock/', views.bulk_update_stock, name='bulk_update_stock'),
    
    # Cart API endpoints
    # path('api/cart/add/', views.add_to_cart, name='add_to_cart'),
    # path('api/cart/update-item/', views.update_cart_item, name='update_cart_item'),
    # path('api/cart/remove-item/', views.remove_cart_item, name='remove_cart_item'),
    # path('api/cart/pay/', views.process_payment, name='process_payment'),
    
    # Product API
    path('api/products/', views.get_products, name='get_products'),
    path('api/create-order/', views.create_order, name='create_order'),
    path('api/parse-voice-order/', views.parse_voice_order_view, name='parse_voice_order'),
]