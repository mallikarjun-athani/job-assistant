from django.db.models import Count

from .models import ApplicationStatus, JobApplication, TrackedJob


_AWAITING_REPLY = (ApplicationStatus.APPLIED, ApplicationStatus.RESUME_VIEWED)


def application_badges(request):
    """Sidebar counters for the Applications section (anonymous users get nothing)."""
    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated:
        return {'open_applications': 0, 'awaiting_applications': 0}

    try:
        counts = {
            row['status']: row['total']
            for row in JobApplication.objects.filter(user=user).values('status').annotate(total=Count('id'))
        }
    except Exception:
        return {'open_applications': 0, 'awaiting_applications': 0}

    open_count = sum(count for status, count in counts.items() if status not in JobApplication.CLOSED_STATUSES)
    awaiting = sum(counts.get(status, 0) for status in _AWAITING_REPLY)
    return {'open_applications': open_count, 'awaiting_applications': awaiting}


def active_section(request):
    """Current app namespace + url name, used to highlight the active sidebar link."""
    match = getattr(request, 'resolver_match', None)
    if match is None:
        return {'active_section': '', 'active_url_name': ''}
    return {
        'active_section': match.app_name or 'accounts',
        'active_url_name': match.url_name or '',
    }


def tracked_job_ids(request):
    """Job ids the signed-in user already tracks, so cards can show the right action."""
    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated:
        return {'tracked_job_ids': frozenset()}

    try:
        job_ids = frozenset(
            JobApplication.objects.filter(user=user).values_list('job_id', flat=True)
        )
    except Exception:
        job_ids = frozenset()
    return {'tracked_job_ids': job_ids}


def adzuna_tracker_statuses(request):
    """
    Returns a dict { adzuna_job_id: status } for all TrackedJobs belonging
    to the current user. Templates use this to show "Viewed" / "Applied"
    badges on live Adzuna search result cards without extra per-card queries.
    """
    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated:
        return {'adzuna_tracker_statuses': {}}

    try:
        statuses = dict(
            TrackedJob.objects.filter(user=user).values_list('adzuna_job_id', 'status')
        )
    except Exception:
        statuses = {}
    return {'adzuna_tracker_statuses': statuses}

