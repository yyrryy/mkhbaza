from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.contrib.auth.decorators import login_required
from django.contrib.auth import authenticate, login, logout
from django.db import transaction
from django.db.models import Q, Sum, F
from django.http import (
    FileResponse, HttpResponseBadRequest, HttpResponseForbidden, HttpResponseNotFound, JsonResponse,
)
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from django.core.cache import cache
from django.utils import timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import json
import base64
import mimetypes
import os
from PIL import Image
from io import BytesIO
from .models import (
    Product, Category, Order, OrderItem, InventoryLog, DailyStock, Employee,
    MoneyTransaction, Supplier, Todo, Ingredient, IngredientLog, PurchaseInvoice,
    PurchaseInvoiceItem, Supplierpayment, Operation, OperationIngredient, OperationRun,
)
from .voice_order import parse_voice_order
from datetime import timedelta, datetime
from .forms import (
    EmployeeCreateForm,
    EmployeePositionForm,
    MoneyTransactionForm,
    OrderForm,
    SupplierForm,
    IngredientForm,
    ProductAssignmentForm,
    PurchaseInvoiceForm,
    PurchaseInvoiceItemForm,
    SupplierpaymentForm,
    TodoForm,
)


def _can_manage_employees(user):
    return user.is_staff or not Employee.objects.filter(user=user).exists()


def _can_record_pos_cash(user):
    return (
        _can_manage_employees(user)
        or Employee.objects.filter(user=user, position='Cashier').exists()
    )


def _can_manage_todos(user):
    return (
        _can_manage_employees(user)
        or Employee.objects.filter(user=user, position='Cashier').exists()
    )


def _is_cashier(user):
    return Employee.objects.filter(user=user, position='Cashier').exists()


@login_required
def pos_dashboard(request):
    """Main POS interface - Optimized for mobile"""
    can_manage_todos = _can_manage_todos(request.user)
    is_cashier = _is_cashier(request.user)
    can_record_pos_cash = _can_record_pos_cash(request.user)

    if request.method == 'POST':
        if not can_manage_todos:
            return HttpResponseForbidden()
        todo_form = TodoForm(request.POST)
        if todo_form.is_valid():
            todo = todo_form.save(commit=False)
            todo.created_by = request.user
            todo.save()
            return redirect(f'{reverse("pos_dashboard")}?tab=tasks')
    else:
        todo_form = TodoForm()

    active_pos_tab = request.GET.get('tab', 'cash-out')
    if active_pos_tab in ('cash-in', 'cash-out') and not can_record_pos_cash:
        active_pos_tab = 'products'
    elif active_pos_tab == 'tasks' and not can_manage_todos:
        active_pos_tab = 'products'
    elif active_pos_tab not in ('products', 'cash-in', 'cash-out', 'tasks'):
        active_pos_tab = 'products'
    if todo_form.errors:
        active_pos_tab = 'tasks'

    # Get cached products for faster loading
    products = cache.get('pos_products')
    if not products:
        products = Product.objects.filter(is_active=True).select_related('category')
        cache.set('pos_products', products, 60)  # Cache for 1 minute
    
    categories = Category.objects.filter(is_active=True)

    incoming_form = MoneyTransactionForm(initial={'transaction_type': 'in'})
    outgoing_form = MoneyTransactionForm(initial={'transaction_type': 'out'})
    for prefix, form in (('in', incoming_form), ('out', outgoing_form)):
        for field_name, field in form.fields.items():
            field.widget.attrs['id'] = f'id_{prefix}_{field_name}'

    pos_todos = Todo.objects.select_related('assigned_to', 'assigned_to__user', 'created_by')
    if not can_manage_todos:
        pos_todos = pos_todos.filter(assigned_to__user=request.user)
    pos_todos = pos_todos.order_by('-created_at')

    cash_outs_today = MoneyTransaction.objects.none()
    cash_out_total_today = Decimal('0.00')
    if can_record_pos_cash:
        cash_outs_today = (
            MoneyTransaction.objects.filter(
                transaction_type='out',
                created_at__date=timezone.localdate(),
            )
            .select_related('destination_employee', 'destination_supplier')
            .order_by('-created_at')
        )
        cash_out_total_today = cash_outs_today.aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
    
    context = {
        'products': products,
        'categories': categories,
        'page_title': 'POS Dashboard',
        'can_record_pos_cash': can_record_pos_cash,
        'active_pos_tab': active_pos_tab,
        'incoming_form': incoming_form,
        'outgoing_form': outgoing_form,
        'active_tab': 'in',
        'todo_form': todo_form,
        'todo_status_choices': Todo.STATUS_CHOICES,
        'can_manage_todos': can_manage_todos,
        'is_cashier': is_cashier,
        'has_todo_employees': Employee.objects.exists(),
        'pos_todos': pos_todos,
        'cash_outs_today': cash_outs_today,
        'cash_out_total_today': cash_out_total_today,
    }
    return render(request, 'pos/pos4.html', context)
    # return render(request, 'pos/dashboard.html', context)

@login_required
def get_products(request):
    """API endpoint for getting products - Fast and filtered"""
    search = request.GET.get('search', '')
    category_id = request.GET.get('category', '')
    
    queryset = Product.objects.filter(is_active=True).select_related('category')
    
    if search:
        queryset = queryset.filter(
            Q(name__icontains=search) | 
            Q(sku__icontains=search) |
            Q(barcode__icontains=search)
        )
    
    if category_id:
        queryset = queryset.filter(category_id=category_id)
    
    products = list(queryset.values(
        'id', 'name', 'price', 'stock_quantity', 'unit', 'sku',
        'category__name', 'image'
    ))
    
    return JsonResponse({'products': products}, safe=False)

@login_required
@csrf_exempt
@require_http_methods(["POST"])
@transaction.atomic
def create_order(request):
    """Create order with inventory management - Optimized for speed"""
    try:
        data = json.loads(request.body)
        items = data.get('items', [])
        customer_name = data.get('customer_name', '')
        customer_phone = data.get('customer_phone', '')
        payment_method = data.get('payment_method', 'cash')
        paid_amount = Decimal(str(data.get('paid_amount', 0)))
        
        if not items:
            return JsonResponse({'error': 'No items in order'}, status=400)
        
        # Create order
        order = Order.objects.create(
            user=request.user if request.user.is_authenticated else None,
            customer_name=customer_name,
            customer_phone=customer_phone,
            payment_method=payment_method,
            paid_amount=paid_amount,
            status='pending'
        )
        
        subtotal = Decimal('0.00')
        order_items = []
        
        # Process items with bulk operations for speed
        for item_data in items:
            product_id = item_data.get('product_id')
            quantity = int(item_data.get('quantity', 1))
            
            product = Product.objects.select_for_update().get(id=product_id)
            
            # Check stock
            if product.stock_quantity < quantity:
                # Rollback entire transaction
                raise ValueError(f"Not enough stock for {product.name}")
            
            # Create order item
            unit_price = product.price
            total_price = quantity * unit_price
            subtotal += total_price
            
            order_item = OrderItem(
                order=order,
                product=product,
                quantity=quantity,
                unit_price=unit_price,
                total_price=total_price
            )
            order_items.append(order_item)
            
            # Update inventory
            previous_quantity = product.stock_quantity
            product.stock_quantity = F('stock_quantity') - quantity
            product.save()
            
            # Log inventory change
            InventoryLog.objects.create(
                product=product,
                quantity_change=-quantity,
                previous_quantity=previous_quantity,
                new_quantity=previous_quantity - quantity,
                reason=f"Order #{order.order_number}",
                user=request.user if request.user.is_authenticated else None
            )
        
        # Bulk create order items for performance
        OrderItem.objects.bulk_create(order_items)
        
        # Update order totals
        order.subtotal = subtotal
        order.tax = subtotal * Decimal('0.00')  # 0% tax for bakery
        order.total = subtotal - order.discount
        order.change_amount = paid_amount - order.total
        
        if paid_amount >= order.total:
            order.status = 'paid'
            order.paid_at = timezone.now()
        
        order.save()
        
        # Clear cache
        cache.delete('pos_products')
        
        return JsonResponse({
            'success': True,
            'order_id': order.id,
            'order_number': order.order_number,
            'total': str(order.total),
            'change': str(order.change_amount),
            'status': order.status
        })
        
    except ValueError as e:
        return JsonResponse({'error': str(e)}, status=400)
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)


@login_required
@require_http_methods(["POST"])
def parse_voice_order_view(request):
    """Parse a cashier's transcript into catalog items without changing the cart or stock."""
    try:
        data = json.loads(request.body)
        transcript = str(data.get('transcript', '')).strip()
        if not transcript:
            return JsonResponse({'error': 'Transcript is required'}, status=400)

        products = Product.objects.filter(is_active=True).only(
            'id', 'name', 'price', 'stock_quantity'
        )
        return JsonResponse(parse_voice_order(transcript, products))
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        return JsonResponse({'error': str(exc)}, status=400)

@login_required
def order_success(request, order_id):
    """Order success page with receipt"""
    order = get_object_or_404(Order, id=order_id)
    return render(request, 'pos/order_success.html', {'order': order})

@login_required
def order_history(request):
    """View order history"""
    orders = Order.objects.select_related('user').prefetch_related('items__product').order_by('-created_at')[:50]
    context = {'orders': orders}
    return render(request, 'pos/order_history.html', context)

@login_required
def get_order_details(request, order_id):
    """Get order details for receipt or editing"""
    order = get_object_or_404(Order, id=order_id)
    items = order.items.select_related('product').all()
    
    data = {
        'order_number': order.order_number,
        'created_at': order.created_at.strftime('%Y-%m-%d %H:%M'),
        'customer_name': order.customer_name,
        'items': [{
            'name': item.product.name,
            'quantity': item.quantity,
            'unit_price': str(item.unit_price),
            'total_price': str(item.total_price),
        } for item in items],
        'subtotal': str(order.subtotal),
        'tax': str(order.tax),
        'discount': str(order.discount),
        'total': str(order.total),
        'paid_amount': str(order.paid_amount),
        'change_amount': str(order.change_amount),
        'status': order.status,
        'payment_method': order.payment_method,
    }
    
    return JsonResponse(data)

# Authentication Views
def login_view(request):
    if request.user.is_authenticated:
        return redirect(_home_for(request.user))
    if request.method == 'POST':
        username = request.POST.get('username')
        password = request.POST.get('password')
        user = authenticate(request, username=username, password=password)
        if user is not None:
            login(request, user)
            return redirect(_home_for(user))
        else:
            return render(request, 'pos/login.html', {'error': 'Invalid credentials'})
    return render(request, 'pos/login.html')

def logout_view(request):
    logout(request)
    return redirect('login')


def _parse_report_date(value):
    try:
        return datetime.strptime(value, '%Y-%m-%d').date()
    except (TypeError, ValueError):
        return timezone.localdate()


@login_required
def admin_dashboard(request):
    """Reports landing page for managers and administrators."""
    report_date = _parse_report_date(request.GET.get('date'))
    daily_transactions = MoneyTransaction.objects.filter(created_at__date=report_date)
    money_totals = daily_transactions.aggregate(
        money_in=Sum('amount', filter=Q(transaction_type='in')),
        money_out=Sum('amount', filter=Q(transaction_type='out')),
    )
    money_in = money_totals['money_in'] or Decimal('0.00')
    money_out = money_totals['money_out'] or Decimal('0.00')
    low_stock_products = Product.objects.filter(
        is_active=True,
        is_inventory=True,
        stock_quantity__lte=F('low_stock_threshold'),
    ).select_related('category').order_by('stock_quantity', 'name')
    low_stock_ingredients = Ingredient.objects.filter(
        quantity__lte=F('low_stock_threshold'),
    ).order_by('quantity', 'name')
    today = timezone.localdate()
    cheques_due_soon = Supplierpayment.objects.filter(
        payment_method='cheque',
        due_date__gte=today,
        due_date__lte=today + timedelta(days=2),
    ).select_related('invoice__supplier').order_by('due_date', 'invoice__supplier__name')
    production_entries = DailyStock.objects.filter(
        date=report_date,
        produced__gt=0,
    ).select_related('product').order_by('-produced', 'product__name')
    remaining_entries = DailyStock.objects.filter(
        date=report_date,
    ).select_related('product').order_by('product__name')
    previous_week_remaining = {
        entry.product_id: entry.remaining
        for entry in DailyStock.objects.filter(
            date=report_date - timedelta(days=7),
        )
    }
    estimated_revenue = Decimal('0.00')
    for entry in production_entries:
        entry.estimated_revenue = Decimal(str(entry.produced)) * entry.product.price
        estimated_revenue += entry.estimated_revenue
    for entry in remaining_entries:
        entry.remaining_last_week = previous_week_remaining.get(entry.product_id)
        entry.remaining_difference = (
            entry.remaining - entry.remaining_last_week
            if entry.remaining_last_week is not None else None
        )
        entry.remaining_difference_abs = (
            abs(entry.remaining_difference)
            if entry.remaining_difference is not None else None
        )

    context = {
        'page_title': 'Rapports',
        'report_date': report_date,
        'money_in': money_in,
        'money_out': money_out,
        'balance': money_in - money_out,
        'estimated_revenue': estimated_revenue,
        'production_entries': production_entries,
        'remaining_entries': remaining_entries,
        'remaining_comparison_date': report_date - timedelta(days=7),
        'low_stock_products': low_stock_products,
        'low_stock_ingredients': low_stock_ingredients,
        'cheques_due_soon': cheques_due_soon,
        'low_stock_count': low_stock_products.count() + low_stock_ingredients.count(),
        'cheques_due_count': cheques_due_soon.count(),
        'recent_transactions': daily_transactions.select_related(
            'created_by', 'destination_employee', 'destination_supplier',
        )[:5],
        'employees': Employee.objects.order_by('name'),
        'can_manage_employees': _can_manage_employees(request.user),
        'can_manage_suppliers': _can_manage_employees(request.user),
        'can_manage_register': _can_manage_employees(request.user),
    }
    return render(request, 'pos/admin_dashboard.html', context)


@login_required
def employee_management(request):
    if not _can_manage_employees(request.user):
        return HttpResponseForbidden()

    if request.method == 'POST':
        form = EmployeeCreateForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                user = form.save()
                Employee.objects.create(
                    user=user,
                    name=form.cleaned_data['name'],
                    position=form.cleaned_data['position'],
                    salary=form.cleaned_data['salary'],
                    is_weekly_paiment=form.cleaned_data['is_weekly_paiment'],
                )
            return redirect('employee_management')
    else:
        form = EmployeeCreateForm()

    employees = Employee.objects.select_related('user').all()
    for employee in employees:
        employee.position_form = EmployeePositionForm(instance=employee)
    return render(request, 'pos/employees.html', {'form': form, 'employees': employees})


@login_required
@require_http_methods(["POST"])
def update_employee_position(request, employee_id):
    if not _can_manage_employees(request.user):
        return HttpResponseForbidden()

    employee = get_object_or_404(Employee, pk=employee_id)
    form = EmployeePositionForm(request.POST, instance=employee)
    if not form.is_valid():
        return HttpResponseBadRequest('Select a valid employee position.')

    form.save()
    return redirect('employee_management')


@login_required
def supplier_management(request):
    if not _can_manage_employees(request.user):
        return HttpResponseForbidden()

    if request.method == 'POST':
        form = SupplierForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('supplier_management')
    else:
        form = SupplierForm()

    suppliers = Supplier.objects.all()
    return render(request, 'pos/suppliers.html', {'form': form, 'suppliers': suppliers})


@login_required
def purchase_invoice_management(request):
    if not _can_manage_employees(request.user):
        return HttpResponseForbidden()

    invoices = PurchaseInvoice.objects.select_related('supplier', 'created_by').prefetch_related(
        'items__product', 'items__ingredient'
    )[:20]
    return render(request, 'pos/purchase_invoices.html', {'invoices': invoices})


@login_required
def purchase_invoice_create(request):
    if not _can_manage_employees(request.user):
        return HttpResponseForbidden()

    form = PurchaseInvoiceForm(
        request.POST or None,
        initial={'invoice_date': timezone.localdate()},
    )
    payment_requested = bool(request.POST.get('amount', '').strip())
    payment_form = SupplierpaymentForm(
        request.POST if payment_requested else None,
        request.FILES if payment_requested else None,
        initial={'payment_date': timezone.localdate(), 'payment_method': 'cash'},
    )
    if request.method == 'POST' and form.is_valid():
        supplier = form.cleaned_data['supplier']
        product_quantities = {}
        unit_costs = {'product': {}, 'ingredient': {}}
        ingredient_quantities = {}
        for key, value in request.POST.items():
            if not str(value).strip():
                continue
            if key.startswith('quantity_product_'):
                item_type = 'product'
                item_id = key.removeprefix('quantity_product_')
            elif key.startswith('quantity_ingredient_'):
                item_type = 'ingredient'
                item_id = key.removeprefix('quantity_ingredient_')
            else:
                continue
            try:
                quantity = int(value) if item_type == 'product' else Decimal(str(value))
            except (TypeError, ValueError, InvalidOperation):
                form.add_error(None, 'Enter valid quantities for products and ingredients.')
                break
            if quantity < 0:
                form.add_error(None, 'Quantities cannot be negative.')
                break
            if quantity:
                if not item_id.isdigit():
                    form.add_error(None, f'Invalid {item_type} quantity.')
                    break
                quantities = product_quantities if item_type == 'product' else ingredient_quantities
                quantities[item_id] = quantity

        if not product_quantities and not ingredient_quantities and not form.errors:
            form.add_error(None, 'Enter a quantity for at least one product or ingredient.')

        for key, value in request.POST.items():
            if not str(value).strip():
                continue
            if key.startswith('unit_cost_product_'):
                item_type = 'product'
                item_id = key.removeprefix('unit_cost_product_')
            elif key.startswith('unit_cost_ingredient_'):
                item_type = 'ingredient'
                item_id = key.removeprefix('unit_cost_ingredient_')
            else:
                continue
            try:
                unit_cost = Decimal(str(value))
            except (TypeError, ValueError, InvalidOperation):
                form.add_error(None, 'Enter valid item costs.')
                break
            if not unit_cost.is_finite() or unit_cost > Decimal('99999999.99'):
                form.add_error(None, 'Enter a valid item cost with no more than two decimals.')
                break
            if unit_cost < 0:
                form.add_error(None, 'Item costs cannot be negative.')
                break
            if unit_cost.as_tuple().exponent < -2:
                form.add_error(None, 'Item costs cannot have more than two decimals.')
                break
            if not item_id.isdigit():
                form.add_error(None, 'Invalid item cost.')
                break
            unit_costs[item_type][item_id] = unit_cost

        if payment_requested and not payment_form.is_valid():
            form.add_error(None, 'Correct the payment details or leave the payment amount blank.')

        if not form.errors:
            with transaction.atomic():
                products = Product.objects.select_for_update().filter(
                    suppliers=supplier,
                    pk__in=product_quantities,
                    is_active=True,
                )
                products_by_id = {str(product.pk): product for product in products}
                ingredients = Ingredient.objects.select_for_update().filter(
                    suppliers=supplier,
                    pk__in=ingredient_quantities,
                )
                ingredients_by_id = {str(ingredient.pk): ingredient for ingredient in ingredients}
                if len(products_by_id) != len(product_quantities):
                    form.add_error(None, 'One or more selected products are not assigned to this supplier.')
                if len(ingredients_by_id) != len(ingredient_quantities):
                    form.add_error(None, 'One or more selected ingredients are not assigned to this supplier.')
                if form.errors:
                    return render(request, 'pos/purchase_invoice_create.html', {
                        'form': form,
                        'payment_form': payment_form,
                    })
                total = sum(
                    (
                        (
                            unit_costs['product'].get(product_id, products_by_id[product_id].cost)
                            * quantity
                        ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                        for product_id, quantity in product_quantities.items()
                    ),
                    Decimal('0.00'),
                )
                total += sum(
                    (
                        (
                            unit_costs['ingredient'].get(ingredient_id, Decimal('0.00'))
                            * quantity
                        ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                        for ingredient_id, quantity in ingredient_quantities.items()
                    ),
                    Decimal('0.00'),
                )
                if payment_requested and payment_form.cleaned_data['amount'] > total:
                    payment_form.add_error(
                        'amount', 'Payment cannot exceed the invoice total.'
                    )
                    return render(request, 'pos/purchase_invoice_create.html', {
                        'form': form,
                        'payment_form': payment_form,
                    }, status=400)
                invoice = form.save(commit=False)
                invoice.created_by = request.user
                invoice.total = total
                invoice.save()
                for product_id, quantity in product_quantities.items():
                    product = products_by_id[product_id]
                    unit_cost = unit_costs['product'].get(product_id, product.cost)
                    line_total = (unit_cost * quantity).quantize(
                        Decimal('0.01'), rounding=ROUND_HALF_UP
                    )
                    PurchaseInvoiceItem.objects.create(
                        invoice=invoice,
                        product=product,
                        quantity=quantity,
                        unit_cost=unit_cost,
                        total=line_total,
                    )
                    previous_quantity = product.stock_quantity
                    product.stock_quantity = previous_quantity + quantity
                    product.save(update_fields=['stock_quantity', 'updated_at'])
                    InventoryLog.objects.create(
                        product=product,
                        quantity_change=quantity,
                        previous_quantity=previous_quantity,
                        new_quantity=product.stock_quantity,
                        reason=f'Purchase invoice {invoice.invoice_number or invoice.pk}',
                        user=request.user,
                    )
                for ingredient_id, quantity in ingredient_quantities.items():
                    ingredient = ingredients_by_id[ingredient_id]
                    unit_cost = unit_costs['ingredient'].get(
                        ingredient_id, Decimal('0.00')
                    )
                    line_total = (unit_cost * quantity).quantize(
                        Decimal('0.01'), rounding=ROUND_HALF_UP
                    )
                    PurchaseInvoiceItem.objects.create(
                        invoice=invoice,
                        ingredient=ingredient,
                        quantity=quantity,
                        unit_cost=unit_cost,
                        total=line_total,
                    )
                    ingredient.quantity += float(quantity)
                    ingredient.save(update_fields=['quantity'])
                    IngredientLog.objects.create(
                        ingredient=ingredient,
                        change=float(quantity),
                        user=request.user,
                    )
                if payment_requested:
                    payment = payment_form.save(commit=False)
                    payment.invoice = invoice
                    payment.created_by = request.user
                    payment.save()
                    if payment.payment_method == 'cash':
                        MoneyTransaction.objects.create(
                            transaction_type='out',
                            amount=payment.amount,
                            category='Supplier payment',
                            description=(
                                f"Supplier payment for invoice "
                                f"{invoice.invoice_number or invoice.pk}"
                            ),
                            destination_supplier=invoice.supplier,
                            created_by=request.user,
                        )
            cache.delete('pos_products')
            return redirect('purchase_invoice_management')

    return render(request, 'pos/purchase_invoice_create.html', {
        'form': form,
        'payment_form': payment_form,
    })


def _render_purchase_invoice_detail(
    request, invoice_id, *, item_form=None, edit_item_id=None, payment_form=None, status=200
):
    invoice = get_object_or_404(
        PurchaseInvoice.objects.select_related('supplier', 'created_by').prefetch_related(
            'items__product', 'items__ingredient', 'payments__created_by'
        ),
        pk=invoice_id,
    )
    paid_total = invoice.payments.aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
    return render(request, 'pos/purchase_invoice_detail.html', {
        'invoice': invoice,
        'paid_total': paid_total,
        'balance_due': invoice.total - paid_total,
        'item_form': item_form,
        'edit_item_id': edit_item_id,
        'payment_form': payment_form or SupplierpaymentForm(
            initial={'payment_date': timezone.localdate(), 'payment_method': 'cash'}
        ),
    }, status=status)


@login_required
def purchase_invoice_detail(request, invoice_id):
    if not _can_manage_employees(request.user):
        return HttpResponseForbidden()

    return _render_purchase_invoice_detail(request, invoice_id)


@login_required
@require_http_methods(["POST"])
def update_purchase_invoice_item(request, invoice_id, item_id):
    if not _can_manage_employees(request.user):
        return HttpResponseForbidden()

    with transaction.atomic():
        invoice = get_object_or_404(
            PurchaseInvoice.objects.select_for_update(), pk=invoice_id
        )
        item = get_object_or_404(
            PurchaseInvoiceItem.objects.select_for_update().select_related(
                'product', 'ingredient'
            ),
            pk=item_id,
            invoice=invoice,
        )
        old_quantity = item.quantity
        form = PurchaseInvoiceItemForm(request.POST, instance=item)
        item_form_id = f'invoice-item-form-{item.pk}'
        for field in form.fields.values():
            field.widget.attrs['form'] = item_form_id
        if form.is_valid():
            updated_item = form.save(commit=False)
            updated_item.total = (updated_item.quantity * updated_item.unit_cost).quantize(
                Decimal('0.01')
            )

            if item.product_id:
                product = Product.objects.select_for_update().get(pk=item.product_id)
                quantity_change = updated_item.quantity - old_quantity
                new_stock = product.stock_quantity + int(quantity_change)
                if new_stock < 0:
                    form.add_error('quantity', 'This change would make product stock negative.')
                else:
                    updated_item.save()
                    if quantity_change:
                        previous_quantity = product.stock_quantity
                        product.stock_quantity = new_stock
                        product.save(update_fields=['stock_quantity', 'updated_at'])
                        InventoryLog.objects.create(
                            product=product,
                            quantity_change=int(quantity_change),
                            previous_quantity=previous_quantity,
                            new_quantity=new_stock,
                            reason=f'Purchase invoice {invoice.invoice_number or invoice.pk} edited',
                            user=request.user,
                        )
            else:
                ingredient = Ingredient.objects.select_for_update().get(pk=item.ingredient_id)
                quantity_change = updated_item.quantity - old_quantity
                new_quantity = ingredient.quantity + float(quantity_change)
                if new_quantity < 0:
                    form.add_error('quantity', 'This change would make ingredient stock negative.')
                else:
                    updated_item.save()
                    if quantity_change:
                        ingredient.quantity = new_quantity
                        ingredient.save(update_fields=['quantity'])
                        IngredientLog.objects.create(
                            ingredient=ingredient,
                            change=float(quantity_change),
                            user=request.user,
                        )

            if not form.errors:
                invoice.total = invoice.items.aggregate(total=Sum('total'))['total'] or Decimal('0.00')
                invoice.save(update_fields=['total'])
                cache.delete('pos_products')
                return redirect('purchase_invoice_detail', invoice_id=invoice.pk)

    return _render_purchase_invoice_detail(
        request, invoice_id, item_form=form, edit_item_id=item_id, status=400
    )


@login_required
@require_http_methods(["POST"])
def add_purchase_invoice_payment(request, invoice_id):
    if not _can_manage_employees(request.user):
        return HttpResponseForbidden()

    with transaction.atomic():
        invoice = get_object_or_404(
            PurchaseInvoice.objects.select_for_update(), pk=invoice_id
        )
        form = SupplierpaymentForm(request.POST, request.FILES)
        if form.is_valid():
            paid_total = invoice.payments.aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
            balance_due = invoice.total - paid_total
            if form.cleaned_data['amount'] > balance_due:
                form.add_error('amount', 'Payment cannot exceed the remaining invoice balance.')
            else:
                payment = form.save(commit=False)
                payment.invoice = invoice
                payment.created_by = request.user
                payment.save()
                if payment.payment_method == 'cash':
                    MoneyTransaction.objects.create(
                        transaction_type='out',
                        amount=payment.amount,
                        category='Supplier payment',
                        description=(
                            f"Supplier payment for invoice "
                            f"{invoice.invoice_number or invoice.pk}"
                        ),
                        destination_supplier=invoice.supplier,
                        created_by=request.user,
                    )
                return redirect('purchase_invoice_detail', invoice_id=invoice.pk)

    return _render_purchase_invoice_detail(
        request, invoice_id, payment_form=form, status=400
    )


@login_required
def supplier_payment_cheque_image(request, invoice_id, payment_id):
    if not _can_manage_employees(request.user):
        return HttpResponseForbidden()

    payment = get_object_or_404(
        Supplierpayment.objects.select_related('invoice'),
        pk=payment_id,
        invoice_id=invoice_id,
    )
    if not payment.cheque_image:
        return HttpResponseNotFound('This payment has no cheque image.')

    response = FileResponse(
        payment.cheque_image.open('rb'),
        content_type=mimetypes.guess_type(payment.cheque_image.name)[0] or 'application/octet-stream',
    )
    response['X-Content-Type-Options'] = 'nosniff'
    return response


@login_required
def purchase_invoice_products(request):
    if not _can_manage_employees(request.user):
        return JsonResponse({'error': 'Forbidden'}, status=403)
    supplier_id = request.GET.get('supplier_id')
    if not supplier_id:
        return JsonResponse({'products': [], 'ingredients': []})
    products = Product.objects.filter(
        suppliers__id=supplier_id,
        is_active=True,
    ).order_by('name')
    ingredients = Ingredient.objects.filter(
        suppliers__id=supplier_id,
    ).order_by('name')
    latest_product_costs = {}
    for product_id, unit_cost in PurchaseInvoiceItem.objects.filter(
        product__in=products
    ).order_by('product_id', '-invoice__created_at', '-pk').values_list(
        'product_id', 'unit_cost'
    ):
        latest_product_costs.setdefault(product_id, unit_cost)

    latest_ingredient_costs = {}
    for ingredient_id, unit_cost in PurchaseInvoiceItem.objects.filter(
        ingredient__in=ingredients
    ).order_by('ingredient_id', '-invoice__created_at', '-pk').values_list(
        'ingredient_id', 'unit_cost'
    ):
        latest_ingredient_costs.setdefault(ingredient_id, unit_cost)

    return JsonResponse({
        'products': [
            {
                'id': product.pk,
                'name': product.name,
                'unit': product.get_unit_display(),
                'cost': str(latest_product_costs.get(product.pk, product.cost)),
            }
            for product in products
        ],
        'ingredients': [
            {
                'id': ingredient.pk,
                'name': ingredient.name,
                'unit': ingredient.unit,
                'cost': str(latest_ingredient_costs.get(ingredient.pk, Decimal('0.00'))),
            }
            for ingredient in ingredients
        ],
    })


@login_required
def money_register(request):
    if not _can_manage_employees(request.user):
        return HttpResponseForbidden()

    incoming_form = MoneyTransactionForm(initial={'transaction_type': 'in'})
    outgoing_form = MoneyTransactionForm(initial={'transaction_type': 'out'})
    active_tab = 'in'
    if request.method == 'POST':
        form = MoneyTransactionForm(request.POST)
        active_tab = 'out' if request.POST.get('transaction_type') == 'out' else 'in'
        if form.is_valid():
            transaction_entry = form.save(commit=False)
            transaction_entry.created_by = request.user
            transaction_entry.save()
            return redirect('money_register')
        if active_tab == 'out':
            outgoing_form = form
        else:
            incoming_form = form

    report_date = _parse_report_date(request.GET.get('date'))
    transactions = MoneyTransaction.objects.filter(
        created_at__date=report_date,
    ).select_related('created_by')
    transactions = transactions.select_related('destination_employee', 'destination_supplier')
    totals = transactions.aggregate(
        money_in=Sum('amount', filter=Q(transaction_type='in')),
        money_out=Sum('amount', filter=Q(transaction_type='out')),
    )
    money_in = totals['money_in'] or Decimal('0.00')
    money_out = totals['money_out'] or Decimal('0.00')
    return render(request, 'pos/money_register.html', {
        'incoming_form': incoming_form,
        'outgoing_form': outgoing_form,
        'transactions': transactions,
        'money_in': money_in,
        'money_out': money_out,
        'balance': money_in - money_out,
        'report_date': report_date,
        'active_tab': active_tab,
    })


@login_required
@require_http_methods(["POST"])
def pos_cash_transaction(request):
    if not _can_record_pos_cash(request.user):
        return HttpResponseForbidden()

    form = MoneyTransactionForm(request.POST, require_outgoing_destination=False)
    if not form.is_valid():
        return JsonResponse({'errors': form.errors.get_json_data()}, status=400)

    transaction_entry = form.save(commit=False)
    transaction_entry.created_by = request.user
    transaction_entry.save()
    return JsonResponse({'success': True})


@login_required
def employee_todos(request):
    can_manage_todos = _can_manage_todos(request.user)

    if request.method == 'POST':
        if not can_manage_todos:
            return HttpResponseForbidden()
        form = TodoForm(request.POST)
        if form.is_valid():
            todo = form.save(commit=False)
            todo.created_by = request.user
            todo.save()
            return redirect('employee_todos')
    else:
        form = TodoForm()

    todos = Todo.objects.select_related('assigned_to', 'assigned_to__user', 'created_by')
    if not can_manage_todos:
        todos = todos.filter(assigned_to__user=request.user)
    todos = todos.order_by('-created_at')

    return render(request, 'pos/employee_todos.html', {
        'form': form,
        'todos': todos,
        'can_create_todos': can_manage_todos,
        'is_cashier': _is_cashier(request.user),
        'has_employees': Employee.objects.exists(),
        'status_choices': Todo.STATUS_CHOICES,
    })


@login_required
@require_http_methods(["POST"])
def update_todo_status(request, todo_id):
    todos = Todo.objects.all()
    if not _can_manage_todos(request.user):
        todos = todos.filter(assigned_to__user=request.user)
    todo = get_object_or_404(todos, id=todo_id)
    status = request.POST.get('status')
    if status not in dict(Todo.STATUS_CHOICES):
        return HttpResponseBadRequest('Invalid todo status.')

    todo.status = status
    todo.save(update_fields=['status', 'updated_at'])
    if request.POST.get('from_pos') == '1':
        return redirect(f'{reverse("pos_dashboard")}?tab=tasks')
    return redirect('employee_todos')


@login_required
@csrf_exempt
@require_http_methods(["POST"])
def add_product(request):
    """Add a new product with image support (including camera capture)"""
    try:
        # Handle form data (for image upload)
        if request.content_type and 'multipart/form-data' in request.content_type:
            data = request.POST
            image_file = request.FILES.get('image')
        else:
            # Handle JSON data
            data = json.loads(request.body)
            image_file = None
            # Check if image is sent as base64 (from camera)
            image_data = data.get('image_data')
            if image_data:
                image_file = decode_base64_image(image_data)
        
        # Get or create category
        category_name = data.get('category', '').strip()
        if category_name:
            category, _ = Category.objects.get_or_create(
                name=category_name,
                defaults={'is_active': True}
            )
        else:
            return JsonResponse({'error': 'Category is required'}, status=400)
        
        # Create product
        product = Product.objects.create(
            name=data.get('name', '').strip(),
            category=category,
            sku=data.get('sku', '').strip() or f"SKU{Product.objects.count() + 1:04d}",
            price=Decimal(str(data.get('price', 0))),
            cost=Decimal(str(data.get('cost', 0))),
            stock_quantity=int(data.get('stock', 0)),
            low_stock_threshold=int(data.get('low_stock_threshold', 5)),
            unit=data.get('unit', 'piece'),
            is_active=_to_bool(data.get('is_active', True)),
            tray_size=int(data['tray_size']) if str(data.get('tray_size', '')).strip() else None,
        )
        _set_product_assignees(product, data)
        
        # Save image if provided
        if image_file:
            # Validate and optimize image
            try:
                img = Image.open(image_file)
                # Convert to RGB if necessary
                if img.mode in ('RGBA', 'LA', 'P'):
                    img = img.convert('RGB')
                # Resize if too large (max 800x800)
                if img.width > 800 or img.height > 800:
                    img.thumbnail((800, 800), Image.Resampling.LANCZOS)
                # Save to bytes
                img_io = BytesIO()
                img.save(img_io, format='JPEG', quality=85, optimize=True)
                img_io.seek(0)
                # Create a new file object with optimized image
                from django.core.files.uploadedfile import SimpleUploadedFile
                filename = f"{product.sku}_{product.id}.jpg"
                optimized_file = SimpleUploadedFile(filename, img_io.read(), content_type='image/jpeg')
                product.image.save(filename, optimized_file, save=True)
            except Exception as e:
                # If image processing fails, try to save original
                try:
                    product.image.save(image_file.name, image_file, save=True)
                except:
                    pass
        
        # Clear cache
        cache.delete('pos_products')
        
        return JsonResponse({
            'success': True,
            'product': {
                'id': product.id,
                'name': product.name,
                'category': product.category.name,
                'price': str(product.price),
                'stock': product.stock_quantity,
                'sku': product.sku,
                'tray_size': product.tray_size,
                'image_url': product.image.url if product.image else None,
            }
        })
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)

@login_required
@csrf_exempt
@require_http_methods(["POST"])
def edit_product(request, product_id):
    """Edit an existing product with image support (including camera capture)"""
    try:
        product = get_object_or_404(Product, id=product_id)
        
        # Handle form data (for image upload)
        if request.content_type and 'multipart/form-data' in request.content_type:
            data = request.POST
            image_file = request.FILES.get('image')
        else:
            # Handle JSON data
            data = json.loads(request.body)
            image_file = None
            # Check if image is sent as base64 (from camera)
            image_data = data.get('image_data')
            if image_data:
                image_file = decode_base64_image(image_data)
        
        # Update category if changed
        category_name = data.get('category', '').strip()
        if category_name:
            category, _ = Category.objects.get_or_create(
                name=category_name,
                defaults={'is_active': True}
            )
            product.category = category
        
        # Update fields
        product.name = data.get('name', product.name).strip()
        product.sku = data.get('sku', product.sku).strip()
        product.price = Decimal(str(data.get('price', product.price)))
        product.cost = Decimal(str(data.get('cost', product.cost)))
        product.stock_quantity = int(data.get('stock', product.stock_quantity))
        product.low_stock_threshold = int(data.get('low_stock_threshold', product.low_stock_threshold))
        product.unit = data.get('unit', product.unit)
        product.is_active = _to_bool(data.get('is_active', product.is_active))
        if 'tray_size' in data:
            tray_size = str(data.get('tray_size', '')).strip()
            product.tray_size = int(tray_size) if tray_size else None
        
        # Handle image
        remove_image = data.get('remove_image', False)
        if remove_image:
            # Delete existing image
            if product.image:
                product.image.delete(save=False)
            product.image = None
        elif image_file:
            # Delete old image if exists
            if product.image:
                product.image.delete(save=False)
            # Save and optimize new image
            try:
                img = Image.open(image_file)
                # Convert to RGB if necessary
                if img.mode in ('RGBA', 'LA', 'P'):
                    img = img.convert('RGB')
                # Resize if too large (max 800x800)
                if img.width > 800 or img.height > 800:
                    img.thumbnail((800, 800), Image.Resampling.LANCZOS)
                # Save to bytes
                img_io = BytesIO()
                img.save(img_io, format='JPEG', quality=85, optimize=True)
                img_io.seek(0)
                # Create a new file object with optimized image
                from django.core.files.uploadedfile import SimpleUploadedFile
                filename = f"{product.sku}_{product.id}.jpg"
                optimized_file = SimpleUploadedFile(filename, img_io.read(), content_type='image/jpeg')
                product.image.save(filename, optimized_file, save=True)
            except Exception as e:
                # If image processing fails, try to save original
                try:
                    product.image.save(image_file.name, image_file, save=True)
                except:
                    pass
        
        product.save()
        _set_product_assignees(product, data)
        
        # Clear cache
        cache.delete('pos_products')
        
        return JsonResponse({
            'success': True,
            'product': {
                'id': product.id,
                'name': product.name,
                'category': product.category.name,
                'price': str(product.price),
                'stock': product.stock_quantity,
                'sku': product.sku,
                'tray_size': product.tray_size,
                'image_url': product.image.url if product.image else None,
            }
        })
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)

def _to_bool(value):
    if isinstance(value, str):
        return value.strip().lower() in ('true', '1', 't', 'on', 'yes')
    return bool(value)


def _set_product_assignees(product, data):
    """Replace the product's assigned employees when the client sent the field."""
    if 'assigned_to' not in data and 'assigned_to_submitted' not in data:
        return
    ids = data.getlist('assigned_to') if hasattr(data, 'getlist') else data.get('assigned_to', [])
    ids = [int(i) for i in ids if str(i).strip()]
    product.assigned_to.set(Employee.objects.filter(id__in=ids))


def decode_base64_image(image_data):
    """Decode base64 image data to a file object"""
    try:
        # Check if it's a data URL
        if 'base64' in image_data:
            # Split the data URL
            format, imgstr = image_data.split(';base64,')
            ext = format.split('/')[-1]
            # Decode base64
            img_data = base64.b64decode(imgstr)
            # Create a file-like object
            from django.core.files.uploadedfile import SimpleUploadedFile
            return SimpleUploadedFile(f'product.{ext}', img_data, content_type=f'image/{ext}')
        else:
            # Try to decode as is
            img_data = base64.b64decode(image_data)
            from django.core.files.uploadedfile import SimpleUploadedFile
            return SimpleUploadedFile('product.jpg', img_data, content_type='image/jpeg')
    except Exception as e:
        raise ValueError(f'Invalid base64 image data: {str(e)}')
@login_required
@csrf_exempt
@require_http_methods(["POST"])
def delete_product(request, product_id):
    """Delete a product"""
    try:
        product = get_object_or_404(Product, id=product_id)
        product.delete()
        
        # Clear cache
        cache.delete('pos_products')
        
        return JsonResponse({'success': True})
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)

@login_required
@csrf_exempt
@require_http_methods(["POST"])
def toggle_product_status(request, product_id):
    """Toggle product active/inactive status"""
    try:
        product = get_object_or_404(Product, id=product_id)
        product.is_active = not product.is_active
        product.save()
        
        # Clear cache
        cache.delete('pos_products')
        
        return JsonResponse({
            'success': True,
            'is_active': product.is_active
        })
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)

@login_required
@csrf_exempt
@require_http_methods(["POST"])
def bulk_update_stock(request):
    """Bulk update stock quantities"""
    try:
        data = json.loads(request.body)
        updates = data.get('updates', [])
        
        for update in updates:
            product_id = update.get('product_id')
            quantity = int(update.get('quantity', 0))
            
            product = get_object_or_404(Product, id=product_id)
            product.stock_quantity = quantity
            product.save()
        
        # Clear cache
        cache.delete('pos_products')
        
        return JsonResponse({'success': True, 'updated': len(updates)})
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=500)

@login_required
def stock_tracking(request):
    """Register daily production and remaining stock, compared with the same weekday last week"""
    today = timezone.localdate()
    try:
        day = datetime.strptime(request.GET.get('date', ''), '%Y-%m-%d').date()
    except ValueError:
        day = today
    last_week = day - timedelta(days=7)

    records = {(r.product_id, r.date): r for r in DailyStock.objects.filter(date__in=[day, last_week])}
    products = Product.objects.filter(is_active=True).select_related('category').order_by('category__name', 'name')

    rows = []
    for p in products:
        cur, prev = records.get((p.id, day)), records.get((p.id, last_week))
        row = {
            'product': p,
            # Unsaved today: production defaults to the product's actual stock
            'produced': cur.produced if cur else None,
            'remaining': cur.remaining if cur else None,
            'produced_prev': prev.produced if prev else None,
            'remaining_prev': prev.remaining if prev else None,
        }
        row['produced_diff'] = row['produced'] - row['produced_prev'] if row['produced'] is not None and prev else None
        row['remaining_diff'] = row['remaining'] - row['remaining_prev'] if cur and prev else None
        rows.append(row)

    return render(request, 'pos/stock_tracking.html', {
        'rows': rows,
        'day': day,
        'last_week': last_week,
        'prev_day': day - timedelta(days=1),
        'next_day': day + timedelta(days=1) if day < today else None,
        'page_title': 'Daily Stock',
    })


@login_required
@require_http_methods(["POST"])
def save_stock_tracking(request):
    """Save produced/remaining quantities for a given day"""
    try:
        data = json.loads(request.body)
        day = datetime.strptime(data.get('date', ''), '%Y-%m-%d').date()
        saved = 0
        with transaction.atomic():
            for e in data.get('entries', []):
                produced, remaining = e.get('produced'), e.get('remaining')
                if produced in (None, '') and remaining in (None, ''):
                    continue
                product = get_object_or_404(Product, id=e.get('product_id'))
                DailyStock.objects.update_or_create(
                    product=product, date=day,
                    defaults={
                        'produced': float(produced or 0),
                        'remaining': float(remaining or 0),
                        'user': request.user,
                    },
                )
                saved += 1
        return JsonResponse({'success': True, 'saved': saved})
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=400)


# Role-based routing
POS_POSITIONS = {'cashier', 'sales assistant'}


def _home_for(user):
    if user.is_staff or user.is_superuser:
        return 'admin_dashboard'
    employee = Employee.objects.filter(user=user).first()
    if employee and employee.position.strip().lower() in POS_POSITIONS:
        return 'pos_dashboard'
    return 'worker_home'


def home(request):
    if request.user.is_authenticated:
        return redirect(_home_for(request.user))
    return redirect('login')


@login_required
def worker_home(request):
    return render(request, 'pos/worker_home.html', _worker_home_context(request))


def _worker_home_context(
    request,
    *,
    active_tab=None,
    operation_form_values=None,
    operation_form_error=None,
    operation_run_values=None,
    operation_run_error=None,
):
    today = timezone.localdate()
    employee = Employee.objects.filter(user=request.user).first()
    todos = Todo.objects.filter(assigned_to=employee).exclude(status='completed') if employee else Todo.objects.none()
    products = Product.objects.filter(is_active=True, assigned_to=employee).order_by('name') if employee else Product.objects.none()
    produced = {d.product_id: d.produced for d in DailyStock.objects.filter(date=today)}
    for p in products:
        p.produced_today = produced.get(p.id, 0)
    ingredients = Ingredient.objects.filter(assigned_to=employee) if employee else Ingredient.objects.none()
    operations = list(Operation.objects.prefetch_related('items__ingredient'))
    all_ingredients = list(Ingredient.objects.order_by('name'))
    if operation_form_values is None:
        edit_operation_id = request.GET.get('edit_operation')
        if edit_operation_id:
            operation = get_object_or_404(
                Operation.objects.prefetch_related('items__ingredient'),
                pk=edit_operation_id,
            )
            operation_form_values = {
                'operation_id': operation.pk,
                'name': operation.name,
                'description': operation.description,
                'rows': [
                    {
                        'ingredient_id': item.ingredient_id,
                        'quantity': item.quantity,
                    }
                    for item in operation.items.all()
                ],
            }
        else:
            operation_form_values = {
                'operation_id': '',
                'name': '',
                'description': '',
                'rows': [{'ingredient_id': '', 'quantity': ''}],
            }
    if not operation_form_values.get('rows'):
        operation_form_values['rows'] = [{'ingredient_id': '', 'quantity': ''}]
    if operation_run_values is None:
        operation_run_values = {'operation_id': '', 'batch_count': 1}
    operation_runs_today = (
        OperationRun.objects.filter(employee=employee, date=today).select_related(
            'operation', 'created_by'
        )
        if employee else OperationRun.objects.none()
    )
    return {
        'employee': employee,
        'todos': todos,
        'products': products,
        'ingredients': ingredients,
        'low_ingredients': [i for i in ingredients if i.is_low],
        'status_choices': Todo.STATUS_CHOICES,
        'operations': operations,
        'all_ingredients': all_ingredients,
        'operation_form_values': operation_form_values,
        'operation_form_error': operation_form_error,
        'operation_run_values': operation_run_values,
        'operation_run_error': operation_run_error,
        'operation_runs_today': operation_runs_today,
        'operations_tab_active': active_tab == 'operations' or request.GET.get('tab') == 'operations',
    }


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def save_operation_recipe(request):
    operation_id = request.POST.get('operation_id', '').strip()
    name = request.POST.get('name', '').strip()
    description = request.POST.get('description', '').strip()
    ingredient_ids = request.POST.getlist('ingredient_id')
    quantities = request.POST.getlist('ingredient_quantity')
    form_values = {
        'operation_id': operation_id,
        'name': name,
        'description': description,
        'rows': [
            {'ingredient_id': ingredient_id, 'quantity': quantity}
            for ingredient_id, quantity in zip(ingredient_ids, quantities)
        ],
    }

    error = None
    recipe_items = []
    if not name:
        error = 'أدخل اسم العملية.'
    elif len(name) > 150:
        error = 'اسم العملية طويل جدًا.'
    elif len(ingredient_ids) != len(quantities):
        error = 'أكمل مكونات العملية وكمياتها.'
    else:
        seen_ingredients = set()
        for ingredient_id, raw_quantity in zip(ingredient_ids, quantities):
            if not ingredient_id and not raw_quantity.strip():
                continue
            if not ingredient_id or not raw_quantity.strip():
                error = 'اختر مكوّنًا وأدخل كميته لكل صف.'
                break
            if ingredient_id in seen_ingredients:
                error = 'لا تكرر المكوّن في العملية نفسها.'
                break
            seen_ingredients.add(ingredient_id)
            try:
                ingredient_pk = int(ingredient_id)
                quantity = Decimal(raw_quantity)
            except (TypeError, ValueError, InvalidOperation):
                error = 'أدخل كمية صحيحة لكل مكوّن.'
                break
            if ingredient_pk <= 0 or not quantity.is_finite() or quantity <= 0:
                error = 'يجب أن تكون كميات المكونات أكبر من صفر.'
                break
            try:
                rounded_quantity = quantity.quantize(Decimal('0.001'))
            except InvalidOperation:
                error = 'أدخل كمية صحيحة لكل مكوّن.'
                break
            if quantity > Decimal('999999999.999') or quantity != rounded_quantity:
                error = 'استخدم كمية لا تتجاوز ثلاث خانات عشرية.'
                break
            recipe_items.append((ingredient_pk, quantity))
        if not error and not recipe_items:
            error = 'أضف مكوّنًا واحدًا على الأقل للعملية.'

    if not error:
        ingredient_map = {
            ingredient.pk: ingredient
            for ingredient in Ingredient.objects.filter(
                pk__in=[ingredient_id for ingredient_id, _ in recipe_items]
            )
        }
        if len(ingredient_map) != len(recipe_items):
            error = 'أحد المكونات المختارة غير موجود.'

    if error:
        return render(
            request,
            'pos/worker_home.html',
            _worker_home_context(
                request,
                active_tab='operations',
                operation_form_values=form_values,
                operation_form_error=error,
            ),
            status=400,
        )

    if operation_id:
        try:
            operation_pk = int(operation_id)
        except ValueError:
            return HttpResponseBadRequest('Invalid operation.')
        operation = get_object_or_404(Operation.objects.select_for_update(), pk=operation_pk)
        operation.name = name
        operation.description = description
        operation.save(update_fields=['name', 'description', 'updated_at'])
        operation.items.all().delete()
    else:
        operation = Operation.objects.create(
            name=name,
            description=description,
            created_by=request.user,
        )
    OperationIngredient.objects.bulk_create([
        OperationIngredient(
            operation=operation,
            ingredient=ingredient_map[ingredient_id],
            quantity=quantity,
        )
        for ingredient_id, quantity in recipe_items
    ])
    return redirect(f'{reverse("worker_home")}?tab=operations')


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def register_operation_run(request):
    employee = Employee.objects.filter(user=request.user).first()
    if not employee:
        return HttpResponseForbidden()

    operation_id = request.POST.get('operation_id', '').strip()
    raw_batch_count = request.POST.get('batch_count', '').strip()
    operation_run_values = {'operation_id': operation_id, 'batch_count': raw_batch_count}
    try:
        operation_pk = int(operation_id)
        batch_count = int(raw_batch_count)
    except (TypeError, ValueError):
        operation_run_error = 'اختر عملية وأدخل عدد الدفعات.'
    else:
        if operation_pk <= 0 or not 1 <= batch_count <= 2147483647:
            operation_run_error = 'عدد الدفعات يجب أن يكون رقمًا صحيحًا أكبر من صفر.'
        else:
            operation_run_error = None

    if operation_run_error:
        return render(
            request,
            'pos/worker_home.html',
            _worker_home_context(
                request,
                active_tab='operations',
                operation_run_values=operation_run_values,
                operation_run_error=operation_run_error,
            ),
            status=400,
        )

    operation = get_object_or_404(Operation.objects.select_for_update(), pk=operation_pk)
    recipe_items = list(
        OperationIngredient.objects.filter(operation=operation).order_by('ingredient_id')
    )
    if not recipe_items:
        return render(
            request,
            'pos/worker_home.html',
            _worker_home_context(
                request,
                active_tab='operations',
                operation_run_values=operation_run_values,
                operation_run_error='لا تحتوي هذه العملية على مكونات.',
            ),
            status=400,
        )

    ingredient_ids = [item.ingredient_id for item in recipe_items]
    locked_ingredients = {
        ingredient.pk: ingredient
        for ingredient in Ingredient.objects.select_for_update().filter(pk__in=ingredient_ids)
    }
    if len(locked_ingredients) != len(recipe_items):
        return HttpResponseBadRequest('An operation ingredient no longer exists.')

    OperationRun.objects.create(
        operation=operation,
        employee=employee,
        batch_count=batch_count,
        created_by=request.user,
    )
    for recipe_item in recipe_items:
        ingredient = locked_ingredients[recipe_item.ingredient_id]
        consumed_quantity = float(recipe_item.quantity * batch_count)
        ingredient.quantity -= consumed_quantity
        ingredient.save(update_fields=['quantity'])
        IngredientLog.objects.create(
            ingredient=ingredient,
            change=-consumed_quantity,
            user=request.user,
        )

    return redirect(f'{reverse("worker_home")}?tab=operations')


def _positive_float(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    return number if number > 0 else 0


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def record_production(request):
    today = timezone.localdate()
    product_id = request.POST.get('product_id')
    if product_id:
        product = get_object_or_404(
            Product.objects.filter(is_active=True, assigned_to__user=request.user),
            id=product_id,
        )
        qty = _positive_float(request.POST.get('quantity'))
        if product.tray_size:
            qty += _positive_float(request.POST.get('trays')) * product.tray_size
        if not qty:
            return JsonResponse({'error': 'Enter a production quantity.'}, status=400)

        stock, _ = DailyStock.objects.select_for_update().get_or_create(
            product=product, date=today, defaults={'user': request.user})
        stock.produced += qty
        stock.user = request.user
        stock.save()
        return JsonResponse({'success': True, 'produced_today': stock.produced})

    for product in Product.objects.filter(is_active=True, assigned_to__user=request.user):
        qty = _positive_float(request.POST.get(f'product_{product.id}'))
        if product.tray_size:
            qty += _positive_float(request.POST.get(f'trays_{product.id}')) * product.tray_size
        if not qty:
            continue
        stock, _ = DailyStock.objects.select_for_update().get_or_create(
            product=product, date=today, defaults={'user': request.user})
        stock.produced += qty
        stock.user = request.user
        stock.save()
    return redirect('worker_home')


@login_required
@require_http_methods(["POST"])
@transaction.atomic
def record_ingredients(request):
    mine = Ingredient.objects.filter(assigned_to__user=request.user)
    for ing in Ingredient.objects.select_for_update().filter(pk__in=mine):
        used = _positive_float(request.POST.get(f'used_{ing.id}'))
        added = _positive_float(request.POST.get(f'added_{ing.id}'))
        change = added - used
        if not change:
            continue
        ing.quantity = max(ing.quantity + change, 0)
        ing.save(update_fields=['quantity'])
        IngredientLog.objects.create(ingredient=ing, change=change, user=request.user)
    return redirect('worker_home')


@login_required
def ingredient_management(request):
    if not _can_manage_employees(request.user):
        return HttpResponseForbidden()

    if request.method == 'POST':
        form = IngredientForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('ingredient_management')
    else:
        form = IngredientForm()

    ingredients = Ingredient.objects.prefetch_related('assigned_to', 'suppliers')
    for ing in ingredients:
        ing.edit_form = IngredientForm(instance=ing, prefix=f'i{ing.pk}')
        edit_form_id = f'edit-ingredient-{ing.pk}'
        for field in ing.edit_form.fields.values():
            field.widget.attrs['form'] = edit_form_id
    return render(request, 'pos/ingredients.html', {'form': form, 'ingredients': ingredients})


@login_required
@require_http_methods(["POST"])
def update_ingredient(request, ingredient_id):
    if not _can_manage_employees(request.user):
        return HttpResponseForbidden()

    ingredient = get_object_or_404(Ingredient, pk=ingredient_id)
    if 'delete' in request.POST:
        ingredient.delete()
    else:
        form = IngredientForm(request.POST, instance=ingredient, prefix=f'i{ingredient.pk}')
        if not form.is_valid():
            return HttpResponseBadRequest(form.errors.as_text())
        form.save()
    return redirect('ingredient_management')


@login_required
def product_assignments(request):
    if not _can_manage_employees(request.user):
        return HttpResponseForbidden()

    products = Product.objects.filter(is_active=True).prefetch_related('assigned_to', 'suppliers').order_by('name')
    for product in products:
        product.assign_form = ProductAssignmentForm(instance=product, prefix=f'p{product.pk}')
    return render(request, 'pos/product_assignments.html', {'products': products})


@login_required
@require_http_methods(["POST"])
def update_product_assignment(request, product_id):
    if not _can_manage_employees(request.user):
        return HttpResponseForbidden()

    product = get_object_or_404(Product, pk=product_id)
    form = ProductAssignmentForm(request.POST, instance=product, prefix=f'p{product.pk}')
    if not form.is_valid():
        return HttpResponseBadRequest(form.errors.as_text())
    form.save()
    return redirect('product_assignments')
