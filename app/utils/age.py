"""Age rules: 16 to have an account, 18 for personalized ads."""
from datetime import date, datetime, timezone

MIN_AGE = 16
ADULT_AGE = 18
TOO_YOUNG = f"You need to be at least {MIN_AGE} to use MusicRANT."


def age_on(born: date, today: date | None = None) -> int:
    today = today or datetime.now(timezone.utc).date()
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def check_birthdate(value: date) -> date:
    """A real person's date of birth; being old enough is checked by the endpoints."""
    if value > datetime.now(timezone.utc).date() or value.year < 1900:
        raise ValueError("Enter a valid date of birth.")
    return value
