from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from django.urls import reverse
from decimal import Decimal
from datetime import timedelta
from io import BytesIO
from PIL import Image

from .models import (
    Category, DailyStock, Employee, Ingredient, InventoryLog, MoneyTransaction,
    Product, PurchaseInvoice, PurchaseInvoiceItem, Supplier, Supplierpayment, Todo,
)
from .voice_order import parse_voice_order
from types import SimpleNamespace


class VoiceOrderParserTests(TestCase):
    def setUp(self):
        self.products = [
            SimpleNamespace(
                id=1,
                name='Khobz Smida',
                price=Decimal('2.50'),
                stock_quantity=20,
                voice_aliases='khobz semoule, خبز سميدة',
            ),
            SimpleNamespace(
                id=2,
                name='Baguette Smida',
                price=Decimal('1.50'),
                stock_quantity=20,
                voice_aliases='bagit smida, pain semoule',
            ),
            SimpleNamespace(
                id=3,
                name='Khobz Zre3',
                price=Decimal('1.00'),
                stock_quantity=20,
                voice_aliases='khobz zraa, خبز زرع',
            ),
        ]

    def test_parses_darija_quantities_and_aliases(self):
        result = parse_voice_order(
            'joj khobz smida, joj bagit smida, 3 khobz zre3',
            self.products,
        )

        self.assertTrue(result['can_confirm'])
        self.assertEqual(
            [(item['product_id'], item['quantity']) for item in result['items']],
            [(1, 2), (2, 2), (3, 3)],
        )

    def test_unmatched_product_requires_confirmation(self):
        result = parse_voice_order('joj croissant chocolat', self.products)

        self.assertFalse(result['can_confirm'])
        self.assertIsNone(result['items'][0]['product_id'])
        self.assertTrue(result['errors'])

    def test_splits_items_when_cashier_does_not_pause_between_them(self):
        result = parse_voice_order('joj khobz smida whda zre3', self.products)

        self.assertEqual(
            [(item['product_id'], item['quantity']) for item in result['items']],
            [(1, 2), (3, 1)],
        )


class EmployeeTodoTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username='admin', password='password', is_staff=True)
        self.employee_user = User.objects.create_user(username='worker', password='password')
        self.employee = Employee.objects.create(
            user=self.employee_user,
            name='Worker',
            position='Baker',
        )

    def test_staff_can_create_and_assign_todo(self):
        self.client.force_login(self.admin)

        admin_dashboard = self.client.get(reverse('admin_dashboard'))
        self.assertContains(admin_dashboard, 'Employees')

        response = self.client.post(reverse('employee_todos'), {
            'title': 'Prepare order',
            'description': 'Pack the morning order',
            'assigned_to': self.employee.pk,
            'due_date': '2026-10-24',
        })

        self.assertRedirects(response, reverse('employee_todos'))
        todo = Todo.objects.get()
        self.assertEqual(todo.assigned_to, self.employee)
        self.assertEqual(todo.created_by, self.admin)
        self.assertEqual(todo.status, 'pending')

    def test_manager_without_staff_flag_sees_employee_assignment_form(self):
        manager = User.objects.create_user(username='manager', password='password')
        self.client.force_login(manager)

        response = self.client.get(reverse('employee_todos'))

        self.assertContains(response, 'Create and assign a todo')
        self.assertContains(response, 'Assign to')
        self.assertContains(response, '<option value="{}">Worker</option>'.format(self.employee.pk), html=True)

        response = self.client.post(reverse('employee_todos'), {
            'title': 'Clean the display',
            'assigned_to': self.employee.pk,
        })
        self.assertRedirects(response, reverse('employee_todos'))
        self.assertTrue(Todo.objects.filter(title='Clean the display', assigned_to=self.employee).exists())

    def test_manager_can_create_employee_account(self):
        manager = User.objects.create_user(username='manager', password='password')
        self.client.force_login(manager)

        response = self.client.get(reverse('admin_dashboard'))
        self.assertContains(response, 'Employees')

        response = self.client.post(reverse('employee_management'), {
            'username': 'newworker',
            'name': 'New Worker',
            'position': 'Cashier',
            'salary': '1200.00',
            'password1': 'a-secure-password-123',
            'password2': 'a-secure-password-123',
            'is_weekly_paiment': 'on',
        })

        self.assertRedirects(response, reverse('employee_management'))
        employee = Employee.objects.get(user__username='newworker')
        self.assertEqual(employee.name, 'New Worker')
        self.assertEqual(employee.position, 'Cashier')
        self.assertTrue(employee.user.check_password('a-secure-password-123'))

    def test_manager_can_change_employee_position_from_employee_list(self):
        manager = User.objects.create_user(username='manager', password='password')
        self.client.force_login(manager)

        response = self.client.get(reverse('employee_management'))
        self.assertContains(response, '<option value="Cashier">Cashier</option>', html=True)

        response = self.client.post(
            reverse('update_employee_position', args=[self.employee.pk]),
            {'position': 'Cashier'},
        )

        self.assertRedirects(response, reverse('employee_management'))
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.position, 'Cashier')

    def test_employee_position_update_rejects_unknown_role(self):
        manager = User.objects.create_user(username='manager', password='password')
        self.client.force_login(manager)

        response = self.client.post(
            reverse('update_employee_position', args=[self.employee.pk]),
            {'position': 'Unauthorized role'},
        )

        self.assertEqual(response.status_code, 400)
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.position, 'Baker')

    def test_employee_cannot_manage_employee_accounts(self):
        self.client.force_login(self.employee_user)

        self.assertEqual(
            self.client.get(reverse('employee_management')).status_code,
            403,
        )

    def test_employee_sees_and_updates_only_own_todos(self):
        todo = Todo.objects.create(
            title='Prepare order',
            assigned_to=self.employee,
            created_by=self.admin,
        )
        self.client.force_login(self.employee_user)

        response = self.client.get(reverse('employee_todos'))
        self.assertContains(response, 'Prepare order')

        response = self.client.post(
            reverse('update_todo_status', args=[todo.pk]),
            {'status': 'completed'},
        )
        self.assertRedirects(response, reverse('employee_todos'))
        todo.refresh_from_db()
        self.assertEqual(todo.status, 'completed')

    def test_employee_cannot_create_todos_or_update_another_employees_todo(self):
        other_user = User.objects.create_user(username='other', password='password')
        other_employee = Employee.objects.create(user=other_user, name='Other', position='Cashier')
        todo = Todo.objects.create(
            title='Private task',
            assigned_to=other_employee,
            created_by=self.admin,
        )
        self.client.force_login(self.employee_user)

        self.assertEqual(
            self.client.post(reverse('employee_todos'), {'title': 'Not allowed'}).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                reverse('update_todo_status', args=[todo.pk]),
                {'status': 'completed'},
            ).status_code,
            404,
        )


class ProductTraySizeTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username='admin', password='password', is_staff=True)
        self.category = Category.objects.create(name='Bread')
        self.client.force_login(self.admin)

    def test_tray_size_is_saved_when_creating_and_updating_product(self):
        response = self.client.post(reverse('add_product'), {
            'name': 'Tray Bread',
            'category': self.category.name,
            'sku': 'TRAY-001',
            'price': '5.00',
            'cost': '2.00',
            'stock': '10',
            'low_stock_threshold': '5',
            'unit': 'piece',
            'tray_size': '12',
        })

        self.assertEqual(response.status_code, 200)
        product = Product.objects.get(sku='TRAY-001')
        self.assertEqual(product.tray_size, 12)

        response = self.client.post(reverse('edit_product', args=[product.pk]), {
            'name': product.name,
            'category': self.category.name,
            'sku': product.sku,
            'price': '5.00',
            'cost': '2.00',
            'stock': '10',
            'low_stock_threshold': '5',
            'unit': 'piece',
            'tray_size': '24',
        })

        self.assertEqual(response.status_code, 200)
        product.refresh_from_db()
        self.assertEqual(product.tray_size, 24)

    def test_worker_can_add_product_production_with_ajax_response(self):
        worker_user = User.objects.create_user(username='worker', password='password')
        worker = Employee.objects.create(user=worker_user, name='Worker', position='Baker')
        product = Product.objects.create(
            name='Tray Bread',
            category=self.category,
            sku='TRAY-002',
            price='5.00',
            tray_size=12,
        )
        product.assigned_to.add(worker)
        self.client.force_login(worker_user)

        response = self.client.post(reverse('record_production'), {
            'product_id': product.pk,
            'trays': '2',
            'quantity': '3',
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['produced_today'], 27)
        self.assertEqual(DailyStock.objects.get(product=product).produced, 27)


class MoneyRegisterTests(TestCase):
    def setUp(self):
        self.manager = User.objects.create_user(username='manager', password='password')
        self.employee_user = User.objects.create_user(username='worker', password='password')
        self.employee = Employee.objects.create(user=self.employee_user, name='Worker', position='Baker')
        self.supplier = Supplier.objects.create(name='Flour supplier')

    def test_manager_can_record_income_and_expense_and_see_balances(self):
        self.client.force_login(self.manager)
        dashboard = self.client.get(reverse('admin_dashboard'))
        self.assertContains(dashboard, 'Money Register')

        for kind, amount, description, extra_fields in (
            ('in', '150.00', 'Cash sale', {}),
            ('out', '40.00', 'Flour purchase', {
                'destination_supplier': str(self.supplier.pk),
            }),
        ):
            response = self.client.post(reverse('money_register'), {
                'transaction_type': kind,
                'amount': amount,
                'category': 'Bakery',
                'description': description,
                **extra_fields,
            })
            self.assertRedirects(response, reverse('money_register'))

        self.assertEqual(MoneyTransaction.objects.count(), 2)
        self.assertEqual(
            MoneyTransaction.objects.get(description='Cash sale').created_by,
            self.manager,
        )
        self.assertEqual(
            MoneyTransaction.objects.get(description='Flour purchase').destination_supplier,
            self.supplier,
        )
        response = self.client.get(reverse('money_register'))
        self.assertContains(response, 'Worker')
        self.assertContains(response, 'Flour supplier')
        self.assertContains(response, '$150.00')
        self.assertContains(response, '$40.00')
        self.assertContains(response, '$110.00')

    def test_register_rejects_invalid_amount_and_employee_access(self):
        self.client.force_login(self.manager)
        response = self.client.post(reverse('money_register'), {
            'transaction_type': 'out',
            'amount': '0',
            'description': 'Invalid amount',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(MoneyTransaction.objects.count(), 0)

        self.client.force_login(self.employee_user)
        self.assertEqual(self.client.get(reverse('money_register')).status_code, 403)

    def test_money_values_are_stored_as_decimal(self):
        self.client.force_login(self.manager)
        self.client.post(reverse('money_register'), {
            'transaction_type': 'in',
            'amount': '12.35',
            'description': 'Counter sale',
        })
        self.assertEqual(MoneyTransaction.objects.get().amount, Decimal('12.35'))

    def test_outgoing_transaction_requires_exactly_one_destination(self):
        self.client.force_login(self.manager)
        response = self.client.post(reverse('money_register'), {
            'transaction_type': 'out',
            'amount': '12.00',
            'description': 'Unassigned expense',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(MoneyTransaction.objects.count(), 0)

    def test_cashier_can_record_cash_in_and_out_from_pos(self):
        cashier_user = User.objects.create_user(username='cashier', password='password')
        Employee.objects.create(user=cashier_user, name='Cashier', position='Cashier')
        self.client.force_login(cashier_user)

        pos_response = self.client.get(reverse('pos_dashboard'))
        self.assertEqual(pos_response.status_code, 200)
        self.assertContains(pos_response, 'class="register-panel"')
        self.assertContains(pos_response, 'class="register-form"', count=2)
        self.assertContains(pos_response, 'إيرادات')
        self.assertContains(pos_response, 'مصروفات')
        for kind, amount in (('in', '25.00'), ('out', '5.50')):
            response = self.client.post(reverse('pos_cash_transaction'), {
                'transaction_type': kind,
                'amount': amount,
                'category': 'Drawer',
                'description': f'Cash {kind}',
            })
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {'success': True})

        self.assertEqual(MoneyTransaction.objects.count(), 2)
        self.assertEqual(
            list(MoneyTransaction.objects.order_by('transaction_type').values_list(
                'transaction_type', 'amount', 'created_by'
            )),
            [('in', Decimal('25.00'), cashier_user.pk), ('out', Decimal('5.50'), cashier_user.pk)],
        )

    def test_pos_cash_transactions_reject_invalid_values_and_non_cashier_employees(self):
        baker_user = User.objects.create_user(username='baker', password='password')
        Employee.objects.create(user=baker_user, name='Baker', position='Baker')
        self.client.force_login(baker_user)
        self.assertEqual(
            self.client.post(reverse('pos_cash_transaction'), {
                'transaction_type': 'in',
                'amount': '10.00',
                'description': 'Not allowed',
            }).status_code,
            403,
        )

        cashier_user = User.objects.create_user(username='cashier', password='password')
        Employee.objects.create(user=cashier_user, name='Cashier', position='Cashier')
        self.client.force_login(cashier_user)
        response = self.client.post(reverse('pos_cash_transaction'), {
            'transaction_type': 'out',
            'amount': '0',
            'description': 'Invalid amount',
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(MoneyTransaction.objects.count(), 0)


class AdminReportsTests(TestCase):
    def setUp(self):
        self.manager = User.objects.create_user(username='manager', password='password')
        self.category = Category.objects.create(name='Bread')
        self.client.force_login(self.manager)

    def test_reports_page_shows_register_totals_and_low_stock_alerts(self):
        Product.objects.create(
            name='Low Bread',
            category=self.category,
            sku='LOW-001',
            price='5.00',
            stock_quantity=2,
            low_stock_threshold=5,
        )
        Product.objects.create(
            name='Low Flour Bag',
            category=self.category,
            sku='LOW-002',
            price='5.00',
            stock_quantity=2,
            low_stock_threshold=5,
            is_inventory=True,
        )
        Ingredient.objects.create(
            name='Low Flour',
            unit='kg',
            quantity=1,
            low_stock_threshold=2,
        )
        MoneyTransaction.objects.create(
            transaction_type='in',
            amount='150.00',
            description='Cash sale',
            created_by=self.manager,
        )
        MoneyTransaction.objects.create(
            transaction_type='out',
            amount='40.00',
            description='Flour purchase',
            created_by=self.manager,
            destination_supplier=Supplier.objects.create(name='Flour supplier'),
        )

        response = self.client.get(reverse('admin_dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Rapports')
        self.assertContains(response, '$150.00')
        self.assertContains(response, '$40.00')
        self.assertContains(response, '$110.00')
        self.assertNotContains(response, 'Low Bread')
        self.assertContains(response, 'Low Flour Bag')
        self.assertContains(response, 'Low Flour')
        self.assertContains(response, 'Money Register')

    def test_reports_show_only_selected_day_register_totals(self):
        MoneyTransaction.objects.create(
            transaction_type='in',
            amount='20.00',
            description='Today sale',
            created_by=self.manager,
        )
        yesterday = MoneyTransaction.objects.create(
            transaction_type='in',
            amount='80.00',
            description='Yesterday sale',
            created_by=self.manager,
        )
        MoneyTransaction.objects.filter(pk=yesterday.pk).update(
            created_at=timezone.now() - timedelta(days=1),
        )

        response = self.client.get(reverse('admin_dashboard'))
        self.assertContains(response, '$20.00')
        self.assertNotContains(response, '$80.00')

        response = self.client.get(
            reverse('money_register'),
            {'date': (timezone.localdate() - timedelta(days=1)).isoformat()},
        )
        self.assertContains(response, '$80.00')
        self.assertNotContains(response, '$20.00')

    def test_reports_calculate_estimated_revenue_from_daily_production(self):
        product = Product.objects.create(
            name='Produced Bread',
            category=self.category,
            sku='PROD-001',
            price='4.50',
        )
        DailyStock.objects.create(
            product=product,
            date=timezone.localdate(),
            produced=10,
            user=self.manager,
        )

        response = self.client.get(reverse('admin_dashboard'))

        self.assertContains(response, 'Estimated revenue')
        self.assertContains(response, '$45.00')
        self.assertEqual(response.context['estimated_revenue'], Decimal('45.00'))

    def test_reports_compare_remaining_products_with_last_week(self):
        product = Product.objects.create(
            name='Remaining Bread',
            category=self.category,
            sku='REM-001',
            price='4.50',
        )
        report_date = timezone.localdate()
        DailyStock.objects.create(
            product=product,
            date=report_date,
            produced=10,
            remaining=6,
            user=self.manager,
        )
        DailyStock.objects.create(
            product=product,
            date=report_date - timedelta(days=7),
            produced=8,
            remaining=3,
            user=self.manager,
        )

        response = self.client.get(reverse('admin_dashboard'))

        self.assertContains(response, 'Remaining products')
        self.assertContains(response, 'This day: 6')
        self.assertContains(response, 'Last week:')
        self.assertEqual(response.context['remaining_entries'][0].remaining_difference, 3)


class PurchaseInvoiceTests(TestCase):
    def setUp(self):
        self.manager = User.objects.create_user(username='manager', password='password')
        self.category = Category.objects.create(name='Bread')
        self.supplier = Supplier.objects.create(name='Main supplier')
        self.product = Product.objects.create(
            name='Flour Bread',
            category=self.category,
            sku='PURCHASE-001',
            price='5.00',
            cost='2.50',
            stock_quantity=3,
        )
        self.product.suppliers.add(self.supplier)
        self.client.force_login(self.manager)

    def test_supplier_products_are_loaded_for_purchase_invoice(self):
        ingredient = Ingredient.objects.create(name='Flour', unit='kg')
        ingredient.suppliers.add(self.supplier)
        response = self.client.get(
            reverse('purchase_invoice_products'),
            {'supplier_id': self.supplier.pk},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['products'][0]['name'], 'Flour Bread')
        self.assertEqual(response.json()['ingredients'][0]['name'], 'Flour')

    def test_purchase_invoice_list_and_creation_have_separate_pages(self):
        list_response = self.client.get(reverse('purchase_invoice_management'))
        create_response = self.client.get(reverse('purchase_invoice_create'))

        self.assertEqual(list_response.status_code, 200)
        self.assertContains(list_response, reverse('purchase_invoice_create'))
        self.assertNotContains(list_response, 'name="supplier"')
        self.assertEqual(create_response.status_code, 200)
        self.assertContains(create_response, 'name="supplier"')
        self.assertNotContains(create_response, 'آخر الفواتير')

    def test_purchase_invoice_pages_keep_management_permissions(self):
        employee_user = User.objects.create_user(username='worker', password='password')
        Employee.objects.create(user=employee_user, name='Worker', position='Baker')
        self.client.force_login(employee_user)

        self.assertEqual(self.client.get(reverse('purchase_invoice_management')).status_code, 403)
        self.assertEqual(self.client.get(reverse('purchase_invoice_create')).status_code, 403)

    def test_purchase_invoice_updates_assigned_ingredient_stock(self):
        ingredient = Ingredient.objects.create(name='Flour', unit='kg', quantity=5)
        ingredient.suppliers.add(self.supplier)
        response = self.client.post(reverse('purchase_invoice_create'), {
            'supplier': self.supplier.pk,
            'invoice_date': '2026-11-16',
            'quantity_ingredient_{}'.format(ingredient.pk): '2.5',
        })

        self.assertRedirects(response, reverse('purchase_invoice_management'))
        ingredient.refresh_from_db()
        self.assertEqual(ingredient.quantity, 7.5)
        self.assertTrue(PurchaseInvoiceItem.objects.filter(
            ingredient=ingredient,
            quantity=Decimal('2.500'),
        ).exists())

    def test_purchase_invoice_creates_lines_and_increases_stock(self):
        response = self.client.post(reverse('purchase_invoice_create'), {
            'supplier': self.supplier.pk,
            'invoice_number': 'INV-100',
            'invoice_date': '2026-11-16',
            'quantity_product_{}'.format(self.product.pk): '4',
        })

        self.assertRedirects(response, reverse('purchase_invoice_management'))
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, 7)
        invoice = PurchaseInvoice.objects.get(invoice_number='INV-100')
        item = PurchaseInvoiceItem.objects.get(invoice=invoice)
        self.assertEqual(item.quantity, 4)
        self.assertEqual(item.total, Decimal('10.00'))
        self.assertEqual(invoice.total, Decimal('10.00'))
        self.assertEqual(InventoryLog.objects.get(product=self.product).quantity_change, 4)

    def test_purchase_invoice_uses_entered_unit_price_and_can_record_initial_payment(self):
        response = self.client.post(reverse('purchase_invoice_create'), {
            'supplier': self.supplier.pk,
            'invoice_number': 'INV-PAID',
            'invoice_date': '2026-11-16',
            f'quantity_product_{self.product.pk}': '3',
            f'unit_cost_product_{self.product.pk}': '4.10',
            'amount': '5.00',
            'payment_method': 'cash',
            'payment_date': '2026-11-16',
        })

        self.assertRedirects(response, reverse('purchase_invoice_management'))
        invoice = PurchaseInvoice.objects.get(invoice_number='INV-PAID')
        item = PurchaseInvoiceItem.objects.get(invoice=invoice)
        payment = Supplierpayment.objects.get(invoice=invoice)
        self.assertEqual(item.unit_cost, Decimal('4.10'))
        self.assertEqual(item.total, Decimal('12.30'))
        self.assertEqual(invoice.total, Decimal('12.30'))
        self.assertEqual(payment.amount, Decimal('5.00'))
        self.assertEqual(payment.created_by, self.manager)
        self.assertEqual(
            MoneyTransaction.objects.get(description='Supplier payment for invoice INV-PAID').amount,
            Decimal('5.00'),
        )

    def test_purchase_invoice_rejects_initial_payment_above_invoice_total(self):
        response = self.client.post(reverse('purchase_invoice_create'), {
            'supplier': self.supplier.pk,
            'invoice_date': '2026-11-16',
            f'quantity_product_{self.product.pk}': '1',
            f'unit_cost_product_{self.product.pk}': '2.50',
            'amount': '2.51',
            'payment_method': 'cash',
            'payment_date': '2026-11-16',
        })

        self.assertEqual(response.status_code, 400)
        self.assertFalse(PurchaseInvoice.objects.exists())
        self.assertFalse(Supplierpayment.objects.exists())
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, 3)

    def test_purchase_invoice_detail_displays_invoice_items(self):
        invoice = PurchaseInvoice.objects.create(
            supplier=self.supplier,
            invoice_number='INV-DETAIL',
            created_by=self.manager,
        )
        PurchaseInvoiceItem.objects.create(
            invoice=invoice,
            product=self.product,
            quantity=2,
            unit_cost=Decimal('2.50'),
            total=Decimal('5.00'),
        )

        response = self.client.get(reverse('purchase_invoice_detail', args=[invoice.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'INV-DETAIL')
        self.assertContains(response, 'Flour Bread')
        self.assertContains(response, '5.00')

    def test_purchase_invoice_item_can_be_edited_in_place(self):
        invoice = PurchaseInvoice.objects.create(
            supplier=self.supplier,
            invoice_number='INV-EDIT',
            total=Decimal('5.00'),
            created_by=self.manager,
        )
        item = PurchaseInvoiceItem.objects.create(
            invoice=invoice,
            product=self.product,
            quantity=2,
            unit_cost=Decimal('2.50'),
            total=Decimal('5.00'),
        )
        self.product.stock_quantity = 5
        self.product.save(update_fields=['stock_quantity', 'updated_at'])

        response = self.client.post(
            reverse('update_purchase_invoice_item', args=[invoice.pk, item.pk]),
            {'quantity': '3', 'unit_cost': '4.00'},
        )

        self.assertRedirects(response, reverse('purchase_invoice_detail', args=[invoice.pk]))
        item.refresh_from_db()
        invoice.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(item.quantity, Decimal('3'))
        self.assertEqual(item.total, Decimal('12.00'))
        self.assertEqual(invoice.total, Decimal('12.00'))
        self.assertEqual(self.product.stock_quantity, 6)

    def test_purchase_invoice_payment_tracks_balance_and_rejects_overpayment(self):
        invoice = PurchaseInvoice.objects.create(
            supplier=self.supplier,
            invoice_number='INV-PAYMENT',
            total=Decimal('100.00'),
            created_by=self.manager,
        )

        response = self.client.post(
            reverse('add_purchase_invoice_payment', args=[invoice.pk]),
            {
                'amount': '40.00',
                'payment_method': 'cash',
                'payment_date': '2026-12-01',
                'notes': 'First installment',
            },
        )

        self.assertRedirects(response, reverse('purchase_invoice_detail', args=[invoice.pk]))
        payment = Supplierpayment.objects.get(invoice=invoice)
        self.assertEqual(payment.amount, Decimal('40.00'))
        self.assertEqual(payment.created_by, self.manager)
        cash_transaction = MoneyTransaction.objects.get(
            description='Supplier payment for invoice INV-PAYMENT'
        )
        self.assertEqual(cash_transaction.transaction_type, 'out')
        self.assertEqual(cash_transaction.destination_supplier, self.supplier)
        self.assertEqual(cash_transaction.amount, Decimal('40.00'))
        detail_response = self.client.get(reverse('purchase_invoice_detail', args=[invoice.pk]))
        self.assertEqual(detail_response.context['paid_total'], Decimal('40.00'))
        self.assertEqual(detail_response.context['balance_due'], Decimal('60.00'))

        response = self.client.post(
            reverse('add_purchase_invoice_payment', args=[invoice.pk]),
            {
                'amount': '60.01',
                'payment_method': 'cash',
                'payment_date': '2026-12-02',
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Supplierpayment.objects.filter(invoice=invoice).count(), 1)

    def test_cheque_payment_requires_due_date_and_image_and_does_not_change_cash_register(self):
        invoice = PurchaseInvoice.objects.create(
            supplier=self.supplier,
            invoice_number='INV-CHEQUE',
            total=Decimal('100.00'),
            created_by=self.manager,
        )
        image_buffer = BytesIO()
        Image.new('RGB', (1, 1), color='white').save(image_buffer, format='PNG')
        cheque_image = SimpleUploadedFile(
            'cheque.png', image_buffer.getvalue(), content_type='image/png'
        )

        response = self.client.post(
            reverse('add_purchase_invoice_payment', args=[invoice.pk]),
            {
                'amount': '25.00',
                'payment_method': 'cheque',
                'payment_date': '2026-12-01',
                'due_date': '2027-01-15',
                'cheque_image': cheque_image,
            },
        )

        self.assertRedirects(response, reverse('purchase_invoice_detail', args=[invoice.pk]))
        payment = Supplierpayment.objects.get(invoice=invoice)
        self.addCleanup(payment.cheque_image.delete, save=False)
        self.assertEqual(payment.payment_method, 'cheque')
        self.assertEqual(payment.due_date.isoformat(), '2027-01-15')
        self.assertTrue(payment.cheque_image.storage.exists(payment.cheque_image.name))
        self.assertEqual(MoneyTransaction.objects.count(), 0)

        image_response = self.client.get(
            reverse('supplier_payment_cheque_image', args=[invoice.pk, payment.pk])
        )
        self.assertEqual(image_response.status_code, 200)
        self.assertEqual(image_response['Content-Type'], 'image/png')

        invalid_response = self.client.post(
            reverse('add_purchase_invoice_payment', args=[invoice.pk]),
            {
                'amount': '10.00',
                'payment_method': 'cheque',
                'payment_date': '2026-12-01',
            },
        )
        self.assertEqual(invalid_response.status_code, 400)
        self.assertEqual(Supplierpayment.objects.filter(invoice=invoice).count(), 1)

    def test_purchase_invoice_rejects_product_not_assigned_to_supplier(self):
        other_supplier = Supplier.objects.create(name='Other supplier')
        response = self.client.post(reverse('purchase_invoice_create'), {
            'supplier': other_supplier.pk,
            'invoice_date': '2026-11-16',
            'quantity_product_{}'.format(self.product.pk): '4',
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'not assigned to this supplier')
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock_quantity, 3)
        self.assertFalse(PurchaseInvoice.objects.exists())


class IngredientSupplierAssignmentTests(TestCase):
    def setUp(self):
        self.manager = User.objects.create_user(username='manager', password='password')
        self.supplier = Supplier.objects.create(name='Ingredient supplier')
        self.client.force_login(self.manager)

    def test_supplier_can_be_assigned_when_creating_and_updating_ingredient(self):
        response = self.client.post(reverse('ingredient_management'), {
            'name': 'Flour',
            'unit': 'kg',
            'quantity': '10',
            'low_stock_threshold': '2',
            'suppliers': [self.supplier.pk],
        })

        self.assertRedirects(response, reverse('ingredient_management'))
        ingredient = Ingredient.objects.get(name='Flour')
        self.assertEqual(list(ingredient.suppliers.all()), [self.supplier])

        response = self.client.post(
            reverse('update_ingredient', args=[ingredient.pk]),
            {
                'i{}-name'.format(ingredient.pk): 'Flour',
                'i{}-unit'.format(ingredient.pk): 'kg',
                'i{}-quantity'.format(ingredient.pk): '12',
                'i{}-low_stock_threshold'.format(ingredient.pk): '2',
            },
        )

        self.assertRedirects(response, reverse('ingredient_management'))
        ingredient.refresh_from_db()
        self.assertFalse(ingredient.suppliers.exists())
