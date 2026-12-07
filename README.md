---
title: Punching Automation
emoji: 👊
colorFrom: purple
colorTo: indigo
sdk: docker
pinned: false
---

<div align="center">

# 👊 Punching Automation v2.0

**AI-powered motor insurance policy extraction and Google Sheets recording portal.**

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Flask](https://img.shields.io/badge/Flask-Backend-000000?logo=flask&logoColor=white)](https://flask.palletsprojects.com/)
[![Groq](https://img.shields.io/badge/Groq-LLM%20Extraction-F55036)](https://groq.com/)
[![Google Sheets](https://img.shields.io/badge/Google%20Sheets-Sync-34A853?logo=googlesheets&logoColor=white)](https://docs.gspread.org/)
[![Docker](https://img.shields.io/badge/Docker-Ready-2496ED?logo=docker&logoColor=white)](./Dockerfile)

[Features](#-features) • [Workflow](#-how-it-works) • [Quick Start](#-quick-start-local-development) • [Configuration](#-configuration) • [Docker Deployment](#-docker-deployment) • [Schema & API](#-record-schema--api)

</div>

---

## 📖 Overview

**Punching Automation** streamlines motor insurance back-office data entry ("punching"). Upload a policy PDF, select an associate and commission split, and let the extraction pipeline parse insurer, vehicle, and premium figures into an interactive review table—ready to punch directly into Google Sheets.

### ✨ Features

- **📄 Smart PDF Extraction**: Combines `pypdf` with a per-page `pdfplumber` fallback and keyword-based page scoring to prioritize schedule and premium pages within LLM token limits.
- **🤖 Groq LLM + Rule-Based Safety Net**: Extracts structured JSON using Groq models (with automatic model fallback, prompt-size trimming, and rate-limit retries) backed by regex heuristics and mathematical reconciliation (`OD + TP = Net Premium`, `Net + Tax = Total`).
- **👥 Searchable Associate Directory**: Filter across **298 associates** by code or name, with quick-select commission chips (`5%`–`25%` received, `2%`–`15%` given), live net-margin calculation, and automatic payable commission computation.
- **💳 Payment Status Tracking**: One-click selection for `C2P-DONE`, `C2P-PENDING`, `MONTHLY-PENDING`, and `MONTHLY-DONE`.
- **✏️ Inline Review & Editing**: Inspect 5 highlight KPI cards (`Client Name`, `Company`, `Registration`, `Total Premium`, `Payable Comm.`), click any cell in the extracted table to adjust values, or copy the record before saving.
- **📊 Direct Google Sheets Sync**: Appends verified entries to the `Punching` spreadsheet (auto-creating header rows on an empty sheet).
- **🔐 Session Auth & Theme Support**: Email/password login protecting data actions, optional **Keep me signed in** (up to 30 days), and persisted Dark/Light mode.

---

## 🔄 How It Works

```mermaid
flowchart LR
    A[Upload Policy PDF] --> B[Page Scoring & Text Extraction]
    B --> C[Groq LLM JSON Extraction]
    C --> D[Regex Fallback & Math Reconciliation]
    D --> E[Review & Edit Table in UI]
    E --> F[Punch to Google Sheets]
```

1. **Sign in** to unlock extraction and sheet-punching actions.
2. **Upload** a motor insurance policy PDF (drag-and-drop or file picker).
3. **Select the Associate** from the searchable dropdown.
4. **Enter Commission %** (*Commission received* and *Commission given to associate*).
5. **Choose Payment Status** (`C2P-DONE`, `C2P-PENDING`, `MONTHLY-PENDING`, or `MONTHLY-DONE`).
6. Click **Extract & Record Entry** — the backend extracts text, runs Groq AI + regex validation, and displays the editable record.
7. Review or tweak any cell, then click **Punch to Google Sheets** to append the row.

---

## 🚀 Quick Start (Local Development)

### Prerequisites

- **Python 3.11+**
- A **Groq API key** (`GROQ_API_KEY`)
- A **Google Cloud Service Account** JSON key with Google Sheets & Google Drive APIs enabled, shared with your target **`Punching`** Google Sheet

### Run Locally

```powershell
# 1. Install dependencies
python -m pip install -r requirements.txt

# 2. Configure environment variables (see Configuration below)
#    Create a .env file and place credentials.json in the project root

# 3. Start the Flask server
python app.py
```

Open **[http://localhost:7860](http://localhost:7860)** in your browser.

> [!NOTE]
> Temporary uploaded PDFs are saved to `uploads/` during extraction and automatically deleted immediately afterward.

---

## 🔧 Configuration

Local settings are loaded from `.env` (git-ignored) and `credentials.json` in the project root. For Docker or hosted environments (such as Hugging Face Spaces), supply these as runtime environment variables:

| Variable | Required | Description |
| :--- | :---: | :--- |
| `GROQ_API_KEY` | Yes* | Groq API key for LLM policy extraction (*falls back to regex parser if missing or unavailable). |
| `GOOGLE_CREDENTIALS` | Yes* | Full Service Account JSON string (*alternative to mounting a local `credentials.json` file). |
| `PUNCH_LOGIN_EMAIL` | Recommended | Email address allowed to sign in to the portal. Override the local default in production. |
| `PUNCH_LOGIN_PASSWORD` | Recommended | Password for portal sign-in. Override the local default in production. |
| `FLASK_SECRET_KEY` | Recommended | Secret key for signing Flask session cookies (auto-generated into `.flask_secret` locally if unset). |
| `SESSION_COOKIE_SECURE` | Production | Set to `true` when serving over HTTPS (defaults to `false`). |

> [!IMPORTANT]
> **Session Lifetime**: Sign-in sessions expire when the browser closes unless **Keep me signed in** is checked, which persists the session for up to **30 days**.

> [!WARNING]
> `.env`, `.flask_secret`, `credentials.json`, `test.py`, `uploads/`, `model_cache/`, and `stitch_reference/` are excluded from both Git (`.gitignore`) and Docker builds (`.dockerignore`). Never commit secrets or credential files.

---

## 🐳 Docker Deployment

The included [`Dockerfile`](./Dockerfile) builds a `python:3.11-slim` image running **Gunicorn** on port `7860`.

```bash
# Build the image
docker build -t punching-automation .

# Run the container with runtime secrets
docker run -d \
  -p 7860:7860 \
  -e FLASK_SECRET_KEY="your-random-secret" \
  -e PUNCH_LOGIN_EMAIL="you@example.com" \
  -e PUNCH_LOGIN_PASSWORD="your-strong-password" \
  -e GROQ_API_KEY="gsk_..." \
  -e GOOGLE_CREDENTIALS='{"type":"service_account",...}' \
  -e SESSION_COOKIE_SECURE="true" \
  --name punching-automation \
  punching-automation
```

---

## 📁 Project Structure

```text
.
├── app.py              # Flask server, auth, PDF extraction, Groq LLM & Sheets integration
├── index.html          # Single-page UI (Tailwind CSS, dark/light theme, editable review table)
├── logo.jpg            # Application logo & favicon
├── requirements.txt    # Python dependencies
├── Dockerfile          # Container definition (Gunicorn on port 7860)
├── .dockerignore       # Excludes local secrets, caches, and uploads from builds
└── .gitignore          # Excludes local secrets, credentials, and temporary files
```

---

## 📋 Record Schema & API

<details>
<summary><strong>Google Sheets Columns (22 fields appended per punched policy)</strong></summary>

| # | Column | Source / Description |
| :-: | :--- | :--- |
| 1 | `Policy issue Date` | Extracted policy issue / invoice date |
| 2 | `client name` | Insured / proposer full name |
| 3 | `Registration no.` | Vehicle registration number (or `NEW`) |
| 4 | `Vehicle info` | Vehicle classification (Car, Bike, Commercial, etc.) |
| 5 | `Policy Type` | `COMPREHENSIVE`, `TP`, or `OD` |
| 6 | `Fuel` | `PETROL`, `DIESEL`, `CNG`, `ELECTRIC`, `HYBRID`, or `LPG` |
| 7 | `GVW/Seating capacity` | Seating capacity or gross vehicle weight |
| 8 | `Company` | Standardized insurer name (e.g., `Digit`, `HDFC ERGO`, `ICICI Lombard`) |
| 9 | `online/offline` | Editable field (defaults to `To be filled`) |
| 10 | `broker` | Partner / broker (e.g., `POLICYBAZAAR`, `INSURANCE DEKHO`, `DIRECT`) |
| 11 | `OD Premium` | Net Own Damage premium |
| 12 | `TP Amount` | Net Third Party / Liability premium |
| 13 | `Total Tax` | Total GST / IGST amount |
| 14 | `Total Amount` | Gross final premium payable |
| 15 | `Commission premium` | Net premium before tax (`OD + TP`) |
| 16 | `Commision Recieved` | Entered commission received percentage |
| 17 | `Commission given` | Entered commission given to associate percentage |
| 18 | `Commission amount payable` | Computed as `Commission premium × (Commission given / 100)` |
| 19 | `Associate` | Selected associate code & name |
| 20 | `MONTHLY/C2P` | Parsed payment mode (`C2P` or `MONTHLY`) |
| 21 | `PAYMENT ` | Parsed payment status (`DONE` or `PENDING`) |
| 22 | `Remarks` | Editable remarks field |

</details>

<details>
<summary><strong>Flask HTTP Endpoints</strong></summary>

| Method | Endpoint | Auth Required | Purpose |
| :--- | :--- | :---: | :--- |
| `GET` | `/` | No | Serves the web interface (`index.html`) |
| `GET` | `/auth/status` | No | Returns current authentication state and session email |
| `POST` | `/auth/login` | No | Validates credentials and sets session cookie (`remember` = 30 days) |
| `POST` | `/auth/logout` | No | Clears the active session |
| `POST` | `/submit` | Yes | Accepts PDF + form inputs, runs extraction & returns tabular JSON |
| `POST` | `/punch` | Yes | Appends the reviewed JSON record to the `Punching` Google Sheet |

</details>
