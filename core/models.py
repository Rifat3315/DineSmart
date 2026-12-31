from datetime import datetime, timedelta

from django.conf import settings
from django.contrib.staticfiles import finders
from django.core.exceptions import ValidationError
from django.db import models
from django.templatetags.static import static
from django.utils import timezone
from django.utils.text import slugify


# ---------------------------------------------------------------
# Customer profile — extra info Django's built-in User doesn't have
# ---------------------------------------------------------------
class CustomerProfile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="customer_profile"
    )
    phone = models.CharField(max_length=20)
    address = models.CharField(max_length=255, blank=True)

    def __str__(self):
        return f"{self.user} — {self.phone}"


# ---------------------------------------------------------------
# Wrong passwords per email, to stop people guessing passwords
# (see accounts.py)
# ---------------------------------------------------------------
class LoginAttempt(models.Model):
    key = models.CharField(max_length=254, unique=True)   # the email, lower case
    failures = models.PositiveIntegerField(default=0)
    last_failed_at = models.DateTimeField()
    locked_until = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return self.key


# ---------------------------------------------------------------
# Menu
# ---------------------------------------------------------------
class Category(models.Model):
    name = models.CharField(max_length=60, unique=True)
    slug = models.SlugField(max_length=60, unique=True)
    display_order = models.PositiveIntegerField(default=0)
    # Drinks are usually not counted: no "Only 50 left" on coffee
    is_drink = models.BooleanField(
        "drinks",
        default=False,
        help_text="Ticked: new dishes here start with unlimited stock. The admin can still type a number.",
    )

    class Meta:
        verbose_name_plural = "Categories"
        ordering = ["display_order", "name"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        became_drinks = (
            self.is_drink and self.pk
            and not Category.objects.filter(pk=self.pk, is_drink=True).exists()
        )
        super().save(*args, **kwargs)
        if became_drinks:
            # Its dishes still on the starting number stop being counted
            self.items.filter(stock=settings.DEFAULT_STOCK).update(stock=None)


class MenuItem(models.Model):
    SPICE_CHOICES = [
        ("mild", "Mild"),
        ("medium", "Medium"),
        ("spicy", "Spicy"),
    ]

    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name="items")
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    price = models.DecimalField(max_digits=8, decimal_places=2)
    spice_level = models.CharField(max_length=10, choices=SPICE_CHOICES, blank=True)
    image = models.ImageField(upload_to="menu_items/", blank=True, null=True)
    image_url = models.URLField(blank=True, help_text="Used only if no image is uploaded above.")
    is_available = models.BooleanField(default=True)
    is_featured = models.BooleanField(
        "popular pick",
        default=False,
        help_text="Show this dish first in Popular Dishes on the home page."
    )
    is_todays_special = models.BooleanField(
        "today's special",
        default=False,
        help_text="Shown big on the home page. Only one dish at a time: ticking it unticks the others.",
    )
    # How many portions are left. Empty = unlimited (e.g. drinks).
    stock = models.PositiveIntegerField(
        null=True, blank=True, default=settings.DEFAULT_STOCK,
        help_text="Portions left. Leave empty for unlimited, 0 = sold out.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["category", "name"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        # A new drink keeps no count unless a different number was typed
        if self._state.adding and self.stock == settings.DEFAULT_STOCK and self.category.is_drink:
            self.stock = None
        # Nothing left means sold out, wherever the stock was changed
        if self.stock == 0:
            self.is_available = False
            if kwargs.get("update_fields") is not None:
                kwargs["update_fields"] = {*kwargs["update_fields"], "is_available"}
        super().save(*args, **kwargs)
        # Only one Today's Special: the newest pick replaces the old one
        if self.is_todays_special:
            MenuItem.objects.filter(is_todays_special=True).exclude(pk=self.pk).update(is_todays_special=False)

    @property
    def cart_limit(self):
        """The most one customer can put in the cart."""
        return self.stock if self.stock is not None else settings.CART_MAX_PER_ITEM

    @property
    def display_image(self):
        """
        Which picture to show for this dish:
        1. a photo uploaded by staff
        2. an image URL typed in by staff (loremflickr links are skipped,
           because they return a random photo on every load)
        3. our own file in static/img/menu/, named after the dish,
           e.g. "Kacchi Biryani" -> kacchi-biryani.jpg / .png / .svg
        4. nothing: the page shows an empty picture box
        """
        if self.image:
            return self.image.url
        if self.image_url and "loremflickr.com" not in self.image_url:
            return self.image_url
        for ext in ("jpg", "jpeg", "png", "webp", "svg"):
            path = f"img/menu/{slugify(self.name)}.{ext}"
            if finders.find(path):
                return static(path)
        return ""


# ---------------------------------------------------------------
# Orders
# ---------------------------------------------------------------
def default_delivery_fee():
    """A function, so a new order always uses the number in settings.py now."""
    return settings.DELIVERY_FEE


class Order(models.Model):

    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("confirmed", "Confirmed"),
        ("preparing", "Preparing"),
        ("ready", "Ready"),
        ("delivered", "Delivered"),
        ("cancelled", "Cancelled"),
    ]

    PAYMENT_METHOD_CHOICES = [
        ("cod", "Cash on Delivery"),
        ("sslcommerz", "SSLCommerz"),
        # No longer offered. Kept so that old orders still show correctly.
        ("Old orders", [
            ("bkash", "bKash"),
            ("nagad", "Nagad"),
            ("rocket", "Rocket"),
            ("card", "Card"),
        ]),
    ]

    # What a customer can choose at checkout
    CHECKOUT_METHODS = ("cod", "sslcommerz")

    PAYMENT_STATUS_CHOICES = [
        ("unpaid", "Unpaid"),
        ("pending", "Pending Verification"),
        ("paid", "Paid"),
        ("rejected", "Rejected"),
    ]

    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="orders"
    )

    status = models.CharField(
        max_length=12,
        choices=STATUS_CHOICES,
        default="pending"
    )

    payment_method = models.CharField(
        max_length=10,
        choices=PAYMENT_METHOD_CHOICES,
        default="cod"
    )

    payment_status = models.CharField(
        max_length=25,
        choices=PAYMENT_STATUS_CHOICES,
        default="unpaid"
    )

    is_paid = models.BooleanField(default=False)

    transaction_id = models.CharField(
        max_length=40,
        blank=True
    )

    paid_at = models.DateTimeField(
        null=True,
        blank=True
    )

    delivery_fee = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=default_delivery_fee
    )

    delivery_address = models.CharField(
        max_length=255,
        blank=True
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"Order #{self.pk} — {self.customer}"

    @property
    def subtotal(self):
        return sum(item.line_total for item in self.items.all())

    @property
    def total(self):
        return self.subtotal + self.delivery_fee

    @property
    def needs_payment(self):
        """An online order that is still waiting for its payment."""
        return (
            self.status == "pending"
            and self.payment_method != "cod"
            and not self.is_paid
        )

    @property
    def receipt_no(self):
        """Printed on the invoice: the order date and number, e.g. DS-261231-0002."""
        return f"DS-{timezone.localtime(self.created_at):%y%m%d}-{self.pk:04d}"

    @property
    def payment_state(self):
        """'paid', 'due' (still to be paid) or 'cancelled'. Cash on delivery
        counts as paid once the order is delivered."""
        if self.status == "cancelled":
            return "cancelled"
        if self.is_paid or (self.payment_method == "cod" and self.status == "delivered"):
            return "paid"
        return "due"


def paid_orders():
    """The same rule as Order.payment_state == 'paid', for database filters."""
    return (models.Q(is_paid=True) | models.Q(payment_method="cod", status="delivered")) & ~models.Q(status="cancelled")


class Payment(Order):
    """The same orders, shown in the admin as payments with their invoices."""

    class Meta:
        proxy = True
        ordering = ["-created_at"]


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    menu_item = models.ForeignKey(MenuItem, on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField(default=1)
    unit_price = models.DecimalField(max_digits=8, decimal_places=2)

    def __str__(self):
        return f"{self.quantity} x {self.menu_item.name}"

    @property
    def line_total(self):
        return self.unit_price * self.quantity


# ---------------------------------------------------------------
# Table Reservation  (Parallel Seat Allocation lives in the view,
# using select_for_update() + a UniqueConstraint as a DB-level guard)
# ---------------------------------------------------------------
class RestaurantTable(models.Model):
    label = models.CharField(max_length=30, unique=True)   # e.g. "Table #5"
    capacity = models.PositiveIntegerField(default=4)

    def __str__(self):
        return self.label


class Reservation(models.Model):
    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("confirmed", "Confirmed"),
        ("cancelled", "Cancelled"),
        ("completed", "Completed"),
    ]

    # When the "your table is booked in 1 hour" reminder was sent
    reminder_sent_at = models.DateTimeField(null=True, blank=True)

    # No-show / attendance tracking
    attendance_prompt_sent_at = models.DateTimeField(
        null=True,
        blank=True
    )

    attendance_response = models.CharField(
        max_length=10,
        choices=[
            ("yes", "Yes, arrived"),
            ("no", "Not coming"),
        ],
        blank=True,
        default=""
    )

    attendance_responded_at = models.DateTimeField(
        null=True,
        blank=True
    )

    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="reservations"
    )

    table = models.ForeignKey(
        RestaurantTable,
        on_delete=models.CASCADE,
        related_name="reservations"
    )

    date = models.DateField()
    slot_start = models.TimeField()
    slot_end = models.TimeField()
    party_size = models.PositiveIntegerField(default=2)

    status = models.CharField(
        max_length=10,
        choices=STATUS_CHOICES,
        default="pending"
    )

    # True while the booking holds its slot, NULL once it is cancelled.
    # A unique constraint ignores NULLs, so a cancelled booking no longer
    # blocks the slot. (MySQL has no conditional unique constraints.)
    active_slot = models.BooleanField(null=True, default=True, editable=False)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # DB-level guard: the same table cannot be double-booked
        # for the same slot (cancelled bookings don't count)
        constraints = [
            models.UniqueConstraint(
                fields=["table", "date", "slot_start", "active_slot"],
                name="unique_active_table_slot",
            )
        ]
        ordering = ["date", "slot_start"]

    def __str__(self):
        return f"{self.table} on {self.date} {self.slot_start}"

    def save(self, *args, **kwargs):
        # Keep active_slot in step with status, also for
        # save(update_fields=["status"]).
        self.active_slot = None if self.status == "cancelled" else True
        if kwargs.get("update_fields") is not None:
            kwargs["update_fields"] = {*kwargs["update_fields"], "active_slot"}
        super().save(*args, **kwargs)

    def clean(self):
        # Shows a normal form error in the admin panel instead of a crash.
        if (
            self.status != "cancelled"
            and self.table_id and self.date and self.slot_start
            and Reservation.objects
            .filter(table_id=self.table_id, date=self.date, slot_start=self.slot_start)
            .exclude(status="cancelled")
            .exclude(pk=self.pk)
            .exists()
        ):
            raise ValidationError("This table is already booked for that date and slot.")


# ---------------------------------------------------------------
# Special events (birthday, corporate...)
#
# Not a table booking: guests, menu and price differ every time. So the
# customer sends a request, staff call them, an admin sets the final price,
# and the customer confirms it by paying the advance online.
# ---------------------------------------------------------------
class EventPackage(models.Model):
    """A ready event menu with a price per guest, managed by the admin."""
    name = models.CharField(max_length=50)
    price_per_person = models.PositiveIntegerField(help_text="In Tk.")
    includes = models.CharField(max_length=300, help_text="The dishes, e.g. Kacchi Biryani, Borhani, Firni")
    display_order = models.PositiveIntegerField(default=0)
    is_popular = models.BooleanField("most popular", default=False, help_text="Marked as most popular in the event form.")
    is_active = models.BooleanField(default=True, help_text="Untick to hide it from the event form.")

    class Meta:
        ordering = ["display_order", "price_per_person"]

    def __str__(self):
        return f"{self.name} (Tk {self.price_per_person} / person)"


class EventRequest(models.Model):
    TYPE_CHOICES = [
        ("birthday", "Birthday"),
        ("anniversary", "Anniversary"),
        ("wedding", "Wedding or holud"),
        ("corporate", "Corporate event"),
        ("other", "Other"),
    ]

    STATUS_CHOICES = [
        ("new", "New"),
        ("contacted", "Contacted"),
        ("awaiting_advance", "Awaiting advance"),
        ("confirmed", "Confirmed"),
        ("cancelled", "Cancelled"),
    ]

    # Not decided yet: the customer may still cancel without any money involved
    OPEN_STATUSES = ("new", "contacted", "awaiting_advance")

    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="event_requests"
    )
    event_type = models.CharField(max_length=20, choices=TYPE_CHOICES)
    date = models.DateField()
    start_time = models.TimeField()
    # Empty only for requests sent before this field existed
    end_time = models.TimeField(null=True, blank=True)
    guests = models.PositiveIntegerField()
    # The number to call about this event; may differ from the profile's
    phone = models.CharField(max_length=20, blank=True)
    # No longer asked in the form; kept for older requests
    budget = models.PositiveIntegerField(null=True, blank=True)
    details = models.TextField(max_length=1000, blank=True)
    # Empty = custom menu. PROTECT: a package used by requests can't be deleted
    package = models.ForeignKey(EventPackage, on_delete=models.PROTECT, null=True, blank=True)
    # The package price when the request was sent, so later changes don't affect it
    price_per_person = models.PositiveIntegerField(null=True, blank=True)
    estimated_total = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="new")
    final_price = models.PositiveIntegerField(
        null=True, blank=True, help_text="In Tk. Needed to ask for the advance."
    )
    # Advance payment (settings.EVENT_ADVANCE_PERCENT of the final price)
    advance_amount = models.PositiveIntegerField(null=True, blank=True)
    advance_due_at = models.DateTimeField(null=True, blank=True)
    advance_paid_at = models.DateTimeField(null=True, blank=True)
    advance_transaction_id = models.CharField(max_length=100, blank=True)
    # Money the restaurant has to send back after a cancellation
    refund_amount = models.PositiveIntegerField(null=True, blank=True)
    refunded_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.get_event_type_display()}, {self.guests} guests, {self.date}"

    @property
    def is_open(self):
        return self.status in self.OPEN_STATUSES

    @property
    def starts_at(self):
        return timezone.make_aware(datetime.combine(self.date, self.start_time))

    @property
    def left_to_pay(self):
        """What the customer pays on the day, after the advance."""
        return (self.final_price or 0) - (self.advance_amount if self.advance_paid_at else 0)

    @property
    def can_cancel(self):
        return self.is_open or (self.status == "confirmed" and self.starts_at > timezone.now())

    @property
    def refund_if_cancelled_now(self):
        """The refund rule: more than EVENT_REFUND_HOURS before the event,
        EVENT_REFUND_PERCENT of the advance comes back; later, nothing."""
        if not self.advance_paid_at:
            return 0
        if self.starts_at - timezone.now() <= timedelta(hours=settings.EVENT_REFUND_HOURS):
            return 0
        return round(self.advance_amount * settings.EVENT_REFUND_PERCENT / 100)

    def ask_for_advance(self, final_price):
        """Set the price and give the customer EVENT_ADVANCE_HOURS to pay the advance."""
        self.final_price = final_price
        self.advance_amount = round(final_price * settings.EVENT_ADVANCE_PERCENT / 100)
        self.advance_due_at = timezone.now() + timedelta(hours=settings.EVENT_ADVANCE_HOURS)
        self.status = "awaiting_advance"

    def clean(self):
        if self.start_time and self.end_time and self.end_time <= self.start_time:
            raise ValidationError({"end_time": "The end time must be after the start time."})
        if self.status in ("awaiting_advance", "confirmed") and not self.final_price:
            raise ValidationError({"final_price": "Enter the final price first."})


# ---------------------------------------------------------------
# Reviews
# ---------------------------------------------------------------
class Review(models.Model):
    customer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    menu_item = models.ForeignKey(MenuItem, on_delete=models.CASCADE, related_name="reviews")
    rating = models.PositiveSmallIntegerField()  # 1-5
    comment = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.rating}★ — {self.menu_item.name}"

