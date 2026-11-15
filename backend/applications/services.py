import logging

from django.db.models import Count, F, Q
from django.utils import timezone

from .models import ApplyChannel, ApplicationEvent, ApplicationStatus, JobApplication, TrackedJob, TrackedJobEvent, TrackedJobStatus
from jobs.models import Job
from resumes.models import CoverLetter
from notifications.models import Notification

logger = logging.getLogger(__name__)


STATUS_TABS = [
    {'value': 'all', 'label': 'All', 'icon': '\U0001F4CB'},
    {'value': 'open', 'label': 'In Progress', 'icon': '\U0001F504'},
    {'value': ApplicationStatus.PREPARED, 'label': 'Prepared', 'icon': '\U0001F4DD'},
    {'value': ApplicationStatus.APPLIED, 'label': 'Sent', 'icon': '\U0001F4E8'},
    {'value': ApplicationStatus.RESUME_VIEWED, 'label': 'Resume Viewed', 'icon': '\U0001F440'},
    {'value': ApplicationStatus.RECRUITER_CONTACTED, 'label': 'Recruiter', 'icon': '\U0001F4DE'},
    {'value': ApplicationStatus.INTERVIEWING, 'label': 'Interviewing', 'icon': '\U0001F5E3\uFE0F'},
    {'value': ApplicationStatus.OFFER, 'label': 'Offer', 'icon': '\U0001F389'},
    {'value': ApplicationStatus.REJECTED, 'label': 'Rejected', 'icon': '\U0001F645'},
    {'value': ApplicationStatus.WITHDRAWN, 'label': 'Withdrawn', 'icon': '\U0001F6D1'},
]

SORT_OPTIONS = [
    {'value': 'recent_activity', 'label': 'Recent activity'},
    {'value': 'newest', 'label': 'Newest first'},
    {'value': 'oldest', 'label': 'Oldest first'},
    {'value': 'company', 'label': 'Company A-Z'},
    {'value': 'follow_up', 'label': 'Follow-up date'},
    {'value': 'status', 'label': 'Pipeline stage'},
]

SORT_MAP = {
    'newest': ('-applied_at',),
    'oldest': ('applied_at',),
    'company': ('job__company_name', 'job__title'),
    'follow_up': ('follow_up_on', 'updated_at'),
    'status': ('status', '-updated_at'),
}

_AWAITING_REPLY = [ApplicationStatus.APPLIED, ApplicationStatus.RESUME_VIEWED]
_RESPONSES = [
    ApplicationStatus.RESUME_VIEWED,
    ApplicationStatus.RECRUITER_CONTACTED,
    ApplicationStatus.INTERVIEWING,
    ApplicationStatus.OFFER,
]


def status_counts(queryset):
    """Return {status_or_group: count} for every dashboard tab plus raw statuses."""
    counts = {row['status']: row['total'] for row in queryset.values('status').annotate(total=Count('id'))}
    total = sum(counts.values())
    sent = sum(count for status, count in counts.items() if status != ApplicationStatus.PREPARED)
    open_count = sum(
        count for status, count in counts.items() if status not in JobApplication.CLOSED_STATUSES
    )
    awaiting = sum(counts.get(status, 0) for status in _AWAITING_REPLY)
    return {
        'all': total,
        'open': open_count,
        ApplicationStatus.PREPARED: counts.get(ApplicationStatus.PREPARED, 0),
        ApplicationStatus.APPLIED: counts.get(ApplicationStatus.APPLIED, 0),
        ApplicationStatus.RESUME_VIEWED: counts.get(ApplicationStatus.RESUME_VIEWED, 0),
        ApplicationStatus.RECRUITER_CONTACTED: counts.get(ApplicationStatus.RECRUITER_CONTACTED, 0),
        ApplicationStatus.INTERVIEWING: counts.get(ApplicationStatus.INTERVIEWING, 0),
        ApplicationStatus.OFFER: counts.get(ApplicationStatus.OFFER, 0),
        ApplicationStatus.REJECTED: counts.get(ApplicationStatus.REJECTED, 0),
        ApplicationStatus.WITHDRAWN: counts.get(ApplicationStatus.WITHDRAWN, 0),
        'awaiting': awaiting,
        'sent': sent,
    }


def application_stats(queryset):
    """Headline numbers for the applications overview."""
    counts = status_counts(queryset)
    responded = sum(counts.get(status, 0) for status in _RESPONSES)
    sent = counts['sent']
    stats = {
        'total': counts['all'],
        'sent': sent,
        'prepared': counts[ApplicationStatus.PREPARED],
        'awaiting': counts['awaiting'],
        'interviews': counts[ApplicationStatus.INTERVIEWING],
        'offers': counts[ApplicationStatus.OFFER],
        'rejected': counts[ApplicationStatus.REJECTED] + counts[ApplicationStatus.WITHDRAWN],
        'open': counts['open'],
        'response_rate': round(responded * 100 / sent) if sent else 0,
    }

    responded_rows = list(
        queryset.filter(status__in=_RESPONSES).exclude(sent_at__isnull=True).values_list('sent_at', 'status_changed_at')
    )
    durations = [
        (changed - sent).days
        for sent, changed in responded_rows
        if sent and changed and (changed - sent).days >= 0
    ]
    stats['avg_response_days'] = round(sum(durations) / len(durations)) if durations else None
    return stats


def filter_by_status(queryset, value):
    """Narrow an application queryset to a status tab. Unknown values return everything."""
    if not value or value == 'all':
        return queryset
    if value == 'open':
        return queryset.exclude(status__in=JobApplication.CLOSED_STATUSES)
    if value == 'awaiting':
        return queryset.filter(status__in=_AWAITING_REPLY)
    if value in ApplicationStatus.values:
        return queryset.filter(status=value)
    return queryset


def search_applications(queryset, term):
    term = (term or '').strip()
    if not term:
        return queryset
    return queryset.filter(
        Q(job__title__icontains=term)
        | Q(job__company_name__icontains=term)
        | Q(job__location__icontains=term)
        | Q(notes__icontains=term)
        | Q(cover_letter__icontains=term)
        | Q(follow_up_note__icontains=term)
    )


def sort_applications(queryset, value):
    if value == 'follow_up':
        return queryset.order_by(F('follow_up_on').asc(nulls_last=True), '-updated_at')
    if value == 'status':
        return queryset.order_by('status', '-updated_at')
    return queryset.order_by(*SORT_MAP.get(value, ('-updated_at',)))


def log_event(application, event_type, message='', from_status='', to_status=''):
    return ApplicationEvent.objects.create(
        application=application,
        event_type=event_type,
        message=message or '',
        from_status=from_status or '',
        to_status=to_status or '',
    )


def start_tracking(user, job, status=ApplicationStatus.APPLIED, apply_channel=None, resume=None, match_score=None):
    """Create a tracked application, or return the existing one for this user/job."""
    application, created = JobApplication.objects.get_or_create(
        user=user,
        job=job,
        defaults={
            'status': status,
            'apply_channel': apply_channel or ApplyChannel.COMPANY_SITE,
            'resume': resume,
            'match_score': match_score,
        },
    )
    if created:
        if application.status != ApplicationStatus.PREPARED:
            application.sent_at = application.applied_at
        application.status_changed_at = application.applied_at
        application.save(update_fields=['sent_at', 'status_changed_at'])
        log_event(
            application,
            ApplicationEvent.EventType.CREATED,
            message=f'Tracked from {job.source or "job board"}.',
            to_status=application.status,
        )
    return application, created


def change_status(application, new_status, message=''):
    """Move an application to a new status, stamping sent_at and logging the transition."""
    if new_status not in ApplicationStatus.values or new_status == application.status:
        return False

    previous = application.status
    application.status = new_status
    application.status_changed_at = timezone.now()
    update_fields = ['status', 'status_changed_at', 'updated_at']
    if new_status != ApplicationStatus.PREPARED and application.sent_at is None:
        application.sent_at = application.status_changed_at
        update_fields.append('sent_at')
    application.save(update_fields=update_fields)
    log_event(
        application,
        ApplicationEvent.EventType.STATUS_CHANGED,
        message=message.strip(),
        from_status=previous,
        to_status=new_status,
    )
    return True


def generate_tailored_cover_letter_text(user, job_title, company_name, job_description, resume=None):
    """Generate a tailored cover letter using Groq AI if available, or fall back to an elegant template."""
    candidate_profile = ""
    skills = []
    if resume and hasattr(resume, 'analysis') and resume.analysis:
        try:
            from resumes.services import build_candidate_profile
            candidate_profile = build_candidate_profile(resume)
            skills = list(resume.analysis.skills or [])
        except Exception:
            pass

    user_name = user.get_full_name() or user.first_name or user.email.split('@')[0].title()
    desc = job_description or f"{job_title} at {company_name}"

    if not candidate_profile:
        candidate_profile = f"Name: {user_name}\nEmail: {user.email}\nTarget Role: {job_title}\nSkills: {', '.join(skills[:8])}"

    # Attempt Groq AI generation
    try:
        from ai_assistant.services import GroqCoverLetterWriter
        writer = GroqCoverLetterWriter()
        generated = writer.generate_cover_letter(candidate_profile, desc[:4000])
        if generated and len(generated.strip()) > 50:
            return generated.strip()
    except Exception as exc:
        logger.debug('Groq cover letter generation fallback triggered: %s', exc)

    # Polished fallback template
    skills_text = ", ".join(skills[:5]) if skills else "modern industry software and problem-solving"
    return (
        f"Dear Hiring Team at {company_name or 'the organization'},\n\n"
        f"I am writing to express my strong interest in the {job_title or 'open'} position. "
        f"With practical experience and skills in {skills_text}, I am excited about the opportunity "
        f"to contribute meaningfully to {company_name or 'your team'}.\n\n"
        f"My background demonstrates a commitment to delivering clean, effective solutions and collaborating "
        f"efficiently in dynamic engineering environments. I am confident that my technical skills, adaptability, "
        f"and passion make me a valuable addition to your team.\n\n"
        f"Thank you for considering my application. I welcome the opportunity to discuss how my qualifications "
        f"can support your upcoming initiatives.\n\n"
        f"Sincerely,\n"
        f"{user_name}\n"
        f"{user.email}"
    )
