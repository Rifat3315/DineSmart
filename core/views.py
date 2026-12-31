import logging
from io import StringIO
import uuid
from decimal import Decimal
from django.contrib import messages
from django.contrib.auth import login as auth_login, logout as auth_logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Avg, Count, OuterRef, ProtectedError, Q, Subquery, Sum
from django.db.models.functions import Coalesce
from django.http import Http404, HttpResponse, JsonResponse
from django.utils.crypto import constant_time_compare
from django.core import signing
from django.core.cache import cache
from django.core.paginator import Paginator
from django.core.mail import send_mail
from django.conf import settings
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.urls import reverse
from datetime import timedelta
from django.shortcuts import render, redirect, get_object_or_404
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.contrib.auth.models import User
from . import payments
from .accounts import LoginLocked, authenticate_by_email, clean_phone
from .forms import EventRequestForm
from .models import (
    Category, CustomerProfile, EventPackage, EventRequest, MenuItem, Order, OrderItem, Reservation,
    RestaurantTable, Review,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------
# Pages
# ---------------------------------------------------------------
def popular_dishes():
    """
    The dishes for "Popular Dishes" on the home page:
    1. dishes picked by an admin (is_featured) come first
    2. then the best sellers, without cancelled orders
    3. dishes nobody has ordered yet fill what is left
    """
    # Ratings as subqueries: joining reviews here would count each sale twice
    reviews = Review.objects.filter(menu_item=OuterRef('pk')).values('menu_item')
    return (
        MenuItem.objects.filter(is_available=True)
        .select_related('category')
        .annotate(sold=Coalesce(
            Sum('orderitem__quantity', filter=~Q(orderitem__order__status='cancelled')), 0
        ))
        .annotate(
            avg_rating=Subquery(reviews.annotate(a=Avg('rating')).values('a')),
            review_count=Coalesce(Subquery(reviews.annotate(c=Count('id')).values('c')), 0),
        )
        .order_by('-is_featured', '-sold', 'category__display_order', 'name')[:settings.POPULAR_DISHES_ON_HOME]
    )


def home(request):
    featured = popular_dishes()
    # The admin's pick; if none is picked (or it is sold out), the most popular dish
    special = (
        MenuItem.objects.filter(is_todays_special=True, is_available=True).first()
        or next(iter(featured), None)
    )
    recent_reviews = (
        Review.objects.select_related('customer', 'menu_item')
        .order_by('-created_at')[:settings.REVIEWS_ON_HOME]
    )
    return render(request, 'home.html', {
        'featured': featured, 'special': special, 'recent_reviews': recent_reviews,
    })


def reviews(request):
    """All customer reviews, newest first."""

    all_reviews = (
        Review.objects.select_related('customer', 'menu_item').order_by('-created_at', '-id')
    )
    return render(request, 'reviews.html', {
        'page': Paginator(all_reviews, settings.REVIEWS_PER_PAGE).get_page(request.GET.get('page')),
        'average': all_reviews.aggregate(value=Avg('rating'))['value'],
    })


@login_required
def profile(request):
    """My Profile: the customer's own details and all previous orders."""
    my_profile = CustomerProfile.objects.filter(user=request.user).first()
    form = {
        'full_name': request.user.first_name,
        'phone': my_profile.phone if my_profile else '',
        'address': my_profile.address if my_profile else '',
    }

    if request.method == 'POST':
        form = {key: request.POST.get(key, '').strip() for key in form}
        phone = clean_phone(form['phone'])

        if not form['full_name'] or len(form['full_name']) > 150:
            messages.error(request, "Please enter your name (up to 150 characters).")
        elif not phone:
            messages.error(request, "Please enter a valid phone number, e.g. 01712345678.")
        elif len(form['address']) > 255:
            messages.error(request, "The address can be up to 255 characters.")
        else:
            with transaction.atomic():
                request.user.first_name = form['full_name']
                request.user.save(update_fields=['first_name'])
                CustomerProfile.objects.update_or_create(
                    user=request.user,
                    defaults={'phone': phone, 'address': form['address']},
                )
            messages.success(request, "Your profile has been saved.")
            return redirect('profile')

    orders = (
        Order.objects.filter(customer=request.user)
        .prefetch_related('items__menu_item')
        .order_by('-created_at', '-id')
    )
    return render(request, 'profile.html', {
        'form': form,
        'events': request.user.event_requests.select_related('package'),
        'refund_hours': settings.EVENT_REFUND_HOURS,
        'page': Paginator(orders, settings.ORDERS_PER_PAGE).get_page(request.GET.get('page')),
    })


def menu(request):
    """The full menu, page by page, with category filter and search."""

    # Sold out dishes are shown too (greyed out), after the ones you can order
    items = (
        MenuItem.objects.select_related('category')
        .annotate(avg_rating=Avg('reviews__rating'), review_count=Count('reviews'))
        .order_by('-is_available', 'category__display_order', 'category__name', 'name', 'id')
    )

    search = request.GET.get('q', '').strip()
    category = request.GET.get('category', '')
    if search:
        items = items.filter(name__icontains=search)
    if category:
        items = items.filter(category__slug=category)

    page = Paginator(items, settings.MENU_ITEMS_PER_PAGE).get_page(request.GET.get('page'))
    return render(request, 'menu.html', {
        'categories': Category.objects.all(),
        'page': page,
        'page_numbers': page.paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1),
        'search': search,
        'category': category,
    })


def menu_stock(request):
    """Stock of every dish as JSON. Open menu pages ask for it every
    STOCK_REFRESH_SECONDS, so a change by the staff shows up without a reload."""
    return JsonResponse({
        str(item_id): {'stock': stock, 'available': available}
        for item_id, stock, available in MenuItem.objects.values_list('id', 'stock', 'is_available')
    })


def _slot_label(start, end):
    """('12:00', '14:00') -> '12:00 - 2:00 PM'"""
    def clock(text):
        hour, minute = text.split(':')
        return f"{int(hour) % 12 or 12}:{minute}", 'AM' if int(hour) < 12 else 'PM'

    (start_text, start_half), (end_text, end_half) = clock(start), clock(end)
    if start_half != end_half:
        start_text += f" {start_half}"
    return f"{start_text} - {end_text} {end_half}"


def reservation(request):
    tables = RestaurantTable.objects.all()
    my_reservations = []
    if request.user.is_authenticated:
        my_reservations = Reservation.objects.filter(customer=request.user).select_related('table')[:settings.RECENT_ITEMS]
    return render(request, 'reservation.html', {
        'tables': tables,
        'my_reservations': my_reservations,
        'today': timezone.localdate().isoformat(),
        'party_sizes': settings.PARTY_SIZES,
        'slots': [
            {'label': _slot_label(start, end), 'start': start}
            for start, end in settings.BOOKING_SLOTS
        ],
    })


def order_tracking(request):
    orders = []
    my_reviews = {}
    if request.user.is_authenticated:
        orders = (
            Order.objects.filter(customer=request.user)
            .prefetch_related('items__menu_item')
            .order_by('-created_at')[:settings.RECENT_ITEMS]
        )
        my_reviews = {
            r.menu_item_id: r.id
            for r in Review.objects.filter(customer=request.user)
        }
    return render(request, 'order_tracking.html', {
        'orders': orders,
        'reviewed_item_ids': set(my_reviews.keys()),
        'my_reviews': my_reviews,
    })


def submit_review(request):
    if request.method != 'POST':
        return redirect('order_tracking')

    if not request.user.is_authenticated:
        messages.info(request, "Please login first to leave a review.")
        return redirect('login')

    item_id = request.POST.get('menu_item_id')
    rating = request.POST.get('rating')
    comment = request.POST.get('comment', '').strip()

    try:
        rating = int(rating)
        assert 1 <= rating <= 5
    except (TypeError, ValueError, AssertionError):
        messages.error(request, "Please choose a rating between 1 and 5 stars.")
        return redirect('order_tracking')

    menu_item = MenuItem.objects.filter(id=item_id).first()
    if not menu_item:
        messages.error(request, "That menu item could not be found.")
        return redirect('order_tracking')

    # Only customers who got this dish delivered may review it
    bought = OrderItem.objects.filter(
        order__customer=request.user,
        order__status='delivered',
        menu_item=menu_item,
    ).exists()
    if not bought:
        messages.error(
            request,
            "You can review a dish only after it has been delivered to you."
        )
        return redirect('order_tracking')

    Review.objects.update_or_create(
        customer=request.user,
        menu_item=menu_item,
        defaults={'rating': rating, 'comment': comment},
    )
    messages.success(request, f"Thanks for reviewing {menu_item.name}!")
    return redirect('order_tracking')


def delete_review(request, review_id):
    if request.method != 'POST':
        return redirect('order_tracking')
    if not request.user.is_authenticated:
        return redirect('login')

    review = Review.objects.filter(id=review_id, customer=request.user).first()
    if review:
        item_name = review.menu_item.name
        review.delete()
        messages.success(request, f"Your review for {item_name} has been removed.")
    else:
        messages.error(request, "That review could not be found.")
    return redirect('order_tracking')


# ---------------------------------------------------------------
# Cart (stored in the session as {menu_item_id: quantity})
# ---------------------------------------------------------------
def cart_view(request):
    cart = request.session.get('cart', {})
    ids = [int(i) for i in cart.keys()]
    menu_items = MenuItem.objects.filter(id__in=ids)

    cart_items = []
    subtotal = Decimal('0')
    for mi in menu_items:
        qty = cart[str(mi.id)]
        line_total = mi.price * qty
        subtotal += line_total
        cart_items.append({
            'item': mi, 'qty': qty, 'line_total': line_total,
            'at_limit': qty >= mi.cart_limit,
            'too_many': mi.stock is not None and qty > mi.stock,
        })

    delivery_fee = Decimal(settings.DELIVERY_FEE) if cart_items else Decimal('0')
    total = subtotal + delivery_fee

    # Fill in the saved address (or the last order's), to save typing
    last_address = ''
    needs_phone = False
    if request.user.is_authenticated:
        my_profile = CustomerProfile.objects.filter(user=request.user).first()
        last_address = (my_profile.address if my_profile else '') or (
            Order.objects.filter(customer=request.user)
            .exclude(delivery_address='')
            .values_list('delivery_address', flat=True)
            .first() or ''
        )
        needs_phone = my_profile is None

    return render(request, 'cart.html', {
        'last_address': last_address,
        'needs_phone': needs_phone,
        'cart_items': cart_items,
        'subtotal': subtotal,
        'delivery_fee': delivery_fee,
        'total': total,
    })


def add_to_cart(request, item_id):
    next_url = request.POST.get('next', '')
    if not url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        next_url = reverse('cart')
    if request.method != 'POST':
        return redirect(next_url)

    # The home page and the menu add dishes with fetch() (see main.js), without a reload
    quiet = request.headers.get('X-Requested-With') == 'XMLHttpRequest'

    # Only logged-in customers have a cart. Remember the dish: it is added
    # right after the login (see _add_pending_dish), then back to this page.
    if not request.user.is_authenticated:
        request.session['pending_dish'] = item_id
        login_url = f"{reverse('login')}?{urlencode({'next': next_url})}"
        messages.info(request, "Please login to add dishes to your cart.")
        if quiet:
            return JsonResponse({'login_url': login_url}, status=401)
        return redirect(login_url)

    item = MenuItem.objects.filter(id=item_id).first()
    problem = _add_one_to_cart(request, item)
    cart_count = sum(request.session.get('cart', {}).values())
    if problem:
        if quiet:
            return JsonResponse({'error': problem, 'cart_count': cart_count}, status=409)
        messages.error(request, problem)
        return redirect(next_url)

    if quiet:
        return JsonResponse({'cart_count': cart_count})
    messages.success(request, "Added to cart.")
    return redirect(next_url)


def _add_one_to_cart(request, item):
    """Put one more of this dish in the session cart. Returns the problem
    as text if it can't be added, else None."""
    cart = request.session.get('cart', {})
    key = str(item.id) if item else ''

    # Not more than is in stock (or CART_MAX_PER_ITEM for unlimited dishes).
    # The cart doesn't hold the food for anyone: checkout() checks again.
    if not item or not item.is_available:
        return "Sorry, this dish is sold out."
    if cart.get(key, 0) >= item.cart_limit:
        if item.stock is not None:
            return f"Sorry, only {item.stock} {item.name} left."
        return f"You can order up to {item.cart_limit} {item.name} at a time."

    cart[key] = cart.get(key, 0) + 1
    request.session['cart'] = cart
    request.session.modified = True
    return None


def _add_pending_dish(request):
    """After a login: add the dish the customer pressed "+ Cart" on before."""
    item_id = request.session.pop('pending_dish', None)
    if item_id is None:
        return
    item = MenuItem.objects.filter(id=item_id).first()
    problem = _add_one_to_cart(request, item)
    if problem:
        messages.error(request, problem)
    else:
        messages.success(request, f"{item.name} added to your cart.")


def decrease_cart_item(request, item_id):
    if request.method == 'POST':
        cart = request.session.get('cart', {})
        key = str(item_id)
        if key in cart:
            cart[key] -= 1
            if cart[key] <= 0:
                cart.pop(key)
        request.session['cart'] = cart
        request.session.modified = True
    return redirect('cart')


def remove_from_cart(request, item_id):
    if request.method == 'POST':
        cart = request.session.get('cart', {})
        cart.pop(str(item_id), None)
        request.session['cart'] = cart
        request.session.modified = True
    return redirect('cart')


def checkout(request):
    if request.method != 'POST':
        return redirect('cart')

    if not request.user.is_authenticated:
        messages.info(
            request,
            "Please login first to place your order."
        )
        return redirect('login')

    cart = request.session.get('cart', {})

    if not cart:
        messages.error(
            request,
            "Your cart is empty."
        )
        return redirect('cart')

    payment_method = request.POST.get(
        'payment_method',
        'cod'
    )

    if payment_method not in Order.CHECKOUT_METHODS:
        messages.error(request, "Please choose a payment method.")
        return redirect('cart')

    delivery_address = request.POST.get('delivery_address', '').strip()

    if not delivery_address or len(delivery_address) > 255:
        messages.error(
            request,
            "Please enter your delivery address (up to 255 characters)."
        )
        return redirect('cart')

    # Accounts made before phone numbers were saved don't have one yet
    phone = None
    if not CustomerProfile.objects.filter(user=request.user).exists():
        phone = clean_phone(request.POST.get('phone', ''))
        if not phone:
            messages.error(request, "Please enter a valid phone number, e.g. 01712345678.")
            return redirect('cart')

    # 1. A dish may have been sold out or deleted after it was put in the cart
    ids = [int(i) for i in cart.keys()]
    available = {
        str(i) for i in
        MenuItem.objects.filter(id__in=ids, is_available=True).values_list('id', flat=True)
    }
    if len(available) < len(cart):
        request.session['cart'] = {key: qty for key, qty in cart.items() if key in available}
        messages.error(
            request,
            "Sorry, a dish in your cart is sold out, so we removed it. "
            "Please check your cart and order again."
        )
        return redirect('cart')

    # 2. Create the order and its items and take them from the stock (all saved, or nothing)
    try:
        with transaction.atomic():
            # Lock the dishes (in id order, so two orders never wait on each
            # other) and check the stock again: someone may have just bought it
            dishes = list(MenuItem.objects.select_for_update().filter(id__in=ids).order_by('id'))
            short = [mi for mi in dishes if mi.stock is not None and cart[str(mi.id)] > mi.stock]
            if short:
                raise NotEnoughStock(short)

            if phone:
                CustomerProfile.objects.create(user=request.user, phone=phone)

            CustomerProfile.objects.filter(
                user=request.user, address=''
            ).update(address=delivery_address)

            order = Order.objects.create(
                customer=request.user,
                payment_method=payment_method,
                delivery_address=delivery_address,
            )

            for mi in dishes:
                quantity = cart[str(mi.id)]
                OrderItem.objects.create(
                    order=order,
                    menu_item=mi,
                    quantity=quantity,
                    unit_price=mi.price,
                )
                if mi.stock is not None:
                    mi.stock -= quantity
                    mi.save(update_fields=['stock'])

    except NotEnoughStock as e:
        # Lower the cart to what is left, and let the customer check it
        for mi in e.dishes:
            if mi.stock:
                cart[str(mi.id)] = mi.stock
            else:
                cart.pop(str(mi.id))
        request.session['cart'] = cart
        request.session.modified = True
        left = ", ".join(f"{mi.stock} {mi.name}" for mi in e.dishes)
        messages.error(
            request,
            f"Sorry, only {left} left now. We changed your cart, please check it and order again."
        )
        return redirect('cart')


    request.session['cart'] = {}
    request.session.modified = True

    # 3. Email the customer (the order stays valid if this fails)

    email_sent = _notify_customer(
        request.user,
        f"DineSmart — Order #{order.id} Received",
        f"Hi {request.user.first_name or request.user.username},\n\n"
        f"Thank you for ordering from DineSmart!\n\n"
        f"Your order has been received successfully.\n\n"
        f"Order ID: #DS-{order.id}\n"
        f"Payment Method: {order.get_payment_method_display()}\n"
        f"Status: {order.get_status_display()}\n"
        f"Delivery Address: {order.delivery_address}\n\n"
        f"{_order_lines(order)}"
        f"You can track your order from your DineSmart account.\n\n"
        f"Thank you for choosing DineSmart!\n\n"
        f"— DineSmart Team",
    )

    # 4. Cash on delivery: done

    if payment_method == 'cod':

        text = f"Order #{order.id} received successfully!"
        if email_sent:
            text += " A confirmation email has been sent."
        messages.success(request, text)

        return redirect('order_tracking')

    # 5. Online payment: go to the payment page

    return redirect(
        'payment_simulate',
        order_id=order.id
    )


def _order_lines(order):
    """The list of dishes and the total, for emails."""
    lines = "".join(
        f"{item.menu_item.name} x{item.quantity} — Tk {item.line_total:.0f}\n"
        for item in order.items.select_related('menu_item')
    )
    return (
        f"ORDER ITEMS\n"
        f"--------------------\n"
        f"{lines}\n"
        f"Delivery Fee: Tk {order.delivery_fee:.0f}\n"
        f"Total: Tk {order.total:.0f}\n\n"
    )


# ---------------------------------------------------------------
# Customer order cancellation
# ---------------------------------------------------------------

@login_required
@require_POST
def cancel_order(request, order_id):
    order = get_object_or_404(Order, id=order_id, customer=request.user)

    # Customer can cancel only pending orders. One UPDATE with the status in
    # the filter, so it can't happen at the same moment staff accept it.
    cancelled = Order.objects.filter(id=order.id, status="pending").update(
        status="cancelled", updated_at=timezone.now()
    )
    if not cancelled:
        messages.error(request, "This order can no longer be cancelled.")
        return redirect("order_tracking")
    _return_stock(order.id)

    messages.success(request, f"Order #{order.id} has been cancelled successfully.")
    return redirect("order_tracking")


class NotEnoughStock(Exception):
    def __init__(self, dishes):
        self.dishes = dishes


def _invoice_order(request, order_id):
    """The order, if this user may see its invoice: the customer who ordered it, or staff."""
    order = get_object_or_404(
        Order.objects.select_related('customer', 'customer__customer_profile')
        .prefetch_related('items__menu_item'),
        id=order_id,
    )
    if order.customer_id != request.user.id and not request.user.is_staff:
        raise Http404
    return order


@login_required
def order_invoice(request, order_id):
    """The invoice page, with a Back button and a Download PDF button."""
    order = _invoice_order(request, order_id)
    # Back goes to the page the invoice was opened from (profile, staff or admin list)
    back = request.META.get('HTTP_REFERER', '')
    if '/invoice' in back or not url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()}):
        back = reverse('staff_dashboard') if request.user.is_staff else reverse('profile')
    if back.split('?')[0].endswith(reverse('staff_dashboard')):
        back = reverse('staff_dashboard') + '#payments'    # the browser drops the #part
    return render(request, 'invoice.html', {'order': order, 'back_url': back})


@login_required
def order_invoice_pdf(request, order_id):
    """The same invoice as a PDF file to save (made in invoices.py)."""
    order = _invoice_order(request, order_id)
    try:
        from .invoices import build_invoice_pdf
        pdf = build_invoice_pdf(order)
    except ImportError:
        logger.exception("Invoice: the reportlab library is not installed")
        messages.error(request, "The PDF is not available right now. Please try again later.")
        return redirect('order_invoice', order_id=order.id)

    response = HttpResponse(pdf, content_type='application/pdf')
    response['Content-Disposition'] = f'attachment; filename="invoice-{order.receipt_no}.pdf"'
    return response


def _return_stock(order_id):
    """A cancelled order gives its dishes back to the stock."""
    with transaction.atomic():
        for line in OrderItem.objects.filter(order_id=order_id).order_by('menu_item_id'):
            dish = MenuItem.objects.select_for_update().get(id=line.menu_item_id)
            if dish.stock is None:
                continue
            if dish.stock == 0:
                dish.is_available = True
            dish.stock += line.quantity
            dish.save(update_fields=['stock', 'is_available'])


# Online payment with SSLCommerz (see payments.py for how it works)
@login_required
def payment_simulate(request, order_id):
    order = Order.objects.filter(
        id=order_id,
        customer=request.user
    ).first()

    if not order:
        messages.error(request, "Order not found.")
        return redirect('cart')

    # Already paid, cancelled, cash on delivery, or being checked
    if not order.needs_payment or order.payment_status == 'pending':
        return redirect('order_tracking')

    demo = settings.DEBUG and not payments.is_configured()

    if request.method == 'POST':

        if request.POST.get('action') != 'pay':
            # Not if the payment arrived in the meantime
            if Order.objects.filter(id=order.id, status='pending', is_paid=False).update(
                status='cancelled', updated_at=timezone.now()
            ):
                _return_stock(order.id)
            messages.info(
                request,
                "Payment cancelled — your order was not placed."
            )
            return redirect('cart')

        if demo:
            _mark_order_paid(order.id, f"DEMO-{uuid.uuid4().hex[:10]}")
            return redirect('payment_result', order_id=order.id)

        if not payments.is_configured():
            messages.error(request, "Online payment is not available right now.")
            return redirect('payment_simulate', order_id=order.id)

        try:
            return redirect(payments.start_session(request, order))
        except payments.PaymentError as e:
            logger.warning("SSLCommerz session failed for order %s: %s", order.id, e)
            messages.error(
                request,
                "We couldn't open the payment page. Please try again in a moment."
            )
            return redirect('payment_simulate', order_id=order.id)

    return render(
        request,
        'payment_simulate.html',
        {
            'order': order,
            'demo': demo,
        }
    )


@csrf_exempt
def payment_callback(request, result):
    """
    SSLCommerz calls this after a payment try (result: success, fail,
    cancel or ipn). The request comes from another website, so there is no
    CSRF token and no login here. That is safe, because the order is only
    marked as paid after SSLCommerz itself confirms the val_id.
    """
    val_id = request.POST.get('val_id')

    if result in ('success', 'ipn') and val_id:
        try:
            _confirm_payment(val_id)
        except payments.PaymentError as e:
            logger.warning("SSLCommerz validation failed: %s", e)
            if result == 'ipn':
                return HttpResponse(status=503)

    if result == 'ipn':
        return HttpResponse("OK")

    tran_id = request.POST.get('tran_id')
    event_id = payments.event_id_from(tran_id)
    if event_id is not None:
        return _event_payment_result(request, event_id)
    order_id = payments.order_id_from(tran_id)
    if order_id is None:
        return redirect('order_tracking')
    return redirect('payment_result', order_id=order_id)


def _confirm_payment(val_id):
    """Check a payment with SSLCommerz, then mark its order (or event advance) as paid."""
    data = payments.validate(val_id)
    if not data:
        return

    try:
        amount = Decimal(str(data.get('amount')))
    except ArithmeticError:
        amount = Decimal('0')
    if not amount.is_finite():
        amount = Decimal('0')

    event_id = payments.event_id_from(data.get('tran_id'))
    if event_id is not None:
        event = EventRequest.objects.filter(id=event_id).first()
        if (not event or not event.advance_amount or data.get('currency_type') != 'BDT'
                or amount < event.advance_amount or str(data.get('risk_level')) == '1'):
            logger.warning("SSLCommerz payment does not match an event: %s", data.get('tran_id'))
            return
        _mark_event_paid(event.id, data['tran_id'])
        return

    order = Order.objects.filter(id=payments.order_id_from(data.get('tran_id'))).first()

    # Nobody may pay Tk 10 for a Tk 1000 order
    if not order or data.get('currency_type') != 'BDT' or amount < order.total:
        logger.warning("SSLCommerz payment does not match an order: %s", data.get('tran_id'))
        return

    # risk_level 1 = SSLCommerz thinks it may be fraud: staff check it first
    _mark_order_paid(order.id, data['tran_id'], risky=str(data.get('risk_level')) == '1')


def _mark_order_paid(order_id, transaction_id, risky=False):
    with transaction.atomic():
        # Locked, because the customer and the IPN can arrive together
        order = Order.objects.select_for_update().get(id=order_id)
        if order.is_paid:
            return

        order.transaction_id = transaction_id
        if risky:
            order.payment_status = 'pending'
        else:
            order.is_paid = True
            order.payment_status = 'paid'
            order.paid_at = timezone.now()
            if order.status == 'pending':
                order.status = 'confirmed'
        order.save()

    if risky or order.status == 'cancelled':
        return

    _notify_customer(
        order.customer,
        f"DineSmart — Payment Successful for Order #{order.id}",
        f"Hi {order.customer.first_name or order.customer.username},\n\n"
        f"Thank you for ordering from DineSmart!\n\n"
        f"Your payment was successful and your order has been confirmed.\n\n"
        f"Order ID: #DS-{order.id}\n"
        f"Payment Method: {order.get_payment_method_display()}\n"
        f"Payment Status: Paid\n"
        f"Order Status: {order.get_status_display()}\n"
        f"Transaction ID: {order.transaction_id}\n"
        f"Paid At: {timezone.localtime(order.paid_at).strftime('%d %B %Y, %I:%M %p')}\n"
        f"Delivery Address: {order.delivery_address}\n\n"
        f"{_order_lines(order)}"
        f"You can track your order from your DineSmart account.\n\n"
        f"Thank you for choosing DineSmart!\n\n"
        f"— DineSmart Team",
    )


@login_required
def payment_result(request, order_id):
    """Tell the customer what happened, based on what is saved in the database."""
    order = get_object_or_404(Order, id=order_id, customer=request.user)

    if order.is_paid and order.status == 'cancelled':
        messages.info(
            request,
            f"Order #{order.id} was already cancelled, but your payment arrived. "
            f"Please contact us for a refund."
        )
    elif order.is_paid:
        messages.success(
            request,
            f"Payment received via {order.get_payment_method_display()}! "
            f"Order #{order.id} confirmed. "
            f"Transaction ID: {order.transaction_id}"
        )
    elif order.payment_status == 'pending':
        messages.info(
            request,
            f"We are checking your payment for Order #{order.id}. "
            f"You don't need to pay again."
        )
    elif order.needs_payment:
        messages.error(
            request,
            "The payment was not completed. You can try again."
        )
        return redirect('payment_simulate', order_id=order.id)

    return redirect('order_tracking')


# ---------------------------------------------------------------
# Table reservation — conflict-free booking
# ---------------------------------------------------------------
def book_reservation(request):
    if request.method != 'POST':
        return redirect('reservation')

    if not request.user.is_authenticated:
        messages.info(request, "Please login first to book a table.")
        return redirect(f"{reverse('login')}?{urlencode({'next': reverse('reservation')})}")

    table_id = request.POST.get('table_id')
    date = request.POST.get('date')
    slot_start = request.POST.get('slot_start')
    slot_end = dict(settings.BOOKING_SLOTS).get(slot_start)
    party_size = request.POST.get('party_size') or 2

    if not (table_id and date and slot_end):
        messages.error(
            request,
            "Please pick a date and time slot before booking."
        )
        return redirect('reservation')

    # No bookings in the past
    from datetime import datetime
    from django.utils import timezone

    try:
        selected_date = datetime.strptime(
            date,
            "%Y-%m-%d"
        ).date()

        selected_time = datetime.strptime(
            slot_start,
            "%H:%M"
        ).time()

    except ValueError:
        messages.error(
            request,
            "Invalid reservation date or time."
        )
        return redirect("reservation")

    try:
        party_size = int(party_size)
    except ValueError:
        party_size = 0

    if party_size < 1:
        messages.error(request, "Please choose a valid party size.")
        return redirect("reservation")

    current_date = timezone.localdate()
    current_time = timezone.localtime().time()

    if selected_date < current_date:
        messages.error(
            request,
            "You cannot book a table for a past date."
        )
        return redirect("reservation")

    if (
        selected_date == current_date
        and selected_time <= current_time
    ):
        messages.error(
            request,
            "You cannot book a table for a past time."
        )
        return redirect("reservation")

    try:
        with transaction.atomic():

            # Lock the table row
            table = RestaurantTable.objects.select_for_update().get(
                id=table_id
            )

            # The party must fit at the table
            if party_size > table.capacity:
                messages.error(
                    request,
                    f"{table.label} seats only {table.capacity} people. "
                    f"Please choose a bigger table."
                )
                return redirect("reservation")

            # Limit of active reservations per user per day
            user_reservation_count = Reservation.objects.filter(
                customer=request.user,
                date=selected_date,
                status__in=["pending", "confirmed"]
            ).count()

            if user_reservation_count >= settings.MAX_BOOKINGS_PER_DAY:
                messages.error(
                    request,
                    f"You can have a maximum of {settings.MAX_BOOKINGS_PER_DAY} "
                    f"active table reservations per day."
                )
                return redirect("reservation")

            # Check whether the table is already booked
            already_booked = (
                Reservation.objects.select_for_update()
                .filter(
                    table=table,
                    date=selected_date,
                    slot_start=selected_time,
                )
                .exclude(status="cancelled")
                .exists()
            )

            if already_booked:
                messages.error(
                    request,
                    f"Sorry — {table.label} was just booked for that slot "
                    f"by someone else. Please pick another slot or table."
                )
                return redirect('reservation')

            Reservation.objects.create(
                customer=request.user,
                table=table,
                date=selected_date,
                slot_start=selected_time,
                slot_end=slot_end,
                party_size=party_size,
            )

    except RestaurantTable.DoesNotExist:
        messages.error(
            request,
            "Selected table was not found."
        )

    except IntegrityError:
        # The database guard caught a double booking
        messages.error(
            request,
            "Sorry — that slot was just booked by someone else. "
            "Please pick another slot or table."
        )

    else:
        # After the transaction, so a slow mail server doesn't keep the table locked
        email_sent = _notify_customer(
            request.user,
            f"DineSmart — Booking request received for {table.label}",
            f"Hi {request.user.first_name or request.user.username},\n\n"
            f"We've received your table booking request:\n"
            f"{table.label} on {selected_date} at {selected_time} "
            f"for {party_size} people.\n\n"
            f"Status: Pending — our staff will confirm it shortly.\n\n"
            f"— DineSmart",
        )

        text = (
            f"Booking request sent for {table.label} on {selected_date} "
            f"at {selected_time}. You'll see it as Pending until "
            f"the restaurant confirms it."
        )
        if email_sent:
            text += " We have also sent you an email."
        messages.success(request, text)

    return redirect('reservation')
@login_required
@require_POST
def cancel_reservation(request, reservation_id):
    reservation = get_object_or_404(
        Reservation,
        id=reservation_id,
        customer=request.user,
    )

    # Customer can cancel only pending or confirmed reservations
    cancelled = Reservation.objects.filter(
        id=reservation.id, status__in=["pending", "confirmed"]
    ).update(status="cancelled", active_slot=None)
    if not cancelled:
        messages.error(
            request,
            "This reservation can no longer be cancelled."
        )
        return redirect("reservation")

    _notify_customer(
        request.user,
        f"DineSmart — Reservation #{reservation.id} Cancelled",
        f"Hi {request.user.first_name or request.user.username},\n\n"
        f"Your table reservation has been cancelled successfully.\n\n"
        f"Table: {reservation.table.label}\n"
        f"Date: {reservation.date}\n"
        f"Time: {reservation.slot_start.strftime('%I:%M %p')}\n"
        f"Guests: {reservation.party_size}\n\n"
        f"— DineSmart",
    )

    messages.success(
        request,
        f"Your reservation for {reservation.table.label} has been cancelled."
    )

    return redirect("reservation")



# ---------------------------------------------------------------
# Special events: request -> staff call -> admin sets the price -> customer pays the advance
# ---------------------------------------------------------------
def plan_event(request):
    """Anyone can fill in the form; sending it needs a login. A guest's
    details wait in the session and are sent right after the login."""
    data = request.POST if request.method == 'POST' else None
    my_profile = None
    if request.user.is_authenticated:
        my_profile = CustomerProfile.objects.filter(user=request.user).first()
        if data is None:
            data = request.session.pop('pending_event', None)
    form = EventRequestForm(data, initial={'phone': my_profile.phone if my_profile else ''})

    if data is not None and form.is_valid():
        if not request.user.is_authenticated:
            request.session['pending_event'] = {
                key: value for key, value in request.POST.items() if key != 'csrfmiddlewaretoken'
            }
            messages.info(request, "Please login or register to send your request. We have kept your details.")
            return redirect(f"{reverse('login')}?{urlencode({'next': reverse('plan_event')})}")

        open_events = request.user.event_requests.filter(
            status__in=EventRequest.OPEN_STATUSES, date__gte=timezone.localdate()
        )
        if open_events.count() >= settings.EVENT_MAX_OPEN_REQUESTS:
            messages.error(
                request,
                f"You already have {settings.EVENT_MAX_OPEN_REQUESTS} requests waiting. "
                f"We will call you about them soon."
            )
            return redirect(reverse('profile') + '#events')

        with transaction.atomic():
            if my_profile is None:
                CustomerProfile.objects.create(
                    user=request.user, phone=form.cleaned_data['phone']
                )
            event = form.save(commit=False)
            event.customer = request.user
            event.save()

        text = (
            "Your event request has been sent! "
            "Our admin will contact you as soon as possible to plan the menu and price."
        )
        if email_event_status(event):
            text += " We have also sent you an email."
        messages.success(request, text)
        return redirect(reverse('profile') + '#events')

    package_data = {
        str(p.id): {'name': p.name, 'price': p.price_per_person, 'includes': p.includes}
        for p in form.packages
    }
    return render(request, 'events.html', {
        'form': form, 'rules': EventRequestForm, 'package_data': package_data,
    })


@login_required
@require_POST
def cancel_event(request, event_id):
    """The customer cancels. Before the advance is paid that costs nothing;
    after it, the refund rule in settings.py decides what comes back."""
    with transaction.atomic():
        # Locked, so the admin or a payment can't change it at the same moment
        event = (
            EventRequest.objects.select_for_update()
            .filter(id=event_id, customer=request.user).first()
        )
        if not event or not event.can_cancel:
            messages.error(request, "This event can't be cancelled here. Please call us.")
            return redirect(reverse('profile') + '#events')
        paid = bool(event.advance_paid_at)
        event.refund_amount = event.refund_if_cancelled_now or None
        event.status = 'cancelled'
        event.save()

    text = "Your event has been cancelled."
    if event.refund_amount:
        text += f" We will send you Tk {event.refund_amount} back."
    elif paid:
        text += f" It was less than {settings.EVENT_REFUND_HOURS} hours before the event, so the advance is not refunded."
    messages.success(request, text)
    email_event_status(event)
    return redirect(reverse('profile') + '#events')


@login_required
@require_POST
def pay_event_advance(request, event_id):
    """Send the customer to SSLCommerz to pay the advance of their event."""
    event = get_object_or_404(EventRequest, id=event_id, customer=request.user)
    back = reverse('profile') + '#events'
    if event.status != 'awaiting_advance' or event.advance_due_at <= timezone.now():
        messages.error(request, "This advance can't be paid any more.")
        return redirect(back)

    # Without SSLCommerz keys on a developer laptop: pretend the payment worked
    if settings.DEBUG and not payments.is_configured():
        _mark_event_paid(event.id, f"DEMO-{uuid.uuid4().hex[:10]}")
        return _event_payment_result(request, event.id)
    if not payments.is_configured():
        messages.error(request, "Online payment is not available right now.")
        return redirect(back)
    try:
        return redirect(payments.start_event_session(request, event))
    except payments.PaymentError as e:
        logger.warning("SSLCommerz session failed for event %s: %s", event.id, e)
        messages.error(request, "We couldn't open the payment page. Please try again in a moment.")
        return redirect(back)


def _mark_event_paid(event_id, transaction_id):
    with transaction.atomic():
        # Locked, because the customer and the IPN can arrive together
        event = EventRequest.objects.select_for_update().get(id=event_id)
        if event.advance_paid_at:
            return
        event.advance_paid_at = timezone.now()
        event.advance_transaction_id = transaction_id
        if event.status == 'awaiting_advance':
            event.status = 'confirmed'
        else:
            # Paid after it was cancelled (e.g. just too late): send it all back
            event.refund_amount = event.advance_amount
        event.save()
    email_event_status(event)


def _event_payment_result(request, event_id):
    event = EventRequest.objects.filter(id=event_id).first()
    if event and event.advance_paid_at and event.status == 'confirmed':
        messages.success(request, f"Advance received! Your event #{event.id} is confirmed.")
    elif event and event.advance_paid_at:
        messages.info(
            request,
            f"Your payment arrived, but event #{event.id} was already cancelled. "
            f"We will send the advance back."
        )
    else:
        messages.error(request, "The payment was not completed. You can try again from My Profile.")
    return redirect(reverse('profile') + '#events')


def email_event_status(event, text=None):
    """Tell the customer about the current status of their event."""
    if text is None:
        text = _event_status_text(event)
    return _notify_customer(
        event.customer,
        f"DineSmart — Your event request #{event.id}: {event.get_status_display()}",
        f"Hi {event.customer.first_name or event.customer.username},\n\n"
        f"{text}\n\n"
        f"Event: {event.get_event_type_display()}\n"
        f"Package: {event.package.name if event.package else 'Custom menu'}\n"
        f"Date: {event.date:%d %B %Y}, {event.start_time:%I:%M %p}"
        f"{f' to {event.end_time:%I:%M %p}' if event.end_time else ''}\n"
        f"Guests: {event.guests}\n\n"
        f"— DineSmart",
    )


def _event_status_text(event):
    if event.status == 'new':
        return (
            "Thank you for choosing DineSmart for your event! We have received your request.\n\n"
            f"Our admin will contact you by phone ({event.phone}) as soon as possible to confirm "
            "the menu, decoration and price with you. Nothing is booked until we confirm it."
        )
    if event.status == 'contacted':
        return "Thank you for talking to us about your event. We are preparing the final price."
    if event.status == 'awaiting_advance':
        due = timezone.localtime(event.advance_due_at)
        return (
            f"The final price for your event is Tk {event.final_price}.\n\n"
            f"To confirm it, please pay the {settings.EVENT_ADVANCE_PERCENT}% advance of "
            f"Tk {event.advance_amount} from My Profile by {due:%d %B, %I:%M %p}. "
            f"If it is not paid in time, the request is cancelled automatically."
        )
    if event.status == 'confirmed':
        if event.advance_paid_at:
            return (
                f"Your event is confirmed! We received your advance of Tk {event.advance_amount} "
                f"(transaction {event.advance_transaction_id}).\n\n"
                f"Final price: Tk {event.final_price}. Please pay the remaining "
                f"Tk {event.left_to_pay} on the day."
            )
        return f"Your event is confirmed! The final price is Tk {event.final_price}."
    text = "Your event request has been cancelled."
    if event.refund_amount:
        text += f" We will send you Tk {event.refund_amount} back."
    return text + " Please call us if you have a question."


def staff_update_event(request, event_id, new_status):
    """Staff may mark a request as contacted. Only an admin sets the price
    (which asks the customer for the advance), cancels, or marks a refund as sent."""
    if not _staff_required(request):
        return redirect('staff_login')

    back = reverse('staff_dashboard') + '#events'
    allowed_from = {
        'contacted': ('new',),
        'awaiting_advance': ('new', 'contacted'),
        'cancelled': ('new', 'contacted', 'awaiting_advance', 'confirmed'),
        'refunded': ('cancelled',),
    }
    if request.method != 'POST' or new_status not in allowed_from:
        return redirect(back)

    if new_status != 'contacted' and not request.user.has_perm('core.change_eventrequest'):
        messages.error(request, "Only an admin can set the price, cancel or refund an event.")
        return redirect(back)

    price = request.POST.get('final_price', '').strip()
    if new_status == 'awaiting_advance' and not (
        price.isascii() and price.isdigit() and 0 < int(price[:12]) <= 10_000_000
    ):
        messages.error(request, "Please enter the final price in Tk, e.g. 25000.")
        return redirect(back)

    with transaction.atomic():
        event = (
            EventRequest.objects.select_for_update()
            .filter(id=event_id, status__in=allowed_from[new_status]).first()
        )
        if event and new_status == 'refunded':
            if event.refund_amount and not event.refunded_at:
                event.refunded_at = timezone.now()
                event.save()
                messages.success(request, f"Refund of Tk {event.refund_amount} for event #{event.id} marked as sent.")
            return redirect(back)
        if event:
            if new_status == 'awaiting_advance':
                event.ask_for_advance(int(price))
            else:
                if new_status == 'cancelled' and event.advance_paid_at:
                    # The restaurant cancels: the whole advance goes back
                    event.refund_amount = event.advance_amount
                event.status = new_status
            event.save()

    if event:
        email_event_status(event)
        messages.success(request, f"Event #{event.id} marked as {event.get_status_display()}.")
    else:
        messages.error(request, "This event was already changed. Please check it again.")
    return redirect(back)


# ---------------------------------------------------------------
# Auth
# ---------------------------------------------------------------
def login_view(request):
    if request.method == 'POST':
        email = request.POST.get('email', '').strip()
        password = request.POST.get('password', '')
        try:
            user = authenticate_by_email(request, email, password)
        except LoginLocked as locked:
            messages.error(request, str(locked))
            return render(request, 'login.html')

        if user is not None:
            auth_login(request, user)
            # "Remember me" ticked: stay logged in for 2 weeks (Django default).
            # Not ticked: log out when the browser is closed.
            request.session.set_expiry(None if request.POST.get('remember') else 0)
            messages.success(request, f"Welcome back, {user.first_name or user.username}!")
            _add_pending_dish(request)
            # Go back to the page that asked for the login (only on this site)
            next_url = request.POST.get('next', '')
            if url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
                return redirect(next_url)
            return redirect('home')
        messages.error(request, "Invalid email or password.")

    return render(request, 'login.html')


def register_view(request):
    if request.method == 'POST':
        full_name = request.POST.get('full_name', '').strip()
        email = request.POST.get('email', '').strip()
        phone = clean_phone(request.POST.get('phone', ''))
        password = request.POST.get('password', '')
        password2 = request.POST.get('password2', '')

        if password != password2:
            messages.error(request, "Passwords do not match.")
        elif User.objects.filter(email__iexact=email).exists():
            messages.error(request, "An account with this email already exists.")
        elif not phone:
            messages.error(request, "Please enter a valid phone number, e.g. 01712345678.")
        else:
            try:
               
                validate_password(
                    password,
                    user=User(username=email, email=email, first_name=full_name)
                )
            except ValidationError as e:
                for error in e.messages:
                    messages.error(request, error)
            else:
                with transaction.atomic():
                    user = User.objects.create_user(
                        username=email, email=email, password=password, first_name=full_name
                    )
                    CustomerProfile.objects.create(user=user, phone=phone)
                auth_login(request, user)
                messages.success(request, f"Welcome to DineSmart, {full_name}!")
                _add_pending_dish(request)
                next_url = request.POST.get('next', '')
                if url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
                    return redirect(next_url)
                return redirect('home')

    return render(request, 'register.html')


def logout_view(request):
    auth_logout(request)
    return redirect('home')



# Booking checker for the online server

def run_booking_checker(request, token):
    secret = settings.CRON_SECRET
    if not secret or not constant_time_compare(token, secret):
        raise Http404
    from django.core.management import call_command
    call_command('check_reservations', stdout=StringIO(), stderr=StringIO())
    return HttpResponse("OK", content_type="text/plain")


# ---------------------------------------------------------------
# AI Chatbot endpoint (called via fetch() from the widget in base.html)
# ---------------------------------------------------------------
def chatbot_ask(request):
    if request.method != 'POST':
        return JsonResponse({'reply': 'Use POST.'}, status=405)

    import json
    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, TypeError):
        data = request.POST

    message = (data.get('message') or '').strip()
    if not message:
        return JsonResponse({'reply': "Please type a question first."})
    if len(message) > settings.CHATBOT_MAX_LENGTH:
        return JsonResponse({'reply': f"Please keep your question under {settings.CHATBOT_MAX_LENGTH} characters."})
    if chatbot_limit_reached(request):
        return JsonResponse({'reply': "You're sending messages too fast. Please wait a minute and try again."},
                            status=429)

    from .chatbot import ask_chatbot
    try:
        reply = ask_chatbot(message, user=request.user)
    except Exception:
        # The real error goes to the server log; the customer sees a simple message.
        logger.exception("Chatbot failed")
        reply = "Sorry, the AI assistant is not available right now. Please try again in a few minutes."

    return JsonResponse({'reply': reply})


def chatbot_limit_reached(request):
    """Counts questions per user (per IP address for guests) so nobody can use up the free AI limit."""
    if request.user.is_authenticated:
        who = f"user-{request.user.pk}"
    else:
        forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
        who = forwarded.split(',')[0].strip() or request.META.get('REMOTE_ADDR', '')
    key = f"chatbot-count-{who}"
    seconds = settings.CHATBOT_LIMIT_MINUTES * 60
    cache.add(key, 0, timeout=seconds)
    try:
        count = cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=seconds)
        count = 1
    return count > settings.CHATBOT_MAX_MESSAGES


# ---------------------------------------------------------------
# Staff dashboard — custom DineSmart-styled admin panel
# ---------------------------------------------------------------
def staff_login(request):
    if request.user.is_authenticated and request.user.is_staff:
        return redirect('staff_dashboard')

    if request.method == 'POST':
        email = request.POST.get('email', '').strip()
        password = request.POST.get('password', '')
        try:
            user = authenticate_by_email(request, email, password, staff_only=True)
        except LoginLocked as locked:
            messages.error(request, str(locked))
            return render(request, 'staff_login.html')
        if user is not None:
            auth_login(request, user)
            return redirect('staff_dashboard')
        messages.error(request, "Wrong email or password, or this is not a staff account.")

    return render(request, 'staff_login.html')


def _staff_required(request):
    return request.user.is_authenticated and request.user.is_staff


def staff_dashboard(request):
    if not _staff_required(request):
        messages.info(request, "Please login with a staff account first.")
        return redirect('staff_login')

    pending_orders = (
        Order.objects.filter(status='pending')
        .select_related('customer', 'customer__customer_profile')
        .prefetch_related('items__menu_item')
        .order_by('created_at')
    )
    active_orders = (
        # "confirmed" = paid online, waiting for the kitchen to start
        Order.objects.filter(status__in=['confirmed', 'preparing', 'ready'])
        .select_related('customer', 'customer__customer_profile')
        .prefetch_related('items__menu_item')
        .order_by('created_at')
    )
    kitchen = [
        (title, [order for order in active_orders if order.status == status])
        for title, status in (
            ('To start', 'confirmed'), ('Preparing', 'preparing'), ('Ready', 'ready'),
        )
    ]
    today = timezone.localdate()
    pending_reservations = (
        Reservation.objects.filter(status='pending', date__gte=today)
        .select_related('customer', 'table')
        .order_by('date', 'slot_start')
    )
    # Requests nobody answered before their date passed
    missed_reservations = (
        Reservation.objects.filter(status='pending', date__lt=today)
        .select_related('customer', 'table')
        .order_by('-date', 'slot_start')
    )
    upcoming_reservations = (
        Reservation.objects.filter(status='confirmed', date__gte=today)
        .select_related('customer', 'table')
        .order_by('date', 'slot_start')
    )
    events = list(
        EventRequest.objects.filter(date__gte=today)
        .exclude(status='cancelled')
        .select_related('customer', 'customer__customer_profile')
        .order_by('date', 'start_time')
    )
    event_requests = [event for event in events if event.is_open]
    confirmed_events = [event for event in events if not event.is_open]
    refunds_due = (
        EventRequest.objects.filter(status='cancelled', refund_amount__gt=0, refunded_at__isnull=True)
        .select_related('customer', 'customer__customer_profile')
    )
    # Help the admin decide: what else is already planned on that day?
    for event in event_requests:
        event.same_day_events = sum(e.date == event.date for e in confirmed_events)
        event.same_day_tables = Reservation.objects.filter(
            date=event.date, status='confirmed'
        ).count()
    menu_items = MenuItem.objects.select_related('category').order_by('category__name', 'name')

    return render(request, 'staff_dashboard.html', {
        'pending_orders': pending_orders,
        'active_orders': active_orders,
        'kitchen': kitchen,
        'today': today,
        'pending_reservations': pending_reservations,
        'missed_reservations': missed_reservations,
        'upcoming_reservations': upcoming_reservations,
        'event_requests': event_requests,
        'confirmed_events': confirmed_events,
        'refunds_due': refunds_due,
        'packages': EventPackage.objects.all(),
        # Staff can check payments and open invoices; changing one is for the admin
        'payments': Order.objects.select_related('customer', 'customer__customer_profile')
        .prefetch_related('items').order_by('-created_at'),
        'menu_items': menu_items,
        'menu_per_page': settings.MENU_ITEMS_PER_PAGE,
        'staff_per_page': settings.STAFF_ITEMS_PER_PAGE,
    })


# ---------------------------------------------------------------
# Who may do what with the menu:
#   staff  - see it, mark a dish as sold out / available, change the stock
#            and the event packages
#   admin  - also add, edit and delete dishes
# ---------------------------------------------------------------
def staff_menu_availability(request, item_id):
    if not _staff_required(request):
        return redirect('staff_login')
    available = request.POST.get('available')
    item = MenuItem.objects.filter(id=item_id).first()
    if request.method == 'POST' and item and available in ('0', '1'):
        if available == '1' and item.stock == 0:
            messages.error(request, f"'{item.name}' has 0 left. Please set the stock first.")
            return redirect('staff_dashboard')
        item.is_available = available == '1'
        item.save(update_fields=['is_available'])
        messages.success(
            request,
            f"'{item.name}' is now {'available' if item.is_available else 'sold out'}."
        )
    return redirect('staff_dashboard')


@require_POST
def staff_save_package(request, package_id=None):
    """Staff and admins add or change an event package. Requests already sent
    keep their own copy of the price, so this never changes them."""
    if not _staff_required(request):
        return redirect('staff_login')

    package = get_object_or_404(EventPackage, id=package_id) if package_id else EventPackage()
    name = request.POST.get('name', '').strip()
    price = request.POST.get('price_per_person', '').strip()
    includes = request.POST.get('includes', '').strip()

    if not (name and includes) or len(name) > 50 or len(includes) > 300:
        messages.error(request, "Please give the package a name and its dishes.")
        return redirect('staff_dashboard')
    if not (price.isascii() and price.isdigit() and 0 < int(price) <= 100_000):
        messages.error(request, "Please enter the price per guest in Tk, e.g. 650.")
        return redirect('staff_dashboard')

    package.name, package.price_per_person, package.includes = name, int(price), includes
    package.is_popular = 'is_popular' in request.POST
    package.is_active = 'is_active' in request.POST
    if package.pk is None:
        package.display_order = EventPackage.objects.count()
    with transaction.atomic():
        package.save()
        if package.is_popular:
            # Only one package is "Most popular"
            EventPackage.objects.exclude(id=package.id).update(is_popular=False)

    messages.success(request, f"Package '{package.name}' saved.")
    return redirect('staff_dashboard')


@require_POST
def staff_update_stock(request, item_id):
    """Staff set how many portions are left: a number, empty for unlimited,
    or a quick change like -1 / +5."""
    if not _staff_required(request):
        return redirect('staff_login')
    back = 'staff_dashboard'

    with transaction.atomic():
        # Locked, so a customer's order can't change it at the same moment
        item = MenuItem.objects.select_for_update().filter(id=item_id).first()
        if not item:
            return redirect(back)
        change = request.POST.get('change', '')
        text = request.POST.get('stock', '').strip()

        if change in ('-1', '+5'):
            if item.stock is None:
                messages.error(request, f"'{item.name}' is unlimited. Type a number first.")
                return redirect(back)
            new_stock = max(0, item.stock + int(change))
        elif text == '':
            new_stock = None
        elif text.isascii() and text.isdigit() and int(text) <= 100_000:
            new_stock = int(text)
        else:
            messages.error(request, "Please enter a whole number, or leave it empty for unlimited.")
            return redirect(back)

        item.stock = new_stock
        if new_stock != 0:
            item.is_available = True
        item.save(update_fields=['stock', 'is_available'])

    left = "unlimited" if new_stock is None else ("sold out" if new_stock == 0 else f"{new_stock} left")
    messages.success(request, f"'{item.name}': {left}.")
    return redirect(back)


def _menu_admin_required(request, action):
    """Returns a redirect if the user may not add/change/delete dishes."""
    if not _staff_required(request):
        return redirect('staff_login')
    if not request.user.has_perm(f'core.{action}_menuitem'):
        messages.error(request, f"Only an admin can {action} menu items.")
        return redirect('staff_dashboard')
    return None


def admin_menu_form(request, item_id=None):
    blocked = _menu_admin_required(request, 'change' if item_id else 'add')
    if blocked:
        return blocked

    item = MenuItem.objects.filter(id=item_id).first() if item_id else None
    categories = Category.objects.all()

    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        category_id = request.POST.get('category')
        price = request.POST.get('price')
        description = request.POST.get('description', '').strip()
        spice_level = request.POST.get('spice_level', '')
        is_available = bool(request.POST.get('is_available'))
        is_featured = bool(request.POST.get('is_featured'))
        is_todays_special = bool(request.POST.get('is_todays_special'))
        image_url = request.POST.get('image_url', '').strip()
        uploaded_image = request.FILES.get('image')
        stock = request.POST.get('stock', '').strip()

        if not name or not category_id or not price:
            messages.error(request, "Name, category, and price are required.")
        elif stock and not (stock.isascii() and stock.isdigit() and int(stock) <= 100_000):
            messages.error(request, "Stock must be a whole number, or empty for unlimited.")
        else:
            if item is None:
                item = MenuItem(category_id=category_id)
            else:
                item.category_id = category_id
            item.name = name
            item.price = price
            item.description = description
            item.spice_level = spice_level
            item.is_available = is_available
            item.stock = int(stock) if stock else None
            item.is_featured = is_featured
            item.is_todays_special = is_todays_special
            item.image_url = image_url
            if uploaded_image:
                item.image = uploaded_image
            item.save()
            messages.success(request, f"'{item.name}' saved.")
            return redirect('staff_dashboard')

    return render(request, 'admin_menu_form.html', {
        'item': item, 'categories': categories, 'default_stock': settings.DEFAULT_STOCK,
    })


def admin_menu_delete(request, item_id):
    blocked = _menu_admin_required(request, 'delete')
    if blocked:
        return blocked
    if request.method == 'POST':
        item = MenuItem.objects.filter(id=item_id).first()
        if item:
            try:
                name = item.name
                item.delete()
                messages.success(request, f"'{name}' deleted.")
            except ProtectedError:
                # Past orders point to this dish (on_delete=PROTECT), so
                # hide it from the menu instead of deleting it.
                item.is_available = False
                item.save(update_fields=['is_available'])
                messages.info(
                    request,
                    f"'{item.name}' is part of past orders, so it can't be fully deleted — "
                    f"marked as unavailable instead."
                )
    return redirect('staff_dashboard')


def _notify_customer(user, subject, message):
    """Send an email to the customer. Returns True if it was sent.
    An email problem (no internet, wrong password) is written to the log
    and never stops the order or booking itself."""
    if not user.email:
        return False
    try:
        send_mail(subject, message, settings.DEFAULT_FROM_EMAIL, [user.email])
        return True
    except Exception:
        logger.exception("Could not send email: %s", subject)
        return False


# Which status an order or booking may move to, and from where. Staff can't
# skip steps or go back. (An admin can still change anything in /admin/.)
ORDER_STEPS = {
    'preparing': ('pending', 'confirmed'),
    'ready': ('preparing',),
    'delivered': ('ready',),
    'cancelled': ('pending', 'confirmed'),
}
RESERVATION_STEPS = {
    'confirmed': ('pending',),
    'cancelled': ('pending', 'confirmed'),
    'completed': ('confirmed',),
}


def staff_update_order(request, order_id, new_status):
    if not _staff_required(request):
        return redirect('staff_login')
    if request.method != 'POST' or new_status not in ORDER_STEPS:
        return redirect('staff_dashboard')

    orders = Order.objects.filter(id=order_id, status__in=ORDER_STEPS[new_status])
    if new_status != 'cancelled':
        # An online order can't go to the kitchen before it is paid
        orders = orders.exclude(
            Q(status='pending') & ~Q(payment_method='cod') & Q(is_paid=False)
        )

    # One UPDATE with the old status in the filter: if two staff press a
    # button at the same moment, only the first one changes the order, so
    # the customer gets one email.
    changed = orders.update(status=new_status, updated_at=timezone.now())
    if changed and new_status == 'cancelled':
        _return_stock(order_id)

    order = Order.objects.filter(id=order_id).select_related('customer').first()
    if not order:
        return redirect('staff_dashboard')
    if not changed:
        if order.needs_payment and new_status != 'cancelled':
            messages.error(request, f"Order #{order.id} has not been paid yet.")
        else:
            messages.info(
                request,
                f"Order #{order.id} is already {order.get_status_display()}. "
                f"Someone else may have changed it."
            )
        return redirect('staff_dashboard')

    messages.success(request, f"Order #{order.id} marked as {order.get_status_display()}.")
    _notify_customer(
        order.customer,
        f"DineSmart — Order #DS-{order.id} is now {order.get_status_display()}",
        f"Hi {order.customer.first_name or order.customer.username},\n\n"
        f"Your order #DS-{order.id} (Tk {order.total:.0f}) is now: {order.get_status_display()}.\n\n"
        f"Track it anytime at /orders/.\n\n— DineSmart",
    )
    return redirect('staff_dashboard')


def staff_update_reservation(request, reservation_id, new_status):
    if not _staff_required(request):
        return redirect('staff_login')
    if request.method != 'POST' or new_status not in RESERVATION_STEPS:
        return redirect('staff_dashboard')

    # Same idea as staff_update_order: only the first click counts
    changed = Reservation.objects.filter(
        id=reservation_id, status__in=RESERVATION_STEPS[new_status]
    ).update(
        status=new_status,
        active_slot=None if new_status == 'cancelled' else True,
    )

    reservation = (
        Reservation.objects.filter(id=reservation_id)
        .select_related('customer', 'table').first()
    )
    if not reservation:
        return redirect('staff_dashboard')
    if not changed:
        messages.info(
            request,
            f"This booking is already {reservation.get_status_display().lower()}. "
            f"Someone else may have changed it."
        )
        return redirect('staff_dashboard')

    messages.success(
        request,
        f"{reservation.table.label} reservation for {reservation.date} marked as "
        f"{reservation.get_status_display()}."
    )
    _notify_customer(
        reservation.customer,
        f"DineSmart — Your table booking is {reservation.get_status_display()}",
        f"Hi {reservation.customer.first_name or reservation.customer.username},\n\n"
        f"Your booking for {reservation.table.label} on {reservation.date} at "
        f"{reservation.slot_start} is now: {reservation.get_status_display()}.\n\n"
        f"— DineSmart",
    )
    return redirect('staff_dashboard')


def reservation_attendance(request, token):
    """
    Handle YES / NO response from the reservation attendance email.
    The signed token makes the link specific to one reservation
    and valid only for a limited time.
    """

    def page(success, message):
        return render(
            request,
            "reservation_attendance.html",
            {"success": success, "message": message},
        )

    try:
        data = signing.loads(
            token,
            salt="dinesmart-reservation-attendance",
            max_age=settings.ARRIVAL_REPLY_MINUTES * 60
        )
    except signing.BadSignature:
        return page(False, "This attendance link is invalid or has expired.")

    reservation = (
        Reservation.objects
        .select_related("customer", "table")
        .filter(id=data.get("reservation_id"))
        .first()
    )
    action = data.get("action")

    if not reservation:
        return page(False, "Reservation not found.")

    if action not in ("yes", "no"):
        return page(False, "Invalid attendance response.")

    now = timezone.now()
    name = reservation.customer.first_name or reservation.customer.username

    # Each change below is one UPDATE that only works while the booking is
    # still confirmed and unanswered. So a double click, or the booking
    # checker running at the same moment, can't handle it twice.
    still_open = Reservation.objects.filter(
        id=reservation.id, status="confirmed", attendance_response=""
    )

    # The answer came too late
    sent_at = reservation.attendance_prompt_sent_at
    if sent_at and now > sent_at + timedelta(minutes=settings.ARRIVAL_REPLY_MINUTES):
        if still_open.update(status="cancelled", active_slot=None):
            _notify_customer(
                reservation.customer,
                "DineSmart — Reservation Cancelled",
                f"Hi {name},\n\n"
                f"Your reservation for {reservation.table.label} "
                f"was automatically cancelled because we did not "
                f"receive your arrival confirmation within {settings.ARRIVAL_REPLY_MINUTES} minutes.\n\n"
                f"— DineSmart",
            )
            return page(
                False,
                f"The {settings.ARRIVAL_REPLY_MINUTES}-minute response period has expired. "
                "Your reservation has been cancelled."
            )

    elif action == "yes" and still_open.update(
        attendance_response="yes", attendance_responded_at=now, status="completed"
    ):
        return page(True, "Thank you! Your arrival has been confirmed. We hope you enjoy your meal!")

    elif action == "no" and still_open.update(
        attendance_response="no", attendance_responded_at=now,
        status="cancelled", active_slot=None,
    ):
        _notify_customer(
            reservation.customer,
            "DineSmart — Reservation Cancelled",
            f"Hi {name},\n\n"
            f"Your reservation for {reservation.table.label} "
            f"has been cancelled as requested.\n\n"
            f"Thank you for letting us know.\n\n"
            f"— DineSmart",
        )
        return page(True, "Your reservation has been cancelled successfully.")

    # Already handled
    reservation.refresh_from_db()
    return page(False, f"This reservation is already {reservation.get_status_display().lower()}.")
