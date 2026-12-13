"""孩子账号（2026-12-13 Tristan 定）：绑定档案、首次登录强制改密、
只能看自己的东西、预置彤彤/灿灿账号幂等不覆盖已改密码。"""
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ["WQ_DB"] = "/tmp/wq_test.db"

from fastapi.testclient import TestClient  # noqa: E402
import app as appmod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

admin = TestClient(appmod.app)
ensure_login(admin)


def _mk_question(profile):
    r = admin.post("/api/questions/manual", json={
        "profile": profile, "subject": "数学",
        "question_text": f"孩子账号测试题-{profile}-{uuid.uuid4().hex[:6]}",
        "student_answer": "1", "correct_answer": "2"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _make_child(profile=1):
    name = "kid" + uuid.uuid4().hex[:8]
    r = admin.post("/api/admin/users", json={
        "username": name, "password": "child123", "profile_id": profile})
    assert r.status_code == 200, r.text
    u = r.json()
    assert u["profile_id"] == profile and u["is_child"] is True
    assert u["must_change_password"] is True  # 建孩子账号默认首次改密
    c = TestClient(appmod.app)
    r = c.post("/api/auth/login", json={"username": name, "password": "child123"})
    assert r.status_code == 200 and r.json()["must_change_password"] is True
    return c, u


def _change(c, old="child123", new="newpass123"):
    r = c.post("/api/auth/change-password",
               json={"old_password": old, "new_password": new})
    assert r.status_code == 200, r.text
    assert r.json()["must_change_password"] is False
    return r


def test_child_must_change_password_first_login():
    c, _u = _make_child(1)
    # 未改密：数据接口 403、首页跳改密页、改密页本身能开
    r = c.get("/api/questions?profile=1")
    assert r.status_code == 403 and r.json()["must_change_password"] is True
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/change-password"
    assert c.get("/change-password").status_code == 200
    assert c.get("/api/auth/me").json()["must_change_password"] is True
    # 旧密码错 / 新密码太短都拒
    assert c.post("/api/auth/change-password", json={
        "old_password": "wrong", "new_password": "newpass123"}).status_code == 400
    assert c.post("/api/auth/change-password", json={
        "old_password": "child123", "new_password": "123"}).status_code == 400
    _change(c)
    # 改完能进自己的数据
    assert c.get("/api/questions?profile=1").status_code == 200
    assert c.get("/", follow_redirects=False).status_code == 200


def test_child_only_sees_own_profile():
    q1, q2 = _mk_question(1), _mk_question(2)
    c, _u = _make_child(1)
    _change(c)
    # 自己的能看，别人的档案/卡片一律 403
    assert c.get(f"/api/questions/{q1}?profile=1").status_code == 200
    assert c.get("/api/questions?profile=2").status_code == 403
    assert c.get(f"/api/questions/{q2}?profile=2").status_code == 403
    assert c.get(f"/api/questions/{q2}?profile=1").status_code == 403
    assert c.get("/api/stats?profile=2").status_code == 403
    assert c.get("/api/review/overview?profile=2").status_code == 403
    assert c.get("/api/admin/manage/overview?profile=all").status_code == 403
    assert c.get("/api/admin/manage/questions?profile=2").status_code == 403
    assert c.get("/uploads/2/whatever.jpg").status_code == 403
    # 档案列表只有自己；学科/统计/重做/我的错题/只读分类都能用
    ps = c.get("/api/profiles").json()
    assert [p["id"] for p in ps] == [1]
    assert c.get("/api/subjects").json()["profile"] == 1
    assert c.get("/api/stats?profile=1").status_code == 200
    assert c.get("/api/review/overview?profile=1").status_code == 200
    assert c.get("/api/admin/manage/overview?profile=1").status_code == 200
    assert c.get("/api/admin/manage/knowledge-points").status_code == 200
    assert c.get("/api/error-types").status_code == 200
    assert c.get("/api/knowledge-points/library").status_code == 200
    # 重做提交别人的题也挡（体里 question_id 校验）
    assert c.post("/api/reviews", json={
        "question_id": q2, "profile": 1, "result": "correct"}).status_code == 403


def test_child_cannot_delete_settings_or_entry():
    q1 = _mk_question(1)
    c, _u = _make_child(1)
    _change(c)
    assert c.delete(f"/api/questions/{q1}?profile=1").status_code == 403
    assert c.put(f"/api/questions/{q1}?profile=1",
                 json={"question_text": "改"}).status_code == 403
    assert c.get("/api/settings").status_code == 403
    assert c.get("/api/admin/users").status_code == 403
    assert c.post("/api/questions/manual", json={
        "profile": 1, "subject": "数学", "question_text": "x"}).status_code == 403
    assert c.get("/api/assistant/wrong-question-context?profile_id=1&subject=数学"
                 ).status_code == 403
    assert c.post("/api/profiles", json={"name": "x", "grade": "初三"}
                  ).status_code == 403
    # 题还在，没被删/改
    got = admin.get(f"/api/questions/{q1}?profile=1")
    assert got.status_code == 200 and got.json()["question_text"] != "改"


def test_parent_unaffected_and_binding_admin():
    # 家长看全部、进设置/用户管理/批卷入口都不受影响
    assert admin.get("/api/questions?profile=2").status_code == 200
    assert admin.get("/api/settings").status_code == 200
    assert admin.get("/api/admin/users").status_code == 200
    assert admin.get("/api/assistant/wrong-question-context?profile_id=2&subject=数学"
                     ).status_code == 200
    assert len(admin.get("/api/profiles").json()) >= 2
    # 绑不存在的档案拒
    assert admin.post("/api/admin/users", json={
        "username": "kid" + uuid.uuid4().hex[:8], "password": "child123",
        "profile_id": 99999}).status_code == 404
    # 解绑成家长账号后能看全部
    c, u = _make_child(1)
    _change(c)
    assert c.get("/api/questions?profile=2").status_code == 403
    r = admin.put(f"/api/admin/users/{u['id']}", json={"profile_id": None})
    assert r.status_code == 200 and r.json()["profile_id"] is None
    assert c.get("/api/questions?profile=2").status_code == 200


def test_seeded_child_accounts_idempotent_no_overwrite():
    appmod.init_db()  # 部署重启的预置路径
    users = {u["username"]: u for u in admin.get("/api/admin/users").json()}
    assert users["彤彤"]["profile_id"] == 1
    assert users["灿灿"]["profile_id"] == 2
    # 彤彤初始密码 tong 首次登录强制改密（重跑本测试时先由管理员重置回初始）
    c = TestClient(appmod.app)
    r = c.post("/api/auth/login", json={"username": "彤彤", "password": "tong"})
    if r.status_code != 200:
        admin.put(f"/api/admin/users/{users['彤彤']['id']}",
                  json={"password": "tong123", "must_change_password": True})
        r = c.post("/api/auth/login", json={"username": "彤彤", "password": "tong123"})
        assert r.status_code == 200, r.text
        old = "tong123"
    else:
        old = "tong"
    assert r.json()["must_change_password"] is True
    _change(c, old=old, new="tongnew123")
    # 再跑预置：不覆盖已改密码、不把改密标志加回来
    appmod.init_db()
    c2 = TestClient(appmod.app)
    r = c2.post("/api/auth/login", json={"username": "彤彤", "password": "tongnew123"})
    assert r.status_code == 200 and r.json()["must_change_password"] is False
    assert TestClient(appmod.app).post(
        "/api/auth/login", json={"username": "彤彤", "password": "tong"}
    ).status_code == 401
    # 灿灿账号存在且绑档案 2（不动他的密码）
    users = {u["username"]: u for u in admin.get("/api/admin/users").json()}
    assert users["灿灿"]["profile_id"] == 2 and users["灿灿"]["is_child"] is True


def test_child_space_home_six_menus_own_data_only():
    """孩子端空间同款：总览/已录入错题/复习/错因与知识点/题库/知识库
    数据只自己的；前端六菜单文案在页面里。"""
    q1 = _mk_question(1)
    c, _u = _make_child(1)
    _change(c)
    r = c.get("/api/child/home")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["profile"]["id"] == 1
    assert d["overview"]["total_cards"] >= 1
    assert all(s["subject"] for s in d["subjects"])
    assert all("error_types" in s and "knowledge_points" in s
               for s in d["subjects"])
    assert "due_items" in d["review"] and len(d["review"]["stages"]) == 7
    # 知识库/题库种子（空间迁移）：彤彤英语36/数学25/物理12、题库76
    from collections import Counter
    assert Counter(e["subject"] for e in d["knowledge_library"]) == {
        "英语": 36, "数学": 25, "物理": 12}
    assert Counter(q["subject"] for q in d["quiz"]) == {
        "英语": 36, "数学": 33, "物理": 7}
    assert all("answer_index" not in q for q in d["quiz"])  # 答案不下发
    # 别人的档案一律 403
    assert c.get("/api/child/home?profile=2").status_code == 403
    # 前端六菜单 + 不自动跳转持久化
    html = c.get("/").text
    for label in ("总览", "已录入错题", "复习", "错因与知识点", "题库", "知识库"):
        assert label in html
    assert "wq-child-ui" in html and "childShuffle" in html


def test_child_quiz_answer_grading_and_attempt_record():
    c, _u = _make_child(2)
    _change(c)
    d = c.get("/api/child/home").json()
    from collections import Counter
    assert Counter(e["subject"] for e in d["knowledge_library"]) == {
        "数学": 16, "语文": 12}
    assert len(d["quiz"]) == 37
    item = d["quiz"][0]
    # 服务端判分：先答一个，拿到正确答案下标与讲解，再答对
    r = c.post("/api/child/quiz/answer",
               json={"item_id": item["id"], "selected_index": 0})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["correct_answer"] and "explanation" in res
    assert "error_analysis" in res
    r2 = c.post("/api/child/quiz/answer", json={
        "item_id": item["id"], "selected_index": res["answer_index"]})
    assert r2.json()["correct"] is True
    # 别人的题不能答
    other = admin.get("/api/child/home?profile=1").json()["quiz"][0]
    assert c.post("/api/child/quiz/answer", json={
        "item_id": other["id"], "selected_index": 0}).status_code == 404
    # 得分入库并能在 home 读回
    r3 = c.post("/api/child/quiz/attempt", json={
        "mode": "全部", "total": 2, "correct": 1,
        "wrong_item_ids": [item["id"]]})
    assert r3.status_code == 200, r3.text
    attempts = c.get("/api/child/home").json()["quiz_attempts"]
    assert attempts and attempts[0]["total"] == 2
    assert attempts[0]["correct"] == 1


def test_child_space_seed_idempotent_and_parent_unaffected():
    with appmod.conn() as conn:
        before = conn.execute(
            "SELECT COUNT(*) FROM child_quiz_items").fetchone()[0]
        lib_before = conn.execute(
            "SELECT COUNT(*) FROM child_knowledge_library").fetchone()[0]
        att_before = conn.execute(
            "SELECT COUNT(*) FROM child_quiz_attempts").fetchone()[0]
    with appmod.conn() as conn:  # 重跑种子：不重复、不覆盖练习记录
        appmod._seed_child_space(conn)
    with appmod.conn() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM child_quiz_items").fetchone()[0] == before
        assert conn.execute(
            "SELECT COUNT(*) FROM child_knowledge_library"
        ).fetchone()[0] == lib_before
        assert conn.execute(
            "SELECT COUNT(*) FROM child_quiz_attempts").fetchone()[0] == att_before
    assert before == 76 + 37 and lib_before == 73 + 28
    # 家长界面/接口不受影响
    assert admin.get("/api/child/home?profile=2").status_code == 200
    assert admin.get("/api/settings").status_code == 200
    assert admin.get("/").status_code == 200
