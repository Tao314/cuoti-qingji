"""题库批量删除（2026-12-03 Tristan 定）：题库里的题哪怕不是正式的，
都能勾选批量删除。正式、草稿、待审核、识别失败都可勾；删除前确认一次
（写清删几道、含哪些状态）；走单删同一逻辑：软删进回收站可恢复，仅
管理员能删；任一道对不上就整批拒绝、不删半截。统计口径本次不动。
"""
import os
import subprocess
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


def _clean(profile=1):
    with appmod.conn() as c:
        qids = [r[0] for r in c.execute("SELECT id FROM questions WHERE profile_id=?", (profile,))]
        for qid in qids:
            for tbl in ("question_knowledge_points", "ai_tasks", "review_hints", "reviews",
                        "ai_qa", "admin_reviews", "attachments"):
                c.execute(f"DELETE FROM {tbl} WHERE question_id=?", (qid,))
            c.execute("DELETE FROM question_relations WHERE question_id=? OR related_question_id=?", (qid, qid))
        c.execute("DELETE FROM questions WHERE variant_of IN (SELECT id FROM questions WHERE profile_id=?)", (profile,))
        c.execute("DELETE FROM questions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM review_sessions WHERE profile_id=?", (profile,))


def _mk(text, profile=1, confirm=False):
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": "数学",
                          "question_text": text, "student_answer": "2x+3=14",
                          "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    q = r.json()
    if confirm:
        r = client.post(f"/api/questions/{q['id']}/confirm?profile={profile}", json={
            "question_text": text, "student_answer": "2x+3=14",
            "correct_answer": "x=4", "observed_error": "去括号漏乘 3",
            "error_reason": "", "knowledge_points": ["去括号"],
            "solution_steps": ["2x+6=14", "2x=8", "x=4"]})
        assert r.status_code == 200, r.text
        q = r.json()
        r = client.post(f"/api/admin/review/{q['id']}/muse",
                        json={"profile": profile, "action": "approve"})
        assert r.status_code == 200, r.text
        q = r.json()
    return q


def _viewer():
    v = TestClient(appmod.app)
    r = client.post("/api/admin/users",
                    json={"username": "batchviewer", "password": "viewer12345", "role": "user"})
    if r.status_code == 200:
        r = v.post("/api/auth/login",
                   json={"username": "batchviewer", "password": "viewer12345"})
        assert r.status_code == 200, r.text
        return v
    r = v.post("/api/auth/login",
               json={"username": "batchviewer", "password": "viewer12345"})
    assert r.status_code == 200, r.text
    return v


def test_batch_delete_mixed_statuses_goes_to_trash():
    """正式 + 草稿 + 识别失败混着勾，一次删完，都进回收站，可恢复。"""
    _clean()
    formal = _mk("正式题 2(x+3)=14", confirm=True)
    draft = _mk("草稿题 3(x+1)=9")
    with appmod.conn() as c:
        c.execute("UPDATE questions SET recognition_status='failed' WHERE id=?", (draft["id"],))
    assert formal["collection_status"] == "collected"
    r = client.post("/api/questions/batch-delete",
                    json={"profile": 1, "ids": [formal["id"], draft["id"]]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["deleted"] == 2 and set(body["ids"]) == {formal["id"], draft["id"]}
    assert body["by_status"].get("正式") == 1 and body["by_status"].get("识别失败") == 1
    # 列表里不再出现，回收站里都在，原状态留存在 prev_review_status
    listed = {q["id"] for q in client.get("/api/questions?profile=1&subject=数学").json()}
    assert formal["id"] not in listed and draft["id"] not in listed
    trash = {q["id"]: q for q in client.get("/api/admin/trash?profile=1").json()}
    assert trash[formal["id"]]["review_status"] == "trash"
    assert trash[draft["id"]]["review_status"] == "trash"
    # 恢复：正式题回到已收录状态
    r = client.post(f"/api/admin/trash/{formal['id']}/restore")
    assert r.status_code == 200, r.text
    assert r.json()["deleted_at"] is None
    assert r.json()["collection_status"] == "collected"


def test_batch_delete_missing_id_rejects_whole_batch():
    """任一道不存在/已删，整批拒绝，一道都不删。"""
    _clean()
    q1 = _mk("题 A 2(x+3)=14")
    q2 = _mk("题 B 3(x+1)=9")
    r = client.post("/api/questions/batch-delete",
                    json={"profile": 1, "ids": [q1["id"], 999999]})
    assert r.status_code == 400, r.text
    listed = {q["id"] for q in client.get("/api/questions?profile=1&subject=数学").json()}
    assert q1["id"] in listed and q2["id"] in listed
    # 已删过的题再勾进来也整批拒绝
    client.delete(f"/api/questions/{q2['id']}?profile=1")
    r = client.post("/api/questions/batch-delete",
                    json={"profile": 1, "ids": [q1["id"], q2["id"]]})
    assert r.status_code == 400, r.text
    listed = {q["id"] for q in client.get("/api/questions?profile=1&subject=数学").json()}
    assert q1["id"] in listed


def test_batch_delete_empty_and_non_admin_rejected():
    _clean()
    q = _mk("题 2(x+3)=14")
    assert client.post("/api/questions/batch-delete",
                       json={"profile": 1, "ids": []}).status_code == 400
    v = _viewer()
    r = v.post("/api/questions/batch-delete",
               json={"profile": 1, "ids": [q["id"]]})
    assert r.status_code == 403, r.text
    listed = {x["id"] for x in client.get("/api/questions?profile=1&subject=数学").json()}
    assert q["id"] in listed


def test_batch_delete_drafts_does_not_change_stats():
    """只删草稿不影响统计（统计本来就只数正式题）；删正式题才减数。"""
    _clean()
    formal = _mk("正式题 2(x+3)=14", confirm=True)
    draft = _mk("草稿题 3(x+1)=9")
    before = client.get("/api/stats?profile=1").json()
    r = client.post("/api/questions/batch-delete",
                    json={"profile": 1, "ids": [draft["id"]]})
    assert r.status_code == 200, r.text
    after = client.get("/api/stats?profile=1").json()
    assert after["total"] == before["total"]
    r = client.post("/api/questions/batch-delete",
                    json={"profile": 1, "ids": [formal["id"]]})
    assert r.status_code == 200, r.text
    after = client.get("/api/stats?profile=1").json()
    assert after["total"] == before["total"] - 1


def test_batch_delete_ui_in_subject_list_only():
    """题库（学科页）每题有勾选框、全选、批量删除按钮，删除前确认写清
    数量和状态构成；首页待复习列表不加批量勾选。"""
    src = open(HTML, encoding="utf-8").read()
    assert 'id="batch-all"' in src and 'id="batch-del-btn"' in src
    assert 'id="batch-count"' in src
    assert "toggleBatchAll(" in src and "toggleBatch(" in src and "batchDelete()" in src
    assert "batch-cb" in src and "选这道题" in src
    assert "api('/api/questions/batch-delete'" in src
    assert "确定批量删除" in src and "删除后进回收站，可恢复" in src
    # 勾选框只在题库渲染时出现：qCard 第三参数 batch，首页调用不传
    assert "qCard(q,false,true)" in src
    assert "qCard(q,true)" in src  # 首页待复习：无批量勾选
    assert "qStatusLabel(" in src  # 确认框按状态拆分（正式/草稿/待审核/识别失败/待人工切题）


def test_frontend_smoke_passes():
    r = subprocess.run(["node", "tests/frontend_smoke.js", "static/index.html"],
                       cwd=os.path.dirname(os.path.dirname(__file__)),
                       capture_output=True, text=True)
    assert "FRONTEND_SMOKE_PASS" in r.stdout, r.stdout + r.stderr
