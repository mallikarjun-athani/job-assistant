from django.conf import settings
from django.db import models
from django.utils import timezone

from jobs.models import Job


class ApplicationStatus(models.TextChoices):
    PREPARED = 'prepared', 'Prepared - Not Sent'
    APPLIED = 'applied', 'Application Sent'
    RESUME_VIEWED = 'resume_viewed', 'Resume Viewed'
    RECRUITER_CONTACTED = 'recruiter_contacted', 'Recruiter Contacted'
    INTERVIEWING = 'interviewing', 'Interviewing'
    OFFER = 'offer', 'Offer Received'
    REJECTED = 'rejected', 'Rejected'
    WITHDRAWN = 'withdrawn', 'Withdrawn'


class ApplyChannel(models.TextChoices):
    COMPANY_SITE = 'company_site', 'Company Careers Page'
    JOB_PORTAL = 'job_portal', 'Job Portal'
    EMAIL = 'email', 'Email'
    REFERRAL = 'referral', 'Referral / Network'
    LINKEDIN = 'linkedin', 'LinkedIn'
    AGENCY = 'agency', 'Recruiting Agency'
    OTHER = 'other', 'Other'


class JobApplication(models.Model):
    """A single job the user has applied to (or is preparing to apply to)."""

    PIPELINE_STAGES = [
        (ApplicationStatus.PREPARED, 'Prepared', '\U0001F4DD'),
        (ApplicationStatus.APPLIED, 'Application Sent', '\U0001F4E8'),
        (ApplicationStatus.RESUME_VIEWED, 'Resume Viewed', '\U0001F440'),
        (ApplicationStatus.RECRUITER_CONTACTED, 'Recruiter Contacted', '\U0001F4DE'),
        (ApplicationStatus.INTERVIEWING, 'Interviewing', '\U0001F5E3\uFE0F'),
        (ApplicationStatus.OFFER, 'Offer Received', '\U0001F389'),
    ]
    CLOSED_STATUSES = [ApplicationStatus.REJECTED, ApplicationStatus.WITHDRAWN]
    STATUS_TONES = {
        ApplicationStatus.PREPARED: 'neutral',
        ApplicationStatus.APPLIED: 'indigo',
        ApplicationStatus.RESUME_VIEWED: 'sky',
        ApplicationStatus.RECRUITER_CONTACTED: 'violet',
        ApplicationStatus.INTERVIEWING: 'amber',
        ApplicationStatus.OFFER: 'green',
        ApplicationStatus.REJECTED: 'red',
        ApplicationStatus.WITHDRAWN: 'slate',
    }
    STATUS_ICONS = {value: icon for value, _label, icon in PIPELINE_STAGES}
    STATUS_ICONS.update({
        ApplicationStatus.REJECTED: '\U0001F645',
        ApplicationStatus.WITHDRAWN: '\U0001F6D1',
    })

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='applications')
    job = models.ForeignKey(Job, on_delete=models.CASCADE, related_name='applications')
    resume = models.ForeignKey(
        'resumes.Resume',
        on_delete=models.SET_NULL,
        related_name='applications',
        null=True,
        blank=True,
    )
    status = models.CharField(max_length=50, choices=ApplicationStatus.choices, default=ApplicationStatus.PREPARED)
    apply_channel = models.CharField(max_length=30, choices=ApplyChannel.choices, default=ApplyChannel.COMPANY_SITE)
    match_score = models.PositiveSmallIntegerField(null=True, blank=True)
    cover_letter = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    follow_up_on = models.DateField(null=True, blank=True)
    follow_up_note = models.CharField(max_length=160, blank=True)
    applied_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    status_changed_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']
        unique_together = ['user', 'job']
        indexes = [
            models.Index(fields=['user', 'status']),
            models.Index(fields=['user', '-applied_at']),
        ]

    def __str__(self):
        return f'{self.user} - {self.job} ({self.get_status_display()})'

    @property
    def status_tone(self):
        return self.STATUS_TONES.get(self.status, 'neutral')

    @property
    def status_icon(self):
        return self.STATUS_ICONS.get(self.status, '\U0001F4CC')

    @property
    def is_open(self):
        return self.status not in self.CLOSED_STATUSES

    @property
    def awaiting_reply(self):
        return self.status in (ApplicationStatus.APPLIED, ApplicationStatus.RESUME_VIEWED)

    @property
    def days_open(self):
        start = self.sent_at or self.applied_at
        if not start:
            return 0
        return max((timezone.now() - start).days, 0)

    @property
    def follow_up_overdue(self):
        if not self.follow_up_on or not self.is_open:
            return False
        return self.follow_up_on < timezone.localdate()

    @property
    def reached_stage_index(self):
        """Index of the furthest pipeline stage this application has reached."""
        stages = [value for value, _label, _icon in self.PIPELINE_STAGES]
        if self.status in stages:
            return stages.index(self.status)
        reached = 0
        for event in self.events.all():
            if event.to_status in stages:
                reached = max(reached, stages.index(event.to_status))
        return reached

    @property
    def pipeline_state(self):
        """[(value, label, icon, state)] for the tracking stepper. state: done|current|todo."""
        current = self.reached_stage_index
        steps = []
        for index, (value, label, icon) in enumerate(self.PIPELINE_STAGES):
            if self.is_open:
                state = 'done' if index < current else ('current' if index == current else 'todo')
            else:
                state = 'done' if index < current else ('stopped' if index == current else 'todo')
            steps.append((value, label, icon, state))
        return steps


class ApplicationEvent(models.Model):
    """Immutable activity log entry for a tracked application."""

    class EventType(models.TextChoices):
        CREATED = 'created', 'Application added'
        STATUS_CHANGED = 'status_changed', 'Status updated'
        NOTE = 'note', 'Note added'
        DETAILS_UPDATED = 'details_updated', 'Details updated'
        RESUME_ATTACHED = 'resume_attached', 'Resume attached'
        COVER_LETTER_ADDED = 'cover_letter_added', 'Cover letter added'
        REMINDER_SET = 'reminder_set', 'Follow-up scheduled'
        REMINDER_CLEARED = 'reminder_cleared', 'Follow-up cleared'

    application = models.ForeignKey(JobApplication, on_delete=models.CASCADE, related_name='events')
    event_type = models.CharField(max_length=32, choices=EventType.choices)
    from_status = models.CharField(max_length=50, blank=True)
    to_status = models.CharField(max_length=50, blank=True)
    message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [models.Index(fields=['application', '-created_at'])]

    def __str__(self):
        return f'{self.get_event_type_display()} - {self.application}'

    @property
    def icon(self):
        return {
            self.EventType.CREATED: '\U0001F4E5',
            self.EventType.STATUS_CHANGED: '\U0001F504',
            self.EventType.NOTE: '\U0001F4DD',
            self.EventType.DETAILS_UPDATED: '\u270F\uFE0F',
            self.EventType.RESUME_ATTACHED: '\U0001F4C4',
            self.EventType.COVER_LETTER_ADDED: '\u2709\uFE0F',
            self.EventType.REMINDER_SET: '\U0001F4C5',
            self.EventType.REMINDER_CLEARED: '\u274C',
        }.get(self.event_type, '\u2022')

    @property
    def headline(self):
        if self.event_type == self.EventType.STATUS_CHANGED:
            return self.status_transition_label
        if self.event_type == self.EventType.CREATED:
            return f'Application tracked - status {self.application_status_label(self.to_status)}'
        return self.get_event_type_display()

    @property
    def status_transition_label(self):
        from_state = self.application_status_label(self.from_status)
        to_state = self.application_status_label(self.to_status)
        if not from_state:
            return f'Status set to {to_state}'
        return f'{from_state} \u2192 {to_state}'

    @staticmethod
    def application_status_label(value):
        return dict(ApplicationStatus.choices).get(value, value or 'Unknown')


# ---------------------------------------------------------------------------
# Adzuna live-search tracker (separate from the full JobApplication flow)
# ---------------------------------------------------------------------------

class TrackedJobStatus(models.TextChoices):
    VIEWED        = 'viewed',        'Viewed'
    CLICKED_APPLY = 'clicked_apply', 'Clicked Apply'
    APPLIED       = 'applied',       'Applied'
    UNDER_REVIEW  = 'under_review',  'Under Review'
    INTERVIEW     = 'interview',     'Interview'
    OFFER         = 'offer',         'Offer'
    REJECTED      = 'rejected',      'Rejected'


# Status ordering used to enforce forward-only transitions for auto-actions
_TRACKER_STATUS_ORDER = [
    TrackedJobStatus.VIEWED,
    TrackedJobStatus.CLICKED_APPLY,
    TrackedJobStatus.APPLIED,
    TrackedJobStatus.UNDER_REVIEW,
    TrackedJobStatus.INTERVIEW,
    TrackedJobStatus.OFFER,
    TrackedJobStatus.REJECTED,
]


def _tracker_status_rank(status):
    try:
        return _TRACKER_STATUS_ORDER.index(status)
    except ValueError:
        return -1


class TrackedJob(models.Model):
    """
    A live-search (Adzuna) job that the user has viewed or applied to.
    Keyed by (user, adzuna_job_id) — one row per user per Adzuna job.
    Status may only advance automatically (VIEWED → CLICKED_APPLY → APPLIED);
    manual updates (UNDER_REVIEW, INTERVIEW, OFFER, REJECTED) are unrestricted.
    """

    STATUS_BADGE_COLORS = {
        TrackedJobStatus.VIEWED:        'gray',
        TrackedJobStatus.CLICKED_APPLY: 'yellow',
        TrackedJobStatus.APPLIED:       'blue',
        TrackedJobStatus.UNDER_REVIEW:  'purple',
        TrackedJobStatus.INTERVIEW:     'orange',
        TrackedJobStatus.OFFER:         'green',
        TrackedJobStatus.REJECTED:      'red',
    }

    MANUAL_STATUSES = [
        TrackedJobStatus.UNDER_REVIEW,
        TrackedJobStatus.INTERVIEW,
        TrackedJobStatus.OFFER,
        TrackedJobStatus.REJECTED,
    ]

    user           = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='tracked_jobs')
    adzuna_job_id  = models.CharField(max_length=255)
    title          = models.CharField(max_length=500)
    company        = models.CharField(max_length=500, blank=True)
    location       = models.CharField(max_length=500, blank=True)
    redirect_url   = models.URLField(max_length=1000, blank=True)
    status         = models.CharField(max_length=30, choices=TrackedJobStatus.choices, default=TrackedJobStatus.VIEWED)
    applied_at     = models.DateTimeField(null=True, blank=True)
    created_at     = models.DateTimeField(auto_now_add=True)
    updated_at     = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [('user', 'adzuna_job_id')]
        ordering = ['-updated_at']

    def __str__(self):
        return f'{self.user} — {self.title} ({self.get_status_display()})'

    @property
    def status_color(self):
        return self.STATUS_BADGE_COLORS.get(self.status, 'gray')

    def advance_status(self, new_status):
        """
        Advance status only if new_status is strictly ahead of the current one
        (for automatic VIEWED / CLICKED_APPLY / APPLIED transitions).
        Returns True if saved, False if no change.
        """
        if _tracker_status_rank(new_status) > _tracker_status_rank(self.status):
            self.status = new_status
            self.save(update_fields=['status', 'updated_at'])
            return True
        return False

    def manual_update_status(self, new_status):
        """Unconditional status update for user-initiated changes."""
        if new_status not in TrackedJobStatus.values:
            return False
        if new_status == self.status:
            return False
        self.status = new_status
        self.save(update_fields=['status', 'updated_at'])
        return True


class TrackedJobEvent(models.Model):
    """Immutable timeline entry for a TrackedJob."""

    tracked_job = models.ForeignKey(TrackedJob, on_delete=models.CASCADE, related_name='events')
    status      = models.CharField(max_length=30, choices=TrackedJobStatus.choices)
    note        = models.CharField(max_length=500, blank=True)
    created_at  = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at']

    def __str__(self):
        return f'{self.tracked_job} → {self.status}'
