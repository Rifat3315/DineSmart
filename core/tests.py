"""
Run with:   python manage.py test

MySQL (XAMPP) must be running. Django makes its own temporary test database,
so the real dinesmart_db is never touched. To test without XAMPP, set
DINESMART_USE_SQLITE=1 first.
"""
import json
import unittest
from datetime import datetime, time, timedelta
from importlib import import_module
from io import StringIO
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth.models import Permission, User
from django.conf import settings
from django.core import mail, signing
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import payments
from .forms import EventRequestForm
from .models import (
    Category, CustomerProfile, EventPackage, EventRequest, LoginAttempt, MenuItem, Order, OrderItem, Reservation, RestaurantTable,
    Review,
)
from .templatetags.dinesmart_admin import dashboard_data

# The manifest storage needs "collectstatic"; tests use the plain one.
plain_static = override_settings(
    STATICFILES_STORAGE="django.contrib.staticfiles.storage.StaticFilesStorage"
)


@plain_static
class RegisterTests(TestCase):
    data = {
        "full_name": "Kanta", "phone": "01712345678", "email": "kanta@example.com",
        "password": "Biryani#2026", "password2": "Biryani#2026",
    }

    def register(self, **changes):
        return self.client.post(reverse("register"), {**self.data, **changes})

    def test_register_saves_phone_and_logs_in(self):
        self.assertRedirects(self.register(), reverse("home"))
        user = User.objects.get(email="kanta@example.com")
        self.assertEqual(user.customer_profile.phone, "01712345678")
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.id)

    def test_phone_is_cleaned(self):
        self.register(phone="+88 01712-345678")
        self.assertEqual(CustomerProfile.objects.get().phone, "01712345678")

    def test_bad_phone_is_rejected(self):
        for phone in ("", "12345", "01112345678", "abcdefghijk"):
            self.register(phone=phone)
        self.assertEqual(User.objects.count(), 0)

    def test_weak_passwords_are_rejected(self):
        for password in ("1", "abc", "12345678901", "password", "kanta@example.com"):
            self.register(password=password, password2=password)
            self.assertEqual(User.objects.count(), 0, password)

    def test_typed_values_stay_after_an_error_but_not_the_password(self):
        response = self.register(password="1", password2="1")
        self.assertContains(response, 'value="01712345678"')
        self.assertContains(response, 'value="kanta@example.com"')
        self.assertContains(response, "too short")

    def test_different_passwords_are_rejected(self):
        self.register(password2="Other#2026")
        self.assertEqual(User.objects.count(), 0)


@plain_static
class LoginTests(TestCase):
    def setUp(self):
        User.objects.create_user("a@example.com", "a@example.com", "Biryani#2026")

    def login(self, **extra):
        return self.client.post(
            reverse("login"), {"email": "a@example.com", "password": "Biryani#2026", **extra}
        )

    def test_without_remember_me_session_ends_with_browser(self):
        self.login()
        self.assertTrue(self.client.session.get_expire_at_browser_close())

    def test_remember_me_keeps_session(self):
        self.login(remember="on")
        self.assertFalse(self.client.session.get_expire_at_browser_close())

    def test_wrong_password(self):
        self.login(password="wrong")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_labels_and_show_password_button(self):
        for page, fields in (
            ("login", ["loginEmail", "loginPassword", "rememberMe"]),
            ("register", ["regName", "regPhone", "regEmail", "regPassword", "regPassword2"]),
        ):
            response = self.client.get(reverse(page))
            self.assertContains(response, "data-toggle-password")
            for field in fields:
                self.assertContains(response, f'for="{field}"')
                self.assertContains(response, f'id="{field}"')


@plain_static
class ReservationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a@example.com", password="x")
        self.other = User.objects.create_user("b@example.com", password="x")
        self.table = RestaurantTable.objects.create(label="Table #1", capacity=2)
        self.day = timezone.localdate() + timedelta(days=3)
        self.client.force_login(self.user)

    def book(self, **changes):
        data = {
            "table_id": self.table.id, "date": self.day.isoformat(),
            "slot_start": "12:00", "slot_end": "14:00", "party_size": "2",
        }
        return self.client.post(reverse("book_reservation"), {**data, **changes})

    def make(self, **changes):
        data = {
            "customer": self.other, "table": self.table, "date": self.day,
            "slot_start": time(12), "slot_end": time(14),
        }
        return Reservation.objects.create(**{**data, **changes})

    def test_slot_can_be_booked_again_after_cancel(self):
        for _ in range(3):      # cancel and re-book more than once
            self.assertRedirects(self.book(), reverse("reservation"))
            booking = Reservation.objects.get(status="pending")
            self.client.post(reverse("cancel_reservation", args=[booking.id]))
        self.book()
        self.assertEqual(Reservation.objects.filter(status="cancelled").count(), 3)
        self.assertEqual(Reservation.objects.filter(status="pending").count(), 1)

    def test_active_slot_cannot_be_double_booked(self):
        for status in ("pending", "confirmed", "completed"):
            booking = self.make(status=status)
            self.book()
            self.assertEqual(Reservation.objects.count(), 1, status)
            booking.delete()

    def test_database_itself_blocks_double_booking(self):
        self.make()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make()

    def test_past_date_is_rejected(self):
        self.book(date=(timezone.localdate() - timedelta(days=1)).isoformat())
        self.assertFalse(Reservation.objects.exists())

    def test_booking_sends_an_email_and_says_so(self):
        self.user.email = "a@example.com"
        self.user.save()
        self.book()
        self.assertEqual(mail.outbox[0].to, ["a@example.com"])
        self.assertContains(self.client.get(reverse("reservation")), "also sent you an email")

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend",
        EMAIL_HOST="127.0.0.1", EMAIL_PORT=1,
    )
    def test_booking_works_when_email_fails(self):
        self.user.email = "a@example.com"
        self.user.save()
        with self.assertLogs("core.views", "ERROR"):
            self.book()
        self.assertEqual(Reservation.objects.count(), 1)
        page = self.client.get(reverse("reservation"))
        self.assertContains(page, "Booking request sent")
        self.assertNotContains(page, "also sent you an email")

    def test_calendar_starts_today(self):
        response = self.client.get(reverse("reservation"))
        self.assertContains(response, f'min="{timezone.localdate().isoformat()}"')

    def test_party_must_fit_the_table(self):
        self.book(party_size="8")
        self.assertFalse(Reservation.objects.exists())

    def test_bad_party_size_does_not_crash(self):
        for size in ("abc", "0", "-3"):
            self.assertRedirects(self.book(party_size=size), reverse("reservation"))
        self.assertFalse(Reservation.objects.exists())

    def test_staff_cannot_revive_cancelled_booking_over_a_new_one(self):
        old = self.make(status="cancelled")
        self.make()
        self.other.is_staff = True
        self.other.save()
        self.client.force_login(self.other)
        response = self.client.post(
            reverse("staff_update_reservation", args=[old.id, "confirmed"])
        )
        self.assertRedirects(response, reverse("staff_dashboard"))
        old.refresh_from_db()
        self.assertEqual(old.status, "cancelled")

    def test_migration_frees_old_cancelled_bookings(self):
        booking = self.make(status="cancelled")
        Reservation.objects.filter(id=booking.id).update(active_slot=True)
        migration = import_module("core.migrations.0009_free_cancelled_slots_and_customer_phone")
        migration.release_cancelled_slots(apps, None)
        booking.refresh_from_db()
        self.assertIsNone(booking.active_slot)


@plain_static
class DishImageTests(TestCase):
    def dish(self, name, url=""):
        category = Category.objects.get_or_create(name="Biryani", slug="biryani")[0]
        return MenuItem(category=category, name=name, price=100, image_url=url).display_image

    def test_dish_uses_its_own_local_picture(self):
        self.assertIn("img/menu/kacchi-biryani", self.dish("Kacchi Biryani"))

    def test_random_photo_links_are_ignored(self):
        url = self.dish("Kacchi Biryani", "https://loremflickr.com/400/300/biryani")
        self.assertIn("img/menu/kacchi-biryani", url)

    def test_staff_image_url_still_works(self):
        self.assertEqual(self.dish("Firni", "https://example.com/a.jpg"), "https://example.com/a.jpg")

    def test_unknown_dish_has_no_picture(self):
        self.assertEqual(self.dish("Something New"), "")


@plain_static
class AdminDashboardTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("admin", password="x")
        category = Category.objects.create(name="Biryani", slug="biryani")
        dish = MenuItem.objects.create(category=category, name="Kacchi Biryani", price=350)
        for status in ("pending", "cancelled"):
            order = Order.objects.create(customer=self.admin, status=status)
            OrderItem.objects.create(order=order, menu_item=dish, quantity=2, unit_price=350)

    def test_numbers_skip_cancelled_orders(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("admin:index"))
        self.assertContains(response, "Tk 740")
        data = dashboard_data(self.admin)
        self.assertEqual(data["today_sales"], 740)      # 2 x 350 + 40 delivery
        self.assertEqual(data["today_orders"], 1)
        self.assertEqual(data["pending_orders"], 1)
        self.assertEqual(data["top_dishes"][0]["sold"], 2)

    def test_dashboard_works_with_no_data(self):
        Order.objects.all().delete()
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 200)

    def test_staff_without_permission_sees_no_sales(self):
        staff = User.objects.create_user("staff", password="x", is_staff=True)
        staff.user_permissions.add(Permission.objects.get(codename="view_menuitem"))
        self.client.force_login(staff)
        response = self.client.get(reverse("admin:index"))
        self.assertNotContains(response, "Sales today")

    def test_customers_cannot_open_it(self):
        self.client.force_login(User.objects.create_user("c", password="x"))
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 302)

    def test_other_admin_pages_still_open(self):
        self.client.force_login(self.admin)
        for model in (
            "category", "menuitem", "order", "reservation",
            "restauranttable", "review", "customerprofile", "eventrequest",
        ):
            for page in ("changelist", "add"):
                url = reverse(f"admin:core_{model}_{page}")
                self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_admin_shows_error_when_slot_is_taken(self):
        table = RestaurantTable.objects.create(label="Table #1", capacity=2)
        data = {
            "customer": self.admin.id, "table": table.id, "date": "2030-01-01",
            "slot_start": "12:00", "slot_end": "14:00", "party_size": 2, "status": "confirmed",
        }
        self.client.force_login(self.admin)
        url = reverse("admin:core_reservation_add")
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertContains(self.client.post(url, data), "already booked")


class FakeSSLCommerz:
    """Stands in for the real gateway, so tests need no internet or keys."""

    def __init__(self, **validation):
        self.validation = validation
        self.sent = None

    def __call__(self, path, params=None, data=None):
        if data:
            self.sent = data
            return {"status": "SUCCESS", "GatewayPageURL": "https://sandbox.sslcommerz.com/pay/x"}
        return self.validation


with_keys = override_settings(SSLCOMMERZ_STORE_ID="test", SSLCOMMERZ_STORE_PASSWORD="test")
without_keys = override_settings(SSLCOMMERZ_STORE_ID="", SSLCOMMERZ_STORE_PASSWORD="", DEBUG=True)


@plain_static
class CheckoutTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a@example.com", "a@example.com", "x")
        CustomerProfile.objects.create(user=self.user, phone="01712345678")
        category = Category.objects.create(name="Biryani", slug="biryani")
        self.dish = MenuItem.objects.create(category=category, name="Kacchi Biryani", price=350)
        self.client.force_login(self.user)

    def checkout(self, **changes):
        self.client.post(reverse("add_to_cart", args=[self.dish.id]))
        data = {"payment_method": "cod", "delivery_address": "House 1, Road 2, Uttara"}
        return self.client.post(reverse("checkout"), {**data, **changes})

    def test_cash_on_delivery_saves_address(self):
        self.assertRedirects(self.checkout(), reverse("order_tracking"))
        order = Order.objects.get()
        self.assertEqual(order.delivery_address, "House 1, Road 2, Uttara")
        self.assertEqual(order.total, 390)
        self.assertIn("House 1, Road 2, Uttara", mail.outbox[0].body)
        self.assertContains(self.client.get(reverse("order_tracking")), "House 1, Road 2, Uttara")

    def test_address_is_required(self):
        for address in ("", "   ", "x" * 256):
            self.assertRedirects(self.checkout(delivery_address=address), reverse("cart"))
        self.assertFalse(Order.objects.exists())

    def test_only_two_payment_methods(self):
        for method in ("bkash", "nagad", "rocket", "card", "abc"):
            self.checkout(payment_method=method)
        self.assertFalse(Order.objects.exists())
        page = self.client.get(reverse("cart"))
        self.assertContains(page, "SSLCommerz")
        self.assertNotContains(page, "bKash")

    def test_old_account_without_phone_is_asked_once(self):
        CustomerProfile.objects.all().delete()
        self.checkout(phone="123")
        self.assertFalse(Order.objects.exists())
        self.checkout(phone="01812345678")
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(CustomerProfile.objects.get().phone, "01812345678")

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend",
        EMAIL_HOST="127.0.0.1", EMAIL_PORT=1,
    )
    def test_order_works_when_email_fails(self):
        with self.assertLogs("core.views", "ERROR"):
            response = self.checkout()
        self.assertRedirects(response, reverse("order_tracking"), fetch_redirect_response=False)
        page = self.client.get(reverse("order_tracking"))
        self.assertContains(page, "received successfully")
        self.assertNotContains(page, "email has been sent")

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend",
        EMAIL_HOST="127.0.0.1", EMAIL_PORT=1,
    )
    def test_admin_can_confirm_order_when_email_fails(self):
        order = Order.objects.create(customer=self.user, delivery_address="Uttara")
        self.client.force_login(User.objects.create_superuser("admin", password="x"))
        response = self.client.post(reverse("admin:core_order_change", args=[order.id]), {
            "customer": self.user.id, "status": "confirmed", "payment_method": "cod",
            "payment_status": "unpaid", "delivery_fee": "40", "delivery_address": "Uttara",
            "items-TOTAL_FORMS": 0, "items-INITIAL_FORMS": 0,
        }, follow=True)
        self.assertContains(response, "email could not be sent")
        order.refresh_from_db()
        self.assertEqual(order.status, "confirmed")


@plain_static
class PaymentTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a@example.com", "a@example.com", "Biryani#2026")
        CustomerProfile.objects.create(user=self.user, phone="01712345678")
        self.staff = User.objects.create_user("staff", password="x", is_staff=True)
        category = Category.objects.create(name="Biryani", slug="biryani")
        dish = MenuItem.objects.create(category=category, name="Kacchi Biryani", price=350)
        self.order = Order.objects.create(
            customer=self.user, payment_method="sslcommerz", delivery_address="Uttara",
        )
        OrderItem.objects.create(order=self.order, menu_item=dish, quantity=1, unit_price=350)
        self.page = reverse("payment_simulate", args=[self.order.id])
        self.client.force_login(self.user)

    def callback(self, result="success", tran_id=None, **validation):
        """SSLCommerz sends the customer back; validation = its real answer."""
        tran_id = tran_id or f"DS{self.order.id}-abc123"
        answer = {
            "status": "VALID", "tran_id": tran_id, "amount": "390.00",
            "currency_type": "BDT", "risk_level": "0", **validation,
        }
        # A browser without login and with CSRF checks on, like the real thing
        browser = Client(enforce_csrf_checks=True)
        with patch("core.payments._ask_sslcommerz", FakeSSLCommerz(**answer)):
            response = browser.post(
                reverse("payment_callback", args=[result]), {"tran_id": tran_id, "val_id": "v1"}
            )
        self.order.refresh_from_db()
        return response

    # ---------- Login ----------
    def test_payment_link_without_login_asks_to_login_then_returns(self):
        self.client.logout()
        response = self.client.get(self.page)
        self.assertRedirects(response, f"{reverse('login')}?next={self.page}")
        self.assertContains(self.client.get(response.url), f'name="next" value="{self.page}"')
        response = self.client.post(reverse("login"), {
            "email": "a@example.com", "password": "Biryani#2026", "next": self.page,
        })
        self.assertRedirects(response, self.page)

    def test_login_never_redirects_to_another_site(self):
        response = self.client.post(reverse("login"), {
            "email": "a@example.com", "password": "Biryani#2026", "next": "https://evil.example/",
        })
        self.assertRedirects(response, reverse("home"))

    def test_other_customers_cannot_open_the_payment_page(self):
        self.client.force_login(User.objects.create_user("b@example.com", password="x"))
        self.assertRedirects(self.client.get(self.page), reverse("cart"))
        result = self.client.get(reverse("payment_result", args=[self.order.id]))
        self.assertEqual(result.status_code, 404)

    # ---------- SSLCommerz ----------
    @with_keys
    def test_pay_button_opens_sslcommerz(self):
        gateway = FakeSSLCommerz()
        with patch("core.payments._ask_sslcommerz", gateway):
            response = self.client.post(self.page, {"action": "pay"})
        self.assertEqual(response.url, "https://sandbox.sslcommerz.com/pay/x")
        self.assertEqual(gateway.sent["total_amount"], "390.00")
        self.assertEqual(gateway.sent["cus_phone"], "01712345678")
        self.assertLessEqual(len(gateway.sent["tran_id"]), 30)
        self.assertEqual(payments.order_id_from(gateway.sent["tran_id"]), self.order.id)
        self.order.refresh_from_db()
        self.assertFalse(self.order.is_paid)

    @with_keys
    def test_no_internet_shows_a_message(self):
        with patch("core.payments.urlopen", side_effect=OSError), self.assertLogs("core.views"):
            response = self.client.post(self.page, {"action": "pay"}, follow=True)
        self.assertContains(response, "Please try again")

    @with_keys
    def test_valid_payment_marks_order_paid(self):
        response = self.callback()
        self.assertEqual(response.url, reverse("payment_result", args=[self.order.id]))
        self.assertTrue(self.order.is_paid)
        self.assertEqual(self.order.status, "confirmed")
        self.assertEqual(self.order.payment_status, "paid")
        self.assertContains(self.client.get(response.url, follow=True), "Payment received")

    @with_keys
    def test_customer_and_ipn_together_count_once(self):
        self.callback()
        self.assertEqual(self.callback("ipn").status_code, 200)
        self.assertEqual(len(mail.outbox), 1)

    @with_keys
    def test_fake_or_wrong_payments_are_not_accepted(self):
        for wrong in (
            {"status": "INVALID_TRANSACTION"}, {"status": "FAILED"}, {"amount": "10.00"},
            {"amount": "NaN"}, {"amount": None}, {"currency_type": "USD"}, {"tran_id": "DS999999-abc"},
        ):
            validation = dict(wrong)
            tran_id = validation.pop("tran_id", None)
            self.callback(tran_id=tran_id, **validation)
            self.assertFalse(self.order.is_paid, wrong)

    @with_keys
    def test_failed_or_cancelled_payment_can_be_tried_again(self):
        for result in ("fail", "cancel"):
            response = self.callback(result)
            self.assertFalse(self.order.is_paid)
            self.assertEqual(self.order.status, "pending")
            self.assertRedirects(self.client.get(response.url), self.page)
        self.assertContains(self.client.get(reverse("order_tracking")), "Pay Now")

    @with_keys
    def test_risky_payment_waits_for_staff(self):
        self.callback(risk_level="1")
        self.assertFalse(self.order.is_paid)
        self.assertEqual(self.order.payment_status, "pending")
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse("staff_dashboard")), "Check payment")

    @with_keys
    def test_late_payment_does_not_reopen_a_cancelled_order(self):
        Order.objects.filter(id=self.order.id).update(status="cancelled")
        response = self.callback()
        self.assertTrue(self.order.is_paid)
        self.assertEqual(self.order.status, "cancelled")
        self.assertContains(self.client.get(response.url, follow=True), "refund")

    # ---------- Demo mode ----------
    @without_keys
    def test_demo_mode(self):
        self.assertContains(self.client.get(self.page), "Demo mode")
        self.client.post(self.page, {"action": "pay"})
        self.order.refresh_from_db()
        self.assertTrue(self.order.is_paid)
        self.assertTrue(self.order.transaction_id.startswith("DEMO-"))

    @override_settings(SSLCOMMERZ_STORE_ID="", SSLCOMMERZ_STORE_PASSWORD="", DEBUG=False)
    def test_no_free_orders_on_the_live_site(self):
        self.client.post(self.page, {"action": "pay"})
        self.order.refresh_from_db()
        self.assertFalse(self.order.is_paid)

    # ---------- Staff panel ----------
    @with_keys
    def test_paid_order_shows_in_staff_panel_until_delivered(self):
        self.callback()
        self.client.force_login(self.staff)
        for button, status in (
            ("Start Preparing", "preparing"), ("Mark Ready", "ready"), ("Mark Delivered", "delivered"),
        ):
            page = self.client.get(reverse("staff_dashboard"))
            self.assertContains(page, button)
            self.assertContains(page, "Uttara")
            self.client.post(reverse("staff_update_order", args=[self.order.id, status]))
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "delivered")

    def test_staff_cannot_accept_unpaid_online_order(self):
        self.client.force_login(self.staff)
        page = self.client.get(reverse("staff_dashboard"))
        self.assertContains(page, "Not paid yet")
        self.assertNotContains(page, "✔ Accept")
        self.client.post(reverse("staff_update_order", args=[self.order.id, "preparing"]))
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "pending")


@plain_static
class StaffDashboardTests(TestCase):
    def setUp(self):
        self.customer = User.objects.create_user("c@example.com", password="x", first_name="Sadia")
        self.table = RestaurantTable.objects.create(label="Table #1", capacity=4)
        self.staff = User.objects.create_user("staff", "staff@example.com", "x", is_staff=True)
        self.url = reverse("staff_dashboard")

    def book(self, days, status="pending"):
        return Reservation.objects.create(
            customer=self.customer, table=self.table, status=status,
            date=timezone.localdate() + timedelta(days=days),
            slot_start=time(12), slot_end=time(14),
        )

    def test_staff_login_opens_the_new_dashboard(self):
        response = self.client.post(
            reverse("staff_login"), {"email": "STAFF@example.com", "password": "x"}, follow=True
        )
        self.assertRedirects(response, self.url)
        self.assertContains(response, "css/staff.css")

    def test_customers_cannot_open_it(self):
        self.client.force_login(self.customer)
        self.assertRedirects(self.client.get(self.url), reverse("staff_login"))

    def test_sales_only_with_permission(self):
        self.client.force_login(self.staff)
        self.assertNotContains(self.client.get(self.url), "Sales today")
        self.client.force_login(User.objects.create_superuser("admin", password="x"))
        self.assertContains(self.client.get(self.url), "Sales today")

    def test_old_booking_requests_are_kept_apart(self):
        old, new = self.book(-5), self.book(5)
        self.client.force_login(self.staff)
        context = self.client.get(self.url).context
        self.assertEqual(list(context["pending_reservations"]), [new])
        self.assertEqual(list(context["missed_reservations"]), [old])

    def test_booking_can_be_confirmed(self):
        booking = self.book(5)
        self.client.force_login(self.staff)
        self.client.post(reverse("staff_update_reservation", args=[booking.id, "confirmed"]))
        context = self.client.get(self.url).context
        self.assertEqual(list(context["upcoming_reservations"]), [booking])

    def test_every_list_is_shown_in_pages_of_twenty(self):
        for days in range(1, 26):
            self.book(days, status="confirmed")
        self.client.force_login(self.staff)
        response = self.client.get(self.url)
        self.assertEqual(len(response.context["upcoming_reservations"]), 25)
        self.assertEqual(response.context["staff_per_page"], settings.STAFF_ITEMS_PER_PAGE)
        self.assertContains(response, "data-paged")
        for section in ("overview", "orders", "kitchen", "bookings", "events", "packages", "menu"):
            self.assertContains(response, f'<section id="{section}">')

    def test_best_sellers_all_on_staff_page_top_five_in_admin(self):
        food = Category.objects.create(name="Main", slug="main")
        order = Order.objects.create(customer=self.customer)
        for n in range(7):
            dish = MenuItem.objects.create(category=food, name=f"Dish {n}", price=100)
            OrderItem.objects.create(order=order, menu_item=dish, quantity=n + 1, unit_price=100)
        admin = User.objects.create_superuser("boss", "boss@example.com", "x")
        self.client.force_login(admin)
        staff_page = self.client.get(self.url).content.decode()
        admin_page = self.client.get(reverse("admin:index")).content.decode()
        self.assertEqual(sum(f"Dish {n}<" in staff_page for n in range(7)), 7)
        self.assertEqual(sum(f"Dish {n}<" in admin_page for n in range(7)), 5)


@plain_static
class HomeAndReviewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a@example.com", password="x", first_name="Sadia")
        category = Category.objects.create(name="Biryani", slug="biryani")
        self.dishes = [
            MenuItem.objects.create(category=category, name=f"Dish {n:02}", price=100)
            for n in range(14)
        ]

    def add_reviews(self, count):
        for dish in self.dishes[:count]:
            Review.objects.create(customer=self.user, menu_item=dish, rating=4, comment="Tasty")

    def test_home_shows_two_rows_of_dishes_and_reviews(self):
        self.add_reviews(14)
        response = self.client.get(reverse("home"))
        self.assertEqual(len(response.context["featured"]), 8)          # 4 per row
        self.assertEqual(len(response.context["recent_reviews"]), 6)    # 3 per row
        self.assertContains(response, "View All Reviews")

    def test_add_to_cart_from_home(self):
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse("home")), "data-add-to-cart", count=8)
        url = reverse("add_to_cart", args=[self.dishes[0].id])
        for count in (1, 2):    # with JavaScript: no reload
            response = self.client.post(url, headers={"X-Requested-With": "XMLHttpRequest"})
            self.assertEqual(response.json(), {"cart_count": count})
        back = reverse("home") + "#popular"     # without JavaScript
        self.assertRedirects(self.client.post(url, {"next": back}), back)
        self.assertEqual(self.client.session["cart"], {str(self.dishes[0].id): 3})

    def test_add_to_cart_never_redirects_to_another_site(self):
        self.client.force_login(self.user)
        url = reverse("add_to_cart", args=[self.dishes[0].id])
        response = self.client.post(url, {"next": "https://evil.example/"})
        self.assertRedirects(response, reverse("cart"))

    def popular(self):
        return [dish.name for dish in self.client.get(reverse("home")).context["featured"]]

    def sell(self, dish, quantity, status="delivered"):
        order = Order.objects.create(customer=self.user, status=status)
        OrderItem.objects.create(order=order, menu_item=dish, quantity=quantity, unit_price=100)

    def test_popular_dishes_are_the_best_sellers(self):
        self.sell(self.dishes[12], 2)
        self.sell(self.dishes[12], 3)       # 5 in two orders
        self.sell(self.dishes[10], 4)
        self.sell(self.dishes[11], 99, status="cancelled")
        self.assertEqual(self.popular()[:3], ["Dish 12", "Dish 10", "Dish 00"])
        self.assertNotIn("Dish 11", self.popular())
        self.assertEqual(len(self.popular()), 8)

    def test_admin_picks_come_before_best_sellers(self):
        self.sell(self.dishes[12], 50)
        MenuItem.objects.filter(name__in=["Dish 09", "Dish 13"]).update(is_featured=True)
        self.assertEqual(self.popular()[:3], ["Dish 09", "Dish 13", "Dish 12"])

    def test_sold_out_dishes_are_not_popular(self):
        MenuItem.objects.filter(name="Dish 09").update(is_featured=True, is_available=False)
        self.assertNotIn("Dish 09", self.popular())

    def test_admin_can_pick_dishes_in_both_places_but_staff_cannot(self):
        dish = self.dishes[13]
        data = {"name": dish.name, "category": dish.category_id, "price": "100", "is_available": "on"}
        url = reverse("admin_menu_edit", args=[dish.id])

        self.client.force_login(User.objects.create_user("staff", password="x", is_staff=True))
        self.client.post(url, {**data, "is_featured": "on"})
        self.assertNotIn(dish.name, self.popular())

        self.client.force_login(User.objects.create_superuser("boss", password="x"))
        self.client.post(url, {**data, "is_featured": "on"})
        self.assertEqual(self.popular()[0], dish.name)
        self.client.post(url, data)
        self.assertNotIn(dish.name, self.popular())

        listing = self.client.get(reverse("admin:core_menuitem_changelist"))
        self.assertContains(listing, "is_featured")

    def test_reviews_page_shows_all_reviews(self):
        self.add_reviews(14)
        url = reverse("reviews")
        self.assertEqual(len(self.client.get(url).context["page"]), 12)
        self.assertEqual(len(self.client.get(url, {"page": 2}).context["page"]), 2)

    def test_reviews_page_without_reviews(self):
        self.assertContains(self.client.get(reverse("reviews")), "No reviews yet")


@plain_static
class ProfileTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("a@example.com", "a@example.com", "x", first_name="Sadia")
        self.url = reverse("profile")
        self.data = {"full_name": "Sadia Ela", "phone": "01712345678", "address": "House 1, Uttara"}

    def test_navbar_shows_my_profile_only_after_login(self):
        self.assertNotContains(self.client.get(reverse("home")), "My Profile")
        self.assertRedirects(self.client.get(self.url), f"{reverse('login')}?next={self.url}")
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse("home")), "My Profile")

    def test_save_profile(self):
        self.client.force_login(self.user)      # an old account without a saved phone
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertRedirects(self.client.post(self.url, self.data), self.url)
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, "Sadia Ela")
        self.assertEqual(self.user.customer_profile.phone, "01712345678")
        self.assertEqual(self.user.customer_profile.address, "House 1, Uttara")

    def test_wrong_values_are_not_saved(self):
        self.client.force_login(self.user)
        for wrong in ({"phone": "123"}, {"full_name": " "}, {"address": "x" * 256}):
            self.assertEqual(self.client.post(self.url, {**self.data, **wrong}).status_code, 200)
        self.assertFalse(CustomerProfile.objects.exists())

    def test_only_own_orders_are_listed(self):
        mine = Order.objects.create(customer=self.user)
        Order.objects.create(customer=User.objects.create_user("b@example.com"))
        self.client.force_login(self.user)
        self.assertEqual(list(self.client.get(self.url).context["page"]), [mine])

    def test_saved_address_is_filled_in_at_checkout(self):
        CustomerProfile.objects.create(user=self.user, phone="01712345678")
        category = Category.objects.create(name="Biryani", slug="biryani")
        dish = MenuItem.objects.create(category=category, name="Kacchi Biryani", price=350)
        self.client.force_login(self.user)

        def order_to(address):
            self.client.post(reverse("add_to_cart", args=[dish.id]))
            page = self.client.get(reverse("cart"))
            self.client.post(
                reverse("checkout"), {"payment_method": "cod", "delivery_address": address}
            )
            return page.context["last_address"]

        self.assertEqual(order_to("Home"), "")
        self.assertEqual(order_to("Office"), "Home")    # one order elsewhere...
        self.assertEqual(order_to("Home"), "Home")      # ...doesn't change the profile


@plain_static
class RoleTests(TestCase):
    """Staff run the restaurant, only admins manage the system."""

    def setUp(self):
        self.staff = User.objects.create_user("staff", "staff@example.com", "x", is_staff=True)
        self.admin = User.objects.create_superuser("boss", "boss@example.com", "y")
        self.customer = User.objects.create_user("c@example.com", "c@example.com", "z")
        self.category = Category.objects.create(name="Biryani", slug="biryani")
        self.dish = MenuItem.objects.create(category=self.category, name="Kacchi Biryani", price=350)

    def login(self, page, email, password):
        self.client.logout()
        field = "email" if page == "staff_login" else "username"
        return self.client.post(reverse(page), {field: email, "password": password})

    def logged_in_as(self):
        return int(self.client.session.get("_auth_user_id", 0))

    # ---------- Login with email ----------
    def test_staff_login_with_email(self):
        for email, password, user_id in (
            ("staff@example.com", "x", self.staff.id), ("boss@example.com", "y", self.admin.id),
            ("staff@example.com", "wrong", 0), ("c@example.com", "z", 0), ("", "x", 0),
        ):
            self.login("staff_login", email, password)
            self.assertEqual(self.logged_in_as(), user_id, email)

    def test_admin_login_with_email(self):
        self.assertContains(self.client.get(reverse("admin:login")), "Email")
        self.login("admin:login", "Boss@Example.com", "y")
        self.assertEqual(self.logged_in_as(), self.admin.id)
        for email, password in (("boss@example.com", "wrong"), ("c@example.com", "z")):
            self.assertContains(self.login("admin:login", email, password), "Wrong email or password")
            self.assertEqual(self.logged_in_as(), 0)

    def test_staff_cannot_enter_the_admin_panel(self):
        response = self.login("admin:login", "staff@example.com", "x")
        self.assertContains(response, "Please use Staff Login")
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 302)
        self.assertEqual(self.client.get(reverse("admin:auth_user_changelist")).status_code, 302)

    def test_admin_without_saved_email_is_not_locked_out(self):
        User.objects.create_superuser("old", password="y")
        for page in ("staff_login", "admin:login"):
            self.login(page, "old", "y")
            self.assertNotEqual(self.logged_in_as(), 0, page)

    def test_same_email_for_customer_and_staff_account(self):
        User.objects.create_user("boss-customer", "boss@example.com", "z")
        response = self.client.post(reverse("login"), {"email": "boss@example.com", "password": "z"})
        self.assertRedirects(response, reverse("home"))
        self.login("staff_login", "boss@example.com", "y")
        self.assertEqual(self.logged_in_as(), self.admin.id)

    def test_footer_links(self):
        home = reverse("home")
        self.assertContains(self.client.get(home), "Admin Login")
        self.client.force_login(self.staff)
        self.assertNotContains(self.client.get(home), "Admin Panel")
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(home), "Admin Panel")

    # ---------- Menu ----------
    def test_staff_can_only_change_availability(self):
        self.client.force_login(self.staff)
        page = self.client.get(reverse("staff_dashboard"))
        self.assertContains(page, "Mark sold out")
        self.assertNotContains(page, reverse("admin_menu_edit", args=[self.dish.id]))
        self.assertNotContains(page, reverse("admin_menu_delete", args=[self.dish.id]))
        self.assertNotContains(page, reverse("admin_menu_add"))

        new = {"name": "X", "category": self.category.id, "price": "1"}
        self.client.post(reverse("admin_menu_add"), new)
        self.client.post(reverse("admin_menu_edit", args=[self.dish.id]), new)
        self.client.post(reverse("admin_menu_delete", args=[self.dish.id]))
        self.assertEqual(list(MenuItem.objects.values_list("name", "price")), [("Kacchi Biryani", 350)])

        url = reverse("staff_menu_availability", args=[self.dish.id])
        for value in ("0", "1"):
            self.client.post(url, {"available": value})
            self.dish.refresh_from_db()
            self.assertEqual(self.dish.is_available, value == "1")

    def test_admin_delete_keeps_dishes_from_past_orders(self):
        self.client.force_login(self.admin)
        order = Order.objects.create(customer=self.customer)
        OrderItem.objects.create(order=order, menu_item=self.dish, quantity=1, unit_price=350)
        unused = MenuItem.objects.create(category=self.category, name="Unused", price=10)

        self.client.post(reverse("admin_menu_delete", args=[unused.id]))
        self.assertFalse(MenuItem.objects.filter(id=unused.id).exists())

        self.client.post(reverse("admin_menu_delete", args=[self.dish.id]))
        self.dish.refresh_from_db()
        self.assertFalse(self.dish.is_available)

    def test_customers_cannot_change_availability(self):
        self.client.force_login(self.customer)
        self.client.post(
            reverse("staff_menu_availability", args=[self.dish.id]), {"available": "0"}
        )
        self.dish.refresh_from_db()
        self.assertTrue(self.dish.is_available)

    def test_admin_can_edit_the_menu(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("admin_menu_edit", args=[self.dish.id]), {
            "name": "Kacchi", "category": self.category.id, "price": "400", "is_available": "on",
        })
        self.dish.refresh_from_db()
        self.assertEqual((self.dish.name, self.dish.price), ("Kacchi", 400))

    def test_sold_out_dish_cannot_be_ordered_from_an_old_cart(self):
        CustomerProfile.objects.create(user=self.customer, phone="01712345678")
        self.client.force_login(self.customer)
        self.client.post(reverse("add_to_cart", args=[self.dish.id]))
        MenuItem.objects.update(is_available=False)
        response = self.client.post(
            reverse("checkout"), {"payment_method": "cod", "delivery_address": "Uttara"}, follow=True
        )
        self.assertContains(response, "sold out")
        self.assertFalse(Order.objects.exists())

    # ---------- Users ----------
    def test_admin_can_make_a_staff_account_with_email(self):
        self.client.force_login(self.admin)
        self.client.post(reverse("admin:auth_user_add"), {
            "username": "rahim", "email": "rahim@example.com", "first_name": "Rahim",
            "is_staff": "on", "password1": "Kitchen#2026", "password2": "Kitchen#2026",
        })
        self.login("staff_login", "rahim@example.com", "Kitchen#2026")
        self.assertEqual(self.logged_in_as(), User.objects.get(username="rahim").id)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("admin:auth_user_changelist")), "Staff")


@plain_static
class EventTests(TestCase):
    def setUp(self):
        self.customer = User.objects.create_user("c@example.com", "c@example.com", "x", first_name="Sadia")
        CustomerProfile.objects.create(user=self.customer, phone="01712345678")
        self.staff = User.objects.create_user("staff", password="x", is_staff=True)
        self.admin = User.objects.create_superuser("boss", password="x")
        self.url = reverse("plan_event")
        self.day = timezone.localdate() + timedelta(days=10)
        self.standard = EventPackage.objects.get(name="Standard")    # from migration 0020
        self.data = {
            "package": str(self.standard.id),
            "event_type": "birthday", "date": self.day.isoformat(), "start_time": "18:00",
            "end_time": "21:00", "guests": "40", "phone": "01712345678", "details": "Kacchi for everyone",
        }

    def send(self, **changes):
        self.client.force_login(self.customer)
        return self.client.post(self.url, {**self.data, **changes})

    def make(self, **changes):
        data = {
            "customer": self.customer, "event_type": "birthday", "date": self.day,
            "start_time": time(18), "guests": 40,
        }
        return EventRequest.objects.create(**{**data, **changes})

    def update(self, user, event, status, **data):
        self.client.force_login(user)
        self.client.post(reverse("staff_update_event", args=[event.id, status]), data)
        event.refresh_from_db()
        return event.status

    # ---------- Customer ----------
    def test_home_button_opens_the_event_page(self):
        self.assertContains(self.client.get(reverse("home")), f'href="{self.url}" class="btn btn-sm btn-brick">Plan Event')

    def test_visitor_fills_the_form_then_logs_in_and_it_is_sent(self):
        page = self.client.get(self.url)
        self.assertContains(page, "Send Request")
        self.assertContains(page, "Standard (Most popular)")
        login_page = reverse("login") + "?next=%2Fevents%2F"
        self.assertRedirects(self.client.post(self.url, self.data), login_page)
        self.assertFalse(EventRequest.objects.exists())

        self.client.force_login(self.customer)
        self.assertRedirects(self.client.get(self.url), reverse("profile") + "#events")
        self.assertEqual(EventRequest.objects.get().customer, self.customer)
        self.assertNotIn("pending_event", self.client.session)

    def test_visitor_sees_mistakes_before_the_login(self):
        page = self.client.post(self.url, {**self.data, "guests": "9"})
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Events are for 10 or more guests")
        self.assertNotIn("pending_event", self.client.session)

    def test_send_request(self):
        self.assertRedirects(self.send(), reverse("profile") + "#events")
        event = EventRequest.objects.get()
        self.assertEqual((event.customer, event.guests, event.status), (self.customer, 40, "new"))
        self.assertEqual((event.start_time, event.end_time), (time(18), time(21)))
        self.assertEqual(mail.outbox[0].to, ["c@example.com"])
        self.assertIn("Our admin will contact you", mail.outbox[0].body)
        self.assertContains(self.client.get(reverse("profile")), "Kacchi for everyone")

    def test_wrong_values_are_rejected_and_stay_in_the_form(self):
        soon = timezone.localdate() + timedelta(days=EventRequestForm.NOTICE_DAYS - 1)
        for wrong in (
            {"guests": "7"}, {"guests": "301"}, {"guests": "abc"}, {"guests": "-5"},
            {"date": soon.isoformat()}, {"date": "abc"}, {"start_time": "03:00"},
            {"end_time": ""}, {"end_time": "17:00"}, {"end_time": "18:00"}, {"end_time": "19:00"},
            {"event_type": "abc"}, {"phone": ""}, {"phone": "123"}, {"details": "x" * 1001},
        ):
            response = self.send(**wrong)
            self.assertEqual(response.status_code, 200, wrong)
            self.assertTrue(response.context["form"].errors, wrong)
        self.assertFalse(EventRequest.objects.exists())

    def test_end_time_is_shown_and_old_requests_without_it_still_work(self):
        self.make(end_time=time(21))
        self.make()
        for user, page in ((self.customer, "profile"), (self.admin, "staff_dashboard")):
            self.client.force_login(user)
            self.assertContains(self.client.get(reverse(page)), "6:00 PM – 9:00 PM", count=1)

    def test_first_allowed_day_works(self):
        day = timezone.localdate() + timedelta(days=EventRequestForm.NOTICE_DAYS)
        self.send(date=day.isoformat(), guests="10")
        self.assertEqual(EventRequest.objects.count(), 1)

    def test_form_fields(self):
        self.client.force_login(self.customer)
        page = self.client.get(self.url)
        self.assertContains(page, 'value="01712345678"')    # from the profile
        self.assertNotContains(page, "budget")
        required = [f.name for f in page.context["form"] if f.field.required]
        self.assertEqual(
            required, ["event_type", "date", "start_time", "end_time", "guests", "phone", "package"]
        )
        self.assertContains(
            page, "Standard (Most popular) — Tk 650 / person: Kacchi Biryani, Chicken Kebab, Borhani, Firni"
        )
        self.assertContains(page, "Basic — Tk 450 / person: Kacchi Biryani, Borhani, Firni")
        self.assertContains(page, "Custom menu")
        self.assertNotContains(page, "* Required")

    def test_package_price_is_saved_with_the_request(self):
        self.send()
        event = EventRequest.objects.get()
        self.assertEqual((event.package, event.price_per_person, event.estimated_total), (self.standard, 650, 26000))
        # A later price change does not change this request
        EventPackage.objects.filter(id=self.standard.id).update(price_per_person=999)
        event.refresh_from_db()
        self.assertEqual(event.estimated_total, 26000)

    def test_custom_menu_has_no_package(self):
        self.send(package="custom")
        event = EventRequest.objects.get()
        self.assertEqual((event.package, event.estimated_total), (None, None))

    def test_unknown_or_hidden_package_is_rejected(self):
        EventPackage.objects.filter(name="Premium").update(is_active=False)
        premium = EventPackage.objects.get(name="Premium")
        for wrong in ("", "999", "abc", str(premium.id)):
            self.assertEqual(self.send(package=wrong).status_code, 200, wrong)
        self.assertFalse(EventRequest.objects.exists())

    def test_staff_see_the_phone_given_for_the_event(self):
        self.send(phone="01898765432")
        self.assertEqual(CustomerProfile.objects.get().phone, "01712345678")    # unchanged
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse("staff_dashboard")), "01898765432")

    def test_old_account_without_phone_is_asked(self):
        CustomerProfile.objects.all().delete()
        self.send(phone="123")
        self.assertFalse(EventRequest.objects.exists())
        self.send(phone="01812345678")
        self.assertEqual(self.customer.event_requests.count(), 1)
        self.assertEqual(CustomerProfile.objects.get().phone, "01812345678")

    def test_at_most_three_open_requests(self):
        for _ in range(5):
            self.send()
        self.assertEqual(EventRequest.objects.count(), 3)

    def test_customer_can_cancel_only_own_coming_event(self):
        mine = self.make()
        over = self.make(status="confirmed", final_price=1000, date=timezone.localdate() - timedelta(days=1))
        other = self.make(customer=self.staff)
        self.client.force_login(self.customer)
        for event in (mine, over, other):
            self.client.post(reverse("cancel_event", args=[event.id]))
            event.refresh_from_db()
        self.assertEqual([mine.status, over.status, other.status], ["cancelled", "confirmed", "new"])
        self.assertIsNone(mine.refund_amount)

    # ---------- Advance payment and refund ----------
    def paid_event(self, days_ahead=10, hours=0):
        start = timezone.localtime() + timedelta(days=days_ahead, hours=hours)
        return self.make(
            date=start.date(), start_time=start.time().replace(microsecond=0),
            status="confirmed", final_price=20000, advance_amount=6000,
            advance_paid_at=timezone.now(), advance_transaction_id="EV1-abc",
        )

    def test_refund_when_cancelled_more_than_a_day_before(self):
        event = self.paid_event(days_ahead=2)
        self.client.force_login(self.customer)
        self.client.post(reverse("cancel_event", args=[event.id]))
        event.refresh_from_db()
        self.assertEqual((event.status, event.refund_amount), ("cancelled", 900))    # 15% of 6000
        self.assertIn("Tk 900 back", mail.outbox[-1].body)

    def test_no_refund_less_than_a_day_before(self):
        event = self.paid_event(days_ahead=0, hours=5)
        self.client.force_login(self.customer)
        self.client.post(reverse("cancel_event", args=[event.id]))
        event.refresh_from_db()
        self.assertEqual((event.status, event.refund_amount), ("cancelled", None))

    def test_restaurant_cancel_returns_the_whole_advance(self):
        event = self.paid_event()
        self.assertEqual(self.update(self.admin, event, "cancelled"), "cancelled")
        self.assertEqual(event.refund_amount, 6000)
        page = self.client.get(reverse("staff_dashboard"))
        self.assertContains(page, "Refunds to send")
        self.assertEqual(self.update(self.admin, event, "refunded"), "cancelled")
        self.assertIsNotNone(event.refunded_at)
        self.assertNotContains(self.client.get(reverse("staff_dashboard")), "Refunds to send")

    def asked(self):
        event = self.make()
        self.update(self.admin, event, "awaiting_advance", final_price="20000")
        return event

    @override_settings(DEBUG=True, SSLCOMMERZ_STORE_ID="", SSLCOMMERZ_STORE_PASSWORD="")
    def test_customer_pays_the_advance(self):
        event = self.asked()
        self.assertEqual((event.advance_amount, event.status), (6000, "awaiting_advance"))
        self.client.force_login(self.customer)
        self.assertContains(self.client.get(reverse("profile")), "Pay advance Tk 6000")
        response = self.client.post(reverse("pay_event_advance", args=[event.id]))
        self.assertRedirects(response, reverse("profile") + "#events")
        event.refresh_from_db()
        self.assertEqual(event.status, "confirmed")
        self.assertIsNotNone(event.advance_paid_at)
        self.assertIn("Tk 14000 on the day", mail.outbox[-1].body)

    def test_late_advance_cancels_the_event(self):
        from django.core.management import call_command
        event = self.asked()
        EventRequest.objects.filter(id=event.id).update(advance_due_at=timezone.now() - timedelta(minutes=1))
        on_time = self.asked()
        call_command("check_reservations", verbosity=0, stdout=StringIO())
        event.refresh_from_db()
        on_time.refresh_from_db()
        self.assertEqual((event.status, on_time.status), ("cancelled", "awaiting_advance"))
        self.assertIn("did not pay the advance", mail.outbox[-1].body)
        self.client.force_login(self.customer)
        self.client.post(reverse("pay_event_advance", args=[event.id]))
        event.refresh_from_db()
        self.assertIsNone(event.advance_paid_at)

    def test_sslcommerz_advance_payment(self):
        event = self.asked()
        answer = {"status": "VALID", "tran_id": f"EV{event.id}-abc123", "amount": "6000.00",
                  "currency_type": "BDT", "risk_level": "0"}
        with patch("core.payments.validate", return_value=answer):
            self.client.post(reverse("payment_callback", args=["ipn"]), {"val_id": "x"})
        event.refresh_from_db()
        self.assertEqual((event.status, event.advance_transaction_id), ("confirmed", f"EV{event.id}-abc123"))

    def test_too_small_advance_payment_is_ignored(self):
        event = self.asked()
        answer = {"status": "VALID", "tran_id": f"EV{event.id}-abc123", "amount": "100.00",
                  "currency_type": "BDT", "risk_level": "0"}
        with patch("core.payments.validate", return_value=answer), self.assertLogs("core.views"):
            self.client.post(reverse("payment_callback", args=["ipn"]), {"val_id": "x"})
        event.refresh_from_db()
        self.assertEqual(event.status, "awaiting_advance")

    # ---------- Staff and admin ----------
    def test_staff_can_only_mark_contacted(self):
        event = self.make()
        self.assertEqual(self.update(self.staff, event, "awaiting_advance", final_price="5000"), "new")
        self.assertEqual(self.update(self.staff, event, "cancelled"), "new")
        self.assertEqual(self.update(self.staff, event, "contacted"), "contacted")
        page = self.client.get(reverse("staff_dashboard"))
        self.assertContains(page, "01712345678")
        self.assertNotContains(page, "final_price")

    def test_admin_sets_the_price_and_asks_for_the_advance(self):
        event = self.make()
        for price in ("", "0", "-5", "abc", "²", "99999999999999"):
            self.assertEqual(self.update(self.admin, event, "awaiting_advance", final_price=price), "new", price)
        self.assertEqual(self.update(self.admin, event, "awaiting_advance", final_price="25000"), "awaiting_advance")
        self.assertEqual((event.final_price, event.advance_amount), (25000, 7500))
        hours = (event.advance_due_at - timezone.now()).total_seconds() / 3600
        self.assertAlmostEqual(hours, 24, delta=0.1)
        self.assertIn("advance of Tk 7500", mail.outbox[-1].body)
        self.client.force_login(self.customer)
        self.assertContains(self.client.get(reverse("profile")), "Tk 25000")

    def test_cancelled_event_cannot_be_asked_for_advance(self):
        event = self.make(status="cancelled")
        self.assertEqual(self.update(self.admin, event, "awaiting_advance", final_price="5000"), "cancelled")

    def test_admin_panel_keeps_the_notice_rule_for_new_events(self):
        self.client.force_login(self.admin)
        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
        data = {**self.data, "customer": self.customer.id, "status": "new", "date": tomorrow, "guests": "5"}
        response = self.client.post(reverse("admin:core_eventrequest_add"), data)
        self.assertContains(response, "or later")
        self.assertContains(response, "Events are for 10 to 300 guests")
        self.assertFalse(EventRequest.objects.exists())
        # An old event in the past can still be changed
        old = self.make(date=timezone.localdate() - timedelta(days=5))
        url = reverse("admin:core_eventrequest_change", args=[old.id])
        changed = {**data, "date": old.date.isoformat(), "guests": "40", "status": "cancelled"}
        self.assertEqual(self.client.post(url, changed).status_code, 302)

    def test_customers_cannot_change_status(self):
        self.assertEqual(self.update(self.customer, self.make(), "contacted"), "new")

    def test_admin_panel_needs_price_and_sends_email(self):
        event = self.make()
        self.client.force_login(self.admin)
        url = reverse("admin:core_eventrequest_change", args=[event.id])
        data = {**self.data, "customer": self.customer.id, "status": "confirmed", "final_price": ""}
        self.assertContains(self.client.post(url, data), "Enter the final price")
        self.assertEqual(self.client.post(url, {**data, "final_price": "9000"}).status_code, 302)
        self.assertIn("Tk 9000", mail.outbox[-1].body)


@plain_static
class MenuPageTests(TestCase):
    def setUp(self):
        self.url = reverse("menu")
        for order, (name, count) in enumerate((("Pizza", 45), ("Drinks", 3))):
            category = Category.objects.create(name=name, slug=name.lower(), display_order=order)
            MenuItem.objects.bulk_create(
                MenuItem(category=category, name=f"{name} {n:02}", price=100) for n in range(count)
            )

    def names(self, **query):
        return [dish.name for dish in self.client.get(self.url, query).context["page"]]

    def test_twenty_dishes_per_page_and_none_lost(self):
        pages = [self.names(page=n) for n in (1, 2, 3)]
        self.assertEqual([len(page) for page in pages], [20, 20, 8])
        self.assertEqual(len(set(sum(pages, []))), 48)

    def test_category_and_search_have_pages_too(self):
        self.assertEqual(len(self.names(category="pizza")), 20)
        self.assertEqual(len(self.names(category="pizza", page=3)), 5)
        self.assertEqual(len(self.names(q="PIZZA", page=3)), 5)
        self.assertEqual(self.names(q="02"), ["Pizza 02", "Drinks 02"])
        self.assertEqual(self.names(q="02", category="drinks"), ["Drinks 02"])

    def test_page_links_keep_category_and_search(self):
        page = self.client.get(self.url, {"category": "pizza", "q": "pizza"})
        self.assertContains(page, 'href="?category=pizza&amp;q=pizza&amp;page=2"')

    def test_no_page_numbers_for_a_short_list(self):
        self.assertNotContains(self.client.get(self.url, {"category": "drinks"}), 'class="page-numbers"')

    def test_strange_input_does_not_crash(self):
        for query in ({"page": "abc"}, {"page": "999"}, {"category": "x"}, {"q": "<b>&#%"}):
            self.assertEqual(self.client.get(self.url, query).status_code, 200)
        self.assertNotContains(self.client.get(self.url, {"q": "<b>x"}), "<b>x")

    def test_sold_out_dishes_are_shown_greyed_out_at_the_end(self):
        MenuItem.objects.filter(name="Pizza 00").update(is_available=False)
        self.assertEqual(self.names(q="00"), ["Drinks 00", "Pizza 00"])
        page = self.client.get(self.url, {"q": "Pizza 00"})
        self.assertContains(page, "is-sold-out")
        self.assertContains(page, "disabled>Sold out</button>")


@plain_static
class BusinessRuleTests(TestCase):
    """Changing a number in settings.py is enough to change the rule."""

    def setUp(self):
        self.user = User.objects.create_user("a@example.com", password="x")
        CustomerProfile.objects.create(user=self.user, phone="01712345678")
        category = Category.objects.create(name="Biryani", slug="biryani")
        self.dish = MenuItem.objects.create(category=category, name="Kacchi Biryani", price=350)
        self.table = RestaurantTable.objects.create(label="Table #1", capacity=4)
        self.client.force_login(self.user)

    def book(self, slot="12:00"):
        day = timezone.localdate() + timedelta(days=3)
        self.client.post(reverse("book_reservation"), {
            "table_id": self.table.id, "date": day.isoformat(), "slot_start": slot, "party_size": 2,
        })

    @override_settings(DELIVERY_FEE=60)
    def test_delivery_fee(self):
        self.client.post(reverse("add_to_cart", args=[self.dish.id]))
        self.assertContains(self.client.get(reverse("cart")), "Tk 410")
        self.client.post(reverse("checkout"), {"payment_method": "cod", "delivery_address": "Uttara"})
        self.assertEqual(Order.objects.get().total, 410)

    @override_settings(DELIVERY_FEE=60)
    def test_old_orders_keep_their_old_fee(self):
        order = Order.objects.create(customer=self.user, delivery_fee=40)
        order.refresh_from_db()
        self.assertEqual(order.total, 40)

    @override_settings(MAX_BOOKINGS_PER_DAY=1)
    def test_booking_limit(self):
        self.book("12:00")
        self.book("14:00")
        self.assertEqual(Reservation.objects.count(), 1)

    def test_only_slots_from_settings_can_be_booked(self):
        self.book("13:00")
        self.assertFalse(Reservation.objects.exists())
        self.book("22:00")
        self.assertEqual(Reservation.objects.get().slot_end, time(23))

    @override_settings(BOOKING_SLOTS=[("10:00", "12:00"), ("12:00", "14:00")])
    def test_slots_on_the_page(self):
        page = self.client.get(reverse("reservation"))
        self.assertContains(page, "10:00 AM - 12:00 PM")
        self.assertContains(page, "12:00 - 2:00 PM")
        self.assertNotContains(page, "10:00 - 11:00 PM")

    @override_settings(MENU_ITEMS_PER_PAGE=1)
    def test_menu_page_size(self):
        MenuItem.objects.create(category=self.dish.category, name="Morog Polao", price=280)
        self.assertEqual(len(self.client.get(reverse("menu")).context["page"]), 1)


@plain_static
class FacultyAuditTests(TestCase):
    """The problems the faculty found, one test group each."""

    def setUp(self):
        self.customer = User.objects.create_user("c@example.com", "c@example.com", "Biryani#2026")
        self.staff = User.objects.create_user("staff", "staff@example.com", "x", is_staff=True)
        self.staff2 = User.objects.create_user("staff2", "staff2@example.com", "x", is_staff=True)
        category = Category.objects.create(name="Biryani", slug="biryani")
        self.dish = MenuItem.objects.create(category=category, name="Kacchi Biryani", price=350)
        self.table = RestaurantTable.objects.create(label="Table #1", capacity=4)

    def order(self, status="pending"):
        order = Order.objects.create(customer=self.customer, status=status)
        OrderItem.objects.create(order=order, menu_item=self.dish, quantity=1, unit_price=350)
        return order

    # ---------- 1. Review only after buying ----------
    def review(self):
        self.client.force_login(self.customer)
        self.client.post(reverse("submit_review"), {"menu_item_id": self.dish.id, "rating": "5"})
        return Review.objects.count()

    def test_no_review_without_a_delivered_order(self):
        self.assertEqual(self.review(), 0)
        for status in ("pending", "preparing", "cancelled"):
            self.order(status)
            self.assertEqual(self.review(), 0, status)
        self.order("delivered")
        self.assertEqual(self.review(), 1)

    # ---------- 2. Login limit ----------
    def login(self, page, email, password):
        self.client.logout()
        field = "username" if page == "admin:login" else "email"
        return self.client.post(reverse(page), {field: email, "password": password})

    def logged_in(self):
        return "_auth_user_id" in self.client.session

    def test_five_wrong_passwords_lock_the_email(self):
        for _ in range(4):
            self.login("login", "c@example.com", "wrong")
        self.assertContains(self.login("login", "c@example.com", "wrong"), "Too many wrong passwords")
        self.login("login", "c@example.com", "Biryani#2026")    # right password, still locked
        self.assertFalse(self.logged_in())
        self.login("login", "C@EXAMPLE.COM ", "Biryani#2026")   # same email, other spelling
        self.assertFalse(self.logged_in())

    def test_lock_ends_after_fifteen_minutes(self):
        for _ in range(5):
            self.login("login", "c@example.com", "wrong")
        LoginAttempt.objects.update(locked_until=timezone.now() - timedelta(seconds=1))
        self.login("login", "c@example.com", "Biryani#2026")
        self.assertTrue(self.logged_in())
        self.assertFalse(LoginAttempt.objects.exists())     # success clears the count

    def test_old_mistakes_are_forgotten(self):
        for _ in range(4):
            self.login("login", "c@example.com", "wrong")
        LoginAttempt.objects.update(last_failed_at=timezone.now() - timedelta(minutes=16))
        self.login("login", "c@example.com", "wrong")
        self.login("login", "c@example.com", "Biryani#2026")
        self.assertTrue(self.logged_in())

    def test_staff_and_admin_logins_are_limited_too(self):
        User.objects.create_superuser("boss", "boss@example.com", "y")
        for page, email, password in (
            ("staff_login", "staff@example.com", "x"), ("admin:login", "boss@example.com", "y"),
        ):
            for _ in range(5):
                self.login(page, email, "wrong")
            self.assertContains(self.login(page, email, password), "Too many wrong passwords")
            self.assertFalse(self.logged_in(), page)

    def test_other_emails_are_not_locked(self):
        for _ in range(5):
            self.login("login", "someone@example.com", "wrong")
        self.login("login", "c@example.com", "Biryani#2026")
        self.assertTrue(self.logged_in())

    # ---------- 3. Settings ----------
    def test_secret_key_and_debug_come_from_env(self):
        source = open(settings.BASE_DIR / "dinesmart_project" / "settings.py").read()
        self.assertNotIn("django-insecure", source)
        self.assertIn("os.environ.get('SECRET_KEY'", source)
        self.assertIn("os.environ.get('DEBUG', '0') == '1'", source)

    # ---------- 4. Two staff at the same moment ----------
    def press(self, staff, order, status):
        self.client.force_login(staff)
        self.client.post(reverse("staff_update_order", args=[order.id, status]))
        order.refresh_from_db()
        return order.status

    def test_two_staff_accepting_send_one_email(self):
        order = self.order()
        self.press(self.staff, order, "preparing")
        self.press(self.staff2, order, "preparing")
        self.assertEqual(len(mail.outbox), 1)
        page = self.client.get(reverse("staff_dashboard"))
        self.assertContains(page, "Someone else may have changed it")

    def test_staff_follow_the_steps(self):
        order = self.order()
        self.assertEqual(self.press(self.staff, order, "delivered"), "pending")     # no skipping
        self.assertEqual(self.press(self.staff, order, "pending"), "pending")       # not a step
        for status in ("preparing", "ready", "delivered"):
            self.assertEqual(self.press(self.staff, order, status), status)
        self.assertEqual(self.press(self.staff, order, "cancelled"), "delivered")   # no going back

    def test_customer_cancel_after_staff_accept_does_nothing(self):
        order = self.order()
        self.press(self.staff, order, "preparing")
        self.client.force_login(self.customer)
        self.client.post(reverse("cancel_order", args=[order.id]))
        order.refresh_from_db()
        self.assertEqual(order.status, "preparing")

    def test_two_staff_confirming_a_booking_send_one_email(self):
        booking = Reservation.objects.create(
            customer=self.customer, table=self.table, date=timezone.localdate() + timedelta(days=2),
            slot_start=time(12), slot_end=time(14),
        )
        for staff in (self.staff, self.staff2):
            self.client.force_login(staff)
            self.client.post(reverse("staff_update_reservation", args=[booking.id, "confirmed"]))
        self.assertEqual(len(mail.outbox), 1)
        for staff, status in ((self.staff, "cancelled"), (self.staff2, "confirmed")):
            self.client.force_login(staff)
            self.client.post(reverse("staff_update_reservation", args=[booking.id, status]))
        booking.refresh_from_db()
        self.assertEqual((booking.status, booking.active_slot), ("cancelled", None))

    # ---------- 5. Booking checker on the online server ----------
    def started_booking(self, **changes):
        now = timezone.localtime()
        if now.time() > time(22, 50):
            self.skipTest("Too close to midnight for a same-day booking")
        data = {
            "customer": self.customer, "table": self.table, "status": "confirmed",
            "date": now.date(), "slot_start": (now - timedelta(minutes=1)).time(),
            "slot_end": (now + timedelta(hours=1)).time(),
        }
        return Reservation.objects.create(**{**data, **changes})

    def check(self):
        from django.core.management import call_command
        out = StringIO()
        call_command("check_reservations", stdout=out, stderr=StringIO(), verbosity=0)
        return out.getvalue()

    def test_ended_booking_gets_no_email_and_is_cancelled(self):
        if timezone.localtime().time() < time(0, 10):
            self.skipTest("Too close to midnight for a same-day booking")
        now = timezone.localtime()
        booking = self.started_booking(
            slot_start=(now - timedelta(minutes=5)).time(), slot_end=(now - timedelta(minutes=1)).time(),
        )
        self.assertIn("1 old booking", self.check())
        self.assertEqual(mail.outbox, [])
        booking.refresh_from_db()
        self.assertEqual((booking.status, booking.active_slot), ("cancelled", None))

    def test_old_days_are_cancelled_quietly_but_answered_ones_stay(self):
        old = self.started_booking(date=timezone.localdate() - timedelta(days=3))
        came = self.started_booking(
            date=timezone.localdate() - timedelta(days=2), status="completed", attendance_response="yes",
        )
        self.check()
        old.refresh_from_db()
        came.refresh_from_db()
        self.assertEqual((old.status, came.status), ("cancelled", "completed"))
        self.assertEqual(mail.outbox, [])

    def test_waiting_for_an_answer_is_not_cancelled_early(self):
        if timezone.localtime().time() < time(0, 10):
            self.skipTest("Too close to midnight for a same-day booking")
        now = timezone.localtime()
        booking = self.started_booking(     # asked 2 minutes ago, slot just ended
            slot_start=(now - timedelta(minutes=9)).time(), slot_end=(now - timedelta(minutes=1)).time(),
            attendance_prompt_sent_at=timezone.now() - timedelta(minutes=2),
        )
        self.check()
        booking.refresh_from_db()
        self.assertEqual(booking.status, "confirmed")

    def booking_at(self, minutes_from_now, **changes):
        start = timezone.localtime() + timedelta(minutes=minutes_from_now)
        end = start + timedelta(hours=2)
        if end.date() != start.date():
            self.skipTest("Too close to midnight for a same-day booking")
        return self.started_booking(
            date=start.date(), slot_start=start.time(), slot_end=end.time(), **changes
        )

    @patch("django.utils.timezone.now", return_value=timezone.make_aware(
        datetime.combine(timezone.localdate(), time(15, 0))))
    def test_reminder_one_hour_before(self, _now):
        soon = self.booking_at(50)
        later = self.booking_at(90)
        pending = self.booking_at(40, status="pending")
        self.check()
        self.check()        # runs again a minute later: no second email
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Reminder", mail.outbox[0].subject)
        self.assertIn("Table #1", mail.outbox[0].body)
        for booking, sent in ((soon, True), (later, False), (pending, False)):
            booking.refresh_from_db()
            self.assertEqual(booking.reminder_sent_at is not None, sent)

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend",
        EMAIL_HOST="127.0.0.1", EMAIL_PORT=1,
    )
    @patch("django.utils.timezone.now", return_value=timezone.make_aware(
        datetime.combine(timezone.localdate(), time(15, 0))))
    def test_failed_reminder_is_tried_again(self, _now):
        booking = self.booking_at(30)
        self.check()
        booking.refresh_from_db()
        self.assertIsNone(booking.reminder_sent_at)

    def test_reminder_works_across_midnight(self):
        from unittest import mock
        late = timezone.make_aware(datetime.combine(timezone.localdate(), time(23, 30)))
        tomorrow = timezone.localdate() + timedelta(days=1)
        booking = self.started_booking(date=tomorrow, slot_start=time(0, 15), slot_end=time(2))
        with mock.patch("django.utils.timezone.now", return_value=late):
            self.check()
        booking.refresh_from_db()
        self.assertIsNotNone(booking.reminder_sent_at)

    def test_background_checker_is_quiet_when_nothing_happens(self):
        self.assertEqual(self.check(), "")

    @override_settings(ARRIVAL_REPLY_MINUTES=15)
    def test_answer_time_comes_from_settings(self):
        booking = self.started_booking(attendance_prompt_sent_at=timezone.now() - timedelta(minutes=12))
        yes = signing.dumps({"reservation_id": booking.id, "action": "yes"}, salt="dinesmart-reservation-attendance")
        self.assertContains(self.client.get(reverse("reservation_attendance", args=[yes])), "arrival has been confirmed")

    @override_settings(CRON_SECRET="s3cret-link-text")
    def test_secret_link_runs_the_checker(self):
        if timezone.localtime().time() < time(0, 2):
            self.skipTest("Too close to midnight for a same-day booking")
        booking = self.started_booking()
        url = reverse("run_booking_checker", args=["s3cret-link-text"])
        for _ in range(2):      # twice, like two cron calls close together
            self.assertContains(self.client.get(url), "OK")
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Are you at the restaurant", mail.outbox[0].subject)
        booking.refresh_from_db()
        self.assertIsNotNone(booking.attendance_prompt_sent_at)

    @override_settings(CRON_SECRET="s3cret-link-text")
    def test_wrong_or_missing_secret_is_refused(self):
        self.assertEqual(self.client.get(reverse("run_booking_checker", args=["guess"])).status_code, 404)
        with self.settings(CRON_SECRET=""):
            self.assertEqual(self.client.get(reverse("run_booking_checker", args=["x"])).status_code, 404)

    @override_settings(CRON_SECRET="s3cret-link-text")
    def test_no_shows_are_cancelled_once(self):
        booking = self.started_booking(attendance_prompt_sent_at=timezone.now() - timedelta(minutes=11))
        url = reverse("run_booking_checker", args=["s3cret-link-text"])
        self.client.get(url)
        self.client.get(url)
        booking.refresh_from_db()
        self.assertEqual((booking.status, booking.active_slot), ("cancelled", None))
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend",
        EMAIL_HOST="127.0.0.1", EMAIL_PORT=1, CRON_SECRET="s3cret-link-text",
    )
    def test_failed_email_is_tried_again_and_not_cancelled(self):
        if timezone.localtime().time() < time(0, 2):
            self.skipTest("Too close to midnight for a same-day booking")
        booking = self.started_booking()
        self.client.get(reverse("run_booking_checker", args=["s3cret-link-text"]))
        booking.refresh_from_db()
        self.assertIsNone(booking.attendance_prompt_sent_at)
        self.assertEqual(booking.status, "confirmed")

    def test_attendance_link_answers_once(self):
        booking = self.started_booking(attendance_prompt_sent_at=timezone.now())
        yes = signing.dumps({"reservation_id": booking.id, "action": "yes"}, salt="dinesmart-reservation-attendance")
        no = signing.dumps({"reservation_id": booking.id, "action": "no"}, salt="dinesmart-reservation-attendance")
        self.assertContains(self.client.get(reverse("reservation_attendance", args=[yes])), "arrival has been confirmed")
        self.assertContains(self.client.get(reverse("reservation_attendance", args=[no])), "already completed")
        booking.refresh_from_db()
        self.assertEqual(booking.status, "completed")

    # ---------- 6. Admin adds staff ----------
    # Already covered by RoleTests.test_admin_can_make_a_staff_account_with_email


@plain_static
class LoginPageTests(TestCase):
    def test_admin_login_page_looks_like_staff_login(self):
        page = self.client.get(reverse("admin:login"))
        self.assertTemplateUsed(page, "base.html")
        self.assertContains(page, "Admin Login")
        self.assertContains(page, 'data-toggle-password="adminPassword"')
        self.assertContains(page, reverse("staff_login"))

    def test_staff_login_page_has_show_password(self):
        page = self.client.get(reverse("staff_login"))
        self.assertContains(page, "<title>DineSmart — Staff Login</title>")
        self.assertContains(page, 'data-toggle-password="staffPassword"')

    def test_admin_login_still_works_and_returns_to_next(self):
        User.objects.create_superuser("boss", "boss@example.com", "y")
        url = reverse("admin:login") + "?next=" + reverse("admin:core_order_changelist")
        response = self.client.post(url, {
            "username": "boss@example.com", "password": "y",
            "next": reverse("admin:core_order_changelist"),
        })
        self.assertRedirects(response, reverse("admin:core_order_changelist"))

    def test_wrong_password_shows_the_error(self):
        page = self.client.post(reverse("admin:login"), {"username": "x@example.com", "password": "no"})
        self.assertContains(page, "Wrong email or password")
        self.assertContains(page, 'value="x@example.com"')


@plain_static
class AdminListTests(TestCase):
    def setUp(self):
        self.client.force_login(User.objects.create_superuser("boss", "boss@example.com", "y"))

    def test_every_admin_list_has_twenty_per_page(self):
        from django.contrib import admin
        for model, model_admin in admin.site._registry.items():
            self.assertEqual(model_admin.list_per_page, 20, model.__name__)

    def test_users_list_pages(self):
        User.objects.bulk_create(User(username=f"user{n:02}") for n in range(30))
        url = reverse("admin:auth_user_changelist")
        self.assertEqual(len(self.client.get(url).context["cl"].result_list), 20)
        self.assertEqual(len(self.client.get(url, {"p": 2}).context["cl"].result_list), 11)

    def test_lists_load_the_filter_script(self):
        page = self.client.get(reverse("admin:core_order_changelist"))
        self.assertContains(page, "js/admin.js")
        self.assertContains(page, 'id="changelist-filter"')


@plain_static
class ChatbotTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.url = reverse("chatbot_ask")
        food = Category.objects.create(name="Main", slug="main")
        MenuItem.objects.create(category=food, name="Beef Bhuna", price=350)

    def ask(self, message, **extra):
        return self.client.post(self.url, json.dumps({"message": message}),
                                content_type="application/json", **extra)

    def fake_groq(self, reply="Beef Bhuna is Tk 350."):
        fake = patch("core.chatbot.Groq").start()
        self.addCleanup(patch.stopall)
        fake.return_value.chat.completions.create.return_value.choices = [
            type("Choice", (), {"message": type("Msg", (), {"content": reply})()})()
        ]
        return fake.return_value.chat.completions.create

    @override_settings(GROQ_API_KEY="test-key")
    def test_answer_uses_live_menu(self):
        create = self.fake_groq()
        response = self.ask("Beef bhuna koto taka?")
        self.assertEqual(response.json()["reply"], "Beef Bhuna is Tk 350.")
        sent = str(create.call_args.kwargs["messages"])
        self.assertIn("Beef Bhuna (Main): Tk 350", sent)
        self.assertIn("not logged in", sent)

    @override_settings(GROQ_API_KEY="test-key")
    def test_customer_sees_only_own_order(self):
        create = self.fake_groq()
        me = User.objects.create_user("me", "me@example.com", "x")
        other = User.objects.create_user("other", "other@example.com", "x")
        mine = Order.objects.create(customer=me)
        theirs = Order.objects.create(customer=other)
        self.client.force_login(me)
        self.ask("Where is my order?")
        sent = str(create.call_args.kwargs["messages"])
        self.assertIn(f"#DS-{mine.id}", sent)
        self.assertNotIn(f"#DS-{theirs.id}", sent)

    def test_empty_and_too_long_questions(self):
        self.assertIn("type a question", self.ask("  ").json()["reply"])
        self.assertIn("under 500", self.ask("a" * 501).json()["reply"])

    def test_get_is_refused(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)

    @override_settings(GROQ_API_KEY="")
    def test_missing_key_message(self):
        self.assertIn("isn't configured", self.ask("hi").json()["reply"])

    @override_settings(GROQ_API_KEY="test-key")
    def test_error_details_are_hidden(self):
        create = self.fake_groq()
        create.side_effect = RuntimeError("secret server detail")
        with self.assertLogs("core.views", level="ERROR"):
            reply = self.ask("hi").json()["reply"]
        self.assertNotIn("secret server detail", reply)
        self.assertIn("not available right now", reply)

    @override_settings(GROQ_API_KEY="", CHATBOT_MAX_MESSAGES=3)
    def test_too_many_questions_are_blocked(self):
        for _ in range(3):
            self.assertEqual(self.ask("hi").status_code, 200)
        blocked = self.ask("hi")
        self.assertEqual(blocked.status_code, 429)
        self.assertIn("too fast", blocked.json()["reply"])
        other_person = self.ask("hi", REMOTE_ADDR="10.0.0.9")
        self.assertEqual(other_person.status_code, 200)


@plain_static
class OfflineFilesTests(TestCase):
    def test_online_link_until_a_copy_is_saved(self):
        from .templatetags.dinesmart_extras import local_or_online
        with override_settings(ONLINE_FILES={"img/dinesmart-logo-icon.png": "https://x/logo.png",
                                             "vendor/missing.css": "https://x/missing.css"}):
            self.assertEqual(local_or_online("img/dinesmart-logo-icon.png"), "/static/img/dinesmart-logo-icon.png")
            self.assertEqual(local_or_online("vendor/missing.css"), "https://x/missing.css")

    def test_pages_load_bootstrap(self):
        page = self.client.get(reverse("home"))
        self.assertContains(page, "bootstrap.min.css")
        self.assertContains(page, "bootstrap.bundle.min.js")

    def test_download_command_saves_files(self):
        import tempfile
        from pathlib import Path
        from django.core.management import call_command
        with tempfile.TemporaryDirectory() as folder:
            fake = patch("urllib.request.urlopen").start()
            self.addCleanup(patch.stopall)
            fake.return_value.__enter__.return_value.read.return_value = (
                b"body{}\n/*# sourceMappingURL=a.css.map */"
            )
            with override_settings(STATICFILES_DIRS=[Path(folder)],
                                   ONLINE_FILES={"vendor/a.css": "https://x/a.css"}):
                call_command("download_offline_files", stdout=StringIO(), stderr=StringIO())
                self.assertEqual((Path(folder) / "vendor/a.css").read_bytes(), b"body{}\n")
                out = StringIO()
                call_command("download_offline_files", stdout=out, stderr=StringIO())
                self.assertIn("Already saved", out.getvalue())


class OnlineSettingsTests(TestCase):
    def test_https_site_is_trusted_for_forms(self):
        import importlib
        import os
        from dinesmart_project import settings as project_settings
        env = {"ALLOWED_HOSTS": "kanta.pythonanywhere.com", "SITE_URL": "https://kanta.pythonanywhere.com"}
        with patch.dict(os.environ, env):
            online = importlib.reload(project_settings)
            self.assertIn("kanta.pythonanywhere.com", online.ALLOWED_HOSTS)
            self.assertEqual(online.CSRF_TRUSTED_ORIGINS, ["https://kanta.pythonanywhere.com"])
        importlib.reload(project_settings)


class CollectStaticTests(TestCase):
    def test_collectstatic_works_with_the_online_storage(self):
        import tempfile
        from django.core.management import call_command
        with tempfile.TemporaryDirectory() as folder:
            with override_settings(STATIC_ROOT=folder,
                                   STATICFILES_STORAGE="whitenoise.storage.CompressedManifestStaticFilesStorage"):
                call_command("collectstatic", "--noinput", stdout=StringIO(), stderr=StringIO())


@plain_static
class StockTests(TestCase):
    def setUp(self):
        food = Category.objects.create(name="Main", slug="main")
        self.kacchi = MenuItem.objects.create(category=food, name="Kacchi Biryani", price=350, stock=3)
        self.borhani = MenuItem.objects.create(category=food, name="Borhani", price=60, stock=None)    # unlimited
        self.customer = User.objects.create_user("c@example.com", "c@example.com", "x")
        CustomerProfile.objects.create(user=self.customer, phone="01712345678")
        self.staff = User.objects.create_user("staff", password="x", is_staff=True)
        self.client.force_login(self.customer)

    def add(self, dish, quiet=False):
        headers = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"} if quiet else {}
        return self.client.post(reverse("add_to_cart", args=[dish.id]), **headers)

    def cart(self):
        return self.client.session.get("cart", {})

    def order(self):
        self.client.force_login(self.customer)
        return self.client.post(reverse("checkout"), {"payment_method": "cod", "delivery_address": "Dhaka"})

    def test_cart_stops_at_the_stock(self):
        for _ in range(3):
            self.add(self.kacchi)
        response = self.add(self.kacchi, quiet=True)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"], "Sorry, only 3 Kacchi Biryani left.")
        self.assertEqual(self.cart(), {str(self.kacchi.id): 3})
        page = self.client.get(reverse("cart"))
        self.assertContains(page, "Only 3 left")
        self.assertContains(page, 'disabled title="No more left"')

    @override_settings(CART_MAX_PER_ITEM=2)
    def test_unlimited_dish_has_the_general_limit(self):
        self.add(self.borhani)
        self.add(self.borhani)
        self.assertEqual(self.add(self.borhani, quiet=True).json()["error"], "You can order up to 2 Borhani at a time.")
        self.assertEqual(self.cart(), {str(self.borhani.id): 2})

    def test_sold_out_or_unknown_dish_cannot_be_added(self):
        MenuItem.objects.filter(id=self.kacchi.id).update(stock=0, is_available=False)
        self.assertEqual(self.add(self.kacchi, quiet=True).status_code, 409)
        self.client.post(reverse("add_to_cart", args=[999]))
        self.assertEqual(self.cart(), {})

    def test_order_takes_from_the_stock_and_cancel_gives_it_back(self):
        for _ in range(3):
            self.add(self.kacchi)
        self.add(self.borhani)
        self.order()
        self.kacchi.refresh_from_db()
        self.assertEqual((self.kacchi.stock, self.kacchi.is_available), (0, False))
        self.borhani.refresh_from_db()
        self.assertIsNone(self.borhani.stock)

        order = Order.objects.get()
        self.client.post(reverse("cancel_order", args=[order.id]))
        self.kacchi.refresh_from_db()
        self.assertEqual((self.kacchi.stock, self.kacchi.is_available), (3, True))

    def test_staff_cancel_gives_the_stock_back_once(self):
        self.add(self.kacchi)
        self.order()
        order = Order.objects.get()
        self.client.force_login(self.staff)
        for _ in range(2):
            self.client.post(reverse("staff_update_order", args=[order.id, "cancelled"]))
        self.kacchi.refresh_from_db()
        self.assertEqual(self.kacchi.stock, 3)

    def test_someone_bought_it_first(self):
        for _ in range(3):
            self.add(self.kacchi)
        MenuItem.objects.filter(id=self.kacchi.id).update(stock=1)    # another customer ordered 2
        response = self.order()
        self.assertRedirects(response, reverse("cart"))
        self.assertFalse(Order.objects.exists())
        self.assertEqual(self.cart(), {str(self.kacchi.id): 1})
        self.kacchi.refresh_from_db()
        self.assertEqual(self.kacchi.stock, 1)

    def stock(self, dish, **data):
        self.client.force_login(self.staff)
        self.client.post(reverse("staff_update_stock", args=[dish.id]), data)
        dish.refresh_from_db()
        return dish.stock, dish.is_available

    def test_staff_change_the_stock(self):
        self.assertEqual(self.stock(self.kacchi, stock="10"), (10, True))
        self.assertEqual(self.stock(self.kacchi, change="-1"), (9, True))
        self.assertEqual(self.stock(self.kacchi, change="+5"), (14, True))
        self.assertEqual(self.stock(self.kacchi, stock="0"), (0, False))
        self.assertEqual(self.stock(self.kacchi, stock="2"), (2, True))
        self.assertEqual(self.stock(self.kacchi, stock=""), (None, True))
        self.assertEqual(self.stock(self.borhani, change="-1"), (None, True))    # unlimited stays
        for wrong in ("-3", "abc", "1.5", "²", "9999999"):
            self.assertEqual(self.stock(self.kacchi, stock=wrong), (None, True), wrong)

    def test_customers_cannot_change_the_stock(self):
        self.client.force_login(self.customer)
        self.client.post(reverse("staff_update_stock", args=[self.kacchi.id]), {"stock": "99"})
        self.kacchi.refresh_from_db()
        self.assertEqual(self.kacchi.stock, 3)

    def test_sold_out_by_stock_needs_a_number_first(self):
        self.stock(self.kacchi, stock="0")
        self.client.post(reverse("staff_menu_availability", args=[self.kacchi.id]), {"available": "1"})
        self.kacchi.refresh_from_db()
        self.assertFalse(self.kacchi.is_available)

    def test_new_dish_starts_with_50(self):
        dish = MenuItem.objects.create(category=self.kacchi.category, name="Firni", price=80)
        self.assertEqual((dish.stock, dish.cart_limit), (50, 50))
        self.assertContains(self.client.get(reverse("menu")), "Only 50 left")

    def test_menu_shows_what_is_left(self):
        page = self.client.get(reverse("menu"))
        self.assertContains(page, "Only 3 left")
        self.assertContains(page, '<span class="stock-left" hidden></span>', count=1)    # Borhani
        self.assertEqual(
            self.client.get(reverse("menu_stock")).json()[str(self.kacchi.id)],
            {"stock": 3, "available": True},
        )


@plain_static
class PackageTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user("staff", password="x", is_staff=True)
        self.customer = User.objects.create_user("c", password="x")
        self.standard = EventPackage.objects.get(name="Standard")    # from migration 0020

    def save(self, user, package=None, **data):
        self.client.force_login(user)
        url = reverse("staff_save_package", args=[package.id]) if package else reverse("staff_add_package")
        return self.client.post(url, data)

    def test_staff_change_the_price_and_dishes(self):
        self.save(self.staff, self.standard, name="Standard", price_per_person="700",
                  includes="Kacchi Biryani, Firni", is_active="on")
        self.standard.refresh_from_db()
        self.assertEqual((self.standard.price_per_person, self.standard.includes), (700, "Kacchi Biryani, Firni"))
        self.assertFalse(self.standard.is_popular)    # box not ticked

    def test_staff_add_a_package_and_only_one_is_popular(self):
        self.save(self.staff, name="Family", price_per_person="550", includes="Morog Polao, Borhani",
                  is_popular="on", is_active="on")
        family = EventPackage.objects.get(name="Family")
        self.assertTrue(family.is_popular)
        self.assertEqual(list(EventPackage.objects.filter(is_popular=True)), [family])
        page = self.client.get(reverse("plan_event"))
        self.assertContains(page, "Family (Most popular) — Tk 550 / person")

    def test_hidden_package_is_not_offered(self):
        self.save(self.staff, self.standard, name="Standard", price_per_person="650", includes="Kacchi")
        page = self.client.get(reverse("plan_event"))
        self.assertNotContains(page, "Tk 650 / person")
        self.assertContains(page, "Basic — Tk 450 / person")

    def test_wrong_values_change_nothing(self):
        for data in ({"name": "", "price_per_person": "500", "includes": "x"},
                     {"name": "A", "price_per_person": "0", "includes": "x"},
                     {"name": "A", "price_per_person": "abc", "includes": "x"},
                     {"name": "A", "price_per_person": "500", "includes": ""}):
            self.save(self.staff, self.standard, **data)
        self.standard.refresh_from_db()
        self.assertEqual(self.standard.price_per_person, 650)

    def test_customers_cannot_change_packages(self):
        self.save(self.customer, self.standard, name="Cheap", price_per_person="1", includes="x")
        self.standard.refresh_from_db()
        self.assertEqual(self.standard.name, "Standard")

    def test_dashboard_shows_the_packages(self):
        self.client.force_login(self.staff)
        page = self.client.get(reverse("staff_dashboard"))
        self.assertContains(page, "Event packages")
        self.assertContains(page, 'value="Kacchi Biryani, Chicken Kebab, Borhani, Firni"')


@plain_static
class UserAdminTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("boss", "boss@example.com", "x")
        self.client.force_login(self.admin)

    def test_user_page_shows_only_what_we_use(self):
        page = self.client.get(reverse("admin:auth_user_change", args=[self.admin.id]))
        for shown in ("Personal info", "Can log in to the staff dashboard", "Can do everything"):
            self.assertContains(page, shown)
        for hidden in ("User permissions", "Important dates", "Last name", 'name="groups"'):
            self.assertNotContains(page, hidden)

    def test_admin_tick_also_gives_staff(self):
        user = User.objects.create_user("kanta", "kanta@example.com", "x")
        url = reverse("admin:auth_user_change", args=[user.id])
        data = {"username": "kanta", "first_name": "Kanta", "email": "kanta@example.com",
                "is_active": "on", "is_superuser": "on"}
        self.assertEqual(self.client.post(url, data).status_code, 302)
        user.refresh_from_db()
        self.assertTrue(user.is_staff and user.is_superuser)


@plain_static
class HomeRatingAndEmailTests(TestCase):
    def test_home_cards_show_the_rating_and_sales_order_stays_right(self):
        food = Category.objects.create(name="Main", slug="main")
        kacchi = MenuItem.objects.create(category=food, name="Kacchi Biryani", price=350)
        polao = MenuItem.objects.create(category=food, name="Morog Polao", price=280)
        buyer = User.objects.create_user("b", password="x")
        order = Order.objects.create(customer=buyer, status="delivered")
        OrderItem.objects.create(order=order, menu_item=polao, quantity=3, unit_price=280)
        OrderItem.objects.create(order=order, menu_item=kacchi, quantity=2, unit_price=350)
        # Three reviews on kacchi must not make it look like 6 sold
        for n, stars in enumerate((5, 4, 3)):
            Review.objects.create(customer=User.objects.create_user(f"r{n}", password="x"),
                                  menu_item=kacchi, rating=stars, comment="ok")
        page = self.client.get(reverse("home"))
        self.assertEqual([d.name for d in page.context["featured"]], ["Morog Polao", "Kacchi Biryani"])
        self.assertContains(page, "★ 4.0")
        self.assertContains(page, "(3 reviews)")
        self.assertContains(page, "No reviews yet")

    def test_send_emails_switch(self):
        import importlib
        import os
        from dinesmart_project import settings as project_settings
        gmail = {"EMAIL_HOST_USER": "a@gmail.com", "EMAIL_HOST_PASSWORD": "x"}
        try:
            with patch.dict(os.environ, {**gmail, "SEND_EMAILS": "1"}):
                self.assertIn("smtp", importlib.reload(project_settings).EMAIL_BACKEND)
            with patch.dict(os.environ, {**gmail, "SEND_EMAILS": "0"}):
                self.assertIn("console", importlib.reload(project_settings).EMAIL_BACKEND)
        finally:
            importlib.reload(project_settings)


@plain_static
class CartNeedsLoginTests(TestCase):
    def setUp(self):
        food = Category.objects.create(name="Main", slug="main")
        self.kacchi = MenuItem.objects.create(category=food, name="Kacchi Biryani", price=350)
        self.user = User.objects.create_user("k@example.com", "k@example.com", "Secret-pass-123")
        self.add_url = reverse("add_to_cart", args=[self.kacchi.id])

    def login(self, next_url):
        return self.client.post(reverse("login"), {
            "email": "k@example.com", "password": "Secret-pass-123", "next": next_url,
        })

    def test_guest_is_sent_to_login_and_the_dish_is_added_after_it(self):
        response = self.client.post(self.add_url, {"next": "/menu/?page=2"})
        login_page = reverse("login") + "?next=%2Fmenu%2F%3Fpage%3D2"
        self.assertRedirects(response, login_page)
        self.assertEqual(self.client.session.get("cart", {}), {})

        self.assertContains(self.client.get(login_page), 'value="/menu/?page=2"')
        self.assertRedirects(self.login("/menu/?page=2"), "/menu/?page=2")
        self.assertEqual(self.client.session["cart"], {str(self.kacchi.id): 1})
        self.assertNotIn("pending_dish", self.client.session)

    def test_guest_with_javascript_gets_the_login_link(self):
        response = self.client.post(self.add_url, {"next": "/"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["login_url"], reverse("login") + "?next=%2F")

    def test_dish_sold_out_before_the_login_is_not_added(self):
        self.client.post(self.add_url)
        MenuItem.objects.filter(id=self.kacchi.id).update(is_available=False)
        self.login("/")
        self.assertEqual(self.client.session.get("cart", {}), {})

    def test_new_customer_gets_the_dish_after_registering(self):
        self.client.post(self.add_url, {"next": "/menu/"})
        response = self.client.post(reverse("register"), {
            "full_name": "Kanta", "email": "new@example.com", "phone": "01712345678",
            "password": "Secret-pass-123", "password2": "Secret-pass-123", "next": "/menu/",
        })
        self.assertRedirects(response, "/menu/")
        self.assertEqual(self.client.session["cart"], {str(self.kacchi.id): 1})

    def test_table_booking_login_comes_back_to_the_booking_page(self):
        response = self.client.post(reverse("book_reservation"), {"table_id": 1})
        self.assertRedirects(response, reverse("login") + "?next=%2Freservation%2F")


@plain_static
class DrinkStockTests(TestCase):
    def setUp(self):
        self.food = Category.objects.create(name="Biryani", slug="biryani")
        self.drinks = Category.objects.create(name="Coffee", slug="coffee", is_drink=True)

    def test_new_drink_has_no_stock_count_but_food_does(self):
        coffee = MenuItem.objects.create(category=self.drinks, name="Cold Coffee", price=120)
        self.assertIsNone(coffee.stock)
        self.assertNotContains(self.client.get(reverse("menu")), "Only 50 left")

        kacchi = MenuItem.objects.create(category=self.food, name="Kacchi", price=350)
        self.assertEqual(kacchi.stock, settings.DEFAULT_STOCK)
        self.assertContains(self.client.get(reverse("menu")), "Only 50 left", count=1)

    def test_admin_can_still_count_a_drink(self):
        coffee = MenuItem.objects.create(category=self.drinks, name="Cold Coffee", price=120, stock=20)
        self.assertEqual(coffee.stock, 20)
        coffee.stock = 50       # an edit keeps any number, 50 too
        coffee.save()
        coffee.refresh_from_db()
        self.assertEqual(coffee.stock, 50)

    def test_ticking_drinks_stops_counting_its_dishes(self):
        juice = Category.objects.create(name="Fresh", slug="fresh")
        plain = MenuItem.objects.create(category=juice, name="Orange", price=80)
        counted = MenuItem.objects.create(category=juice, name="Mango", price=90, stock=12)
        juice.is_drink = True
        juice.save()
        plain.refresh_from_db()
        counted.refresh_from_db()
        self.assertIsNone(plain.stock)
        self.assertEqual(counted.stock, 12)

    def test_drink_names_are_found(self):
        import importlib
        migration = importlib.import_module("core.migrations.0023_category_is_drink")
        for name in ("Drinks", "Coffee", "Hot Tea", "fresh-juice", "Mojo", "Mocktails"):
            self.assertTrue(migration.looks_like_drinks(name), name)
        for name in ("Biryani", "Steak", "Kebab", "Dessert"):
            self.assertFalse(migration.looks_like_drinks(name), name)


@plain_static
class PartySizeTests(TestCase):
    def test_biggest_party_size_is_plain_8(self):
        page = self.client.get(reverse("reservation"))
        self.assertContains(page, ">8 people</option>")
        self.assertNotContains(page, "8+")


@plain_static
class TodaysSpecialTests(TestCase):
    def setUp(self):
        food = Category.objects.create(name="Main", slug="main")
        self.kacchi = MenuItem.objects.create(category=food, name="Kacchi Biryani", price=350)
        self.rezala = MenuItem.objects.create(category=food, name="Beef Rezala", price=300)

    def special_on_home(self):
        return self.client.get(reverse("home")).context["special"]

    def test_admin_pick_is_shown(self):
        self.rezala.is_todays_special = True
        self.rezala.save()
        page = self.client.get(reverse("home"))
        self.assertEqual(page.context["special"], self.rezala)
        self.assertContains(page, "Beef Rezala")

    def test_only_one_special_at_a_time(self):
        self.kacchi.is_todays_special = True
        self.kacchi.save()
        self.rezala.is_todays_special = True
        self.rezala.save()
        self.kacchi.refresh_from_db()
        self.assertFalse(self.kacchi.is_todays_special)
        self.assertEqual(list(MenuItem.objects.filter(is_todays_special=True)), [self.rezala])

    def test_sold_out_or_no_pick_shows_a_popular_dish(self):
        self.rezala.is_todays_special = True
        self.rezala.stock = 0
        self.rezala.save()
        self.assertEqual(self.special_on_home(), self.kacchi)

    def test_staff_form_sets_the_special(self):
        admin = User.objects.create_superuser("boss", "boss@example.com", "x")
        self.client.force_login(admin)
        self.client.post(reverse("admin_menu_edit", args=[self.rezala.id]), {
            "name": "Beef Rezala", "category": self.rezala.category_id, "price": "300",
            "is_available": "on", "is_todays_special": "on",
        })
        self.rezala.refresh_from_db()
        self.assertTrue(self.rezala.is_todays_special)


try:
    import reportlab  # noqa: F401
    HAS_REPORTLAB = True
except ImportError:
    HAS_REPORTLAB = False


@plain_static
class InvoiceAndPaymentsTests(TestCase):
    def setUp(self):
        food = Category.objects.create(name="Main", slug="main")
        self.dish = MenuItem.objects.create(category=food, name="Morog Polao", price=280)
        self.customer = User.objects.create_user("c@example.com", "c@example.com", "x", first_name="Sabbir")
        self.order = Order.objects.create(customer=self.customer, payment_method="sslcommerz",
                                          is_paid=True, payment_status="paid", status="confirmed",
                                          transaction_id="DS2-abc")
        OrderItem.objects.create(order=self.order, menu_item=self.dish, quantity=2, unit_price=280)
        self.url = reverse("order_invoice", args=[self.order.id])

    def test_payment_state(self):
        cod = Order.objects.create(customer=self.customer, payment_method="cod")
        self.assertEqual(self.order.payment_state, "paid")
        self.assertEqual(cod.payment_state, "due")
        cod.status = "delivered"
        self.assertEqual(cod.payment_state, "paid")
        cod.status = "cancelled"
        self.assertEqual(cod.payment_state, "cancelled")
        self.assertRegex(self.order.receipt_no, r"^DS-\d{6}-\d{4}$")

    def test_only_the_customer_or_staff_can_open_it(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)          # not logged in
        other = User.objects.create_user("o@example.com", "o@example.com", "x")
        self.client.force_login(other)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_invoice_page_has_back_and_download(self):
        self.client.force_login(self.customer)
        page = self.client.get(self.url, HTTP_REFERER="http://testserver/profile/")
        self.assertContains(page, self.order.receipt_no)
        self.assertContains(page, reverse("order_invoice_pdf", args=[self.order.id]))
        self.assertContains(page, 'href="http://testserver/profile/"')

    @unittest.skipUnless(HAS_REPORTLAB, "reportlab is not installed")
    def test_download_gives_the_pdf_file(self):
        self.client.force_login(self.customer)
        response = self.client.get(reverse("order_invoice_pdf", args=[self.order.id]))
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response.content.startswith(b"%PDF"))
        self.assertIn(f'attachment; filename="invoice-{self.order.receipt_no}.pdf"', response["Content-Disposition"])

    def test_staff_can_open_any_invoice_and_see_payments(self):
        staff = User.objects.create_user("s@example.com", "s@example.com", "x", is_staff=True)
        self.client.force_login(staff)
        page = self.client.get(self.url, HTTP_REFERER="http://testserver/staff/")
        self.assertContains(page, 'href="/staff/#payments"')
        dashboard = self.client.get(reverse("staff_dashboard"))
        self.assertContains(dashboard, '<section id="payments">')
        self.assertContains(dashboard, self.order.receipt_no)

    def test_profile_shows_only_view_invoice(self):
        self.client.force_login(self.customer)
        page = self.client.get(reverse("profile"))
        self.assertContains(page, self.url)
        self.assertNotContains(page, "Download invoice")

    def payments_url(self):
        return reverse("admin:core_payment_changelist")

    def test_staff_only_get_export_admin_gets_all_three(self):
        viewer = User.objects.create_user("v@example.com", "v@example.com", "x", is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(codename="view_payment"))
        self.client.force_login(viewer)
        actions = [a[0] for a in self.client.get(self.payments_url()).context["action_form"].fields["action"].choices]
        self.assertEqual(actions, ["", "export_csv"])
        self.client.force_login(User.objects.create_superuser("boss2", "b2@example.com", "x"))
        actions = [a[1] for a in self.client.get(self.payments_url()).context["action_form"].fields["action"].choices]
        self.assertEqual(actions, ["---------", "Delete", "Check SSLCommerz", "Export CSV"])

    def test_export_csv(self):
        self.client.force_login(User.objects.create_superuser("boss2", "b2@example.com", "x"))
        response = self.client.post(self.payments_url(), {"action": "export_csv", "_selected_action": [self.order.id]})
        text = response.content.decode("utf-8-sig")
        self.assertIn("Receipt No,Customer", text)
        self.assertIn(f"{self.order.receipt_no},Sabbir", text)
        self.assertIn("Online (SSLCommerz),Paid,DS2-abc", text)

    @override_settings(SSLCOMMERZ_STORE_ID="test", SSLCOMMERZ_STORE_PASSWORD="test")
    def test_check_sslcommerz_confirms_a_payment(self):
        waiting = Order.objects.create(customer=self.customer, payment_method="sslcommerz",
                                       payment_status="pending", transaction_id=f"DS{self.order.id + 1}-ab12")
        OrderItem.objects.create(order=waiting, menu_item=self.dish, quantity=1, unit_price=280)
        record = {"status": "VALID", "val_id": "v1", "tran_id": waiting.transaction_id,
                  "amount": "320.00", "currency_type": "BDT", "risk_level": "0"}
        self.client.force_login(User.objects.create_superuser("boss2", "b2@example.com", "x"))
        with patch("core.payments.find_payment", return_value=record), \
                patch("core.payments.validate", return_value=record):
            self.client.post(self.payments_url(), {"action": "check_sslcommerz", "_selected_action": [waiting.id]})
        waiting.refresh_from_db()
        self.assertTrue(waiting.is_paid)

    def test_admin_payments_list(self):
        for n in range(22):
            Order.objects.create(customer=self.customer, payment_method="cod")
        admin_user = User.objects.create_superuser("boss", "boss@example.com", "x")
        self.client.force_login(admin_user)
        page = self.client.get(reverse("admin:core_payment_changelist"))
        self.assertContains(page, "All <b>23</b>")
        self.assertContains(page, "Paid <b>1</b>")
        self.assertContains(page, "Due <b>22</b>")
        self.assertEqual(len(page.context["cl"].result_list), settings.ADMIN_ITEMS_PER_PAGE)
        paid = self.client.get(reverse("admin:core_payment_changelist") + "?payment=paid")
        self.assertEqual(len(paid.context["cl"].result_list), 1)
        self.assertContains(paid, self.order.receipt_no)
