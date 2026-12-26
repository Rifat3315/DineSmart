"""Account helpers: login with an email address, and phone numbers."""
import math
import re
from datetime import timedelta

from django.contrib.auth import authenticate
from django.contrib.auth.models import User
from django.db import transaction
from django.utils import timezone

from .models import LoginAttempt

# After this many wrong passwords for one email, that email is locked
MAX_FAILURES = 5
LOCK_MINUTES = 15


class LoginLocked(Exception):
    """Too many wrong passwords: the message says how long to wait."""

    def __init__(self, minutes):
        super().__init__(
            f"Too many wrong passwords. Please try again in "
            f"{minutes} minute{'s' if minutes != 1 else ''}."
        )


def _check_lock(key):
    now = timezone.now()
    attempt = LoginAttempt.objects.filter(key=key, locked_until__gt=now).first()
    if attempt:
        raise LoginLocked(math.ceil((attempt.locked_until - now).total_seconds() / 60))


def _record_failure(key):
    """Count one wrong password. Returns True if the email is now locked."""
    now = timezone.now()
    with transaction.atomic():
        attempt, _ = LoginAttempt.objects.select_for_update().get_or_create(
            key=key, defaults={"last_failed_at": now}
        )
        # Old mistakes are forgotten after LOCK_MINUTES
        if attempt.last_failed_at < now - timedelta(minutes=LOCK_MINUTES):
            attempt.failures = 0
        attempt.failures += 1
        attempt.last_failed_at = now
        locked = attempt.failures >= MAX_FAILURES
        if locked:
            attempt.locked_until = now + timedelta(minutes=LOCK_MINUTES)
            attempt.failures = 0
        attempt.save()
    return locked


def authenticate_by_email(request, email, password, staff_only=False):
    """
    Return the user if the email and password match, else None.
    Raises LoginLocked after too many wrong passwords for this email.

    Django doesn't make emails unique, so one person can have a customer and
    a staff account with the same email: every match is tried.
    """
    if not email:
        return None

    key = email.strip().lower()[:254]
    _check_lock(key)

    users = User.objects.filter(email__iexact=email).order_by("is_staff", "id")
    if staff_only:
        # Accounts made with "createsuperuser" may have no email saved, so a
        # username is accepted too. Otherwise the owner could be locked out.
        users = list(users.filter(is_staff=True))
        users += User.objects.filter(is_staff=True, username=email)

    for match in users:
        user = authenticate(request, username=match.username, password=password)
        if user is not None:
            LoginAttempt.objects.filter(key=key).delete()
            return user

    if _record_failure(key):
        raise LoginLocked(LOCK_MINUTES)
    return None

def clean_phone(text):
    """Return 01XXXXXXXXX, or None if it is not a Bangladeshi mobile number.
    Accepts "017 1234-5678" and "+88017..." too."""
    phone = re.sub(r'[\s-]', '', text)
    phone = re.sub(r'^(\+?88)(?=01)', '', phone)
    return phone if re.fullmatch(r'01[3-9][0-9]{8}', phone) else None
