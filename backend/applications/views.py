import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from jobs.models import Job
from jobs.services import calculate_match_score, get_latest_analyzed_resume_for_user

from .forms import ApplicationDetailsForm, ApplicationNoteForm, ApplicationStatusForm
from .models import ApplicationEvent, ApplicationStatus, ApplyChannel, JobApplication
from .services import (
    SORT_OPTIONS,
    STATUS_TABS,
    application_stats,
    change_status,
    filter_by_status,
    log_event,
    search_applications,
    sort_applications,
    start_tracking,
    status_counts,
)

logger = logging.getLogger(__name__)

PAGE_SIZE = 10


def _redirect_back(request, fallback_url):
    target = request.POST.get('next') or request.GET.get('next') or ''
    if target and url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}):
        return redirect(target)
    return redirect(fallback_url)


def _owned_application(request, pk):
    return get_object_or_404(
        JobApplication.objects.select_related('job', 'resume'),
        pk=pk,
        user=request.user,
    )


@login_required
def application_list(request):
    from .models import TrackedJob, TrackedJobStatus
    user_qs = JobApplication.objects.filter(user=request.user).select_related('job', 'resume')
    counts = status_counts(user_qs)
    stats = application_stats(user_qs)

    active_status = request.GET.get('status', 'all').strip() or 'all'
    search = request.GET.get('q', '').strip()
    sort = request.GET.get('sort', 'recent_activity').strip()

    applications = filter_by_status(user_qs, active_status)
    applications = search_applications(applications, search)
    applications = sort_applications(applications, sort)

    paginator = Paginator(applications.distinct(), PAGE_SIZE)
    page_obj = paginator.get_page(request.GET.get('page'))

    tabs = []
    for tab in STATUS_TABS:
        tabs.append({**tab, 'count': counts.get(tab['value'], 0), 'active': tab['value'] == active_status})

    upcoming = list(
        user_qs.filter(follow_up_on__isnull=False)
        .exclude(status__in=JobApplication.CLOSED_STATUSES)
        .order_by('follow_up_on')[:5]
    )

    # ── Adzuna tracker data ──
    tracker_filter = request.GET.get('tracker_status', 'all').strip() or 'all'
    tracked_qs = TrackedJob.objects.filter(user=request.user)
    if tracker_filter != 'all' and tracker_filter in TrackedJobStatus.values:
        tracked_qs = tracked_qs.filter(status=tracker_filter)
    tracked_jobs = list(tracked_qs.order_by('-updated_at'))
    tracker_status_counts = {}
    for tj in TrackedJob.objects.filter(user=request.user).values('status'):
        tracker_status_counts[tj['status']] = tracker_status_counts.get(tj['status'], 0) + 1
    tracker_total = sum(tracker_status_counts.values())

    return render(
        request,
        'applications/application_list.html',
        {
            'applications': page_obj.object_list,
            'page_obj': page_obj,
            'stats': stats,
            'status_tabs': tabs,
            'active_status': active_status,
            'search': search,
            'sort': sort,
            'sort_options': SORT_OPTIONS,
            'upcoming_follow_ups': upcoming,
            'status_choices': ApplicationStatus.choices,
            'total_count': counts['all'],
            # Tracker
            'tracked_jobs': tracked_jobs,
            'tracker_filter': tracker_filter,
            'tracker_status_counts': tracker_status_counts,
            'tracker_total': tracker_total,
            'tracked_job_status_choices': TrackedJobStatus.choices,
            'tracker_manual_statuses': [
                TrackedJobStatus.UNDER_REVIEW, TrackedJobStatus.INTERVIEW,
                TrackedJobStatus.OFFER, TrackedJobStatus.REJECTED,
            ],
        },
    )


@login_required
def application_detail(request, pk):
    application = _owned_application(request, pk)
    status_form = ApplicationStatusForm(instance=application)
    note_form = ApplicationNoteForm()
    details_form = ApplicationDetailsForm(instance=application)
    events = application.events.select_related()[:60]

    return render(
        request,
        'applications/application_detail.html',
        {
            'application': application,
            'events': events,
            'status_form': status_form,
            'note_form': note_form,
            'details_form': details_form,
            'resumes': request.user.resumes.all(),
            'status_choices': ApplicationStatus.choices,
            'apply_channel_choices': ApplyChannel.choices,
        },
    )


@login_required
@require_POST
def track_application(request, job_pk):
    """Start tracking a job the user applied to (idempotent per user + job)."""
    job = get_object_or_404(Job, pk=job_pk)
    requested_status = request.POST.get('status', ApplicationStatus.APPLIED)
    if requested_status not in ApplicationStatus.values:
        requested_status = ApplicationStatus.APPLIED
    channel = request.POST.get('apply_channel') or ApplyChannel.COMPANY_SITE
    if channel not in ApplyChannel.values:
        channel = ApplyChannel.COMPANY_SITE

    resume = get_latest_analyzed_resume_for_user(request.user)
    match_score = None
    if resume and getattr(resume, 'analysis', None):
        match_score = calculate_match_score(
            job,
            list(resume.analysis.skills or []),
            list(resume.analysis.target_roles or []),
        )

    application, created = start_tracking(
        request.user,
        job,
        status=requested_status,
        apply_channel=channel,
        resume=resume,
        match_score=match_score,
    )

    if created:
        messages.success(request, f'Tracking your application to {job.title} at {job.company_name or "this company"}.')
    else:
        messages.info(request, f'You are already tracking {job.title}.')
    return _redirect_back(request, reverse('applications:application_detail', args=[application.pk]))


@login_required
@require_POST
def application_update_status(request, pk):
    application = _owned_application(request, pk)
    form = ApplicationStatusForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'That application status could not be saved.')
        return _redirect_back(request, reverse('applications:application_detail', args=[pk]))

    new_status = form.cleaned_data['status']
    if change_status(application, new_status, message=request.POST.get('message', '')):
        messages.success(request, f'Status updated to "{application.get_status_display()}".')
    return _redirect_back(request, reverse('applications:application_detail', args=[pk]))


@login_required
@require_POST
def application_add_note(request, pk):
    application = _owned_application(request, pk)
    form = ApplicationNoteForm(request.POST)
    if form.is_valid():
        note = form.cleaned_data['note'].strip()
        if note:
            log_event(application, ApplicationEvent.EventType.NOTE, message=note)
            if not application.notes:
                application.notes = note
                application.save(update_fields=['notes', 'updated_at'])
            messages.success(request, 'Note added to the timeline.')
        else:
            messages.error(request, 'Write something before adding the note.')
    else:
        messages.error(request, 'That note could not be added.')
    return redirect('applications:application_detail', pk=pk)


@login_required
@require_POST
def application_update_details(request, pk):
    application = _owned_application(request, pk)
    previous_resume = application.resume_id
    previous_cover_letter = bool(application.cover_letter.strip())
    previous_follow_up = application.follow_up_on

    form = ApplicationDetailsForm(request.POST, instance=application)
    if not form.is_valid():
        for error in form.errors.values():
            messages.error(request, error[0])
        return redirect('applications:application_detail', pk=pk)

    application = form.save()
    if application.resume_id != previous_resume:
        log_event(
            application,
            ApplicationEvent.EventType.RESUME_ATTACHED,
            message=application.resume.original_filename if application.resume else 'Resume removed.',
        )
    if application.cover_letter.strip() and not previous_cover_letter:
        log_event(application, ApplicationEvent.EventType.COVER_LETTER_ADDED, message='Cover letter saved.')
    if application.follow_up_on != previous_follow_up:
        if application.follow_up_on:
            log_event(
                application,
                ApplicationEvent.EventType.REMINDER_SET,
                message=f'{application.follow_up_on:%b %d, %Y} - {application.follow_up_note or "Follow up"}',
            )
        else:
            log_event(application, ApplicationEvent.EventType.REMINDER_CLEARED, message='Follow-up cleared.')
    log_event(
        application,
        ApplicationEvent.EventType.DETAILS_UPDATED,
        message=f'Applied via {application.get_apply_channel_display()}.',
    )
    messages.success(request, 'Application details saved.')
    return redirect('applications:application_detail', pk=pk)


@login_required
def application_delete(request, pk):
    application = _owned_application(request, pk)
    if request.method == 'POST':
        job_label = f'{application.job.title} at {application.job.company_name or "this company"}'
        application.delete()
        messages.success(request, f'Stopped tracking your application to {job_label}.')
        return redirect('applications:application_list')

    return render(
        request,
        'applications/application_confirm_delete.html',
        {'application': application},
    )


# ---------------------------------------------------------------------------
# Adzuna live-search tracker views (JSON endpoints)
# ---------------------------------------------------------------------------

import json as _json
from django.views.decorators.http import require_http_methods
from .models import TrackedJob, TrackedJobStatus, TrackedJobEvent


def _csrf_json_response(status_code, data):
    from django.http import JsonResponse
    return JsonResponse(data, status=status_code)


@login_required
@require_POST
def track_job(request):
    """
    POST /applications/tracker/track/
    Body JSON: { action: "view"|"apply", id, title, company, location, url }
    Creates or advances a TrackedJob. Returns {ok, tracked_job_id, status}.
    """
    try:
        body = _json.loads(request.body)
    except _json.JSONDecodeError:
        return _csrf_json_response(400, {'ok': False, 'error': 'Invalid JSON'})

    action        = body.get('action', '').strip()
    adzuna_job_id = str(body.get('id') or '').strip()
    title         = str(body.get('title') or '').strip()[:500]
    company       = str(body.get('company') or '').strip()[:500]
    location_val  = str(body.get('location') or '').strip()[:500]
    redirect_url  = str(body.get('url') or '').strip()[:1000]

    if not adzuna_job_id:
        return _csrf_json_response(400, {'ok': False, 'error': 'Missing job id'})
    if action not in ('view', 'apply'):
        return _csrf_json_response(400, {'ok': False, 'error': 'Invalid action'})

    target_status = TrackedJobStatus.VIEWED if action == 'view' else TrackedJobStatus.CLICKED_APPLY

    tracked, created = TrackedJob.objects.get_or_create(
        user=request.user,
        adzuna_job_id=adzuna_job_id,
        defaults={
            'title':        title,
            'company':      company,
            'location':     location_val,
            'redirect_url': redirect_url,
            'status':       target_status,
        },
    )

    if created:
        TrackedJobEvent.objects.create(tracked_job=tracked, status=target_status, note=f'Action: {action}')
    else:
        # Update missing fields if they were empty
        updated_fields = []
        if not tracked.title and title:
            tracked.title = title; updated_fields.append('title')
        if not tracked.redirect_url and redirect_url:
            tracked.redirect_url = redirect_url; updated_fields.append('redirect_url')
        if updated_fields:
            tracked.save(update_fields=updated_fields + ['updated_at'])

        # Only advance if strictly ahead
        advanced = tracked.advance_status(target_status)
        if advanced:
            TrackedJobEvent.objects.create(tracked_job=tracked, status=target_status, note=f'Action: {action}')

    return _csrf_json_response(200, {
        'ok':             True,
        'tracked_job_id': tracked.pk,
        'status':         tracked.status,
        'created':        created,
    })


@login_required
@require_POST
def confirm_applied(request, pk):
    """
    POST /applications/tracker/confirm/<pk>/
    Body JSON: { confirmed: true|false }
    If confirmed, sets status to APPLIED and records applied_at.
    """
    tracked = get_object_or_404(TrackedJob, pk=pk, user=request.user)

    try:
        body = _json.loads(request.body)
    except _json.JSONDecodeError:
        return _csrf_json_response(400, {'ok': False, 'error': 'Invalid JSON'})

    if body.get('confirmed'):
        from django.utils import timezone as _tz
        # Only advance if currently at CLICKED_APPLY (guard against double-confirm)
        if tracked.status == TrackedJobStatus.CLICKED_APPLY:
            tracked.status     = TrackedJobStatus.APPLIED
            tracked.applied_at = _tz.now()
            tracked.save(update_fields=['status', 'applied_at', 'updated_at'])
            TrackedJobEvent.objects.create(tracked_job=tracked, status=TrackedJobStatus.APPLIED, note='User confirmed application.')

    return _csrf_json_response(200, {'ok': True, 'status': tracked.status})


@login_required
@require_http_methods(['PATCH'])
def update_tracked_status(request, pk):
    """
    PATCH /applications/tracker/applications/<pk>/status/
    Body JSON: { status: "<TrackedJobStatus value>" }
    Allows manual status updates; validates against TrackedJobStatus choices.
    """
    tracked = get_object_or_404(TrackedJob, pk=pk, user=request.user)

    try:
        body = _json.loads(request.body)
    except _json.JSONDecodeError:
        return _csrf_json_response(400, {'ok': False, 'error': 'Invalid JSON'})

    new_status = str(body.get('status') or '').strip()
    if new_status not in TrackedJobStatus.values:
        return _csrf_json_response(400, {'ok': False, 'error': f'Invalid status: {new_status}'})

    changed = tracked.manual_update_status(new_status)
    if changed:
        TrackedJobEvent.objects.create(tracked_job=tracked, status=new_status, note='Manual status update.')

    return _csrf_json_response(200, {'ok': True, 'status': tracked.status, 'changed': changed})


@login_required
def tracked_job_timeline(request, pk):
    """
    GET /applications/tracker/applications/<pk>/timeline/
    Returns the list of TrackedJobEvent entries for the given tracked job.
    """
    tracked = get_object_or_404(TrackedJob, pk=pk, user=request.user)
    events  = list(tracked.events.values('status', 'note', 'created_at'))
    for ev in events:
        ev['created_at'] = ev['created_at'].isoformat()
        ev['status_display'] = dict(TrackedJobStatus.choices).get(ev['status'], ev['status'])
    return _csrf_json_response(200, {'ok': True, 'events': events})
