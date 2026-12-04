"""v1.0 架构落地测试：生命周期 / AI 后台任务 / 判重 / 软删 / 复习引擎关键项。

覆盖 ChatGPT 测试清单里的后端可测项。共享测试库 /tmp/wq_test.db，
每个测试开头先清掉本孩子的数据，保证顺序无关。
"""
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

def _mk(profile=1, text="2(x+3)=14，x=?", subject="数学", kps=None, steps=None):
    """手动录入 + 收录确认，返回已确认的题。"""
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": subject, "question_text": text,
                          "student_answer": "2x+3=14", "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    q = r.json()
    r = client.post(f"/api/questions/{q['id']}/confirm?profile={profile}", json={
        "question_text": text, "student_answer": "2x+3=14", "correct_answer": "x=4",
        "knowledge_points": kps if kps is not None else ["去括号"],
        "solution_steps": steps if steps is not None else ["2x+6=14", "2x=8", "x=4"]})
    assert r.status_code == 200, r.text
    confirmed = r.json()
    # 家长确认即收录（Muse 审核不再是关卡，兼容接口仍可调）；返回确认结果 +
    # Muse 审核结果的合并（analysis_task/duplicate_of 只在确认返回里有）
    r = client.post(f"/api/admin/review/{q['id']}/muse",
                    json={"profile": profile, "action": "approve"})
    assert r.status_code == 200, r.text
    return {**confirmed, **r.json()}


async def _good_analyze(*a, **k):
    return {"correct_answer": "x=4", "error_reason": "去括号漏乘",
            "knowledge_points": ["去括号"], "solution_steps": ["2x+6=14", "2x=8", "x=4"]}


def _drive_worker():
    while asyncio.run(appmod._process_ai_tasks_once()):
        pass


def _wait_for(qid, pred, timeout=5, profile=1):
    """轮询等状态落定（确认时的 Worker kick 与显式驱动可能竞态）。"""
    import time as _time
    deadline = _time.monotonic() + timeout
    got = client.get(f"/api/questions/{qid}?profile={profile}").json()
    while not pred(got) and _time.monotonic() < deadline:
        _time.sleep(0.1)
        got = client.get(f"/api/questions/{qid}?profile={profile}").json()
    return got


def _confirm_success(qid, profile=1):
    """确认过的题跑完分析，analysis_status='success'，可进复习。"""
    r = client.get(f"/api/analysis/tasks?question_id={qid}").json()
    assert r and r[0]["status"] in ("pending", "processing", "success")
    _drive_worker()
    got = _wait_for(qid, lambda g: g["analysis_status"] == "success", profile=profile)
    assert got["analysis_status"] == "success", got
    return got


def _start(profile=1):
    r = client.post("/api/review/start", json={"profile": profile})
    assert r.status_code == 200, r.text
    return r.json()


def _answer(qid, profile, session_id, result, key, hint=False):
    return client.post("/api/review/answer", json={
        "question_id": qid, "profile": profile, "session_id": session_id,
        "result": result, "idempotency_key": key})


def _viewer_client():
    """普通用户 client（删题应 403）。"""
    r = client.post("/api/admin/users",
                    json={"username": "viewer_v1", "password": "viewer12345", "role": "user"})
    assert r.status_code in (200, 400), r.text
    v = TestClient(appmod.app)
    r = v.post("/api/auth/login", json={"username": "viewer_v1", "password": "viewer12345"})
    assert r.status_code == 200, r.text
    return v


# ---------- 孩子隔离 ----------
def test_cross_profile_access_denied():
    _clean(1)
    _clean(2)
    q = _mk(profile=1)
    # 跨孩子访问拒绝：get_question 对不属于该档案的题返回 403
    assert client.get(f"/api/questions/{q['id']}?profile=2").status_code == 403
    assert client.post(f"/api/questions/{q['id']}/confirm?profile=2",
                       json={"question_text": q["question_text"], "correct_answer": "x=4"}).status_code == 403
    sess = _start(profile=2)
    assert _answer(q["id"], 2, sess["id"], "correct", "cross-1").status_code == 403
    assert client.get("/api/questions?profile=2").json() == []


# ---------- AI 后台任务 ----------
def test_unconfirmed_not_analyzed(monkeypatch):
    """没确认不分析（两步录入第一步：手动录入建草稿不建分析任务，
    确认时才建；任务 pending，答案是家长填的，分析只补错因/知识点/步骤）。"""
    _clean(1)
    r = client.post("/api/questions/manual",
                    json={"profile": 1, "subject": "数学", "question_text": "草稿题不分析",
                          "student_answer": "错解", "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    qid = r.json()["id"]
    assert client.get(f"/api/analysis/tasks?question_id={qid}").json() == []
    assert r.json()["analysis_status"] == "pending"
    # 确认时才建分析任务
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    r = client.post(f"/api/questions/{qid}/confirm?profile=1", json={
        "question_text": "草稿题不分析", "student_answer": "错解",
        "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    tasks = client.get(f"/api/analysis/tasks?question_id={qid}").json()
    assert len(tasks) == 1 and tasks[0]["status"] in ("pending", "processing", "success")


def test_confirm_creates_analysis_task(monkeypatch):
    """收录后有分析任务：确认返回里带 analysis_task，状态 pending
    （任务上传/录入时已建，确认时只补建、去重，不重复建）。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q = _mk(profile=1)
    assert q["analysis_task"] is not None
    assert q["analysis_task"]["status"] in ("pending", "processing", "success")
    assert q["collection_status"] == "collected"
    tasks = client.get(f"/api/analysis/tasks?question_id={q['id']}").json()
    assert len(tasks) == 1 and tasks[0]["task_type"] == "analysis"


def test_analysis_failure_still_in_review(monkeypatch):
    """分析失败也进复习（2026-12-03 缺口 4 Tristan 定）：确认收录即进候选，
    分析失败不卡复习，复习 next 给这道题，answer（strict）放行；步骤以后
    补上，失败卡上有重试入口。"""
    _clean(1)

    async def _fail(*a, **k):
        raise llm_mod.LLMError("限流 429")

    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _fail)
    q = _mk(profile=1)
    _drive_worker()
    got = _wait_for(q["id"], lambda g: g["analysis_status"] == "failed")
    assert got["analysis_status"] == "failed"
    sess = _start(profile=1)
    nxt = client.get(f"/api/review/next?profile=1&session_id={sess['id']}").json()
    assert nxt["question"] is not None and nxt["question"]["id"] == q["id"]
    r = _answer(q["id"], 1, sess["id"], "correct", "fail-1")
    assert r.status_code == 200, r.text


def test_analysis_retry_success_enters_pool(monkeypatch):
    """分析重试成功进候选池：失败任务手动重试 → 再跑 Worker 成功 → 进 next。"""
    _clean(1)

    async def _fail(*a, **k):
        raise llm_mod.LLMError("限流 429")

    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _fail)
    q = _mk(profile=1)
    _drive_worker()
    task = client.get(f"/api/analysis/tasks?question_id={q['id']}").json()[0]
    assert task["status"] == "failed"
    r = client.post(f"/api/analysis/{task['id']}/retry")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "pending" and r.json()["retry_count"] == 0
    # 非失败任务不能重试
    assert client.post(f"/api/analysis/{task['id']}/retry").status_code == 400
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    _drive_worker()
    got = client.get(f"/api/questions/{q['id']}?profile=1").json()
    assert got["analysis_status"] == "success"
    sess = _start(profile=1)
    nxt = client.get(f"/api/review/next?profile=1&session_id={sess['id']}").json()
    assert nxt["question"] is not None and nxt["question"]["id"] == q["id"]
    # 复习时只给题干，不给答案/错因/步骤
    assert "correct_answer" not in nxt["question"]
    assert "error_reason" not in nxt["question"]
    assert "solution_steps" not in nxt["question"]


def test_stale_processing_task_recovered_on_restart(monkeypatch):
    """服务重启遗留任务恢复：processing 超 10 分钟未完成，放回 pending。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q = _mk(profile=1)
    task = client.get(f"/api/analysis/tasks?question_id={q['id']}").json()[0]
    old = (datetime.now() - timedelta(minutes=11)).isoformat(timespec="seconds")
    with appmod.conn() as c:
        c.execute("UPDATE ai_tasks SET status='processing', started_at=? WHERE id=?",
                  (old, task["id"]))
    appmod.recover_stale_ai_tasks()
    got = client.get(f"/api/analysis/tasks?question_id={q['id']}").json()[0]
    assert got["status"] == "pending"


# ---------- 判重 ----------
def test_duplicate_exact_match_and_no_ab_ba_repeat(monkeypatch):
    """题干完全相同算重复；A-B/B-A 只记一条，不重复插。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    text = "小明去商店买了 3 支铅笔和 2 本笔记本，一共花了 14 元，求铅笔单价是多少？"
    q1 = _mk(profile=1, text=text)
    q2 = _mk(profile=1, text=text)
    assert q2["duplicate_of"] == q1["id"]
    assert "相似错题" in (q2["duplicate_warning"] or "")
    q3 = _mk(profile=1, text=text)
    assert q3["duplicate_of"] in (q1["id"], q2["id"])
    with appmod.conn() as c:
        pairs = c.execute("SELECT question_id, related_question_id FROM question_relations").fetchall()
        assert len(pairs) == 2  # (1,2) (1,3)，没有重复对
        assert len({tuple(sorted((a, b))) for a, b in pairs}) == 2


def test_duplicate_first_30_chars(monkeypatch):
    """前 30 字相同算重复（双方都 ≥30 字）。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    base = "今天早上小明去商店买了三支铅笔和两本笔记本一共花了十四元钱，"  # 正好 30 字
    assert len(base) == 30
    q1 = _mk(profile=1, text=base + "求铅笔单价是多少？")
    q2 = _mk(profile=1, text=base + "求笔记本单价是多少？")
    assert q2["duplicate_of"] == q1["id"]


def test_duplicate_check_endpoint(monkeypatch):
    """确认前预检：命中返回 duplicate_of，不写库；没命中返回空。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    text = "小明去商店买了 3 支铅笔和 2 本笔记本，一共花了 14 元，求铅笔单价是多少？"
    q1 = _mk(profile=1, text=text)
    q2 = _mk(profile=1, text="一道完全不同的数学题：求圆的面积公式是什么？")
    r = client.get(f"/api/questions/{q2['id']}/duplicate-check",
                   params={"profile": 1, "question_text": text})
    assert r.status_code == 200, r.text
    assert r.json()["duplicate_of"] == q1["id"]
    r = client.get(f"/api/questions/{q2['id']}/duplicate-check", params={"profile": 1})
    assert r.json()["duplicate_of"] is None


def _mk_draft(profile=1, text="2(x+3)=14，x=?", subject="数学"):
    """手动录入但不确认，返回草稿。"""
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": subject, "question_text": text,
                          "student_answer": "2x+3=14", "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    q = r.json()
    assert q["recognition_status"] == "draft"
    return q


def _confirm_only(qid, profile=1, text="2(x+3)=14，x=?"):
    r = client.post(f"/api/questions/{qid}/confirm?profile={profile}", json={
        "question_text": text, "student_answer": "2x+3=14", "correct_answer": "x=4",
        "knowledge_points": ["去括号"],
        "solution_steps": ["2x+6=14", "2x=8", "x=4"]})
    assert r.status_code == 200, r.text
    return r.json()


def test_duplicate_draft_vs_draft(monkeypatch):
    """草稿之间也查重：未确认的草稿题干相同，确认第二道时提示，不拦截。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    text = "小明去商店买了 3 支铅笔和 2 本笔记本，一共花了 14 元，求铅笔单价是多少？"
    d1 = _mk_draft(text=text)
    d2 = _mk_draft(text=text)
    out = _confirm_only(d2["id"], text=text)
    assert out["duplicate_of"] == d1["id"]
    assert "相似错题" in (out["duplicate_warning"] or "")
    assert "草稿" in (out["duplicate_warning"] or "")
    assert out["recognition_status"] == "confirmed"  # 只提示不拦截


def test_duplicate_failed_draft_with_stem(monkeypatch):
    """识别失败但有题干的草稿也参与查重。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    text = "小明去商店买了 3 支铅笔和 2 本笔记本，一共花了 14 元，求铅笔单价是多少？"
    d1 = _mk_draft(text=text)
    with appmod.conn() as c:
        c.execute("UPDATE questions SET recognition_status='failed' WHERE id=?", (d1["id"],))
    d2 = _mk_draft(text=text)
    out = _confirm_only(d2["id"], text=text)
    assert out["duplicate_of"] == d1["id"]
    assert "识别失败草稿" in (out["duplicate_warning"] or "")


def test_duplicate_not_across_profiles(monkeypatch):
    """查重不跨孩子：另一个孩子的同题干草稿不算重复。"""
    _clean(1)
    _clean(2)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    text = "小明去商店买了 3 支铅笔和 2 本笔记本，一共花了 14 元，求铅笔单价是多少？"
    _mk_draft(profile=1, text=text)
    d2 = _mk_draft(profile=2, text=text)
    out = _confirm_only(d2["id"], profile=2, text=text)
    assert out["duplicate_of"] is None
    assert not out["duplicate_warning"]


def test_duplicate_batch_confirm_warns(monkeypatch):
    """批量确认里草稿之间的重复也要报 duplicate_warnings，且不拦确认。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    text = "小明去商店买了 3 支铅笔和 2 本笔记本，一共花了 14 元，求铅笔单价是多少？"
    d1 = _mk_draft(text=text)
    d2 = _mk_draft(text=text)
    body = {"profile": 1, "items": [
        {"id": d1["id"], "question_text": text, "student_answer": "2x+3=14",
         "correct_answer": "x=4", "knowledge_points": ["去括号"],
         "solution_steps": ["2x+6=14", "2x=8", "x=4"]},
        {"id": d2["id"], "question_text": text, "student_answer": "2x+3=14",
         "correct_answer": "x=4", "knowledge_points": ["去括号"],
         "solution_steps": ["2x+6=14", "2x=8", "x=4"]}]}
    r = client.post("/api/questions/batch-confirm", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["confirmed"] == [d1["id"], d2["id"]]
    # 两道互为重复：各确认时都对另一道报一次，共 2 条
    assert len(r.json()["duplicate_warnings"]) == 2
    assert all("相似错题" in w for w in r.json()["duplicate_warnings"])


def test_duplicate_check_endpoint_finds_draft(monkeypatch):
    """确认前预检也查草稿：未确认的同题干草稿能被查出来。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    text = "小明去商店买了 3 支铅笔和 2 本笔记本，一共花了 14 元，求铅笔单价是多少？"
    d1 = _mk_draft(text=text)
    d2 = _mk_draft(text="一道完全不同的数学题：求圆的面积公式是什么？")
    r = client.get(f"/api/questions/{d2['id']}/duplicate-check",
                   params={"profile": 1, "question_text": text})
    assert r.status_code == 200, r.text
    assert r.json()["duplicate_of"] == d1["id"]


# ---------- 复习引擎关键项 ----------
def test_independent_correct_advances(monkeypatch):
    """独立答对推进：stage+1，下次时间按艾宾浩斯从今天算，correct_count+1。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q = _mk(profile=1)
    _confirm_success(q["id"])
    sess = _start(profile=1)
    r = _answer(q["id"], 1, sess["id"], "correct", "adv-1")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["interval_stage"] == 1
    assert d["correct_count"] == 1 and d["consecutive_wrong"] == 0
    assert d["next_review_date"] == (date.today() + timedelta(days=appmod.INTERVALS[1])).isoformat()
    assert d["review"]["independent_correct"] == 1
    assert d["review"]["stage_before"] == 0 and d["review"]["stage_after"] == 1


def test_hint_correct_does_not_advance(monkeypatch):
    """提示后答对不推进：result 记 correct，但不进档、不清连续答错、不计 correct_count。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q = _mk(profile=1)
    _confirm_success(q["id"])
    sess = _start(profile=1)
    r = client.post("/api/review/hint", json={
        "question_id": q["id"], "profile": 1, "session_id": sess["id"]})
    assert r.status_code == 200, r.text
    assert r.json()["hint"] == "2x+6=14"  # 只给第 1 步，不给完整答案
    r = _answer(q["id"], 1, sess["id"], "correct", "hint-1")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["interval_stage"] == 0 and d["correct_count"] == 0
    assert d["review"]["independent_correct"] == 0
    assert d["review"]["hint_used"] == 1


def test_wrong_back_to_zero(monkeypatch):
    """答错回 0 阶段：stage 回 0，consecutive_wrong+1，下次明天。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q = _mk(profile=1)
    _confirm_success(q["id"])
    with appmod.conn() as c:
        c.execute("UPDATE questions SET interval_stage=2 WHERE id=?", (q["id"],))
    sess = _start(profile=1)
    r = _answer(q["id"], 1, sess["id"], "wrong", "wrong-1")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["interval_stage"] == 0 and d["consecutive_wrong"] == 1
    assert d["next_review_date"] == (date.today() + timedelta(days=1)).isoformat()
    assert d["review"]["stage_before"] == 2 and d["review"]["stage_after"] == 0


def test_three_wrong_marks_difficult_and_excluded(monkeypatch):
    """连续答错 3 次标记持续困难：difficult=1，next 不再排它，strict 回答拒绝；
    旧 /api/reviews（非 strict）答对后清 difficult 和连续答错。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q = _mk(profile=1)
    _confirm_success(q["id"])
    sess = _start(profile=1)
    for i in range(3):
        r = _answer(q["id"], 1, sess["id"], "wrong", f"diff-{i}")
        assert r.status_code == 200, r.text
    got = client.get(f"/api/questions/{q['id']}?profile=1").json()
    assert got["difficult"] == 1 and got["consecutive_wrong"] == 3
    nxt = client.get(f"/api/review/next?profile=1&session_id={sess['id']}").json()
    assert nxt["question"] is None
    assert _answer(q["id"], 1, sess["id"], "correct", "diff-4").status_code == 400
    r = client.post("/api/reviews", json={"question_id": q["id"], "profile": 1,
                                          "result": "correct", "idempotency_key": "diff-5"})
    assert r.status_code == 200, r.text
    got = client.get(f"/api/questions/{q['id']}?profile=1").json()
    assert got["difficult"] == 0 and got["consecutive_wrong"] == 0


def test_stage_six_archived_but_still_learning(monkeypatch):
    """六阶段完成退出日常队列：stage 到 6 时 review_status=archived，
    mastery_status 仍 learning（六阶段完成≠掌握，掌握留给第二步变式验证）。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q = _mk(profile=1)
    _confirm_success(q["id"])
    with appmod.conn() as c:
        c.execute("UPDATE questions SET interval_stage=5 WHERE id=?", (q["id"],))
    sess = _start(profile=1)
    r = _answer(q["id"], 1, sess["id"], "correct", "stage6-1")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["interval_stage"] == 6
    assert d["review_status"] == "archived" and d["mastery_status"] == "learning"
    assert d["next_review_date"] is None and d["archived_at"]
    nxt = client.get(f"/api/review/next?profile=1&session_id={sess['id']}").json()
    assert nxt["question"] is None
    today = client.get("/api/today?profile=1").json()
    assert all(t["id"] != q["id"] for t in today["questions"])
    # 已归档不再复习
    assert _answer(q["id"], 1, sess["id"], "correct", "stage6-2").status_code == 400


def test_idempotent_answer_no_double_advance(monkeypatch):
    """重复提交不重复推进：同一 idempotency_key 提交两次，只进一档、只记一条。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q = _mk(profile=1)
    _confirm_success(q["id"])
    sess = _start(profile=1)
    r1 = _answer(q["id"], 1, sess["id"], "correct", "idem-1")
    r2 = _answer(q["id"], 1, sess["id"], "correct", "idem-1")
    assert r1.status_code == 200 and r2.status_code == 200, (r1.text, r2.text)
    assert r2.json()["duplicate"] is True
    got = client.get(f"/api/questions/{q['id']}?profile=1").json()
    assert got["interval_stage"] == 1 and got["total_review_count"] == 1


# ---------- 软删 / 回收站 ----------
def test_delete_goes_to_trash_restore_keeps_state():
    """删除进回收站：普通用户 403，管理员 200；列表/today/复习都滤掉；
    恢复还原原状态（review_status 回到删除前）。"""
    _clean(1)
    q = _mk(profile=1)
    viewer = _viewer_client()
    assert viewer.delete(f"/api/questions/{q['id']}?profile=1").status_code == 403
    r = client.delete(f"/api/questions/{q['id']}?profile=1")
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] == q["id"]
    assert client.get("/api/questions?profile=1").json() == []
    assert client.get(f"/api/questions/{q['id']}?profile=1").status_code == 404
    trash = client.get("/api/admin/trash?profile=1").json()
    assert len(trash) == 1 and trash[0]["id"] == q["id"]
    assert trash[0]["prev_review_status"] == "pending"
    r = client.post(f"/api/admin/trash/{q['id']}/restore")
    assert r.status_code == 200, r.text
    assert r.json()["review_status"] == "pending" and not r.json()["deleted_at"]
    assert len(client.get("/api/questions?profile=1").json()) == 1
    assert client.get("/api/admin/trash?profile=1").json() == []


def test_trash_purge_hard_deletes():
    """彻底删：只有回收站里的题能 purge，删后回收站和题目都查不到。"""
    _clean(1)
    q = _mk(profile=1)
    assert client.post(f"/api/admin/trash/{q['id']}/purge").status_code == 400
    client.delete(f"/api/questions/{q['id']}?profile=1")
    r = client.post(f"/api/admin/trash/{q['id']}/purge")
    assert r.status_code == 200, r.text
    assert client.get("/api/admin/trash?profile=1").json() == []
    with appmod.conn() as c:
        assert c.execute("SELECT COUNT(*) FROM questions WHERE id=?", (q["id"],)).fetchone()[0] == 0


# ---------- 场次 ----------
def test_two_tabs_one_session():
    """双标签页只一个场次：两次 start 返回同一个 session_id，库里只有一行。"""
    _clean(1)
    s1 = _start(profile=1)
    s2 = _start(profile=1)
    assert s1["id"] == s2["id"]
    assert s1["deadline_at"] == s2["deadline_at"]
    with appmod.conn() as c:
        n = c.execute("SELECT COUNT(*) FROM review_sessions WHERE profile_id=1 AND review_date=?",
                      (date.today().isoformat(),)).fetchone()[0]
    assert n == 1


def test_session_no_timeout(monkeypatch):
    """不限时：deadline_at 是过去时间也不过期，next 照常给题，answer 照常记分。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q = _mk(profile=1)
    _confirm_success(q["id"])
    sess = _start(profile=1)
    past = (datetime.now() - timedelta(minutes=1)).isoformat(timespec="seconds")
    with appmod.conn() as c:
        c.execute("UPDATE review_sessions SET deadline_at=? WHERE id=?", (past, sess["id"]))
    nxt = client.get(f"/api/review/next?profile=1&session_id={sess['id']}").json()
    assert nxt["status"] == "active" and nxt["question"] is not None
    r = _answer(q["id"], 1, sess["id"], "correct", "exp-1")
    assert r.status_code == 200, r.text
    got = client.get(f"/api/questions/{q['id']}?profile=1").json()
    assert got["interval_stage"] == 1 and got["total_review_count"] == 1


def test_session_refresh_does_not_reset():
    """刷新不重置：GET /api/review/session 恢复同一场次；不限时，不返回剩余时间。"""
    _clean(1)
    s1 = _start(profile=1)
    s2 = client.get("/api/review/session?profile=1").json()["session"]
    assert s2 is not None and s2["id"] == s1["id"]
    assert s2["status"] == "active" and "remaining_seconds" not in s2
    s3 = _start(profile=1)
    assert s3["id"] == s1["id"]


def test_review_overview_shape():
    """overview：不限量不限时——完成数/待复习数/状态/场次，不返回剩余时间、估算道数、目标道数。"""
    _clean(1)
    ov = client.get("/api/review/overview?profile=1").json()
    assert ov["completed_count"] == 0 and ov["total_due"] == 0
    assert ov["status"] == "not_started"
    for k in ("daily_limit_seconds", "remaining_seconds", "estimated_question_count",
              "target_min", "target_max"):
        assert k not in ov, k
    sess = _start(profile=1)
    ov = client.get("/api/review/overview?profile=1").json()
    assert ov["status"] == "active" and ov["session"]["id"] == sess["id"]
