"""每日复习场次专项：开始/恢复/结束/超时/优先级/混排/提示/历史。"""
import asyncio
import os
import sys
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
import llm as llm_mod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)


def _clean(profile):
    """清掉本孩子的题目/复习/场次/任务/知识点数据（顺序无关的隔离）。
    变式题先删（自引用外键），再删本题；问答/审校/附件子表一起清。"""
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
    # 两道审核：家长确认后补 Muse 审核，否则进不了复习
    r = client.post(f"/api/admin/review/{q['id']}/muse",
                    json={"profile": profile, "action": "approve"})
    assert r.status_code == 200, r.text
    _drive_worker()
    got = _wait_for(q["id"], lambda g: g["analysis_status"] == "success", profile=profile)
    assert got["analysis_status"] == "success", got
    return got


def _start(profile=1):
    r = client.post("/api/review/start", json={"profile": profile})
    assert r.status_code == 200, r.text
    return r.json()


def _next(profile=1, session_id=None, subject=None):
    params = {"profile": profile}
    if session_id is not None:
        params["session_id"] = session_id
    if subject:
        params["subject"] = subject
    return client.get("/api/review/next", params=params).json()


def _answer(qid, profile, session_id, result, key, duration=30):
    return client.post("/api/review/answer", json={
        "question_id": qid, "profile": profile, "session_id": session_id,
        "result": result, "duration_seconds": duration, "idempotency_key": key})


def test_start_deadline_is_15_minutes_and_finish():
    """开始：deadline = started_at + 15 分钟；主动结束写 completed + ended_at，
    结束后 next 返回 completed，不再给题。"""
    _clean(1)
    s = _start(profile=1)
    assert s["status"] == "active"
    assert 0 < s["remaining_seconds"] <= 900
    started = datetime.fromisoformat(s["started_at"])
    deadline = datetime.fromisoformat(s["deadline_at"])
    assert (deadline - started).total_seconds() == 900
    r = client.post("/api/review/finish", json={"profile": 1, "session_id": s["id"]})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "completed" and r.json()["ended_at"]
    nxt = _next(profile=1, session_id=s["id"])
    assert nxt["status"] == "completed" and nxt["question"] is None
    # 结束后作答拒绝
    assert client.post("/api/review/answer", json={
        "question_id": 1, "profile": 1, "session_id": s["id"],
        "result": "correct", "idempotency_key": "fin-1"}).status_code in (400, 404)


def test_next_without_session_rejected():
    """没开始复习就取题：400 请先开始。"""
    _clean(1)
    r = client.get("/api/review/next", params={"profile": 1})
    assert r.status_code == 400


def test_priority_order_p0_p1_p2_p3(monkeypatch):
    """优先级 P0＞P1＞P2＞P3：答错回 0 的题最先，逾期其次，新收录其次，即将到期最后；
    每答对一道，下一道按新优先级重新算。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q_p1 = _mk(text="逾期题：3(x+1)=12，x=?")  # P1：next_review_date 改成昨天
    q_p0 = _mk(text="答错回0题：4(x+2)=20，x=?")  # P0：先答错一次
    q_p2 = _mk(text="新收录题：5(x+1)=15，x=?")  # P2：今天新收录
    q_p3 = _mk(text="即将到期题：6(x+1)=18，x=?")  # P3：created_at 改成 5 天前
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    with appmod.conn() as c:
        c.execute("UPDATE questions SET next_review_date=? WHERE id=?", (yesterday, q_p1["id"]))
        c.execute("UPDATE questions SET created_at=datetime('now','localtime','-5 days') WHERE id=?",
                  (q_p3["id"],))
    sess = _start(profile=1)
    r = _answer(q_p0["id"], 1, sess["id"], "wrong", "prio-wrong")
    assert r.status_code == 200, r.text
    assert _next(profile=1, session_id=sess["id"])["question"]["id"] == q_p0["id"]
    assert _answer(q_p0["id"], 1, sess["id"], "correct", "prio-p0-ok").status_code == 200
    assert _next(profile=1, session_id=sess["id"])["question"]["id"] == q_p1["id"]
    assert _answer(q_p1["id"], 1, sess["id"], "correct", "prio-p1-ok").status_code == 200
    assert _next(profile=1, session_id=sess["id"])["question"]["id"] == q_p2["id"]
    assert _answer(q_p2["id"], 1, sess["id"], "correct", "prio-p2-ok").status_code == 200
    assert _next(profile=1, session_id=sess["id"])["question"]["id"] == q_p3["id"]
    assert _answer(q_p3["id"], 1, sess["id"], "correct", "prio-p3-ok").status_code == 200
    assert _next(profile=1, session_id=sess["id"])["status"] == "done"


def test_review_mixed_subjects_by_default_and_filter(monkeypatch):
    """复习默认跨学科混排：同一场里数学、语文混着出；subject 参数可单练一科。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q_math = _mk(text="数学题：2(x+3)=14，x=?", subject="数学")
    q_chi = _mk(text="语文题：选出读音正确的一项", subject="语文")
    sess = _start(profile=1)
    seen = []
    for i in range(2):
        nxt = _next(profile=1, session_id=sess["id"])
        assert nxt["question"] is not None
        seen.append(nxt["question"]["subject"])
        assert _answer(nxt["question"]["id"], 1, sess["id"], "correct", f"mix-{i}").status_code == 200
    assert set(seen) == {"数学", "语文"}
    # 单科筛选：只出语文
    _clean(1)
    q_math = _mk(text="数学题：2(x+3)=14，x=?", subject="数学")
    q_chi = _mk(text="语文题：选出读音正确的一项", subject="语文")
    sess = _start(profile=1)
    nxt = _next(profile=1, session_id=sess["id"], subject="语文")
    assert nxt["question"]["subject"] == "语文" and nxt["question"]["id"] == q_chi["id"]
    nxt = _next(profile=1, session_id=sess["id"], subject="数学")
    assert nxt["question"]["subject"] == "数学" and nxt["question"]["id"] == q_math["id"]


def test_wrong_once_reappears_at_most_once(monkeypatch):
    """答错回 P0 的题本场可再出现 1 次：答错 1 次后 next 还能拿到它，答错 2 次后不再出现。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q = _mk(text="反复题：2(x+3)=14，x=?")
    sess = _start(profile=1)
    assert _answer(q["id"], 1, sess["id"], "wrong", "re-1").status_code == 200
    assert _next(profile=1, session_id=sess["id"])["question"]["id"] == q["id"]
    assert _answer(q["id"], 1, sess["id"], "wrong", "re-2").status_code == 200
    assert _next(profile=1, session_id=sess["id"])["question"] is None


def test_hint_idempotent_same_first_step(monkeypatch):
    """提示：本场每道题调一次，多次调返回同一个第 1 步（不给完整答案）。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q = _mk(text="提示题：2(x+3)=14，x=?")
    sess = _start(profile=1)
    body = {"question_id": q["id"], "profile": 1, "session_id": sess["id"]}
    r1 = client.post("/api/review/hint", json=body)
    r2 = client.post("/api/review/hint", json=body)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json()["hint"] == r2.json()["hint"] == "2x+6=14"


def test_overview_estimate_from_real_durations(monkeypatch):
    """overview 估算：按剩余时间和近期实际耗时中位数算；答过一道 60 秒的题，
    估算道数 = 剩余秒数 // 60。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q = _mk(text="估算题：2(x+3)=14，x=?")
    sess = _start(profile=1)
    assert _answer(q["id"], 1, sess["id"], "correct", "ov-1", duration=60).status_code == 200
    ov = client.get("/api/review/overview", params={"profile": 1}).json()
    assert ov["completed_count"] == 1
    assert ov["estimated_question_count"] == ov["remaining_seconds"] // 60
    assert ov["daily_limit_seconds"] == 900


def test_review_history_lists_answers(monkeypatch):
    """复习历史：家长管理页能看到最近的复习记录（带题干、学科、结果）。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q = _mk(text="历史题：2(x+3)=14，x=?")
    sess = _start(profile=1)
    assert _answer(q["id"], 1, sess["id"], "correct", "his-1").status_code == 200
    hist = client.get("/api/review/history", params={"profile": 1}).json()
    assert len(hist) == 1
    assert hist[0]["question_id"] == q["id"] and hist[0]["result"] == "correct"
    assert hist[0]["session_id"] == sess["id"] and hist[0]["subject"] == "数学"


def test_answer_reveals_only_after_submit(monkeypatch):
    """提交前只给题干，提交后才显示正确答案+步骤+错因对照。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q = _mk(text="对照题：2(x+3)=14，x=?")
    sess = _start(profile=1)
    nxt = _next(profile=1, session_id=sess["id"])
    assert nxt["question"]["question_text"].startswith("对照题")
    assert "correct_answer" not in nxt["question"]
    r = _answer(q["id"], 1, sess["id"], "correct", "rev-1")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["correct_answer"] == "x=4"
    assert d["solution_steps"] == ["2x+6=14", "2x=8", "x=4"]
