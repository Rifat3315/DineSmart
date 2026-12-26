"""Numbers shown on the admin dashboard (frontend/templates/admin/index.html)."""
from datetime import datetime, time, timedelta

from django import template
from django.db.models import Count, Sum
from django.utils import timezone

from core.models import EventRequest, Order, OrderItem, Reservation, Review

register = template.Library()


def _start_of(day):
    """Midnight of a local (Dhaka) day as an aware datetime."""
    return timezone.make_aware(datetime.combine(day, time.min))


@register.simple_tag
def dashboard_data(user):
    """
    Everything the dashboard needs. Each part is only filled in if the
    staff member has permission to view that model.

    Days are compared as datetime ranges, not with __date lookups, because
    those need MySQL's time zone tables, which XAMPP does not install.
    """
    today = timezone.localdate()
    data = {"today": today}

    if user.has_perm("core.view_order"):
        days = [today - timedelta(days=n) for n in range(6, -1, -1)]
        sales = {day: {"total": 0, "orders": 0} for day in days}

        week_orders = (
            Order.objects
            .filter(created_at__gte=_start_of(days[0]))
            .exclude(status="cancelled")
            .prefetch_related("items")
        )
        for order in week_orders:
            row = sales.get(timezone.localtime(order.created_at).date())
            if row:
                row["total"] += order.total
                row["orders"] += 1

        highest = max(row["total"] for row in sales.values())
        data["week"] = [
            {
                "day": day,
                "total": row["total"],
                "orders": row["orders"],
                "percent": round(float(row["total"] / highest * 100), 1) if highest else 0,
            }
            for day, row in sales.items()
        ]
        data["week_total"] = sum(row["total"] for row in sales.values())
        data["today_sales"] = sales[today]["total"]
        data["today_orders"] = sales[today]["orders"]
        data["yesterday_sales"] = sales[days[-2]]["total"]

        counts = dict(
            Order.objects.order_by().values_list("status").annotate(Count("id"))
        )
        total = sum(counts.values())
        data["statuses"] = [
            {
                "key": key,
                "label": label,
                "count": counts.get(key, 0),
                "percent": round(counts.get(key, 0) / total * 100, 1) if total else 0,
            }
            for key, label in Order.STATUS_CHOICES
        ]
        data["pending_orders"] = counts.get("pending", 0)
        data["confirmed_orders"] = counts.get("confirmed", 0)

        data["recent_orders"] = (
            Order.objects
            .select_related("customer", "customer__customer_profile")
            .prefetch_related("items")[:8]
        )
        data["top_dishes"] = (
            OrderItem.objects
            .exclude(order__status="cancelled")
            .values("menu_item__name")
            .annotate(sold=Sum("quantity"))
            .order_by("-sold", "menu_item__name")[:5]
        )

    if user.has_perm("core.view_reservation"):
        upcoming = Reservation.objects.filter(
            date__gte=today, status__in=["pending", "confirmed"]
        )
        data["pending_bookings"] = upcoming.filter(status="pending").count()
        data["upcoming_bookings"] = upcoming.select_related("customer", "table")[:6]

    if user.has_perm("core.view_eventrequest"):
        data["new_events"] = EventRequest.objects.filter(status="new", date__gte=today).count()

    if user.has_perm("core.view_review"):
        data["latest_reviews"] = (
            Review.objects.select_related("customer", "menu_item").order_by("-created_at")[:4]
        )

    return data
