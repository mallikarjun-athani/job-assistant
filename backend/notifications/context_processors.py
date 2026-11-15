from .services import get_unread_count


def notification_count(request):
    """Add unread notification count to every template context."""
    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated:
        return {'unread_notification_count': 0}
    try:
        return {'unread_notification_count': get_unread_count(user)}
    except Exception:
        return {'unread_notification_count': 0}
