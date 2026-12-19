from django.apps import apps
from django.contrib import admin


class InspectionAdmin(admin.ModelAdmin):
    # Keep administrative edits inside the audited service layer.
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


for model in apps.get_app_config("parking").get_models():
    admin.site.register(model, InspectionAdmin)
