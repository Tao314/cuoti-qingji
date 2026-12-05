"""错题按孩子分开（2026-12-05 Tristan 定）：错题管理页顶部可选孩子/全部，
统计（总量/待复习/已掌握/复习状态）与题卡列表都跟着选的走，上次选的记住；
错题重做、学习总览（学科页统计）顺带查：两者本来就按孩子隔离，这里锁住。

后端：/api/admin/manage/overview、/api/admin/manage/questions、
/api/admin/manage/stats 接受 profile=all（汇总全部孩子）；单孩子口径不变。
前端：管理页有 #mg-profile 选择器 + localStorage 记忆（wq-manage-profile），
列表/统计/总览走 mgProfileParam()；“全部”视图下详情/删除/编辑/批量改按题
所属孩子分组调后端（批量接口一次只认一个孩子），“去重练”先切全局孩子。
"""
import os
import sys
import uuid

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


def _profile(name, grade, subjects):
    r = client.post("/api/profiles", json={
        "name": name + "-" + uuid.uuid4().hex[:6], "grade": grade,
        "subjects": subjects})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _mk(profile, text, subject="数学"):
    r = client.post("/api/questions/manual", json={
        "profile": profile, "subject": subject, "question_text": text,
        "student_answer": "错解", "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    q = r.json()
    kp = {"数学": ["去括号"], "语文": ["阅读理解"]}.get(subject, [])
    r = client.post(f"/api/questions/{q['id']}/confirm?profile={profile}", json={
        "question_text": text, "student_answer": "错解", "correct_answer": "正解",
        "knowledge_points": kp, "solution_steps": ["步骤一"],
        "error_type": "计算操作错误"})
    assert r.status_code == 200, r.text
    return r.json()


def _setup():
    """两个孩子：A 两道数学题（其中一道标已掌握），B 一道语文 + 一道科学。
    题干带唯一标记，避免与其他测试建的同名题互相命中搜索。"""
    tag = uuid.uuid4().hex[:6]
    a = _profile("彤彤", "初三", ["数学", "语文"])
    b = _profile("灿灿", "小学四年级", ["数学", "语文", "科学"])
    qa1 = _mk(a, f"分开题 A1 {tag} 2(x+3)=14")
    _mk(a, f"分开题 A2 {tag} 3(x+1)=12")
    _mk(b, f"分开题 B1 {tag} 语文阅读", subject="语文")
    _mk(b, f"分开题 B2 {tag} 科学实验", subject="科学")
    r = client.put(f"/api/questions/{qa1['id']}?profile={a}",
                   json={"mastery_status": "mastered"})
    assert r.status_code == 200, r.text
    return a, b, tag


def _all_total():
    ov = client.get("/api/admin/manage/overview?profile=all").json()
    return ov["total"]


def test_overview_split_and_all():
    base_total = _all_total()
    a, b, _tag = _setup()
    ova = client.get(f"/api/admin/manage/overview?profile={a}").json()
    ovb = client.get(f"/api/admin/manage/overview?profile={b}").json()
    ovall = client.get("/api/admin/manage/overview?profile=all").json()
    assert ova["total"] == 2 and ovb["total"] == 2 and ovall["total"] == base_total + 4
    assert ova["mastered"] == 1 and ovb["mastered"] == 0
    assert "confirmed" not in ova and "pending_confirm" not in ovall
    assert ova["all"] is False and ovall["all"] is True
    assert ova["profile"]["id"] == a and ovall["profile"] is None
    # 复习状态跟着选的孩子变：A 有 1 道已掌握，B 没有
    assert ova["by_review_status"]["mastered"] == 1
    assert ovb["by_review_status"]["mastered"] == 0
    # 学科：单孩子只含自己的学科，全部是两孩子学科的并集（科学只来自 B）
    assert {s["subject"] for s in ova["by_subject"]} == {"数学", "语文"}
    assert "科学" in {s["subject"] for s in ovall["by_subject"]}
    assert [s for s in ovall["by_subject"] if s["subject"] == "科学"][0]["total"] >= 1


def test_list_split_and_all():
    base = client.get("/api/admin/manage/questions?profile=all&scope=all").json()["total"]
    base_sci = client.get("/api/admin/manage/questions?profile=all&subject=科学").json()["total"]
    a, b, _tag = _setup()
    la = client.get(f"/api/admin/manage/questions?profile={a}&scope=all").json()
    lb = client.get(f"/api/admin/manage/questions?profile={b}&scope=all").json()
    lall = client.get("/api/admin/manage/questions?profile=all&scope=all").json()
    assert {q["profile_id"] for q in la["questions"]} == {a} and la["total"] == 2
    assert {q["profile_id"] for q in lb["questions"]} == {b} and lb["total"] == 2
    assert lall["total"] == base + 4
    assert {q["profile_id"] for q in lall["questions"] if q["profile_id"] in (a, b)} == {a, b}
    assert len([q for q in lall["questions"] if q["profile_id"] in (a, b)]) == 4
    # 全部视图下学科筛仍有效：科学题只多出 B 的 1 道
    ls = client.get("/api/admin/manage/questions?profile=all&subject=科学").json()
    assert ls["total"] == base_sci + 1
    assert all(q["subject"] == "科学" for q in ls["questions"])
    # 全部视图下搜题干：只命中对应孩子的题
    lq = client.get(f"/api/admin/manage/questions?profile=all&q=分开题 B1 {_tag}").json()
    assert lq["total"] == 1 and lq["questions"][0]["profile_id"] == b


def test_stats_split_and_all():
    base = client.get("/api/admin/manage/stats?profile=all").json()
    base_sci = [s for s in base["by_subject"] if s["subject"] == "科学"]
    base_sci_total = base_sci[0]["total"] if base_sci else 0
    base_mastered = base["by_review_status"].get("mastered", 0)
    base_err = sum(x["count"] for x in base["by_error_type"])
    a, b, _tag = _setup()
    sta = client.get(f"/api/admin/manage/stats?profile={a}").json()
    stall = client.get("/api/admin/manage/stats?profile=all").json()
    assert sta["all"] is False and stall["all"] is True
    assert {s["subject"] for s in sta["by_subject"]} == {"数学", "语文"}
    assert "科学" in {s["subject"] for s in stall["by_subject"]}
    assert [s for s in stall["by_subject"] if s["subject"] == "科学"][0]["total"] == base_sci_total + 1
    assert stall["by_review_status"]["mastered"] == base_mastered + 1
    assert sum(x["count"] for x in stall["by_error_type"]) == base_err + 4


def test_manage_profile_param_validation():
    a, _b, _tag = _setup()
    assert client.get("/api/admin/manage/overview?profile=bogus").status_code == 400
    assert client.get("/api/admin/manage/questions?profile=bogus").status_code == 400
    assert client.get("/api/admin/manage/stats?profile=bogus").status_code == 400
    assert client.get("/api/admin/manage/overview?profile=999999").status_code == 404
    # 老调用（整数 id）口径不变
    assert client.get(f"/api/admin/manage/overview?profile={a}").status_code == 200


def test_batch_update_still_rejects_cross_profile():
    a, b, _tag = _setup()
    qa = client.get(f"/api/admin/manage/questions?profile={a}").json()["questions"][0]
    qb = client.get(f"/api/admin/manage/questions?profile={b}").json()["questions"][0]
    r = client.post("/api/admin/manage/questions/batch-update", json={
        "profile": a, "ids": [qa["id"], qb["id"]], "difficulty": "hard"})
    assert r.status_code == 400, r.text
    # 各按自己孩子调就通过（前端“全部”视图下分组调的正是这个）
    r = client.post("/api/admin/manage/questions/batch-update", json={
        "profile": b, "ids": [qb["id"]], "difficulty": "hard"})
    assert r.status_code == 200, r.text


def test_review_overview_and_history_isolated():
    """顺带查错题重做：本来就按孩子隔离——待复习数与复习历史只算本孩子。"""
    a, b, _tag = _setup()
    ova = client.get(f"/api/review/overview?profile={a}").json()
    ovb = client.get(f"/api/review/overview?profile={b}").json()
    assert ova["total_due"] == 1 and ovb["total_due"] == 2
    # A 做一道，历史只进 A
    s = client.post("/api/review/start", json={"profile": a}).json()
    nxt = client.get(f"/api/review/next?profile={a}&session_id={s['id']}").json()
    assert nxt["question"], nxt
    client.post("/api/review/answer", json={
        "question_id": nxt["question"]["id"], "profile": a,
        "session_id": s["id"], "result": "correct", "duration_seconds": 5,
        "idempotency_key": "split-" + uuid.uuid4().hex[:8], "answer_text": ""})
    ha = client.get(f"/api/review/history?profile={a}&limit=20").json()
    hb = client.get(f"/api/review/history?profile={b}&limit=20").json()
    assert len(ha) == 1 and ha[0]["question_id"] == nxt["question"]["id"]
    assert hb == []


def test_subject_stats_isolated():
    """顺带查学习总览（学科页统计 /api/stats）：本来就按孩子隔离。"""
    a, b, _tag = _setup()
    sa = client.get(f"/api/stats?profile={a}").json()
    sb = client.get(f"/api/stats?profile={b}").json()
    assert sa["total"] == 2 and sb["total"] == 2
    assert [s for s in sa["by_subject"] if s["subject"] == "数学"][0]["total"] == 2
    assert [s for s in sb["by_subject"] if s["subject"] == "数学"][0]["total"] == 0
    assert [s for s in sb["by_subject"] if s["subject"] == "科学"][0]["total"] == 1


def test_manage_frontend_child_selector():
    """管理页顶部有孩子选择器（孩子/全部），统计与列表走所选孩子，
    上次选的记 localStorage；“全部”视图下跨孩子操作按题归属走。"""
    assert 'id="mg-profile"' in HTML
    assert 'onchange="selectManageProfile(this.value)"' in HTML
    assert '<option value="all">全部孩子</option>' in HTML
    assert "wq-manage-profile" in HTML
    assert "mgProfileParam()" in HTML
    assert "/api/admin/manage/overview?profile=${mgProfileParam()}" in HTML
    # “基础统计”卡已撤（2026-12-05 23:11）：前端不再调 /api/admin/manage/stats，
    # 后端接口本身还在（其他测试直接调接口验证口径）
    assert "loadManageStats" not in HTML
    assert "mg-stats" not in HTML
    assert "profile:mgProfileParam()" in HTML
    assert "mgFillProfileSelect()" in HTML and "selectManageProfile" in HTML
    # “全部”视图下详情/删除/编辑按题所属孩子；批量改/批量删按孩子分组调
    assert "mgDetailProfile" in HTML
    assert "openEdit(${q.id},${q.profile_id})" in HTML
    assert "openEdit(${d.id},${d.profile_id})" in HTML
    assert "groups[p]" in HTML
    # “去重练”先切全局孩子再进重练页（重练场次按孩子隔离）
    assert "mgGoReview" in HTML and "pid=q.profile_id" in HTML
    # 重做页本身已有孩子选择器且走当前孩子
    assert 'id="review-profile"' in HTML
    assert "/api/review/overview?profile=${pid}" in HTML
    # 2026-12-05 23:43：复习历史卡片去掉，前端不再调 /api/review/history
    # （后端接口/数据留着，管理页详情里的复习记录还在）
    assert "/api/review/history?profile=${pid}" not in HTML
