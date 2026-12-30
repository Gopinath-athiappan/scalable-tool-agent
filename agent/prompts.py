"""Fill in the dates in a stored prompt. Code works them out, because LLMs are unreliable with dates."""
from datetime import date, timedelta

from . import db


def dates(today: date) -> dict[str, str]:
    this_month = today.replace(day=1)
    last_end = this_month - timedelta(days=1)
    return {"today": today.isoformat(), "weekday": f"{today:%A}", "this_month_start": this_month.isoformat(),
            "last_month_start": last_end.replace(day=1).isoformat(), "last_month_end": last_end.isoformat()}


def get_prompt(conn, step: str) -> str:
    text = db.load_prompt(conn, step)
    for name, value in dates(date.today()).items():
        text = text.replace("{" + name + "}", value)
    return text
