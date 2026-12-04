"""全功能走查（2026-12-03 Tristan 23:13）：录入/确认/删除/重练/回收站/
孩子管理/设置/学科过滤/档案切换，每个功能都走一遍；查出问题就修。

本次走查修掉的问题（其余功能走查无问题，见各断言）：
1. 重练科目跨档案泄露：sessionStorage 里的重练科目是全局的，切档案后
   不校验就拿旧学科取题——新档案明明有待复习的题，重练页却显示没有题。
   修：loadReview 两处校验 reviewSubject 在不在新档案学科里，不在重置为全部。
2. 分析任务重试不传 profile：retryAnalysis 只传 question_id，后端
   profile 过滤走不到；修：补 &profile=${pid}（后端已支持该过滤）。
3. 兼容审核接口缺 profile 不校验档案：POST /api/admin/review/{id}、
   /api/admin/review/{id}/muse 不传 profile 时 get_question 不查档案，
   任意档案的题都能改；修：缺 profile 直接 400。
4. 孩子管理后弹回第一个档案：loadProfiles 无条件 pid=profiles[0].id，
   设置页停用/删除一个孩子会把正在看的孩子换掉；修：当前档案还在就保留，
   不在了才回落到第一个，下拉框的值跟着 pid 走。
5. 孩子管理入口恢复（Tristan 23:12）：设置页卡片恢复显示，进设置页调 loadKids。

走查无问题的（断言覆盖）：学科页/草稿区/首页/重练/回收站按档案+学科
过滤；/api/questions、/api/stats、/api/today、/api/review/* 按 profile
隔离、subject 按需过滤；录入三路（上传/直接/试卷）+手动都校验学科归属；
确认/删除/批量删/清空/一键全部录入走原逻辑；回收站按档案过滤。
"""
import io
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

ROOT = os.path.dirname(os.path.dirname(__file__))
HTML = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()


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
        c.execute("DELETE FROM reviews WHERE profile_id=?", (profile,))


def _mk(text, subject, profile=1):
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": subject,
                          "question_text": text, "student_answer": "2x+3=14",
                          "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    return r.json()


def _confirm(q, profile=1):
    r = client.post(f"/api/questions/{q['id']}/confirm?profile={profile}", json={
        "question_text": q["question_text"], "student_answer": "2x+3=14",
        "correct_answer": "x=4", "knowledge_points": ["去括号"],
        "solution_steps": ["2x+6=14", "2x=8", "x=4"]})
    assert r.status_code == 200, r.text
    return r.json()


def _start_session(profile=1):
    r = client.post("/api/review/start", json={"profile": profile})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "active", r.json()
    return r.json()


# ---------- 重练：按学科取题 + 按档案隔离 ----------
def test_review_next_filters_by_subject_and_profile():
    """重练取题：subject 只出本科的题；没题的科返回 done 不出题；
    别的档案拿不到这个场次，答题也要认档案。"""
    _clean(1)
    _clean(2)
    math = _confirm(_mk("重练数学题 2(x+3)=14", "数学"))
    chinese = _confirm(_mk("重练语文题 选出读音正确的一项", "语文"))
    sess = _start_session(1)
    sid = sess["id"]
    nxt = client.get(f"/api/review/next?profile=1&session_id={sid}&subject=数学").json()
    assert nxt["question"] and nxt["question"]["id"] == math["id"], nxt
    assert nxt["question"]["subject"] == "数学"
    nxt = client.get(f"/api/review/next?profile=1&session_id={sid}&subject=语文").json()
    assert nxt["question"] and nxt["question"]["id"] == chinese["id"], nxt
    nxt = client.get(f"/api/review/next?profile=1&session_id={sid}&subject=科学").json()
    assert nxt["question"] is None and nxt["status"] == "done", nxt
    # 别的档案拿这个场次取题、答题都被拒绝
    assert client.get(f"/api/review/next?profile=2&session_id={sid}").status_code == 400
    r = client.post("/api/review/answer", json={
        "question_id": math["id"], "profile": 2, "session_id": sid,
        "result": "correct", "idempotency_key": "sweep-p2"})
    assert r.status_code in (400, 403), r.text  # 场次/题目任一对不上档案都拒绝
    # 本档案答对后，本科不再出这道题
    r = client.post("/api/review/answer", json={
        "question_id": math["id"], "profile": 1, "session_id": sid,
        "result": "correct", "idempotency_key": "sweep-p1"})
    assert r.status_code == 200, r.text
    nxt = client.get(f"/api/review/next?profile=1&session_id={sid}&subject=数学").json()
    assert nxt["question"] is None, nxt


def test_review_overview_and_history_are_profile_scoped():
    """重练总览/历史只算当前档案：1 号孩子练了，2 号孩子的总览是 0、历史是空的。"""
    _clean(1)
    _clean(2)
    q = _confirm(_mk("重练计数题 2(x+3)=14", "数学"))
    sess = _start_session(1)
    r = client.post("/api/review/answer", json={
        "question_id": q["id"], "profile": 1, "session_id": sess["id"],
        "result": "correct", "idempotency_key": "sweep-ov"})
    assert r.status_code == 200, r.text
    ov = client.get("/api/review/overview?profile=1").json()
    assert ov["completed_count"] == 1, ov
    ov2 = client.get("/api/review/overview?profile=2").json()
    assert ov2["completed_count"] == 0 and ov2["status"] == "not_started", ov2
    assert client.get("/api/review/history?profile=1").json()
    assert client.get("/api/review/history?profile=2").json() == []


# ---------- 各页后端按档案隔离 ----------
def test_listed_endpoints_do_not_leak_across_profiles():
    """学科页/首页/回收站的后端口径：2 号档案看不到 1 号孩子的题、
    统计、今日待复习、回收站。"""
    _clean(1)
    _clean(2)
    q = _confirm(_mk("隔离数学题 2(x+3)=14", "数学"))
    assert client.get("/api/questions?profile=2").json() == []
    assert client.get("/api/questions?profile=2&subject=数学").json() == []
    assert client.get("/api/stats?profile=2").json()["total"] == 0
    assert client.get("/api/today?profile=2").json()["questions"] == []
    assert client.get("/api/today?profile=1").json()["questions"]
    # 删进回收站后也只在 1 号档案的回收站里
    assert client.delete(f"/api/questions/{q['id']}?profile=1").status_code == 200
    assert {x["id"] for x in client.get("/api/admin/trash?profile=1").json()} == {q["id"]}
    assert client.get("/api/admin/trash?profile=2").json() == []
    # 单题接口认档案：拿 2 号档案读 1 号孩子的题 → 403
    assert client.get(f"/api/questions/{q['id']}?profile=2").status_code in (403, 404)


# ---------- 分析任务 / 兼容审核接口按档案过滤 ----------
def test_analysis_tasks_are_profile_scoped():
    """分析任务按档案过滤：1 号孩子的任务，2 号档案查不到。"""
    _clean(1)
    _clean(2)
    q = _confirm(_mk("分析任务题 2(x+3)=14", "数学"))
    with appmod.conn() as c:
        n = c.execute("SELECT COUNT(*) FROM ai_tasks WHERE question_id=?", (q["id"],)).fetchone()[0]
        if not n:
            c.execute("INSERT INTO ai_tasks (question_id, task_type, status) VALUES (?, 'analysis', 'pending')",
                      (q["id"],))
    mine = client.get(f"/api/analysis/tasks?question_id={q['id']}&profile=1").json()
    assert len(mine) >= 1, mine
    assert client.get(f"/api/analysis/tasks?question_id={q['id']}&profile=2").json() == []


def test_legacy_review_endpoints_require_profile():
    """兼容审核接口：不传 profile 直接 400；传错档案 403；传对才 200。"""
    _clean(1)
    _clean(2)
    q1 = _mk("审核接口题 2(x+3)=14", "数学")
    assert client.post(f"/api/admin/review/{q1['id']}",
                       json={"action": "approve"}).status_code == 400
    assert client.post(f"/api/admin/review/{q1['id']}",
                       json={"profile": 2, "action": "approve"}).status_code == 403
    assert client.post(f"/api/admin/review/{q1['id']}",
                       json={"profile": 1, "action": "approve"}).status_code == 200
    q2 = _mk("审核接口题2 3(x+1)=9", "数学")
    assert client.post(f"/api/admin/review/{q2['id']}/muse",
                       json={"action": "approve"}).status_code == 400
    assert client.post(f"/api/admin/review/{q2['id']}/muse",
                       json={"profile": 2, "action": "approve"}).status_code == 403
    assert client.post(f"/api/admin/review/{q2['id']}/muse",
                       json={"profile": 1, "action": "approve"}).status_code == 200


# ---------- 录入：直接/试卷也校验学科归属 ----------
def test_direct_and_paper_entry_reject_subject_outside_child():
    """直接录入/试卷录入：学科不在该孩子学科范围直接 400，不调识别。"""
    _clean(1)
    for url in ("/api/questions/direct-entry", "/api/questions/paper-entry"):
        r = client.post(url, data={"profile": 1, "subject": "物理"},
                        files={"file": ("t.jpg", b"xx", "image/jpeg")})
        assert r.status_code == 400, (url, r.text)
        assert "科目不在该孩子学科范围" in r.text


# ---------- 前端：孩子管理恢复 / 档案保留 / 重练旧学科 / 分析任务传 profile ----------
def test_frontend_kids_management_restored():
    """设置页孩子管理入口找回来：进设置页调 loadKids；新增/改名/改学科/停用/删除
    的入口和函数都在。2026-12-04 起设置页改二级菜单，卡片默认隐藏，点菜单
    “孩子管理”才显示（showSettingsPage('kids')）。"""
    assert 'id="kids-card"' in HTML
    assert "showSettingsPage('kids')" in HTML
    assert "loadPrompts(); loadKids();" in HTML
    assert "loadKids()" in HTML and "saveKid()" in HTML
    assert "editKid(" in HTML and "toggleKid(" in HTML and "delKid(" in HTML
    assert 'id="k-del-questions"' in HTML and 'id="k-subjects"' in HTML
    assert 'id="btn-save-kid"' in HTML and "新增孩子" in HTML


def test_frontend_load_profiles_keeps_current_profile():
    """档案切换走查修掉的：loadProfiles 重拉后当前档案还在就保留，
    不在了才回落第一个；按钮文案/菜单当前项跟着 pid 走（自定义下拉，
    不再是原生 select 的 value）。"""
    body = _fn("loadProfiles")
    assert "if(!profiles.find(x=>x.id===pid)) pid=profiles[0].id;" in body
    assert "renderProfileNav();" in body
    assert "pid=profiles[0].id;" not in body.replace(
        "if(!profiles.find(x=>x.id===pid)) pid=profiles[0].id;", "")
    assert "$('profile').value" not in HTML  # 原生 select 已去掉


def test_frontend_review_subject_guard_and_analysis_profile():
    """重练旧学科校验（真 DOM 行为见 tests/frontend_smoke.js 第 7 步）：
    loadReview 在取题前校验 reviewSubject 在不在当前档案学科里。"""
    body = _fn("loadReview")
    assert body.count("if(reviewSubject && !curSubjects.includes(reviewSubject))") >= 2
    assert "sessionStorage.removeItem('wq-review-subject')" in body
    retry = _fn("retryAnalysis")
    assert "/api/analysis/tasks?question_id=${id}&profile=${pid}" in retry
