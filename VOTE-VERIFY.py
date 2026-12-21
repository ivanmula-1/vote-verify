from collections import deque
from datetime import datetime
import hashlib
import json
import os
import random
import threading
import urllib.request
import uuid

from flask import Flask, jsonify, redirect, render_template_string, request, session, url_for
from werkzeug.utils import secure_filename

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_FOLDER = os.path.join(BASE_DIR, "static", "images")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}

app = Flask(__name__, static_folder=os.path.join(BASE_DIR, "static"))
app.secret_key = "vote_verify_secret_key"

# ==========================================
# ADMIN & AUTOMATED EMAIL CONFIG (RESEND API)
# ==========================================
ADMIN_PASSWORD = "admin2026"   # Change this to your private admin password
AUTHORIZED_ADMINS = {"ADMIN"}  # Add Student Numbers here to grant Admin access

# Resend API Config (Reads securely from Railway Variables - DO NOT hardcode key)
RESEND_ENABLED = True
RESEND_API_KEY = os.environ.get("RESEND_API_KEY", "").strip()
RESEND_FROM = "Vote-Verify Elections <onboarding@resend.dev>"


# ==========================================
# DATA STRUCTURES
# ==========================================
# 1. Hash Set: O(1) duplicate vote prevention
VOTED_STUDENT_IDS = set()

# Voter Registration & Approval Hash Maps
PENDING_VOTERS = {}   # student_no -> voter dict
APPROVED_VOTERS = {}  # student_no -> voter dict

# 2. FIFO Queue: buffers incoming ballots before tallying
VOTE_QUEUE = deque()
PROCESSED_QUEUE_COUNT = 0

# 3. Hash Map: O(1) live candidate tallying
TALLY_MAP = {}

# 4. Hash Map: O(1) cryptographic receipt lookup
RECEIPTS_MAP = {}

# Election Configuration (Starts cleanly at 0 votes / 0.0% turnout)
ELECTION_DATA = {
    "registered_voters": 1500,
    "voting_open": True,
    "departments": {
        "1st Year": {"registered": 400, "voted": 0, "bar_color": "#ff643c"},
        "2nd Year": {"registered": 400, "voted": 0, "bar_color": "#801b12"},
        "3rd Year": {"registered": 350, "voted": 0, "bar_color": "#102d54"},
        "4th Year": {"registered": 350, "voted": 0, "bar_color": "#ff643c"},
    },
    "hourly_flow": {
        "8:00 AM": 0,
        "10:00 AM": 0,
        "12:00 PM": 0,
        "2:00 PM": 0,
        "4:00 PM": 0,
        "6:00 PM": 0,
    },
}

POSITION_ORDER = [
    "President",
    "Executive Vice President",
    "Secretary",
    "Treasurer",
    "Auditor",
    "Year Level Representative",
]

PARTYLIST_OPTIONS = [
    "LAWIG PARTY",
    "SELFIE PARTY",
    "INDEPENDENT",
]

CANDIDATES = [
    {
        "id": 1,
        "name": "Ivan Mula",
        "position": "President",
        "category": "Executive",
        "partylist": "LAWIG PARTY",
        "initials": "IM",
        "photo": "/static/images/ivan.png",
        "platform": "Modernizing digital student services, prioritizing tech-driven academic support, and upholding full financial transparency.",
    },
    {
        "id": 2,
        "name": "JB Boncay",
        "position": "Executive Vice President",
        "category": "Executive",
        "partylist": "LAWIG PARTY",
        "initials": "JB",
        "photo": "/static/images/jb.jpg",
        "platform": "Advancing transparent project budgeting, accessible academic review sessions, and faster student-concern resolution.",
    },
    {
        "id": 3,
        "name": "Julia Bagares",
        "position": "Secretary",
        "category": "Secretariat",
        "partylist": "LAWIG PARTY",
        "initials": "JB",
        "photo": "/static/images/julia.jpg",
        "platform": "Streamlining documentation, centralizing announcements, and building open feedback channels for every year level.",
    },
    {
        "id": 4,
        "name": "Abegail Fernandez",
        "position": "Treasurer",
        "category": "Executive",
        "partylist": "SELFIE PARTY",
        "initials": "AF",
        "photo": "/static/images/abegail.jpg",
        "platform": "Empowering student leadership, expanding career and industry workshops, and fostering stronger batch-to-batch collaboration.",
    },
    {
        "id": 5,
        "name": "Ycea Gallardo",
        "position": "Auditor",
        "category": "Executive",
        "partylist": "SELFIE PARTY",
        "initials": "YG",
        "photo": "/static/images/ycea.jpg",
        "platform": "Strengthening inter-committee coordination, expanding student outreach programs, and promoting inclusive organization events.",
    },
    {
        "id": 6,
        "name": "Daniele Llaneza",
        "position": "Year Level Representative",
        "category": "Representatives",
        "partylist": "SELFIE PARTY",
        "initials": "DL",
        "photo": "/static/images/daniele.jpg",
        "platform": "Championing fair representation, responsive student welfare programs, and accountable governance across all committees.",
    },
]

# Initialize tallyMap keys at 0
for cand in CANDIDATES:
    TALLY_MAP[cand["name"]] = 0


def make_initials(name):
    parts = [p for p in name.strip().split() if p]
    if len(parts) >= 2:
        return (parts[0][0] + parts[-1][0]).upper()
    return name[:2].upper() if name else "CA"


def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def save_uploaded_photo(file_storage):
    """Saves an uploaded candidate picture to static/images/ and returns its URL path."""
    if not file_storage or not file_storage.filename:
        return ""
    if allowed_file(file_storage.filename):
        ext = file_storage.filename.rsplit(".", 1)[1].lower()
        filename = secure_filename(f"cand_{uuid.uuid4().hex[:10]}.{ext}")
        file_storage.save(os.path.join(UPLOAD_FOLDER, filename))
        return f"/static/images/{filename}"
    return ""


def is_admin():
    """Returns True only for the owner (admin login) or explicitly granted admins."""
    if session.get("is_admin"):
        return True
    user = session.get("user")
    return bool(user and user.get("student_no") in AUTHORIZED_ADMINS)


def send_approval_email(to_email, full_name, student_no, login_url="http://127.0.0.1:5000/login"):
    """Sends an automated approval email via Resend API in the background."""
    subject = "Vote-Verify Elections: Your Voter Account is Approved!"
    html_body = (
        f"<p>Hello <strong>{full_name}</strong>,</p>"
        f"<p>Good news! Your voter registration (Student No: <strong>{student_no}</strong>) for the "
        f"SY 2026-2027 Vote-Verify Elections has been <strong>APPROVED</strong> by the administrator.</p>"
        f"<p>You can now log in and cast your ballot here: <a href='{login_url}'>{login_url}</a></p>"
        f"<p>Thank you,<br>Vote-Verify Elections Team</p>"
    )

    if not RESEND_ENABLED or not RESEND_API_KEY:
        print(f"\n[EMAIL PREVIEW -> {to_email}]\nSubject: {subject}\n{html_body}\n", flush=True)
        return False

    def _send():
        try:
            payload = json.dumps({
                "from": RESEND_FROM,
                "to": [to_email],
                "subject": subject,
                "html": html_body,
            }).encode("utf-8")
            req = urllib.request.Request(
                "https://api.resend.com/emails",
                data=payload,
                headers={
                    "Authorization": f"Bearer {RESEND_API_KEY}",
                    "Content-Type": "application/json",
                    "User-Agent": "VoteVerifyApp/1.0",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                print(f"[EMAIL SENT] Resend API status {resp.status} for {to_email}", flush=True)
        except Exception as e:
            print(f"[EMAIL ERROR] Resend API failed for {to_email}: {e}", flush=True)

    threading.Thread(target=_send, daemon=True).start()
    return True


def get_stats():
    votes_cast = sum(d["voted"] for d in ELECTION_DATA["departments"].values())
    total = ELECTION_DATA["registered_voters"]
    turnout = round((votes_cast / total) * 100, 1) if total > 0 else 0.0
    return {
        "registered": total,
        "votes_cast": votes_cast,
        "remaining": max(0, total - votes_cast),
        "turnout": turnout,
    }


def get_leading_per_position():
    """Returns leading candidate info for each position."""
    results = []
    for pos in POSITION_ORDER:
        pos_cands = [c for c in CANDIDATES if c["position"] == pos]
        if not pos_cands:
            continue
        abstain_key = f"ABSTAIN::{pos}"
        abstain_votes = TALLY_MAP.get(abstain_key, 0)
        cand_votes = [(c, TALLY_MAP.get(c["name"], 0)) for c in pos_cands]
        total_pos_votes = sum(v for _, v in cand_votes) + abstain_votes

        # Find leading candidate among actual candidates
        leader_cand, leader_votes = max(cand_votes, key=lambda item: item[1])
        pct = round((leader_votes / total_pos_votes) * 100, 1) if total_pos_votes > 0 else 0.0
        abstain_pct = round((abstain_votes / total_pos_votes) * 100, 1) if total_pos_votes > 0 else 0.0

        results.append({
            "position": pos,
            "name": leader_cand["name"],
            "partylist": leader_cand.get("partylist", "INDEPENDENT"),
            "initials": leader_cand["initials"],
            "photo": leader_cand.get("photo", ""),
            "category": leader_cand.get("category", ""),
            "votes": leader_votes,
            "total_votes": total_pos_votes,
            "pct": pct,
            "abstain_votes": abstain_votes,
            "abstain_pct": abstain_pct,
        })
    return results


def process_vote_queue():
    """Dequeues ballots in FIFO order and updates the Hash Map tally and counters."""
    global PROCESSED_QUEUE_COUNT
    while VOTE_QUEUE:
        vote = VOTE_QUEUE.popleft()
        for pos, candidate_name in vote["choices"].items():
            if candidate_name == "ABSTAIN":
                key = f"ABSTAIN::{pos}"
                TALLY_MAP[key] = TALLY_MAP.get(key, 0) + 1
            else:
                TALLY_MAP[candidate_name] = TALLY_MAP.get(candidate_name, 0) + 1
        year_key = vote.get("year_level", vote.get("department"))
        if year_key in ELECTION_DATA["departments"]:
            dept = ELECTION_DATA["departments"][year_key]
            if dept["voted"] < dept["registered"]:
                dept["voted"] += 1
        ELECTION_DATA["hourly_flow"]["6:00 PM"] += 1
        PROCESSED_QUEUE_COUNT += 1


# ==========================================
# SINGLE-FILE HTML TEMPLATE
# ==========================================
BASE_LAYOUT = """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Vote-Verify Elections</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
  <style>
    @import url('https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&display=swap');
    body {
      font-family: 'Plus Jakarta Sans', system-ui, -apple-system, sans-serif;
      background-color: #fbf5e6;
      overflow-x: hidden;
      position: relative;
    }
    /* Animated Tech Grid & Floating Ambient Orbs (PUP ACCESS-inspired) */
    .bg-grid-layer {
      position: fixed;
      inset: 0;
      z-index: -2;
      background-image:
        linear-gradient(to right, rgba(16, 45, 84, 0.055) 1px, transparent 1px),
        linear-gradient(to bottom, rgba(16, 45, 84, 0.055) 1px, transparent 1px);
      background-size: 40px 40px;
      mask-image: radial-gradient(ellipse at center, black 40%, transparent 90%);
      -webkit-mask-image: radial-gradient(ellipse at center, black 40%, transparent 90%);
      animation: gridDrift 28s linear infinite;
    }
    @keyframes gridDrift {
      0% { background-position: 0 0; }
      100% { background-position: 40px 40px; }
    }
    .ambient-orb {
      position: fixed;
      border-radius: 9999px;
      filter: blur(85px);
      z-index: -1;
      opacity: 0.42;
      pointer-events: none;
      animation: floatOrb 18s ease-in-out infinite alternate;
    }
    .orb-1 {
      width: 420px; height: 420px;
      background: #ff643c;
      top: -120px; left: -100px;
    }
    .orb-2 {
      width: 380px; height: 380px;
      background: #102d54;
      bottom: -100px; right: -80px;
      animation-duration: 22s;
      animation-delay: -5s;
    }
    .orb-3 {
      width: 300px; height: 300px;
      background: #801b12;
      top: 40%; left: 55%;
      opacity: 0.2;
      animation-duration: 25s;
      animation-delay: -10s;
    }
    @keyframes floatOrb {
      0% { transform: translate(0, 0) scale(1); }
      50% { transform: translate(40px, -30px) scale(1.08); }
      100% { transform: translate(-25px, 35px) scale(0.96); }
    }
    @keyframes fadeSlideUp {
      from { opacity: 0; transform: translateY(14px); }
      to { opacity: 1; transform: translateY(0); }
    }
    .page-enter {
      animation: fadeSlideUp 0.45s cubic-bezier(0.16, 1, 0.3, 1) forwards;
    }
    .no-scrollbar::-webkit-scrollbar { display: none; }
    .no-scrollbar { -ms-overflow-style: none; scrollbar-width: none; }
    .candidate-card {
      transition: transform 0.35s cubic-bezier(0.16, 1, 0.3, 1),
                  box-shadow 0.35s ease,
                  border-color 0.35s ease;
    }
    .candidate-card:hover {
      transform: translateY(-8px) scale(1.03);
      box-shadow: 0 22px 40px -12px rgba(128, 27, 18, 0.25);
      border-color: #ff643c;
    }
    .glass-card {
      background: rgba(255, 255, 255, 0.82);
      backdrop-filter: blur(14px);
      -webkit-backdrop-filter: blur(14px);
      border: 1px solid rgba(227, 217, 195, 0.85);
      box-shadow: 0 12px 32px -12px rgba(16, 45, 84, 0.1);
    }
    .modal-backdrop { transition: opacity 0.25s ease; }
    .modal-content { transition: transform 0.3s cubic-bezier(0.16, 1, 0.3, 1), opacity 0.25s ease; }
  </style>
</head>
<body class="text-[#102d54] min-h-screen">
  <!-- Animated Background Layers -->
  <div class="bg-grid-layer"></div>
  <div class="ambient-orb orb-1"></div>
  <div class="ambient-orb orb-2"></div>
  <div class="ambient-orb orb-3"></div>

  <!-- Navbar -->
  <nav class="bg-white/85 backdrop-blur-md border-b border-[#e3d9c3]/70 px-4 sm:px-6 sticky top-0 z-40 shadow-sm">
    <div class="max-w-7xl mx-auto h-16 flex items-center justify-between gap-2">
      <a href="/" class="text-lg sm:text-xl font-bold flex items-center gap-2 shrink-0 transition hover:scale-105">
        <span class="w-8 h-8 sm:w-9 sm:h-9 rounded-xl bg-gradient-to-br from-[#ff643c] to-[#801b12] text-white flex items-center justify-center shadow-md text-sm sm:text-base">🗳️</span>
        <span><span class="text-[#102d54]">Vote-Verify</span> <span class="text-[#801b12]">Elections</span></span>
      </a>

      <!-- Desktop Menu -->
      <div class="hidden lg:flex items-center gap-1 xl:gap-3 text-sm font-medium h-full">
        <a href="/" class="h-full flex items-center px-2.5 hover:text-[#ff643c] transition">Home</a>
        <a href="/register" class="h-full flex items-center px-2.5 hover:text-[#ff643c] transition">Register</a>
        <a href="/login" class="h-full flex items-center px-2.5 hover:text-[#ff643c] transition">Login</a>
        <a href="/candidates" class="h-full flex items-center px-2.5 hover:text-[#ff643c] transition">Candidates</a>
        <a href="/ballot" class="h-full flex items-center px-2.5 hover:text-[#ff643c] transition">Digital Ballot</a>
        <a href="/receipt" class="h-full flex items-center px-2.5 hover:text-[#ff643c] transition">Receipt</a>
        <a href="/dashboard" class="h-full flex items-center px-2.5 hover:text-[#ff643c] transition">Live Dashboard</a>
        {% if user_is_admin %}
          <a href="/admin" class="px-3.5 py-1.5 rounded-full bg-orange-50 border border-orange-200 text-[#801b12] font-bold hover:bg-[#801b12] hover:text-white transition">Admin</a>
        {% else %}
          <a href="/admin-login" class="px-3 py-1.5 rounded-full bg-gray-100 border border-gray-200 text-gray-600 text-xs font-bold hover:bg-[#102d54] hover:text-white transition">Admin Login</a>
        {% endif %}
        {% if user %}
          <a href="/logout" class="px-3.5 py-1.5 rounded-full bg-[#fdf8ec] border border-gray-300 text-xs font-bold shadow-sm hover:border-[#ff643c] transition" title="Click to log out">
            {{ user.full_name.split(',')[0] }} ✕
          </a>
        {% else %}
          <span class="px-3.5 py-1.5 rounded-full bg-[#fdf8ec] border border-gray-300 text-xs font-bold shadow-sm">Guest</span>
        {% endif %}
      </div>

      <!-- Mobile & iPad Controls -->
      <div class="flex items-center gap-2 lg:hidden shrink-0">
        {% if user %}
          <a href="/logout" class="px-3 py-1 rounded-full bg-[#fdf8ec] border border-gray-300 text-xs font-bold">{{ user.full_name.split(',')[0] }} ✕</a>
        {% else %}
          <span class="px-3 py-1 rounded-full bg-[#fdf8ec] border border-gray-300 text-xs font-bold">Guest</span>
        {% endif %}
        <button type="button" onclick="document.getElementById('mobile-nav').classList.toggle('hidden')"
          class="p-2 rounded-xl border border-[#e3d9c3] bg-white text-[#102d54] hover:bg-orange-50 transition" aria-label="Toggle Menu">
          ☰
        </button>
      </div>
    </div>

    <!-- Collapsible Mobile Dropdown -->
    <div id="mobile-nav" class="hidden lg:hidden pb-4 pt-2 border-t border-[#e3d9c3]/70 space-y-1 text-sm font-semibold">
      <a href="/" class="block px-3 py-2 rounded-xl hover:bg-orange-50">Home</a>
      <a href="/register" class="block px-3 py-2 rounded-xl hover:bg-orange-50">Register</a>
      <a href="/login" class="block px-3 py-2 rounded-xl hover:bg-orange-50">Login</a>
      <a href="/candidates" class="block px-3 py-2 rounded-xl hover:bg-orange-50">Candidates</a>
      <a href="/ballot" class="block px-3 py-2 rounded-xl hover:bg-orange-50">Digital Ballot</a>
      <a href="/receipt" class="block px-3 py-2 rounded-xl hover:bg-orange-50">Receipt</a>
      <a href="/dashboard" class="block px-3 py-2 rounded-xl hover:bg-orange-50">Live Dashboard</a>
      {% if user_is_admin %}
        <a href="/admin" class="block px-3 py-2 rounded-xl bg-orange-50 text-[#801b12] font-bold">Admin Dashboard</a>
      {% else %}
        <a href="/admin-login" class="block px-3 py-2 rounded-xl bg-gray-100 text-gray-700 font-bold">Admin Login</a>
      {% endif %}
    </div>
  </nav>

  <main class="max-w-6xl mx-auto p-4 sm:p-6 page-enter">
    __CONTENT__
  </main>
</body>
</html>
"""


def render_page(content_html, **kwargs):
    full_html = BASE_LAYOUT.replace("__CONTENT__", content_html)
    return render_template_string(
        full_html,
        user=session.get("user"),
        user_is_admin=is_admin(),
        voting_open=ELECTION_DATA["voting_open"],
        **kwargs,
    )


# ==========================================
# ROUTES
# ==========================================
@app.route("/")
def home():
    html = """
    <div class="text-center py-10">
      <span class="bg-[#ffb39c]/90 text-[#801b12] text-xs font-extrabold px-4 py-1.5 rounded-full shadow-sm">
        SY 2026–2027 General Elections • Interactive Prototype
      </span>
      <h1 class="text-4xl md:text-6xl font-extrabold mt-5 tracking-tight">
        Transparent, Simple, Secure <span class="text-[#801b12]">Digital Voting</span>
      </h1>
      <div class="max-w-2xl mx-auto mt-6 bg-gradient-to-r from-[#5a0f0c] via-[#102d54] to-[#d9532f] text-white p-4 rounded-2xl text-sm shadow-lg">
        The official, tamper-proof electoral platform for authorized electors. Cast your ballot securely, track real-time turnout, and verify with cryptographic receipts.
      </div>
      <div class="flex flex-wrap justify-center gap-4 mt-7">
        <a href="/register" class="bg-[#ff643c] hover:bg-[#ea522c] text-white px-7 py-3.5 rounded-xl font-bold shadow-lg transition hover:-translate-y-0.5">Register to Vote →</a>
        <a href="/dashboard" class="glass-card text-[#ff643c] hover:text-[#801b12] px-7 py-3.5 rounded-xl font-bold transition hover:-translate-y-0.5">View Live Dashboard</a>
      </div>

      <div class="grid md:grid-cols-3 gap-6 mt-12 text-left">
        <div class="glass-card p-6 rounded-2xl">
          <p class="text-sm font-bold text-[#102d54]">👥 Registered Voters</p>
          <p class="text-4xl font-extrabold mt-2">{{ "{:,}".format(stats.registered) }}</p>
          <p class="text-xs font-semibold text-[#ff643c] mt-1">Total eligible voters</p>
        </div>
        <div class="glass-card p-6 rounded-2xl">
          <p class="text-sm font-bold text-[#102d54]">📊 Voter Turnout</p>
          <p class="text-4xl font-extrabold mt-2">{{ stats.turnout }}%</p>
          <div class="w-full bg-orange-100 h-2.5 rounded-full mt-3 overflow-hidden">
            <div class="bg-[#ff643c] h-2.5 rounded-full transition-all duration-500" style="width: {{ stats.turnout }}%"></div>
          </div>
        </div>
        <div class="glass-card p-6 rounded-2xl">
          <p class="text-sm font-bold text-[#102d54]">✅ Ballot Structure</p>
          <p class="text-4xl font-extrabold mt-2">{{ pos_count }} Positions</p>
          <p class="text-xs font-semibold text-[#ff643c] mt-1">Executive, Secretariat &amp; Representatives</p>
        </div>
      </div>
    </div>
    """
    return render_page(html, stats=get_stats(), pos_count=len(POSITION_ORDER))


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))


@app.route("/admin-login", methods=["GET", "POST"])
def admin_login():
    error = None
    if request.method == "POST":
        password = request.form.get("password", "")
        if password == ADMIN_PASSWORD:
            session["is_admin"] = True
            return redirect(url_for("admin"))
        error = "Incorrect admin password."
    html = """
    <div class="max-w-md mx-auto mt-12 glass-card p-8 rounded-3xl">
      <h2 class="text-2xl font-extrabold text-[#102d54]">Admin Access</h2>
      <p class="text-xs text-gray-500 mt-1">Only authorized election administrators can open the Admin Dashboard.</p>
      {% if error %}
        <div class="mt-4 bg-red-50 border border-red-200 text-red-700 text-xs font-bold p-3 rounded-xl">{{ error }}</div>
      {% endif %}
      <form method="POST" class="mt-5 space-y-4">
        <div>
          <label class="text-xs font-bold">Admin Password</label>
          <input type="password" name="password" required placeholder="Enter admin password"
                 class="w-full border border-[#e3d9c3] rounded-xl p-2.5 text-sm bg-[#fdf8ec] mt-1">
        </div>
        <button type="submit" class="w-full bg-[#102d54] hover:bg-[#193f73] text-white font-bold py-3 rounded-xl shadow transition">
          Unlock Admin Dashboard →
        </button>
      </form>
    </div>
    """
    return render_page(html, error=error)


@app.route("/register", methods=["GET", "POST"])
def register():
    message = None
    error = None
    if request.method == "POST":
        student_no = request.form.get("student_no", "").strip().upper()
        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip()
        department = request.form.get("department", "COMPUTER ENGINEERING").strip() or "COMPUTER ENGINEERING"
        year_level = request.form.get("year_level", "1st Year").strip()
        section = request.form.get("section", "").strip()
        pin = request.form.get("pin", "").strip()

        if student_no in APPROVED_VOTERS:
            error = f"Student Number {student_no} is already registered and approved. You can log in now."
        elif student_no in PENDING_VOTERS:
            error = f"Student Number {student_no} is already pending admin approval."
        else:
            PENDING_VOTERS[student_no] = {
                "student_no": student_no,
                "full_name": full_name,
                "email": email,
                "department": department,
                "year_level": year_level,
                "section": section,
                "pin": pin,
                "registered_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
            message = f"Registration submitted! Please wait for the admin to approve {student_no}. You will receive an email at {email} once approved."
    html = """
    <div class="max-w-lg mx-auto mt-8 glass-card p-8 rounded-3xl">
      <h2 class="text-2xl font-extrabold text-[#801b12]">Voter Registration</h2>
      <p class="text-xs text-gray-500 mt-1">Register first. Once the admin approves your account, you will receive an email confirmation and can log in to vote.</p>
      {% if error %}
        <div class="mt-4 bg-red-50 border border-red-200 text-red-700 text-xs font-bold p-3 rounded-xl">{{ error }}</div>
      {% endif %}
      {% if message %}
        <div class="mt-4 bg-emerald-50 border border-emerald-200 text-emerald-800 text-xs font-bold p-3 rounded-xl">✓ {{ message }}</div>
      {% endif %}
      <form method="POST" class="mt-5 space-y-3.5">
        <div>
          <label class="text-xs font-bold">Student Number</label>
          <input name="student_no" required placeholder="e.g. 2025-0000-MN-0" class="w-full border border-[#e3d9c3] rounded-xl p-2.5 text-sm bg-[#fdf8ec]">
        </div>
        <div>
          <label class="text-xs font-bold">Full Name</label>
          <input name="full_name" required placeholder="Last Name, First Name" class="w-full border border-[#e3d9c3] rounded-xl p-2.5 text-sm bg-[#fdf8ec]">
        </div>
        <div>
          <label class="text-xs font-bold">Email Address (for approval notification)</label>
          <input type="email" name="email" required placeholder="student@example.com" class="w-full border border-[#e3d9c3] rounded-xl p-2.5 text-sm bg-[#fdf8ec]">
        </div>
        <div>
          <label class="text-xs font-bold">Department</label>
          <select name="department" required class="w-full border border-[#e3d9c3] rounded-xl p-2.5 text-sm bg-[#fdf8ec] font-semibold">
            <option value="COMPUTER ENGINEERING" selected>COMPUTER ENGINEERING</option>
          </select>
        </div>
        <div class="grid grid-cols-2 gap-3">
          <div>
            <label class="text-xs font-bold">Year Level</label>
            <select name="year_level" class="w-full border border-[#e3d9c3] rounded-xl p-2.5 text-sm bg-[#fdf8ec]">
              <option value="1st Year">1st Year</option>
              <option value="2nd Year">2nd Year</option>
              <option value="3rd Year">3rd Year</option>
              <option value="4th Year">4th Year</option>
            </select>
          </div>
          <div>
            <label class="text-xs font-bold">Year &amp; Section</label>
            <input name="section" required placeholder="e.g. 2-2" class="w-full border border-[#e3d9c3] rounded-xl p-2.5 text-sm bg-[#fdf8ec]">
          </div>
        </div>
        <div>
          <label class="text-xs font-bold">Create 8-Digit Security PIN</label>
          <input type="password" name="pin" required maxlength="8" minlength="8" placeholder="••••••••" class="w-full border border-[#e3d9c3] rounded-xl p-2.5 text-sm bg-[#fdf8ec]">
        </div>
        <button type="submit" class="w-full bg-[#ff643c] hover:bg-[#ea522c] text-white font-bold py-3 rounded-xl shadow transition">
          Submit Registration →
        </button>
      </form>
      <p class="text-center text-xs text-gray-500 mt-4">Already approved? <a href="/login" class="font-bold text-[#801b12] hover:underline">Log in here</a></p>
    </div>
    """
    return render_page(html, error=error, message=message)


@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        student_no = request.form.get("student_no", "").strip().upper()
        pin = request.form.get("pin", "").strip()
        if student_no in VOTED_STUDENT_IDS:
            error = f"Student Number {student_no} has already voted. You cannot vote again."
        elif student_no in PENDING_VOTERS:
            error = f"Student Number {student_no} is still pending admin approval."
        elif student_no not in APPROVED_VOTERS:
            error = "Account not found. Please register first and wait for admin approval."
        elif APPROVED_VOTERS[student_no]["pin"] != pin:
            error = "Incorrect 8-Digit Security PIN."
        else:
            voter = APPROVED_VOTERS[student_no]
            session["user"] = {
                "student_no": voter["student_no"],
                "full_name": voter["full_name"],
                "email": voter["email"],
                "department": voter.get("department", "COMPUTER ENGINEERING"),
                "year_level": voter.get("year_level", "1st Year"),
                "section": voter.get("section", ""),
            }
            return redirect(url_for("ballot"))
    html = """
    <div class="max-w-4xl mx-auto mt-8 grid md:grid-cols-2 rounded-3xl overflow-hidden shadow-xl glass-card">
      <div class="bg-gradient-to-br from-[#5a0f0c] via-[#102d54] to-[#d9532f] text-white p-10 flex flex-col justify-between">
        <div>
          <h2 class="text-3xl font-extrabold leading-tight">Sign in to access your ballot</h2>
          <p class="text-sm text-gray-200 mt-3">Only admin-approved voters can log in and cast a single ballot.</p>
          <ul class="mt-6 space-y-3 text-sm">
            <li>🟠 Register &amp; Wait for Admin Approval</li>
            <li>🟠 One Vote Per Student (Duplicate Blocked)</li>
            <li>🟠 Instant Receipt &amp; Verification Code</li>
          </ul>
        </div>
        <a href="/register" class="text-xs border border-white/50 hover:bg-white/15 rounded-full px-4 py-1.5 w-fit font-semibold transition">New voter? Register here →</a>
      </div>
      <form method="POST" class="p-8 space-y-4 bg-white/90">
        <h3 class="text-2xl font-extrabold text-[#801b12]">Voter Login</h3>
        {% if error %}
          <div class="bg-red-50 border border-red-200 text-red-700 text-xs font-bold p-3 rounded-xl">{{ error }}</div>
        {% endif %}
        <div>
          <label class="text-xs font-bold">Student Number</label>
          <input name="student_no" required placeholder="e.g. 2025-0000-MN-0" class="w-full border border-[#e3d9c3] rounded-xl p-2.5 text-sm bg-[#fdf8ec]">
        </div>
        <div>
          <label class="text-xs font-bold">8-Digit Security PIN</label>
          <input type="password" name="pin" required maxlength="8" minlength="8" placeholder="••••••••" class="w-full border border-[#e3d9c3] rounded-xl p-2.5 text-sm bg-[#fdf8ec]">
        </div>
        <button type="submit" class="w-full bg-[#ff643c] hover:bg-[#ea522c] text-white font-bold py-3 rounded-xl shadow transition">
          Verify &amp; Proceed →
        </button>
        <p class="text-center text-xs text-gray-500 pt-2">
          Haven't registered yet? <a href="/register" class="font-bold text-[#801b12] hover:underline">Register now</a>
        </p>
      </form>
    </div>
    """
    return render_page(html, error=error)


@app.route("/candidates")
def candidates():
    # Group candidates by partylist preserving PARTYLIST_OPTIONS order
    grouped = {}
    for p in PARTYLIST_OPTIONS:
        grouped[p] = []
    for c in CANDIDATES:
        party = c.get("partylist", "INDEPENDENT").strip().upper() or "INDEPENDENT"
        grouped.setdefault(party, []).append(c)
    # Remove empty partylist sections
    grouped = {p: cands for p, cands in grouped.items() if cands}

    html = """
    <div class="text-center mb-10">
      <span class="bg-[#ffb39c]/90 text-[#801b12] text-xs font-extrabold px-3.5 py-1 rounded-full">
        SY 2026–2027 • Swipe each partylist row &amp; click any card for full details
      </span>
      <h1 class="text-3xl md:text-4xl font-extrabold text-[#102d54] mt-3">Official List of Candidates</h1>
    </div>

    <div class="space-y-12">
      {% for party_name, party_cands in grouped_candidates.items() %}
      <section class="relative">
        <div class="flex flex-wrap items-center justify-between gap-2 px-4 mb-2">
          <div class="flex items-center gap-3">
            <span class="px-4 py-1.5 rounded-full text-xs font-extrabold uppercase tracking-wider shadow-sm
              {{ 'bg-gradient-to-r from-[#ff643c] to-[#801b12] text-white' if party_name == 'LAWIG PARTY'
                 else ('bg-gradient-to-r from-[#102d54] to-[#1e4b85] text-white' if party_name == 'SELFIE PARTY'
                 else 'bg-gray-200 text-[#102d54]') }}">
              {{ party_name }}
            </span>
            <span class="text-xs font-semibold text-gray-500">{{ party_cands|length }} Candidate{{ 's' if party_cands|length != 1 else '' }}</span>
          </div>
        </div>

        <button onclick="scrollCarousel('carousel-{{ loop.index }}', -1)" aria-label="Previous"
          class="hidden md:flex absolute -left-4 top-[56%] -translate-y-1/2 z-20 w-11 h-11 rounded-full glass-card text-[#801b12] items-center justify-center font-bold hover:bg-[#ff643c] hover:text-white transition">
          ←
        </button>
        <button onclick="scrollCarousel('carousel-{{ loop.index }}', 1)" aria-label="Next"
          class="hidden md:flex absolute -right-4 top-[56%] -translate-y-1/2 z-20 w-11 h-11 rounded-full glass-card text-[#801b12] items-center justify-center font-bold hover:bg-[#ff643c] hover:text-white transition">
          →
        </button>

        <div id="carousel-{{ loop.index }}"
             class="flex gap-5 overflow-x-auto snap-x snap-mandatory scroll-smooth no-scrollbar px-4 py-6">
          {% for c in party_cands %}
          <div onclick="openCandidateModal(this)"
               data-name="{{ c.name }}"
               data-position="{{ c.position }}"
               data-category="{{ c.category }}"
               data-partylist="{{ c.partylist or 'INDEPENDENT' }}"
               data-initials="{{ c.initials }}"
               data-photo="{{ c.photo or '' }}"
               data-platform="{{ c.platform }}"
               class="candidate-card snap-center shrink-0 w-[82vw] max-w-[288px] sm:w-72 glass-card rounded-3xl p-6 cursor-pointer flex flex-col justify-between text-center">
            <div>
              <div class="w-24 h-24 mx-auto rounded-2xl bg-gradient-to-br from-[#ff643c] to-[#801b12] text-white flex items-center justify-center text-2xl font-extrabold shadow-md overflow-hidden border-2 border-white">
                {% if c.photo %}
                  <img src="{{ c.photo }}" alt="{{ c.name }}" class="w-full h-full object-cover object-top"
                       onerror="this.style.display='none'; this.nextElementSibling.style.display='flex';">
                  <span class="hidden w-full h-full items-center justify-center">{{ c.initials }}</span>
                {% else %}
                  <span>{{ c.initials }}</span>
                {% endif %}
              </div>
              <h3 class="text-xl font-extrabold text-[#102d54] mt-4">{{ c.name }}</h3>
              <p class="text-xs font-bold text-[#ff643c] uppercase tracking-wider mt-1">{{ c.position }}</p>
              <p class="text-xs text-gray-500 mt-3 line-clamp-2">{{ c.platform }}</p>
            </div>
            <span class="mt-5 inline-block text-xs font-bold text-[#801b12] border-t border-gray-100 pt-3">
              Tap for full details →
            </span>
          </div>
          {% endfor %}
        </div>
      </section>
      {% endfor %}
    </div>

    <!-- Modal for Full Candidate Details -->
    <div id="cand-modal" class="fixed inset-0 bg-black/50 backdrop-blur-sm z-50 hidden items-center justify-center p-4 modal-backdrop" onclick="closeCandidateModal(event)">
      <div class="bg-white rounded-3xl max-w-md w-full p-8 shadow-2xl border border-gray-200 relative modal-content" onclick="event.stopPropagation()">
        <button onclick="closeCandidateModal()" class="absolute right-5 top-5 w-8 h-8 rounded-full bg-gray-100 hover:bg-gray-200 text-gray-700 font-bold text-sm">✕</button>
        <div class="flex items-center gap-4">
          <div class="w-20 h-20 rounded-2xl bg-gradient-to-br from-[#ff643c] to-[#801b12] text-white flex items-center justify-center text-2xl font-extrabold shadow-md overflow-hidden shrink-0">
            <img id="m-photo" src="" alt="" class="w-full h-full object-cover object-top hidden"
                 onerror="this.classList.add('hidden'); document.getElementById('m-initials').classList.remove('hidden');">
            <span id="m-initials"></span>
          </div>
          <div>
            <h2 id="m-name" class="text-2xl font-extrabold text-[#102d54]"></h2>
            <p id="m-position" class="text-xs font-bold text-[#ff643c] uppercase tracking-wider"></p>
            <div class="flex flex-wrap gap-1.5 mt-1">
              <span id="m-partylist" class="inline-block px-2.5 py-0.5 rounded-full bg-[#102d54] text-white text-[10px] font-bold"></span>
              <span id="m-category" class="inline-block px-2.5 py-0.5 rounded-full bg-orange-50 text-[#801b12] text-[10px] font-bold"></span>
            </div>
          </div>
        </div>
        <div class="mt-6 bg-[#fdf8ec] border border-[#e3d9c3] p-4 rounded-2xl">
          <p class="text-[11px] font-bold text-[#801b12] uppercase tracking-wider mb-1">Full Platform &amp; Vision</p>
          <p id="m-platform" class="text-sm text-[#102d54] leading-relaxed"></p>
        </div>
        <a href="/ballot" class="mt-6 block w-full text-center bg-[#ff643c] hover:bg-[#ea522c] text-white font-bold py-3 rounded-xl shadow transition">
          Vote in Digital Ballot →
        </a>
      </div>
    </div>

    <script>
      function scrollCarousel(id, direction) {
        const el = document.getElementById(id);
        if (el) el.scrollBy({ left: direction * 308, behavior: 'smooth' });
      }
      function openCandidateModal(card) {
        const photoUrl = card.dataset.photo;
        const imgEl = document.getElementById('m-photo');
        const initEl = document.getElementById('m-initials');
        initEl.textContent = card.dataset.initials;
        if (photoUrl) {
          imgEl.src = photoUrl;
          imgEl.alt = card.dataset.name;
          imgEl.classList.remove('hidden');
          initEl.classList.add('hidden');
        } else {
          imgEl.classList.add('hidden');
          initEl.classList.remove('hidden');
        }
        document.getElementById('m-name').textContent = card.dataset.name;
        document.getElementById('m-position').textContent = card.dataset.position;
        document.getElementById('m-partylist').textContent = card.dataset.partylist;
        document.getElementById('m-category').textContent = card.dataset.category + ' Slate';
        document.getElementById('m-platform').textContent = card.dataset.platform;
        const modal = document.getElementById('cand-modal');
        modal.classList.remove('hidden');
        modal.classList.add('flex');
      }
      function closeCandidateModal() {
        const modal = document.getElementById('cand-modal');
        modal.classList.add('hidden');
        modal.classList.remove('flex');
      }
    </script>
    """
    return render_page(html, grouped_candidates=grouped)


@app.route("/ballot", methods=["GET", "POST"])
def ballot():
    if not ELECTION_DATA["voting_open"]:
        closed_html = """
        <div class="max-w-xl mx-auto glass-card p-10 rounded-3xl text-center mt-8">
          <div class="w-16 h-16 mx-auto rounded-2xl bg-red-100 text-red-700 flex items-center justify-center text-3xl mb-4 shadow-sm">🔒</div>
          <h2 class="text-2xl font-extrabold text-[#102d54]">Voting is Currently Closed</h2>
          <p class="text-sm text-gray-500 mt-2">The election administrator has paused or closed ballot submissions. You can still view the live results and verify receipts.</p>
          <div class="flex justify-center gap-3 mt-6">
            <a href="/dashboard" class="bg-[#102d54] hover:bg-[#193f73] text-white font-bold px-5 py-2.5 rounded-xl text-sm transition">View Live Dashboard</a>
            <a href="/receipt" class="bg-white border border-gray-300 text-[#102d54] font-bold px-5 py-2.5 rounded-xl text-sm hover:bg-gray-50 transition">Verify Receipt</a>
          </div>
        </div>
        """
        return render_page(closed_html)
    if "user" not in session:
        return redirect(url_for("login"))

    if session["user"]["student_no"] in VOTED_STUDENT_IDS:
        already_html = """
        <div class="max-w-xl mx-auto glass-card p-10 rounded-3xl text-center mt-8">
          <div class="w-16 h-16 mx-auto rounded-2xl bg-emerald-100 text-emerald-700 flex items-center justify-center text-3xl mb-4 shadow-sm">✓</div>
          <h2 class="text-2xl font-extrabold text-[#102d54]">You Have Already Voted</h2>
          <p class="text-sm text-gray-500 mt-2">Our system recorded your ballot under <strong>{{ user.student_no }}</strong>. Multiple voting is strictly prohibited.</p>
          <div class="flex justify-center gap-3 mt-6">
            <a href="/receipt" class="bg-[#ff643c] hover:bg-[#ea522c] text-white font-bold px-5 py-2.5 rounded-xl text-sm transition">View Receipt</a>
            <a href="/dashboard" class="bg-white border border-gray-300 text-[#102d54] font-bold px-5 py-2.5 rounded-xl text-sm hover:bg-gray-50 transition">Live Dashboard</a>
          </div>
        </div>
        """
        return render_page(already_html)

    if request.method == "POST":
        user = session["user"]
        choices = {}
        for pos in POSITION_ORDER:
            val = request.form.get(pos)
            if val:
                choices[pos] = val

        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        raw = f"{user['student_no']}-{choices}-{datetime.now().isoformat()}"
        receipt_code = hashlib.sha256(raw.encode()).hexdigest()[:16].upper()

        VOTE_QUEUE.append(
            {
                "student_no": user["student_no"],
                "department": user.get("department", "COMPUTER ENGINEERING"),
                "year_level": user.get("year_level", "1st Year"),
                "section": user.get("section", ""),
                "choices": choices,
                "timestamp": timestamp,
            }
        )
        VOTED_STUDENT_IDS.add(user["student_no"])
        process_vote_queue()

        RECEIPTS_MAP[receipt_code] = {
            "code": receipt_code,
            "student_no": user["student_no"],
            "department": user.get("department", "COMPUTER ENGINEERING"),
            "year_level": user.get("year_level", ""),
            "section": user.get("section", ""),
            "choices": choices,
            "timestamp": timestamp,
        }
        session["last_receipt"] = receipt_code
        return redirect(url_for("receipt"))

    html = """
    <div class="max-w-3xl mx-auto glass-card p-8 rounded-3xl">
      <div class="flex flex-wrap justify-between items-center gap-3 pb-4 border-b border-gray-200 mb-6">
        <div>
          <h2 class="text-2xl font-extrabold text-[#102d54]">Official Digital Ballot</h2>
          <p class="text-xs text-gray-500">Voter: {{ user.full_name }} ({{ user.student_no }} • {{ user.department }} • {{ user.section }})</p>
        </div>
        <span class="px-3 py-1 rounded-full bg-[#fdf8ec] border border-[#e3d9c3] text-xs font-bold text-[#801b12]">SY 2026–2027</span>
      </div>
      <form method="POST" class="space-y-6">
        {% for pos in positions %}
          {% set pos_cands = candidates|selectattr('position', 'equalto', pos)|list %}
          {% if pos_cands %}
          <div>
            <h3 class="font-extrabold text-[#ff643c] border-b border-gray-200 pb-1.5 mb-3">{{ pos }}</h3>
            <div class="space-y-2.5">
              {% for c in pos_cands %}
              <label class="flex items-center gap-3.5 p-4 border border-gray-200 rounded-xl cursor-pointer bg-white/80 hover:border-[#ff643c] hover:bg-[#fdf8ec] transition">
                <input type="radio" name="{{ pos }}" value="{{ c.name }}" required class="w-4 h-4 accent-[#ff643c] shrink-0">
                <div class="w-12 h-12 rounded-xl bg-gradient-to-br from-[#ff643c] to-[#801b12] text-white flex items-center justify-center text-sm font-extrabold overflow-hidden shrink-0 shadow-sm">
                  {% if c.photo %}
                    <img src="{{ c.photo }}" alt="{{ c.name }}" class="w-full h-full object-cover object-top"
                         onerror="this.style.display='none'; this.nextElementSibling.style.display='flex';">
                    <span class="hidden w-full h-full items-center justify-center">{{ c.initials }}</span>
                  {% else %}
                    <span>{{ c.initials }}</span>
                  {% endif %}
                </div>
                <div class="flex-1">
                  <span class="font-bold text-[#102d54]">{{ c.name }}</span>
                  <span class="ml-2 text-[10px] font-bold px-2 py-0.5 rounded-full bg-[#102d54] text-white">{{ c.partylist or 'INDEPENDENT' }}</span>
                  <span class="ml-1 text-[10px] font-bold px-2 py-0.5 rounded-full bg-orange-50 text-[#801b12]">{{ c.category }}</span>
                  <p class="text-xs text-gray-500 mt-0.5">{{ c.platform }}</p>
                </div>
              </label>
              {% endfor %}

              <!-- ABSTAIN OPTION -->
              <label class="flex items-center gap-3.5 p-4 border border-dashed border-gray-300 rounded-xl cursor-pointer bg-gray-50/80 hover:border-[#102d54] hover:bg-gray-100 transition">
                <input type="radio" name="{{ pos }}" value="ABSTAIN" required class="w-4 h-4 accent-[#102d54] shrink-0">
                <div class="w-12 h-12 rounded-xl bg-gray-200 text-gray-600 flex items-center justify-center text-sm font-extrabold shrink-0">
                  —
                </div>
                <div class="flex-1">
                  <span class="font-bold text-gray-700">ABSTAIN</span>
                  <span class="ml-2 text-[10px] font-bold px-2 py-0.5 rounded-full bg-gray-200 text-gray-600">No Selection</span>
                  <p class="text-xs text-gray-500 mt-0.5">Choose this option if you do not wish to vote for any candidate in this position.</p>
                </div>
              </label>
            </div>
          </div>
          {% endif %}
        {% endfor %}
        <button type="submit" class="w-full bg-[#ff643c] hover:bg-[#ea522c] text-white font-bold py-3.5 rounded-xl shadow transition">
          Submit Ballot &amp; Generate Receipt →
        </button>
      </form>
    </div>
    """
    return render_page(html, candidates=CANDIDATES, positions=POSITION_ORDER)


@app.route("/receipt")
def receipt():
    lookup_code = request.args.get("code", "").strip().upper()
    code = lookup_code or session.get("last_receipt")
    data = RECEIPTS_MAP.get(code) if code else None
    not_found = bool(lookup_code and not data)
    html = """
    <div class="max-w-2xl mx-auto space-y-6">
      <div class="glass-card p-8 rounded-3xl text-center">
        {% if code and data %}
          <span class="inline-block bg-emerald-100 text-emerald-800 text-xs font-bold px-3 py-1 rounded-full mb-2">✓ Recorded &amp; Verified</span>
          <h2 class="text-2xl font-extrabold text-[#102d54]">Cryptographic Vote Receipt</h2>
          <p class="text-xs text-gray-500 mt-1">Timestamp: {{ data.timestamp }}</p>

          <div class="my-6 bg-[#fdf8ec] border-2 border-dashed border-[#ff643c] p-6 rounded-2xl text-center">
            <p class="text-[11px] font-bold text-[#801b12] uppercase tracking-wider">Verification Code (SHA-256)</p>
            <p class="text-2xl sm:text-3xl font-mono font-extrabold tracking-widest mt-1.5 text-[#102d54] break-all">{{ code }}</p>
            <div class="flex flex-wrap justify-center gap-4 mt-3 text-xs text-gray-600">
              <span>Student No: <strong class="text-[#102d54]">{{ data.student_no }}</strong></span>
              <span>Department: <strong class="text-[#102d54]">{{ data.department }}</strong></span>
              <span>Year &amp; Section: <strong class="text-[#102d54]">{{ data.section }}</strong></span>
            </div>
          </div>

          <div class="text-left text-sm space-y-1.5 bg-gray-50 border border-gray-200 p-4 rounded-xl">
            <p class="text-xs font-bold text-[#801b12] uppercase mb-2">Recorded Ballot Choices</p>
            {% for pos, cand in data.choices.items() %}
              <div class="flex justify-between">
                <span class="text-gray-500">{{ pos }}:</span>
                <strong class="{{ 'text-gray-500 italic' if cand == 'ABSTAIN' else 'text-[#102d54]' }}">{{ cand }}</strong>
              </div>
            {% endfor %}
          </div>
        {% else %}
          <h2 class="text-2xl font-extrabold text-[#102d54]">Digital Receipt Verification</h2>
          <p class="text-sm text-gray-500 mt-2">
            {% if not_found %}
              Walang nahanap na receipt para sa code na <strong>{{ lookup_code }}</strong>.
            {% else %}
              Wala ka pang naipapasang boto. Mag-login muna para makaboto o i-verify ang code sa ibaba.
            {% endif %}
          </p>
        {% endif %}
      </div>

      <div class="glass-card p-6 rounded-2xl">
        <h3 class="font-bold text-[#102d54] mb-1">Verify Another Receipt Code</h3>
        <form method="GET" action="/receipt" class="flex gap-2 mt-3">
          <input name="code" required placeholder="Enter 16-character verification code..."
                 class="flex-1 border border-[#e3d9c3] rounded-xl px-4 py-2 text-sm font-mono uppercase bg-[#fdf8ec]">
          <button type="submit" class="bg-[#102d54] hover:bg-[#193f73] text-white font-bold px-5 py-2 rounded-xl text-sm transition">Verify</button>
        </form>
      </div>
    </div>
    """
    return render_page(html, code=code, data=data, not_found=not_found, lookup_code=lookup_code)


@app.route("/admin", methods=["GET", "POST"])
def admin():
    if not is_admin():
        return redirect(url_for("admin_login"))
    message = None
    if request.method == "POST":
        action = request.form.get("action")
        if action == "approve_voter":
            sno = request.form.get("student_no", "").strip().upper()
            voter = PENDING_VOTERS.pop(sno, None)
            if voter:
                APPROVED_VOTERS[sno] = voter
                login_url = request.host_url.rstrip("/") + url_for("login")
                sent = send_approval_email(voter["email"], voter["full_name"], sno, login_url)
                note = "Approval email queued to send!" if sent else "Approved! (Email preview printed in console.)"
                message = f"Approved voter {voter['full_name']} ({sno}). {note}"
        elif action == "reject_voter":
            sno = request.form.get("student_no", "").strip().upper()
            voter = PENDING_VOTERS.pop(sno, None)
            if voter:
                message = f"Rejected registration for {voter['full_name']} ({sno})."
        elif action == "grant_admin":
            sno = request.form.get("student_no", "").strip().upper()
            if sno:
                AUTHORIZED_ADMINS.add(sno)
                message = f"Granted Admin access to {sno}."
        elif action == "revoke_admin":
            sno = request.form.get("student_no", "").strip().upper()
            if sno in AUTHORIZED_ADMINS and sno != "ADMIN":
                AUTHORIZED_ADMINS.discard(sno)
                message = f"Revoked Admin access from {sno}."
        elif action == "toggle_voting":
            ELECTION_DATA["voting_open"] = not ELECTION_DATA["voting_open"]
            status_text = "OPEN" if ELECTION_DATA["voting_open"] else "CLOSED"
            message = f"Voting status updated: {status_text}."
        elif action == "add":
            name = request.form.get("name", "").strip()
            position = request.form.get("position", "President")
            category = request.form.get("category", "Executive")
            partylist = request.form.get("partylist", "LAWIG PARTY").strip().upper() or "INDEPENDENT"
            platform = request.form.get("platform", "").strip()
            photo_url = save_uploaded_photo(request.files.get("photo"))
            if name:
                new_id = max([c["id"] for c in CANDIDATES], default=0) + 1
                CANDIDATES.append(
                    {
                        "id": new_id,
                        "name": name,
                        "position": position,
                        "category": category,
                        "partylist": partylist,
                        "initials": make_initials(name),
                        "photo": photo_url,
                        "platform": platform or "Committed to transparent and student-centered leadership.",
                    }
                )
                TALLY_MAP[name] = TALLY_MAP.get(name, 0)
                message = f"Added candidate: {name} ({position} • {partylist})"
        elif action == "edit":
            cid = int(request.form.get("id", 0))
            for c in CANDIDATES:
                if c["id"] == cid:
                    old_name = c["name"]
                    new_name = request.form.get("name", old_name).strip()
                    c["name"] = new_name
                    c["position"] = request.form.get("position", c["position"])
                    c["category"] = request.form.get("category", c["category"])
                    c["partylist"] = request.form.get("partylist", c.get("partylist", "LAWIG PARTY")).strip().upper() or "INDEPENDENT"
                    c["initials"] = make_initials(new_name)
                    c["platform"] = request.form.get("platform", c["platform"]).strip()
                    new_photo = save_uploaded_photo(request.files.get("photo"))
                    if new_photo:
                        c["photo"] = new_photo
                    if old_name != new_name:
                        TALLY_MAP[new_name] = TALLY_MAP.pop(old_name, 0)
                    message = f"Updated candidate: {new_name}"
                    break
        elif action == "delete":
            cid = int(request.form.get("id", 0))
            target = next((c for c in CANDIDATES if c["id"] == cid), None)
            if target:
                CANDIDATES.remove(target)
                TALLY_MAP.pop(target["name"], None)
                message = f"Removed candidate: {target['name']}"

    html = """
    <div class="space-y-6">
      <div class="flex flex-wrap justify-between items-center gap-3">
        <div>
          <h1 class="text-3xl font-extrabold text-[#102d54]">Admin Dashboard</h1>
          <p class="text-xs text-[#801b12] font-semibold">Approve voters, manage admin access, edit candidates, and control voting.</p>
        </div>
        <div class="flex items-center gap-2">
          <span class="px-3 py-1 rounded-full text-xs font-extrabold border {{ 'bg-emerald-50 text-emerald-700 border-emerald-200' if voting_open else 'bg-red-50 text-red-700 border-red-200' }}">
            {{ '● VOTING OPEN' if voting_open else '● VOTING CLOSED' }}
          </span>
          <span class="px-3 py-1 rounded-full bg-orange-100 text-[#801b12] text-xs font-bold">{{ candidates|length }} Active Candidates</span>
        </div>
      </div>

      {% if message %}
        <div class="bg-emerald-50 border border-emerald-200 text-emerald-800 text-xs font-bold p-3 rounded-xl shadow-sm">
          ✓ {{ message }}
        </div>
      {% endif %}

      <!-- Election Controls -->
      <div class="glass-card p-6 rounded-2xl flex flex-wrap items-center justify-between gap-4">
        <div>
          <h2 class="text-lg font-extrabold text-[#102d54]">Election Controls</h2>
          <p class="text-xs text-gray-500">Toggle voting access, test live turnout with simulated ballots, or reset all votes to 0.</p>
        </div>
        <div class="flex flex-wrap items-center gap-2.5">
          <form method="POST">
            <input type="hidden" name="action" value="toggle_voting">
            <button type="submit" class="px-4 py-2 rounded-xl text-xs font-extrabold text-white shadow transition {{ 'bg-red-600 hover:bg-red-700' if voting_open else 'bg-emerald-600 hover:bg-emerald-700' }}">
              {{ 'Close Voting' if voting_open else 'Open Voting' }}
            </button>
          </form>
          <button type="button" onclick="adminSimulateVotes()" class="bg-[#ff643c] hover:bg-[#ea522c] text-white text-xs font-extrabold px-4 py-2 rounded-xl shadow transition">
            + Simulate +25 Votes
          </button>
          <button type="button" onclick="adminResetVotes()" class="bg-white hover:bg-red-50 border border-red-200 text-red-700 text-xs font-extrabold px-4 py-2 rounded-xl shadow-sm transition">
            Reset Votes to 0
          </button>
        </div>
      </div>

      <!-- Pending Voter Registrations & Approval -->
      <div class="glass-card p-6 rounded-2xl">
        <div class="flex justify-between items-center mb-4">
          <div>
            <h2 class="text-lg font-extrabold text-[#102d54]">Pending Voter Registrations</h2>
            <p class="text-xs text-gray-500">Approve voters to let them log in and trigger an automated email confirmation.</p>
          </div>
          <span class="px-3 py-1 rounded-full bg-amber-100 text-amber-800 text-xs font-bold">{{ pending_voters|length }} Pending</span>
        </div>
        {% if pending_voters %}
          <div class="space-y-3">
            {% for sno, v in pending_voters.items() %}
            <div class="flex flex-wrap items-center justify-between gap-3 bg-[#fdf8ec] p-4 rounded-xl border border-[#e3d9c3]">
              <div>
                <p class="font-bold text-sm text-[#102d54]">{{ v.full_name }} <span class="text-xs font-mono text-[#801b12]">({{ sno }})</span></p>
                <p class="text-xs text-gray-600">{{ v.email }} • {{ v.department }} • {{ v.year_level }} ({{ v.section }})</p>
              </div>
              <div class="flex gap-2">
                <form method="POST">
                  <input type="hidden" name="student_no" value="{{ sno }}">
                  <button type="submit" name="action" value="approve_voter" class="bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-bold px-3.5 py-2 rounded-lg transition">Approve &amp; Email</button>
                </form>
                <form method="POST">
                  <input type="hidden" name="student_no" value="{{ sno }}">
                  <button type="submit" name="action" value="reject_voter" class="bg-red-600 hover:bg-red-700 text-white text-xs font-bold px-3.5 py-2 rounded-lg transition">Reject</button>
                </form>
              </div>
            </div>
            {% endfor %}
          </div>
        {% else %}
          <p class="text-xs text-gray-500 italic">No pending registrations right now.</p>
        {% endif %}
      </div>

      <!-- Grant / Revoke Admin Access -->
      <div class="glass-card p-6 rounded-2xl">
        <h2 class="text-lg font-extrabold text-[#102d54] mb-1">Admin Access Control</h2>
        <p class="text-xs text-gray-500 mb-3">Grant a Student Number access to view the Admin button and open this dashboard.</p>
        <form method="POST" class="flex gap-2 mb-3">
          <input type="hidden" name="action" value="grant_admin">
          <input name="student_no" required placeholder="Student Number (e.g. 2025-0000-MN-0)" class="flex-1 border border-[#e3d9c3] rounded-xl p-2 text-sm bg-[#fdf8ec]">
          <button type="submit" class="bg-[#102d54] hover:bg-[#193f73] text-white text-xs font-bold px-4 py-2 rounded-xl transition">Grant Admin</button>
        </form>
        <div class="flex flex-wrap gap-2">
          {% for adm in authorized_admins %}
            <span class="inline-flex items-center gap-2 px-3 py-1 rounded-full bg-orange-50 border border-orange-200 text-xs font-bold text-[#801b12]">
              {{ adm }}
              {% if adm != 'ADMIN' %}
                <form method="POST" class="inline">
                  <input type="hidden" name="action" value="revoke_admin">
                  <input type="hidden" name="student_no" value="{{ adm }}">
                  <button type="submit" class="text-red-600 hover:text-red-800 font-extrabold">✕</button>
                </form>
              {% endif %}
            </span>
          {% endfor %}
        </div>
      </div>

      <!-- Add New Candidate Form (with Partylist & Insert Pic) -->
      <div class="glass-card p-6 rounded-2xl">
        <h2 class="text-lg font-extrabold text-[#102d54] mb-4">+ Add New Candidate</h2>
        <form method="POST" enctype="multipart/form-data" class="grid md:grid-cols-5 gap-3">
          <input type="hidden" name="action" value="add">
          <input name="name" required placeholder="Full Name" class="border border-[#e3d9c3] rounded-xl p-2.5 text-sm bg-[#fdf8ec]">
          <select name="partylist" class="border border-[#e3d9c3] rounded-xl p-2.5 text-sm bg-[#fdf8ec] font-semibold">
            {% for pl in partylists %}
              <option value="{{ pl }}">{{ pl }}</option>
            {% endfor %}
          </select>
          <select name="position" class="border border-[#e3d9c3] rounded-xl p-2.5 text-sm bg-[#fdf8ec]">
            {% for p in positions %}
              <option value="{{ p }}">{{ p }}</option>
            {% endfor %}
          </select>
          <select name="category" class="border border-[#e3d9c3] rounded-xl p-2.5 text-sm bg-[#fdf8ec]">
            <option value="Executive">Executive</option>
            <option value="Secretariat">Secretariat</option>
            <option value="Representatives">Representatives</option>
          </select>
          <button type="submit" class="bg-[#ff643c] hover:bg-[#ea522c] text-white font-bold rounded-xl text-sm shadow transition">Add Candidate</button>
          <input name="platform" placeholder="Platform / Short Description" class="md:col-span-3 border border-[#e3d9c3] rounded-xl p-2.5 text-sm bg-[#fdf8ec]">
          <label class="md:col-span-2 flex items-center gap-2 border border-dashed border-[#ff643c] rounded-xl px-3 py-2 bg-[#fdf8ec] cursor-pointer text-xs font-bold text-[#801b12]">
            <span>📷 Insert Pic:</span>
            <input type="file" name="photo" accept="image/*" class="text-xs font-normal text-gray-600 file:mr-2 file:py-1 file:px-2.5 file:rounded-lg file:border-0 file:bg-[#ff643c] file:text-white file:text-xs file:font-bold file:cursor-pointer">
          </label>
        </form>
      </div>

      <!-- Edit / Delete Existing Candidates -->
      <div class="glass-card p-6 rounded-2xl">
        <h2 class="text-lg font-extrabold text-[#102d54] mb-4">Edit or Remove Candidates</h2>
        <div class="space-y-4">
          {% for c in candidates %}
          <form method="POST" enctype="multipart/form-data" class="grid md:grid-cols-12 gap-2 items-center bg-[#fdf8ec] p-4 rounded-xl border border-[#e3d9c3]">
            <input type="hidden" name="id" value="{{ c.id }}">
            <input name="name" value="{{ c.name }}" class="md:col-span-3 border border-[#e3d9c3] rounded-lg p-2 text-sm bg-white font-semibold">
            <select name="partylist" class="md:col-span-2 border border-[#e3d9c3] rounded-lg p-2 text-xs bg-white font-bold text-[#102d54]">
              {% for pl in partylists %}
                <option value="{{ pl }}" {{ 'selected' if c.get('partylist', 'INDEPENDENT') == pl else '' }}>{{ pl }}</option>
              {% endfor %}
            </select>
            <select name="position" class="md:col-span-2 border border-[#e3d9c3] rounded-lg p-2 text-xs bg-white">
              {% for p in positions %}
                <option value="{{ p }}" {{ 'selected' if c.position == p else '' }}>{{ p }}</option>
              {% endfor %}
            </select>
            <select name="category" class="md:col-span-2 border border-[#e3d9c3] rounded-lg p-2 text-xs bg-white">
              {% for cat in ['Executive', 'Secretariat', 'Representatives'] %}
                <option value="{{ cat }}" {{ 'selected' if c.category == cat else '' }}>{{ cat }}</option>
              {% endfor %}
            </select>
            <div class="md:col-span-3 flex gap-2 justify-end">
              <button type="submit" name="action" value="edit" class="bg-[#102d54] hover:bg-[#193f73] text-white text-xs font-bold px-3.5 py-2 rounded-lg transition">Save</button>
              <button type="submit" name="action" value="delete" class="bg-red-600 hover:bg-red-700 text-white text-xs font-bold px-3.5 py-2 rounded-lg transition">Delete</button>
            </div>
            <input name="platform" value="{{ c.platform }}" class="md:col-span-8 border border-[#e3d9c3] rounded-lg p-2 text-xs bg-white mt-1">
            <label class="md:col-span-4 flex items-center gap-2 border border-dashed border-[#e3d9c3] rounded-lg px-2.5 py-1.5 bg-white mt-1 text-[11px] font-bold text-[#801b12] cursor-pointer">
              <span>📷</span>
              <input type="file" name="photo" accept="image/*" class="text-[11px] font-normal text-gray-500 w-full file:mr-2 file:py-0.5 file:px-2 file:rounded file:border-0 file:bg-orange-100 file:text-[#801b12] file:text-[10px] file:font-bold">
            </label>
          </form>
          {% endfor %}
        </div>
      </div>
    </div>
    <script>
      async function adminSimulateVotes() {
        const res = await fetch('/api/simulate', { method: 'POST' });
        if (res.ok) location.reload();
      }
      async function adminResetVotes() {
        const res = await fetch('/api/reset', { method: 'POST' });
        if (res.ok) location.reload();
      }
    </script>
    """
    return render_page(
        html,
        candidates=CANDIDATES,
        positions=POSITION_ORDER,
        partylists=PARTYLIST_OPTIONS,
        message=message,
        pending_voters=PENDING_VOTERS,
        authorized_admins=sorted(AUTHORIZED_ADMINS),
    )


@app.route("/dashboard")
def dashboard():
    leaders = get_leading_per_position()
    html = """
    <div class="flex flex-wrap justify-between items-center gap-3 mb-6">
      <div class="flex items-center gap-3">
        <h1 class="text-3xl font-extrabold">Election Live Dashboard</h1>
        <span class="text-xs font-extrabold px-3 py-1 rounded-full shadow-sm {{ 'bg-emerald-600 text-white' if voting_open else 'bg-red-600 text-white' }}">
          {{ '● LIVE • OPEN' if voting_open else '● CLOSED' }}
        </span>
      </div>
    </div>
    <div class="grid md:grid-cols-4 gap-4 mb-6">
      <div class="glass-card p-5 rounded-2xl">
        <p class="text-xs font-bold text-gray-500 uppercase tracking-wider">Registered Voters</p>
        <p class="text-3xl font-extrabold mt-1">{{ "{:,}".format(stats.registered) }}</p>
      </div>
      <div class="glass-card p-5 rounded-2xl">
        <p class="text-xs font-bold text-gray-500 uppercase tracking-wider">Votes Cast</p>
        <p class="text-3xl font-extrabold text-[#ff643c] mt-1">{{ stats.votes_cast }}</p>
      </div>
      <div class="glass-card p-5 rounded-2xl">
        <p class="text-xs font-bold text-gray-500 uppercase tracking-wider">Voter Turnout</p>
        <p class="text-3xl font-extrabold mt-1">{{ stats.turnout }}%</p>
      </div>
      <div class="glass-card p-5 rounded-2xl">
        <p class="text-xs font-bold text-gray-500 uppercase tracking-wider">Remaining Voters</p>
        <p class="text-3xl font-extrabold text-[#ff643c] mt-1">{{ stats.remaining }}</p>
      </div>
    </div>

    <!-- LEADING CANDIDATES PER POSITION -->
    <div class="glass-card p-6 rounded-2xl mb-6">
      <div class="flex flex-wrap justify-between items-center gap-2 mb-4">
        <div>
          <h3 class="font-extrabold text-lg text-[#102d54]">🏆 Leading Candidates by Position</h3>
          <p class="text-xs text-gray-500">Live Hash Map tally with photo and vote share percentage (including Abstain).</p>
        </div>
        <span class="px-3 py-1 rounded-full bg-orange-50 border border-orange-200 text-[11px] font-bold text-[#801b12]">Auto-Updated</span>
      </div>
      <div class="grid sm:grid-cols-2 lg:grid-cols-3 gap-4">
        {% for lead in leaders %}
        <div class="bg-[#fdf8ec] border border-[#e3d9c3] rounded-2xl p-4 flex flex-col justify-between gap-3">
          <div class="flex items-center gap-3.5">
            <div class="w-16 h-16 rounded-2xl bg-gradient-to-br from-[#ff643c] to-[#801b12] text-white flex items-center justify-center text-lg font-extrabold shadow-md overflow-hidden border-2 border-white shrink-0">
              {% if lead.photo %}
                <img src="{{ lead.photo }}" alt="{{ lead.name }}" class="w-full h-full object-cover object-top"
                     onerror="this.style.display='none'; this.nextElementSibling.style.display='flex';">
                <span class="hidden w-full h-full items-center justify-center">{{ lead.initials }}</span>
              {% else %}
                <span>{{ lead.initials }}</span>
              {% endif %}
            </div>
            <div class="min-w-0 flex-1">
              <p class="text-[10px] font-extrabold uppercase tracking-wider text-[#ff643c] truncate">{{ lead.position }}</p>
              <p class="font-extrabold text-base text-[#102d54] truncate">{{ lead.name }}</p>
              <p class="text-[10px] font-bold text-[#801b12] truncate">{{ lead.partylist }}</p>
              {% if lead.total_votes > 0 %}
                <p class="text-xs font-bold text-emerald-700 mt-0.5">{{ lead.pct }}% <span class="text-gray-500 font-semibold">({{ lead.votes }} / {{ lead.total_votes }} votes)</span></p>
              {% else %}
                <p class="text-xs font-semibold text-gray-400 mt-0.5">No votes yet (0.0%)</p>
              {% endif %}
            </div>
          </div>
          <div>
            <div class="w-full bg-orange-100 h-2 rounded-full overflow-hidden">
              <div class="bg-gradient-to-r from-[#ff643c] to-[#801b12] h-2 rounded-full transition-all duration-500" style="width: {{ lead.pct }}%"></div>
            </div>
            <div class="flex justify-between text-[10px] font-semibold text-gray-500 mt-1.5">
              <span>Leader Share: {{ lead.pct }}%</span>
              <span>Abstain: {{ lead.abstain_votes }} ({{ lead.abstain_pct }}%)</span>
            </div>
          </div>
        </div>
        {% endfor %}
      </div>
    </div>

    <div class="glass-card p-6 rounded-2xl mb-6">
      <h3 class="font-bold mb-4">Voter Turnout by Year Level</h3>
      <div class="grid md:grid-cols-2 gap-4">
        {% for dept, d in departments.items() %}
          {% set pct = ((d.voted / d.registered) * 100)|round|int %}
          <div>
            <div class="flex justify-between text-xs font-bold mb-1">
              <span>{{ dept }}</span>
              <span>{{ pct }}% ({{ d.voted }} / {{ d.registered }})</span>
            </div>
            <div class="w-full bg-orange-100 h-2.5 rounded-full">
              <div class="h-2.5 rounded-full transition-all duration-500" style="width: {{ pct }}%; background-color: {{ d.bar_color }}"></div>
            </div>
          </div>
        {% endfor %}
      </div>
    </div>
    <div class="grid md:grid-cols-2 gap-6 mb-6">
      <div class="bg-gradient-to-br from-[#5a0f0c] via-[#102d54] to-[#d9532f] text-white p-6 rounded-2xl shadow-xl flex flex-col">
        <h3 class="font-bold mb-3">Hourly Turnout Flow</h3>
        <div class="relative flex-1 min-h-[260px]">
          <canvas id="lineChart"></canvas>
        </div>
      </div>
      <div class="glass-card p-6 rounded-2xl flex flex-col">
        <h3 class="font-bold mb-3">Voter Share by Year Level</h3>
        <div class="relative flex-1 min-h-[260px] max-h-[300px]">
          <canvas id="donutChart"></canvas>
        </div>
      </div>
    </div>
    <div class="glass-card p-5 rounded-2xl grid md:grid-cols-3 gap-4 text-xs">
      <div><strong>Hash Set (votedStudentIds):</strong> {{ set_count }} unique IDs</div>
      <div><strong>FIFO Queue (voteQueue):</strong> {{ processed_count }} processed / {{ pending_count }} pending</div>
      <div><strong>Hash Map (tallyMap &amp; receiptsMap):</strong> {{ tally_count }} keys / {{ receipt_count }} receipts</div>
    </div>
    <script>
      new Chart(document.getElementById('lineChart'), {
        type: 'line',
        data: {
          labels: {{ hourly_flow.keys()|list|tojson }},
          datasets: [{ label: 'Votes', data: {{ hourly_flow.values()|list|tojson }}, borderColor: '#ff643c', tension: 0.3 }]
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { display: false } },
          scales: {
            x: { ticks: { color: '#fff' } },
            y: { beginAtZero: true, ticks: { color: '#fff' } }
          }
        }
      });
      const deptVotes = [{% for d in departments.values() %}{{ d.voted }},{% endfor %}];
      const totalVotes = deptVotes.reduce((a, b) => a + b, 0);
      new Chart(document.getElementById('donutChart'), {
        type: 'doughnut',
        data: {
          labels: totalVotes === 0 ? ['No votes yet'] : {{ departments.keys()|list|tojson }},
          datasets: [{
            data: totalVotes === 0 ? [1] : deptVotes,
            backgroundColor: totalVotes === 0 ? ['#efe8d8'] : ['#ff643c', '#f5ebd6', '#102d54', '#801b12']
          }]
        },
        options: {
          responsive: true,
          maintainAspectRatio: false
        }
      });
    </script>
    """
    return render_page(
        html,
        stats=get_stats(),
        leaders=leaders,
        departments=ELECTION_DATA["departments"],
        hourly_flow=ELECTION_DATA["hourly_flow"],
        set_count=len(VOTED_STUDENT_IDS),
        processed_count=PROCESSED_QUEUE_COUNT,
        pending_count=len(VOTE_QUEUE),
        tally_count=len(TALLY_MAP),
        receipt_count=len(RECEIPTS_MAP),
    )


@app.route("/api/simulate", methods=["POST"])
def simulate():
    if not is_admin():
        return jsonify({"error": "Unauthorized"}), 403
    year_keys = list(ELECTION_DATA["departments"].keys())
    for _ in range(25):
        yr = random.choice(year_keys)
        choices = {}
        for pos in POSITION_ORDER:
            pos_cands = [c["name"] for c in CANDIDATES if c["position"] == pos]
            if pos_cands:
                # 15% chance to simulate ABSTAIN, 85% candidate
                if random.random() < 0.15:
                    choices[pos] = "ABSTAIN"
                else:
                    choices[pos] = random.choice(pos_cands)
        VOTE_QUEUE.append(
            {
                "student_no": f"SIM-{random.randint(1000, 9999)}",
                "department": "COMPUTER ENGINEERING",
                "year_level": yr,
                "choices": choices,
                "timestamp": datetime.now().strftime("%H:%M:%S"),
            }
        )
    process_vote_queue()
    return jsonify(get_stats())


@app.route("/api/reset", methods=["POST"])
def reset():
    if not is_admin():
        return jsonify({"error": "Unauthorized"}), 403
    global PROCESSED_QUEUE_COUNT
    VOTED_STUDENT_IDS.clear()
    VOTE_QUEUE.clear()
    PROCESSED_QUEUE_COUNT = 0
    for k in list(TALLY_MAP.keys()):
        TALLY_MAP[k] = 0
    RECEIPTS_MAP.clear()
    for dept in ELECTION_DATA["departments"].values():
        dept["voted"] = 0
    for slot in ELECTION_DATA["hourly_flow"]:
        ELECTION_DATA["hourly_flow"][slot] = 0
    return jsonify(get_stats())


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
