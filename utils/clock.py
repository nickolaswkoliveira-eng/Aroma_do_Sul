from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from config import APP_TIMEZONE


def local_now() -> datetime:
    return datetime.now(ZoneInfo(APP_TIMEZONE)).replace(tzinfo=None)


def local_today() -> date:
    return local_now().date()


def day_range(column, start: date, end: date) -> tuple:
    """Condições `start <= coluna < end + 1 dia` para usar em `.where(*day_range(...))`.

    Equivale a `func.date(coluna) BETWEEN start AND end`, mas aproveita o índice da coluna.
    """
    return (column >= datetime.combine(start, time.min),
            column < datetime.combine(end + timedelta(days=1), time.min))
