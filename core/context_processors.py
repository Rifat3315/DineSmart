from django.conf import settings


def cart_count(request):
    """Makes {{ cart_count }} (navbar badge) and {{ stock_refresh_seconds }}
    (see main.js) available in every template."""
    cart = request.session.get('cart', {})
    return {
        'cart_count': sum(cart.values()),
        'stock_refresh_seconds': settings.STOCK_REFRESH_SECONDS,
    }
