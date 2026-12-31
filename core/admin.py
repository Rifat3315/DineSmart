import csv
from datetime import timedelta

from django import forms
from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.models import Group, User
from django.core.mail import send_mail
from django.conf import settings
from django.http import HttpResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html

from .models import (
    Category,
    CustomerProfile,
    EventPackage,
    EventRequest,
    MenuItem,
    Order,
    OrderItem,
    Payment,
    RestaurantTable,
    Reservation,
    Review,
    paid_orders,
)

admin.site.site_header = "DineSmart Admin"
admin.site.site_title = "DineSmart Admin"
admin.site.index_title = "DineSmart Administration"

admin.site.unregister(User)
# Roles are set with the Staff / Admin boxes on a user, so groups are not needed
admin.site.unregister(Group)


@admin.register(User)
class DineSmartUserAdmin(UserAdmin):

    list_display = ("username", "email", "first_name", "role", "is_active")

    list_filter = ("is_staff", "is_superuser", "is_active")

    # Only what DineSmart uses: no groups, single permissions or dates
    fieldsets = (
        (None, {"fields": ("username", "password")}),
        ("Personal info", {"fields": ("first_name", "email")}),
        ("Role", {"fields": ("is_active", "is_staff", "is_superuser")}),
    )

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        # Django's own texts talk about its admin site; say what they mean here
        texts = {
            "is_active": ("Active", "Untick to block the account instead of deleting it."),
            "is_staff": ("Staff", "Can log in to the staff dashboard with this email."),
            "is_superuser": ("Admin", "Can do everything, including the admin panel."),
        }
        for name, (label, help_text) in texts.items():
            if name in form.base_fields:
                form.base_fields[name].label = label
                form.base_fields[name].help_text = help_text
        return form

    def save_model(self, request, obj, form, change):
        # An admin always needs the staff login too
        if obj.is_superuser:
            obj.is_staff = True
        super().save_model(request, obj, form, change)

    # "Add user" asks for the email too, because staff log in with it
    add_fieldsets = (
        (None, {
            "classes": ("wide",),
            "fields": (
                "username", "email", "first_name", "is_staff",
                "password1", "password2",
            ),
        }),
    )

    @admin.display(description="Role")
    def role(self, user):
        if user.is_superuser:
            return "Admin"
        return "Staff" if user.is_staff else "Customer"


@admin.register(CustomerProfile)
class CustomerProfileAdmin(admin.ModelAdmin):

    list_display = ("user", "phone", "address")

    search_fields = ("user__username", "user__first_name", "phone")


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):

    list_display = ("name", "slug", "display_order", "is_drink")
    list_editable = ("is_drink",)

    prepopulated_fields = {
        "slug": ("name",)
    }


@admin.register(MenuItem)
class MenuItemAdmin(admin.ModelAdmin):

    list_display = (
        "name",
        "category",
        "price",
        "spice_level",
        "stock",
        "is_available",
        "is_featured",
        "is_todays_special",
    )

    list_per_page = settings.MENU_ITEMS_PER_PAGE

    # Change the stock and tick the popular dishes or Today's Special right in the list, then press Save
    list_editable = ("stock", "is_featured", "is_todays_special")

    list_filter = (
        "category",
        "is_available",
        "is_featured",
        "is_todays_special",
        "spice_level",
    )

    search_fields = (
        "name",
    )


class OrderItemInline(admin.TabularInline):

    model = OrderItem
    extra = 1


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):

    list_display = (
        "id",
        "customer",
        "status",
        "payment_method",
        "is_paid",
        "total",
        "created_at",
    )

    list_filter = (
        "status",
        "payment_method",
        "is_paid",
    )

    inlines = [
        OrderItemInline
    ]

    def save_model(self, request, obj, form, change):

        # Status before this save

        old_status = None

        if change and obj.pk:

            old_order = Order.objects.get(pk=obj.pk)
            old_status = old_order.status


        super().save_model(
            request,
            obj,
            form,
            change
        )

        # Email only when the status changes from Pending to Confirmed,
        # not every time an already confirmed order is saved

        if (
            change
            and old_status == "pending"
            and obj.status == "confirmed"
            and obj.customer.email
        ):

            order_items = (
                obj.items
                .select_related("menu_item")
                .all()
            )

            item_lines = ""

            for item in order_items:

                item_lines += (
                    f"{item.menu_item.name} "
                    f"x{item.quantity} "
                    f"— Tk {item.line_total:.0f}\n"
                )

            email_message = (
                f"Hi {obj.customer.first_name or obj.customer.username},\n\n"

                f"Good news! Your DineSmart order has been confirmed.\n\n"

                f"Order ID: #DS-{obj.id}\n"
                f"Payment Method: "
                f"{obj.get_payment_method_display()}\n"
                f"Order Status: Confirmed\n\n"

                f"ORDER ITEMS\n"
                f"--------------------\n"
                f"{item_lines}\n"

                f"Delivery Fee: "
                f"Tk {obj.delivery_fee:.0f}\n"

                f"Total: "
                f"Tk {obj.total:.0f}\n\n"

                f"Our restaurant has accepted your order "
                f"and will start preparing it soon.\n\n"

                f"You can track your order from your "
                f"DineSmart account.\n\n"

                f"Thank you for choosing DineSmart!\n\n"

                f"— DineSmart Team"
            )

            try:
                send_mail(
                    subject=(
                        f"DineSmart — Order #{obj.id} Confirmed"
                    ),

                    message=email_message,

                    from_email=settings.DEFAULT_FROM_EMAIL,

                    recipient_list=[
                        obj.customer.email
                    ],

                    fail_silently=False,
                )
            except Exception:
                # The order is saved; only the email failed
                self.message_user(
                    request,
                    "Order saved, but the confirmation email could not be sent.",
                    level=messages.WARNING,
                )


@admin.register(RestaurantTable)
class RestaurantTableAdmin(admin.ModelAdmin):

    list_display = (
        "label",
        "capacity",
    )


@admin.register(Reservation)
class ReservationAdmin(admin.ModelAdmin):

    list_display = (
        "table",
        "date",
        "slot_start",
        "slot_end",
        "customer",
        "party_size",
        "status",
        "reminder_sent_at",
    )

    list_filter = (
        "status",
        "date",
    )


class EventRequestAdminForm(forms.ModelForm):
    """The same rules as the customer's form, for requests the admin adds."""

    class Meta:
        model = EventRequest
        fields = "__all__"

    def clean(self):
        data = super().clean()
        # Only new requests: an old one may already be in the past
        if self.instance.pk is None:
            first_day = timezone.localdate() + timedelta(days=settings.EVENT_NOTICE_DAYS)
            date, guests = data.get("date"), data.get("guests")
            if date and date < first_day:
                self.add_error("date", f"Please choose {first_day:%d %B %Y} or later.")
            if guests and not settings.EVENT_MIN_GUESTS <= guests <= settings.EVENT_MAX_GUESTS:
                self.add_error(
                    "guests",
                    f"Events are for {settings.EVENT_MIN_GUESTS} to {settings.EVENT_MAX_GUESTS} guests.",
                )
        return data


@admin.register(EventRequest)
class EventRequestAdmin(admin.ModelAdmin):

    form = EventRequestAdminForm

    list_display = (
        "id", "event_type", "customer", "date", "guests", "package", "status",
        "final_price", "advance_paid_at", "refund_amount",
    )

    list_filter = ("status", "event_type", "package")

    search_fields = ("customer__first_name", "customer__email")

    def save_model(self, request, obj, form, change):
        # Asking for the advance also sets its amount and the deadline
        if "status" in form.changed_data and obj.status == "awaiting_advance" and not obj.advance_due_at:
            obj.ask_for_advance(obj.final_price)
        super().save_model(request, obj, form, change)
        if change and "status" in form.changed_data:
            from .views import email_event_status
            email_event_status(obj)


@admin.register(EventPackage)
class EventPackageAdmin(admin.ModelAdmin):

    list_display = ("name", "price_per_person", "includes", "display_order", "is_popular", "is_active")

    list_editable = ("price_per_person", "display_order", "is_popular", "is_active")


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):

    list_display = (
        "menu_item",
        "customer",
        "rating",
        "created_at",
    )

    list_filter = (
        "rating",
    )


class PaymentStateFilter(admin.SimpleListFilter):
    """Paid / Due / Cancelled, with the same rule as Order.payment_state."""
    title = "payment"
    parameter_name = "payment"
    TABS = (("paid", "Paid"), ("due", "Due"), ("cancelled", "Cancelled"))

    def lookups(self, request, model_admin):
        return self.TABS

    def queryset(self, request, queryset):
        return filter_by_state(queryset, self.value())


def filter_by_state(queryset, state):
    if state == "paid":
        return queryset.filter(paid_orders())
    if state == "due":
        return queryset.exclude(paid_orders()).exclude(status="cancelled")
    if state == "cancelled":
        return queryset.filter(status="cancelled")
    return queryset


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    """Every order as a payment, newest first, with its invoice. The actions:
    Delete and Check SSLCommerz for an admin, Export CSV for anyone who sees the list."""
    change_list_template = "admin/core/payment/change_list.html"
    actions = ["check_sslcommerz", "export_csv"]
    list_display = ("receipt", "customer_name", "amount", "paid_with", "state", "date", "invoice")
    list_display_links = None
    list_filter = (PaymentStateFilter, "payment_method", "created_at")
    search_fields = ("transaction_id", "customer__first_name", "customer__email", "customer__username")
    date_hierarchy = None

    def get_queryset(self, request):
        return (
            super().get_queryset(request)
            .select_related("customer", "customer__customer_profile")
            .prefetch_related("items")
        )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return request.user.has_perm("core.delete_order")

    def has_manage_permission(self, request):
        return request.user.has_perm("core.change_order")

    def get_actions(self, request):
        actions = super().get_actions(request)
        if "delete_selected" in actions:   # Django's own, shown as just "Delete"
            function, name, _ = actions["delete_selected"]
            actions["delete_selected"] = (function, name, "Delete")
        return actions

    @admin.action(description="Check SSLCommerz", permissions=["manage"])
    def check_sslcommerz(self, request, queryset):
        """Ask SSLCommerz again about the selected online payments. A payment it
        confirms is checked like a normal one (amount, fraud risk) and marked paid."""
        from . import payments
        from .views import _confirm_payment

        if not payments.is_configured():
            self.message_user(request, "SSLCommerz is not set up in .env.", messages.ERROR)
            return
        confirmed = not_paid = no_payment = 0
        for order in queryset.filter(payment_method="sslcommerz"):
            if not order.transaction_id:
                no_payment += 1
                continue
            try:
                record = payments.find_payment(order.transaction_id)
            except payments.PaymentError as error:
                self.message_user(request, str(error), messages.ERROR)
                return
            if record and record.get("val_id"):
                _confirm_payment(record["val_id"])
                confirmed += 1
            else:
                not_paid += 1
        self.message_user(
            request,
            f"SSLCommerz: {confirmed} paid, {not_paid} not paid, {no_payment} without a payment yet "
            "(cash orders are skipped).",
            messages.SUCCESS,
        )

    @admin.action(description="Export CSV", permissions=["view"])
    def export_csv(self, request, queryset):
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="dinesmart-payments.csv"'
        response.write("\ufeff")   # so Excel shows Bangla names correctly
        writer = csv.writer(response)
        writer.writerow(["Receipt No", "Customer", "Phone", "Email", "Amount (Tk)",
                         "Payment", "Status", "Transaction ID", "Date"])
        for order in queryset:
            profile = getattr(order.customer, "customer_profile", None)
            writer.writerow([
                order.receipt_no,
                order.customer.get_full_name() or order.customer.username,
                profile.phone if profile else "",
                order.customer.email,
                f"{order.total:.0f}",
                "Online (SSLCommerz)" if order.payment_method == "sslcommerz" else order.get_payment_method_display(),
                order.payment_state.capitalize(),
                order.transaction_id,
                timezone.localtime(order.created_at).strftime("%Y-%m-%d %I:%M %p"),
            ])
        return response

    def changelist_view(self, request, extra_context=None):
        # The tabs on top: All / Paid / Due / Cancelled with their numbers
        orders = Order.objects.all()
        tabs = [("", "All", orders.count())] + [
            (key, label, filter_by_state(orders, key).count()) for key, label in PaymentStateFilter.TABS
        ]
        extra_context = {
            **(extra_context or {}),
            "payment_tabs": tabs,
            "current_tab": request.GET.get("payment", ""),
        }
        return super().changelist_view(request, extra_context)

    @admin.display(description="Receipt No.")
    def receipt(self, order):
        return format_html('<span class="ds-receipt">{}</span>', order.receipt_no)

    @admin.display(description="Customer")
    def customer_name(self, order):
        profile = getattr(order.customer, "customer_profile", None)
        return format_html(
            "<strong>{}</strong><br><small>{}</small>",
            order.customer.get_full_name() or order.customer.username,
            profile.phone if profile else order.customer.email,
        )

    @admin.display(description="Amount")
    def amount(self, order):
        return f"Tk {order.total:,.0f}"

    @admin.display(description="Payment")
    def paid_with(self, order):
        if order.payment_method == "cod":
            return "Cash on Delivery"
        return format_html(
            "Online · SSLCommerz<br><small>{}</small>",
            f"TrxID: {order.transaction_id}" if order.transaction_id else "",
        )

    @admin.display(description="Status")
    def state(self, order):
        return format_html(
            '<span class="ds-pay ds-pay-{}">{}</span>',
            order.payment_state, order.payment_state.capitalize(),
        )

    @admin.display(description="Date", ordering="created_at")
    def date(self, order):
        return format_html(
            "{}<br><small>{}</small>",
            timezone.localtime(order.created_at).strftime("%d %b %y"),
            timezone.localtime(order.created_at).strftime("%I:%M %p"),
        )

    @admin.display(description="Invoice")
    def invoice(self, order):
        return format_html('<a href="{}">View invoice</a>', reverse("order_invoice", args=[order.id]))


# Every list in the admin panel (users and all of Core) shows
# ADMIN_ITEMS_PER_PAGE rows per page, unless it sets its own number.
for model_admin in admin.site._registry.values():
    if model_admin.list_per_page == admin.ModelAdmin.list_per_page:
        model_admin.list_per_page = settings.ADMIN_ITEMS_PER_PAGE
