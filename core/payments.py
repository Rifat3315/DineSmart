"""
SSLCommerz payment gateway (https://developer.sslcommerz.com/doc/v4/)

How a payment works:
1. start_session()  -> we send the order to SSLCommerz, it returns a page URL
2. the customer pays on SSLCommerz's own page (card, bKash, Nagad, bank...)
3. SSLCommerz sends the customer back to us with a val_id
4. validate()       -> we ask SSLCommerz if that val_id is really paid.
   Never trust step 3 alone: anyone can send a fake request to that URL.
"""
import json
import re
import uuid
from http.client import HTTPException
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.urls import reverse


class PaymentError(Exception):
    pass


def is_configured():
    return bool(settings.SSLCOMMERZ_STORE_ID and settings.SSLCOMMERZ_STORE_PASSWORD)


def _base_url():
    if settings.SSLCOMMERZ_SANDBOX:
        return "https://sandbox.sslcommerz.com"
    return "https://securepay.sslcommerz.com"


def _credentials():
    return {
        "store_id": settings.SSLCOMMERZ_STORE_ID,
        "store_passwd": settings.SSLCOMMERZ_STORE_PASSWORD,
    }


def _ask_sslcommerz(path, params=None, data=None):
    """Send a request (POST if data is given) and return the JSON answer."""
    url = _base_url() + path
    if params:
        url += "?" + urlencode(params)
    body = urlencode(data).encode() if data else None
    try:
        request = Request(url, data=body, headers={"User-Agent": "DineSmart/1.0"})
        with urlopen(request, timeout=20) as response:
            result = json.load(response)
    except (OSError, HTTPException, ValueError) as e:
        # "from None": the URL has the store password, keep it out of the logs
        raise PaymentError(f"Could not reach SSLCommerz ({type(e).__name__}).") from None
    if not isinstance(result, dict):
        raise PaymentError("SSLCommerz sent an unexpected answer.")
    return result


def _callback_url(request, result):
    url = request.build_absolute_uri(reverse("payment_callback", args=[result]))
    # Render handles https in front of Django, so Django itself sees http
    if request.headers.get("X-Forwarded-Proto") == "https":
        url = url.replace("http://", "https://", 1)
    return url


def order_id_from(tran_id):
    """"DS12-a1b2c3d4" -> 12"""
    match = re.fullmatch(r"DS([0-9]{1,18})-[0-9a-f]+", tran_id or "")
    return int(match.group(1)) if match else None


def start_session(request, order):
    """Create a payment session and return the SSLCommerz page URL."""
    customer = order.customer
    profile = getattr(customer, "customer_profile", None)

    data = {
        **_credentials(),
        "total_amount": f"{order.total:.2f}",
        "currency": "BDT",
        # A new id for every try, because SSLCommerz needs it to be unique
        "tran_id": f"DS{order.id}-{uuid.uuid4().hex[:10]}",
        "success_url": _callback_url(request, "success"),
        "fail_url": _callback_url(request, "fail"),
        "cancel_url": _callback_url(request, "cancel"),
        "ipn_url": _callback_url(request, "ipn"),
        "cus_name": customer.first_name or customer.username,
        "cus_email": customer.email or "no-email@dinesmart.example",
        "cus_phone": profile.phone if profile else "N/A",
        "cus_add1": order.delivery_address or "Dhaka",
        "cus_city": "Dhaka",
        "cus_postcode": "1200",
        "cus_country": "Bangladesh",
        "shipping_method": "NO",
        "product_name": f"DineSmart order #DS-{order.id}",
        "product_category": "Food",
        "product_profile": "general",
    }
    result = _ask_sslcommerz("/gwprocess/v4/api.php", data=data)

    if result.get("status") != "SUCCESS" or not result.get("GatewayPageURL"):
        raise PaymentError(result.get("failedreason") or "SSLCommerz refused the request.")
    return result["GatewayPageURL"]


def validate(val_id):
    """Ask SSLCommerz about a payment. Returns its answer, or None if not paid."""
    result = _ask_sslcommerz(
        "/validator/api/validationserverAPI.php",
        params={**_credentials(), "val_id": val_id, "format": "json"},
    )
    return result if result.get("status") in ("VALID", "VALIDATED") else None
