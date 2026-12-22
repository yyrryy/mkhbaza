from django.contrib import admin

# Register your models here.

from . import models
admin.site.register(models.Product)
admin.site.register(models.Employee)
admin.site.register(models.Category)

admin.site.register(models.Ingredient)
admin.site.register(models.IngredientLog)
