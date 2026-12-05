"""登录/注册测试：独立库 /tmp/wq_auth_test.db，独立加载 app 模块副本。

不碰共享测试库 /tmp/wq_test.db：app.py 以模块名 app_auth 再加载一份，
WQ_DB 指向独立库；共享的 llm/settings_store 模块只被登录测试间接用到
（无 Key 上传留草稿，与登录逻辑无关）。
"""
import importlib.util
import io
import os
import sqlite3
import sys
from datetime import date

from PIL import Image

BASE = os.path.dirname(os.path.dirname(__file__))
DB = "/tmp/wq_auth_test.db"
for suffix in ("", "-wal", "-shm"):
    if os.path.exists(DB + suffix):
        os.remove(DB + suffix)
os.environ["WQ_DB"] = DB

from fastapi.testclient import TestClient  # noqa: E402


def _load_app():
    spec = importlib.util.spec_from_file_location("app_auth", os.path.join(BASE, "app.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


appmod = _load_app()
admin = TestClient(appmod.app)   # 注册后即管理员，Cookie 保持登录态
anon = TestClient(appmod.app)    # 从不登录的客户端
viewer = TestClient(appmod.app)  # 管理员建的普通用户


def _img():
    b = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(b, "JPEG")
    return b.getvalue()


def _mk_confirmed(profile=1):
    """管理员建一道已确认的题，供普通用户复习用（手动录入建草稿，再确认）。"""
    r = admin.post("/api/questions/manual",
                   json={"profile": profile, "subject": "数学",
                         "question_text": "2(x+3)=14，x=?", "student_answer": "2x+3=14",
                         "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    q = r.json()
    r = admin.post(f"/api/questions/{q['id']}/confirm?profile={profile}", json={
        "question_text": "2(x+3)=14，x=?", "student_answer": "2x+3=14",
        "correct_answer": "x=4", "knowledge_points": ["去括号"],
        "solution_steps": ["2x+6=14", "2x=8", "x=4"]})
    assert r.status_code == 200, r.text
    # 两道审核：家长确认后补 Muse 审核，否则进不了复习
    r = admin.post(f"/api/admin/review/{q['id']}/muse",
                   json={"profile": profile, "action": "approve"})
    assert r.status_code == 200, r.text
    return r.json()


def test_status_unregistered_then_first_register_becomes_admin():
    assert anon.get("/api/auth/status").json() == {"registered": False}
    r = admin.post("/api/auth/register", json={"username": "admin", "password": "admin12345"})
    assert r.status_code == 200, r.text
    assert r.json()["role"] == "admin" and r.json()["username"] == "admin"
    assert "password_hash" not in r.text  # 响应里不带密码哈希
    assert anon.get("/api/auth/status").json() == {"registered": True}
    me = admin.get("/api/auth/me").json()
    assert me["username"] == "admin" and me["role"] == "admin"


def test_second_register_rejected():
    r = anon.post("/api/auth/register", json={"username": "someone", "password": "someone1"})
    assert r.status_code == 403
    assert "管理员" in r.text


def test_login_wrong_password_401():
    r = anon.post("/api/auth/login", json={"username": "admin", "password": "wrongpass"})
    assert r.status_code == 401
    r = anon.post("/api/auth/login", json={"username": "nobody", "password": "whatever1"})
    assert r.status_code == 401


def test_unauthenticated_api_401_home_redirects_health_exempt():
    assert anon.get("/api/today?profile=1").status_code == 401
    assert anon.get("/api/profiles").status_code == 401
    assert anon.get("/api/auth/me").status_code == 401
    r = anon.get("/", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/login"
    assert anon.get("/api/health").status_code == 200
    assert anon.get("/login").status_code == 200
    assert "错题轻记" in anon.get("/login").text


def test_all_accounts_same_permissions():
    r = admin.post("/api/admin/users", json={"username": "viewer", "password": "viewer123", "role": "user"})
    assert r.status_code == 200, r.text
    assert r.json()["role"] == "user"
    viewer_id = r.json()["id"]
    r = viewer.post("/api/auth/login", json={"username": "viewer", "password": "viewer123"})
    assert r.status_code == 200, r.text
    q = _mk_confirmed(profile=1)
    admin.put(f"/api/questions/{q['id']}?profile=1",
              json={"next_review_date": date.today().isoformat()})
    # 普通用户：查看、复习可以
    assert viewer.get("/api/questions?profile=1").status_code == 200
    r = viewer.post("/api/reviews", json={"question_id": q["id"], "profile": 1,
                                          "result": "correct",
                                          "idempotency_key": "viewer-rev-1"})
    assert r.status_code == 200, r.text
    # 权限一致：改字段、系统设置、改档案、审校通过，普通用户都能做；删题也不分权限
    assert viewer.put(f"/api/questions/{q['id']}?profile=1",
                      json={"question_text": "改"}).status_code == 200
    assert viewer.put("/api/settings", json={"llm_provider": "glm"}).status_code == 200
    assert viewer.get("/api/settings").status_code == 200
    assert viewer.get("/api/admin/review-queue?profile=1").status_code == 200
    assert viewer.post(f"/api/admin/review/{q['id']}",
                       json={"profile": 1, "action": "approve"}).status_code == 200
    assert viewer.put(f"/api/profiles/1", json={"name": "viewer改名"}).status_code == 200
    q2 = _mk_confirmed(profile=1)
    # 删除直接删，不分权限：普通用户 200，题没了（回收站已取消）
    assert viewer.delete(f"/api/questions/{q2['id']}?profile=1").status_code == 200
    # 管用户（添加新用户、改密码）也不分权限：普通用户都能做
    assert viewer.post("/api/admin/users", json={"username": "xuser", "password": "x123456"}).status_code == 200
    assert viewer.get("/api/admin/users").status_code == 200
    assert viewer.put(f"/api/admin/users/{viewer_id}", json={"password": "newpass123"}).status_code == 200
    # 自己的密码改完能用新密码登录（旧密码不行）；改回原密码，不影响后续用例
    pw = TestClient(appmod.app)
    assert pw.post("/api/auth/login", json={"username": "viewer", "password": "newpass123"}).status_code == 200
    assert pw.post("/api/auth/login", json={"username": "viewer", "password": "viewer123"}).status_code == 401
    assert viewer.put(f"/api/admin/users/{viewer_id}", json={"password": "viewer123"}).status_code == 200
    # 管理员改密码成功，新密码能登录、旧密码不行
    r = admin.post("/api/admin/users", json={"username": "pwuser", "password": "pwuser123", "role": "user"})
    assert r.status_code == 200, r.text
    pw_id = r.json()["id"]
    assert admin.put(f"/api/admin/users/{pw_id}", json={"password": "pwuser999"}).status_code == 200
    pw = TestClient(appmod.app)
    assert pw.post("/api/auth/login", json={"username": "pwuser", "password": "pwuser999"}).status_code == 200
    assert pw.post("/api/auth/login", json={"username": "pwuser", "password": "pwuser123"}).status_code == 401


def test_disabled_user_cannot_login():
    users = admin.get("/api/admin/users").json()
    vid = [u["id"] for u in users if u["username"] == "viewer"][0]
    r = admin.put(f"/api/admin/users/{vid}", json={"active": False})
    assert r.status_code == 200 and r.json()["active"] is False
    # 停用即吊销会话：之前登录的 Cookie 也失效
    assert viewer.get("/api/questions?profile=1").status_code == 401
    r = viewer.post("/api/auth/login", json={"username": "viewer", "password": "viewer123"})
    assert r.status_code == 403
    # 不分权限后自我降级也不拦：角色只作标识，改完再改回来（不停用自己，
    # 否则会话被吊销、共享测试库里的 admin 也会被停用，影响后续用例）
    me = admin.get("/api/auth/me").json()
    assert admin.put(f"/api/admin/users/{me['id']}", json={"role": "user"}).status_code == 200
    assert admin.get("/api/auth/me").json()["role"] == "user"
    assert admin.put(f"/api/admin/users/{me['id']}", json={"role": "admin"}).status_code == 200


def test_logout_clears_session_and_password_not_plaintext():
    r = admin.post("/api/auth/logout")
    assert r.status_code == 200
    assert admin.get("/api/auth/me").status_code == 401
    # 密码只存哈希，不存明文
    con = sqlite3.connect(DB)
    row = con.execute("SELECT password_hash FROM users WHERE username='admin'").fetchone()
    con.close()
    assert row and row[0].startswith("pbkdf2_sha256$200000$")
    assert "admin12345" not in row[0]
