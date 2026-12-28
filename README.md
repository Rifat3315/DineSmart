# 🍽️ DineSmart — Restaurant Management & Online Ordering System

DineSmart is a full-stack web application for a Bangladeshi restaurant, built as a
Software Engineering course project. It combines online food ordering, conflict-free
table reservations, a staff management dashboard, customer reviews, and an AI-powered
chatbot assistant.

---

## 📋 Table of Contents
1. [Features](#-features)
2. [Tech Stack](#-tech-stack)
3. [System Architecture](#-system-architecture)
4. [Project Structure](#-project-structure)
5. [Setup Instructions](#-setup-instructions)
6. [Going live on PythonAnywhere](#-going-live-on-pythonanywhere)
7. [Default Accounts & Demo Data](#-default-accounts--demo-data)
8. [Key Design Decisions](#-key-design-decisions)

---

## ✨ Features

### Customer-facing
- Browse menu with category filter & search; see how many portions are left ("Only 3 left")
- Add to cart (never more than is in stock), checkout with SSLCommerz online payment or Cash on Delivery
- Real-time order status tracking (Pending → Preparing → Ready → Delivered)
- Table reservation with **conflict-free booking** (two customers can never double-book
  the same table & time slot)
- Plan a special event (birthday, corporate...): pick a package and see the price at once,
  pay a 30% advance online within 24 hours of the confirmed price; cancelling more than
  24 hours before the event returns 15% of the advance
- Leave star ratings + comments on delivered dishes
- AI chatbot (bilingual Bangla/English) that answers questions using **live** menu,
  order, and reservation data — not made-up answers
- Register / Login / Forgot Password (email-based reset)

### Staff-facing
- Separate staff login (`/staff/login/`) with email, independent from the customer-facing site
- Call customers about event requests (only an admin can set the price, which asks the customer for the advance)
- Set the stock of each dish; the open menu pages update within 30 seconds
- See the menu, mark dishes as sold out / available and change their stock (only an admin can add, edit or delete dishes)
- Change the event packages and their prices
- Accept or reject incoming orders
- Advance orders through Preparing → Ready → Delivered
- Confirm or reject table reservation requests
- Customers automatically receive an email notification on every status change

### Admin (Django Admin Panel)
- Separate admin login (`/admin/`) with email; staff accounts cannot enter
- Manage users and decide who is staff
- Full CRUD on menu items, categories, tables, orders, reservations, reviews
- Pick which dishes come first in "Popular Dishes"; best sellers fill the rest automatically
- Upload real dish photos directly from the admin panel

---

## 🛠️ Tech Stack

| Layer | Technology |
|---|---|
| Frontend | HTML5, CSS3 (custom design system), Bootstrap 5, vanilla JavaScript, Django Templates |
| Backend | Python 3, Django 4.2 (LTS) |
| Database | MySQL (via XAMPP), connected using PyMySQL |
| AI Chatbot | Groq API (openai/gpt-oss-20b model) with a lightweight Retrieval-Augmented Generation (RAG) approach |
| Auth | Django's built-in authentication system |
| Email | Gmail SMTP (order, booking, reminder and password reset emails) |
| Image handling | Pillow (for uploaded menu item photos) |

---

## 🏗️ System Architecture

```
┌─────────────────┐        renders/AJAX        ┌──────────────────┐
│   Frontend       │ ◄────────────────────────► │   Backend         │
│  (Django          │   Django Views + Forms      │  (Django Views,   │
│   Templates,      │   fetch() for chatbot &     │   URLs, Models)   │
│   Bootstrap, JS)   │   staff actions             │                    │
└─────────────────┘                              └─────────┬─────────┘
                                                              │ Django ORM
                                                              ▼
                                                   ┌──────────────────┐
                                                   │   MySQL Database  │
                                                   │  (via XAMPP)       │
                                                   │  Users, MenuItem,  │
                                                   │  Order, Reservation│
                                                   │  Review, etc.      │
                                                   └──────────────────┘

                          ┌──────────────────────┐
                          │   Groq AI (external)  │
                          │  Called from a Django  │
                          │  view; the view first   │
                          │  pulls live data from    │
                          │  MySQL to ground the      │
                          │  answer (RAG).            │
                          └──────────────────────┘
```

**How the three tiers connect:**
- **Frontend ↔ Backend:** Django templates are rendered server-side with data passed
  from views (`render(request, 'menu.html', {'items': items})`). Dynamic interactions
  (add to cart, chatbot, staff actions) use `fetch()` / form POSTs to Django view endpoints
  that return JSON or redirect.
- **Backend ↔ Database:** Django's ORM (`core/models.py`) maps Python classes directly
  to MySQL tables — no raw SQL needed. Table booking uses `select_for_update()` inside
  `transaction.atomic()` blocks, combined with a unique database constraint (cancelled bookings free the slot),
  to make double-booking impossible even under concurrent requests.
- **Backend ↔ AI:** The chatbot endpoint (`/chatbot/ask/`) queries the database for
  live menu/order/reservation data, builds a context string, and sends it alongside the
  user's question to the Groq API — this is the "Retrieval-Augmented Generation" pattern.

---

## 📁 Project Structure

```
dinesmart/
├── manage.py
├── requirements.txt
├── .env.example              # copy to .env and add your GROQ_API_KEY
├── dinesmart_project/         # Django project settings
│   ├── settings.py
│   ├── urls.py
│   └── __init__.py            # PyMySQL + Python 3.14 compatibility patches
├── core/                      # main Django app
│   ├── models.py              # Category, MenuItem, Order, Reservation, Review, etc.
│   ├── views.py                # all page logic
│   ├── urls.py
│   ├── admin.py
│   ├── chatbot.py              # RAG logic for the AI assistant
│   └── management/commands/
│       └── seed_demo_data.py   # populates sample menu items & tables
└── frontend/
    ├── templates/               # all HTML pages
    └── static/
        ├── css/style.css        # design system (CSS variables/tokens)
        └── js/main.js
```

---

## 🚀 Setup Instructions

### Prerequisites
- Python 3.x installed
- [XAMPP](https://www.apachefriends.org/) installed (for MySQL)
- A free [Groq API key](https://console.groq.com/keys) (for the chatbot)

### 1. Start MySQL
Open XAMPP Control Panel → Start **Apache** and **MySQL**.

### 2. Create the database
Go to `http://localhost/phpmyadmin` → click **New** → create a database named
exactly `dinesmart_db`.

### 3. Set up the Python environment
```bash
cd dinesmart
python -m venv venv
source venv/Scripts/activate      # Windows Git Bash
# venv\Scripts\activate           # Windows CMD
pip install -r requirements.txt
```

### 4. Fill in the .env file
```bash
cp .env.example .env
```
Open `.env` in a text editor and fill in at least:
```
GROQ_API_KEY=gsk_your_real_key_here
SECRET_KEY=your_own_secret_key
DEBUG=1
```
Make a secret key with:
```bash
python -c "from django.core.management.utils import get_random_secret_key as k; print(k())"
```
The project does not start without `SECRET_KEY`. Use `DEBUG=1` only on your own
computer, never on the online server.

For online payment, make a free SSLCommerz sandbox (test) account at
https://developer.sslcommerz.com/registration/ and add its store ID and password
to the same file:
```
SSLCOMMERZ_STORE_ID=your_store_id
SSLCOMMERZ_STORE_PASSWORD=your_store_password
SSLCOMMERZ_SANDBOX=1
```
Without these, the payment page runs in a clearly marked demo mode.

### 5. Run migrations & seed sample data
```bash
python manage.py migrate
python manage.py seed_demo_data
python manage.py createsuperuser
```

### 6. Run the server
```bash
python manage.py runserver
```
Visit **http://127.0.0.1:8000/**

---

## 🌐 Going live on PythonAnywhere

The site runs at `https://<username>.pythonanywhere.com` with SQLite
(free accounts have no MySQL).

1. In a **Bash console**: get the code, make a virtualenv and install:
   ```bash
   git clone <github-repo-url> dinesmart
   mkvirtualenv --python=python3.12 dinesmart-venv
   cd dinesmart && pip install -r requirements.txt
   ```
2. Create `.env` (Files tab) with `SECRET_KEY`, `GROQ_API_KEY`, `CRON_SECRET`,
   the email and SSLCommerz values, and:
   ```
   DINESMART_USE_SQLITE=1
   ALLOWED_HOSTS=<username>.pythonanywhere.com
   SITE_URL=https://<username>.pythonanywhere.com
   ```
   Leave `DEBUG` out.
3. Set up the database and static files:
   ```bash
   python manage.py migrate
   python manage.py collectstatic --noinput
   python manage.py createsuperuser
   python manage.py seed_demo_data
   ```
4. **Web** tab → *Add a new web app* → *Manual configuration* → Python 3.12.
   Set the virtualenv to `/home/<username>/.virtualenvs/dinesmart-venv`, map
   `/static/` → `/home/<username>/dinesmart/staticfiles` and `/media/` →
   `/home/<username>/dinesmart/media`, turn on **Force HTTPS**, and put this
   in the WSGI file:
   ```python
   import os, sys
   sys.path.insert(0, '/home/<username>/dinesmart')
   os.environ['DJANGO_SETTINGS_MODULE'] = 'dinesmart_project.settings'
   from django.core.wsgi import get_wsgi_application
   application = get_wsgi_application()
   ```
   Then press **Reload**.
5. **Booking checker** (reminders, "Are you here?" emails, no-show cancel):
   on the laptop `runserver` runs it by itself. Online, make a free job at
   https://cron-job.org that opens every 5 minutes:
   `https://<username>.pythonanywhere.com/tasks/check-reservations/<CRON_SECRET>/`
6. A free web app stops after one month: press **Run until 1 month from
   today** on the Web tab before then.

After a code change: `git pull`, then `migrate` and `collectstatic` if needed,
then **Reload**.

---

## 👤 Default Accounts & Demo Data

- **Superuser** — whatever you set with `createsuperuser`. Use it to log into:
  - `/admin/` — full Django admin panel
  - `/staff/login/` — the custom staff dashboard (same credentials)
- **Staff account** — made by the admin in `/admin/` → Users → Add user: fill in the email and
  tick **Staff status**. It can only open the staff dashboard, not `/admin/`.
- **Demo data** — `seed_demo_data` creates 9 menu items across 5 categories and 4
  restaurant tables, ready to browse/order/book immediately.
- **Customer accounts** — anyone can self-register via `/register/`.

---

## 🔑 Key Design Decisions

- **Django 4.2 (not the newest version)** was chosen specifically because XAMPP's
  bundled MariaDB (10.4) doesn't meet the minimum version required by Django 5.1+.
- **PyMySQL instead of mysqlclient** — avoids requiring a C compiler / Visual Studio
  Build Tools on Windows, since PyMySQL is pure Python.
- **Direct Groq SDK instead of full LangChain** — fewer dependencies, same RAG
  approach (retrieve live DB data → augment the prompt → generate an answer).
- **Secrets in `.env`, not in code** — the secret key, Gmail password and API keys
  are never committed to git.
