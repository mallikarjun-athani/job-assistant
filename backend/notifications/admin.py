from django.contrib import admin

from .models import JobAlert, Notification


@admin.register(JobAlert)
class JobAlertAdmin(admin.ModelAdmin):
    list_display = ('user', 'keywords', 'location', 'frequency', 'is_active', 'last_checked_at')
    list_filter = ('frequency', 'is_active')
    search_fields = ('user__email', 'keywords', 'location')


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ('user', 'category', 'title', 'is_read', 'is_emailed', 'created_at')
    list_filter = ('category', 'is_read', 'is_emailed')
    search_fields = ('user__email', 'title', 'message')
