from django.urls import path

from . import views


app_name = 'resumes'

urlpatterns = [
    path('', views.resume_list, name='resume_list'),
    path('builder/', views.resume_builder, name='resume_builder'),
    path('cover-letters/', views.cover_letter_list, name='cover_letter_list'),
    path('cover-letters/<int:pk>/', views.cover_letter_detail, name='cover_letter_detail'),
    path('cover-letters/<int:pk>/download/', views.cover_letter_download, name='cover_letter_download'),
    path('cover-letters/<int:pk>/delete/', views.cover_letter_delete, name='cover_letter_delete'),
    path('<int:pk>/', views.resume_detail, name='resume_detail'),
    path('<int:pk>/analyze/', views.resume_analyze, name='resume_analyze'),
    path('<int:pk>/score/', views.resume_score, name='resume_score'),
    path('<int:pk>/analysis/', views.resume_analysis, name='resume_analysis'),
    path('<int:pk>/download/', views.resume_download, name='resume_download'),
    path('<int:pk>/delete/', views.resume_delete, name='resume_delete'),
]