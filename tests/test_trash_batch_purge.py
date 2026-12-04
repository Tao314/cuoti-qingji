"""批量彻底删除（2026-12-04 修清空回收站卡死）：POST /api/admin/trash/purge-batch。

根因：前端清空/批量彻底删除曾逐个串行调单删接口，117 道题 = 117 次请求 +
117 次事务，页面卡约半分钟。现一次请求、同一事务里全部硬删（含变式题、
子表），再删掉已无题引用的附件文件；操作时按钮灰掉、显示进度（前端静态断言
见 test_trash_ui.py）。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)


def _clean(profile):
    with appmod.conn() as c:
        qids = [r[0] for r in c.execute("SELECT id FROM questions WHERE profile_id=?", (profile,))]
        for qid in qids:
            c.execute("DELETE FROM question_knowledge_points WHERE question_id=?", (qid,))
            c.execute("DELETE FROM question_relations WHERE question_id=? OR related_question_id=?", (qid, qid))
            c.execute("DELETE FROM ai_tasks WHERE question_id=?", (qid,))
            c.execute("DELETE FROM review_hints WHERE question_id=?", (qid,))
            c.execute("DELETE FROM reviews WHERE question_id=?", (qid,))
            c.execute("DELETE FROM ai_qa WHERE question_id=?", (qid,))
            c.execute("DELETE FROM admin_reviews WHERE question_id=?", (qid,))
            c.execute("DELETE FROM attachments WHERE question_id=?", (qid,))
            c.execute("DELETE FROM question_edits WHERE question_id=?", (qid,))
        c.execute("DELETE FROM questions WHERE variant_of IN (SELECT id FROM questions WHERE profile_id=?)", (profile,))
        c.execute("DELETE FROM questions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM review_sessions WHERE profile_id=?", (profile,))


def _mk(profile=1, text="2(x+3)=14，x=?"):
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": "数学", "question_text": text,
                          "student_answer": "2x+3=14", "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    q = r.json()
    r = client.post(f"/api/questions/{q['id']}/confirm?profile={profile}", json={
        "question_text": text, "student_answer": "2x+3=14", "correct_answer": "x=4",
        "knowledge_points": ["去括号"], "solution_steps": ["2x+6=14", "2x=8", "x=4"]})
    assert r.status_code == 200, r.text
    return q


def _trash(profile, q):
    r = client.delete(f"/api/questions/{q['id']}?profile={profile}")
    assert r.status_code == 200, r.text


def _trash_ids(profile=1):
    return [q["id"] for q in client.get(f"/api/admin/trash?profile={profile}").json()]


def _viewer_client():
    r = client.post("/api/admin/users",
                    json={"username": "viewer_purge", "password": "viewer12345", "role": "user"})
    assert r.status_code in (200, 400), r.text
    v = TestClient(appmod.app)
    r = v.post("/api/auth/login", json={"username": "viewer_purge", "password": "viewer12345"})
    assert r.status_code == 200, r.text
    return v


def test_batch_purge_selected_only():
    """只删选中的：3 道进回收站，批量删 2 道，剩 1 道，库里被删的 2 道全无。"""
    _clean(1)
    qs = [_mk(1, f"题{i}") for i in range(3)]
    for q in qs:
        _trash(1, q)
    r = client.post("/api/admin/trash/purge-batch",
                    json={"profile": 1, "ids": [qs[0]["id"], qs[1]["id"]]})
    assert r.status_code == 200, r.text
    assert r.json()["purged"] == 2
    assert _trash_ids(1) == [qs[2]["id"]]
    with appmod.conn() as c:
        for q in qs[:2]:
            assert c.execute("SELECT COUNT(*) FROM questions WHERE id=?", (q["id"],)).fetchone()[0] == 0
            assert c.execute("SELECT COUNT(*) FROM ai_tasks WHERE question_id=?", (q["id"],)).fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM questions WHERE id=?", (qs[2]["id"],)).fetchone()[0] == 1


def test_batch_purge_all_clears_trash():
    """清空回收站 = 一次请求发全部 id：117 道一次删完，返回 purged=117。"""
    _clean(1)
    qs = [_mk(1, f"清{i}") for i in range(5)]
    for q in qs:
        _trash(1, q)
    r = client.post("/api/admin/trash/purge-batch",
                    json={"profile": 1, "ids": [q["id"] for q in qs]})
    assert r.status_code == 200, r.text
    assert r.json()["purged"] == 5
    assert client.get("/api/admin/trash?profile=1").json() == []


def test_batch_purge_117_in_one_request_is_fast():
    """117 道回收站题一次批量删完应远快于逐个串行（卡死现场约 30 秒）。"""
    _clean(1)
    qs = [_mk(1, f"快{i}") for i in range(117)]
    for q in qs:
        _trash(1, q)
    t0 = time.monotonic()
    r = client.post("/api/admin/trash/purge-batch",
                    json={"profile": 1, "ids": [q["id"] for q in qs]})
    dt = time.monotonic() - t0
    assert r.status_code == 200, r.text
    assert r.json()["purged"] == 117
    assert client.get("/api/admin/trash?profile=1").json() == []
    assert dt < 10, f"批量删 117 道用了 {dt:.1f}s，仍太慢"


def test_batch_purge_rejects_non_trash_and_wrong_profile():
    """不在回收站 / 不属于该孩子：整批拒绝，一道都不删。"""
    _clean(1)
    _clean(2)
    q1 = _mk(1, "在回收站")
    q2 = _mk(1, "不在回收站")
    _trash(1, q1)
    r = client.post("/api/admin/trash/purge-batch",
                    json={"profile": 1, "ids": [q1["id"], q2["id"]]})
    assert r.status_code == 400, r.text
    assert _trash_ids(1) == [q1["id"]]  # 一道都没删
    r = client.post("/api/admin/trash/purge-batch",
                    json={"profile": 2, "ids": [q1["id"]]})
    assert r.status_code == 400, r.text
    assert _trash_ids(1) == [q1["id"]]


def test_batch_purge_empty_and_too_many():
    _clean(1)
    assert client.post("/api/admin/trash/purge-batch",
                       json={"profile": 1, "ids": []}).status_code == 400
    assert client.post("/api/admin/trash/purge-batch",
                       json={"profile": 1, "ids": list(range(1, 202))}).status_code == 400


def test_batch_purge_non_admin_403():
    _clean(1)
    q = _mk(1, "管理员才能彻底删")
    _trash(1, q)
    v = _viewer_client()
    assert v.post("/api/admin/trash/purge-batch",
                  json={"profile": 1, "ids": [q["id"]]}).status_code == 403
    assert _trash_ids(1) == [q["id"]]


def test_batch_purge_deletes_variant_too():
    """变式题跟着父题一起硬删。"""
    _clean(1)
    q = _mk(1, "父题")
    with appmod.conn() as c:
        c.execute("INSERT INTO questions (profile_id, subject, question_text, variant_of, "
                  "recognition_status, collection_status) VALUES (1,'数学','变式',?,'draft','pending_collected')",
                  (q["id"],))
        vid = c.execute("SELECT id FROM questions WHERE variant_of=?", (q["id"],)).fetchone()[0]
    _trash(1, q)
    r = client.post("/api/admin/trash/purge-batch", json={"profile": 1, "ids": [q["id"]]})
    assert r.status_code == 200, r.text
    with appmod.conn() as c:
        assert c.execute("SELECT COUNT(*) FROM questions WHERE id=?", (vid,)).fetchone()[0] == 0


def test_batch_purge_cleans_unreferenced_files():
    """附件文件清理：独占的文件删掉，多题共用的文件留到最后一道删时再删。"""
    _clean(1)
    up = appmod.UPLOAD_DIR
    up.mkdir(parents=True, exist_ok=True)
    f1 = up / "test-purge-only.jpg"
    f2 = up / "test-purge-shared.jpg"
    f1.write_bytes(b"only")
    f2.write_bytes(b"shared")
    q1 = _mk(1, "独占图")
    q2 = _mk(1, "共用图甲")
    q3 = _mk(1, "共用图乙")
    with appmod.conn() as c:
        c.execute("UPDATE questions SET original_image='test-purge-only.jpg' WHERE id=?", (q1["id"],))
        c.execute("INSERT INTO attachments (question_id, file_path, file_type) VALUES (?,?,'original')",
                  (q1["id"], "test-purge-only.jpg"))
        for q in (q2, q3):
            c.execute("UPDATE questions SET original_image='test-purge-shared.jpg' WHERE id=?", (q["id"],))
    for q in (q1, q2, q3):
        _trash(1, q)
    r = client.post("/api/admin/trash/purge-batch", json={"profile": 1, "ids": [q1["id"], q2["id"]]})
    assert r.status_code == 200, r.text
    assert not f1.exists()          # 独占文件已删
    assert f2.exists()              # 还有 q3 引用，不删
    r = client.post("/api/admin/trash/purge-batch", json={"profile": 1, "ids": [q3["id"]]})
    assert r.status_code == 200, r.text
    assert not f2.exists()          # 最后一道删完，文件才删


def test_batch_purge_edited_question_no_fk_error():
    """编辑留痕不挡彻底删除：_hard_delete_question 曾漏删 question_edits，
    外键 ON 时删一道编辑过的题会报 IntegrityError，整批失败。"""
    _clean(1)
    q = _mk(1, "编辑过的题")
    r = client.put(f"/api/questions/{q['id']}?profile=1",
                   json={"student_answer": "改后的错解"})
    assert r.status_code == 200, r.text
    with appmod.conn() as c:
        assert c.execute("SELECT COUNT(*) FROM question_edits WHERE question_id=?",
                         (q["id"],)).fetchone()[0] >= 1
    _trash(1, q)
    r = client.post("/api/admin/trash/purge-batch", json={"profile": 1, "ids": [q["id"]]})
    assert r.status_code == 200, r.text
    assert r.json()["purged"] == 1
    with appmod.conn() as c:
        assert c.execute("SELECT COUNT(*) FROM questions WHERE id=?", (q["id"],)).fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM question_edits WHERE question_id=?",
                         (q["id"],)).fetchone()[0] == 0
