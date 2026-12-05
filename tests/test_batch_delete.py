"""题库批量删除（2026-12-03 Tristan 定）：题库里的题哪怕不是正式的，
都能勾选批量删除。正式、草稿、待审核、识别失败都可勾；删除前确认一次
（写清删几道、含哪些状态）；走单删同一逻辑：直接删、删后无法恢复，仅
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


def test_batch_delete_mixed_statuses_hard_deletes():
    """正式 + 草稿 + 识别失败混着勾，一次删完，全部彻底删除，不进回收站。"""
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
    # 列表里不再出现，库里整行也没了，回收站接口不存在
    listed = {q["id"] for q in client.get("/api/questions?profile=1&subject=数学").json()}
    assert formal["id"] not in listed and draft["id"] not in listed
    with appmod.conn() as c:
        assert c.execute("SELECT COUNT(*) FROM questions WHERE id IN (?,?)", (formal["id"], draft["id"])).fetchone()[0] == 0
    assert client.get("/api/admin/trash?profile=1").status_code == 404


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


def test_batch_delete_empty_rejected_and_viewer_allowed():
    _clean()
    q = _mk("题 2(x+3)=14")
    assert client.post("/api/questions/batch-delete",
                       json={"profile": 1, "ids": []}).status_code == 400
    v = _viewer()
    r = v.post("/api/questions/batch-delete",
               json={"profile": 1, "ids": [q["id"]]})
    assert r.status_code == 200, r.text
    listed = {x["id"] for x in client.get("/api/questions?profile=1&subject=数学").json()}
    assert q["id"] not in listed


def test_batch_delete_drafts_changes_stats():
    """草稿也是入库题：删草稿统计 total 减 1；删正式题再减 1。"""
    _clean()
    formal = _mk("正式题 2(x+3)=14", confirm=True)
    draft = _mk("草稿题 3(x+1)=9")
    before = client.get("/api/stats?profile=1").json()
    assert before["total"] == 2
    r = client.post("/api/questions/batch-delete",
                    json={"profile": 1, "ids": [draft["id"]]})
    assert r.status_code == 200, r.text
    after = client.get("/api/stats?profile=1").json()
    assert after["total"] == before["total"] - 1
    r = client.post("/api/questions/batch-delete",
                    json={"profile": 1, "ids": [formal["id"]]})
    assert r.status_code == 200, r.text
    after = client.get("/api/stats?profile=1").json()
    assert after["total"] == before["total"] - 2


def test_batch_delete_ui_in_subject_list_only():
    """批量删除入口在管理页（2026-12-05 Tristan 定：学科页不列已入库卡，
    旧学科页全选/批量删除工具栏已撤）：管理页每题有勾选框、全选、
    批量删除按钮，删除前确认写清数量；首页待复习列表不加批量勾选；
    学科页本批视图的卡只有单张删除（直接删）。"""
    src = open(HTML, encoding="utf-8").read()
    assert 'id="mg-batch-all"' in src and 'id="mg-batch-del-btn"' in src
    assert 'id="mg-batch-count"' in src
    assert "mgToggleAll(" in src and "mgBatchDelete(" in src
    # 2026-12-05 19:34：识别区卡上只留“录入这道题”一个框，旧“选这道题”框已撤
    # （只记一个没人消费的集合）；“选这道题”文案只剩管理页批量删那一套。
    assert "batch-cb" not in src and "选这道题" in src
    assert "api('/api/questions/batch-delete'" in src
    assert "删后无法恢复" in src
    # 学科页旧工具栏不在了
    assert 'id="batch-all"' not in src and 'id="batch-del-btn"' not in src
    assert "toggleBatchAll" in src and "batchDelete()" not in src  # 录入页全选框（2026-12-05 最终定）
    # 勾选框只在题库渲染时出现：qCard 第三参数 batch；首页不再列题卡
    assert "qCard(q,false,true)" in src
    assert "qCard(q,true)" not in src  # 首页就是错题录入页，不再列待复习题卡
    assert "qStatusLabel(" in src  # 确认框按状态拆分（正式/草稿/待审核/识别失败/待人工切题）


def test_frontend_smoke_passes():
    r = subprocess.run(["node", "tests/frontend_smoke.js", "static/index.html"],
                       cwd=os.path.dirname(os.path.dirname(__file__)),
                       capture_output=True, text=True)
    assert "FRONTEND_SMOKE_PASS" in r.stdout, r.stdout + r.stderr
