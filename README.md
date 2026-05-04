# Trading Scanner App (V3)

A full-featured Flask web application for a professional trading scanner platform. V3 brings AI-powered blog generation, contextual free cover images, Markdown rendering, real blog post pages, a 3-agent fundamental analysis pipeline, and OANDA live market data — all built on a clean modular Flask blueprint architecture.

---

## What's New in V3

### AI Blog Generation
- Admin can auto-generate complete blog posts with a single click
- **Author-Only Mode**: enter only the author name — the AI agent independently picks the topic, category, title, excerpt, sections, and read time
- **Topic Mode**: supply a topic and the AI builds the full structured post around it
- LLM powered via any OpenAI-compatible endpoint (configurable via env vars)

### Blog Post Detail Pages
- Every blog post has its own URL: `/blog/<id>`
- "Read More" links navigate correctly to individual post pages (no more `href="#"` jump-to-top)

### Markdown Rendering
- AI-generated content is stored as Markdown and rendered as clean HTML on display
- Supports headings (`##`, `###`), ordered/unordered lists, **bold**, and *italic* — no external library required

### Contextual Free Cover Images
- Each blog post automatically gets a relevant cover image sourced via **Wikimedia Commons** (free/open-licensed)
- Images are scored by relevance to the post's title, category, and content keywords
- Only `.jpg`, `.jpeg`, `.png`, `.webp` files are accepted (PDFs and audio are filtered out)
- Falls back to **LoremFlickr** with contextual tags when no suitable Wikimedia image is found
- Image source attribution is displayed on every post

### OANDA Live Scanner
- Real-time forex candle data from OANDA when credentials are set
- Falls back to simulated data gracefully if OANDA is unavailable
- Dashboard shows market open/closed status and next transition time

### 3-Agent Fundamental Analysis Pipeline
- Triggered from the dashboard **View** button per instrument
- **Web Search Agent**: fetches latest news and sentiment via Serper API
- **Analysis Agent**: summarises sentiment using a Hugging Face LLM
- **Decision Agent**: combines technical direction with web sentiment → returns BUY / SELL / HOLD with reasoning

---

## Tech Stack

- Python 3.13
- Flask 3
- Flask-SQLAlchemy
- Flask-Login
- Flask-WTF / WTForms
- SQLite
- Bootstrap 5 + Bootstrap Icons
- OpenAI-compatible LLM API (blog generation)
- Wikimedia Commons API (free images)
- LoremFlickr (contextual image fallback)
- OANDA v20 REST API (live scanner data)
- Serper API + Hugging Face LLM (fundamental analysis)

---

## Project Structure

```
app/
  __init__.py
  models.py
  forms.py
  routes.py
  scanner_service.py
  templates/
    base.html
    home.html
    about.html
    blog.html
    blog_post.html        ← individual post detail page (V3)
    contact.html
    dashboard.html
    login.html
    register.html
    admin/
      dashboard.html
      blog_form.html
  static/
    css/
    js/
instance/
  trading_scanner.db
requirements.txt
run.py
init_admin.py
.env
```

---

## Local Setup

```powershell
cd d:\Agentic_AI_apps\trading_scanner_app_full_ai_agentic_v3
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
.\.venv\Scripts\python.exe init_admin.py
.\.venv\Scripts\python.exe run.py
```

App runs at: **http://localhost:5000**

Before running, copy `.env.example` to `.env` and fill in your credentials (see Environment Variables below).

---

## Admin Access (Development Seed)

Created by `init_admin.py`:

| Field    | Value                        |
|----------|------------------------------|
| Email    | admin@tradingscanner.com     |
| Password | SecurePass123                |

---

## Key Routes

### Public
| Route          | Description              |
|----------------|--------------------------|
| `/`            | Home page                |
| `/about`       | About page               |
| `/blog`        | Blog listing             |
| `/blog/<id>`   | Individual blog post     |
| `/contact`     | Contact page             |

### Auth
| Route             | Description    |
|-------------------|----------------|
| `/auth/register`  | Register       |
| `/auth/login`     | Login          |
| `/auth/logout`    | Logout         |

### App (login required)
| Route                         | Description                      |
|-------------------------------|----------------------------------|
| `/dashboard`                  | Trading scanner dashboard        |
| `/api/scanner`                | Scanner data (JSON)              |
| `/api/scanner/<symbol>/view`  | 3-agent fundamental analysis     |

### Admin (admin role required)
| Route                      | Description           |
|----------------------------|-----------------------|
| `/admin`                   | Admin dashboard       |
| `/admin/blog/add`          | Create blog post      |
| `/admin/blog/<id>/edit`    | Edit blog post        |
| `/admin/blog/<id>/delete`  | Delete blog post      |

### API
| Route                         | Description                        |
|-------------------------------|------------------------------------|
| `/api/admin/blog/generate`    | AI blog generation endpoint (POST) |

---

## Environment Variables

### Flask / General
```
SECRET_KEY=your_secret_key
```

### AI Blog Generation (OpenAI-compatible)
```
BLOG_LLM_API_KEY=your_api_key
BLOG_LLM_BASE_URL=https://api.openai.com/v1   # or any compatible endpoint
BLOG_LLM_MODEL=gpt-4o-mini
```
`OPENAI_API_KEY` is used as a fallback if `BLOG_LLM_API_KEY` is not set.

### OANDA Live Scanner
```
OANDA_API_TOKEN=your_api_token
OANDA_ACCOUNT_ID=your_account_id
OANDA_ENV=practice
OANDA_INSTRUMENTS=EUR_USD,GBP_USD,USD_JPY,AUD_USD,USD_CAD
OANDA_GRANULARITY=M5
MIN_TRADE_PIPS=15
```

### Fundamental Analysis Agent
```
SERPER_API_KEY=your_serper_api_key
HF_TOKEN=your_huggingface_token
HF_REPO_ID=keeprich/forex-transformer-trading-pre-prod
HF_LLM_MODEL=mistralai/Mistral-7B-Instruct-v0.3
FUNDAMENTAL_CACHE_SECONDS=600
```

---

## Notes

- The scanner falls back to simulated data if OANDA credentials are missing or temporarily unavailable.
- Blog content is stored as Markdown in SQLite and rendered to HTML on the post detail page.
- Cover images are fetched live per request from Wikimedia Commons; no images are stored in the database.
- The SQLite database is intended for development/testing. For production, swap in PostgreSQL or MySQL via the `SQLALCHEMY_DATABASE_URI` env var.

---

## License

Internal project / private use unless you add an explicit license file.
