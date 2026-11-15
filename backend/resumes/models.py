from pathlib import PurePosixPath

from django.conf import settings
from django.db import models

from .validators import validate_resume_file


def resume_upload_to(instance, filename):
	return f'resumes/user_{instance.user_id}/{filename}'


class Resume(models.Model):
	class FileType(models.TextChoices):
		PDF = 'PDF', 'PDF'
		DOCX = 'DOCX', 'DOCX'

	user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='resumes')
	file = models.FileField(upload_to=resume_upload_to, validators=[validate_resume_file])
	original_filename = models.CharField(max_length=255)
	file_type = models.CharField(max_length=4, choices=FileType.choices)
	file_size = models.PositiveBigIntegerField()
	extracted_text = models.TextField()
	uploaded_at = models.DateTimeField(auto_now_add=True)
	updated_at = models.DateTimeField(auto_now=True)

	class Meta:
		ordering = ['-uploaded_at']

	def __str__(self):
		return self.original_filename

	@property
	def file_size_display(self):
		if self.file_size < 1024 * 1024:
			return f'{self.file_size / 1024:.0f} KB'
		return f'{self.file_size / (1024 * 1024):.1f} MB'

	@staticmethod
	def clean_original_filename(filename):
		return PurePosixPath(str(filename).replace('\\', '/')).name[:255]


class ResumeAnalysis(models.Model):
	resume = models.OneToOneField(Resume, on_delete=models.CASCADE, related_name='analysis')
	personal_info = models.JSONField(default=dict)
	summary = models.TextField(blank=True, null=True)
	skills = models.JSONField(default=list)
	education = models.JSONField(default=list)
	experience = models.JSONField(default=list)
	projects = models.JSONField(default=list)
	certifications = models.JSONField(default=list)
	languages = models.JSONField(default=list)
	keywords = models.JSONField(default=list)
	target_roles = models.JSONField(default=list)
	created_at = models.DateTimeField(auto_now_add=True)
	updated_at = models.DateTimeField(auto_now=True)

	def __str__(self):
		return f'Analysis for {self.resume}'


class ResumeScore(models.Model):
	"""ATS resume score returned by the VeriWorkly ATS Engine."""

	class Status(models.TextChoices):
		PENDING = 'pending', 'Scoring queued'
		SCORED = 'scored', 'Scored'
		FAILED = 'failed', 'Scoring failed'
		UNAVAILABLE = 'unavailable', 'Scoring unavailable'

	class Provider(models.TextChoices):
		VERIWORKLY = 'veriworkly', 'VeriWorkly ATS Engine'

	resume = models.OneToOneField(Resume, on_delete=models.CASCADE, related_name='score')
	provider = models.CharField(max_length=32, choices=Provider.choices, default=Provider.VERIWORKLY)
	job_description = models.TextField(blank=True, help_text='Optional job description for targeted ATS scoring.')
	status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
	score = models.PositiveSmallIntegerField(null=True, blank=True)
	sections = models.JSONField(default=dict)
	strengths = models.JSONField(default=list)
	improvements = models.JSONField(default=list)
	suggested_summary = models.TextField(blank=True)
	error = models.TextField(blank=True)
	raw = models.JSONField(default=dict)
	request_id = models.CharField(max_length=64, blank=True)
	credits_used = models.PositiveIntegerField(null=True, blank=True)
	scored_at = models.DateTimeField(null=True, blank=True)
	created_at = models.DateTimeField(auto_now_add=True)
	updated_at = models.DateTimeField(auto_now=True)

	class Meta:
		ordering = ['-created_at']

	def __str__(self):
		return f'Score for {self.resume}'

	@property
	def is_available(self):
		return self.status == self.Status.SCORED and self.score is not None

	@property
	def label(self):
		if self.score is None:
			return 'Not scored'
		if self.score >= 85:
			return 'Excellent'
		if self.score >= 70:
			return 'Strong'
		if self.score >= 50:
			return 'Needs work'
		return 'Weak'

	@property
	def tone(self):
		if self.score is None:
			return 'slate'
		if self.score >= 85:
			return 'green'
		if self.score >= 70:
			return 'indigo'
		if self.score >= 50:
			return 'amber'
		return 'red'

	@property
	def ring_color(self):
		return {
			'green': '#10b981',
			'indigo': '#4f46e5',
			'amber': '#f59e0b',
			'red': '#ef4444',
			'slate': '#cbd5e1',
		}[self.tone]


class CoverLetter(models.Model):
	user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='cover_letters')
	resume = models.ForeignKey(Resume, on_delete=models.SET_NULL, null=True, blank=True, related_name='cover_letters')
	job = models.ForeignKey('jobs.Job', on_delete=models.SET_NULL, null=True, blank=True, related_name='cover_letters')
	job_title = models.CharField(max_length=255, blank=True)
	company_name = models.CharField(max_length=255, blank=True)
	job_description = models.TextField()
	candidate_profile = models.TextField(blank=True)
	content = models.TextField()
	created_at = models.DateTimeField(auto_now_add=True)
	updated_at = models.DateTimeField(auto_now=True)

	class Meta:
		ordering = ['-created_at']

	def __str__(self):
		return f'Cover letter for {self.display_role}'

	@property
	def display_role(self):
		if self.job_title and self.company_name:
			return f'{self.job_title} at {self.company_name}'
		return self.job_title or self.company_name or 'a job'

	@property
	def word_count(self):
		return len(self.content.split())
