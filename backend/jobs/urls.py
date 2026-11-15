from django.urls import path

from . import views

app_name = 'jobs'

urlpatterns = [
    path('', views.job_list, name='job_list'),
    path('search/', views.search_jobs, name='search'),
    path('match-resume/', views.match_resume_jobs, name='match_resume'),
    path('discover/', views.discover_jobs, name='discover'),
    path('<int:pk>/', views.job_detail, name='job_detail'),
]
