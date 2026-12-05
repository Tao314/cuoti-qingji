"""重练去锁（2026-12-04 Tristan 定：去掉“今日已结束就锁死”的限制）：
- 点过“结束”的场次再点开始直接重开，不锁死；
- /next、/answer、/hint 对已结束场次也不拒绝；
- “今日复习已结束”文案全站删掉；
- 到期题做完后可“再练一轮”（今天做过的题），这一轮只记记录、不推进阶段；
- 刚确认入库的题当天就能练（草稿放久了才确认也不例外）。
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
PROFILE = 1


def _clean():
    with appmod.conn() as c:
        qids = [r[0] for r in c.execute("SELECT id FROM questions WHERE profile_id=?", (PROFILE,))]
        for qid in qids:
            c.execute("DELETE FROM question_knowledge_points WHERE question_id=?", (qid,))
            c.execute("DELETE FROM question_relations WHERE question_id=? OR related_question_id=?", (qid, qid))
            c.execute("DELETE FROM ai_tasks WHERE question_id=?", (qid,))
            c.execute("DELETE FROM review_hints WHERE question_id=?", (qid,))
            c.execute("DELETE FROM reviews WHERE question_id=?", (qid,))
            c.execute("DELETE FROM ai_qa WHERE question_id=?", (qid,))
            c.execute("DELETE FROM admin_reviews WHERE question_id=?", (qid,))
            c.execute("DELETE FROM attachments WHERE question_id=?", (qid,))
        c.execute("DELETE FROM questions WHERE profile_id=?", (PROFILE,))
        c.execute("DELETE FROM review_sessions WHERE profile_id=?", (PROFILE,))


def _mk_confirmed(text="1+1=?"):
    _clean()
    r = client.post("/api/questions/manual", json={
        "profile": PROFILE, "subject": "数学", "question_text": text,
        "student_answer": "3", "correct_answer": "2", "is_wrong": True})
    assert r.status_code == 200, r.text
    qid = r.json()["id"]
    r = client.post(f"/api/questions/{qid}/confirm?profile={PROFILE}", json={
        "question_text": text, "student_answer": "3", "correct_answer": "2",
        "is_wrong": True})
    assert r.status_code == 200, r.text
    return qid


def _start():
    r = client.post("/api/review/start", json={"profile": PROFILE})
    assert r.status_code == 200, r.text
    return r.json()


def test_finished_session_restarts_not_locked():
    """点过结束再点开始：重开同一场次，/next 能继续要题，不报“已结束”。"""
    qid = _mk_confirmed()
    s = _start()
    r = client.post("/api/review/finish", json={"profile": PROFILE, "session_id": s["id"]})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "completed"
    # 再点开始：重开，不锁死
    s2 = _start()
    assert s2["status"] == "active"
    assert s2["id"] == s["id"]
    r = client.get(f"/api/review/next?profile={PROFILE}&session_id={s['id']}")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "active"
    assert r.json()["question"]["id"] == qid


def test_next_answer_hint_reopen_completed_session():
    """已结束场次直接调 /next、/answer、/hint：重开，不报 400“本场已结束”。"""
    qid = _mk_confirmed("2+2=?")
    s = _start()
    client.post("/api/review/finish", json={"profile": PROFILE, "session_id": s["id"]})
    r = client.get(f"/api/review/next?profile={PROFILE}&session_id={s['id']}")
    assert r.status_code == 200, r.text
    assert r.json()["question"]["id"] == qid
    r = client.post("/api/review/hint", json={
        "question_id": qid, "profile": PROFILE, "session_id": s["id"]})
    assert r.status_code == 200, r.text
    r = client.post("/api/review/answer", json={
        "question_id": qid, "profile": PROFILE, "session_id": s["id"],
        "result": "correct", "idempotency_key": "no-lock-1"})
    assert r.status_code == 200, r.text


def test_practice_round_after_done_does_not_advance_stage():
    """到期题做完后“再练一轮”：拿今天做过的题再练，作答只记记录、不进档、
    不改下次复习时间；轮次不同可再开一轮。"""
    qid = _mk_confirmed("3+3=?")
    s = _start()
    r = client.post("/api/review/answer", json={
        "question_id": qid, "profile": PROFILE, "session_id": s["id"],
        "result": "correct", "idempotency_key": "no-lock-2"})
    assert r.status_code == 200, r.text
    assert r.json()["review"]["stage_after"] == 1
    # 正常轮次已做完
    r = client.get(f"/api/review/next?profile={PROFILE}&session_id={s['id']}")
    assert r.json()["status"] == "done"
    # 再练一轮：第 1 轮能要到这道题
    r = client.get(f"/api/review/next?profile={PROFILE}&session_id={s['id']}&practice=1&practice_round=1")
    assert r.status_code == 200, r.text
    assert r.json()["question"]["id"] == qid
    r = client.post("/api/review/answer", json={
        "question_id": qid, "profile": PROFILE, "session_id": s["id"],
        "result": "correct", "idempotency_key": "practice-1-x", "practice": True})
    assert r.status_code == 200, r.text
    assert r.json()["review"]["stage_after"] == 1  # 没进档
    assert r.json()["review"]["stage_before"] == 1
    # 第 1 轮练完再要：done；第 2 轮又能要到
    r = client.get(f"/api/review/next?profile={PROFILE}&session_id={s['id']}&practice=1&practice_round=1")
    assert r.json()["status"] == "done"
    r = client.get(f"/api/review/next?profile={PROFILE}&session_id={s['id']}&practice=1&practice_round=2")
    assert r.json()["question"]["id"] == qid


def test_newly_confirmed_old_draft_is_due_today():
    """刚确认入库的题当天就能练：草稿是 5 天前上传的，今天才确认，
    也要进今日复习（以前按 created_at 两天内算，进不来）。"""
    qid = _mk_confirmed("4+4=?")
    with appmod.conn() as c:
        c.execute("UPDATE questions SET created_at='2026-11-29 10:00:00' WHERE id=?", (qid,))
    r = client.get(f"/api/review/overview?profile={PROFILE}")
    assert r.status_code == 200, r.text
    assert r.json()["total_due"] >= 1
    s = _start()
    r = client.get(f"/api/review/next?profile={PROFILE}&session_id={s['id']}")
    assert r.json()["question"]["id"] == qid


def test_no_finished_copy_anywhere():
    """“今日复习已结束”“本场已结束”文案全站删掉（注释里提一句的不算，
    但正文/报错/前端文案里不许出现）。"""
    html = open("static/index.html", encoding="utf-8").read()
    assert "今日复习已结束" not in html
    assert "本场已结束" not in html
    src = open("app.py", encoding="utf-8").read()
    assert '"本场已结束' not in src
    assert '"今日复习已结束' not in src
    # 前端入口永远能点开始：loadReview 里已结束场次走 ready 分支，不走死路
    assert "上次已结束，点“随机做”或选科目点“按录入先后顺序做”继续复习" in html
    assert "再练一轮" in html
