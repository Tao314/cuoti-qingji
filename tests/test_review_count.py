"""重做本次题数选择（2026-12-05 Tristan 定）：开始前可选本次做几道
（5/10/20/全部，默认全部），做到数就停，做完显示已完成 X 道、
还剩 Y 道；只限本次的数量，不是每日上限——做完再开始还能继续做。"""
import asyncio
import os
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
import llm as llm_mod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)
ROOT = os.path.dirname(os.path.dirname(__file__))
HTML = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()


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
        c.execute("DELETE FROM questions WHERE variant_of IN (SELECT id FROM questions WHERE profile_id=?)", (profile,))
        c.execute("DELETE FROM questions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM review_sessions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM student_knowledge_stats WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM student_knowledge_summaries WHERE profile_id=?", (profile,))


async def _good_analyze(*a, **k):
    return {"correct_answer": "x=4", "error_reason": "去括号漏乘",
            "knowledge_points": ["去括号"], "solution_steps": ["2x+6=14", "2x=8", "x=4"]}


def _drive_worker():
    while asyncio.run(appmod._process_ai_tasks_once()):
        pass


def _wait_for(qid, pred, timeout=5, profile=1):
    import time as _time
    deadline = _time.monotonic() + timeout
    got = client.get(f"/api/questions/{qid}?profile={profile}").json()
    while not pred(got) and _time.monotonic() < deadline:
        _time.sleep(0.1)
        got = client.get(f"/api/questions/{qid}?profile={profile}").json()
    return got


def _mk(profile=1, text="2(x+3)=14，x=?", subject="数学"):
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": subject, "question_text": text,
                          "student_answer": "2x+3=14", "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    q = r.json()
    r = client.post(f"/api/questions/{q['id']}/confirm?profile={profile}", json={
        "question_text": text, "student_answer": "2x+3=14", "correct_answer": "x=4",
        "knowledge_points": ["去括号"], "solution_steps": ["2x+6=14", "2x=8", "x=4"]})
    assert r.status_code == 200, r.text
    r = client.post(f"/api/admin/review/{q['id']}/muse",
                    json={"profile": profile, "action": "approve"})
    assert r.status_code == 200, r.text
    _drive_worker()
    got = _wait_for(q["id"], lambda g: g["analysis_status"] == "success", profile=profile)
    assert got["analysis_status"] == "success", got
    return got


def _start(profile=1, target_count=None):
    body = {"profile": profile}
    if target_count is not None:
        body["target_count"] = target_count
    r = client.post("/api/review/start", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _next(profile=1, session_id=None):
    params = {"profile": profile}
    if session_id is not None:
        params["session_id"] = session_id
    return client.get("/api/review/next", params=params).json()


def _answer(qid, profile, session_id, result, key):
    return client.post("/api/review/answer", json={
        "question_id": qid, "profile": profile, "session_id": session_id,
        "result": result, "duration_seconds": 5, "idempotency_key": key})


def _mk_n(n, monkeypatch, profile=1):
    monkeypatch.setattr(llm_mod, "analyze_question", _good_analyze)
    return [_mk(profile=profile, text=f"计数题{i}：{i}(x+1)={i * 2}，x=?") for i in range(n)]


def test_start_stores_target_and_default_is_all(monkeypatch):
    _clean(1)
    s = _start(profile=1, target_count=5)
    assert s["target_count"] == 5
    _clean(1)
    s = _start(profile=1)
    assert s.get("target_count") is None


def test_invalid_target_rejected():
    _clean(1)
    assert client.post("/api/review/start", json={"profile": 1, "target_count": 0}).status_code == 400
    assert client.post("/api/review/start", json={"profile": 1, "target_count": -3}).status_code == 400


def test_target_reached_stops_with_counts(monkeypatch):
    """7 道到期题、选 5 道：做对 5 道后 next 返回 done，target_reached，
    已完成 5 道、还剩 2 道；再要题还是 done，不多出题。"""
    _clean(1)
    _mk_n(7, monkeypatch)
    sess = _start(profile=1, target_count=5)
    for i in range(5):
        nxt = _next(profile=1, session_id=sess["id"])
        assert nxt["status"] == "active", nxt
        assert _answer(nxt["question"]["id"], 1, sess["id"], "correct", f"cnt-ok-{i}").status_code == 200
    d = _next(profile=1, session_id=sess["id"])
    assert d["status"] == "done" and d["question"] is None
    assert d["target_reached"] is True and d["target_count"] == 5
    assert d["completed_count"] == 5 and d["remaining_count"] == 2
    assert _next(profile=1, session_id=sess["id"])["status"] == "done"


def test_wrong_once_does_not_count(monkeypatch):
    """答错 1 次的题还会重出，不算已完成：3 道选 2 道，q1 答错 1 次后
    下一道还是 q1；答对 q1、q2 后才到数，剩 1 道。"""
    _clean(1)
    _mk_n(3, monkeypatch)
    sess = _start(profile=1, target_count=2)
    nxt = _next(profile=1, session_id=sess["id"])
    q1 = nxt["question"]["id"]
    assert _answer(q1, 1, sess["id"], "wrong", "cnt-w1").status_code == 200
    assert _next(profile=1, session_id=sess["id"])["question"]["id"] == q1
    assert _answer(q1, 1, sess["id"], "correct", "cnt-w1-ok").status_code == 200
    nxt = _next(profile=1, session_id=sess["id"])
    assert _answer(nxt["question"]["id"], 1, sess["id"], "correct", "cnt-ok2").status_code == 200
    d = _next(profile=1, session_id=sess["id"])
    assert d["status"] == "done" and d["target_reached"] is True
    assert d["completed_count"] == 2 and d["remaining_count"] == 1


def test_start_again_continues_not_a_daily_cap(monkeypatch):
    """只限本次、不是每日上限：做到 5 道停后，再开始选全部，
    剩下的 2 道能继续做，做完才 done（target_reached False）。"""
    _clean(1)
    _mk_n(7, monkeypatch)
    sess = _start(profile=1, target_count=5)
    for i in range(5):
        nxt = _next(profile=1, session_id=sess["id"])
        assert _answer(nxt["question"]["id"], 1, sess["id"], "correct", f"cap-ok-{i}").status_code == 200
    assert _next(profile=1, session_id=sess["id"])["target_reached"] is True
    sess2 = _start(profile=1)  # 不选 = 全部，同一场次换目标继续做
    assert sess2["id"] == sess["id"] and sess2.get("target_count") is None
    for i in range(2):
        nxt = _next(profile=1, session_id=sess["id"])
        assert nxt["status"] == "active", nxt
        assert _answer(nxt["question"]["id"], 1, sess["id"], "correct", f"cap-ok2-{i}").status_code == 200
    d = _next(profile=1, session_id=sess["id"])
    assert d["status"] == "done" and d["target_reached"] is False
    assert d["completed_count"] == 7 and d["remaining_count"] == 0


def test_default_all_does_all(monkeypatch):
    _clean(1)
    _mk_n(2, monkeypatch)
    sess = _start(profile=1)
    for i in range(2):
        nxt = _next(profile=1, session_id=sess["id"])
        assert _answer(nxt["question"]["id"], 1, sess["id"], "correct", f"all-ok-{i}").status_code == 200
    d = _next(profile=1, session_id=sess["id"])
    assert d["status"] == "done" and d["target_reached"] is False
    assert d["completed_count"] == 2 and d["remaining_count"] == 0


def test_frontend_count_picker_and_done_counts():
    """前端：重做开始前有“本次做几道”选择（5/10/20/全部，默认全部）；
    开始时把 target_count 发给后端；做完按后端回的数显示已完成/还剩。"""
    assert 'id="review-count"' in HTML
    for opt in ('value="5"', 'value="10"', 'value="20"', '>全部</option>'):
        assert opt in HTML, opt
    assert "target_count:cnt" in HTML or "target_count" in HTML
    assert "本次做完了：已完成" in HTML and "还剩" in HTML
    assert "renderReviewDone" in HTML and "target_reached" in HTML
