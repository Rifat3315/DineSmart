"""The invoice of an order as a PDF, drawn with the ReportLab library."""
from io import BytesIO
from pathlib import Path

from django.utils import timezone

# Hind Siliguri (the site's Bangla font) writes Bangla and English. Put its two
# files in core/fonts/; without them the built-in Helvetica is used.
FONT_DIR = Path(__file__).resolve().parent / "fonts"
FONT_FILES = {"Hind": "HindSiliguri-Regular.ttf", "Hind-Bold": "HindSiliguri-Bold.ttf"}

STATE_TEXT = {
    "paid": ("PAID", (0.16, 0.65, 0.27)),
    "due": ("PAYMENT DUE", (0.97, 0.50, 0.0)),
    "cancelled": ("CANCELLED", (0.84, 0.16, 0.16)),
}
NAVY = (0.0, 0.19, 0.29)
GREY = (0.29, 0.40, 0.47)


def _fonts():
    """(regular, bold, has_bangla). Bangla joined letters need the uharfbuzz
    library too; without it the letters still show, only less neatly."""
    if not all((FONT_DIR / name).exists() for name in FONT_FILES.values()):
        return "Helvetica", "Helvetica-Bold", False
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    for font, file in FONT_FILES.items():
        if font not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(font, str(FONT_DIR / file)))
    return "Hind", "Hind-Bold", True


def _text(value, has_bangla):
    """Without the Bangla font, Bangla letters show as '?'."""
    value = str(value or "")
    return value if has_bangla else value.encode("latin-1", "replace").decode("latin-1")


def _money(amount):
    return f"Tk {amount:,.0f}"


def build_invoice_pdf(order):
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    regular, bold, has_bangla = _fonts()
    shaping = {"shaping": True} if has_bangla else {}

    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    pdf.setTitle(f"Invoice {order.receipt_no}")
    width, height = A4
    left, right = 50, width - 50

    # Header: restaurant on the left, receipt number and date on the right
    pdf.setFillColorRGB(*NAVY)
    pdf.rect(0, height - 110, width, 110, stroke=0, fill=1)
    pdf.setFillColorRGB(1, 1, 1)
    pdf.setFont(bold, 24)
    pdf.drawString(left, height - 55, "DineSmart")
    pdf.setFont(regular, 10)
    pdf.drawString(left, height - 75, "Taste of home, delivered online")
    pdf.setFont(bold, 18)
    pdf.drawRightString(right, height - 55, "INVOICE")
    pdf.setFont(regular, 10)
    pdf.drawRightString(right, height - 75, f"Receipt No: {order.receipt_no}")
    pdf.drawRightString(right, height - 90, timezone.localtime(order.created_at).strftime("%d %B %Y, %I:%M %p"))

    # Paid / due / cancelled stamp
    label, colour = STATE_TEXT[order.payment_state]
    pdf.setFillColorRGB(*colour)
    pdf.roundRect(right - 130, height - 160, 130, 30, 6, stroke=0, fill=1)
    pdf.setFillColorRGB(1, 1, 1)
    pdf.setFont(bold, 13)
    pdf.drawCentredString(right - 65, height - 150, label)

    # Bill to
    customer = order.customer
    profile = getattr(customer, "customer_profile", None)
    y = height - 140
    pdf.setFillColorRGB(*GREY)
    pdf.setFont(bold, 9)
    pdf.drawString(left, y, "BILL TO")
    pdf.setFillColorRGB(*NAVY)
    pdf.setFont(bold, 12)
    y -= 16
    pdf.drawString(left, y, _text(customer.get_full_name() or customer.username, has_bangla), **shaping)
    pdf.setFont(regular, 10)
    for line in (customer.email, profile.phone if profile else "", order.delivery_address):
        if line:
            y -= 14
            pdf.drawString(left, y, _text(line, has_bangla)[:80], **shaping)

    # Items table
    y -= 40
    columns = (left, 330, 400, right)

    def table_head(y):
        pdf.setFillColorRGB(0.91, 0.93, 0.94)
        pdf.rect(left, y - 8, right - left, 24, stroke=0, fill=1)
        pdf.setFillColorRGB(*NAVY)
        pdf.setFont(bold, 10)
        pdf.drawString(columns[0] + 8, y, "Item")
        pdf.drawRightString(columns[1] + 30, y, "Qty")
        pdf.drawRightString(columns[2] + 70, y, "Unit price")
        pdf.drawRightString(columns[3] - 8, y, "Amount")
        return y - 26

    y = table_head(y)
    pdf.setFont(regular, 10)
    for item in order.items.all():
        if y < 140:  # no room left: go on on a new page
            pdf.showPage()
            y = table_head(height - 60)
            pdf.setFont(regular, 10)
        pdf.setFillColorRGB(*NAVY)
        pdf.drawString(columns[0] + 8, y, _text(item.menu_item.name, has_bangla)[:45], **shaping)
        pdf.drawRightString(columns[1] + 30, y, str(item.quantity))
        pdf.drawRightString(columns[2] + 70, y, _money(item.unit_price))
        pdf.drawRightString(columns[3] - 8, y, _money(item.line_total))
        pdf.setStrokeColorRGB(0.85, 0.87, 0.89)
        pdf.line(left, y - 8, right, y - 8)
        y -= 24

    # Totals
    y -= 6
    for label_text, amount, is_total in (
        ("Subtotal", order.subtotal, False),
        ("Delivery fee", order.delivery_fee, False),
        ("Total", order.total, True),
    ):
        pdf.setFont(bold if is_total else regular, 12 if is_total else 10)
        pdf.drawRightString(columns[2] + 70, y, label_text)
        pdf.drawRightString(columns[3] - 8, y, _money(amount))
        y -= 18

    # Payment details
    y -= 20
    pdf.setFillColorRGB(*GREY)
    pdf.setFont(bold, 9)
    pdf.drawString(left, y, "PAYMENT")
    pdf.setFillColorRGB(*NAVY)
    pdf.setFont(regular, 10)
    method = "Online (SSLCommerz)" if order.payment_method == "sslcommerz" else order.get_payment_method_display()
    lines = [f"Method: {method}"]
    if order.transaction_id:
        lines.append(f"Transaction ID: {order.transaction_id}")
    if order.paid_at:
        lines.append("Paid at: " + timezone.localtime(order.paid_at).strftime("%d %B %Y, %I:%M %p"))
    elif order.payment_state == "due" and order.payment_method == "cod":
        lines.append("Please pay the total in cash when the food arrives.")
    for line in lines:
        y -= 14
        pdf.drawString(left, y, _text(line, has_bangla))

    # Footer
    pdf.setFillColorRGB(*GREY)
    pdf.setFont(regular, 9)
    pdf.drawCentredString(width / 2, 50, "Thank you for ordering from DineSmart. This invoice was made by the computer and needs no signature.")

    pdf.showPage()
    pdf.save()
    return buffer.getvalue()
