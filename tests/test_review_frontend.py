"""错题重练走新版每日复习引擎 + 只留收集/重练两条线（前端入口隐藏）。

后端：/api/review/next 的 order 参数（created=录入顺序，random=随机洗牌）
只改场次内出题顺序、不改 P0＞P1＞P2＞P3 取题池；默认 priority 不变。
前端静态：复习页只调 /api/review/*（不调旧 /api/today、/api/reviews），
提交前只见题干、提交后才见答案+步骤+错因；分析/变式/计划、每周小结、
学科筛选、知识角、问答、用户管理入口已隐藏（后端接口不动）。
"""
import asyncio
import os
import re
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)
ROOT = os.path.dirname(os.path.dirname(__file__))
HTML = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()


def _clean(profile):
    with appmod.conn() as c:
        qids = [r[0] for r in c.execute("SELECT id FROM questions WHERE profile_id=?", (profile,))]
        for qid in qids:
            for tbl in ("question_knowledge_points", "question_relations", "ai_tasks",
                        "reviews", "ai_qa", "admin_reviews", "attachments"):
                c.execute(f"DELETE FROM {tbl} WHERE question_id=?", (qid,)) if tbl != "question_relations" else \
                    c.execute("DELETE FROM question_relations WHERE question_id=? OR related_question_id=?", (qid, qid))
        c.execute("DELETE FROM questions WHERE variant_of IN (SELECT id FROM questions WHERE profile_id=?)", (profile,))
        c.execute("DELETE FROM questions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM review_sessions WHERE profile_id=?", (profile,))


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


def _start(profile=1):
    r = client.post("/api/review/start", json={"profile": profile})
    assert r.status_code == 200, r.text
    return r.json()


def _next(profile=1, session_id=None, subject=None, order=None):
    params = {"profile": profile}
    if session_id is not None:
        params["session_id"] = session_id
    if subject:
        params["subject"] = subject
    if order:
        params["order"] = order
    return client.get("/api/review/next", params=params).json()


def _answer(qid, profile, session_id, result, key):
    return client.post("/api/review/answer", json={
        "question_id": qid, "profile": profile, "session_id": session_id,
        "result": result, "duration_seconds": 5, "idempotency_key": key})


def _fn(name):
    i = HTML.find("function %s(" % name)
    assert i >= 0, f"找不到函数 {name}"
    j = HTML.find("{", i)
    depth, k = 0, j
    while k < len(HTML):
        if HTML[k] == "{":
            depth += 1
        elif HTML[k] == "}":
            depth -= 1
            if depth == 0:
                return HTML[j + 1:k]
        k += 1
    raise AssertionError(f"函数 {name} 大括号不配对")


# ---------- 后端：order 只改场次内顺序，不改取题池 ----------
def test_next_order_created_is_entry_order(monkeypatch):
    """order=created：先录入的先出（按 created_at），与优先级序无关。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q_late = _mk(text="后录入题：2(x+3)=14，x=?")
    q_early = _mk(text="先录入题：3(x+1)=12，x=?")
    with appmod.conn() as c:
        c.execute("UPDATE questions SET created_at=datetime('now','localtime','-2 hours') WHERE id=?",
                  (q_early["id"],))
    sess = _start(profile=1)
    nxt = _next(profile=1, session_id=sess["id"], order="created")
    assert nxt["question"]["id"] == q_early["id"]
    assert _answer(q_early["id"], 1, sess["id"], "correct", "ord-c1").status_code == 200
    assert _next(profile=1, session_id=sess["id"], order="created")["question"]["id"] == q_late["id"]


def test_next_order_random_is_stable_within_session(monkeypatch):
    """order=random：同一场次两次取题首题相同（按场次 id 定种子，刷新不乱序），
    且四道题最终全出完（取题池不变，只是顺序打乱）。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    qs = [_mk(text=f"随机题{i}：{i}(x+1)={i * 2}，x=?") for i in range(1, 5)]
    sess = _start(profile=1)
    first = _next(profile=1, session_id=sess["id"], order="random")["question"]["id"]
    again = _next(profile=1, session_id=sess["id"], order="random")["question"]["id"]
    assert first == again
    seen = []
    for i in range(4):
        nxt = _next(profile=1, session_id=sess["id"], order="random")
        assert nxt["question"] is not None
        seen.append(nxt["question"]["id"])
        assert _answer(nxt["question"]["id"], 1, sess["id"], "correct", f"ord-r{i}").status_code == 200
    assert sorted(seen) == sorted(q["id"] for q in qs)
    assert _next(profile=1, session_id=sess["id"], order="random")["status"] == "done"


def test_next_order_invalid_rejected_and_default_is_priority(monkeypatch):
    """order 非法值 400；不传 order 默认优先级序（老行为不变）。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q = _mk(text="默认序题：2(x+3)=14，x=?")
    sess = _start(profile=1)
    assert client.get("/api/review/next",
                      params={"profile": 1, "session_id": sess["id"], "order": "bogus"}).status_code == 400
    nxt = _next(profile=1, session_id=sess["id"])
    assert nxt["question"]["id"] == q["id"]


def test_next_subject_filter_combines_with_order(monkeypatch):
    """科目筛选 + 顺序可叠加：只出所选科目，按录入顺序出。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q_math = _mk(text="数学筛选题：2(x+3)=14，x=?", subject="数学")
    _mk(text="语文筛选题：选出读音正确的一项", subject="语文")
    sess = _start(profile=1)
    nxt = _next(profile=1, session_id=sess["id"], subject="语文", order="created")
    assert nxt["question"]["subject"] == "语文"
    nxt = _next(profile=1, session_id=sess["id"], subject="数学", order="created")
    assert nxt["question"]["id"] == q_math["id"]


def test_next_never_leaks_answers_before_submit(monkeypatch):
    """场次里只出题目本身：next 返回的题没有孩子错解、正确答案、错因、步骤，
    只有题干+选项+配图；答案只在提交后（answer 返回）才出现。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q = _mk(text="防泄漏题：2(x+3)=14，x=?")
    sess = _start(profile=1)
    nxt = _next(profile=1, session_id=sess["id"])
    qq = nxt["question"]
    for f in ("student_answer", "correct_answer", "error_reason", "solution_steps",
              "confirmed_answer", "observed_error"):
        assert f not in qq, f"next 泄漏了 {f}"
    assert qq["question_text"].startswith("防泄漏题")
    assert set(qq) <= {"id", "profile_id", "subject", "question_type", "question_text",
                       "options", "figure_images", "priority", "interval_stage",
                       "consecutive_wrong", "next_review_date"}
    r = _answer(q["id"], 1, sess["id"], "correct", "leak-1")
    assert r.status_code == 200, r.text
    assert r.json()["correct_answer"] == "x=4"  # 提交后才见答案


# ---------- 前端静态：复习页只走新引擎 ----------
def test_review_page_uses_only_new_engine_apis():
    for fn in ("loadReview", "startReview", "fetchNextReview", "submitReview",
               "finishReview"):
        body = _fn(fn)
        assert "/api/today" not in body, f"{fn} 还在调旧 /api/today"
        assert "/api/reviews" not in body, f"{fn} 还在调旧 /api/reviews"
    assert "/api/review/start" in _fn("startReview")
    assert "/api/review/next" in _fn("reviewNextUrl")
    assert "reviewNextUrl()" in _fn("fetchNextReview")
    assert "/api/review/answer" in _fn("submitReview")
    # 2026-12-06 Tristan 定：重做页“提示”按钮去掉，/api/review/hint 已删
    assert "reviewHint" not in HTML and "/api/review/hint" not in HTML
    assert "/api/review/finish" in _fn("finishReview")
    # 2026-12-05 23:41/23:43：到期总览和复习历史卡片都去掉——loadReview 不再拉
    # overview（只拉 session），历史只留后端接口、不再有前端 loader。
    assert "/api/review/overview" not in _fn("loadReview")
    assert "/api/review/overview" in _fn("finishReview")
    assert "loadReviewHistory" not in HTML
    assert "/api/review/session" in _fn("loadReview")
    assert "startRound" not in HTML and "roundQs" not in HTML


def test_review_picker_subject_and_order():
    """2026-12-05 17:40 Tristan 定：重做入口先选孩子，再选“随机做”或
    选指定科目点“按录入先后顺序做”；随机做=全部科目随机顺序，按录入先后
    顺序做=指定科目按录入顺序。2026-12-05 23:44/23:45：选择区分两行，
    第一行孩子+科目，第二行两个按钮+本次做几道。"""
    assert 'id="review-profile"' in HTML
    assert 'id="btn-review-random"' in HTML and "随机做" in HTML
    assert 'id="review-subj"' in HTML
    assert 'id="btn-review-subject"' in HTML and "按录入先后顺序做" in HTML
    assert "做这科" not in HTML
    assert 'id="review-order"' not in HTML
    assert 'id="btn-review-start"' not in HTML
    assert "startReview('random'" in HTML
    assert "startReview('subject'" in HTML
    assert "sessionStorage" in _fn("loadReview") or "sessionStorage" in _fn("startReview")


def test_review_question_hides_answer_before_submit():
    """提交前只见题干：出题渲染不用 ansPair，答案/步骤/错因只在提交后渲染。"""
    q_body = _fn("renderReviewQuestion")
    assert "ansPair" not in q_body
    assert "correct_answer" not in q_body and "solution_steps" not in q_body
    assert "student_answer" not in q_body and "error_reason" not in q_body
    assert "cleanHtml(q)" in q_body  # 印刷选项/配图可以见
    r_body = _fn("renderReviewResult")
    assert "ansPair(d)" in r_body and "solution_steps" in r_body
    # 2026-12-06 Tristan 定：“提示”按钮去掉，“提示后答对不进档”随之不用
    assert "提示后答对" not in r_body and "独立答对" in r_body


def test_hidden_entries_not_reachable():
    """只留收集+重练：分析/变式/计划、每周小结、学科筛选、知识角、问答、用户管理入口都不在。"""
    for s in ("错题分析", "举一反三", "学习计划", "本周小结", "知识角", "问这道题",
              'id="flt-kp"', 'id="flt-err"', 'id="flt-match"', 'id="weekly"',
              'id="sec-analysis"', 'id="sec-variant"', 'id="sec-plan"',
              'id="users-card"', "loadAnalysis", "loadVariant", "loadPlan", "genVariant"):
        assert s not in HTML, f"应隐藏的入口还在：{s}"
    titles = re.search(r"const TITLES=\{([^}]*)\}", HTML).group(1)
    keys = set(re.findall(r"(\w+):", titles))
    # 2026-12-05 Tristan 定：主菜单加“错题管理”（孩子、错题重练、错题管理、设置中心），TITLES 跟着多一个 manage；其余隐藏入口口径不变。
    # 2026-12-13 Tristan 定：家长端加“单词库”菜单，TITLES 多一个 words。
    assert keys == {"home", "review", "manage", "words", "settings"}, keys
    assert "cleanupEmpty" in HTML and "cleanup-empty-drafts" in HTML  # 收集线的清理空题保留
    assert 'id="review-history"' not in HTML  # 2026-12-05 23:43：复习历史卡片去掉
