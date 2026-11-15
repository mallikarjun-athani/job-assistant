from django.contrib import admin

from .models import CoverLetter, Resume, ResumeAnalysis, ResumeScore


@admin.register(Resume)
class ResumeAdmin(admin.ModelAdmin):
	list_display = ('user', 'original_filename', 'file_type', 'file_size', 'uploaded_at', 'updated_at')
	list_filter = ('file_type', 'uploaded_at')
	search_fields = ('user__email', 'original_filename')
	readonly_fields = ('uploaded_at', 'updated_at')


@admin.register(ResumeAnalysis)
class ResumeAnalysisAdmin(admin.ModelAdmin):
	list_display = ('resume', 'created_at', 'updated_at')
	search_fields = ('resume__original_filename', 'resume__user__email')
	readonly_fields = ('created_at', 'updated_at')


@admin.register(ResumeScore)
class ResumeScoreAdmin(admin.ModelAdmin):
	list_display = ('resume', 'status', 'score', 'provider', 'scored_at', 'updated_at')
	list_filter = ('status', 'provider')
	search_fields = ('resume__original_filename', 'resume__user__email')
	readonly_fields = ('created_at', 'updated_at', 'raw')


@admin.register(CoverLetter)
class CoverLetterAdmin(admin.ModelAdmin):
	list_display = ('user', 'job_title', 'company_name', 'created_at')
	list_filter = ('created_at',)
	search_fields = ('user__email', 'job_title', 'company_name', 'content')
	readonly_fields = ('created_at', 'updated_at')

