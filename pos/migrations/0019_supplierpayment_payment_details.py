import pos.storage
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('pos', '0018_supplierpayment'),
    ]

    operations = [
        migrations.AddField(
            model_name='supplierpayment',
            name='payment_method',
            field=models.CharField(
                choices=[('cash', 'Espèce'), ('cheque', 'Chèque')],
                default='cash',
                max_length=10,
            ),
        ),
        migrations.AddField(
            model_name='supplierpayment',
            name='due_date',
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='supplierpayment',
            name='cheque_image',
            field=models.ImageField(
                blank=True,
                null=True,
                storage=pos.storage.PrivateChequeStorage(),
                upload_to='supplier_cheques/',
            ),
        ),
    ]
