import os
import re
import json
import time
import secrets
import traceback
from datetime import timedelta
import pandas as pd
from flask import request, Flask, jsonify, send_from_directory, session
from flask_cors import CORS
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from dotenv import load_dotenv
from pypdf import PdfReader
import pdfplumber
from groq import Groq
import gspread
from google.oauth2.service_account import Credentials

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOADS_DIR = os.path.join(BASE_DIR, 'uploads')
os.makedirs(UPLOADS_DIR, exist_ok=True)

# Load environment variables (.env file if present in BASE_DIR)
load_dotenv(os.path.join(BASE_DIR, '.env'))


def _get_or_create_secret_key():
    env_key = os.environ.get('FLASK_SECRET_KEY', '').strip()
    if env_key:
        return env_key
    secret_file = os.path.join(BASE_DIR, '.flask_secret')
    try:
        if os.path.exists(secret_file):
            with open(secret_file, 'r', encoding='utf-8') as f:
                saved = f.read().strip()
                if saved:
                    return saved
        generated = secrets.token_urlsafe(48)
        with open(secret_file, 'w', encoding='utf-8') as f:
            f.write(generated)
        return generated
    except Exception:
        return secrets.token_urlsafe(48)


SESSION_COOKIE_SECURE = os.environ.get('SESSION_COOKIE_SECURE', 'false').strip().lower() == 'true'
SESSION_COOKIE_SAMESITE = 'None' if SESSION_COOKIE_SECURE else 'Lax'

app = Flask(__name__)
CORS(app, supports_credentials=True)
app.secret_key = _get_or_create_secret_key()
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE=SESSION_COOKIE_SAMESITE,
    SESSION_COOKIE_SECURE=SESSION_COOKIE_SECURE,
    SESSION_COOKIE_PARTITIONED=SESSION_COOKIE_SECURE,
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
)

LOGIN_EMAIL = os.environ.get('PUNCH_LOGIN_EMAIL', 'yatee3001@gmail.com').strip().lower()
LOGIN_PASSWORD = os.environ.get('PUNCH_LOGIN_PASSWORD', 'dev@3108')
_AUTH_TOKEN_SALT = 'punch-auth-token'


def _get_token_serializer():
    return URLSafeTimedSerializer(app.secret_key, salt=_AUTH_TOKEN_SALT)


def _create_auth_token(email, remember):
    return _get_token_serializer().dumps({'email': email, 'remember': bool(remember)})


def _verify_auth_token(token):
    if not token:
        return False, '', False
    try:
        # First verify signature without age limit to read the remember flag,
        # then enforce 30-day lifetime for remembered sessions or 12h otherwise.
        data = _get_token_serializer().loads(token, max_age=30 * 86400)
        remember = bool(data.get('remember'))
        max_age = (30 * 86400) if remember else (12 * 3600)
        data = _get_token_serializer().loads(token, max_age=max_age)
        email = str(data.get('email', '')).strip().lower()
        if email and email == LOGIN_EMAIL:
            return True, email, remember
    except (BadSignature, SignatureExpired, Exception):
        pass
    return False, '', False


def _get_authenticated_identity():
    if session.get('authenticated'):
        return True, session.get('email', ''), bool(session.permanent)
    auth_header = request.headers.get('Authorization', '')
    if auth_header.lower().startswith('bearer '):
        token = auth_header[7:].strip()
        return _verify_auth_token(token)
    return False, '', False


@app.before_request
def require_login_for_data_actions():
    if request.endpoint in {'submit', 'punch'} and not _get_authenticated_identity()[0]:
        return jsonify({'status': 'error', 'message': 'Please sign in to continue.'}), 401


@app.after_request
def add_auth_cache_headers(response):
    if request.endpoint in {'auth_status', 'auth_login', 'auth_logout'}:
        response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
        response.headers['Pragma'] = 'no-cache'
    return response


@app.route('/auth/status', methods=['GET'])
def auth_status():
    authenticated, email, remember = _get_authenticated_identity()
    return jsonify({
        'authenticated': authenticated,
        'email': email if authenticated else '',
        'remember': remember if authenticated else False,
    })


@app.route('/auth/login', methods=['POST'])
def auth_login():
    data = request.get_json(silent=True) or {}
    email = str(data.get('email', '')).strip().lower()
    password = str(data.get('password', ''))
    if not LOGIN_EMAIL or not LOGIN_PASSWORD:
        return jsonify({'status': 'error', 'message': 'Login is not configured on this installation.'}), 503
    if email != LOGIN_EMAIL or password != LOGIN_PASSWORD:
        return jsonify({'status': 'error', 'message': 'Email or password is incorrect.'}), 401
    remember = bool(data.get('remember'))
    session.clear()
    session['authenticated'] = True
    session['email'] = LOGIN_EMAIL
    session.permanent = remember
    token = _create_auth_token(LOGIN_EMAIL, remember)
    return jsonify({'status': 'ok', 'email': LOGIN_EMAIL, 'remember': remember, 'token': token})


@app.route('/auth/logout', methods=['POST'])
def auth_logout():
    session.clear()
    return jsonify({'status': 'ok'})

GROQ_API_KEY = os.environ.get('GROQ_API_KEY')
# If GROQ_API_KEY is not in env, check test.py fallback in BASE_DIR
test_py_path = os.path.join(BASE_DIR, 'test.py')
if not GROQ_API_KEY and os.path.exists(test_py_path):
    try:
        with open(test_py_path, 'r', encoding='utf-8') as f:
            match = re.search(r'api_key=["\'](gsk_[a-zA-Z0-9]+)["\']', f.read())
            if match:
                GROQ_API_KEY = match.group(1)
    except Exception:
        pass


@app.route('/')
def home():
    return send_from_directory(BASE_DIR, 'index.html')


@app.route('/logo.jpg')
@app.route('/favicon.ico')
def serve_logo():
    return send_from_directory(BASE_DIR, 'logo.jpg')


def extract_policy_text(pdf_path, max_chars=18000):
    """
    Intelligently extracts textual content from PDF:
    - Uses pypdf with pdfplumber fallback per page.
    - Prioritizes pages that contain financial / schedule keywords.
    - Caps total output at max_chars (~5 500 tokens) to stay within
      Groq free-tier TPM limits (8 000 tokens prompt + response).
    """
    reader = PdfReader(pdf_path)
    total_pages = len(reader.pages)

    # ── Score every page for relevance ──────────────────────────────
    high_kw = ['premium', 'net premium', 'total premium', 'od premium',
               'liability premium', 'tax', 'igst', 'cgst', 'gross premium',
               'final premium', 'invoice']
    med_kw  = ['schedule', 'registration', 'insured', 'policy no',
               'certificate', 'vehicle', 'make', 'model']

    page_texts = []
    with pdfplumber.open(pdf_path) as plum_pdf:
        for idx in range(total_pages):
            page_text = ""
            try:
                page_text = reader.pages[idx].extract_text() or ""
            except Exception:
                pass
            if len(page_text.strip()) < 50 and idx < len(plum_pdf.pages):
                try:
                    page_text = plum_pdf.pages[idx].extract_text() or ""
                except Exception:
                    pass
            page_texts.append(page_text)

    scored = []
    for idx, txt in enumerate(page_texts):
        low = txt.lower()
        score = 0
        if any(k in low for k in high_kw):
            score += 10
        if any(k in low for k in med_kw):
            score += 5
        if idx < 3:            # first 3 pages always high priority
            score += 8
        elif idx < 6:
            score += 3
        scored.append((score, idx))

    # Sort by score descending, keep original order among ties
    scored.sort(key=lambda x: (-x[0], x[1]))

    # ── Build output respecting the char budget ────────────────────
    selected_indices = []
    total_len = 0
    for _score, idx in scored:
        txt = page_texts[idx].strip()
        if not txt:
            continue
        entry = f"--- PAGE {idx+1} ---\n{txt}"
        if total_len + len(entry) > max_chars:
            # Try to squeeze a truncated version of this page
            remaining = max_chars - total_len - 30   # 30 for header
            if remaining > 200:
                entry = f"--- PAGE {idx+1} ---\n{txt[:remaining]}"
                selected_indices.append((idx, entry))
            break
        selected_indices.append((idx, entry))
        total_len += len(entry) + 2  # +2 for \n\n join

    # Re-sort by page order so the LLM sees pages sequentially
    selected_indices.sort(key=lambda x: x[0])
    return "\n\n".join(entry for _, entry in selected_indices)


def clean_num(val):
    """Sanitizes currency and numeric strings into float."""
    if val is None:
        return 0.0
    s = str(val).replace('₹', '').replace('Rs.', '').replace(',', '').strip()
    match = re.search(r'[-+]?\d*\.?\d+', s)
    return float(match.group()) if match else 0.0


def rule_based_extract(text):
    """
    Heuristic rule-based extractor to validate and provide robust fallbacks.
    Also extracts financial figures via regex as a safety net.
    """
    hints = {}

    # 1. Registration Number (standard Indian vehicle formats)
    reg_matches = re.findall(r'\b([A-Z]{2}[-\s]?[0-9]{1,2}[-\s]?[A-Z]{1,3}[-\s]?[0-9]{4})\b', text)
    if reg_matches:
        hints['registration_no'] = reg_matches[0].replace(' ', '')

    # 2. Company Detection (most-specific patterns first to avoid false matches)
    companies = [
        ('HDFC ERGO', 'HDFC ERGO'),
        ('Future Generali', 'Future Generali'),
        ('Go Digit', 'Digit'),
        ('Digit Private Car', 'Digit'),
        ('Digit General Insurance', 'Digit'),
        ('ICICI Lombard', 'ICICI Lombard'),
        ('Bajaj Allianz', 'Bajaj Allianz'),
        ('Tata AIG', 'Tata AIG'),
        ('SBI General', 'SBI General'),
        ('New India Assurance', 'New India Assurance'),
        ('Oriental Insurance', 'Oriental Insurance'),
        ('National Insurance', 'National Insurance'),
        ('United India', 'United India'),
        ('Reliance General', 'Reliance General'),
        ('IFFCO Tokio', 'IFFCO Tokio'),
        ('Royal Sundaram', 'Royal Sundaram'),
        ('Universal Sompo', 'Universal Sompo'),
        ('Cholamandalam', 'Cholamandalam'),
        ('Kotak General', 'Kotak General'),
        ('Magma HDI', 'Magma HDI'),
        ('Zuno', 'Zuno'),
        ('Acko', 'Acko')
    ]
    for pattern, name in companies:
        if re.search(r'\b' + re.escape(pattern) + r'\b', text, re.IGNORECASE):
            hints['company'] = name
            break

    # 3. Broker Detection
    brokers = [
        ('POLICYBAZAAR', 'POLICYBAZAAR'),
        ('PBPARTNERS', 'POLICYBAZAAR'),
        ('INSURANCE DEKHO', 'INSURANCE DEKHO'),
        ('GIRNAR', 'INSURANCE DEKHO'),
        ('TURTLEMINT', 'TURTLEMINT'),
        ('RENEWBUY', 'RENEWBUY'),
        ('COVERFOX', 'COVERFOX'),
        ('PAYTM', 'PAYTM'),
        ('SHALINI PATHAK', 'SHALINI PATHAK'),
        ('KOMAL', 'KOMAL')
    ]
    for pattern, name in brokers:
        if re.search(r'\b' + re.escape(pattern) + r'\b', text, re.IGNORECASE):
            hints['broker'] = name
            break

    # 4. Fuel Detection
    fuel_match = re.search(r'Fuel\s*(?:Type)?\s*[:\-]?\s*([A-Za-z]+)', text, re.IGNORECASE)
    if fuel_match:
        f_val = fuel_match.group(1).upper()
        if f_val in ['PETROL', 'DIESEL', 'CNG', 'ELECTRIC', 'HYBRID', 'LPG']:
            hints['fuel'] = f_val
    if 'fuel' not in hints:
        for f in ['PETROL', 'DIESEL', 'CNG', 'ELECTRIC']:
            if re.search(r'\b' + f + r'\b', text, re.IGNORECASE):
                hints['fuel'] = f
                break

    # 5. Seating Capacity
    seat_match = re.search(r'(?:Seating\s*Capacity|Seats)\s*[:\-]?\s*(\d+)', text, re.IGNORECASE)
    if seat_match:
        hints['seating_capacity_or_gvw'] = seat_match.group(1).strip()

    # 6. Dates
    date_matches = re.findall(r'\b(\d{1,2}[-/][A-Za-z]{3}[-/]\d{4}|\d{1,2}[-/]\d{1,2}[-/]\d{4})\b', text)
    if date_matches:
        hints['policy_issue_date'] = date_matches[0]

    # 7. Financial Fallbacks via Regex
    NUM_PAT = r'([0-9]{1,3}(?:,[0-9]{2,3})*(?:\.[0-9]{1,2})?)'

    # Total Amount / Final / Gross Premium
    for pat in [r'Final\s*Premium\s*\(`?\)?\s*' + NUM_PAT,
                r'Total\s*Premium\s*\(rounded\s*off\)\s*' + NUM_PAT,
                r'Total\s*Premium\s*' + NUM_PAT,
                r'Gross\s*Premium\s*' + NUM_PAT]:
        m = re.search(pat, text, re.IGNORECASE)
        if m and clean_num(m.group(1)) > 100:
            hints['total_amount'] = clean_num(m.group(1))
            break

    # Net / Commission Premium
    for pat in [r'Net\s*Premium\s*\(`?\)?\s*' + NUM_PAT,
                r'Total\s*Annual\s*Premium\s*\(A\+B\)\s*' + NUM_PAT,
                r'Total\s*Annual\s*Premium\s*' + NUM_PAT,
                r'Total\s*Package\s*Premium\s*\(a\+b\)\s*' + NUM_PAT,
                r'Total\s*Package\s*Premium\s*' + NUM_PAT,
                r'Premium\s*before\s*tax\s*' + NUM_PAT]:
        m = re.search(pat, text, re.IGNORECASE)
        if m and clean_num(m.group(1)) > 50:
            hints['commission_premium'] = clean_num(m.group(1))
            break

    # Total Tax / GST
    for pat in [r'Goods\s*and\s*Service\s*Tax\s*' + NUM_PAT,
                r'IGST\s*@\s*18%\s*=?\s*\(`?\)?\s*' + NUM_PAT,
                r'Integrated\s*Tax\s*18%?\s*' + NUM_PAT,
                r'Total\s*Tax\s*' + NUM_PAT]:
        m = re.search(pat, text, re.IGNORECASE)
        if m and clean_num(m.group(1)) > 0:
            hints['total_tax'] = clean_num(m.group(1))
            break

    # OD Premium
    for pat in [r'Net\s*Own\s*Damage\s*Premium\s*\(a\)\s*' + NUM_PAT,
                r'Total\s*Own\s*Damage\s*Premium\s*\(A\)\s*(?:\(rounded\s*off\))?\s*' + NUM_PAT,
                r'Total\s*Own\s*Damage\s*Premium\s*' + NUM_PAT,
                r'Net\s*Own\s*Damage\s*Premium\s*' + NUM_PAT,
                r'Basic\s*Own\s*Damage\s*:?\s*' + NUM_PAT]:
        m = re.search(pat, text, re.IGNORECASE)
        if m and clean_num(m.group(1)) > 0:
            hints['od_premium'] = clean_num(m.group(1))
            break

    # TP / Liability Premium
    for pat in [r'Net\s*Liability\s*Premium\s*\(b\)\s*' + NUM_PAT,
                r'Total\s*Liability\s*Premium\s*\(B\)\s*' + NUM_PAT,
                r'Total\s*Liability\s*Premium\s*' + NUM_PAT,
                r'Net\s*Liability\s*Premium\s*' + NUM_PAT,
                r'Basic\s*Third.?Party\s*Liability\s*:?\s*' + NUM_PAT]:
        m = re.search(pat, text, re.IGNORECASE)
        if m and clean_num(m.group(1)) > 0:
            hints['tp_premium'] = clean_num(m.group(1))
            break

    # Insured Name
    name_match = re.search(r'(?:Name\s*of\s*Insured(?:\s*/\s*Proposer)?|Name|Insured\s*Name)\s*[:\-]?\s*([A-Z\s]{4,35})(?:\s*Address|\s*Vehicle|\s*Tel|\s*Mobile|\n|$)', text, re.IGNORECASE)
    if name_match:
        cand = name_match.group(1).strip()
        if len(cand) > 3 and not any(k in cand.upper() for k in ['POLICY', 'DIGIT', 'INSURANCE', 'LIMITED']):
            hints['client_name'] = cand

    return hints


EXTRACTION_PROMPT = """You are an expert insurance document analyzer for Indian motor vehicle insurance policies.
Analyze the provided insurance policy document text and extract all required key details into a single valid JSON object.

Follow these strict extraction and domain guidelines:
1. "company": Standard insurer name (e.g., "Digit", "HDFC ERGO", "Future Generali", "ICICI Lombard", "Bajaj Allianz", "Tata AIG", "SBI General", "New India Assurance", "Reliance General", "Oriental Insurance", etc.).
2. "policy_issue_date": The date the policy was issued/printed/invoiced in format DD/MM/YYYY or as shown in document (e.g. month/date/year 02/10/2026, 12/04/2025). Do NOT use the future policy expiry date.
3. "client_name": Full name of the insured / policyholder / proposer (e.g., "RAMESH CHANDRA TAILOR", "MR PAWAN KUMAR JAIN").
4. "registration_no": Vehicle registration number (e.g., "GJ09BG8711", "DL-03-CCR-6520", "DL-10-CN-1514", "DL-01-CAC-4769"). If brand new or unregistered, reply "NEW".
5. "vehicle_info": Include vehicle classification like Car/Bike/Scooter/Commercial.
6. "policy_type": Strict policy type. Reply ONLY "COMPREHENSIVE", "TP", or "OD".
   - If policy covers both Own Damage and Third Party / Liability: "COMPREHENSIVE".
   - If policy covers ONLY Third Party / Liability (OD is 0): "TP".
   - If policy covers ONLY Standalone Own Damage (TP is 0): "OD".
7. "fuel": Vehicle fuel type. Reply strictly one of: "PETROL", "DIESEL", "CNG", "ELECTRIC", "HYBRID".
8. "seating_capacity_or_gvw": Seating capacity (e.g., "5", "4", "2") for cars/bikes, or GVW (e.g. "2500 kg") for commercial vehicles. If not specified, "To be filled".
9. "online_offline": Payment or issuance mode. Reply "Online" if paid/issued online or via portal/PB, or "Offline" if cheque/cash. Default to "Online".
10. "broker": Partner / Intermediary / Broker Name (e.g., "POLICYBAZAAR", "INSURANCE DEKHO", "TURTLEMINT", "RENEWBUY", "KOMAL", "SHALINI PATHAK", "DIRECT").
11. "od_premium": Net Own Damage premium after NCB and discounts. Return ONLY numeric digits (e.g. 25162, 35109, or 0 if none).
12. "tp_premium": Net Third Party / Liability premium including PA covers and legal liabilities. Return ONLY numeric digits (e.g. 3466, 8272, or 8277).
13. "total_tax": Total GST / Tax amount (IGST or CGST+SGST). Return ONLY numeric digits (e.g. 623.88, 6018, or 7809.42).
14. "total_amount": Final gross premium payable including tax. Return ONLY numeric digits (e.g. 4089.88, 39452, or 51195).
15. "commission_premium": Net premium before tax (Total Amount minus Total Tax, or OD Premium plus TP Premium). Return ONLY numeric digits (e.g. 3466, 33434, or 43386).

Verify mathematical consistency:
- od_premium + tp_premium should equal commission_premium.
- commission_premium + total_tax should equal total_amount.

Return ONLY a valid JSON object matching this schema:
{{
  "company": "...",
  "policy_issue_date": "...",
  "client_name": "...",
  "registration_no": "...",
  "vehicle_info": "...",
  "policy_type": "...",
  "fuel": "...",
  "seating_capacity_or_gvw": "...",
  "online_offline": "...",
  "broker": "...",
  "od_premium": 0,
  "tp_premium": 0,
  "total_tax": 0,
  "total_amount": 0,
  "commission_premium": 0
}}

Document Content:
\"\"\"
{document_text}
\"\"\"
"""


def parse_llm_json(response_content):
    """Parses JSON safely from LLM output, stripping any markdown wrappers."""
    if not response_content:
        return {}
    text = response_content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
        text = text.strip()

    try:
        return json.loads(text)
    except Exception:
        match = re.search(r"(\{.*\})", text, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(1))
            except Exception:
                pass
    return {}


def get_available_groq_models(client):
    """Dynamically queries the Groq account to find which models are active."""
    preferred_order = [
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
        "qwen/qwen3.8-27b",
        "llama-3.3-70b-versatile",
        "llama-3.1-8b-instant"
    ]
    try:
        remote_models = [m.id for m in client.models.list().data]
        valid_models = [m for m in preferred_order if m in remote_models]
        if valid_models:
            return valid_models
        # If none of preferred matched, return all available chat models
        return [m for m in remote_models if 'whisper' not in m and 'guard' not in m]
    except Exception as e:
        print(f"Warning: Could not fetch Groq models ({e}), using default candidates.")
        return preferred_order


def call_groq_llm(document_text, api_key):
    """
    Invokes Groq LLM with full context in a single call.
    Uses native JSON mode for 100% strict JSON extraction.
    If the prompt is too large (413), automatically truncates and retries.
    """
    if not api_key:
        print("Warning: GROQ_API_KEY is not set.")
        return {}

    try:
        client = Groq(api_key=api_key)
        models_to_try = get_available_groq_models(client)
        print(f"[Groq LLM] Active models available on this account: {models_to_try}")
    except Exception as e:
        print(f"Error initializing Groq client: {e}")
        return {}

    # Try with progressively shorter text if we hit token limits
    text_variants = [document_text]
    if len(document_text) > 14000:
        text_variants.append(document_text[:14000])
    if len(document_text) > 10000:
        text_variants.append(document_text[:10000])
    text_variants.append(document_text[:7000])

    last_error = None
    for doc_text in text_variants:
        prompt = EXTRACTION_PROMPT.format(document_text=doc_text)
        for model in models_to_try:
            for attempt in range(2):
                try:
                    print(f"[Groq LLM] Trying {model} (attempt {attempt+1}, text {len(doc_text)} chars)")
                    chat_completion = client.chat.completions.create(
                        model=model,
                        messages=[{"role": "user", "content": prompt}],
                        temperature=0.0,
                        response_format={"type": "json_object"}
                    )
                    raw_content = chat_completion.choices[0].message.content
                    extracted = parse_llm_json(raw_content)
                    if extracted and isinstance(extracted, dict) and len(extracted) >= 5:
                        print(f"[Groq LLM] Success with {model} ({len(doc_text)} chars)")
                        return extracted
                except Exception as e:
                    last_error = e
                    err_str = str(e).lower()
                    print(f"[Groq LLM] Error with {model}: {e}")
                    if "413" in err_str or "request too large" in err_str:
                        # Skip remaining models with this text size, try shorter
                        break
                    elif "rate_limit" in err_str or "429" in err_str:
                        time.sleep(2 * (attempt + 1))
                    else:
                        break
            else:
                continue  # inner loop didn't break → try next model
            break  # inner loop broke (413) → break model loop, try shorter text

    print(f"Warning: All Groq LLM attempts failed ({last_error}). Falling back to rule-based parser.")
    return {}


def post_process_and_validate(data, text, associate, cr, cg, payment):
    """
    Cross-validates, normalizes, and reconciles financial & vehicle fields.
    Merges LLM extraction with rule-based heuristics to guarantee no zeros.
    """
    hints = rule_based_extract(text)

    # 1. Registration Number
    reg_no = str(data.get('registration_no', '')).strip()
    if not reg_no or reg_no.upper() in ['N/A', 'NONE', 'UNKNOWN', '']:
        reg_no = hints.get('registration_no', 'NEW')
    else:
        reg_no = reg_no.replace(' ', '').upper()
        if not re.match(r'^[A-Z]{2}[-\s]?[0-9]{1,2}[-\s]?[A-Z]{1,3}[-\s]?[0-9]{4}$', reg_no):
            if 'registration_no' in hints:
                reg_no = hints['registration_no']

    # 2. Company
    company = str(data.get('company', '')).strip()
    if not company or company.upper() in ['N/A', 'NONE', 'UNKNOWN', '']:
        company = hints.get('company', 'Digit')
    elif 'Digit' in company:
        company = 'Digit'

    # 3. Broker
    broker = str(data.get('broker', '')).strip()
    if not broker or broker.upper() in ['N/A', 'NONE', 'UNKNOWN', '']:
        broker = hints.get('broker', 'DIRECT')
    else:
        for known in ['POLICYBAZAAR', 'INSURANCE DEKHO', 'TURTLEMINT', 'RENEWBUY', 'KOMAL', 'SHALINI PATHAK']:
            if known in broker.upper():
                broker = known
                break

    # 4. Fuel
    fuel = str(data.get('fuel', '')).strip().upper()
    if fuel not in ['PETROL', 'DIESEL', 'CNG', 'ELECTRIC', 'HYBRID', 'LPG']:
        fuel = hints.get('fuel', 'PETROL')

    # 5. Financial Figures (merge LLM with rule hints fallback)
    od_prem = clean_num(data.get('od_premium', hints.get('od_premium', 0)))
    tp_prem = clean_num(data.get('tp_premium', hints.get('tp_premium', 0)))
    tax = clean_num(data.get('total_tax', hints.get('total_tax', 0)))
    total = clean_num(data.get('total_amount', hints.get('total_amount', 0)))
    comm_prem = clean_num(data.get('commission_premium', hints.get('commission_premium', 0)))

    # If amounts are still 0, check hints
    if total == 0 and 'total_amount' in hints:
        total = hints['total_amount']
    if comm_prem == 0 and 'commission_premium' in hints:
        comm_prem = hints['commission_premium']
    if tax == 0 and 'total_tax' in hints:
        tax = hints['total_tax']

    # Mathematical Reconciliation
    # Net Premium = OD + TP
    if comm_prem == 0 and (od_prem > 0 or tp_prem > 0):
        comm_prem = round(od_prem + tp_prem, 2)
    elif comm_prem == 0 and total > 0 and tax > 0:
        comm_prem = round(total - tax, 2)

    if total == 0 and comm_prem > 0 and tax > 0:
        total = round(comm_prem + tax, 2)
    elif tax == 0 and total > 0 and comm_prem > 0:
        tax = round(total - comm_prem, 2)

    if od_prem > 0 and tp_prem == 0 and comm_prem > od_prem:
        tp_prem = round(comm_prem - od_prem, 2)
    elif tp_prem > 0 and od_prem == 0 and comm_prem > tp_prem:
        od_prem = round(comm_prem - tp_prem, 2)
    elif od_prem == 0 and tp_prem == 0 and comm_prem > 0:
        tp_prem = comm_prem

    # 6. Policy Type
    ptype = str(data.get('policy_type', '')).strip().upper()
    if od_prem > 0 and tp_prem > 0:
        ptype = 'COMPREHENSIVE'
    elif od_prem == 0 and tp_prem > 0:
        ptype = 'TP'
    elif od_prem > 0 and tp_prem == 0:
        ptype = 'OD'
    elif 'TP' in ptype or 'LIABILITY' in ptype:
        ptype = 'TP'
    elif 'OD' in ptype or 'DAMAGE' in ptype:
        ptype = 'OD'
    elif 'PACKAGE' in ptype or 'COMPREHENSIVE' in ptype:
        ptype = 'COMPREHENSIVE'
    else:
        ptype = 'COMPREHENSIVE' if od_prem > 0 else 'TP'

    # 7. Client Name
    client_name = str(data.get('client_name', '')).strip()
    if not client_name or client_name.upper() in ['N/A', 'NONE', 'UNKNOWN', '']:
        client_name = hints.get('client_name', '—')

    # 8. Policy Issue Date
    issue_date = str(data.get('policy_issue_date', '')).strip()
    if not issue_date or issue_date.upper() in ['N/A', 'NONE', 'UNKNOWN', '']:
        issue_date = hints.get('policy_issue_date', '—')

    # 9. Seating Capacity / GVW
    seat_gvw = str(data.get('seating_capacity_or_gvw', '')).strip()
    if not seat_gvw or seat_gvw.upper() in ['N/A', 'NONE', 'UNKNOWN', '']:
        seat_gvw = hints.get('seating_capacity_or_gvw', 'To be filled')

    # 10. Online / Offline
    """on_off = str(data.get('online_offline', '')).strip()
    if not on_off or on_off.upper() in ['N/A', 'NONE', 'UNKNOWN', 'TO BE FILLED', '']:
        on_off = 'Online'"""

    # 11. Payment Status parsing
    pay_str = str(payment).strip()
    if '-' in pay_str:
        parts = pay_str.split('-', 1)
        a, b = parts[0].strip(), parts[1].strip()
    elif 'C2P' in pay_str.upper():
        a = 'C2P'
        b = 'DONE' if 'DONE' in pay_str.upper() else 'PENDING'
    elif 'MONTHLY' in pay_str.upper():
        a = 'MONTHLY'
        b = 'DONE' if 'DONE' in pay_str.upper() else 'PENDING'
    else:
        a = 'C2P'
        b = pay_str

    # 12. Commission amount payable (cap) calculation
    try:
        cg_num = float(str(cg).replace('%', '').strip())
        cap = round(comm_prem * cg_num / 100.0, 2)
    except Exception:
        cap = None

    cr_str = f"{str(cr).replace('%', '').strip()}%"
    cg_str = f"{str(cg).replace('%', '').strip()}%"

    vehicle_info = str(data.get('vehicle_info', '')).strip()
    if not vehicle_info or vehicle_info.upper() in ['N/A', 'NONE', 'UNKNOWN', '']:
        vehicle_info = 'Private Vehicle'

    df = pd.DataFrame([{
        'Policy issue Date': issue_date,
        'client name': client_name,
        'Registration no.': reg_no,
        'Vehicle info': vehicle_info,
        'Policy Type': ptype,
        'Fuel': fuel,
        'GVW/Seating capacity': seat_gvw,
        'Company': company,
        'online/offline': "To be filled",
        'broker': broker,
        'OD Premium': od_prem,
        'TP Amount': tp_prem,
        'Total Tax': tax,
        'Total Amount': total,
        'Commission premium': comm_prem,
        'Commision Recieved': cr_str,
        'Commission given': cg_str,
        'Commission amount payable': cap,
        'Associate': associate,
        'MONTHLY/C2P': a,
        'PAYMENT ': b,
        'Remarks': 'To be filled/No remarks '
    }])
    return df


def punching(filename, associate, cr, cg, payment):
    pdf_path = os.path.join(UPLOADS_DIR, filename)
    doc_text = extract_policy_text(pdf_path)

    # 1. Primary: Extract with Groq LLM in one unified structured prompt
    extracted_data = call_groq_llm(doc_text, GROQ_API_KEY)

    # 2. Reconcile, cross-validate, and post-process
    df = post_process_and_validate(extracted_data, doc_text, associate, cr, cg, payment)

    return jsonify({
        'status': 'ok',
        'columns': df.columns.tolist(),
        'rows': df.values.tolist()
    })


@app.route('/submit', methods=['POST'])
def submit():
    pdf = request.files['pdf']
    associate = request.form['associate']
    cr = request.form['cr']
    cg = request.form['cg']
    payment = request.form['payment_status']

    pdf_path = os.path.join(UPLOADS_DIR, pdf.filename)
    pdf.save(pdf_path)

    try:
        result = punching(pdf.filename, associate, cr, cg, payment)
    finally:
        if os.path.exists(pdf_path):
            os.remove(pdf_path)

    return result


def save_to_sheet(record):
    """
    Saves the punched record to Google Sheets.
    Supports GOOGLE_CREDENTIALS environment variable or local credentials.json file.
    """
    creds_json = os.environ.get('GOOGLE_CREDENTIALS')
    local_creds_path = os.path.join(BASE_DIR, 'credentials.json')
    if creds_json:
        creds_dict = json.loads(creds_json)
    elif os.path.exists(local_creds_path):
        with open(local_creds_path, 'r', encoding='utf-8') as f:
            creds_dict = json.load(f)
    else:
        raise ValueError("Google credentials not found in GOOGLE_CREDENTIALS env var or credentials.json file.")

    if 'private_key' in creds_dict:
        creds_dict['private_key'] = creds_dict['private_key'].replace('\\n', '\n')

    creds = Credentials.from_service_account_info(
        creds_dict,
        scopes=[
            'https://spreadsheets.google.com/feeds',
            'https://www.googleapis.com/auth/drive'
        ]
    )
    client = gspread.authorize(creds)
    sheet = client.open("Punching").sheet1

    if sheet.row_count == 1 and sheet.row_values(1) == []:
        sheet.append_row(list(record.keys()))

    sheet.append_row(list(record.values()))


@app.route('/punch', methods=['POST'])
def punch():
    try:
        data = request.get_json()
        record = data['record']
        save_to_sheet(record)
        return jsonify({'status': 'ok'})
    except Exception as e:
        print("PUNCH ERROR:", str(e))
        return jsonify({'status': 'error', 'message': str(e)}), 500


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=7860)
