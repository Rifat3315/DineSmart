from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.models import User
from django.core.mail import send_mail
from django.conf import settings

from .models import (
    Category,
    CustomerProfile,
    EventRequest,
    MenuItem,
    Order,
    OrderItem,
    RestaurantTable,
    Reservation,
    Review,
)

admin.site.site_header = "DineSmart Admin"
admin.site.site_title = "DineSmart Admin"
admin.site.index_title = "DineSmart Administration"

admin.site.unregister(User)


@admin.register(User)
class DineSmartUserAdmin(UserAdmin):

    list_display = ("username", "email", "first_name", "role", "is_active")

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

    list_display = ("name", "slug", "display_order")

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
        "is_available",
        "is_featured",
    )

    list_per_page = settings.MENU_ITEMS_PER_PAGE

    # Tick the popular dishes right in the list, then press Save
    list_editable = ("is_featured",)

    list_filter = (
        "category",
        "is_available",
        "is_featured",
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


@admin.register(EventRequest)
class EventRequestAdmin(admin.ModelAdmin):

    list_display = (
        "id", "event_type", "customer", "phone", "date", "guests", "status", "final_price",
    )

    list_filter = ("status", "event_type")

    search_fields = ("customer__first_name", "customer__email")

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if change and "status" in form.changed_data:
            from .views import email_event_status
            email_event_status(obj)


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


# Every list in the admin panel (users, groups and all of Core) shows
# ADMIN_ITEMS_PER_PAGE rows per page, unless it sets its own number.
for model_admin in admin.site._registry.values():
    if model_admin.list_per_page == admin.ModelAdmin.list_per_page:
        model_admin.list_per_page = settings.ADMIN_ITEMS_PER_PAGE
