"""录入卡补齐（2026-12-06）：备注字段 user_note + 手填解析/题目知识点入库。

- user_note：questions 新列（启动迁移补），录入卡展示态填、确认/批量确认
  时跟卡一起入库，入库后 PUT / 管理详情可改；重做页不显示（前端检查覆盖）。
- 题目解析/题目知识点：编辑抽屉与录入卡编辑态可手填，确认时入库；空值不
  覆盖 AI 已给的值（和 error_reason 同一口径）。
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
ROOT = os.path.dirname(os.path.dirname(__file__))


def _clean(profile):
    with appmod.conn() as c:
        qids = [r[0] for r in c.execute("SELECT id FROM questions WHERE profile_id=?", (profile,))]
        for qid in qids:
            c.execute("DELETE FROM question_knowledge_points WHERE question_id=?", (qid,))
            c.execute("DELETE FROM question_relations WHERE question_id=? OR related_question_id=?", (qid, qid))
            c.execute("DELETE FROM ai_tasks WHERE question_id=?", (qid,))
            c.execute("DELETE FROM reviews WHERE question_id=?", (qid,))
            c.execute("DELETE FROM ai_qa WHERE question_id=?", (qid,))
            c.execute("DELETE FROM admin_reviews WHERE question_id=?", (qid,))
            c.execute("DELETE FROM attachments WHERE question_id=?", (qid,))
            c.execute("DELETE FROM question_edits WHERE question_id=?", (qid,))
        c.execute("DELETE FROM questions WHERE variant_of IN (SELECT id FROM questions WHERE profile_id=?)", (profile,))
        c.execute("DELETE FROM questions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM review_sessions WHERE profile_id=?", (profile,))


def _mk_draft(profile=1):
    _clean(profile)
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": "科学",
                          "question_text": "下列工具中属于省力杠杆的是（ ）",
                          "student_answer": "A", "correct_answer": "B"})
    assert r.status_code == 200, r.text
    return r.json()


def _get(qid, profile=1):
    r = client.get(f"/api/questions/{qid}?profile={profile}")
    assert r.status_code == 200, r.text
    return r.json()


def test_migration_adds_user_note_column():
    with appmod.conn() as c:
        cols = {row[1] for row in c.execute("PRAGMA table_info(questions)")}
    assert "user_note" in cols


def test_confirm_saves_note_explanation_topic():
    q = _mk_draft()
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=1", json={
        "question_text": q["question_text"], "student_answer": "A",
        "correct_answer": "B",
        "explanation": "羊角锤动力臂长所以省力",
        "topic_knowledge_points": ["杠杆原理"],
        "user_note": "提醒：动力臂大于阻力臂才省力"})
    assert r.status_code == 200, r.text
    got = _get(q["id"])
    assert got["explanation"] == "羊角锤动力臂长所以省力"
    assert got["topic_knowledge_points"] == ["杠杆原理"]
    assert got["user_note"] == "提醒：动力臂大于阻力臂才省力"


def test_confirm_empty_keeps_existing_explanation():
    q = _mk_draft()
    r = client.put(f"/api/questions/{q['id']}?profile=1", json={
        "explanation": "AI 给的解析", "topic_knowledge_points": ["杠杆原理"]})
    assert r.status_code == 200, r.text
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=1", json={
        "question_text": q["question_text"], "student_answer": "A",
        "correct_answer": "B", "explanation": "", "topic_knowledge_points": []})
    assert r.status_code == 200, r.text
    got = _get(q["id"])
    assert got["explanation"] == "AI 给的解析"
    assert got["topic_knowledge_points"] == ["杠杆原理"]


def test_put_updates_and_clears_note():
    q = _mk_draft()
    client.post(f"/api/questions/{q['id']}/confirm?profile=1", json={
        "question_text": q["question_text"], "student_answer": "A",
        "correct_answer": "B", "user_note": "先记一句"})
    assert _get(q["id"])["user_note"] == "先记一句"
    r = client.put(f"/api/questions/{q['id']}?profile=1",
                   json={"user_note": "管理详情里改过了"})
    assert r.status_code == 200, r.text
    assert _get(q["id"])["user_note"] == "管理详情里改过了"
    r = client.put(f"/api/questions/{q['id']}?profile=1", json={"user_note": ""})
    assert r.status_code == 200, r.text
    assert _get(q["id"])["user_note"] == ""


def test_batch_confirm_saves_note():
    q1 = _mk_draft()
    r = client.post("/api/questions/manual",
                    json={"profile": 1, "subject": "科学",
                          "question_text": "第二道杠杆题",
                          "student_answer": "C", "correct_answer": "B"})
    assert r.status_code == 200, r.text
    q2 = r.json()
    r = client.post("/api/questions/batch-confirm", json={
        "profile": 1,
        "items": [
            {"id": q1["id"], "question_text": q1["question_text"],
             "student_answer": "A", "correct_answer": "B", "user_note": "第一道备注"},
            {"id": q2["id"], "question_text": "第二道杠杆题",
             "student_answer": "C", "correct_answer": "B", "user_note": "第二道备注"},
        ]})
    assert r.status_code == 200, r.text
    assert r.json()["confirmed"] == [q1["id"], q2["id"]]
    assert _get(q1["id"])["user_note"] == "第一道备注"
    assert _get(q2["id"])["user_note"] == "第二道备注"


def test_manage_detail_returns_note():
    q = _mk_draft()
    client.post(f"/api/questions/{q['id']}/confirm?profile=1", json={
        "question_text": q["question_text"], "student_answer": "A",
        "correct_answer": "B", "user_note": "详情里能看到"})
    r = client.get(f"/api/admin/manage/questions/{q['id']}?profile=1")
    assert r.status_code == 200, r.text
    assert r.json()["user_note"] == "详情里能看到"


def test_frontend_draft_fields_check():
    r = subprocess.run(["node", "tests/frontend_draft_fields_check.js",
                        "static/index.html"],
                       cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
