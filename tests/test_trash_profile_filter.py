"""回收站按孩子筛选（2026-12-04 Tristan 定）：回收站页顶部加孩子筛选
（全部/灿灿/彤彤，默认当前孩子），切换刷新列表；批量删除、清空只针对当前
筛选出的孩子（选“全部”就针对全部孩子的列表，选某孩子就只删该孩子的），
以后端筛选为准；这只是内容筛选，设置项本身全局、不按孩子分（错因分类/
知识点库/LLM/提示词不动）；功能、权限（admin-only）不动。

后端：GET /api/admin/trash 本就支持 profile 为空=全部；purge-batch 新支持
profile 为空=全部孩子（指定孩子时仍只认该孩子的题）。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)

HTML = os.path.join(os.path.dirname(os.path.dirname(__file__)),
                    "static", "index.html")
SRC = open(HTML, encoding="utf-8").read()


def _clean(profile):
    with appmod.conn() as c:
        qids = [r[0] for r in c.execute("SELECT id FROM questions WHERE profile_id=?", (profile,))]
        for qid in qids:
            for t in ("question_knowledge_points", "question_relations", "ai_tasks",
                      "review_hints", "reviews", "ai_qa", "admin_reviews",
                      "attachments", "question_edits"):
                c.execute(f"DELETE FROM {t} WHERE question_id=?", (qid,))
        c.execute("DELETE FROM questions WHERE variant_of IN (SELECT id FROM questions WHERE profile_id=?)", (profile,))
        c.execute("DELETE FROM questions WHERE profile_id=?", (profile,))


def _mk(profile, text):
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": "数学", "question_text": text,
                          "student_answer": "错解", "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    q = r.json()
    r = client.post(f"/api/questions/{q['id']}/confirm?profile={profile}", json={
        "question_text": text, "student_answer": "错解", "correct_answer": "正解",
        "knowledge_points": ["去括号"], "solution_steps": ["步骤"]})
    assert r.status_code == 200, r.text
    return q


def _trash(profile, q):
    r = client.delete(f"/api/questions/{q['id']}?profile={profile}")
    assert r.status_code == 200, r.text


def _viewer_client():
    r = client.post("/api/admin/users",
                    json={"username": "viewer_trash_filter", "password": "viewer12345", "role": "user"})
    assert r.status_code in (200, 400), r.text
    v = TestClient(appmod.app)
    r = v.post("/api/auth/login", json={"username": "viewer_trash_filter", "password": "viewer12345"})
    assert r.status_code == 200, r.text
    return v


def _setup_two_kids():
    _clean(1)
    _clean(2)
    q1 = _mk(1, "初三孩子的题")
    q2 = _mk(2, "四年级孩子的题")
    _trash(1, q1)
    _trash(2, q2)
    return q1, q2


def test_list_trash_all_profiles_when_no_profile():
    """不带 profile = 全部孩子：两个孩子的回收站题都列出来。"""
    q1, q2 = _setup_two_kids()
    ids = {q["id"] for q in client.get("/api/admin/trash").json()}
    assert {q1["id"], q2["id"]} <= ids
    assert {q["id"] for q in client.get("/api/admin/trash?profile=1").json()} == {q1["id"]}
    assert {q["id"] for q in client.get("/api/admin/trash?profile=2").json()} == {q2["id"]}


def test_purge_batch_profile_null_deletes_across_profiles():
    """profile 为空 = 全部孩子：一次请求能删两个孩子的回收站题。"""
    q1, q2 = _setup_two_kids()
    r = client.post("/api/admin/trash/purge-batch",
                    json={"profile": None, "ids": [q1["id"], q2["id"]]})
    assert r.status_code == 200, r.text
    assert r.json()["purged"] == 2
    assert client.get("/api/admin/trash").json() == []


def test_purge_batch_profile_set_still_scoped_to_that_kid():
    """指定孩子时仍只认该孩子：混进另一个孩子的题整批拒绝、一道都不删。"""
    q1, q2 = _setup_two_kids()
    r = client.post("/api/admin/trash/purge-batch",
                    json={"profile": 1, "ids": [q1["id"], q2["id"]]})
    assert r.status_code == 400, r.text
    assert {q["id"] for q in client.get("/api/admin/trash").json()} == {q1["id"], q2["id"]}
    r = client.post("/api/admin/trash/purge-batch",
                    json={"profile": 1, "ids": [q1["id"]]})
    assert r.status_code == 200, r.text
    assert {q["id"] for q in client.get("/api/admin/trash").json()} == {q2["id"]}


def test_purge_batch_profile_null_still_admin_only():
    q1, q2 = _setup_two_kids()
    v = _viewer_client()
    assert v.post("/api/admin/trash/purge-batch",
                  json={"profile": None, "ids": [q1["id"], q2["id"]]}).status_code == 403
    assert {q["id"] for q in client.get("/api/admin/trash").json()} == {q1["id"], q2["id"]}


def test_trash_profile_filter_ui():
    # 回收站页顶部有孩子筛选：全部 + 按档案动态出的孩子名（初三=彤彤、四年级=灿灿）
    assert 'id="trash-profile-filter"' in SRC
    assert "setTrashProfileFilter(" in SRC and "renderTrashFilter()" in SRC
    assert 'value="all">全部</option>' in SRC
    assert "trashProfileName(" in SRC and "'彤彤'" in SRC and "'灿灿'" in SRC
    # 切换筛选刷新列表；默认当前孩子，切顶栏档案后回到新当前孩子
    assert "trashProfileFilter=pid" in SRC
    assert "trashScopeLabel()" in SRC
    # 按钮文案写明当前范围：批量删带范围、清空带范围，计数带范围
    assert "批量彻底删除（${n} 道 · ${scope}）" in SRC
    assert "清空回收站（${scope}）" in SRC
    assert "共 ${qs.length} 道已删除的题（${trashScopeLabel()}）" in SRC
    # 批量/清空走同一分批 helper：profile 为空=全部，单次上限 200 道
    assert "profile=trashProfileFilter==='all'?null:trashProfileFilter" in SRC
    assert "i+=200" in SRC
    # 只是内容筛选：筛选代码只出现在回收站段，不碰设置项（设置函数里无此筛选）
    assert SRC.index("trashProfileFilter") > SRC.index('id="sec-trash"')
