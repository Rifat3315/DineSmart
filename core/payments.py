"""
SSLCommerz payment gateway (https://developer.sslcommerz.com/doc/v4/)

How a payment works:
1. start_session()  -> we send the order to SSLCommerz, it returns a page URL
2. the customer pays on SSLCommerz's own page (card, bKash, Nagad, bank...)
3. SSLCommerz sends the customer back to us with a val_id
4. validate()       -> we ask SSLCommerz if that val_id is really paid.
   Never trust step 3 alone: anyone can send a fake request to that URL.

Event advances use the same steps. The tran_id tells them apart:
"DS12-..." is food order 12, "EV7-..." is the advance for event 7.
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
    # The hosting proxy handles https in front of Django, so Django may see http
    if request.headers.get("X-Forwarded-Proto") == "https":
        url = url.replace("http://", "https://", 1)
    return url


def _id_from(prefix, tran_id):
    match = re.fullmatch(prefix + r"([0-9]{1,18})-[0-9a-f]+", tran_id or "")
    return int(match.group(1)) if match else None


def order_id_from(tran_id):
    """"DS12-a1b2c3d4" -> 12 (a food order)"""
    return _id_from("DS", tran_id)


def event_id_from(tran_id):
    """"EV7-a1b2c3d4" -> 7 (the advance payment of an event)"""
    return _id_from("EV", tran_id)


def start_session(request, order):
    """Create a payment session for a food order and return the SSLCommerz page URL."""
    return _start(
        request, order.customer, order.total, f"DS{order.id}",
        f"DineSmart order #DS-{order.id}", "Food", order.delivery_address,
    )


def start_event_session(request, event):
    """The same for the advance payment of an event."""
    return _start(
        request, event.customer, event.advance_amount, f"EV{event.id}",
        f"DineSmart event #{event.id} advance", "Event", "",
    )


def _start(request, customer, amount, id_prefix, product_name, category, address):
    profile = getattr(customer, "customer_profile", None)

    data = {
        **_credentials(),
        "total_amount": f"{amount:.2f}",
        "currency": "BDT",
        # A new id for every try, because SSLCommerz needs it to be unique
        "tran_id": f"{id_prefix}-{uuid.uuid4().hex[:10]}",
        "success_url": _callback_url(request, "success"),
        "fail_url": _callback_url(request, "fail"),
        "cancel_url": _callback_url(request, "cancel"),
        "ipn_url": _callback_url(request, "ipn"),
        "cus_name": customer.first_name or customer.username,
        "cus_email": customer.email or "no-email@dinesmart.example",
        "cus_phone": profile.phone if profile else "N/A",
        "cus_add1": address or "Dhaka",
        "cus_city": "Dhaka",
        "cus_postcode": "1200",
        "cus_country": "Bangladesh",
        "shipping_method": "NO",
        "product_name": product_name,
        "product_category": category,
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


def find_payment(tran_id):
    """Ask SSLCommerz about a payment by our transaction id (e.g. "DS12-a1b2c3d4").
    Returns its record if it was paid, else None."""
    result = _ask_sslcommerz(
        "/validator/api/merchantTransIDvalidationAPI.php",
        params={**_credentials(), "tran_id": tran_id, "format": "json"},
    )
    for record in result.get("element") or []:
        if isinstance(record, dict) and record.get("status") in ("VALID", "VALIDATED"):
            return record
    return None
