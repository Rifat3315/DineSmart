from datetime import timedelta

from django.conf import settings
from django.core import signing
from django.core.management.base import BaseCommand
from django.core.mail import send_mail
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from core.models import EventRequest, Reservation


class Command(BaseCommand):
    help = (
        "Send booking reminders and attendance emails, cancel no-shows, "
        "and cancel events whose advance was not paid in time."
    )

    def handle(self, *args, **options):

        now = timezone.localtime()

        self.send_reminders(now)

        # ==========================================================
        # 1. SEND ATTENDANCE EMAIL WHEN BOOKING TIME STARTS
        # ==========================================================

        reservations = (
            Reservation.objects
            .filter(
                status="confirmed",
                attendance_prompt_sent_at__isnull=True,
                date=now.date(),
                slot_start__lte=now.time(),
                # Only while the booking is still going on: a booking that
                # has already ended gets no "Are you here?" email
                slot_end__gt=now.time(),
            )
            .select_related("customer", "table")
        )

        for reservation in reservations:

            if not reservation.customer.email:
                continue

            # Signed links, so nobody can answer for someone else's booking
            yes_token = signing.dumps(
                {
                    "reservation_id": reservation.id,
                    "action": "yes",
                },
                salt="dinesmart-reservation-attendance",
            )

            no_token = signing.dumps(
                {
                    "reservation_id": reservation.id,
                    "action": "no",
                },
                salt="dinesmart-reservation-attendance",
            )

            yes_url = (
                settings.SITE_URL
                + reverse(
                    "reservation_attendance",
                    kwargs={"token": yes_token},
                )
            )

            no_url = (
                settings.SITE_URL
                + reverse(
                    "reservation_attendance",
                    kwargs={"token": no_token},
                )
            )

            subject = "DineSmart — Are you at the restaurant?"

            text_message = (
                f"Hi {reservation.customer.first_name or reservation.customer.username},\n\n"
                f"Your table booking time has started.\n\n"
                f"Table: {reservation.table.label}\n"
                f"Time: {reservation.slot_start.strftime('%I:%M %p')}\n"
                f"Guests: {reservation.party_size}\n\n"
                f"Please confirm your arrival within {settings.ARRIVAL_REPLY_MINUTES} minutes.\n\n"
                f"YES, I'M HERE:\n{yes_url}\n\n"
                f"I'M NOT COMING:\n{no_url}\n\n"
                f"If we don't receive a response within {settings.ARRIVAL_REPLY_MINUTES} minutes, "
                f"your reservation will be automatically cancelled.\n\n"
                f"— DineSmart"
            )

            html_message = f"""
            <div style="
                font-family: Arial, sans-serif;
                max-width: 600px;
                margin: auto;
                padding: 30px;
            ">

                <h2 style="color:#003049;">
                    DineSmart
                </h2>

                <h3>
                    Are you at the restaurant?
                </h3>

                <p>
                    Hi {reservation.customer.first_name or reservation.customer.username},
                </p>

                <p>
                    Your table booking time has started.
                    Please confirm whether you have arrived.
                </p>

                <div style="
                    background:#f5f5f5;
                    padding:20px;
                    border-radius:10px;
                    margin:20px 0;
                ">
                    <strong>Table:</strong>
                    {reservation.table.label}
                    <br>

                    <strong>Time:</strong>
                    {reservation.slot_start.strftime('%I:%M %p')}
                    <br>

                    <strong>Guests:</strong>
                    {reservation.party_size}
                </div>

                <p>
                    Please respond within
                    <strong>{settings.ARRIVAL_REPLY_MINUTES} minutes</strong>.
                </p>

                <p>

                    <a href="{yes_url}"
                       style="
                       display:inline-block;
                       background:#16a34a;
                       color:white;
                       padding:12px 20px;
                       text-decoration:none;
                       border-radius:6px;
                       margin-right:10px;
                       ">
                        YES, I'M HERE
                    </a>

                    <a href="{no_url}"
                       style="
                       display:inline-block;
                       background:#dc2626;
                       color:white;
                       padding:12px 20px;
                       text-decoration:none;
                       border-radius:6px;
                       ">
                        I'M NOT COMING
                    </a>

                </p>

                <p style="color:#666;">
                    If we don't receive a response within {settings.ARRIVAL_REPLY_MINUTES} minutes,
                    your reservation will be automatically cancelled.
                </p>

                <p>
                    — DineSmart
                </p>

            </div>
            """

            # Claim the booking first, so if the checker runs twice at the
            # same moment the customer still gets only one email
            claimed = Reservation.objects.filter(
                id=reservation.id, attendance_prompt_sent_at__isnull=True
            ).update(attendance_prompt_sent_at=now)
            if not claimed:
                continue

            try:
                send_mail(
                    subject,
                    text_message,
                    settings.DEFAULT_FROM_EMAIL,
                    [reservation.customer.email],
                    html_message=html_message,
                    fail_silently=False,
                )
            except Exception as e:
                # Not sent: try again next time, and don't auto-cancel
                Reservation.objects.filter(id=reservation.id).update(
                    attendance_prompt_sent_at=None
                )
                self.stderr.write(f"Could not email reservation #{reservation.id}: {e}")
                continue

            self.stdout.write(
                self.style.SUCCESS(
                    f"Attendance email sent for reservation #{reservation.id}"
                )
            )

        # ==========================================================
        # 2. AUTOMATICALLY CANCEL WITHOUT AN ANSWER
        # ==========================================================

        deadline = now - timedelta(minutes=settings.ARRIVAL_REPLY_MINUTES)

        no_shows = (
            Reservation.objects
            .filter(
                status="confirmed",
                attendance_prompt_sent_at__isnull=False,
                attendance_prompt_sent_at__lte=deadline,
                attendance_response="",
            )
            .select_related("customer", "table")
        )

        for reservation in no_shows:

            # Only if nobody changed it in the meantime
            cancelled = Reservation.objects.filter(
                id=reservation.id, status="confirmed", attendance_response=""
            ).update(status="cancelled", active_slot=None)
            if not cancelled:
                continue

            if reservation.customer.email:

                send_mail(
                    "DineSmart — Reservation Automatically Cancelled",

                    (
                        f"Hi {reservation.customer.first_name or reservation.customer.username},\n\n"
                        f"Your reservation for {reservation.table.label} "
                        f"was automatically cancelled because we did not "
                        f"receive your arrival confirmation within {settings.ARRIVAL_REPLY_MINUTES} minutes.\n\n"
                        f"— DineSmart"
                    ),

                    settings.DEFAULT_FROM_EMAIL,

                    [reservation.customer.email],

                    fail_silently=True,
                )

            self.stdout.write(
                self.style.WARNING(
                    f"Reservation #{reservation.id} automatically cancelled."
                )
            )

        # ==========================================================
        # 3. CLOSE BOOKINGS THAT ENDED WITHOUT ANY CHECK
        #    (the checker wasn't running then, e.g. the server was off).
        #    No email: these can be days old.
        # ==========================================================

        missed = Reservation.objects.filter(
            Q(date__lt=now.date()) | Q(date=now.date(), slot_end__lte=now.time()),
            status="confirmed",
            attendance_prompt_sent_at__isnull=True,
            attendance_response="",
        ).update(status="cancelled", active_slot=None)

        if missed:
            self.stdout.write(
                self.style.WARNING(
                    f"{missed} old booking{'s' if missed != 1 else ''} with no answer marked as cancelled."
                )
            )

        self.cancel_unpaid_events()

        # The background checker runs with verbosity=0, so this line only
        # shows when you run "python manage.py check_reservations" yourself
        if options["verbosity"] >= 1:
            self.stdout.write(
                self.style.SUCCESS(
                    "Reservation check completed."
                )
            )

    # ==============================================================
    # REMINDER: one email to each confirmed booking that starts within
    # REMINDER_MINUTES_BEFORE (1 hour)
    # ==============================================================
    def send_reminders(self, now):
        until = now + timedelta(minutes=settings.REMINDER_MINUTES_BEFORE)
        if until.date() == now.date():
            starts_soon = Q(date=now.date(), slot_start__gt=now.time(), slot_start__lte=until.time())
        else:   # the hour goes past midnight
            starts_soon = (
                Q(date=now.date(), slot_start__gt=now.time())
                | Q(date=until.date(), slot_start__lte=until.time())
            )

        bookings = (
            Reservation.objects
            .filter(starts_soon, status="confirmed", reminder_sent_at__isnull=True)
            .exclude(customer__email="")
            .select_related("customer", "table")
        )

        for reservation in bookings:

            # Claim first, so the customer gets one reminder even if the
            # checker runs twice at the same moment
            claimed = Reservation.objects.filter(
                id=reservation.id, reminder_sent_at__isnull=True
            ).update(reminder_sent_at=timezone.now())
            if not claimed:
                continue

            name = reservation.customer.first_name or reservation.customer.username
            when = reservation.slot_start.strftime("%I:%M %p").lstrip("0")
            try:
                send_mail(
                    f"DineSmart — Reminder: your table at {when} today",
                    (
                        f"Hi {name},\n\n"
                        f"This is a friendly reminder that your table at DineSmart "
                        f"is booked for today.\n\n"
                        f"Table: {reservation.table.label}\n"
                        f"Time: {when} – {reservation.slot_end.strftime('%I:%M %p').lstrip('0')}\n"
                        f"Guests: {reservation.party_size}\n\n"
                        f"When your booking starts we will email you to confirm "
                        f"that you have arrived. Can't come? Please cancel the "
                        f"booking on the Table Booking page, so others can use the table.\n\n"
                        f"See you soon!\n"
                        f"— DineSmart"
                    ),
                    settings.DEFAULT_FROM_EMAIL,
                    [reservation.customer.email],
                    fail_silently=False,
                )
            except Exception as e:
                # Not sent: try again next minute
                Reservation.objects.filter(id=reservation.id).update(reminder_sent_at=None)
                self.stderr.write(f"Could not send reminder for reservation #{reservation.id}: {e}")
                continue

            self.stdout.write(
                self.style.SUCCESS(f"Reminder sent for reservation #{reservation.id}")
            )

    # ==============================================================
    # EVENTS: advance not paid within EVENT_ADVANCE_HOURS -> cancelled
    # ==============================================================
    def cancel_unpaid_events(self):
        from core.views import email_event_status

        late = EventRequest.objects.filter(
            status="awaiting_advance",
            advance_paid_at__isnull=True,
            advance_due_at__lte=timezone.now(),
        ).select_related("customer", "package")

        for event in late:
            # Status in the filter: a payment arriving right now wins
            cancelled = EventRequest.objects.filter(
                id=event.id, status="awaiting_advance", advance_paid_at__isnull=True
            ).update(status="cancelled")
            if not cancelled:
                continue
            event.status = "cancelled"
            email_event_status(
                event,
                f"You did not pay the advance of Tk {event.advance_amount} within "
                f"{settings.EVENT_ADVANCE_HOURS} hours, so we have cancelled your event request. "
                f"You are welcome to send a new request.",
            )
            self.stdout.write(
                self.style.WARNING(f"Event #{event.id} cancelled: advance not paid.")
            )
