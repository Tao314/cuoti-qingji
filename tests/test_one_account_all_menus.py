"""一个账号用四项菜单（2026-12-05 17:38 Tristan 定）。

目前账号不分开：同一个账号里既可以录入也可以做错题；孩子和家长账号
分开是以后再看的事，现在不做账号分离、不做权限区分，一个账号四项菜单
（错题录入、错题重做、错题管理、设置中心）都能用。

本文件验的是：普通用户（非管理员）账号走四项菜单的核心接口都不 403。
删除也不分权限（Tristan 2026-12-05 18:19 定：不分权限，任何账号都能删题）。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)


def _viewer_client():
    r = client.post("/api/admin/users",
                    json={"username": "oneaccountviewer", "password": "viewer12345", "role": "user"})
    assert r.status_code in (200, 400), r.text
    v = TestClient(appmod.app)
    r = v.post("/api/auth/login", json={"username": "oneaccountviewer", "password": "viewer12345"})
    assert r.status_code == 200, r.text
    return v


def _clean(profile=1):
    with appmod.conn() as c:
        qids = [r[0] for r in c.execute("SELECT id FROM questions WHERE profile_id=?", (profile,))]
        for qid in qids:
            for tbl in ("question_knowledge_points", "ai_tasks", "review_hints", "reviews",
                        "ai_qa", "admin_reviews", "attachments", "question_edits"):
                c.execute(f"DELETE FROM {tbl} WHERE question_id=?", (qid,))
            c.execute("DELETE FROM question_relations WHERE question_id=? OR related_question_id=?", (qid, qid))
        c.execute("DELETE FROM questions WHERE variant_of IN (SELECT id FROM questions WHERE profile_id=?)", (profile,))
        c.execute("DELETE FROM questions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM review_sessions WHERE profile_id=?", (profile,))


def test_one_account_uses_all_four_menus():
    """普通账号四项菜单都能用：录入、重做、管理、设置中心核心接口都不 403。"""
    _clean()
    v = _viewer_client()
    # 1. 错题录入：手动建卡 + 点录入直接入库
    r = v.post("/api/questions/manual",
               json={"profile": 1, "subject": "数学", "question_text": "一个账号录入题 2(x+3)=14",
                     "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    qid = r.json()["id"]
    r = v.post(f"/api/questions/{qid}/confirm?profile=1",
               json={"question_text": "一个账号录入题 2(x+3)=14", "student_answer": "x=5",
                     "correct_answer": "x=4", "subject": "数学", "is_wrong": True})
    assert r.status_code == 200, r.text
    # 2. 错题重做：开场次 + 答一题
    r = v.post("/api/review/start", json={"profile": 1})
    assert r.status_code == 200, r.text
    session_id = r.json()["id"]  # /api/review/start 直接返回场次行
    r = v.post("/api/review/answer",
               json={"question_id": qid, "profile": 1, "session_id": session_id,
                     "result": "correct", "idempotency_key": "one-account-1"})
    assert r.status_code == 200, r.text
    # 3. 错题管理：总览 + 列表
    r = v.get("/api/admin/manage/overview?profile=1")
    assert r.status_code == 200, r.text
    r = v.get("/api/admin/manage/questions?profile=1")
    assert r.status_code == 200, r.text
    # 4. 设置中心：读设置 + 改设置
    r = v.get("/api/settings")
    assert r.status_code == 200, r.text
    r = v.put("/api/settings", json={"llm_provider": r.json().get("llm_provider") or "deepseek"})
    assert r.status_code == 200, r.text


def test_delete_open_to_any_account():
    """删除不分权限（2026-12-05 18:19 Tristan 定）：普通用户单删、批量删都是 200，题没了。"""
    _clean()
    r = client.post("/api/questions/manual",
                    json={"profile": 1, "subject": "数学", "question_text": "删除口径题 2(x+3)=14",
                          "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    qid = r.json()["id"]
    r = client.post("/api/questions/manual",
                    json={"profile": 1, "subject": "数学", "question_text": "批量删除口径题 3(x+1)=9",
                          "correct_answer": "x=2"})
    assert r.status_code == 200, r.text
    qid2 = r.json()["id"]
    v = _viewer_client()
    assert v.delete(f"/api/questions/{qid}?profile=1").status_code == 200
    assert v.post("/api/questions/batch-delete", json={"profile": 1, "ids": [qid2]}).status_code == 200
    listed = {x["id"] for x in client.get("/api/questions?profile=1&subject=数学").json()}
    assert qid not in listed and qid2 not in listed
