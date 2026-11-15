from django.contrib import admin

from .models import ApplicationEvent, JobApplication


@admin.register(JobApplication)
class JobApplicationAdmin(admin.ModelAdmin):
    list_display = ('job', 'user', 'status', 'apply_channel', 'match_score', 'follow_up_on', 'applied_at')
    list_filter = ('status', 'apply_channel')
    search_fields = ('job__title', 'job__company_name', 'user__email')
    autocomplete_fields = ('job',)
    date_hierarchy = 'applied_at'


@admin.register(ApplicationEvent)
class ApplicationEventAdmin(admin.ModelAdmin):
    list_display = ('application', 'event_type', 'created_at')
    list_filter = ('event_type',)
    search_fields = ('application__job__title', 'message')
