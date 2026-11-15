"""Services for checking job alerts and creating notifications."""

import logging

from django.conf import settings
from django.core.mail import send_mail
from django.db.models import Q
from django.utils import timezone

from jobs.models import Job
from jobs.services import get_latest_analyzed_resume_for_user

from .models import JobAlert, Notification

logger = logging.getLogger(__name__)


def check_alert_matches(alert):
    """Find new jobs matching a JobAlert since its last check.

    Returns a QuerySet of matching Job objects.
    """
    if alert.last_checked_at:
        since = alert.last_checked_at
        jobs_qs = Job.objects.filter(
            Q(created_at__gte=since) | Q(last_seen_at__gte=since)
        )
    else:
        jobs_qs = Job.objects.all()

    # Keyword matching: at least one keyword must appear in title, description, or category
    keyword_q = Q()
    for kw in alert.keyword_list:
        keyword_q |= (
            Q(title__icontains=kw) |
            Q(description__icontains=kw) |
            Q(category__icontains=kw)
        )
    if keyword_q:
        jobs_qs = jobs_qs.filter(keyword_q)

    # Location filter
    if alert.location:
        location_q = Q()
        for loc_part in alert.location.split(','):
            loc_part = loc_part.strip()
            if loc_part:
                location_q |= Q(location__icontains=loc_part)
        if location_q:
            jobs_qs = jobs_qs.filter(location_q)

    # Employment type filter
    if alert.employment_type:
        jobs_qs = jobs_qs.filter(employment_type__icontains=alert.employment_type)

    # Experience level filter
    if alert.experience_level:
        exp = alert.experience_level.lower()
        jobs_qs = jobs_qs.filter(
            Q(title__icontains=exp) |
            Q(description__icontains=exp) |
            Q(experience_level__icontains=exp)
        )

    # Resume skills matching (bonus filter: widen the pool)
    if alert.use_resume_skills:
        resume = get_latest_analyzed_resume_for_user(alert.user)
        if resume and hasattr(resume, 'analysis') and resume.analysis:
            skills = list(resume.analysis.skills or [])[:10]
            if skills:
                skill_q = Q()
                for skill in skills:
                    skill_q |= (
                        Q(title__icontains=skill) |
                        Q(description__icontains=skill)
                    )
                # Use OR with existing results to widen matches
                resume_jobs = Job.objects.filter(
                    Q(created_at__gte=since) | Q(last_seen_at__gte=since)
                ).filter(skill_q)
                jobs_qs = (jobs_qs | resume_jobs).distinct()

    return jobs_qs.order_by('-created_at')[:50]


def create_job_alert_notifications(alert, matching_jobs):
    """Create in-app notifications for matching jobs and return the count."""
    if not matching_jobs:
        return 0

    count = len(matching_jobs)

    if count == 1:
        job = matching_jobs[0]
        title = f'New job match: {job.title}'
        message = f'{job.title} at {job.company_name or "a company"}'
        if job.location:
            message += f' in {job.location}'
        link = f'/jobs/{job.pk}/'
    else:
        titles = [j.title for j in matching_jobs[:3]]
        title = f'{count} new jobs match your alert'
        message = ', '.join(titles)
        if count > 3:
            message += f' and {count - 3} more'
        link = '/jobs/'

    Notification.objects.create(
        user=alert.user,
        category=Notification.Category.JOB_ALERT,
        title=title,
        message=message,
        link=link,
    )
    return count


def send_alert_email(alert, matching_jobs):
    """Send an email digest for matching jobs."""
    if not matching_jobs:
        return False

    count = len(matching_jobs)
    user = alert.user
    subject = f'🔔 {count} new job{"s" if count != 1 else ""} match{"" if count != 1 else "es"} your alert — AutoApply AI'

    job_lines = []
    for job in matching_jobs[:10]:
        line = f'• {job.title}'
        if job.company_name:
            line += f' at {job.company_name}'
        if job.location:
            line += f' ({job.location})'
        job_lines.append(line)

    body = (
        f'Hello {user.first_name or "there"},\n\n'
        f'We found {count} new job{"s" if count != 1 else ""} matching your alert '
        f'for "{alert.keywords}":\n\n'
        + '\n'.join(job_lines) +
        ('\n\n...and more!' if count > 10 else '') +
        '\n\nLog in to AutoApply AI to view details and apply.\n\n'
        '— AutoApply AI Team'
    )

    try:
        send_mail(
            subject,
            body,
            getattr(settings, 'DEFAULT_FROM_EMAIL', 'noreply@autoapply.ai'),
            [user.email],
            fail_silently=False,
        )
        return True
    except Exception:
        logger.exception('Failed to send alert email to user_id=%s for alert_id=%s.', user.pk, alert.pk)
        return False


def process_single_alert(alert):
    """Check one alert, create notifications, send email if configured. Returns match count."""
    matching_jobs = list(check_alert_matches(alert))

    if not matching_jobs:
        alert.last_checked_at = timezone.now()
        alert.save(update_fields=['last_checked_at', 'updated_at'])
        return 0

    count = create_job_alert_notifications(alert, matching_jobs)

    # Send email if SMTP is configured
    email_host = getattr(settings, 'EMAIL_HOST_USER', '')
    if email_host:
        send_alert_email(alert, matching_jobs)

    alert.last_checked_at = timezone.now()
    alert.save(update_fields=['last_checked_at', 'updated_at'])

    logger.info('Alert %s matched %d jobs for user_id=%s.', alert.pk, count, alert.user_id)
    return count


def process_all_alerts(frequency=None):
    """Process all active alerts, optionally filtered by frequency."""
    alerts = JobAlert.objects.filter(is_active=True).select_related('user')
    if frequency:
        alerts = alerts.filter(frequency=frequency)

    total_matches = 0
    total_alerts = 0
    for alert in alerts:
        try:
            matches = process_single_alert(alert)
            total_matches += matches
            total_alerts += 1
        except Exception:
            logger.exception('Error processing alert_id=%s.', alert.pk)

    return total_alerts, total_matches


def get_unread_count(user):
    """Return the number of unread notifications for a user."""
    return Notification.objects.filter(user=user, is_read=False).count()


def get_recent_notifications(user, limit=10):
    """Return the most recent notifications for a user."""
    return list(Notification.objects.filter(user=user).order_by('-created_at')[:limit])


def mark_all_read(user):
    """Mark all notifications as read for a user."""
    return Notification.objects.filter(user=user, is_read=False).update(is_read=True)
