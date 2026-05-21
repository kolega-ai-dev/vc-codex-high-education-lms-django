from .permissions import get_role


def navigation(request):
    if not request.user.is_authenticated:
        return {"current_role": None, "unread_notifications_count": 0}
    unread_count = request.user.notifications.filter(read_at__isnull=True).count()
    return {
        "current_role": get_role(request.user),
        "unread_notifications_count": unread_count,
    }
