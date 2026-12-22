from django import forms
from django.contrib.auth.forms import UserCreationForm
from .models import Employee, Ingredient, MoneyTransaction, Order, Product, PurchaseInvoice, Supplier, Todo

class OrderForm(forms.ModelForm):
    class Meta:
        model = Order
        fields = ['customer_name', 'customer_phone', 'payment_method', 'notes']
        widgets = {
            'customer_name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Customer name (optional)'}),
            'customer_phone': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Customer phone (optional)'}),
            'payment_method': forms.Select(attrs={'class': 'form-control'}),
            'notes': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }

class ProductSearchForm(forms.Form):
    search = forms.CharField(required=False, widget=forms.TextInput(attrs={
        'class': 'form-control',
        'placeholder': 'Search products...',
        'autofocus': True
    }))
    category = forms.ModelChoiceField(queryset=None, required=False, empty_label="All Categories")
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from .models import Category
        self.fields['category'].queryset = Category.objects.filter(is_active=True)


class TodoForm(forms.ModelForm):
    class Meta:
        model = Todo
        fields = ['title', 'description', 'assigned_to', 'due_date']
        widgets = {
            'title': forms.TextInput(attrs={'class': 'todo-input'}),
            'description': forms.Textarea(attrs={'class': 'todo-input', 'rows': 3}),
            'assigned_to': forms.Select(attrs={'class': 'todo-input'}),
            'due_date': forms.DateInput(attrs={'class': 'todo-input', 'type': 'date'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['assigned_to'].queryset = Employee.objects.select_related('user').order_by('name')
        self.fields['assigned_to'].label_from_instance = lambda employee: employee.name


EMPLOYEE_ROLE_CHOICES = [
    ('Baker', 'Baker'),
    ('Pastry Chef', 'Pastry Chef'),
    ('Cashier', 'Cashier'),
    ('Sales Assistant', 'Sales Assistant'),
    ('Inventory Clerk', 'Inventory Clerk'),
    ('Store Manager', 'Store Manager'),
]


class EmployeeCreateForm(UserCreationForm):
    name = forms.CharField(max_length=100)
    position = forms.ChoiceField(
        label='Role',
        choices=[('', 'Select a role'), *EMPLOYEE_ROLE_CHOICES],
    )
    salary = forms.FloatField(min_value=0, initial=0)
    is_weekly_paiment = forms.BooleanField(required=False, label='Paid weekly')

    class Meta(UserCreationForm.Meta):
        fields = ('username',)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs['class'] = 'employee-input'
        self.fields['salary'].widget.attrs.update({'type': 'number', 'step': '0.01'})


class EmployeePositionForm(forms.ModelForm):
    position = forms.ChoiceField(choices=EMPLOYEE_ROLE_CHOICES)

    class Meta:
        model = Employee
        fields = ['position']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['position'].widget.attrs['class'] = 'employee-input'


class SupplierForm(forms.ModelForm):
    class Meta:
        model = Supplier
        fields = ['name', 'contact_person', 'phone', 'email', 'address']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'supplier-input'}),
            'contact_person': forms.TextInput(attrs={'class': 'supplier-input'}),
            'phone': forms.TextInput(attrs={'class': 'supplier-input'}),
            'email': forms.EmailInput(attrs={'class': 'supplier-input'}),
            'address': forms.Textarea(attrs={'class': 'supplier-input', 'rows': 3}),
        }


class PurchaseInvoiceForm(forms.ModelForm):
    class Meta:
        model = PurchaseInvoice
        fields = ['supplier', 'invoice_number', 'invoice_date', 'notes']
        widgets = {
            'supplier': forms.Select(attrs={'class': 'invoice-input', 'id': 'id_supplier'}),
            'invoice_number': forms.TextInput(attrs={'class': 'invoice-input'}),
            'invoice_date': forms.DateInput(attrs={'class': 'invoice-input', 'type': 'date'}),
            'notes': forms.Textarea(attrs={'class': 'invoice-input', 'rows': 2}),
        }


class MoneyTransactionForm(forms.ModelForm):
    class Meta:
        model = MoneyTransaction
        fields = [
            'transaction_type', 'amount', 'category', 'description',
            'destination_employee', 'destination_supplier',
        ]
        widgets = {
            'transaction_type': forms.HiddenInput(),
            'amount': forms.NumberInput(attrs={'class': 'register-input', 'min': '0.01', 'step': '0.01'}),
            'category': forms.TextInput(attrs={'class': 'register-input'}),
            'description': forms.TextInput(attrs={'class': 'register-input'}),
            'destination_employee': forms.Select(attrs={
                'class': 'register-input destination-select', 'id': 'destination-employee',
            }),
            'destination_supplier': forms.Select(attrs={
                'class': 'register-input destination-select', 'id': 'destination-supplier',
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['destination_employee'].queryset = Employee.objects.order_by('name')
        self.fields['destination_employee'].label_from_instance = lambda employee: employee.name
        self.fields['destination_supplier'].queryset = Supplier.objects.order_by('name')

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get('transaction_type') == 'out':
            employee = cleaned_data.get('destination_employee')
            supplier = cleaned_data.get('destination_supplier')
            if bool(employee) == bool(supplier):
                message = 'Select either an employee or a supplier, but not both.'
                self.add_error('destination_employee', message)
                self.add_error('destination_supplier', message)
        elif cleaned_data.get('transaction_type') == 'in':
            if cleaned_data.get('destination_employee') or cleaned_data.get('destination_supplier'):
                self.add_error(None, 'Income entries cannot have an expense destination.')
        return cleaned_data

class IngredientForm(forms.ModelForm):
    class Meta:
        model = Ingredient
        fields = ['name', 'unit', 'quantity', 'low_stock_threshold', 'assigned_to', 'suppliers']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'supplier-input'}),
            'unit': forms.TextInput(attrs={'class': 'supplier-input'}),
            'quantity': forms.NumberInput(attrs={'class': 'supplier-input', 'min': '0', 'step': 'any'}),
            'low_stock_threshold': forms.NumberInput(attrs={'class': 'supplier-input', 'min': '0', 'step': 'any'}),
            'assigned_to': forms.SelectMultiple(attrs={'class': 'supplier-input'}),
            'suppliers': forms.SelectMultiple(attrs={'class': 'supplier-input'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['assigned_to'].queryset = Employee.objects.order_by('name')
        self.fields['assigned_to'].label_from_instance = lambda employee: employee.name
        self.fields['assigned_to'].label = 'Assign to employees'
        self.fields['suppliers'].queryset = Supplier.objects.order_by('name')
        self.fields['suppliers'].label = 'Assign to suppliers'


class ProductAssignmentForm(forms.ModelForm):
    class Meta:
        model = Product
        fields = ['assigned_to', 'suppliers', 'tray_size']
        widgets = {
            'assigned_to': forms.SelectMultiple(attrs={'class': 'supplier-input'}),
            'suppliers': forms.SelectMultiple(attrs={'class': 'supplier-input'}),
            'tray_size': forms.NumberInput(attrs={'class': 'supplier-input', 'min': '1', 'step': '1', 'placeholder': 'Pieces per tray', 'style': 'min-width:120px'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['assigned_to'].queryset = Employee.objects.order_by('name')
        self.fields['assigned_to'].label_from_instance = lambda employee: employee.name
        self.fields['suppliers'].queryset = Supplier.objects.order_by('name')
