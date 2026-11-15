from django.urls import path

from . import views

app_name = 'notifications'

urlpatterns = [
    # Job Alerts
    path('alerts/', views.alert_list, name='alert_list'),
    path('alerts/<int:pk>/edit/', views.alert_edit, name='alert_edit'),
    path('alerts/<int:pk>/toggle/', views.alert_toggle, name='alert_toggle'),
    path('alerts/<int:pk>/delete/', views.alert_delete, name='alert_delete'),
    path('alerts/<int:pk>/check/', views.alert_check_now, name='alert_check_now'),

    # Notifications
    path('', views.notification_list, name='notification_list'),
    path('<int:pk>/read/', views.mark_read, name='mark_read'),
    path('mark-all-read/', views.mark_all_notifications_read, name='mark_all_read'),

    # JSON API for bell dropdown
    path('api/', views.api_notifications, name='api_notifications'),
    path('api/mark-read/', views.api_mark_read, name='api_mark_read'),
]
