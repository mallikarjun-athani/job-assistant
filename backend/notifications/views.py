import json
import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from .forms import JobAlertForm
from .models import JobAlert, Notification
from .services import get_recent_notifications, get_unread_count, mark_all_read, process_single_alert

logger = logging.getLogger(__name__)


@login_required
def alert_list(request):
    """List user's job alerts and provide a form to create a new one."""
    alerts = JobAlert.objects.filter(user=request.user)
    form = JobAlertForm(request.POST or None)

    if request.method == 'POST' and form.is_valid():
        alert = form.save(commit=False)
        alert.user = request.user
        alert.save()
        messages.success(request, f'Job alert created for "{alert.keywords}".')

        # Run the alert immediately to find existing matches
        try:
            match_count = process_single_alert(alert)
            if match_count:
                messages.info(request, f'Found {match_count} existing job{"s" if match_count != 1 else ""} matching your alert!')
        except Exception:
            logger.exception('Error running initial alert check for alert_id=%s.', alert.pk)

        return redirect('notifications:alert_list')

    return render(request, 'notifications/alert_list.html', {
        'alerts': alerts,
        'form': form,
    })


@login_required
def alert_edit(request, pk):
    """Edit an existing job alert."""
    alert = get_object_or_404(JobAlert, pk=pk, user=request.user)
    form = JobAlertForm(request.POST or None, instance=alert)

    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Alert updated.')
        return redirect('notifications:alert_list')

    return render(request, 'notifications/alert_edit.html', {
        'alert': alert,
        'form': form,
    })


@login_required
@require_POST
def alert_toggle(request, pk):
    """Toggle an alert on/off."""
    alert = get_object_or_404(JobAlert, pk=pk, user=request.user)
    alert.is_active = not alert.is_active
    alert.save(update_fields=['is_active', 'updated_at'])
    state = 'enabled' if alert.is_active else 'paused'
    messages.success(request, f'Alert {state}.')
    return redirect('notifications:alert_list')


@login_required
@require_POST
def alert_delete(request, pk):
    """Delete a job alert."""
    alert = get_object_or_404(JobAlert, pk=pk, user=request.user)
    alert.delete()
    messages.success(request, 'Alert deleted.')
    return redirect('notifications:alert_list')


@login_required
@require_POST
def alert_check_now(request, pk):
    """Manually trigger a check for new matching jobs."""
    alert = get_object_or_404(JobAlert, pk=pk, user=request.user)
    try:
        match_count = process_single_alert(alert)
        if match_count:
            messages.success(request, f'Found {match_count} new matching job{"s" if match_count != 1 else ""}!')
        else:
            messages.info(request, 'No new jobs matching this alert right now.')
    except Exception:
        logger.exception('Error checking alert_id=%s.', alert.pk)
        messages.error(request, 'Could not check for matching jobs. Please try again.')
    return redirect('notifications:alert_list')


@login_required
def notification_list(request):
    """List all notifications for the user."""
    notifications = Notification.objects.filter(user=request.user).order_by('-created_at')[:50]
    unread_count = get_unread_count(request.user)
    return render(request, 'notifications/notification_list.html', {
        'notifications': notifications,
        'unread_count': unread_count,
    })


@login_required
@require_POST
def mark_read(request, pk):
    """Mark a single notification as read."""
    notification = get_object_or_404(Notification, pk=pk, user=request.user)
    notification.is_read = True
    notification.save(update_fields=['is_read'])
    # If the notification has a link, redirect there
    if notification.link:
        return redirect(notification.link)
    return redirect('notifications:notification_list')


@login_required
@require_POST
def mark_all_notifications_read(request):
    """Mark all notifications as read."""
    mark_all_read(request.user)
    messages.success(request, 'All notifications marked as read.')
    return redirect('notifications:notification_list')


# ── JSON endpoints for the notification bell dropdown ──

@login_required
def api_notifications(request):
    """JSON: return recent notifications + unread count for the bell dropdown."""
    notifications = get_recent_notifications(request.user, limit=8)
    unread = get_unread_count(request.user)
    data = {
        'unread_count': unread,
        'notifications': [
            {
                'id': n.pk,
                'icon': n.icon,
                'title': n.title,
                'message': n.message[:120],
                'link': n.link,
                'is_read': n.is_read,
                'time_ago': n.time_ago,
                'category': n.get_category_display(),
            }
            for n in notifications
        ],
    }
    return JsonResponse(data)


@login_required
@require_POST
def api_mark_read(request):
    """JSON: mark specific or all notifications as read."""
    try:
        body = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({'ok': False, 'error': 'Invalid JSON'}, status=400)

    notification_id = body.get('id')
    if notification_id == 'all':
        count = mark_all_read(request.user)
        return JsonResponse({'ok': True, 'marked': count})

    if notification_id:
        try:
            n = Notification.objects.get(pk=notification_id, user=request.user)
            n.is_read = True
            n.save(update_fields=['is_read'])
            return JsonResponse({'ok': True})
        except Notification.DoesNotExist:
            return JsonResponse({'ok': False, 'error': 'Not found'}, status=404)

    return JsonResponse({'ok': False, 'error': 'Provide id or "all"'}, status=400)
