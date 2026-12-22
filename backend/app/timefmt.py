"""Times as parents and staff in India usually read them: 12-hour with am/pm, no ":00" for whole hours
(8:30 am, 4:30 pm, 1 pm, 12:30 pm)."""
from datetime import datetime


def twelve_hour(moment: datetime) -> str:
    hour = moment.hour % 12 or 12
    suffix = "am" if moment.hour < 12 else "pm"
    return f"{hour} {suffix}" if moment.minute == 0 else f"{hour}:{moment.minute:02d} {suffix}"
