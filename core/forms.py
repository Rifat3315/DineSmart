from datetime import datetime, timedelta

from django import forms
from django.conf import settings
from django.utils import timezone

from .accounts import clean_phone
from .models import EventRequest


def _hour_field(label, hours, initial):
    """A dropdown with full hours, e.g. 18 -> "6:00 PM"."""
    return forms.TypedChoiceField(
        label=label,
        choices=[(f"{h}:00", f"{h % 12 or 12}:00 {'AM' if h < 12 else 'PM'}") for h in hours],
        coerce=lambda text: datetime.strptime(text, "%H:%M").time(),
        initial=f"{initial}:00",
    )


class EventRequestForm(forms.ModelForm):
    """The "Plan Your Event" form. The rules come from settings.py."""

    MIN_GUESTS = settings.EVENT_MIN_GUESTS
    MAX_GUESTS = settings.EVENT_MAX_GUESTS
    NOTICE_DAYS = settings.EVENT_NOTICE_DAYS
    MIN_HOURS = settings.EVENT_MIN_HOURS

    start_time = _hour_field(
        "Start time",
        range(settings.EVENT_FIRST_HOUR, settings.EVENT_LAST_HOUR + 1),
        initial=18,
    )
    end_time = _hour_field(
        "End time",
        range(settings.EVENT_FIRST_HOUR + MIN_HOURS, settings.EVENT_CLOSING_HOUR + 1),
        initial=21,
    )
    phone = forms.CharField(
        label="Phone number",
        widget=forms.TextInput(attrs={"type": "tel", "placeholder": "01XXXXXXXXX"}),
    )

    # Two fields per row on the page; "details" gets a full row
    field_order = [
        "event_type", "date",
        "start_time", "end_time",
        "guests", "phone",
        "details",
    ]

    class Meta:
        model = EventRequest
        fields = ["event_type", "date", "start_time", "end_time", "guests", "phone", "details"]
        labels = {
            "event_type": "Type of event",
            "guests": "Number of guests",
            "details": "Menu, decoration or other wishes (optional)",
        }
        widgets = {
            "date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "details": forms.Textarea(attrs={
                "rows": 4, "maxlength": 1000,
                "placeholder": "For example: Kacchi for everyone, a cake table, balloons",
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["event_type"].choices = [("", "Choose..."), *EventRequest.TYPE_CHOICES]
        self.first_day = timezone.localdate() + timedelta(days=self.NOTICE_DAYS)
        self.fields["date"].widget.attrs["min"] = self.first_day.isoformat()
        self.fields["guests"].widget.attrs.update(min=self.MIN_GUESTS, max=self.MAX_GUESTS)
        for field in self.fields.values():
            select = isinstance(field.widget, forms.Select)
            field.widget.attrs["class"] = "form-select" if select else "form-control"

    def clean_date(self):
        date = self.cleaned_data["date"]
        if date < self.first_day:
            raise forms.ValidationError(
                f"Please choose {self.first_day:%d %B %Y} or later, so we have time to prepare."
            )
        return date

    def clean_guests(self):
        guests = self.cleaned_data["guests"]
        if guests < self.MIN_GUESTS:
            raise forms.ValidationError(
                f"Events are for {self.MIN_GUESTS} or more guests. "
                f"For a smaller group, please book a table."
            )
        if guests > self.MAX_GUESTS:
            raise forms.ValidationError(f"We can host up to {self.MAX_GUESTS} guests.")
        return guests

    def clean(self):
        data = super().clean()
        start, end = data.get("start_time"), data.get("end_time")
        if start and end and end.hour - start.hour < self.MIN_HOURS:
            self.add_error(
                "end_time", f"The end time must be at least {self.MIN_HOURS} hours after the start."
            )
        return data

    def clean_phone(self):
        phone = clean_phone(self.cleaned_data["phone"])
        if not phone:
            raise forms.ValidationError("Please enter a valid phone number, e.g. 01712345678.")
        return phone
