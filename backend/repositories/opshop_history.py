from datetime import datetime
from zoneinfo import ZoneInfo


_MELBOURNE = ZoneInfo("Australia/Melbourne")


def saved_pickup_counts_as_history(pickup_date, saved_at, task_status):
    """An early save prepares a snapshot without proving the pickup occurred."""
    if task_status == "COMPLETED" or not saved_at:
        return True
    try:
        timestamp = datetime.fromisoformat(saved_at)
        if timestamp.tzinfo is None:
            return False
        return timestamp.astimezone(_MELBOURNE).date() >= pickup_date
    except (TypeError, ValueError):
        return False
