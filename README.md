# Placement AI (Flask, no React)

## File structure
```
placement_platform/
├── app.py                     # all routes: auth, dashboard, interview, coding, aptitude, mentor
├── requirements.txt
├── data/
│   ├── coding_questions.json      # 8 problems, 3 difficulties
│   ├── aptitude_questions.json    # 20 Qs across quant / logical / verbal
│   └── interview_questions.json   # 20 Qs across behavioral / technical / hr / system_design
├── templates/
│   ├── base.html               # sidebar + shell
│   ├── login.html
│   ├── register.html
│   ├── dashboard.html
│   ├── interview.html
│   ├── coding.html
│   ├── aptitude.html
│   └── mentor.html
├── static/
│   ├── css/style.css           # dark cyber theme (matches original tokens)
│   └── js/script.js
└── instance/
    └── app.db                  # sqlite, auto-created on first run
```

## Setup
```bash
cd placement_platform
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt

export GROQ_API_KEY="your_key_here"     # Windows: set GROQ_API_KEY=your_key_here
export SECRET_KEY="something-random"    # optional but recommended

python app.py
```
Open http://127.0.0.1:5000 → redirects to `/login` → click "Register here" to create an account.

## What was fixed / added vs the spec you pasted

**1. No React** — everything is Flask + Jinja templates + vanilla JS. Same visual language (deep dark, violet/blue/cyan glass), just server-rendered.

**2. Login / Logout**
- `/register`, `/login`, `/logout` routes in `app.py`.
- Passwords hashed with `werkzeug.security` (never stored plain).
- Session-based auth — `login_required` decorator guards every real page.

**3. Different questions every time (coding / aptitude / interview)**
- Each domain has its own JSON question bank (`data/*.json`) instead of one hardcoded question.
- `get_fresh_questions()` in `app.py` tracks which question IDs a user has already seen **in their session** and won't repeat them until the bank is exhausted, then reshuffles. Aptitude and coding also let you filter by category/difficulty.
- Add more questions any time by just appending objects to the JSON files — no code changes needed.

**4. Mentor not answering properly — likely causes fixed:**
- **No conversation memory was being sent** — every message probably went to the model with zero prior context, so it felt evasive/repetitive. Fixed: `/mentor/chat` now resends the last 10 turns as real `user`/`assistant` messages.
- **Vague system prompt** — replaced with a direct instruction to answer the actual question first, then explain reasoning, with an explicit ban on generic filler answers.
- **Silent failures** — if `GROQ_API_KEY` isn't set or the API call throws, you now get an explicit message telling you exactly what's wrong instead of a generic/broken reply.

## Where to plug in real logic later
- `coding.html` "Run" button is simulated — wire it to Judge0 or a sandboxed `subprocess` runner when you're ready to execute real code.
- Resume analyzer / ATS scoring, ViResGF-Net-style analytics, gamification XP logic, and company-specific prep pages aren't built yet — say which one you want next and I'll build it into this same structure.
