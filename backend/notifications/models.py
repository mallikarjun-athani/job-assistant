from django.conf import settings
from django.db import models


class JobAlert(models.Model):
    """User preferences for automated job alert notifications."""

    class Frequency(models.TextChoices):
        INSTANT = 'instant', 'Instant'
        DAILY = 'daily', 'Daily Digest'
        WEEKLY = 'weekly', 'Weekly Digest'

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='job_alerts')
    keywords = models.CharField(max_length=500, help_text='Comma-separated keywords to match (e.g. Python, Django, React)')
    location = models.CharField(max_length=200, blank=True, help_text='Preferred job location')
    employment_type = models.CharField(max_length=80, blank=True, help_text='e.g. Full-time, Remote, Contract')
    experience_level = models.CharField(max_length=80, blank=True, help_text='e.g. Entry, Mid, Senior')
    use_resume_skills = models.BooleanField(default=True, help_text='Also match against your resume skills')
    frequency = models.CharField(max_length=10, choices=Frequency.choices, default=Frequency.DAILY)
    is_active = models.BooleanField(default=True)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'Alert: {self.keywords} ({self.get_frequency_display()}) — {self.user}'

    @property
    def keyword_list(self):
        return [kw.strip() for kw in self.keywords.split(',') if kw.strip()]


class Notification(models.Model):
    """In-app notification for the user."""

    class Category(models.TextChoices):
        JOB_ALERT = 'job_alert', 'New Job Match'
        APPLICATION_UPDATE = 'app_update', 'Application Update'
        RESUME_SCORED = 'resume_scored', 'Resume Scored'
        SYSTEM = 'system', 'System'

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='notifications')
    category = models.CharField(max_length=20, choices=Category.choices, default=Category.JOB_ALERT)
    title = models.CharField(max_length=255)
    message = models.TextField()
    link = models.CharField(max_length=500, blank=True, help_text='URL to navigate when clicked')
    is_read = models.BooleanField(default=False)
    is_emailed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['user', 'is_read', '-created_at']),
        ]

    def __str__(self):
        return f'{self.title} — {self.user}'

    @property
    def icon(self):
        return {
            self.Category.JOB_ALERT: '🔔',
            self.Category.APPLICATION_UPDATE: '📋',
            self.Category.RESUME_SCORED: '📊',
            self.Category.SYSTEM: '⚙️',
        }.get(self.category, '🔔')

    @property
    def time_ago(self):
        from django.utils import timezone
        delta = timezone.now() - self.created_at
        seconds = int(delta.total_seconds())
        if seconds < 60:
            return 'just now'
        minutes = seconds // 60
        if minutes < 60:
            return f'{minutes}m ago'
        hours = minutes // 60
        if hours < 24:
            return f'{hours}h ago'
        days = hours // 24
        if days < 7:
            return f'{days}d ago'
        return self.created_at.strftime('%b %d')
