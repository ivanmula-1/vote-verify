import os
import json
import time
import uuid
import random
import threading
import urllib.request
import urllib.error
from collections import deque
from datetime import datetime
from flask import Flask, request, session, redirect, url_for, jsonify, render_template_string

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "vote-verify-secret-key-2026")

# ============================================================
# EMAIL CONFIGURATION (RESEND HTTP API)
# ============================================================
# Set RESEND_API_KEY in Railway -> Variables (do NOT hardcode here)
RESEND_API_KEY = os.environ.get("RESEND_API_KEY", "").strip()
RESEND_FROM_EMAIL = os.environ.get("RESEND_FROM_EMAIL", "onboarding@resend.dev").strip()

# ============================================================
# DATA STRUCTURES (DSA PROJECT CORE)
# ============================================================
# 1. Lists - Ordered positions & candidate records
POSITION_ORDER = [
    "President",
    "Vice President",
    "Secretary",
    "Treasurer",
    "Auditor",
]

CANDIDATES = [
    {"id": "pres_1", "name": "Elena Rostova", "position": "President", "party": "Unity Alliance", "platform": "Transparent student budgets and faster facility upgrades."},
    {"id": "pres_2", "name": "Marcus Vance", "position": "President", "party": "Forward Together", "platform": "Expanded lab hours and stronger industry mentorship."},
    {"id": "vp_1", "name": "Sofia Reyes", "position": "Vice President", "party": "Unity Alliance", "platform": "Streamlined org accreditations and mental health breaks."},
    {"id": "vp_2", "name": "Daniel Lim", "position": "Vice President", "party": "Forward Together", "platform": "Campus-wide Wi-Fi improvements and tech workshops."},
    {"id": "sec_1", "name": "Clarisse Santos", "position": "Secretary", "party": "Unity Alliance", "platform": "Open digital minutes and real-time event calendars."},
    {"id": "sec_2", "name": "Kevin Cruz", "position": "Secretary", "party": "Forward Together", "platform": "Automated student feedback and grievance portal."},
    {"id": "tr_1", "name": "Hannah Go", "position": "Treasurer", "party": "Unity Alliance", "platform": "Monthly public financial reports and zero hidden fees."},
    {"id": "tr_2", "name": "Paolo Mendoza", "position": "Treasurer", "party": "Forward Together", "platform": "Micro-grants for student research and hackathons."},
    {"id": "aud_1", "name": "Bea Navarro", "position": "Auditor", "party": "Unity Alliance", "platform": "Independent quarterly audits of all council spending."},
    {"id": "aud_2", "name": "Miguel Torres", "position": "Auditor", "party": "Forward Together", "platform": "Digital receipt tracking for every project expense."},
]

# 2. Hash Sets - O(1) lookup for authentication & duplicate vote prevention
VOTED_STUDENT_IDS = set()
AUTHORIZED_ADMINS = {
    "admin@vote-verify.edu": "admin123",
    "ivanmula74@gmail.com": "admin123",
}

# 3. FIFO Queue - Buffers incoming ballots in strict arrival order
VOTE_QUEUE = deque()

# 4. Hash Maps - O(1) tallying, receipts, and voter registration status
TALLY_MAP = {c["id"]: 0 for c in CANDIDATES}
RECEIPTS_MAP = {}       # student_id -> receipt dict
PENDING_VOTERS = {}     # student_id -> voter dict
APPROVED_VOTERS = {     # Pre-seeded test account
    "2025-05830-MN-0": {
        "student_id": "2025-05830-MN-0",
        "name": "Mula, Ivan G.",
        "email": "ivanmula74@gmail.com",
        "course": "BSCpE 2-2",
        "approved_at": "Pre-seeded",
    }
}

ELECTION_OPEN = True
LOCK = threading.Lock()


# ============================================================
# BACKGROUND EMAIL SENDER (RESEND API)
# ============================================================
def _send_resend_email_worker(to_email: str, voter_name: str, student_id: str):
    if not RESEND_API_KEY:
        print(f"[EMAIL PREVIEW] RESEND_API_KEY not set. Would send approval to {to_email} ({student_id})", flush=True)
        return

    payload = {
        "from": RESEND_FROM_EMAIL,
        "to": [to_email],
        "subject": "Vote-Verify Election: Voter Account Approved",
        "html": f"""
        <div style="font-family: Arial, sans-serif; max-width: 520px; margin: 0 auto; padding: 24px; border: 1px solid #e5e7eb; border-radius: 12px;">
            <h2 style="color: #1e293b; margin-top: 0;">You're Approved to Vote!</h2>
            <p style="color: #475569;">Hi <strong>{voter_name}</strong>,</p>
            <p style="color: #475569;">Your voter registration for <strong>Vote-Verify Elections</strong> has been approved by the admin.</p>
            <div style="background: #f8fafc; padding: 14px; border-radius: 8px; margin: 16px 0;">
                <strong>Student ID:</strong> {student_id}<br>
                <strong>Status:</strong> Approved & Ready to Vote
            </div>
            <p style="color: #475569; font-size: 13px;">You may now return to the election portal and cast your ballot once.</p>
        </div>
        """,
    }

    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=data,
        method="POST",
        headers={
            "Authorization": f"Bearer {RESEND_API_KEY}",
            "Content-Type": "application/json",
            "User-Agent": "VoteVerifyApp/1.0",
        },
    )

    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = resp.read().decode("utf-8")
            print(f"[EMAIL SENT] Resend API success for {to_email} -> {resp.status} {body}", flush=True)
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        print(f"[EMAIL ERROR] Resend API failed for {to_email}: HTTP {e.code} {e.reason} | {err_body}", flush=True)
    except Exception as e:
        print(f"[EMAIL ERROR] Resend API exception for {to_email}: {e}", flush=True)


def send_approval_email(to_email: str, voter_name: str, student_id: str) -> str:
    if not RESEND_API_KEY:
        print(f"[EMAIL PREVIEW] To: {to_email} | Approved: {voter_name} ({student_id})", flush=True)
        return "Email preview printed in logs (no RESEND_API_KEY)."

    t = threading.Thread(
        target=_send_resend_email_worker,
        args=(to_email, voter_name, student_id),
        daemon=True,
    )
    t.start()
    return f"Approval email queued to {to_email}."


# ============================================================
# QUEUE PROCESSOR (FIFO)
# ============================================================
def process_vote_queue():
    processed = 0
    while VOTE_QUEUE:
        ballot = VOTE_QUEUE.popleft()
        sid = ballot["student_id"]
        if sid in VOTED_STUDENT_IDS:
            continue
        VOTED_STUDENT_IDS.add(sid)
        for cand_id in ballot["choices"].values():
            if cand_id in TALLY_MAP:
                TALLY_MAP[cand_id] += 1
        RECEIPTS_MAP[sid] = {
            "receipt_id": str(uuid.uuid4())[:8].upper(),
            "student_id": sid,
            "timestamp": ballot["timestamp"],
            "choices": ballot["choices"],
        }
        processed += 1
    return processed


# ============================================================
# HTML TEMPLATE (RESPONSIVE DESKTOP, IPAD, MOBILE)
# ============================================================
BASE_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Vote-Verify Elections</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
</head>
<body class="bg-[#fdfaf3] text-slate-900 min-h-screen flex flex-col">
  <nav class="bg-white/90 backdrop-blur border-b border-amber-100 sticky top-0 z-50">
    <div class="max-w-6xl mx-auto px-4 py-3 flex items-center justify-between">
      <a href="{{ url_for('index') }}" class="font-extrabold text-xl tracking-tight text-slate-900">
        VOTE<span class="text-orange-600">-VERIFY</span>
      </a>
      <button onclick="document.getElementById('nav-menu').classList.toggle('hidden')" class="md:hidden px-3 py-1.5 rounded-lg border border-slate-200 text-sm font-medium">
        Menu
      </button>
      <div class="hidden md:flex items-center gap-5 text-sm font-semibold">
        <a href="{{ url_for('index') }}" class="hover:text-orange-600">Home</a>
        <a href="{{ url_for('register') }}" class="hover:text-orange-600">Register</a>
        <a href="{{ url_for('vote') }}" class="hover:text-orange-600">Vote</a>
        <a href="{{ url_for('results') }}" class="hover:text-orange-600">Live Tally</a>
        <a href="{{ url_for('admin') }}" class="px-3 py-1.5 rounded-lg bg-slate-900 text-white hover:bg-slate-800">Admin</a>
      </div>
    </div>
    <div id="nav-menu" class="hidden md:hidden px-4 pb-3 flex flex-col gap-2 text-sm font-semibold border-t border-slate-100 bg-white">
      <a href="{{ url_for('index') }}" class="py-1.5">Home</a>
      <a href="{{ url_for('register') }}" class="py-1.5">Register</a>
      <a href="{{ url_for('vote') }}" class="py-1.5">Vote</a>
      <a href="{{ url_for('results') }}" class="py-1.5">Live Tally</a>
      <a href="{{ url_for('admin') }}" class="py-1.5 text-orange-600">Admin</a>
    </div>
  </nav>

  <main class="flex-1 max-w-6xl w-full mx-auto px-4 py-6 md:py-10">
    {% if msg %}
      <div class="mb-6 p-4 rounded-xl bg-emerald-50 border border-emerald-200 text-emerald-900 font-medium text-sm">
        {{ msg }}
      </div>
    {% endif %}
    {% if err %}
      <div class="mb-6 p-4 rounded-xl bg-red-50 border border-red-200 text-red-900 font-medium text-sm">
        {{ err }}
      </div>
    {% endif %}
    {{ content|safe }}
  </main>

  <footer class="text-center text-xs text-slate-400 py-6 border-t border-amber-100">
    Vote-Verify Elections &bull; Hash Set &bull; FIFO Queue &bull; Hash Map &bull; List
  </footer>
</body>
</html>
"""


def render_page(content: str, msg: str = None, err: str = None):
    return render_template_string(BASE_HTML, content=content, msg=msg, err=err)


# ============================================================
# ROUTES
# ============================================================
@app.route("/")
def index():
    status_badge = (
        '<span class="px-3 py-1 rounded-full bg-emerald-100 text-emerald-800 text-xs font-bold">VOTING OPEN</span>'
        if ELECTION_OPEN
        else '<span class="px-3 py-1 rounded-full bg-red-100 text-red-800 text-xs font-bold">VOTING CLOSED</span>'
    )
    html = f"""
    <div class="grid md:grid-cols-2 gap-8 items-center">
      <div>
        {status_badge}
        <h1 class="text-3xl md:text-5xl font-extrabold mt-4 leading-tight">
          Transparent Campus Voting, Verified in <span class="text-orange-600">O(1)</span> Time.
        </h1>
        <p class="text-slate-600 mt-4 text-sm md:text-base">
          Built with Python data structures: <b>Hash Set</b> for duplicate-vote prevention, <b>FIFO Queue</b> for fair ballot processing, <b>Hash Map</b> for real-time tallying, and <b>Lists</b> for structured candidate ordering.
        </p>
        <div class="flex flex-wrap gap-3 mt-6">
          <a href="{url_for('vote')}" class="px-5 py-3 rounded-xl bg-orange-600 text-white font-bold text-sm hover:bg-orange-700">Cast Your Vote</a>
          <a href="{url_for('register')}" class="px-5 py-3 rounded-xl bg-white border border-slate-200 font-bold text-sm hover:bg-slate-50">Register as Voter</a>
          <a href="{url_for('results')}" class="px-5 py-3 rounded-xl bg-slate-900 text-white font-bold text-sm hover:bg-slate-800">View Live Tally</a>
        </div>
      </div>
      <div class="grid grid-cols-2 gap-4">
        <div class="p-5 bg-white rounded-2xl border border-amber-100 shadow-sm">
          <div class="text-3xl font-extrabold text-orange-600">{len(VOTED_STUDENT_IDS)}</div>
          <div class="text-xs font-semibold text-slate-500 mt-1">Total Votes Cast</div>
        </div>
        <div class="p-5 bg-white rounded-2xl border border-amber-100 shadow-sm">
          <div class="text-3xl font-extrabold text-slate-900">{len(APPROVED_VOTERS)}</div>
          <div class="text-xs font-semibold text-slate-500 mt-1">Approved Voters</div>
        </div>
        <div class="p-5 bg-white rounded-2xl border border-amber-100 shadow-sm">
          <div class="text-3xl font-extrabold text-amber-600">{len(PENDING_VOTERS)}</div>
          <div class="text-xs font-semibold text-slate-500 mt-1">Pending Approvals</div>
        </div>
        <div class="p-5 bg-white rounded-2xl border border-amber-100 shadow-sm">
          <div class="text-3xl font-extrabold text-emerald-600">{len(CANDIDATES)}</div>
          <div class="text-xs font-semibold text-slate-500 mt-1">Official Candidates</div>
        </div>
      </div>
    </div>
    """
    return render_page(html)


@app.route("/register", methods=["GET", "POST"])
def register():
    msg = err = None
    if request.method == "POST":
        sid = request.form.get("student_id", "").strip().upper()
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        course = request.form.get("course", "").strip()

        if not sid or not name or not email:
            err = "Please fill in Student ID, Full Name, and Email."
        elif sid in APPROVED_VOTERS:
            err = f"Student ID {sid} is already approved."
        else:
            with LOCK:
                PENDING_VOTERS[sid] = {
                    "student_id": sid,
                    "name": name,
                    "email": email,
                    "course": course or "N/A",
                    "requested_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                }
            msg = f"Registration submitted for {name} ({sid}). Wait for admin approval!"

    html = """
    <div class="max-w-md mx-auto bg-white p-6 md:p-8 rounded-2xl border border-amber-100 shadow-sm">
      <h2 class="text-2xl font-extrabold mb-1">Voter Registration</h2>
      <p class="text-sm text-slate-500 mb-6">Submit your details to be approved for voting.</p>
      <form method="POST" class="space-y-4">
        <div>
          <label class="block text-xs font-bold uppercase text-slate-500 mb-1">Student ID</label>
          <input name="student_id" required placeholder="2025-05830-MN-0" class="w-full px-3 py-2 rounded-xl border border-slate-200 text-sm" />
        </div>
        <div>
          <label class="block text-xs font-bold uppercase text-slate-500 mb-1">Full Name</label>
          <input name="name" required placeholder="Mula, Ivan G." class="w-full px-3 py-2 rounded-xl border border-slate-200 text-sm" />
        </div>
        <div>
          <label class="block text-xs font-bold uppercase text-slate-500 mb-1">Email Address</label>
          <input name="email" type="email" required placeholder="ivanmula74@gmail.com" class="w-full px-3 py-2 rounded-xl border border-slate-200 text-sm" />
        </div>
        <div>
          <label class="block text-xs font-bold uppercase text-slate-500 mb-1">Section / Course</label>
          <input name="course" placeholder="BSCpE 2-2" class="w-full px-3 py-2 rounded-xl border border-slate-200 text-sm" />
        </div>
        <button class="w-full py-3 rounded-xl bg-orange-600 text-white font-bold text-sm hover:bg-orange-700">Submit Registration</button>
      </form>
    </div>
    """
    return render_page(html, msg=msg, err=err)


@app.route("/vote", methods=["GET", "POST"])
def vote():
    msg = err = None
    if request.method == "POST":
        if not ELECTION_OPEN:
            err = "Voting is currently closed by the administrator."
        else:
            sid = request.form.get("student_id", "").strip().upper()
            if sid not in APPROVED_VOTERS:
                err = f"Student ID {sid} is not yet approved to vote."
            elif sid in VOTED_STUDENT_IDS:
                err = f"Duplicate vote blocked! Student ID {sid} has already voted."
            else:
                choices = {}
                for pos in POSITION_ORDER:
                    cid = request.form.get(f"pos_{pos}")
                    if cid:
                        choices[pos] = cid
                if not choices:
                    err = "Please select at least one candidate."
                else:
                    with LOCK:
                        VOTE_QUEUE.append({
                            "student_id": sid,
                            "choices": choices,
                            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        })
                        process_vote_queue()
                        receipt = RECEIPTS_MAP.get(sid, {})
                    msg = f"Vote recorded via FIFO Queue! Receipt ID: {receipt.get('receipt_id', 'N/A')}"

    sections_html = ""
    for pos in POSITION_ORDER:
        pos_cands = [c for c in CANDIDATES if c["position"] == pos]
        cards = ""
        for c in pos_cands:
            cards += f"""
            <label class="block p-4 rounded-xl border border-slate-200 hover:border-orange-400 cursor-pointer bg-slate-50/50">
              <div class="flex items-start gap-3">
                <input type="radio" name="pos_{pos}" value="{c['id']}" class="mt-1 accent-orange-600" />
                <div>
                  <div class="font-bold text-sm">{c['name']}</div>
                  <div class="text-xs font-semibold text-orange-600">{c['party']}</div>
                  <div class="text-xs text-slate-500 mt-1">{c['platform']}</div>
                </div>
              </div>
            </label>
            """
        sections_html += f"""
        <div class="bg-white p-5 rounded-2xl border border-amber-100 shadow-sm">
          <h3 class="font-extrabold text-lg mb-3">{pos}</h3>
          <div class="grid sm:grid-cols-2 gap-3">{cards}</div>
        </div>
        """

    html = f"""
    <div class="max-w-3xl mx-auto">
      <h2 class="text-2xl md:text-3xl font-extrabold mb-2">Official Ballot</h2>
      <p class="text-sm text-slate-500 mb-6">Enter your approved Student ID and choose your candidates.</p>
      <form method="POST" class="space-y-5">
        <div class="bg-white p-5 rounded-2xl border border-amber-100 shadow-sm">
          <label class="block text-xs font-bold uppercase text-slate-500 mb-1">Approved Student ID</label>
          <input name="student_id" required placeholder="2025-05830-MN-0" class="w-full px-3 py-2 rounded-xl border border-slate-200 text-sm" />
        </div>
        {sections_html}
        <button class="w-full py-3.5 rounded-xl bg-orange-600 text-white font-bold text-sm hover:bg-orange-700">Submit Ballot</button>
      </form>
    </div>
    """
    return render_page(html, msg=msg, err=err)


@app.route("/results")
def results():
    blocks = ""
    for pos in POSITION_ORDER:
        pos_cands = [c for c in CANDIDATES if c["position"] == pos]
        total_pos_votes = sum(TALLY_MAP.get(c["id"], 0) for c in pos_cands) or 1
        rows = ""
        for c in pos_cands:
            count = TALLY_MAP.get(c["id"], 0)
            pct = round((count / total_pos_votes) * 100, 1) if sum(TALLY_MAP.get(x["id"], 0) for x in pos_cands) > 0 else 0
            rows += f"""
            <div class="mb-3">
              <div class="flex justify-between text-sm font-semibold mb-1">
                <span>{c['name']} <span class="text-xs text-slate-400 font-normal">({c['party']})</span></span>
                <span>{count} votes ({pct}%)</span>
              </div>
              <div class="w-full h-3 bg-slate-100 rounded-full overflow-hidden">
                <div class="h-full bg-orange-600 rounded-full" style="width: {pct}%"></div>
              </div>
            </div>
            """
        blocks += f"""
        <div class="bg-white p-5 rounded-2xl border border-amber-100 shadow-sm">
          <h3 class="font-extrabold text-lg mb-4">{pos}</h3>
          {rows}
        </div>
        """

    html = f"""
    <div>
      <h2 class="text-2xl md:text-3xl font-extrabold mb-1">Live Election Tally</h2>
      <p class="text-sm text-slate-500 mb-6">Real-time Hash Map counts &bull; Total unique voters: <b>{len(VOTED_STUDENT_IDS)}</b></p>
      <div class="grid md:grid-cols-2 gap-5">{blocks}</div>
    </div>
    """
    return render_page(html)


@app.route("/admin", methods=["GET", "POST"])
def admin():
    global ELECTION_OPEN
    msg = err = None

    if request.method == "POST":
        action = request.form.get("action")

        if action == "login":
            email = request.form.get("email", "").strip().lower()
            pwd = request.form.get("password", "")
            if AUTHORIZED_ADMINS.get(email) == pwd:
                session["admin"] = email
                msg = "Logged in as Admin."
            else:
                err = "Invalid admin credentials."
        elif action == "logout":
            session.pop("admin", None)
            return redirect(url_for("admin"))
        elif session.get("admin"):
            if action == "approve":
                sid = request.form.get("student_id")
                with LOCK:
                    voter = PENDING_VOTERS.pop(sid, None)
                    if voter:
                        voter["approved_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        APPROVED_VOTERS[sid] = voter
                if voter:
                    status = send_approval_email(voter["email"], voter["name"], sid)
                    msg = f"Approved voter {voter['name']} ({sid}). {status}"
            elif action == "toggle_voting":
                ELECTION_OPEN = not ELECTION_OPEN
                msg = f"Voting is now {'OPEN' if ELECTION_OPEN else 'CLOSED'}."
            elif action == "simulate":
                with LOCK:
                    for i in range(25):
                        fake_id = f"SIM-{uuid.uuid4().hex[:6].upper()}"
                        choices = {
                            pos: random.choice([c["id"] for c in CANDIDATES if c["position"] == pos])
                            for pos in POSITION_ORDER
                        }
                        VOTE_QUEUE.append({
                            "student_id": fake_id,
                            "choices": choices,
                            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        })
                    process_vote_queue()
                msg = "Simulated +25 ballots through the FIFO Queue!"
            elif action == "reset":
                with LOCK:
                    VOTED_STUDENT_IDS.clear()
                    VOTE_QUEUE.clear()
                    RECEIPTS_MAP.clear()
                    for k in TALLY_MAP:
                        TALLY_MAP[k] = 0
                msg = "All votes and tallies reset to 0."

    if not session.get("admin"):
        html = """
        <div class="max-w-sm mx-auto bg-white p-6 rounded-2xl border border-amber-100 shadow-sm">
          <h2 class="text-xl font-extrabold mb-1">Admin Login</h2>
          <p class="text-xs text-slate-500 mb-5">Default: ivanmula74@gmail.com / admin123</p>
          <form method="POST" class="space-y-4">
            <input type="hidden" name="action" value="login" />
            <input name="email" type="email" required placeholder="Admin email" class="w-full px-3 py-2 rounded-xl border border-slate-200 text-sm" />
            <input name="password" type="password" required placeholder="Password" class="w-full px-3 py-2 rounded-xl border border-slate-200 text-sm" />
            <button class="w-full py-2.5 rounded-xl bg-slate-900 text-white font-bold text-sm">Sign In</button>
          </form>
        </div>
        """
        return render_page(html, msg=msg, err=err)

    pending_rows = ""
    for sid, v in PENDING_VOTERS.items():
        pending_rows += f"""
        <div class="flex flex-wrap items-center justify-between gap-3 p-3 rounded-xl bg-slate-50 border border-slate-100">
          <div>
            <div class="font-bold text-sm">{v['name']} ({sid})</div>
            <div class="text-xs text-slate-500">{v['email']} &bull; {v['course']}</div>
          </div>
          <form method="POST">
            <input type="hidden" name="action" value="approve" />
            <input type="hidden" name="student_id" value="{sid}" />
            <button class="px-3 py-1.5 rounded-lg bg-emerald-600 text-white text-xs font-bold hover:bg-emerald-700">Approve & Email</button>
          </form>
        </div>
        """
    if not pending_rows:
        pending_rows = '<p class="text-sm text-slate-400">No pending voter registrations.</p>'

    html = f"""
    <div class="space-y-6">
      <div class="flex flex-wrap items-center justify-between gap-4 bg-white p-5 rounded-2xl border border-amber-100 shadow-sm">
        <div>
          <h2 class="text-xl font-extrabold">Election Controls</h2>
          <p class="text-xs text-slate-500">Toggle voting access, simulate turnout, or reset votes.</p>
        </div>
        <div class="flex flex-wrap gap-2">
          <form method="POST"><input type="hidden" name="action" value="toggle_voting" /><button class="px-4 py-2 rounded-xl bg-red-600 text-white text-xs font-bold">{'Close Voting' if ELECTION_OPEN else 'Open Voting'}</button></form>
          <form method="POST"><input type="hidden" name="action" value="simulate" /><button class="px-4 py-2 rounded-xl bg-orange-600 text-white text-xs font-bold">+ Simulate +25 Votes</button></form>
          <form method="POST"><input type="hidden" name="action" value="reset" /><button class="px-4 py-2 rounded-xl border border-red-200 text-red-700 text-xs font-bold">Reset Votes to 0</button></form>
          <form method="POST"><input type="hidden" name="action" value="logout" /><button class="px-4 py-2 rounded-xl bg-slate-200 text-slate-800 text-xs font-bold">Logout</button></form>
        </div>
      </div>

      <div class="bg-white p-5 rounded-2xl border border-amber-100 shadow-sm">
        <h3 class="font-extrabold text-lg mb-3">Pending Voter Approvals ({len(PENDING_VOTERS)})</h3>
        <div class="space-y-2">{pending_rows}</div>
      </div>
    </div>
    """
    return render_page(html, msg=msg, err=err)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8080))
    app.run(host="0.0.0.0", port=port, debug=False)
