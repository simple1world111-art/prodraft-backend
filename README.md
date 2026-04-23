# Prodraft Backend

A FastAPI backend for an AI image/video generation platform. Provides authentication,
credits & subscription billing (Stripe + PayPal), AWS S3/SQS pipelines, age-screening,
anti-crawler middleware, daily tasks, achievements, leaderboards, referral/commission
systems, admin tools and more.

## Features

- **Auth & Users** — JWT auth, registration, profile, follow system (`auth.py`, `crud.py`)
- **Credits & Billing** — Credits ledger with expiry, Stripe & PayPal subscriptions,
  one-off bundles, intro coupons (`credits.py`, `stripe_utils.py`, `paypal_utils.py`)
- **AI Generation Pipeline** — S3 uploads + SQS queues for image / video / video-to-video
  jobs (`aws_utils.py`, `crud.py`, `download.py`)
- **Age Guard** — Pluggable age-screening (noop / stub / InsightFace / AWS Rekognition)
  for image & video frame sampling (`age_guard.py`)
- **Anti-Crawler** — Sliding-window rate limiting + behavioral bans (`anti_crawler.py`)
- **Engagement** — Daily tasks, achievements, spin-wheel, online-time gifts,
  promotions, referral leaderboard, explore vote leaderboard, commission program
- **Admin** — Comprehensive admin endpoints for users, posts, payments, refunds,
  announcements, analytics (`admin.py`)
- **GeoIP** — Country detection via MaxMind GeoLite2 (`geo.py`)
- **Migrations** — Standalone scripts (`backend/migrate_*.py`) to evolve the schema

## Project layout

```
backend/
├── main.py                 # FastAPI app entrypoint
├── database.py             # SQLAlchemy engine/session
├── models.py               # ORM models
├── schemas.py              # Pydantic schemas
├── crud.py                 # Core business logic
├── auth.py                 # JWT auth helpers
├── admin.py                # Admin endpoints
├── credits.py              # Credit ledger
├── stripe_utils.py         # Stripe integration
├── paypal_utils.py         # PayPal integration
├── aws_utils.py            # S3 / SQS / SES helpers
├── age_guard.py            # Age screening
├── anti_crawler.py         # Rate limiting middleware
├── chat.py                 # Chat endpoints
├── daily_task.py           # Daily tasks
├── achievement.py          # Achievements
├── spin.py                 # Spin wheel
├── promotion.py            # Promotions
├── commission.py           # Affiliate commission
├── download.py             # Watermarked download flow
├── announcement.py         # Site-wide announcements
├── explore_vote_leaderboard.py
├── referral_leaderboard.py
├── online_gift.py
├── incentive.py
├── geo.py                  # GeoIP
├── find_open_frame.py
├── migrate_*.py            # One-off migration scripts
└── tests/
    └── test_age_guard.py
requirements.txt
.env.example
```

## Setup

```bash
# 1. Clone
git clone https://github.com/<your-org>/prodraft-backend.git
cd prodraft-backend

# 2. Python env
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install python-dotenv  # required by database.py

# 3. Configure environment
cp .env.example .env
# Edit .env and fill in real secrets (DB URL, AWS, Stripe, PayPal, SMTP, ...)

# 4. (Optional) GeoIP
# Download GeoLite2-Country.mmdb from https://www.maxmind.com/ and place under backend/

# 5. Run
uvicorn backend.main:app --host 0.0.0.0 --port 8000 --reload
```

API docs are auto-generated at `http://localhost:8000/docs`.

## Database migrations

Migration scripts live in `backend/` as `migrate_*.py`. Run them individually with:

```bash
python -m backend.migrate_credit_expiry
```

Each script reads `DATABASE_URL` from the environment.

## Tests

```bash
pip install pytest
pytest backend/tests
```

## Configuration reference

See [.env.example](.env.example) for the full list of supported environment variables,
grouped by subsystem (Core / Database / AWS / Email / Stripe / PayPal / Credits /
Anti-Crawler / Age Guard / GeoIP).

## Security notes

- **Never commit `.env`** or any file containing real API keys, database
  credentials, or tokens. The `.gitignore` already excludes `.env`, `*.pem`,
  `*.key`, `*.db`, `*.sqlite*` and `*.mmdb`.
- Replace the default `SECRET_KEY` in production.
- Run behind HTTPS and a reverse proxy (e.g. nginx).
- Review `anti_crawler.py` thresholds for your traffic profile.

## License

MIT — see [LICENSE](LICENSE).
