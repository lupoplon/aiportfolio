"""Pure calendar/MOB alignment shared by the existing and MVP calculations."""

from datetime import date


def month(value: str) -> str:
    return date.fromisoformat(value[:10]).replace(day=1).isoformat()


def add_month(value: str, offset: int) -> str:
    dt = date.fromisoformat(month(value))
    year, index = divmod(dt.year * 12 + dt.month - 1 + offset, 12)
    return date(year, index + 1, 1).isoformat()


def mob(origin: str, at: str) -> int:
    a, b = date.fromisoformat(origin[:10]), date.fromisoformat(at[:10])
    return (b.year - a.year) * 12 + b.month - a.month
