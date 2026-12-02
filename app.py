"""错题轻记（cuoti-qingji）v0.1.0：FastAPI + SQLite，单 app.py。
前台 static/index.html，后端服务 systemd/wrong-question.service，部署见 docs/release.md。
Key 由家长在系统设置页自己填，代码里无真 Key。
"""
APP_VERSION = "0.1.0"
# 升版本时只改上面两行：APP_VERSION + RELEASE_DATE（YYYY-MM-DD），
# 前端页脚/设置页从 /api/health 读，不写死；README 版本条目同步改。
RELEASE_DATE = "2026-12-02"
import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.middleware.base import BaseHTTPMiddleware

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None

import llm as llm_mod
import settings_store as settings

logger = logging.getLogger(__name__)


async def _backfill_steps(qid, item, config, grade):
    """第二阶段后台任务：文本模型补解题步骤，写回该题；失败步骤留空后补，不丢题。
    上传/重识返回后才跑，不阻塞第一阶段的草稿展示。"""
    try:
        steps = await llm_mod.generate_solution_steps(
            item.get("question_text") or "", item.get("student_answer") or "",
            item.get("correct_answer") or "", item.get("knowledge_points") or [],
            subject=item.get("subject") or "", grade=grade, config=config)
        if steps:
            with conn() as c:
                c.execute("UPDATE questions SET solution_steps=? WHERE id=?",
                          (json.dumps(steps, ensure_ascii=False), qid))
    except Exception as e:  # 后台任务永不抛到请求里
        logger.warning("题 %s 补步骤失败（步骤留空后补）：%s", qid, e)

BASE = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("WQ_DB", BASE / "wrong_questions.db"))
UPLOAD_DIR = BASE / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)

INTERVALS = [1, 2, 4, 7, 15, 30]  # 天
DAILY_MINUTES = 15
# 时间权重（分钟）：简单 1 / 普通 2 / 综合 3
TIME_WEIGHT = {"simple": 1, "normal": 2, "hard": 3}
# 学科池（2026-12-02 Tristan 定：每个孩子从池子里勾选，至少 1 科；
# 以后加新科只往 SUBJECT_POOL 里加，不改表、不改接口）。
SUBJECT_POOL = ["数学", "语文", "英语", "科学", "物理", "化学", "生物", "历史", "地理"]
# 年级 -> 新建孩子时的默认推荐科目（不再是硬性映射，各孩子可自选）。
GRADE_SUBJECTS = {"初三": ["数学", "语文", "英语", "科学"],
                  "小学四年级": ["数学", "语文", "英语", "科学"]}
ACTIVE_SUBJECTS = ["数学", "语文", "英语", "科学"]
FUTURE_SUBJECTS = ["物理", "化学", "生物", "历史", "地理"]


def default_subjects_for_grade(grade):
    return list(GRADE_SUBJECTS.get(grade, ACTIVE_SUBJECTS))


def subjects_for_grade(grade):
    return default_subjects_for_grade(grade)


def normalize_subjects(subjects):
    """校验孩子自选学科：必须在池子里、至少 1 科、去重保序。"""
    if not isinstance(subjects, list) or not subjects:
        raise HTTPException(400, "每个孩子至少选 1 门学科")
    out = []
    for s in subjects:
        if s not in SUBJECT_POOL:
            raise HTTPException(400, f"不在学科池里：{s}")
        if s not in out:
            out.append(s)
    return out


def profile_subjects(prof):
    """该孩子自己的学科列表；老库/空值时按年级默认推荐回落。"""
    try:
        subs = json.loads(prof["subjects"] or "[]")
    except (json.JSONDecodeError, TypeError, KeyError):
        subs = []
    if not subs:
        return default_subjects_for_grade(prof["grade"])
    return [s for s in subs if s in SUBJECT_POOL] or default_subjects_for_grade(prof["grade"])


def profile_out(row):
    d = dict(row)
    d["subjects"] = profile_subjects(row)
    d["active"] = bool(row["active"])
    return d

app = FastAPI(title="错题整理系统")
app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
PRAGMA busy_timeout=5000;
CREATE TABLE IF NOT EXISTS profiles (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, grade TEXT NOT NULL,
  daily_limit INTEGER NOT NULL DEFAULT 5, daily_minutes INTEGER NOT NULL DEFAULT 15,
  subjects TEXT NOT NULL DEFAULT '[]',
  active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS questions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, profile_id INTEGER NOT NULL REFERENCES profiles(id),
  subject TEXT NOT NULL DEFAULT '数学', question_type TEXT DEFAULT '',
  question_text TEXT NOT NULL DEFAULT '', student_answer TEXT DEFAULT '',
  correct_answer TEXT DEFAULT '', observed_error TEXT DEFAULT '',
  error_reason TEXT DEFAULT '', knowledge_points TEXT DEFAULT '[]',
  solution_steps TEXT DEFAULT '[]', original_image TEXT DEFAULT '',
  recognition_status TEXT NOT NULL DEFAULT 'draft'
    CHECK (recognition_status IN ('draft','confirmed','mastered','failed')),
  confidence TEXT DEFAULT 'low' CHECK (confidence IN ('high','medium','low')),
  difficulty TEXT NOT NULL DEFAULT 'normal' CHECK (difficulty IN ('simple','normal','hard')),
  interval_stage INTEGER NOT NULL DEFAULT 0 CHECK (interval_stage BETWEEN 0 AND 6),
  next_review_date TEXT, mastery_status TEXT NOT NULL DEFAULT 'learning'
    CHECK (mastery_status IN ('learning','mastered')),
  wrong_count INTEGER NOT NULL DEFAULT 0, correct_count INTEGER NOT NULL DEFAULT 0,
  is_wrong INTEGER NOT NULL DEFAULT 1,
  variant_generated INTEGER NOT NULL DEFAULT 0,
  variant_of INTEGER REFERENCES questions(id),
  is_variant INTEGER NOT NULL DEFAULT 0,
  needs_review INTEGER NOT NULL DEFAULT 0,
  reviewed_at TEXT DEFAULT '',
  ai_raw_json TEXT DEFAULT '', created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS admin_reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT, question_id INTEGER NOT NULL REFERENCES questions(id),
  profile_id INTEGER NOT NULL REFERENCES profiles(id),
  reviewer TEXT NOT NULL DEFAULT 'muse', action TEXT NOT NULL DEFAULT 'approve',
  note TEXT DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT, question_id INTEGER NOT NULL REFERENCES questions(id),
  profile_id INTEGER NOT NULL REFERENCES profiles(id),
  review_date TEXT NOT NULL, result TEXT NOT NULL CHECK (result IN ('correct','wrong')),
  duration_seconds INTEGER NOT NULL DEFAULT 0 CHECK (duration_seconds >= 0),
  answer_note TEXT DEFAULT '', idempotency_key TEXT UNIQUE,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS ai_qa (
  id INTEGER PRIMARY KEY AUTOINCREMENT, question_id INTEGER NOT NULL REFERENCES questions(id),
  profile_id INTEGER NOT NULL REFERENCES profiles(id),
  question_text TEXT NOT NULL, answer_text TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'success' CHECK (status IN ('success','failed')),
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS attachments (
  id INTEGER PRIMARY KEY AUTOINCREMENT, question_id INTEGER NOT NULL REFERENCES questions(id),
  file_path TEXT NOT NULL, file_type TEXT NOT NULL DEFAULT 'image',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY, value TEXT NOT NULL
);
-- 登录（2026-12-02 Tristan 定：第一个注册的是管理员）。
-- 密码只存 PBKDF2 哈希（标准库，不引新依赖），不存明文；
-- 登录态用服务端 sessions 表 + HttpOnly Cookie（可吊销），不用 JWT。
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'user'
    CHECK (role IN ('admin','user')),
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT NOT NULL UNIQUE,
  user_id INTEGER NOT NULL REFERENCES users(id),
  expires_at TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_sessions_token ON sessions(token);
CREATE INDEX IF NOT EXISTS idx_q_profile ON questions(profile_id, subject, next_review_date);
CREATE INDEX IF NOT EXISTS idx_r_profile ON reviews(profile_id, review_date);
CREATE INDEX IF NOT EXISTS idx_qa_q ON ai_qa(question_id, created_at);
"""


def conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA busy_timeout=5000")
    return c


def init_db():
    with conn() as c:
        c.executescript(SCHEMA)
        # 老库迁移：CREATE TABLE IF NOT EXISTS 不会给旧表加列
        cols = {r[1] for r in c.execute("PRAGMA table_info(questions)")}
        for col, ddl in (
                ("variant_of", "ALTER TABLE questions ADD COLUMN variant_of INTEGER REFERENCES questions(id)"),
                ("is_variant", "ALTER TABLE questions ADD COLUMN is_variant INTEGER NOT NULL DEFAULT 0"),
                ("is_wrong", "ALTER TABLE questions ADD COLUMN is_wrong INTEGER NOT NULL DEFAULT 1"),
                ("needs_review", "ALTER TABLE questions ADD COLUMN needs_review INTEGER NOT NULL DEFAULT 0"),
                ("reviewed_at", "ALTER TABLE questions ADD COLUMN reviewed_at TEXT DEFAULT ''")):
            if col not in cols:
                c.execute(ddl)
        # profiles 加 subjects 列：老库现有两娃迁移成按年级默认的四科
        pcols = {r[1] for r in c.execute("PRAGMA table_info(profiles)")}
        if "subjects" not in pcols:
            c.execute("ALTER TABLE profiles ADD COLUMN subjects TEXT NOT NULL DEFAULT '[]'")
        for r in c.execute("SELECT id, grade, subjects FROM profiles"):
            try:
                subs = json.loads(r["subjects"] or "[]")
            except json.JSONDecodeError:
                subs = []
            if not subs:
                c.execute("UPDATE profiles SET subjects=? WHERE id=?",
                          (json.dumps(default_subjects_for_grade(r["grade"]), ensure_ascii=False), r["id"]))
        n = c.execute("SELECT COUNT(*) FROM profiles").fetchone()[0]
        if n == 0:
            c.execute("INSERT INTO profiles (name, grade, daily_limit, subjects) VALUES ('初三孩子','初三',5,?)",
                      (json.dumps(default_subjects_for_grade("初三"), ensure_ascii=False),))
            c.execute("INSERT INTO profiles (name, grade, daily_limit, subjects) VALUES ('四年级孩子','小学四年级',3,?)",
                      (json.dumps(default_subjects_for_grade("小学四年级"), ensure_ascii=False),))


init_db()


# ---------- 登录鉴权 ----------
# 密码：PBKDF2-HMAC-SHA256，20 万次迭代，每人独立盐；只存哈希。
# 会话：服务端 sessions 表 + HttpOnly Cookie（wq_session，7 天），登出即删行；
# 用服务端会话而不用签名 Cookie，理由：可随时吊销（停用账号、登出立即失效），
# 不用另管签名密钥轮换；已有 settings 密钥只管 LLM Key，不混用。
SESSION_COOKIE = "wq_session"
SESSION_DAYS = 7


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000)
    return f"pbkdf2_sha256$200000${salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iters, salt, h = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iters))
        return hmac.compare_digest(dk.hex(), h)
    except Exception:
        return False


def _utcnow():
    return datetime.now(timezone.utc)


def create_session(c, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    exp = (_utcnow() + timedelta(days=SESSION_DAYS)).isoformat()
    c.execute("INSERT INTO sessions (token, user_id, expires_at) VALUES (?,?,?)",
              (token, user_id, exp))
    return token


def _session_user(token: str | None):
    """校验 Cookie 会话：过期或账号停用即无效。返回用户 dict 或 None。"""
    if not token:
        return None
    with conn() as c:
        row = c.execute(
            """SELECT u.id, u.username, u.role, u.active, u.created_at FROM sessions s
               JOIN users u ON u.id=s.user_id
               WHERE s.token=? AND s.expires_at>? AND u.active=1""",
            (token, _utcnow().isoformat())).fetchone()
        return dict(row) if row else None


def user_public(u) -> dict:
    return {"id": u["id"], "username": u["username"], "role": u["role"],
            "active": bool(u["active"]), "created_at": u.get("created_at", "")}


def current_user(request: Request):
    u = getattr(request.state, "user", None)
    if not u:
        raise HTTPException(401, "请先登录")
    return u


def require_admin(request: Request):
    u = current_user(request)
    if u["role"] != "admin":
        raise HTTPException(403, "仅管理员可操作")
    return u


# 不用登录就能走的路径：健康检查、登录/注册、登录页、注册状态查询。
PUBLIC_PATHS = {"/api/health", "/api/auth/login", "/api/auth/register",
                "/api/auth/status", "/login"}


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    if path in PUBLIC_PATHS:
        return await call_next(request)
    user = _session_user(request.cookies.get(SESSION_COOKIE))
    if user is None:
        if path.startswith("/api/"):
            return JSONResponse({"detail": "请先登录"}, status_code=401)
        return RedirectResponse("/login", status_code=302)
    request.state.user = user
    return await call_next(request)


def row2dict(r):
    d = dict(r)
    for k in ("knowledge_points", "solution_steps"):
        try:
            d[k] = json.loads(d.get(k) or "[]")
        except json.JSONDecodeError:
            d[k] = []
    # is_wrong：库里存 0/1，接口一律回布尔值，前端按它决定默认勾选
    if "is_wrong" in d:
        d["is_wrong"] = bool(d["is_wrong"])
    return d


def get_profile(c, pid):
    p = c.execute("SELECT * FROM profiles WHERE id=? AND active=1", (pid,)).fetchone()
    if not p:
        raise HTTPException(404, "档案不存在")
    return p


def get_profile_any(c, pid):
    """管理员管孩子用：停用的档案也能取到（改/启用/删除），孩子端仍只认启用的。"""
    p = c.execute("SELECT * FROM profiles WHERE id=?", (pid,)).fetchone()
    if not p:
        raise HTTPException(404, "档案不存在")
    return p


def get_question(c, qid, pid=None):
    q = c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
    if not q:
        raise HTTPException(404, "错题不存在")
    if pid is not None and q["profile_id"] != pid:
        raise HTTPException(403, "不属于该档案")
    return q


def next_review_from(review_day, stage):
    """从上次实际复习日算，不从理论计划日累加。stage 为做对后新阶段。"""
    if stage >= len(INTERVALS):
        return None  # 已掌握
    return (review_day + timedelta(days=INTERVALS[stage])).isoformat()


@app.get("/", response_class=HTMLResponse)
def index():
    return (BASE / "static" / "index.html").read_text(encoding="utf-8")


# ---------- 登录页（绿风格，与前台一致；未登录打开直接跳这里） ----------
LOGIN_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>错题轻记 · 登录</title>
<style>
*{box-sizing:border-box}
body{margin:0;font:14px/1.6 system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;color:#344054;background:#F7F5EE;display:flex;min-height:100vh;align-items:center;justify-content:center}
.card{background:#fff;border:1px solid #E7E5D9;border-radius:12px;padding:28px 24px;width:340px;box-shadow:0 1px 2px rgba(20,83,45,.06)}
h1{margin:0 0 4px;font-size:20px;color:#14532d}
p{color:#667085;font-size:13px;margin:0 0 16px}
label{font-size:12px;color:#667085}
input{width:100%;padding:9px 10px;border:1px solid #D0D5DD;border-radius:8px;margin:4px 0 10px;font:inherit}
button{width:100%;background:#15803d;color:#fff;border:0;border-radius:8px;padding:10px;cursor:pointer;font-size:15px;min-height:44px}
button:hover{background:#166534}
button.ghost{background:#F3F4F6;color:#344054;margin-top:8px}
button:disabled{opacity:.45;cursor:default}
.err{color:#B42318;min-height:20px;font-size:13px}
.note{color:#98A2B3;font-size:12px;margin-top:12px}
</style></head><body>
<div class="card">
  <h1>📗 错题轻记</h1>
  <p>家长登录后才能用：孩子前台、错题库、系统设置都在登录后打开。</p>
  <div class="err" id="err"></div>
  <label>用户名</label><input id="u" autocomplete="username">
  <label>密码</label><input id="p" type="password" autocomplete="current-password" onkeydown="if(event.key==='Enter')login()">
  <button id="btn-login" onclick="login()">登录</button>
  <div id="reg" style="display:none">
    <p class="note">还没有账号？第一个注册的用户自动成为管理员。</p>
    <button class="ghost" id="btn-reg" onclick="register()">注册管理员账号</button>
  </div>
  <p class="note">第一个管理员注册后，注册入口关闭；新账号由管理员在系统设置 → 用户管理里创建。</p>
</div>
<script>
const $=id=>document.getElementById(id);
async function status(){ const r=await fetch('/api/auth/status'); const s=await r.json();
  $('reg').style.display=s.registered?'none':'block'; }
async function login(){ const b=$('btn-login'); b.disabled=true; $('err').textContent='';
  try{ const r=await fetch('/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({username:$('u').value.trim(),password:$('p').value})});
    const t=await r.json(); if(!r.ok) throw new Error(t.detail||'登录失败');
    location.href='/'; }catch(e){ $('err').textContent=e.message; }finally{ b.disabled=false; } }
async function register(){ const b=$('btn-reg'); b.disabled=true; $('err').textContent='';
  try{ const r=await fetch('/api/auth/register',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({username:$('u').value.trim(),password:$('p').value})});
    const t=await r.json(); if(!r.ok) throw new Error(t.detail||'注册失败');
    location.href='/'; }catch(e){ $('err').textContent=e.message; }finally{ b.disabled=false; } }
status();
</script></body></html>"""


@app.get("/login", response_class=HTMLResponse)
def login_page():
    return LOGIN_HTML


# ---------- 认证接口 ----------
class AuthBody(BaseModel):
    username: str
    password: str


def _check_credential(username: str, password: str):
    username = (username or "").strip()
    if not (2 <= len(username) <= 20) or any(ch.isspace() for ch in username):
        raise HTTPException(400, "用户名 2-20 个字符，不能含空格")
    if len(password or "") < 6:
        raise HTTPException(400, "密码至少 6 位")
    return username


@app.get("/api/auth/status")
def auth_status():
    with conn() as c:
        n = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    return {"registered": n > 0}


@app.post("/api/auth/register")
def register(body: AuthBody):
    username = _check_credential(body.username, body.password)
    with conn() as c:
        n = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if n > 0:
            raise HTTPException(403, "注册已关闭，请找管理员在系统设置里创建账号")
        cur = c.execute("INSERT INTO users (username, password_hash, role) VALUES (?,?,?)",
                        (username, hash_password(body.password), "admin"))
        uid = cur.lastrowid
        token = create_session(c, uid)
        user = dict(c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())
    resp = JSONResponse(user_public(user))
    resp.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax",
                    max_age=SESSION_DAYS * 86400, path="/")
    return resp


@app.post("/api/auth/login")
def login(body: AuthBody):
    username = (body.username or "").strip()
    with conn() as c:
        row = c.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if not row or not verify_password(body.password, row["password_hash"]):
            raise HTTPException(401, "用户名或密码不对")
        if not row["active"]:
            raise HTTPException(403, "账号已停用，请找管理员")
        token = create_session(c, row["id"])
        user = dict(row)
    resp = JSONResponse(user_public(user))
    resp.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax",
                    max_age=SESSION_DAYS * 86400, path="/")
    return resp


@app.post("/api/auth/logout")
def logout(request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        with conn() as c:
            c.execute("DELETE FROM sessions WHERE token=?", (token,))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp


@app.get("/api/auth/me")
def me(request: Request):
    return user_public(current_user(request))


# ---------- 管理员管用户 ----------
class AdminUserCreate(BaseModel):
    username: str
    password: str
    role: str = "user"


@app.get("/api/admin/users")
def list_users(_admin=Depends(require_admin)):
    with conn() as c:
        return [user_public(dict(r)) for r in
                c.execute("SELECT * FROM users ORDER BY id")]


@app.post("/api/admin/users")
def create_user(body: AdminUserCreate, _admin=Depends(require_admin)):
    username = _check_credential(body.username, body.password)
    if body.role not in ("admin", "user"):
        raise HTTPException(400, "role 只能是 admin/user")
    with conn() as c:
        if c.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise HTTPException(400, "用户名已存在")
        cur = c.execute("INSERT INTO users (username, password_hash, role) VALUES (?,?,?)",
                        (username, hash_password(body.password), body.role))
        user = dict(c.execute("SELECT * FROM users WHERE id=?", (cur.lastrowid,)).fetchone())
    return user_public(user)


class AdminUserUpdate(BaseModel):
    password: str | None = None
    role: str | None = None
    active: bool | None = None


@app.put("/api/admin/users/{uid}")
def update_user(uid: int, body: AdminUserUpdate, admin=Depends(require_admin)):
    if body.role is not None and body.role not in ("admin", "user"):
        raise HTTPException(400, "role 只能是 admin/user")
    if body.password is not None and len(body.password) < 6:
        raise HTTPException(400, "密码至少 6 位")
    # 不能把自己降级或停用，否则锁死在系统外
    if uid == admin["id"] and (body.role == "user" or body.active is False):
        raise HTTPException(400, "不能把自己降级或停用")
    with conn() as c:
        row = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not row:
            raise HTTPException(404, "用户不存在")
        sets, args = [], []
        if body.password is not None:
            sets.append("password_hash=?"); args.append(hash_password(body.password))
        if body.role is not None:
            sets.append("role=?"); args.append(body.role)
        if body.active is not None:
            sets.append("active=?"); args.append(1 if body.active else 0)
            if not body.active:
                c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
        if sets:
            c.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=?", (*args, uid))
        return user_public(dict(c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()))


@app.get("/api/subjects")
def list_subjects(profile: int | None = None):
    """按该孩子自己的学科列表返回；不传 profile 返回学科池（供设置页勾选）。
    以后加新科只往 SUBJECT_POOL 里加。"""
    if profile is None:
        return {"subjects": list(SUBJECT_POOL)}
    with conn() as c:
        prof = get_profile(c, profile)
        return {"profile": profile, "grade": prof["grade"],
                "subjects": profile_subjects(prof)}


@app.get("/api/stats")
def stats(profile: int = Query(...)):
    """首页/重练/学科页共用的统计：总数/已掌握/掌握率/连续天数/本周复习。"""
    with conn() as c:
        prof = get_profile(c, profile)
        total = c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=? AND recognition_status IN ('confirmed','mastered')",
                          (profile,)).fetchone()[0]
        mastered = c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=? AND mastery_status='mastered'",
                             (profile,)).fetchone()[0]
        due = c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=? AND recognition_status='confirmed' AND mastery_status='learning' AND next_review_date<=?",
                        (profile, date.today().isoformat())).fetchone()[0]
        # 本周复习：最近 7 天按天计数
        week = {}
        for i in range(6, -1, -1):
            d = (date.today() - timedelta(days=i)).isoformat()
            week[d] = 0
        for r in c.execute("SELECT review_date, COUNT(*) n FROM reviews WHERE profile_id=? AND review_date>=? GROUP BY review_date",
                           (profile, (date.today() - timedelta(days=6)).isoformat())):
            week[r["review_date"]] = r["n"]
        # 连续学习天数：从今天（或昨天）往回数有复习记录的天数
        streak = 0
        d = date.today()
        days = {r[0] for r in c.execute("SELECT DISTINCT review_date FROM reviews WHERE profile_id=?", (profile,))}
        if d.isoformat() not in days:
            d -= timedelta(days=1)
        while d.isoformat() in days:
            streak += 1
            d -= timedelta(days=1)
        return {"profile": profile_out(prof), "total": total, "mastered": mastered,
                "mastery_rate": round(mastered / total, 2) if total else 0,
                "due": due, "streak": streak,
                "by_subject": [{"subject": s,
                                "total": c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=? AND subject=? AND recognition_status IN ('confirmed','mastered')", (profile, s)).fetchone()[0],
                                "mastered": c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=? AND subject=? AND mastery_status='mastered'", (profile, s)).fetchone()[0],
                                "due": c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=? AND subject=? AND recognition_status='confirmed' AND mastery_status='learning' AND next_review_date<=?", (profile, s, date.today().isoformat())).fetchone()[0]}
                               for s in profile_subjects(prof)],
                "subjects": profile_subjects(prof),
                "week": [{"date": k, "count": v} for k, v in week.items()],
                "week_total": sum(week.values())}
# ---------- settings（系统设置：Key 由家长在设置页自己填） ----------
# Key 存 settings 表（Fernet 加密），接口只返回掩码，永不返回完整 Key。
class SettingsBody(BaseModel):
    llm_provider: str | None = None
    glm_api_key: str | None = None
    deepseek_api_key: str | None = None
    glm_base_url: str | None = None
    glm_vision_model: str | None = None
    glm_vision_fallback_model: str | None = None
    glm_text_model: str | None = None
    deepseek_base_url: str | None = None
    deepseek_vision_model: str | None = None
    deepseek_vision_fallback_model: str | None = None
    deepseek_text_model: str | None = None


@app.get("/api/settings")
def get_settings(_user=Depends(current_user)):
    return settings.get_masked_settings()


@app.put("/api/settings")
def update_settings(body: SettingsBody, _user=Depends(current_user)):
    data = body.model_dump(exclude_none=True)
    if data.get("llm_provider") not in (None, "glm", "deepseek"):
        raise HTTPException(400, "llm_provider 只能是 glm/deepseek")
    for k, v in data.items():
        # Key 为空串表示“不改”（前端留空=保留已存 Key）；模型名等空串也视为不改，
        # 只有视觉备用模型例外：空串=清掉，恢复默认兜底链（前端清掉字段时要能存住）。
        if v == "" and not k.endswith("_vision_fallback_model"):
            continue
        settings.set_setting(k, str(v))
    return settings.get_masked_settings()


class SettingsTestBody(BaseModel):
    # 仅测试本次输入、不保存时可传；不传则测已保存的配置
    llm_provider: str | None = None
    glm_api_key: str | None = None
    deepseek_api_key: str | None = None


@app.post("/api/settings/test")
async def test_settings(body: SettingsTestBody | None = None, _user=Depends(current_user)):
    cfg = settings.get_llm_config()
    if body and body.llm_provider in ("glm", "deepseek"):
        cfg = settings.get_llm_config(body.llm_provider)
        override = body.glm_api_key if cfg["provider"] == "glm" else body.deepseek_api_key
        if override:
            cfg = dict(cfg, api_key=override)  # 只测本次输入，不保存、不回显
    ok, msg, vision_ok, vision_msg = await llm_mod.test_ping(cfg)
    return {"ok": ok, "provider": cfg["provider"], "model": cfg["text_model"],
            "message": msg, "vision_ok": vision_ok, "vision_model": cfg["vision_model"],
            "vision_message": vision_msg}


# ---------- profiles（孩子管理：登录用户都能设孩子） ----------
# 每个孩子独立：名字/年级/每日上限/学科列表都可设，互不影响。
# 删除策略：默认只停用档案，错题保留（可再启用）；彻底删除需显式
# delete_questions=true，那时才连该孩子的错题/复习/问答一起删。
@app.get("/api/profiles")
def list_profiles(request: Request, include_inactive: bool = False):
    with conn() as c:
        if include_inactive:
            rows = c.execute("SELECT * FROM profiles ORDER BY id")
        else:
            rows = c.execute("SELECT * FROM profiles WHERE active=1 ORDER BY id")
        return [profile_out(r) for r in rows]


def _check_profile_fields(name=None, grade=None, daily_limit=None, daily_minutes=None):
    if name is not None and not (1 <= len(name.strip()) <= 20):
        raise HTTPException(400, "孩子名字 1-20 个字符")
    if grade is not None and not (1 <= len(grade.strip()) <= 20):
        raise HTTPException(400, "年级 1-20 个字符")
    if daily_limit is not None and not (1 <= daily_limit <= 10):
        raise HTTPException(400, "每日题量上限 1-10 道")
    if daily_minutes is not None and not (5 <= daily_minutes <= 15):
        raise HTTPException(400, "每日分钟上限 5-15 分钟")


class ProfileCreate(BaseModel):
    name: str
    grade: str
    daily_limit: int = 5
    daily_minutes: int = 15
    subjects: list[str] | None = None


@app.post("/api/profiles")
def create_profile(body: ProfileCreate, _user=Depends(current_user)):
    _check_profile_fields(body.name, body.grade, body.daily_limit, body.daily_minutes)
    subs = (normalize_subjects(body.subjects) if body.subjects is not None
            else default_subjects_for_grade(body.grade.strip()))
    with conn() as c:
        cur = c.execute(
            "INSERT INTO profiles (name, grade, daily_limit, daily_minutes, subjects) VALUES (?,?,?,?,?)",
            (body.name.strip(), body.grade.strip(), body.daily_limit, body.daily_minutes,
             json.dumps(subs, ensure_ascii=False)))
        return profile_out(c.execute("SELECT * FROM profiles WHERE id=?", (cur.lastrowid,)).fetchone())


class ProfileUpdate(BaseModel):
    name: str | None = None
    grade: str | None = None
    daily_limit: int | None = None
    daily_minutes: int | None = None
    subjects: list[str] | None = None
    active: bool | None = None


@app.put("/api/profiles/{pid}")
def update_profile(pid: int, body: ProfileUpdate, _user=Depends(current_user)):
    _check_profile_fields(body.name, body.grade, body.daily_limit, body.daily_minutes)
    subs = normalize_subjects(body.subjects) if body.subjects is not None else None
    with conn() as c:
        get_profile_any(c, pid)
        if body.name is not None:
            c.execute("UPDATE profiles SET name=? WHERE id=?", (body.name.strip(), pid))
        if body.grade is not None:
            c.execute("UPDATE profiles SET grade=? WHERE id=?", (body.grade.strip(), pid))
        if body.daily_limit is not None:
            c.execute("UPDATE profiles SET daily_limit=? WHERE id=?", (body.daily_limit, pid))
        if body.daily_minutes is not None:
            c.execute("UPDATE profiles SET daily_minutes=? WHERE id=?", (body.daily_minutes, pid))
        if subs is not None:
            c.execute("UPDATE profiles SET subjects=? WHERE id=?",
                      (json.dumps(subs, ensure_ascii=False), pid))
        if body.active is not None:
            if body.active is False:
                n_active = c.execute("SELECT COUNT(*) FROM profiles WHERE active=1").fetchone()[0]
                row = c.execute("SELECT active FROM profiles WHERE id=?", (pid,)).fetchone()
                if row["active"] and n_active <= 1:
                    raise HTTPException(400, "至少保留一个启用的孩子档案")
            c.execute("UPDATE profiles SET active=? WHERE id=?", (1 if body.active else 0, pid))
        return profile_out(c.execute("SELECT * FROM profiles WHERE id=?", (pid,)).fetchone())


@app.delete("/api/profiles/{pid}")
def delete_profile(pid: int, delete_questions: bool = False, _user=Depends(current_user)):
    with conn() as c:
        row = get_profile_any(c, pid)
        if delete_questions:
            # 彻底删除：先删该孩子的题（外键无级联，顺序：问答/复习/审校/附件/题）
            c.execute("DELETE FROM ai_qa WHERE profile_id=?", (pid,))
            c.execute("DELETE FROM reviews WHERE profile_id=?", (pid,))
            c.execute("DELETE FROM admin_reviews WHERE profile_id=?", (pid,))
            c.execute("DELETE FROM attachments WHERE question_id IN (SELECT id FROM questions WHERE profile_id=?)", (pid,))
            # 变式题自引用原题：先删变式题，再删原题，否则外键报错
            c.execute("DELETE FROM questions WHERE variant_of IN (SELECT id FROM questions WHERE profile_id=?)", (pid,))
            c.execute("DELETE FROM questions WHERE profile_id=?", (pid,))
            c.execute("DELETE FROM profiles WHERE id=?", (pid,))
            return {"profile_id": pid, "deactivated": False, "questions_deleted": True}
        if row["active"]:
            n_active = c.execute("SELECT COUNT(*) FROM profiles WHERE active=1").fetchone()[0]
            if n_active <= 1:
                raise HTTPException(400, "至少保留一个启用的孩子档案")
        c.execute("UPDATE profiles SET active=0 WHERE id=?", (pid,))
        return {"profile_id": pid, "deactivated": True, "questions_deleted": False}


# ---------- upload / confirm ----------
def _compress_image(src: Path, dst: Path):
    if Image is None:
        dst.write_bytes(src.read_bytes())
        return
    from PIL import ImageOps
    im = Image.open(src)
    # 手机横拍的照片常带 EXIF 方向：先按 EXIF 转正再压缩，否则发给视觉模型的图
    # 本身就是横着的，文字方向不正、识别率大跌（真实失败照片就是横拍的语文卷）。
    im = ImageOps.exif_transpose(im)
    # 视觉用图压到最长边 1600px、JPEG 80：降 token 量、少撞 GLM 限流，
    # 手写字仍够清晰（再小会糊，1600 是经验平衡点）。
    im.thumbnail((1600, 1600))
    if im.mode in ("RGBA", "P"):
        im = im.convert("RGB")
    im.save(dst, "JPEG", quality=80)


@app.post("/api/questions/upload")
async def upload_question(profile: int = Form(...), subject: str = Form("数学"),
                          file: UploadFile = File(...)):
    # 科目校验：不在该年级四科里直接 400，不静默归为数学
    with conn() as c:
        prof = get_profile(c, profile)
    allowed = profile_subjects(prof)
    if subject not in allowed:
        raise HTTPException(400, f"科目不在该孩子学科范围：{subject}，可选 {','.join(allowed)}")
    if file.content_type not in ("image/jpeg", "image/png", "image/jpg", "image/webp"):
        raise HTTPException(400, "只支持 JPG/PNG/WebP 图片")
    raw = await file.read()
    if len(raw) > 5 * 1024 * 1024:
        raise HTTPException(400, "图片超过 5MB")
    with conn() as c:
        prof = get_profile(c, profile)
    # 1) 先落盘（不持有写事务调 AI）
    sub = UPLOAD_DIR / str(profile)
    sub.mkdir(exist_ok=True)
    name = f"{uuid.uuid4().hex}.jpg"
    tmp = sub / f"tmp-{name}"
    tmp.write_bytes(raw)
    _compress_image(tmp, sub / name)
    tmp.unlink(missing_ok=True)
    rel = f"{profile}/{name}"
    # 2) 调 AI（事务外；Key 来自设置页，设置优先于环境变量）
    cfg = settings.get_llm_config()
    fields, status, ai_raw = {}, "failed", ""
    try:
        fields = await llm_mod.vision_extract(str(sub / name), grade=prof["grade"],
                                              subject_hint=subject, config=cfg,
                                              upload_mode=True)
        ai_raw = fields.pop("ai_raw_json", "")
        status = "draft"
    except Exception as e:  # LLM 失败：保留草稿 + 手动录入兜底
        msg = str(e)
        if "超时" in msg:
            warning = "识别超时，请点“重试识别”，不要重新拍（55 秒内没认完）"
        elif "限流 429" in msg:
            warning = f"GLM 限流了（429），等一两分钟再点“重试识别”，不要连点（{msg}）"
        else:
            warning = f"AI 识别失败：{msg}，请手动填写"
        fields = {"recognition_warnings": [warning]}
        ai_raw = fields["recognition_warnings"][0]
        status = "failed"
    # 3) 再写库（识别失败/低置信/模型要求复核的题进待审校队列）。
    # 一张图可认出多道题：fields["questions"] 是规范化后的数组，每道一行，
    # 共用同一张原图；旧单题格式（没有 questions 数组）按一道处理。
    # 空题干的在 llm 层已滤掉，这里再防一道；超过 10 道只取前 10 道。
    raw_items = fields.get("questions")
    if isinstance(raw_items, list):
        items = [it for it in raw_items
                 if isinstance(it, dict) and str(it.get("question_text") or "").strip()]
    else:
        items = [fields]
    # 两条分支都再过一遍空题干过滤：识别失败/超时时 fields 只有
    # recognition_warnings、没有 question_text，旧代码直接 [fields] 建了空草稿。
    items = [it for it in items
             if isinstance(it, dict) and str(it.get("question_text") or "").strip()]
    truncated = len(items) > 10
    items = items[:10]
    top_warnings = fields.get("recognition_warnings") or []
    if truncated:
        top_warnings = list(top_warnings) + ["图上共认出多道题，只取前 10 道"]
    if not items:
        # 识别失败/超时/一道题都没认出来：不建空题（空题攒多了会把题库
        # 塞满题目答案双空的草稿）。已落盘的压缩图随之删掉，不留孤儿文件；
        # 前端只显示失败卡写清原因，用户点“重试识别”或手动录入。
        (sub / name).unlink(missing_ok=True)
        warning = (top_warnings or ["没有识别出题目，请手动填写"])[0]
        return {"questions": [], "recognition_status": "failed",
                "recognition_warnings": top_warnings or [warning],
                "message": warning, "original_image": ""}
    ds = []
    with conn() as c:
        for i, fields_i in enumerate(items):
            # LLM 返回的科目以用户选的为准：不在该孩子学科范围时回落到提交的科目
            llm_subject = fields_i.get("subject") or subject
            if llm_subject not in allowed:
                llm_subject = subject
            # needs_review 缺失时默认 true（与 llm 层默认值一致：AI 认出的题先过审校）；
            # 模型显式回 false 才不进队列；低置信度也进队列。
            needs_review = 1 if (status == "failed" or fields_i.get("needs_review", True)
                                 or fields_i.get("confidence", "medium") == "low") else 0
            # is_wrong：模型显式回了就用它的，没回（旧格式/mock）默认 true——
            # 老版本只认错题，缺失即按做错了处理；全对/没做的题模型会回 false。
            is_wrong = 1 if fields_i.get("is_wrong", True) else 0
            cur = c.execute(
                """INSERT INTO questions (profile_id, subject, question_type, question_text,
                     student_answer, correct_answer, observed_error, error_reason,
                     knowledge_points, solution_steps, original_image, recognition_status,
                     confidence, needs_review, is_wrong, ai_raw_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (profile, llm_subject, fields_i.get("question_type") or "",
                 fields_i.get("question_text") or "", fields_i.get("student_answer") or "",
                 fields_i.get("correct_answer") or "", fields_i.get("observed_error") or "",
                 fields_i.get("error_reason") or "",
                 json.dumps(fields_i.get("knowledge_points") or [], ensure_ascii=False),
                 json.dumps(fields_i.get("solution_steps") or [], ensure_ascii=False),
                 rel, status, fields_i.get("confidence") or "medium", needs_review, is_wrong, ai_raw))
            qid = cur.lastrowid
            c.execute("INSERT INTO attachments (question_id, file_path) VALUES (?,?)", (qid, rel))
            d = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
            # 识别警告只挂第一道卡上，避免每道卡都重复同一句话
            d["recognition_warnings"] = top_warnings if i == 0 else []
            ds.append(d)
    # 顶层保留第一道题的字段（旧调用方直接读 id/recognition_status 不变），
    # 再加 questions 数组给前端一次渲染多张草稿卡。
    # 第二阶段：文本模型异步补解题步骤（后台任务，不阻塞这次返回；失败步骤空）。
    for d in ds:
        asyncio.create_task(_backfill_steps(d["id"], d, cfg, prof["grade"]))
    return {"questions": ds, **ds[0]}


class ManualBody(BaseModel):
    profile: int
    subject: str = "数学"
    question_text: str
    question_type: str = ""
    student_answer: str = ""
    correct_answer: str = ""
    observed_error: str = ""
    error_reason: str = ""
    knowledge_points: list[str] | None = None
    solution_steps: list[str] | None = None


@app.post("/api/questions/manual")
def manual_question(body: ManualBody, _user=Depends(current_user)):
    """手动录入：识别失败/没填 Key 时的兜底入口（不经过 LLM）。
    题目必填、非空——空题不建库的规矩在这里也一样；只建一条有题干的草稿，
    确认后才进复习。无 Key 时上传不再自动留空草稿，手动填走这里。"""
    if not body.question_text.strip():
        raise HTTPException(400, "题目不能为空")
    with conn() as c:
        prof = get_profile(c, body.profile)
        if body.subject not in profile_subjects(prof):
            raise HTTPException(400, f"科目不在该孩子学科范围：{body.subject}")
        cur = c.execute(
            """INSERT INTO questions (profile_id, subject, question_type, question_text,
                 student_answer, correct_answer, observed_error, error_reason,
                 knowledge_points, solution_steps, original_image, recognition_status,
                 confidence, needs_review, ai_raw_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (body.profile, body.subject, body.question_type or "",
             body.question_text.strip(), body.student_answer or "",
             body.correct_answer or "", body.observed_error or "",
             body.error_reason or "",
             json.dumps(body.knowledge_points or [], ensure_ascii=False),
             json.dumps(body.solution_steps or [], ensure_ascii=False),
             "", "draft", "low", 0, ""))
        return row2dict(c.execute("SELECT * FROM questions WHERE id=?", (cur.lastrowid,)).fetchone())


@app.post("/api/questions/{qid}/re-recognize")
async def re_recognize(qid: int, profile: int = Query(...), _user=Depends(current_user)):
    """重试识别：用已存的原图再调一次视觉，不用重新上传。
    失败也返回 200 + status=failed（和上传同一口径），前端直接按核对卡重渲染，
    429 时卡上照样显示“等一两分钟再点重试，不要连点”。"""
    with conn() as c:
        q = get_question(c, qid, profile)
        prof = get_profile(c, profile)
    if not q["original_image"]:
        raise HTTPException(400, "这道题没有原图，请重新上传")
    path = UPLOAD_DIR / q["original_image"]
    if not path.exists():
        raise HTTPException(400, "原图找不到了，请重新上传")
    cfg = settings.get_llm_config()
    try:
        fields = await llm_mod.vision_extract(str(path), grade=prof["grade"],
                                              subject_hint=q["subject"], config=cfg,
                                              upload_mode=True)
        ai_raw = fields.pop("ai_raw_json", "")
        status = "draft"
        warnings = fields.get("recognition_warnings") or []
        # 多题返回只取第一道重识本行；一道有效题都没有时 fields 置 None，
        # 下面只标 failed，不拿空字段覆盖原题（空题就是这么攒出来的）。
        _items = fields.get("questions")
        if isinstance(_items, list):
            _valid = [it for it in _items
                      if isinstance(it, dict) and str(it.get("question_text") or "").strip()]
            fields = _valid[0] if _valid else None
    except Exception as e:
        msg = str(e)
        if "超时" in msg:
            warnings = ["识别超时，请点“重试识别”，不要重新拍（55 秒内没认完）"]
        elif "限流 429" in msg:
            warnings = [f"GLM 限流了（429），等一两分钟再点“重试识别”，不要连点（{msg}）"]
        else:
            warnings = [f"AI 识别失败：{msg}，请手动填写"]
        fields = {"recognition_warnings": warnings}
        ai_raw = warnings[0]
        status = "failed"
    if fields is None:
        # 重识一道有效题都没认出来：只标失败，不动原题文本。
        with conn() as c:
            c.execute(
                """UPDATE questions SET recognition_status='failed', needs_review=1,
                     ai_raw_json=?, updated_at=datetime('now','localtime') WHERE id=?""",
                (ai_raw, qid))
            d = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
            d["recognition_warnings"] = warnings or ["没有识别出题目，请手动填写"]
            return d
    needs_review = 1 if (status == "failed" or fields.get("needs_review", True)
                         or fields.get("confidence", "medium") == "low") else 0
    is_wrong = 1 if fields.get("is_wrong", True) else 0
    with conn() as c:
        c.execute(
            """UPDATE questions SET question_type=?, question_text=?, student_answer=?,
                 correct_answer=?, observed_error=?, error_reason=?, knowledge_points=?,
                 solution_steps=?, recognition_status=?, confidence=?, needs_review=?,
                 is_wrong=?, ai_raw_json=?, updated_at=datetime('now','localtime') WHERE id=?""",
            (fields.get("question_type") or "", fields.get("question_text") or "",
             fields.get("student_answer") or "", fields.get("correct_answer") or "",
             fields.get("observed_error") or "", fields.get("error_reason") or "",
             json.dumps(fields.get("knowledge_points") or [], ensure_ascii=False),
             json.dumps(fields.get("solution_steps") or [], ensure_ascii=False),
             status, fields.get("confidence") or "medium", needs_review, is_wrong, ai_raw, qid))
        d = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
        d["recognition_warnings"] = warnings
        # 第二阶段：文本模型异步补解题步骤（后台任务，不阻塞这次返回）。
        asyncio.create_task(_backfill_steps(qid, d, cfg, prof["grade"]))
        return d


class ConfirmBody(BaseModel):
    question_text: str
    student_answer: str = ""
    correct_answer: str
    subject: str | None = None
    question_type: str | None = None
    observed_error: str | None = None
    error_reason: str | None = None
    knowledge_points: list[str] | None = None
    solution_steps: list[str] | None = None
    difficulty: str | None = None


@app.post("/api/questions/{qid}/confirm")
def confirm_question(qid: int, body: ConfirmBody, profile: int = Query(...)):
    if not body.question_text.strip() or not body.correct_answer.strip():
        raise HTTPException(400, "题目、正确答案必须确认后才能进复习计划")
    with conn() as c:
        q = get_question(c, qid, profile)
        prof = get_profile(c, profile)
        if body.subject is not None and body.subject not in profile_subjects(prof):
            raise HTTPException(400, f"科目不在该孩子学科范围：{body.subject}")
        if q["recognition_status"] == "mastered":
            raise HTTPException(400, "已掌握的题不用再确认")
        c.execute(
            """UPDATE questions SET question_text=?, student_answer=?, correct_answer=?,
                 subject=COALESCE(?,subject), question_type=COALESCE(?,question_type),
                 observed_error=COALESCE(?,observed_error), error_reason=COALESCE(?,error_reason),
                 knowledge_points=COALESCE(?,knowledge_points),
                 solution_steps=COALESCE(?,solution_steps),
                 difficulty=COALESCE(?,difficulty),
                 recognition_status='confirmed', interval_stage=0,
                 next_review_date=?, needs_review=0, updated_at=datetime('now','localtime') WHERE id=?""",
            (body.question_text, body.student_answer, body.correct_answer,
             body.subject, body.question_type, body.observed_error, body.error_reason,
             json.dumps(body.knowledge_points, ensure_ascii=False) if body.knowledge_points is not None else None,
             json.dumps(body.solution_steps, ensure_ascii=False) if body.solution_steps is not None else None,
             body.difficulty,
             (date.today() + timedelta(days=1)).isoformat(), qid))
        return row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())


# ---------- today / reviews ----------
@app.get("/api/today")
def today(profile: int = Query(...)):
    with conn() as c:
        prof = get_profile(c, profile)
        today_s = date.today().isoformat()
        rows = c.execute(
            """SELECT * FROM questions WHERE profile_id=? AND recognition_status='confirmed'
               AND mastery_status='learning' AND next_review_date<=? ORDER BY next_review_date, wrong_count DESC""",
            (profile, today_s)).fetchall()
        out, used = [], 0
        limit = prof["daily_limit"]
        budget = prof["daily_minutes"] or DAILY_MINUTES
        for r in rows:
            w = TIME_WEIGHT.get(r["difficulty"], 2)
            if len(out) >= limit or used + w > budget:
                break
            out.append(row2dict(r))
            used += w
        return {"profile": profile_out(prof), "date": today_s, "minutes_used": used,
                "minutes_budget": budget, "total_due": len(rows), "questions": out}


class ReviewBody(BaseModel):
    question_id: int
    profile: int
    result: str  # correct / wrong
    duration_seconds: int = 0
    idempotency_key: str | None = None


@app.post("/api/reviews")
def submit_review(body: ReviewBody):
    if body.result not in ("correct", "wrong"):
        raise HTTPException(400, "result 只能是 correct/wrong")
    with conn() as c:
        q = get_question(c, body.question_id, body.profile)
        if q["recognition_status"] != "confirmed":
            raise HTTPException(400, "草稿题不能复习，先确认")
        if body.idempotency_key:
            dup = c.execute("SELECT * FROM reviews WHERE idempotency_key=?",
                            (body.idempotency_key,)).fetchone()
            if dup:
                return {"duplicate": True, "review": dict(dup)}
        today_d = date.today()
        if body.result == "correct":
            stage = min(q["interval_stage"] + 1, len(INTERVALS))
            nxt = next_review_from(today_d, stage)
            mastered = stage >= len(INTERVALS)
            c.execute("""UPDATE questions SET interval_stage=?, correct_count=correct_count+1,
                         next_review_date=?, mastery_status=?, recognition_status=?,
                         updated_at=datetime('now','localtime') WHERE id=?""",
                      (stage, nxt, "mastered" if mastered else "learning",
                       "mastered" if mastered else "confirmed", body.question_id))
        else:  # 做错退回第一档，次日再来
            stage = 0
            c.execute("""UPDATE questions SET interval_stage=0, wrong_count=wrong_count+1,
                         next_review_date=?, updated_at=datetime('now','localtime') WHERE id=?""",
                      ((today_d + timedelta(days=1)).isoformat(), body.question_id))
        cur = c.execute(
            """INSERT INTO reviews (question_id, profile_id, review_date, result,
                 duration_seconds, idempotency_key) VALUES (?,?,?,?,?,?)""",
            (body.question_id, body.profile, today_d.isoformat(), body.result,
             max(0, body.duration_seconds), body.idempotency_key))
        return {"duplicate": False,
                "review": dict(c.execute("SELECT * FROM reviews WHERE id=?", (cur.lastrowid,)).fetchone())}


# ---------- questions CRUD ----------
@app.get("/api/questions")
def list_questions(profile: int = Query(...), subject: str | None = None,
                   status: str | None = None):
    with conn() as c:
        get_profile(c, profile)
        sql = "SELECT * FROM questions WHERE profile_id=? AND TRIM(question_text)<>''"; args = [profile]
        if subject:
            sql += " AND subject=?"; args.append(subject)
        if status:
            sql += " AND recognition_status=?"; args.append(status)
        sql += " ORDER BY created_at DESC"
        return [row2dict(r) for r in c.execute(sql, args)]


@app.get("/api/questions/{qid}")
def get_one(qid: int, profile: int = Query(...)):
    with conn() as c:
        return row2dict(get_question(c, qid, profile))


class QuestionUpdate(BaseModel):
    subject: str | None = None
    question_text: str | None = None
    student_answer: str | None = None
    correct_answer: str | None = None
    observed_error: str | None = None
    error_reason: str | None = None
    knowledge_points: list[str] | None = None
    solution_steps: list[str] | None = None
    difficulty: str | None = None
    next_review_date: str | None = None
    mastery_status: str | None = None


@app.put("/api/questions/{qid}")
def update_question(qid: int, body: QuestionUpdate, profile: int = Query(...), _user=Depends(current_user)):
    with conn() as c:
        q = get_question(c, qid, profile)
        if body.subject is not None:
            prof = get_profile(c, profile)
            if body.subject not in profile_subjects(prof):
                raise HTTPException(400, f"科目不在该孩子学科范围：{body.subject}")
        sets, args = [], []
        for f in ("subject", "question_text", "student_answer", "correct_answer",
                  "observed_error", "error_reason", "difficulty", "next_review_date",
                  "mastery_status"):
            v = getattr(body, f)
            if v is not None:
                sets.append(f"{f}=?"); args.append(v)
        for f in ("knowledge_points", "solution_steps"):
            v = getattr(body, f)
            if v is not None:
                sets.append(f"{f}=?"); args.append(json.dumps(v, ensure_ascii=False))
        if body.mastery_status == "mastered":
            sets.append("recognition_status='mastered'")
        if not sets:
            return row2dict(q)
        sets.append("updated_at=datetime('now','localtime')")
        c.execute(f"UPDATE questions SET {', '.join(sets)} WHERE id=?", (*args, qid))
        return row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())


@app.delete("/api/questions/{qid}")
def delete_question(qid: int, profile: int = Query(...), _user=Depends(current_user)):
    with conn() as c:
        get_question(c, qid, profile)
        # 子表先清，否则外键报错（复习/问答/审校/附件都挂在这道题上）
        for tbl in ("ai_qa", "reviews", "admin_reviews", "attachments"):
            c.execute(f"DELETE FROM {tbl} WHERE question_id=?", (qid,))
        # 变式题指向原题：先清变式题的子表再删变式题
        variants = [r[0] for r in c.execute("SELECT id FROM questions WHERE variant_of=?", (qid,))]
        for vid in variants:
            for tbl in ("ai_qa", "reviews", "admin_reviews", "attachments"):
                c.execute(f"DELETE FROM {tbl} WHERE question_id=?", (vid,))
            c.execute("DELETE FROM questions WHERE id=?", (vid,))
        c.execute("DELETE FROM questions WHERE id=?", (qid,))
        return {"deleted": qid}


@app.post("/api/questions/cleanup-empty-drafts")
def cleanup_empty_drafts(profile: int = Query(...), _user=Depends(current_user)):
    """一键清理空题：删掉该档案下题目为空的草稿/失败题（识别失败攒下的
    “(无题干)”空草稿），已确认/已掌握的题不动。子表（复习/问答/审校/附件）
    跟着清；原图文件只在没有其他题再引用它时才删（多题共用一张图）。"""
    with conn() as c:
        get_profile(c, profile)
        rows = c.execute(
            """SELECT id, original_image FROM questions WHERE profile_id=?
                 AND TRIM(question_text)='' AND recognition_status IN ('draft','failed')""",
            (profile,)).fetchall()
        ids = [r["id"] for r in rows]
        images = [r["original_image"] for r in rows if r["original_image"]]
        for qid in ids:
            variants = [r[0] for r in c.execute(
                "SELECT id FROM questions WHERE variant_of=?", (qid,))]
            for vid in variants:
                for tbl in ("ai_qa", "reviews", "admin_reviews", "attachments"):
                    c.execute(f"DELETE FROM {tbl} WHERE question_id=?", (vid,))
                c.execute("DELETE FROM questions WHERE id=?", (vid,))
            for tbl in ("ai_qa", "reviews", "admin_reviews", "attachments"):
                c.execute(f"DELETE FROM {tbl} WHERE question_id=?", (qid,))
            c.execute("DELETE FROM questions WHERE id=?", (qid,))
        for img in images:
            still = c.execute("SELECT COUNT(*) FROM questions WHERE original_image=?",
                              (img,)).fetchone()[0]
            if not still:
                (UPLOAD_DIR / img).unlink(missing_ok=True)
        return {"deleted": len(ids), "ids": ids}


@app.post("/api/questions/{qid}/variant")
async def generate_variant_endpoint(qid: int, profile: int = Query(...)):
    """变式题生成（真功能）：错2次以上、每题最多1道。
    无 Key 返回 502 明示去设置页填 Key；自检不过的变式只存 draft +
    needs_review，不直接推给孩子。变式题不计入原题复习次数。"""
    with conn() as c:
        q = get_question(c, qid, profile)
        prof = get_profile(c, profile)
        orig = row2dict(q)
    if orig["wrong_count"] < 2:
        raise HTTPException(400, "错2次以上才出变式题")
    if orig["variant_generated"] >= 1:
        raise HTTPException(400, "同一道题最多1道变式题")
    with conn() as c:
        existed = c.execute("SELECT id FROM questions WHERE variant_of=?", (qid,)).fetchone()
        if existed:
            raise HTTPException(400, "同一道题最多1道变式题")
    cfg = settings.get_llm_config()
    if not cfg["api_key"]:
        raise HTTPException(502, "未配置 API Key，请先在系统设置里填 Key（GLM/DeepSeek）再生成变式题")
    try:
        variant = await llm_mod.generate_variant(orig, grade=prof["grade"], config=cfg)
    except llm_mod.LLMUnavailable as e:
        raise HTTPException(502, f"变式题生成失败：{e}")
    except Exception as e:
        raise HTTPException(502, f"变式题生成失败：{e}")
    # 自检：纯规则 + LLM 二次核验，任一不过都标 needs_review、不直接推
    issues = llm_mod.variant_self_check(orig, variant)
    verified, verify_reason = await llm_mod.verify_variant(orig, variant, config=cfg)
    if not verified:
        issues.append(f"LLM 自检不通过：{verify_reason}" if verify_reason else "LLM 自检不通过")
    needs_review = 1 if issues else 0
    with conn() as c:
        cur = c.execute(
            """INSERT INTO questions (profile_id, subject, question_type, question_text,
                 student_answer, correct_answer, observed_error, error_reason,
                 knowledge_points, solution_steps, original_image, recognition_status,
                 confidence, difficulty, interval_stage, next_review_date,
                 variant_of, is_variant, needs_review, ai_raw_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (profile, orig["subject"], orig["question_type"], variant["question_text"],
             "", variant["correct_answer"], "", "",
             json.dumps(orig["knowledge_points"], ensure_ascii=False),
             json.dumps(variant["solution_steps"], ensure_ascii=False),
             "", "confirmed" if not needs_review else "draft",
             "high" if not needs_review else "low", variant["difficulty"], 0,
             (date.today() + timedelta(days=1)).isoformat() if not needs_review else None,
             qid, 1, needs_review, variant.get("ai_raw_json", "")))
        vid = cur.lastrowid
        c.execute("UPDATE questions SET variant_generated=1, updated_at=datetime('now','localtime') WHERE id=?", (qid,))
        out = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (vid,)).fetchone())
    out["self_check_issues"] = issues
    out["verified"] = verified
    return out


# ---------- admin review queue（Muse 后台审校 + 家长同一处看） ----------
def _review_reason(q):
    if q["needs_review"]:
        return "需人工复核"
    if q["recognition_status"] == "failed":
        return "识别失败"
    if q["confidence"] == "low":
        return "识别置信度低"
    if q["error_reason"] and q["recognition_status"] == "draft":
        return "AI 推测错因待确认"
    return "待审校"


@app.get("/api/admin/review-queue")
def review_queue(profile: int | None = None, subject: str | None = None,
                 _user=Depends(current_user)):
    """待审校队列：needs_review / 识别失败 / AI 推测错因的草稿题。
    低置信度在上传时已置 needs_review=1，不再单列 confidence 条件，
    否则家长手动确认过的题永远出不了队列。
    不传 profile 时返回两娃的（家长总览），每条带所属档案。
    subject 传了只返回该科；空题（题干为空的失败草稿）不在队列里显示，
    走设置页“一键清理空题”删掉。"""
    with conn() as c:
        # OR 组必须加括号，否则 AND profile_id 只绑在最后一项上（两娃隔离失效）
        sql = """SELECT * FROM questions WHERE TRIM(question_text)<>''
                 AND (needs_review=1 OR recognition_status='failed'
                  OR (error_reason<>'' AND recognition_status='draft'))"""
        args = []
        if profile is not None:
            get_profile(c, profile)
            sql += " AND profile_id=?"
            args.append(profile)
        if subject:
            sql += " AND subject=?"
            args.append(subject)
        sql += " ORDER BY created_at DESC"
        out = []
        for r in c.execute(sql, args):
            d = row2dict(r)
            d["review_reason"] = _review_reason(r)
            out.append(d)
        return out


class AdminReviewBody(BaseModel):
    profile: int | None = None
    action: str = "approve"  # approve / fix
    note: str = ""
    question_text: str | None = None
    student_answer: str | None = None
    correct_answer: str | None = None
    observed_error: str | None = None
    error_reason: str | None = None
    knowledge_points: list[str] | None = None
    solution_steps: list[str] | None = None
    next_review_date: str | None = None


@app.post("/api/admin/review/{qid}")
def admin_review(qid: int, body: AdminReviewBody, _user=Depends(current_user)):
    if body.action not in ("approve", "fix"):
        raise HTTPException(400, "action 只能是 approve/fix")
    with conn() as c:
        q = get_question(c, qid, body.profile)
        sets, args = [], []
        for f in ("question_text", "student_answer", "correct_answer",
                  "observed_error", "error_reason"):
            v = getattr(body, f)
            if v is not None:
                sets.append(f"{f}=?"); args.append(v)
        for f in ("knowledge_points", "solution_steps"):
            v = getattr(body, f)
            if v is not None:
                sets.append(f"{f}=?"); args.append(json.dumps(v, ensure_ascii=False))
        sets.append("needs_review=0")
        sets.append("reviewed_at=datetime('now','localtime')")
        if body.action == "approve":
            # 通过：题目+正确答案齐全才进复习计划，否则仍留草稿
            qtext = body.question_text if body.question_text is not None else q["question_text"]
            cans = body.correct_answer if body.correct_answer is not None else q["correct_answer"]
            if qtext.strip() and cans.strip():
                sets.append("recognition_status='confirmed'")
                sets.append("interval_stage=0")
                nxt = body.next_review_date or (date.today() + timedelta(days=1)).isoformat()
                sets.append("next_review_date=?"); args.append(nxt)
        sets.append("updated_at=datetime('now','localtime')")
        c.execute(f"UPDATE questions SET {', '.join(sets)} WHERE id=?", (*args, qid))
        cur = c.execute(
            "INSERT INTO admin_reviews (question_id, profile_id, reviewer, action, note) VALUES (?,?,?,?,?)",
            (qid, q["profile_id"], "muse", body.action, body.note or ""))
        log = dict(c.execute("SELECT * FROM admin_reviews WHERE id=?", (cur.lastrowid,)).fetchone())
        out = row2dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
    out["review_log"] = log
    return out


# ---------- weekly summary ----------
@app.get("/api/weekly")
def weekly(profile: int = Query(...), week: str | None = None):
    """每周小结：week 传本周一日期（YYYY-MM-DD），默认本周。
    新增题数、本周复习数/做对率、薄弱 Top3、连续天数。只读展示。"""
    with conn() as c:
        prof = get_profile(c, profile)
        today_d = date.today()
        monday = date.fromisoformat(week) if week else today_d - timedelta(days=today_d.weekday())
        sunday = monday + timedelta(days=6)
        ws, we = monday.isoformat(), sunday.isoformat()
        # 本周新增：只算有题干的真题（空题草稿不算，免得“本周新增 6 道”
        # 和实际题数对不上）；草稿/失败/已确认都算，只要题干非空。
        new_count = c.execute(
            """SELECT COUNT(*) FROM questions WHERE profile_id=?
                 AND TRIM(question_text)<>''
                 AND substr(created_at,1,10) BETWEEN ? AND ?""",
            (profile, ws, we)).fetchone()[0]
        revs = c.execute(
            "SELECT result FROM reviews WHERE profile_id=? AND review_date BETWEEN ? AND ?",
            (profile, ws, we)).fetchall()
        review_count = len(revs)
        correct_count = sum(1 for r in revs if r["result"] == "correct")
        # 薄弱 Top3：本周做错的题涉及的知识点加权；本周无做错则退回全量排行
        agg = {}
        for r in c.execute(
                """SELECT q.knowledge_points FROM reviews r JOIN questions q ON q.id=r.question_id
                   WHERE r.profile_id=? AND r.review_date BETWEEN ? AND ? AND r.result='wrong'""",
                (profile, ws, we)):
            for kp in json.loads(r["knowledge_points"] or "[]"):
                agg[kp] = agg.get(kp, 0) + 1
        if not agg:
            for r in c.execute(
                    "SELECT knowledge_points, wrong_count FROM questions WHERE profile_id=? AND recognition_status IN ('confirmed','mastered')",
                    (profile,)):
                for kp in json.loads(r["knowledge_points"] or "[]"):
                    agg[kp] = agg.get(kp, 0) + max(1, r["wrong_count"])
        days = {r[0] for r in c.execute("SELECT DISTINCT review_date FROM reviews WHERE profile_id=?", (profile,))}
        streak, d = 0, today_d
        if d.isoformat() not in days:
            d -= timedelta(days=1)
        while d.isoformat() in days:
            streak += 1
            d -= timedelta(days=1)
        return {"profile": profile_out(prof), "week_start": ws, "week_end": we,
                "new_count": new_count, "review_count": review_count,
                "correct_count": correct_count,
                "correct_rate": round(correct_count / review_count, 2) if review_count else 0,
                "weak_top3": [{"knowledge_point": k, "score": v}
                              for k, v in sorted(agg.items(), key=lambda x: -x[1])[:3]],
                "streak": streak}


# ---------- ask / qa ----------
class AskBody(BaseModel):
    profile: int
    question: str


@app.post("/api/questions/{qid}/ask")
async def ask_question(qid: int, body: AskBody):
    with conn() as c:
        q = get_question(c, qid, body.profile)
        hist = c.execute(
            "SELECT question_text, answer_text FROM ai_qa WHERE question_id=? AND status='success' ORDER BY created_at DESC LIMIT 3",
            (qid,)).fetchall()
    steps = json.loads(q["solution_steps"] or "[]")
    try:
        answer = await llm_mod.question_answer(
            q["question_text"], steps, body.question,
            qa_history=[(r["question_text"], r["answer_text"]) for r in hist],
            config=settings.get_llm_config(), subject=q["subject"])
        status = "success"
    except Exception as e:
        answer = f"AI 暂不可用：{e}，可重试或请家长帮忙"
        status = "failed"
    with conn() as c:
        cur = c.execute(
            "INSERT INTO ai_qa (question_id, profile_id, question_text, answer_text, status) VALUES (?,?,?,?,?)",
            (qid, body.profile, body.question, answer, status))
        rec = dict(c.execute("SELECT * FROM ai_qa WHERE id=?", (cur.lastrowid,)).fetchone())
    if status == "failed":
        raise HTTPException(502, answer)
    return rec


@app.get("/api/questions/{qid}/qa")
def list_qa(qid: int, profile: int = Query(...)):
    with conn() as c:
        get_question(c, qid, profile)
        return [dict(r) for r in c.execute(
            "SELECT * FROM ai_qa WHERE question_id=? ORDER BY created_at", (qid,))]


# ---------- weak points ----------
@app.get("/api/weak-points")
def weak_points(profile: int = Query(...)):
    with conn() as c:
        get_profile(c, profile)
        rows = c.execute(
            "SELECT knowledge_points, wrong_count FROM questions WHERE profile_id=? AND recognition_status IN ('confirmed','mastered')",
            (profile,)).fetchall()
        agg = {}
        for r in rows:
            for kp in json.loads(r["knowledge_points"] or "[]"):
                agg[kp] = agg.get(kp, 0) + max(1, r["wrong_count"])
        return [{"knowledge_point": k, "score": v}
                for k, v in sorted(agg.items(), key=lambda x: -x[1])]


@app.get("/api/health")
def health():
    cfg = settings.get_llm_config()
    secret_file = settings.SECRET_FILE
    return {"ok": True, "version": APP_VERSION, "released_at": RELEASE_DATE,
            "llm_provider": cfg["provider"],
            "llm_configured": bool(cfg["api_key"]),
            "db_exists": DB_PATH.exists(),
            "db_size": DB_PATH.stat().st_size if DB_PATH.exists() else 0,
            "uploads_exists": UPLOAD_DIR.exists(),
            "uploads_files": sum(1 for _ in UPLOAD_DIR.rglob("*") if _.is_file()),
            "settings_secret_exists": secret_file.exists()}
