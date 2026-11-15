from django.urls import path

from . import views

app_name = 'applications'

urlpatterns = [
    path('', views.application_list, name='application_list'),
    path('track/<int:job_pk>/', views.track_application, name='track'),
    path('<int:pk>/', views.application_detail, name='application_detail'),
    path('<int:pk>/status/', views.application_update_status, name='application_update_status'),
    path('<int:pk>/notes/', views.application_add_note, name='application_add_note'),
    path('<int:pk>/details/', views.application_update_details, name='application_update_details'),
    path('<int:pk>/delete/', views.application_delete, name='application_delete'),

    # ── Adzuna live-search tracker endpoints ──
    path('tracker/track/',                          views.track_job,              name='tracker_track'),
    path('tracker/confirm/<int:pk>/',               views.confirm_applied,        name='tracker_confirm'),
    path('tracker/applications/<int:pk>/status/',   views.update_tracked_status,  name='tracker_update_status'),
    path('tracker/applications/<int:pk>/timeline/', views.tracked_job_timeline,   name='tracker_timeline'),
]
