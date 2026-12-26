# CommerceHub — E-commerce Management Platform

A production-oriented e-commerce backend and web platform built with **Python 3.12+**, **Django 5**, **Django REST Framework**, **PostgreSQL 16**, **Docker Compose**, **Nginx**, and **Railway**.

Designed around strict server-side and database-level integrity: row-locked transactional inventory reservation, idempotent checkout and HMAC-verified webhooks, immutable order/address snapshots, RBAC authorization, real database-backed analytics, and zero-N+1 catalog APIs.

---

## Live Deployment

| Resource | URL / Details |
|---|---|
| **Hosting Provider** | **Railway** (Dockerized Gunicorn web + Celery Worker + Celery Beat + Managed PostgreSQL 16 + Managed Redis) |
| **Public Storefront URL** | https://web-production-fe295a07.up.railway.app/ |
| **Admin Dashboard URL** | https://web-production-fe295a07.up.railway.app/dashboard/ |
| **API Base URL** | https://web-production-fe295a07.up.railway.app/api/ |
| **Swagger / OpenAPI Docs URL** | https://web-production-fe295a07.up.railway.app/api/docs/ |
| **ReDoc URL** | https://web-production-fe295a07.up.railway.app/api/redoc/ |
| **Health Check URL** | https://web-production-fe295a07.up.railway.app/health/ |
| **Database Persistence** | Railway Managed PostgreSQL 16 attached to persistent volume `postgres-volume` (plus managed Redis on `redis-volume`) |

> Evaluator admin/customer credentials are shared privately in the submission message (never committed to this repository).

---

## 1. Project Overview, Assumptions & Tech Stack

### Interfaces
- **Customer Storefront (`/`)**: Search/filter/sort/paginate products, manage cart & coupons, check out with idempotency keys, pay via a simulated payment gateway (with webhook replay demo), track orders, and manage profile/addresses.
- **Admin Dashboard (`/dashboard/`)**: Live PostgreSQL KPIs, daily/monthly sales analytics, best-sellers, top categories, product & category management, inventory adjustments & immutable movement ledger, order state management, streaming CSV exports, coupons, payments/refunds, and customer management.
- **REST API (`/api/`) + Interactive OpenAPI/Swagger (`/api/docs/`)**: Suitable for web or mobile clients using JWT Bearer authentication (with refresh rotation & logout blacklisting) or secure session auth.

### Key Assumptions
1. **Pricing & Tax Rules**: Tax (`COMMERCE_TAX_RATE`, default `8%`) is applied on `(subtotal - discount)`. Shipping is `$10.00` flat, or free when `(subtotal - discount) >= $100.00`. All values are configurable via environment variables and computed strictly on the server.
2. **Inventory Reservation Window**: Stock is reserved during checkout for `COMMERCE_RESERVATION_TTL_MINUTES` (default `15` minutes). Expired reservations are reclaimed automatically on next checkout touching those products, via `python manage.py release_expired_reservations`, or via `POST /api/admin/inventory/release-expired/`.
3. **Soft Deactivation over Hard Deletion**: Deactivating products/categories sets `is_active=False` so catalog references remain intact, while `OrderItem` stores immutable snapshots (`product_sku`, `product_name`, `category_name`, `unit_price`) with `product=SET_NULL` so even hard removal cannot corrupt historical orders.
4. **Revenue Recognition**: Dashboard revenue and sales analytics count paid, active/fulfilled orders (`CONFIRMED`, `PROCESSING`, `SHIPPED`, `DELIVERED`), excluding `PENDING`, `CANCELLED`, `PAYMENT_FAILED`, and `REFUNDED`.

### Technology Choices
| Layer | Choice | Rationale |
|---|---|---|
| Language & Web | Python 3.12+, Django 5.2, DRF 3.16 | Mature ORM, transaction primitives, strong ecosystem |
| Auth | `djangorestframework-simplejwt` + Django Sessions | Stateless JWT (with token blacklist on logout) for APIs; secure sessions for web UI |
| Database | PostgreSQL 16 (`psycopg` v3) | Row-level locking (`SELECT ... FOR UPDATE`), `CheckConstraint`, partial `UniqueConstraint`, rich indexing |
| API Docs | `drf-spectacular` | OpenAPI 3.0 schema (`/api/schema/`), Swagger UI (`/api/docs/`), ReDoc (`/api/redoc/`) |
| Frontend | Django Templates + Tailwind CSS + HTMX | Fast, unified deployment with zero separate frontend build pipeline; all business rules stay in domain services |
| Runtime & Proxy | Gunicorn + WhiteNoise + Nginx | Production WSGI server, compressed static serving, reverse proxy with security headers |
| Testing | `pytest`, `pytest-django` | Isolated test database, query-count assertions, multithreaded concurrency tests |

---

## 2. Architecture & Database Diagrams

### System Architecture

```mermaid
flowchart LR
    Client["Web Browser / Mobile / API Client"] -->|HTTPS / HTTP| Proxy["Nginx / Railway Edge Proxy"]
    Proxy -->|/static/ & /media/| Static["WhiteNoise / Persistent Volume / S3-R2"]
    Proxy -->|HTTP| Gunicorn["Gunicorn WSGI Workers (Django + DRF)"]

    subgraph DjangoApps["Modular Django Domain Apps"]
        API["REST API Views + OpenAPI"]
        Web["Customer Storefront & Admin Dashboard"]
        Services["Domain Service Layer<br/>(Catalog, Inventory, Cart, Orders, Payments, Analytics)"]
        API --> Services
        Web --> Services
    end

    Gunicorn --> DjangoApps
    Services -->|transaction.atomic + FOR UPDATE| PG[("PostgreSQL 16<br/>Constraints, Indexes, ACID")]
    Gateway["Simulated Payment Gateway"] -->|HMAC-SHA256 Webhook| API
```

### Database ER Diagram

```mermaid
erDiagram
    User ||--o{ Address : owns
    User ||--o| Cart : has
    User ||--o{ Order : places
    User ||--o{ InventoryMovement : performs

    Category ||--o{ Category : subcategories
    Category ||--o{ Product : contains

    Product ||--|| Inventory : tracks
    Inventory ||--o{ InventoryMovement : logs
    Inventory ||--o{ StockReservation : holds

    Cart ||--o{ CartItem : contains
    Product ||--o{ CartItem : referenced_by
    Coupon ||--o{ Cart : applied_to
    Coupon ||--o{ Order : discounted

    Order ||--o{ OrderItem : snapshots
    Order ||--o{ OrderStatusHistory : audits
    Order ||--o{ StockReservation : reserves
    Order ||--o{ Payment : paid_by
    Payment ||--o{ Refund : refunded_by
    Payment ||--o{ WebhookEvent : receives
```

---

## 3. Local Setup & Docker Commands

### Option A: Docker Compose (Recommended — Mirrors Production)
Starts PostgreSQL 16 (persistent named volume), runs migrations in a controlled one-shot `migrate` service, launches Gunicorn (`web`), and exposes Nginx on port `8000`:

```bash
cp .env.example .env
docker compose up --build -d

# Optional: seed realistic demo catalog, coupons, and demo accounts
docker compose exec web python manage.py seed_demo

# Verify health
curl http://localhost:8000/health/
```

Open:
- Storefront: `http://localhost:8000/`
- Admin Dashboard: `http://localhost:8000/dashboard/`
- Swagger UI: `http://localhost:8000/api/docs/`
- Health Check: `http://localhost:8000/health/`

### Option B: Local Python Virtual Environment
```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# Linux / macOS:
source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env

# With PostgreSQL running (configure DATABASE_URL in .env), or quick local SQLite:
# USE_SQLITE=True
python manage.py migrate
python manage.py seed_demo
python manage.py runserver
```

### Environment Variables Reference
See [`.env.example`](.env.example) for the complete template (never commit `.env` or real secrets):

| Variable | Description | Default |
|---|---|---|
| `DJANGO_SECRET_KEY` | Cryptographic signing key (required in production) | dev placeholder |
| `DJANGO_DEBUG` | Enable debug mode (`False` in production) | `False` |
| `DJANGO_ALLOWED_HOSTS` | Comma-separated allowed hostnames | `localhost,127.0.0.1` |
| `CSRF_TRUSTED_ORIGINS` | Comma-separated HTTPS origins | `http://localhost:8000` |
| `DATABASE_URL` | PostgreSQL connection URI (auto-injected by Railway) | — |
| `JWT_ACCESS_TOKEN_MINUTES` | JWT access lifetime | `30` |
| `JWT_REFRESH_TOKEN_DAYS` | JWT refresh lifetime | `7` |
| `COMMERCE_TAX_RATE` | Sales tax decimal rate | `0.08` |
| `COMMERCE_SHIPPING_FLAT_RATE` | Flat shipping fee | `10.00` |
| `COMMERCE_FREE_SHIPPING_THRESHOLD` | Free shipping subtotal threshold | `100.00` |
| `COMMERCE_RESERVATION_TTL_MINUTES` | Checkout reservation hold duration | `15` |
| `PAYMENT_WEBHOOK_SECRET` | HMAC-SHA256 shared secret for webhook verification | dev placeholder |
| `USE_S3_MEDIA` | Enable S3 / Cloudflare R2 object storage for media | `False` |

---

## 4. API Documentation & Representative Usage

- **Interactive Swagger UI**: `/api/docs/`
- **ReDoc**: `/api/redoc/`
- **OpenAPI 3.0 Schema**: `/api/schema/`

### Core Endpoints
| Area | Endpoints |
|---|---|
| Health | `GET /health/`, `GET /api/health/` |
| Auth & Addresses | `POST /api/auth/register/`, `POST /api/auth/login/`, `POST /api/auth/logout/`, `POST /api/auth/token/refresh/`, `GET/PATCH /api/auth/profile/`, `POST /api/auth/change-password/`, `POST /api/auth/password-reset/`, `POST /api/auth/password-reset/confirm/`, `CRUD /api/auth/addresses/` |
| Catalog | `GET/POST /api/categories/`, `GET/POST/PATCH/DELETE /api/products/`, `POST /api/products/{id}/deactivate/` |
| Cart & Coupons | `GET /api/cart/`, `POST /api/cart/items/`, `PATCH/DELETE /api/cart/items/{id}/`, `POST /api/cart/apply-coupon/`, `POST /api/cart/remove-coupon/`, `CRUD /api/admin/coupons/` |
| Checkout & Orders | `POST /api/checkout/` (with `Idempotency-Key`), `GET /api/orders/`, `GET /api/orders/{id}/`, `POST /api/orders/{id}/cancel/`, `POST /api/orders/{id}/status/` |
| Payments & Webhooks | `GET /api/payments/`, `POST /api/payments/initiate/`, `POST /api/payments/{id}/simulate/`, `POST /api/payments/webhook/`, `POST /api/payments/{id}/refund/` |
| Admin Inventory | `GET /api/admin/inventory/`, `POST /api/admin/inventory/adjust/`, `GET /api/admin/inventory/low-stock/`, `GET /api/admin/inventory/movements/`, `POST /api/admin/inventory/release-expired/` |
| Dashboard & Reports | `GET /api/admin/dashboard/`, `GET /api/admin/reports/`, `GET /api/admin/reports/customers/`, `GET /api/admin/reports/orders/export/` |

### Example Flow (`curl`)
```bash
# 1. Login and capture access token
TOKEN=$(curl -s -X POST http://localhost:8000/api/auth/login/ \
  -H "Content-Type: application/json" \
  -d '{"email":"customer@commercehub.demo","password":"<PASSWORD>"}' | python -c "import sys,json; print(json.load(sys.stdin)['tokens']['access'])")

# 2. Browse catalog (filtered, sorted, paginated)
curl -s "http://localhost:8000/api/products/?in_stock=true&ordering=price&page_size=10"

# 3. Add item to cart & apply coupon
curl -s -X POST http://localhost:8000/api/cart/items/ \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"product_id": 1, "quantity": 1}'

curl -s -X POST http://localhost:8000/api/cart/apply-coupon/ \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"code": "WELCOME10"}'

# 4. Idempotent checkout (safe to retry with the same Idempotency-Key)
curl -s -X POST http://localhost:8000/api/checkout/ \
  -H "Authorization: Bearer $TOKEN" \
  -H "Idempotency-Key: chk-001-unique" \
  -H "Content-Type: application/json" \
  -d '{"shipping_address_id": 1}'

# 5. Initiate simulated payment
curl -s -X POST http://localhost:8000/api/payments/initiate/ \
  -H "Authorization: Bearer $TOKEN" \
  -H "Idempotency-Key: pay-001-unique" \
  -H "Content-Type: application/json" \
  -d '{"order_id": 1}'
```

---

## 5. Cloud Deployment on Railway

CommerceHub includes [`Dockerfile`](Dockerfile), [`railway.toml`](railway.toml), and [`Procfile`](Procfile) for one-step Railway deployment.

### Step-by-Step Railway Deployment
1. Push this repository to GitHub.
2. In **Railway**, create a new project -> **Add PostgreSQL** and **Add Redis** (managed persistent PostgreSQL + Redis broker for Celery & shared rate-limit cache; check Railway's current Hobby/Trial terms before relying on free credits).
3. Add a **Web Service** linked to your GitHub repo. Railway automatically detects `railway.toml` and builds from `Dockerfile`.
4. (Recommended) Add two companion services from the same repo for periodic inventory expiration:
   - **Celery Worker**: start command `celery -A config worker -l info --concurrency=2`
   - **Celery Beat**: start command `celery -A config beat -l info --schedule=/tmp/celerybeat-schedule`
5. Configure environment variables on the Web, Worker, and Beat services:
   - `DJANGO_ENV=production`
   - `DJANGO_DEBUG=False`
   - `DATABASE_URL=${{Postgres.DATABASE_URL}}`
   - `REDIS_URL=${{Redis.REDIS_URL}}`
   - `DJANGO_SECRET_KEY=<strong-random-64-char-secret>` (must be >= 50 chars, high entropy)
   - `PAYMENT_WEBHOOK_SECRET=<strong-random-webhook-secret>` (must be >= 32 chars)
   - `DJANGO_ALLOWED_HOSTS=<your-app>.up.railway.app`
   - `CSRF_TRUSTED_ORIGINS=https://<your-app>.up.railway.app`
   - `SECURE_SSL_REDIRECT=True`, `SESSION_COOKIE_SECURE=True`, `CSRF_COOKIE_SECURE=True`, `SECURE_HSTS_SECONDS=31536000`
   - `EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend`, `EMAIL_HOST`, `EMAIL_PORT=587`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS=True`, `DEFAULT_FROM_EMAIL=noreply@<your-domain>`
6. **Controlled Migrations**: `railway.toml` sets `preDeployCommand = ["python", "manage.py", "migrate", "--noinput"]` so migrations execute once per release before traffic shifts to new containers — never concurrently across Gunicorn workers.
7. **Health Checks**: Railway polls `/health/`, which verifies both WSGI responsiveness and `SELECT 1` against PostgreSQL.
8. **Static & Media Files**:
   - Static files are collected during the Docker image build and served via WhiteNoise (and Nginx in Docker Compose).
   - Because cloud container filesystems are ephemeral, set `USE_S3_MEDIA=True` along with S3 or Cloudflare R2 credentials (`AWS_STORAGE_BUCKET_NAME`, `AWS_S3_ENDPOINT_URL`, etc.) for durable user-uploaded product images in production.

### Database Persistence & Backups
- **Local Docker Compose**: Named volume `postgres_data` mounted to `/var/lib/postgresql/data`. Run manual backups with `docker compose exec db pg_dump -U commercehub commercehub > backup.sql`.
- **Railway Managed PostgreSQL**: Persistent disk-backed PostgreSQL instance managed independently from stateless app containers.

---

## 6. Key Engineering Decisions

### 6.1 Inventory Concurrency & Overselling Prevention
Two simultaneous checkouts competing for the last remaining unit are protected by **three defense-in-depth layers**:
1. **Deterministic Row-Level Locking**: `locked_inventories()` inside `transaction.atomic()` acquires PostgreSQL `SELECT ... FOR UPDATE` locks sorted in ascending `product_id` order. Sorting guarantees two overlapping multi-item carts cannot deadlock (eliminates AB-BA lock inversion).
2. **Conditional Atomic Update**: `Inventory.objects.filter(pk=inv.pk, on_hand__gte=F("reserved") + qty).update(reserved=F("reserved") + qty)` enforces availability atomically inside SQL.
3. **Database `CheckConstraint`s**: PostgreSQL enforces `on_hand >= 0`, `reserved >= 0`, and `reserved <= on_hand` at the schema level so overselling is structurally impossible.

Similarly, admin stock adjustments lock the exact same `Inventory` row and reject any reduction that would push `on_hand < reserved` while checkouts are in flight.

### 6.2 Exactly-Once Stock Release
`StockReservation` tracks per-order-item holds (`ACTIVE -> COMMITTED | RELEASED | EXPIRED`). `release_order_reservations()` locks reservation rows with `SELECT ... FOR UPDATE` filtered strictly to `status=ACTIVE`. Even if cancellation or a failed payment webhook fires twice concurrently, only the first call finds `ACTIVE` rows; subsequent calls return `0` with zero side effects.

### 6.3 Checkout, Webhook Idempotency & Payment–Order Consistency
- **Checkout**: `Order` defines a partial unique constraint `uq_order_customer_idempotency` on `(customer, idempotency_key)` plus a SHA-256 `idempotency_payload_hash`. Retrying with the same key and payload returns `200 OK` with `X-Idempotent-Replay: true`; reusing the key with a modified payload returns `409 Conflict`.
- **Webhooks**: `WebhookEvent.event_id` has a database `UNIQUE` constraint. Inside `transaction.atomic()`, the handler verifies HMAC-SHA256 (`hmac.compare_digest`), strictly validates the JSON schema and exact `amount` + `currency` match against the stored `Payment`, acquires locks in canonical order (`Order` before `Payment` to avoid deadlocks with `cancel_order`), and skips already-processed `event_id`s safely.
- **Paid-Order Cancellation**: Cancelling a `CONFIRMED` or `PROCESSING` order atomically restocks committed inventory AND automatically refunds the remaining unrefunded balance of any `SUCCEEDED`/`PARTIALLY_REFUNDED` payments (`Refund` created + `Payment.status = REFUNDED`), strictly once.
- **Late-Payment Compensation**: If a `payment.succeeded` webhook arrives after a reservation has expired (whether or not the expiry sweeper has run yet), after the order was cancelled/failed, or as a duplicate capture on an already-confirmed order, CommerceHub never confirms the order or oversells stock—instead, it releases any lingering expired holds, marks the order `CANCELLED` if still `PENDING`, and automatically issues a full compensation `Refund` (`Payment.status = REFUNDED`) with full `OrderStatusHistory` auditability.

### 6.4 Integrating a Real Provider (Stripe / Razorpay)
To swap the simulated gateway for **Stripe** or **Razorpay**:
1. **Payment Creation**: Replace `initiate_payment()`'s local record creation with `stripe.PaymentIntent.create(..., idempotency_key=key)` or `razorpay_client.order.create(...)`, storing the provider ID in `transaction_reference` and returning the `client_secret` / `order_id` to the frontend.
2. **Signature Verification & Replay Defense**: Verify `Stripe-Signature` (`stripe.Webhook.construct_event(raw_body, sig, endpoint_secret, tolerance=300)`) or `X-Razorpay-Signature` (HMAC-SHA256 over raw body). Reject stale timestamps (> 5 minutes) to block replay attacks.
3. **Webhook Retries & Fast ACKs**: Persist the verified `WebhookEvent` first (deduplicated by provider event ID), acknowledge `200 OK` quickly so Stripe/Razorpay don't time out and retry unnecessarily, and offload heavy post-payment tasks (invoices, emails) to Celery/Redis via `transaction.on_commit()`.

### 6.5 Query Optimization & Indexes
- **Product Listing (`GET /api/products/`)**: Uses `select_related("category", "inventory")`, lightweight `ProductListSerializer`, pagination (`PAGE_SIZE=20`, max `100`), and composite index `idx_prod_active_cat_price (is_active, category_id, price)` + `idx_prod_active_created (is_active, created_at DESC)`. Verified by `test_product_list_avoids_n_plus_1_queries` to execute at most **4 SQL queries** regardless of catalog size (even with thousands of records).
- **Reporting Indexes**:
  - `idx_order_status_created (status, created_at DESC)` accelerates dashboard revenue/status aggregations and date-range sales reports.
  - `idx_order_cust_created (customer_id, created_at DESC)` accelerates customer order history and lifetime spend queries.
  - `idx_order_item_prod_order` & `idx_order_item_cat_name` speed up best-selling products and top category rollups.
  - `idx_res_status_expires (status, expires_at)` makes expired-reservation sweeps an index-only range scan.
- **Streaming CSV Export**: Uses `.iterator(chunk_size=500)` + a Python generator (`stream_csv_rows`) + `StreamingHttpResponse` for `O(1)` memory overhead.

### 6.6 Production Security & Rate Limiting
- **Fail-Fast Production Validation (`config/security.py`)**: When `DJANGO_ENV=production` (`DEBUG=False`), startup refuses to boot with weak/placeholder `DJANGO_SECRET_KEY` (< 50 chars) or `PAYMENT_WEBHOOK_SECRET` (< 32 chars), wildcard `ALLOWED_HOSTS`, non-HTTPS `CSRF_TRUSTED_ORIGINS`, disabled HTTPS cookies/HSTS (`SECURE_HSTS_SECONDS < 31536000`), wildcard CORS, or console/dummy email backends.
- **API Rate Limiting**: DRF throttling protects anonymous (`120/min`) and authenticated (`300/min`) traffic globally, with stricter scoped limits on login (`10/min`), registration (`10/hour`), and password reset (`5/hour`), backed by Redis in multi-worker production deployments.

### 6.7 Automated Reservation Expiry (Celery + Celery Beat + Redis)
- `apps.inventory.tasks.release_expired_reservations_task` runs periodically via **Celery Beat** (default every `60s`, configurable via `COMMERCE_RESERVATION_CLEANUP_INTERVAL_SECONDS`) with automatic exponential-backoff retries on transient DB errors, complemented by opportunistic release on checkout and the `manage.py release_expired_reservations` CLI command.

---

## 7. Automated Testing

Run the full automated suite from a clean environment (uses an isolated test database, never touches production data):

```bash
# Quick run using isolated SQLite test DB
USE_SQLITE=True pytest

# Or against PostgreSQL (e.g., inside Docker Compose)
docker compose exec web pytest
```

Coverage includes:
- Authentication, JWT refresh blacklisting, account deactivation, RBAC, and cross-customer isolation
- Product/SKU uniqueness, negative price rejection, category cycle prevention, filtering, and N+1 query budget assertions
- Server-side cart pricing, coupon validity/caps/usage limits
- Checkout idempotency, payload conflict detection, immutable price/address snapshots, atomic rollback on mid-checkout server error
- Multithreaded concurrent checkout on the last unit in stock (zero overselling), exact-once release on duplicate cancellation, admin adjustment constraints during active holds, reservation expiry
- HMAC webhook signature verification, duplicate webhook idempotency, partial & full refunds
- Dashboard KPIs, sales analytics, streaming CSV export, OpenAPI schema, and web RBAC

---

## 8. Known Limitations, Trade-offs & Future Improvements
1. **Offset vs. Keyset Pagination**: Page-number pagination (`PageNumberPagination`) is simple for UIs, but at 100k+ products deep offsets (`OFFSET 50000`) degrade; migrating public listings to cursor/keyset pagination + PostgreSQL full-text `GIN` (`SearchVector`) indexes would scale catalog search to millions of rows.
2. **Catalog & KPI Caching**: Redis is already wired for Celery and DRF throttling; adding short-TTL Redis caching for public catalog pages and dashboard KPI summaries would further reduce primary PostgreSQL read load under traffic spikes.
3. **Read Replicas & Async Outbox**: At higher write throughput, routing analytics/CSV exports to a PostgreSQL read replica and emitting transactional outbox events for emails/fulfillment webhooks would isolate checkout latency from reporting queries.
