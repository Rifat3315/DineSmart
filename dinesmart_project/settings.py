"""DineSmart settings. Secret values (keys, passwords) come from the .env file."""

from pathlib import Path
import os
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

# Read the .env file (see .env.example)
load_dotenv(BASE_DIR / '.env')

GROQ_API_KEY = os.environ.get('GROQ_API_KEY', '')


# Secret values come from the .env file (see .env.example), never from code.
SECRET_KEY = os.environ.get('SECRET_KEY', '')
if not SECRET_KEY:
    # A plain error: Django's own ImproperlyConfigured is hidden by manage.py
    raise RuntimeError(
        "SECRET_KEY is missing. Add it to the .env file (see .env.example)."
    )

# DEBUG shows detailed error pages. Put DEBUG=1 in .env on your own laptop
# only; the online server leaves it out, so DEBUG is off there.
DEBUG = os.environ.get('DEBUG', '0') == '1'

# Secret part of the link that runs the booking checker online (see README)
CRON_SECRET = os.environ.get('CRON_SECRET', '')

# The online address comes from .env, e.g. ALLOWED_HOSTS=yourname.pythonanywhere.com
ALLOWED_HOSTS = ['localhost', '127.0.0.1'] + [
    host.strip() for host in os.environ.get('ALLOWED_HOSTS', '').split(',') if host.strip()
]


# Application definition

INSTALLED_APPS = [
    'dinesmart_project.apps.DineSmartAdminConfig',  # django.contrib.admin with our own login
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'core',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',

    'whitenoise.middleware.WhiteNoiseMiddleware',

    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'dinesmart_project.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'frontend' / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'core.context_processors.cart_count',
            ],
        },
    },
]

WSGI_APPLICATION = 'dinesmart_project.wsgi.application'


# Database

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'db.sqlite3',
    }
}

# ---------------------------------------------------------------
# MySQL (XAMPP) — the real database for this project.
#
# Setup (one time):
# 1. Open XAMPP Control Panel, start Apache + MySQL.
# 2. Go to http://localhost/phpmyadmin and create a database
#    named exactly:  dinesmart_db
# 3. Run:  pip install pymysql
#    (pymysql is a pure-Python MySQL driver — no C compiler needed,
#    which is why we use it instead of mysqlclient on Windows)
#
# MySQL is used by default. To fall back to SQLite for quick local
# testing without XAMPP running, set:  DINESMART_USE_SQLITE=1
# ---------------------------------------------------------------
if os.environ.get('DINESMART_USE_SQLITE') != '1':
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.mysql',
            'NAME': 'dinesmart_db',
            'USER': 'root',
            'PASSWORD': '',        # default XAMPP MySQL root password is empty
            'HOST': 'localhost',
            'PORT': '3306',
            'OPTIONS': {
                'charset': 'utf8mb4',
            },
        }
    }


# Password validation

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]


# Internationalization

LANGUAGE_CODE = 'en-us'

TIME_ZONE = 'Asia/Dhaka'

USE_I18N = True

USE_TZ = True


# Static files (CSS, JavaScript, Images)

STATIC_URL = 'static/'

STATICFILES_DIRS = [
    BASE_DIR / 'frontend' / 'static'
]

STATIC_ROOT = BASE_DIR / 'staticfiles'

STATICFILES_STORAGE = (
    'whitenoise.storage.CompressedManifestStaticFilesStorage'
)

MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

# ---------------------------------------------------------------
# Email (Gmail SMTP): order, booking and password reset emails.
# The Gmail address and its app password are in .env.
# SEND_EMAILS=0 in .env (or no Gmail password) turns Gmail off: the emails
# are then only printed in the terminal, e.g. while testing.
# ---------------------------------------------------------------
EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'

EMAIL_HOST = 'smtp.gmail.com'
EMAIL_PORT = 587
EMAIL_USE_TLS = True
EMAIL_TIMEOUT = 20  # seconds; don't keep the customer waiting if Gmail is slow

EMAIL_HOST_USER = os.environ.get('EMAIL_HOST_USER')
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD')
if os.environ.get('SEND_EMAILS', '1') == '0' or not (EMAIL_HOST_USER and EMAIL_HOST_PASSWORD):
    EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'

DEFAULT_FROM_EMAIL = os.environ.get(
    'DEFAULT_FROM_EMAIL',
    'DineSmart <no-reply@dinesmart.example>'
)

SITE_URL = os.environ.get(
    'SITE_URL',
    'http://127.0.0.1:8000'
)

# The online site uses https: trust forms posted from it, and let the
# hosting proxy tell Django that the visitor came over https.
CSRF_TRUSTED_ORIGINS = [SITE_URL] if SITE_URL.startswith('https://') else []
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# Where @login_required sends visitors who are not logged in
LOGIN_URL = 'login'

# ---------------------------------------------------------------
# SSLCommerz payment gateway — keys go in the .env file.
# Free sandbox (test) account: https://developer.sslcommerz.com/registration/
# Set SSLCOMMERZ_SANDBOX=0 only with a real, live merchant account.
# ---------------------------------------------------------------
SSLCOMMERZ_STORE_ID = os.environ.get('SSLCOMMERZ_STORE_ID', '')
SSLCOMMERZ_STORE_PASSWORD = os.environ.get('SSLCOMMERZ_STORE_PASSWORD', '')
SSLCOMMERZ_SANDBOX = os.environ.get('SSLCOMMERZ_SANDBOX', '1') != '0'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'


# ===============================================================
# BUSINESS RULES — every limit, time and charge is in this one place.
# Change a number here and restart the server; no other file changes.
# ===============================================================

# ---- Charges (Tk) ----
DELIVERY_FEE = 40

# ---- Cart and stock ----
DEFAULT_STOCK = 50          # a new dish starts with this many portions
CART_MAX_PER_ITEM = 50      # most of one dish per order, when its stock is unlimited
STOCK_REFRESH_SECONDS = 30  # open menu pages check the stock again this often

# ---- How many things a page shows ----
POPULAR_DISHES_ON_HOME = 8
REVIEWS_ON_HOME = 6
MENU_ITEMS_PER_PAGE = 20
REVIEWS_PER_PAGE = 12
ORDERS_PER_PAGE = 10        # My Profile
RECENT_ITEMS = 5            # Order Tracking and "My Recent Bookings"

# ---- Table booking ----
BOOKING_SLOTS = [           # (start, end), 24-hour clock
    ('12:00', '14:00'),
    ('14:00', '16:00'),
    ('16:00', '18:00'),
    ('18:00', '20:00'),
    ('20:00', '22:00'),
    ('22:00', '23:00'),
]
PARTY_SIZES = [2, 4, 6, 8]  # the last one is shown as "8+"
MAX_BOOKINGS_PER_DAY = 2    # per customer
ADMIN_ITEMS_PER_PAGE = 20   # rows per page in every admin list (/admin/)
ARRIVAL_REPLY_MINUTES = 10  # no answer to "Are you here?" -> booking cancelled
REMINDER_MINUTES_BEFORE = 60  # reminder email this long before a booking starts

# ---- AI chatbot ----
CHATBOT_MAX_LENGTH = 500     # longest question, in characters
CHATBOT_MAX_MESSAGES = 10    # questions one person can send ...
CHATBOT_LIMIT_MINUTES = 1    # ... in this many minutes

# ---- Special events ----
EVENT_MIN_GUESTS = 8        # smaller groups book a normal table
EVENT_MAX_GUESTS = 300
EVENT_NOTICE_DAYS = 3       # the kitchen needs time to prepare
EVENT_MIN_HOURS = 2         # shortest event
EVENT_FIRST_HOUR = 12       # earliest start: 12 PM
EVENT_LAST_HOUR = 20        # latest start: 8 PM
EVENT_CLOSING_HOUR = 23     # everything ends by 11 PM
EVENT_MAX_OPEN_REQUESTS = 3 # per customer, against spam
EVENT_ADVANCE_PERCENT = 30  # paid online after the admin sets the price
EVENT_ADVANCE_HOURS = 24    # not paid in time -> request cancelled
EVENT_REFUND_PERCENT = 15   # of the advance, when cancelled early enough ...
EVENT_REFUND_HOURS = 24     # ... i.e. more than this many hours before the event

# ---- Files from the internet ----
# "python manage.py download_offline_files" saves a copy of each one in
# frontend/static/, so the site still looks right without internet.
# Until a copy exists, the online link is used.
ONLINE_FILES = {
    'vendor/bootstrap.min.css': 'https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css',
    'vendor/bootstrap.bundle.min.js': 'https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js',
    'img/home/hero.jpg': 'https://img.p.mapq.st/?q=75&url=https%3A%2F%2Fmedia-cdn.tripadvisor.com%2Fmedia%2Fphoto-o%2F1c%2Fa3%2F6c%2F4e%2Fstandard-cozy-seating.jpg&w=3840',
    'img/home/kacchi.jpg': 'https://encrypted-tbn0.gstatic.com/images?q=tbn:ANd9GcSElfTNKdFzp5Yo-TAatm32Mu8mwna9jlIOMMtqLFicuBWJYz6mjDaVTVc&s=10',
    'img/home/online-order.jpg': 'https://img.magnific.com/free-photo/people-taking-photos-food_23-2149303524.jpg?semt=ais_hybrid&w=740&q=80',
    'img/home/table-booking.jpg': 'https://plus.unsplash.com/premium_photo-1726768851067-0e8223af8c67?q=80&w=797&auto=format&fit=crop&ixlib=rb-4.1.0&ixid=M3wxMjA3fDB8MHxwaG90by1wYWdlfHx8fGVufDB8fHx8fA%3D%3D',
    'img/home/special-events.jpg': 'https://plus.unsplash.com/premium_photo-1664474653221-8412b8dfca3e?q=80&w=869&auto=format&fit=crop&ixlib=rb-4.1.0&ixid=M3wxMjA3fDB8MHxwaG90by1wYWdlfHx8fGVufDB8fHx8fA%3D%3D',
}
