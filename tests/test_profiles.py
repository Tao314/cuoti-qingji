"""每个孩子单独设学科：家长（管理员）管孩子，学科按孩子存，不按年级写死。"""
import io
import os
import sqlite3
import sys
import uuid

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402
import app as appmod  # noqa: E402

client = TestClient(appmod.app)
from auth_helper import ensure_login  # noqa: E402

ensure_login(client)
DB = "/tmp/wq_test.db"
FOUR = ["数学", "语文", "英语", "科学"]
POOL = FOUR + ["物理", "化学", "生物", "历史", "地理"]


def _img():
    b = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(b, "JPEG")
    return b.getvalue()


def _mk_child(**kw):
    body = {"name": f"测试孩子-{uuid.uuid4().hex[:6]}", "grade": "初三"}
    body.update(kw)
    r = client.post("/api/profiles", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _mk_question(profile, subject="数学"):
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": subject,
                          "question_text": "测试题", "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    q = r.json()
    r = client.post(f"/api/questions/{q['id']}/confirm?profile={profile}", json={
        "question_text": "测试题", "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    # 两道审核：家长确认后补 Muse 审核，否则进不了复习
    r = client.post(f"/api/admin/review/{q['id']}/muse",
                    json={"profile": profile, "action": "approve"})
    assert r.status_code == 200, r.text
    return q


def _db_questions(profile):
    con = sqlite3.connect(DB)
    n = con.execute("SELECT COUNT(*) FROM questions WHERE profile_id=?", (profile,)).fetchone()[0]
    con.close()
    return n


def test_create_child_default_subjects_by_grade():
    kid = _mk_child()
    assert kid["subjects"] == FOUR
    assert kid["daily_limit"] == 5 and kid["active"] is True
    body = client.get(f"/api/subjects?profile={kid['id']}").json()
    assert body["subjects"] == FOUR
    # 四年级默认也是四科（年级只决定默认推荐，不再锁死）
    kid2 = _mk_child(grade="小学四年级", daily_limit=3)
    assert kid2["subjects"] == FOUR and kid2["daily_limit"] == 3


def test_create_child_custom_subjects():
    kid = _mk_child(subjects=["数学", "物理", "化学"])
    assert kid["subjects"] == ["数学", "物理", "化学"]
    assert client.get(f"/api/subjects?profile={kid['id']}").json()["subjects"] == ["数学", "物理", "化学"]
    # 种子两娃不受影响，还是各自的四科
    assert client.get("/api/subjects?profile=1").json()["subjects"] == FOUR
    assert client.get("/api/subjects?profile=2").json()["subjects"] == FOUR


def test_create_child_rejects_bad_subjects():
    for bad in ([], ["美术"], ["数学", "美术"]):
        r = client.post("/api/profiles", json={"name": "x", "grade": "初三", "subjects": bad})
        assert r.status_code == 400, (bad, r.text)
    # 学科传成字符串不是列表：请求体校验 422，同样建不成
    r = client.post("/api/profiles", json={"name": "x", "grade": "初三", "subjects": "数学"})
    assert r.status_code == 422
    r = client.post("/api/profiles", json={"name": "", "grade": "初三"})
    assert r.status_code == 400
    r = client.post("/api/profiles", json={"name": "x", "grade": "初三", "daily_limit": 99})
    assert r.status_code == 400


def test_update_child_subjects_reflected_in_subjects_api():
    kid = _mk_child(subjects=["数学", "语文"])
    r = client.put(f"/api/profiles/{kid['id']}", json={"subjects": ["数学", "物理", "生物"]})
    assert r.status_code == 200, r.text
    assert r.json()["subjects"] == ["数学", "物理", "生物"]
    assert client.get(f"/api/subjects?profile={kid['id']}").json()["subjects"] == ["数学", "物理", "生物"]
    # 改名/改上限不影响学科
    r = client.put(f"/api/profiles/{kid['id']}", json={"name": "改名孩子", "daily_limit": 4})
    assert r.status_code == 200
    assert r.json()["subjects"] == ["数学", "物理", "生物"]
    assert r.json()["name"] == "改名孩子" and r.json()["daily_limit"] == 4


def test_upload_subject_outside_child_subjects_rejected():
    kid = _mk_child(subjects=["数学", "物理"])
    before = _db_questions(kid["id"])
    # 物理在池子里且是该孩子的科：通过；语文不在该孩子学科里：400 且不建题
    q = _mk_question(kid["id"], "物理")
    assert q["subject"] == "物理"
    r = client.post("/api/questions/upload", data={"profile": kid["id"], "subject": "语文"},
                    files={"file": ("t.jpg", _img(), "image/jpeg")})
    assert r.status_code == 400 and "不在该孩子学科范围" in r.text
    assert _db_questions(kid["id"]) == before + 1
    # 确认/改科时同样按该孩子学科校验
    r = client.post(f"/api/questions/{q['id']}/confirm?profile={kid['id']}", json={
        "question_text": "t", "correct_answer": "a", "subject": "英语"})
    assert r.status_code == 400


def test_non_admin_can_manage_children_but_not_users():
    uname = f"vp-{uuid.uuid4().hex[:6]}"
    r = client.post("/api/admin/users", json={"username": uname,
                                              "password": "viewer12345", "role": "user"})
    assert r.status_code == 200, r.text
    viewer_id = r.json()["id"]
    viewer = TestClient(appmod.app)
    r = viewer.post("/api/auth/login", json={"username": uname, "password": "viewer12345"})
    assert r.status_code == 200, r.text
    # 权限一致：普通用户也能新建/改/停用/删除孩子档案
    r = viewer.post("/api/profiles", json={"name": "x", "grade": "初三"})
    assert r.status_code == 200, r.text
    kid_id = r.json()["id"]
    assert viewer.put(f"/api/profiles/{kid_id}", json={"daily_limit": 2}).status_code == 200
    assert viewer.put(f"/api/profiles/{kid_id}", json={"active": False}).status_code == 200
    # 停用的档案，普通用户用 include_inactive 也能看到
    all_ids = [p["id"] for p in viewer.get("/api/profiles?include_inactive=1").json()]
    assert kid_id in all_ids
    assert viewer.delete(f"/api/profiles/{kid_id}?delete_questions=true").status_code == 200
    # 唯一区别：管用户（添加新用户、改密码）只管理员
    assert viewer.post("/api/admin/users", json={"username": "y", "password": "y123456"}).status_code == 403
    assert viewer.put(f"/api/admin/users/{viewer_id}", json={"password": "newpass123"}).status_code == 403


def test_deactivate_keeps_questions_and_hides_from_switcher():
    kid = _mk_child(subjects=["数学", "物理"])
    _mk_question(kid["id"], "数学")
    assert _db_questions(kid["id"]) == 1
    r = client.put(f"/api/profiles/{kid['id']}", json={"active": False})
    assert r.status_code == 200 and r.json()["active"] is False
    # 停用后不在切换列表里，但管理员用 include_inactive 还能看到
    ids = [p["id"] for p in client.get("/api/profiles").json()]
    assert kid["id"] not in ids
    all_ids = [p["id"] for p in client.get("/api/profiles?include_inactive=1").json()]
    assert kid["id"] in all_ids
    # 错题保留在库里（只停用不删题），该档案暂时不能再上传
    assert _db_questions(kid["id"]) == 1
    r = client.post("/api/questions/upload", data={"profile": kid["id"], "subject": "数学"},
                    files={"file": ("t.jpg", _img(), "image/jpeg")})
    assert r.status_code == 404
    # 再启用就回来
    r = client.put(f"/api/profiles/{kid['id']}", json={"active": True})
    assert r.status_code == 200 and r.json()["active"] is True
    assert kid["id"] in [p["id"] for p in client.get("/api/profiles").json()]


def test_hard_delete_with_questions_flag_removes_all():
    kid = _mk_child(subjects=["数学"])
    _mk_question(kid["id"], "数学")
    assert _db_questions(kid["id"]) == 1
    # 默认删除只是停用：错题还在
    r = client.delete(f"/api/profiles/{kid['id']}")
    assert r.status_code == 200, r.text
    assert r.json() == {"profile_id": kid["id"], "deactivated": True, "questions_deleted": False}
    assert _db_questions(kid["id"]) == 1
    # 勾选后彻底删除：档案和错题一起没了
    r = client.delete(f"/api/profiles/{kid['id']}?delete_questions=true")
    assert r.status_code == 200, r.text
    assert r.json()["questions_deleted"] is True
    assert kid["id"] not in [p["id"] for p in client.get("/api/profiles?include_inactive=1").json()]
    assert _db_questions(kid["id"]) == 0


def test_last_active_profile_cannot_be_deactivated():
    # 只剩一个启用档案时不能停用/删（否则切换列表空了）
    # 逐个停用直到剩一个，再停最后一个应被拒
    active = [p["id"] for p in client.get("/api/profiles").json()]
    for pid in active[:-1]:
        assert client.put(f"/api/profiles/{pid}", json={"active": False}).status_code == 200
    last = [p["id"] for p in client.get("/api/profiles").json()][0]
    assert client.put(f"/api/profiles/{last}", json={"active": False}).status_code == 400
    assert client.delete(f"/api/profiles/{last}").status_code == 400
    # 恢复：把停用的全启用回来，保证后续测试有档案可用
    for p in client.get("/api/profiles?include_inactive=1").json():
        if not p["active"]:
            assert client.put(f"/api/profiles/{p['id']}", json={"active": True}).status_code == 200
