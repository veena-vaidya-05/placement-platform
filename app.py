import os
import re
import json
import random
import sqlite3
from datetime import datetime
from dotenv import load_dotenv
from flask import Flask, render_template, request, redirect, url_for, session, jsonify, flash
from werkzeug.security import generate_password_hash, check_password_hash
from groq import Groq
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
from pypdf import PdfReader
import docx2txt

load_dotenv()  # reads variables from a .env file in the project root

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-secret-change-this")

DB_PATH = os.path.join(app.root_path, "instance", "app.db")
os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")  # loaded from .env
groq_client = Groq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            xp INTEGER DEFAULT 0,
            streak INTEGER DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS activity_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            activity TEXT NOT NULL,
            score TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
    """)
    conn.commit()
    conn.close()


def log_activity(user_id, activity, score=None):
    conn = get_db()
    conn.execute(
        "INSERT INTO activity_log (user_id, activity, score) VALUES (?, ?, ?)",
        (user_id, activity, score),
    )
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Question bank helpers (loads once, serves randomized / non-repeating sets)
# ---------------------------------------------------------------------------
def load_bank(name):
    path = os.path.join(app.root_path, "data", f"{name}.json")
    with open(path, "r") as f:
        return json.load(f)


CODING_BANK = load_bank("coding_questions")
APTITUDE_BANK = load_bank("aptitude_questions")
INTERVIEW_BANK = load_bank("interview_questions")
COMPANIES = load_bank("companies")  # dict keyed by slug, not a list -- load_bank just does json.load


# ---------------------------------------------------------------------------
# Resume / ATS analysis helpers
# ---------------------------------------------------------------------------
STOPWORDS_EXTRA = {"experience", "years", "work", "team", "using", "strong", "ability"}

COMMON_SECTIONS = ["education", "experience", "projects", "skills", "certifications", "summary"]


def extract_text_from_resume(file_storage):
    filename = file_storage.filename.lower()
    if filename.endswith(".pdf"):
        reader = PdfReader(file_storage)
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    elif filename.endswith(".docx"):
        # docx2txt needs a path-like or file-like; save to a temp buffer
        tmp_path = "/tmp/_resume_tmp.docx"
        file_storage.save(tmp_path)
        text = docx2txt.process(tmp_path)
        os.remove(tmp_path)
        return text
    else:
        return file_storage.read().decode("utf-8", errors="ignore")


def compute_ats_score(resume_text, jd_text):
    vectorizer = TfidfVectorizer(stop_words="english")
    tfidf = vectorizer.fit_transform([resume_text, jd_text])
    score = cosine_similarity(tfidf[0:1], tfidf[1:2])[0][0]
    return round(score * 100, 1)


def find_missing_keywords(resume_text, jd_text, top_n=12):
    vectorizer = TfidfVectorizer(stop_words="english", max_features=60)
    tfidf = vectorizer.fit_transform([jd_text])
    scores = tfidf.toarray()[0]
    terms = vectorizer.get_feature_names_out()
    ranked = sorted(zip(terms, scores), key=lambda x: x[1], reverse=True)

    resume_lower = resume_text.lower()
    missing = []
    for term, score in ranked:
        if term in STOPWORDS_EXTRA or len(term) < 3:
            continue
        if term not in resume_lower:
            missing.append(term)
        if len(missing) >= top_n:
            break
    return missing


def check_formatting_flags(resume_text):
    flags = []
    lower = resume_text.lower()
    word_count = len(resume_text.split())

    if word_count < 150:
        flags.append("Resume looks very short -- may be missing detail on projects/experience.")
    if word_count > 1200:
        flags.append("Resume is quite long -- consider trimming to 1 page for early-career roles.")
    if not re.search(r"[\w\.-]+@[\w\.-]+\.\w+", resume_text):
        flags.append("No email address detected -- make sure contact info is text, not an image.")
    if not re.search(r"(\+?\d[\d\-\s]{8,}\d)", resume_text):
        flags.append("No phone number detected.")

    missing_sections = [s for s in COMMON_SECTIONS if s not in lower and s != "summary"]
    if missing_sections:
        flags.append(f"Missing/unclear sections: {', '.join(missing_sections)}.")

    if resume_text.count("\t") > 20:
        flags.append("Heavy use of tables/tabs detected -- some ATS parsers mis-read tabular layouts.")

    if not flags:
        flags.append("No major formatting red flags detected.")
    return flags


def get_fresh_questions(bank, session_key, count=5, category=None):
    """
    Returns `count` questions the user hasn't seen in this browser session yet.
    Once the bank is exhausted it resets, so it never just dead-ends.
    """
    pool = bank if category is None else [q for q in bank if q["category"] == category]
    seen = session.get(session_key, [])
    unseen = [q for q in pool if q["id"] not in seen]

    if len(unseen) < count:
        seen = []  # reset rotation
        unseen = pool[:]

    random.shuffle(unseen)
    picked = unseen[:count]

    seen.extend([q["id"] for q in picked])
    session[session_key] = seen
    return picked


# ---------------------------------------------------------------------------
# Auth guard
# ---------------------------------------------------------------------------
def login_required(view_func):
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        return view_func(*args, **kwargs)
    wrapper.__name__ = view_func.__name__
    return wrapper


# ---------------------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------------------
@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form["name"].strip()
        email = request.form["email"].strip().lower()
        password = request.form["password"]

        if not name or not email or not password:
            flash("All fields are required.", "error")
            return redirect(url_for("register"))

        conn = get_db()
        existing = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if existing:
            conn.close()
            flash("An account with that email already exists.", "error")
            return redirect(url_for("register"))

        pw_hash = generate_password_hash(password)
        conn.execute(
            "INSERT INTO users (name, email, password_hash) VALUES (?, ?, ?)",
            (name, email, pw_hash),
        )
        conn.commit()
        conn.close()
        flash("Account created. Please log in.", "success")
        return redirect(url_for("login"))

    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form["email"].strip().lower()
        password = request.form["password"]

        conn = get_db()
        user = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        conn.close()

        if user is None or not check_password_hash(user["password_hash"], password):
            flash("Invalid email or password.", "error")
            return redirect(url_for("login"))

        session.clear()
        session["user_id"] = user["id"]
        session["user_name"] = user["name"]
        return redirect(url_for("dashboard"))

    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------------------------------------------------------------------------
# Core app routes
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    if "user_id" in session:
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))


@app.route("/dashboard")
@login_required
def dashboard():
    conn = get_db()
    logs = conn.execute(
        "SELECT * FROM activity_log WHERE user_id = ? ORDER BY created_at DESC LIMIT 10",
        (session["user_id"],),
    ).fetchall()
    user = conn.execute("SELECT * FROM users WHERE id = ?", (session["user_id"],)).fetchone()
    conn.close()
    return render_template("dashboard.html", user=user, logs=logs)


@app.route("/interview")
@login_required
def interview():
    questions = get_fresh_questions(INTERVIEW_BANK, "seen_interview_ids", count=5)
    return render_template("interview.html", questions=questions)


@app.route("/interview/finish", methods=["POST"])
@login_required
def interview_finish():
    score = request.json.get("score", "N/A")
    log_activity(session["user_id"], "Mock Interview Completed", score)
    return jsonify({"ok": True})


@app.route("/aptitude")
@login_required
def aptitude():
    category = request.args.get("category")
    questions = get_fresh_questions(APTITUDE_BANK, "seen_aptitude_ids", count=10, category=category)
    return render_template("aptitude.html", questions=questions, category=category)


@app.route("/aptitude/submit", methods=["POST"])
@login_required
def aptitude_submit():
    data = request.json
    answers = data.get("answers", {})
    q_ids = data.get("question_ids", [])

    by_id = {q["id"]: q for q in APTITUDE_BANK}
    correct = 0
    for qid in q_ids:
        q = by_id.get(qid)
        if q and answers.get(str(qid)) == q["answer"]:
            correct += 1

    score_pct = round((correct / len(q_ids)) * 100) if q_ids else 0
    log_activity(session["user_id"], "Aptitude Test Completed", f"{score_pct}%")
    return jsonify({"correct": correct, "total": len(q_ids), "score_pct": score_pct})


@app.route("/coding")
@login_required
def coding():
    difficulty = request.args.get("difficulty", "Easy")
    pool = [q for q in CODING_BANK if q["difficulty"] == difficulty]
    question = random.choice(pool) if pool else None
    return render_template("coding.html", question=question, difficulty=difficulty)


@app.route("/resume")
@login_required
def resume():
    return render_template("resume.html", result=None)


@app.route("/resume/analyze", methods=["POST"])
@login_required
def resume_analyze():
    resume_file = request.files.get("resume_file")
    jd_text = request.form.get("job_description", "").strip()

    if not resume_file or resume_file.filename == "":
        flash("Please upload a resume file.", "error")
        return redirect(url_for("resume"))
    if not jd_text:
        flash("Please paste a job description to compare against.", "error")
        return redirect(url_for("resume"))

    try:
        resume_text = extract_text_from_resume(resume_file)
    except Exception as e:
        flash(f"Couldn't read that file: {e}", "error")
        return redirect(url_for("resume"))

    if not resume_text.strip():
        flash("No extractable text found in that file (is it a scanned image PDF?).", "error")
        return redirect(url_for("resume"))

    ats_score = compute_ats_score(resume_text, jd_text)
    missing_keywords = find_missing_keywords(resume_text, jd_text)
    formatting_flags = check_formatting_flags(resume_text)

    if ats_score < 40:
        recommendation = "Low match -- rewrite your skills/summary section to mirror the JD's actual terminology, not just your own phrasing."
    elif ats_score < 65:
        recommendation = "Moderate match -- weave in the missing keywords below naturally into your project/experience bullets."
    else:
        recommendation = "Strong match -- focus on tightening formatting and quantifying impact rather than adding more keywords."

    result = {
        "ats_score": ats_score,
        "missing_keywords": missing_keywords,
        "formatting_flags": formatting_flags,
        "recommendation": recommendation,
    }
    log_activity(session["user_id"], "Resume Analyzed", f"{ats_score}% match")
    return render_template("resume.html", result=result)


@app.route("/companies")
@login_required
def companies():
    return render_template("companies.html", companies=COMPANIES)


@app.route("/companies/<slug>")
@login_required
def company_detail(slug):
    company = COMPANIES.get(slug)
    if not company:
        flash("Unknown company.", "error")
        return redirect(url_for("companies"))
    return render_template("company_detail.html", company=company, slug=slug)


# ---------------------------------------------------------------------------
# Mentor chat  (this is the part that fixes "mentor not answering properly")
# ---------------------------------------------------------------------------
MENTOR_SYSTEM_PROMPT = """You are Aria, an AI career mentor inside a placement-prep platform.
Your job is to give the student a direct, useful answer FIRST, then briefly explain the
reasoning behind it. You are not vague or evasive.

Rules:
- Always answer the actual question asked. Never deflect with only generic advice.
- When asked technical/coding/aptitude questions, walk through the concept and reasoning
  step by step (Socratic/pedagogical), but still land on a clear final answer or verdict.
- When asked for feedback (resume, interview performance, career path), give concrete,
  specific, actionable points -- not filler like "keep practicing" with nothing else.
- Keep responses focused: 3-6 short paragraphs or a tight bullet list, not an essay.
- If you don't have enough context (e.g. they mention "my resume" but haven't shared it),
  say exactly what you need in one line, then still give your best general answer anyway.
"""


@app.route("/mentor")
@login_required
def mentor():
    if "chat_history" not in session:
        session["chat_history"] = []
    return render_template("mentor.html", chat_history=session["chat_history"])


@app.route("/mentor/chat", methods=["POST"])
@login_required
def mentor_chat():
    user_message = request.json.get("message", "").strip()
    if not user_message:
        return jsonify({"reply": "Type a question first."})

    history = session.get("chat_history", [])

    if groq_client is None:
        reply = (
            "GROQ_API_KEY is not set on the server, so I can't reach the model yet. "
            "Set it as an environment variable and restart the app."
        )
    else:
        messages = [{"role": "system", "content": MENTOR_SYSTEM_PROMPT}]
        # keep last 10 turns so the model actually has context (this was
        # likely why answers felt generic/off before -- no memory was sent)
        for turn in history[-10:]:
            messages.append({"role": "user", "content": turn["user"]})
            messages.append({"role": "assistant", "content": turn["ai"]})
        messages.append({"role": "user", "content": user_message})

        try:
            completion = groq_client.chat.completions.create(
                model="llama-3.3-70b-versatile",
                messages=messages,
                temperature=0.6,
                max_tokens=700,
            )
            reply = completion.choices[0].message.content
        except Exception as e:
            reply = f"Mentor request failed: {e}"

    history.append({"user": user_message, "ai": reply, "ts": datetime.now().strftime("%H:%M")})
    session["chat_history"] = history
    return jsonify({"reply": reply})


@app.route("/mentor/clear", methods=["POST"])
@login_required
def mentor_clear():
    session["chat_history"] = []
    return jsonify({"ok": True})


if __name__ == "__main__":
    if not os.path.exists(DB_PATH):
        init_db()
    else:
        init_db()  # safe: CREATE TABLE IF NOT EXISTS
    app.run(debug=True, port=5000)
