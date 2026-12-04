"""知识点归类总结测试：标准库种子 / 匹配关联 / 待归类 / 手动归类 /
薄弱 Top 10 综合分 / 已掌握退出榜 / 数据不足不硬凑 / 按需总结 / 趋势。
"""
import asyncio
import os
import sys
from datetime import date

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


def _mk(profile=1, text="2(x+3)=14，x=?", subject="数学", kps=None):
    """手动录入 + 收录确认 + Worker 跑完分析（analysis_status='success'）。"""
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": subject, "question_text": text,
                          "student_answer": "2x+3=14", "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    q = r.json()
    r = client.post(f"/api/questions/{q['id']}/confirm?profile={profile}", json={
        "question_text": text, "student_answer": "2x+3=14", "correct_answer": "x=4",
        "knowledge_points": kps if kps is not None else ["去括号"],
        "solution_steps": ["2x+6=14", "2x=8", "x=4"]})
    assert r.status_code == 200, r.text
    # 两道审核：家长确认后补 Muse 审核，否则进不了复习
    r = client.post(f"/api/admin/review/{q['id']}/muse",
                    json={"profile": profile, "action": "approve"})
    assert r.status_code == 200, r.text
    _drive_worker()
    got = _wait_for(q["id"], lambda g: g["analysis_status"] == "success", profile=profile)
    assert got["analysis_status"] == "success", got
    return got


def test_library_seed_and_subject_filter():
    """标准库种子：94 条九个学科（35 点基础 + 阶段二四年级/初三 59 点）；
    按学科筛数学 23 条，每条有唯一 ID + 别名 + 年级。"""
    lib = client.get("/api/knowledge-points/library").json()
    assert len(lib) == 94
    by_id = {k["id"]: k for k in lib}
    assert by_id["math-alg-distributive"]["name"] == "去括号与分配律"
    assert "去括号" in by_id["math-alg-distributive"]["aliases"]
    assert "初三" in by_id["math-alg-distributive"]["grades"]
    math_lib = client.get("/api/knowledge-points/library", params={"subject": "数学"}).json()
    assert len(math_lib) == 23
    assert all(k["subject"] == "数学" for k in math_lib)


def test_auto_match_primary_and_auxiliary(monkeypatch):
    """分析后自动匹配建关联：第一个是主知识点，最多 4 个辅助；旧字段保留兼容。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q = _mk(kps=["去括号", "移项"])
    r = client.get(f"/api/questions/{q['id']}/knowledge-points", params={"profile": 1})
    assert r.status_code == 200, r.text
    kps = r.json()["knowledge_points"]
    assert r.json()["pending_classification"] is False
    assert kps[0]["id"] == "math-alg-distributive" and kps[0]["is_primary"] == 1
    assert kps[1]["id"] == "math-alg-equation" and kps[1]["is_primary"] == 0
    # 旧 questions.knowledge_points 字段保留
    assert client.get(f"/api/questions/{q['id']}?profile=1").json()["knowledge_points"] == ["去括号", "移项"]


def test_unmatched_marked_unclassified(monkeypatch):
    """匹配不到的题标待归类：不自动新建，进 unclassified 列表等维护者处理。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q = _mk(text="匹配不到的题：求这个图形的面积", kps=["不存在的知识点名称"])
    r = client.get(f"/api/questions/{q['id']}/knowledge-points", params={"profile": 1})
    assert r.json()["knowledge_points"] == []
    assert r.json()["pending_classification"] is True
    un = client.get("/api/knowledge-points/unclassified", params={"profile": 1}).json()
    assert any(u["id"] == q["id"] for u in un)


def test_manual_link_and_validation(monkeypatch):
    """维护者手动归类：按标准库 ID 指定；科目不符、超过 5 个、空都 400。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q = _mk(kps=["不存在的知识点名称"])
    r = client.post(f"/api/questions/{q['id']}/knowledge-points?profile=1",
                    json={"knowledge_point_ids": ["math-alg-distributive", "math-alg-equation"]})
    assert r.status_code == 200, r.text
    kps = client.get(f"/api/questions/{q['id']}/knowledge-points",
                     params={"profile": 1}).json()["knowledge_points"]
    assert [k["id"] for k in kps] == ["math-alg-distributive", "math-alg-equation"]
    # 科目不符
    r = client.post(f"/api/questions/{q['id']}/knowledge-points?profile=1",
                    json={"knowledge_point_ids": ["chi-pinyin"]})
    assert r.status_code == 400
    # 5 个可以，6 个不行
    five = ["math-alg-distributive", "math-alg-equation", "math-num-fraction",
            "math-num-ratio", "math-alg-quadratic"]
    r = client.post(f"/api/questions/{q['id']}/knowledge-points?profile=1",
                    json={"knowledge_point_ids": five})
    assert r.status_code == 200, r.text
    r = client.post(f"/api/questions/{q['id']}/knowledge-points?profile=1",
                    json={"knowledge_point_ids": five + ["math-geo-pythagoras"]})
    assert r.status_code == 400
    assert client.post(f"/api/questions/{q['id']}/knowledge-points?profile=1",
                       json={"knowledge_point_ids": []}).status_code == 400


def _top10_fixture(monkeypatch):
    """KP-A 分数运算：3 道题、各错 1 次、复习全对（薄弱度低）；
    KP-B 去括号：2 道题、各错 3 次、复习全错（薄弱度高）。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    qa = [_mk(text=f"分数题{i}：1/2+1/3=?", kps=["分数运算"]) for i in range(3)]
    qb = [_mk(text=f"去括号题{i}：2(x+{i})=10，x=?", kps=["去括号"]) for i in range(2)]
    today = date.today().isoformat()
    with appmod.conn() as c:
        for q in qa:
            c.execute("UPDATE questions SET wrong_count=1 WHERE id=?", (q["id"],))
            for _ in range(2):
                c.execute("INSERT INTO reviews (question_id, profile_id, review_date, result) VALUES (?,?,?,?)",
                          (q["id"], 1, today, "correct"))
            appmod._refresh_kp_stats(c, 1, "math-num-fraction")
        for q in qb:
            c.execute("UPDATE questions SET wrong_count=3 WHERE id=?", (q["id"],))
            for _ in range(2):
                c.execute("INSERT INTO reviews (question_id, profile_id, review_date, result) VALUES (?,?,?,?)",
                          (q["id"], 1, today, "wrong"))
            appmod._refresh_kp_stats(c, 1, "math-alg-distributive")
    return qa, qb


def test_top10_ranked_by_weak_score_not_count(monkeypatch):
    """薄弱 Top 10 按综合薄弱度排，不按错题数：2 道反复错的去括号排在 3 道的分数运算前面。"""
    _top10_fixture(monkeypatch)
    top = client.get("/api/knowledge-points", params={"profile": 1}).json()
    assert len(top) == 2
    assert top[0]["id"] == "math-alg-distributive"
    assert top[0]["weak_score"] > top[1]["weak_score"]
    assert top[0]["question_count"] == 2 and top[0]["repeat_count"] == 2
    assert top[0]["repeat_questions"] and len(top[0]["repeat_questions"]) == 2
    assert top[1]["id"] == "math-num-fraction" and top[1]["question_count"] == 3


def test_top10_mastered_exits_and_insufficient_not_forced(monkeypatch):
    """已掌握的退出榜；数据不足不硬凑 10 个（1 道只错 1 次的题不上榜）。"""
    qa, qb = _top10_fixture(monkeypatch)
    with appmod.conn() as c:
        for q in qb:
            c.execute("UPDATE questions SET mastery_status='mastered' WHERE id=?", (q["id"],))
    top = client.get("/api/knowledge-points", params={"profile": 1}).json()
    assert [t["id"] for t in top] == ["math-num-fraction"]
    # 只剩 1 道只错 1 次的题：榜空，不硬凑
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q = _mk(text="只有一道：1/2+1/4=?", kps=["分数运算"])
    with appmod.conn() as c:
        c.execute("UPDATE questions SET wrong_count=1 WHERE id=?", (q["id"],))
        appmod._refresh_kp_stats(c, 1, "math-num-fraction")
    assert client.get("/api/knowledge-points", params={"profile": 1}).json() == []


def test_summarize_generates_four_parts_with_evidence(monkeypatch):
    """按需总结：四项齐全（要点/常错原因/薄弱环节/掌握四级），带证据题 ID；
    年级和学科进提示词（初三风格简洁专业）。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    q1 = _mk(text="总结题1：2(x+3)=14，x=?", kps=["去括号"])
    q2 = _mk(text="总结题2：3(x+1)=12，x=?", kps=["去括号"])
    captured = {}

    async def _fake_summary(kp_name, subject, grade, evidence, config, task_instruction=None):
        captured.update({"kp_name": kp_name, "subject": subject, "grade": grade,
                         "evidence": evidence})
        return {"key_points": ["去括号每项都要乘", "移项要变号"],
                "common_errors": ["去括号漏乘第二项"],
                "weak_areas": ["含括号的一元一次方程"],
                "mastery_level": "薄弱"}

    monkeypatch.setattr(llm_mod, "summarize_knowledge_point", _fake_summary)
    monkeypatch.setattr(appmod.settings, "get_llm_config",
                        lambda: {"provider": "deepseek", "base_url": "x", "api_key": "k",
                                 "text_model": "deepseek-chat"})
    r = client.post("/api/knowledge-points/math-alg-distributive/summarize",
                    params={"profile": 1})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["summary"]["mastery_level"] == "薄弱"
    assert len(d["summary"]["key_points"]) == 2
    assert set(d["evidence_question_ids"]) == {q1["id"], q2["id"]}
    assert captured["grade"] == "初三" and captured["subject"] == "数学"
    assert captured["evidence"]["question_count"] == 2
    # 详情页能看到这份总结
    detail = client.get("/api/knowledge-points/math-alg-distributive",
                        params={"profile": 1}).json()
    assert detail["summary"]["mastery_level"] == "薄弱"
    assert detail["summary"]["evidence_question_ids"] == sorted([q1["id"], q2["id"]]) or \
        set(detail["summary"]["evidence_question_ids"]) == {q1["id"], q2["id"]}


def test_summarize_no_key_502(monkeypatch):
    """没配 Key 生成总结返回 502，不存假总结。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    _mk(text="无Key题：2(x+3)=14，x=?", kps=["去括号"])
    monkeypatch.setattr(appmod.settings, "get_llm_config",
                        lambda: {"provider": "deepseek", "base_url": "x", "api_key": "",
                                 "text_model": "deepseek-chat"})
    r = client.post("/api/knowledge-points/math-alg-distributive/summarize",
                    params={"profile": 1})
    assert r.status_code == 502
    detail = client.get("/api/knowledge-points/math-alg-distributive",
                        params={"profile": 1}).json()
    assert detail["summary"] is None


def test_trends_shape(monkeypatch):
    """每周趋势：每知识点本周 vs 上周的新增题数、复习数、做对率。"""
    _top10_fixture(monkeypatch)
    trends = client.get("/api/knowledge-points/trends", params={"profile": 1}).json()
    by_id = {t["knowledge_point_id"]: t for t in trends}
    assert by_id["math-num-fraction"]["week_new"] == 3
    assert by_id["math-num-fraction"]["week_reviews"] == 6
    assert by_id["math-num-fraction"]["week_correct_rate"] == 1.0
    assert by_id["math-alg-distributive"]["week_new"] == 2
    assert by_id["math-alg-distributive"]["week_correct_rate"] == 0
    assert by_id["math-alg-distributive"]["last_week_new"] == 0
