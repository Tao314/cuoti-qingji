"""P0 错题库管理测试：总览 / 管理列表（搜/筛/排）/ 批量改 / 复习状态 /
管理统计 / 知识点树与库增改删 / 编辑留痕 / 孩子隔离。
用新建档案隔离，不依赖共享档案里其他测试的题。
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


def _profile():
    r = client.post("/api/profiles", json={
        "name": "管理测试-" + uuid.uuid4().hex[:6], "grade": "初三",
        "subjects": ["数学", "语文"]})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _mk(profile, text, subject="数学", error_type="计算操作错误", difficulty=None):
    r = client.post("/api/questions/manual", json={
        "profile": profile, "subject": subject, "question_text": text,
        "student_answer": "错解", "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    q = r.json()
    body = {"question_text": text, "student_answer": "错解", "correct_answer": "正解",
            "knowledge_points": ["去括号"] if subject == "数学" else ["阅读理解"],
            "solution_steps": ["步骤一"], "error_type": error_type}
    if difficulty:
        body["difficulty"] = difficulty
    r = client.post(f"/api/questions/{q['id']}/confirm?profile={profile}", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _draft(profile, text="草稿题干"):
    r = client.post("/api/questions/manual", json={
        "profile": profile, "subject": "数学", "question_text": text,
        "student_answer": "错解", "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    return r.json()


def test_overview_counts_and_weakest():
    p = _profile()
    _mk(p, "总览题一 2(x+3)=14")
    _mk(p, "总览题二 3(x+1)=12")
    _mk(p, "总览语文题", subject="语文", error_type="审题理解错误")
    ov = client.get(f"/api/admin/manage/overview?profile={p}").json()
    assert ov["total"] == 3
    assert "pending_confirm" not in ov and "confirmed" not in ov
    assert ov["by_review_status"]["pending"] == 3
    assert ov["by_review_status"]["mastered"] == 0
    by_sub = {x["subject"]: x["total"] for x in ov["by_subject"]}
    assert by_sub["数学"] == 2 and by_sub["语文"] == 1
    assert len(ov["recent"]) == 3
    assert ov["weakest_knowledge_point"]["knowledge_point"] == "去括号"


def test_manage_list_search_filter_sort_and_draft_excluded():
    # 2026-12-05 22:53 Tristan 定：没点确认的草稿不进管理库（只在识别结果区）
    p = _profile()
    a = _mk(p, "搜索关键词苹果题", difficulty="hard")
    b = _mk(p, "普通香蕉题", difficulty="simple")
    d = _draft(p, "搜索关键词草稿")
    base = f"/api/admin/manage/questions?profile={p}"
    lst = client.get(base).json()
    assert lst["total"] == 2
    assert {q["id"] for q in lst["questions"]} == {a["id"], b["id"]}
    assert d["id"] not in {q["id"] for q in lst["questions"]}
    assert client.get(base + "&q=苹果").json()["total"] == 1
    assert client.get(base + "&q=去括号").json()["total"] == 2  # 知识点文字搜
    assert client.get(base + "&difficulty=hard").json()["total"] == 1
    assert client.get(base + "&subject=语文").json()["total"] == 0
    assert client.get(base + "&grade=小学四年级").json()["total"] == 0  # 年级不符=空集
    assert client.get(base + "&review_status=pending").json()["total"] == 2
    assert client.get(base + "&review_status=mastered").json()["total"] == 0
    hard_first = client.get(base + "&sort=difficulty").json()["questions"]
    assert hard_first[0]["id"] == a["id"] and hard_first[0]["difficulty_label"] == "困难"
    earliest = client.get(base + "&sort=earliest").json()["questions"]
    assert earliest[0]["id"] == a["id"]
    page = client.get(base + "&limit=1&offset=1").json()
    assert page["total"] == 2 and len(page["questions"]) == 1
    # /api/questions 新参数：q / difficulty / sort 同样可用
    got = client.get(f"/api/questions?profile={p}&q=香蕉&difficulty=simple").json()
    assert len(got) == 1 and got[0]["id"] == b["id"]
    assert client.get(f"/api/questions?profile={p}&difficulty=bogus").status_code == 400
    assert client.get(f"/api/questions?profile={p}&sort=bogus").status_code == 400


def test_batch_update_and_manual_review_status():
    p = _profile()
    a = _mk(p, "批量题一")
    b = _mk(p, "批量题二")
    draft = _draft(p)
    # 草稿还没进管理库：批量改含草稿整批拒绝（id 不在库里）
    r = client.post("/api/admin/manage/questions/batch-update", json={
        "profile": p, "ids": [a["id"], draft["id"]], "difficulty": "hard"})
    assert r.status_code == 400, r.text
    # 草稿点确认进库后，批量改才认它
    r = client.post(f"/api/questions/{draft['id']}/confirm?profile={p}", json={
        "question_text": "草稿题干", "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    r = client.post("/api/admin/manage/questions/batch-update", json={
        "profile": p, "ids": [a["id"], draft["id"]], "difficulty": "hard"})
    assert r.status_code == 200, r.text
    assert client.get(f"/api/questions/{a['id']}?profile={p}").json()["difficulty"] == "hard"
    assert client.get(f"/api/questions/{draft['id']}?profile={p}").json()["difficulty"] == "hard"
    # 不存在的 id 仍整批拒绝、不改半截
    r = client.post("/api/admin/manage/questions/batch-update", json={
        "profile": p, "ids": [b["id"], 999999999], "difficulty": "simple"})
    assert r.status_code == 400, r.text
    assert client.get(f"/api/questions/{b['id']}?profile={p}").json()["difficulty"] == "normal"
    # 一次请求同时改难度+状态
    r = client.post("/api/admin/manage/questions/batch-update", json={
        "profile": p, "ids": [a["id"], b["id"]],
        "difficulty": "hard", "review_status": "consolidating"})
    assert r.status_code == 200, r.text
    assert r.json()["updated"] == 2
    for qid in (a["id"], b["id"]):
        got = client.get(f"/api/questions/{qid}?profile={p}").json()
        assert got["difficulty"] == "hard" and got["interval_stage"] == 4
    lst = client.get(f"/api/admin/manage/questions?profile={p}&review_status=consolidating").json()
    assert lst["total"] == 2 and lst["questions"][0]["manage_status_label"] == "待巩固"
    # 手动已掌握 → 再手动回待复习（stage 回 0）
    r = client.post("/api/admin/manage/questions/batch-update", json={
        "profile": p, "ids": [a["id"]], "review_status": "mastered"})
    assert r.status_code == 200, r.text
    got = client.get(f"/api/questions/{a['id']}?profile={p}").json()
    assert got["mastery_status"] == "mastered" and got["review_status"] == "archived"
    r = client.post("/api/admin/manage/questions/batch-update", json={
        "profile": p, "ids": [a["id"]], "review_status": "pending"})
    assert r.status_code == 200, r.text
    got = client.get(f"/api/questions/{a['id']}?profile={p}").json()
    assert got["interval_stage"] == 0 and got["mastery_status"] == "learning"
    # 批量改知识点（主=去括号与分配律标准点）
    r = client.post("/api/admin/manage/questions/batch-update", json={
        "profile": p, "ids": [b["id"]], "knowledge_point_ids": ["math-alg-equation"]})
    assert r.status_code == 200, r.text
    kps = client.get(f"/api/questions/{b['id']}/knowledge-points?profile={p}").json()
    assert [k["id"] for k in kps["knowledge_points"]] == ["math-alg-equation"]
    # 非法值整批拒绝
    assert client.post("/api/admin/manage/questions/batch-update", json={
        "profile": p, "ids": [a["id"]], "difficulty": "bogus"}).status_code == 400
    assert client.post("/api/admin/manage/questions/batch-update", json={
        "profile": p, "ids": [a["id"]]}).status_code == 400
    assert client.post("/api/admin/manage/questions/batch-update", json={
        "profile": p, "ids": [a["id"]], "knowledge_point_ids": ["no-such-kp"]}).status_code == 400


def test_manage_detail_reviews_and_edit_log():
    p = _profile()
    q = _mk(p, "详情题")
    # 改孩子答案：留痕里有旧值→新值
    r = client.put(f"/api/questions/{q['id']}?profile={p}",
                   json={"student_answer": "改后的错解", "difficulty": "hard"})
    assert r.status_code == 200, r.text
    edits = client.get(f"/api/questions/{q['id']}/edits?profile={p}").json()
    sa = [e for e in edits if e["field"] == "student_answer"]
    assert len(sa) == 1 and sa[0]["old_value"] == "错解" and sa[0]["new_value"] == "改后的错解"
    assert any(e["field"] == "difficulty" and e["new_value"] == "hard" for e in edits)
    assert client.put(f"/api/questions/{q['id']}?profile={p}",
                      json={"difficulty": "bogus"}).status_code == 400
    # 复习一次：详情里只读看到复习记录，复习记录本身不提供改口
    r = client.post("/api/reviews", json={"question_id": q["id"], "profile": p,
                                          "result": "correct",
                                          "idempotency_key": "m0-" + uuid.uuid4().hex[:8]})
    assert r.status_code == 200, r.text
    d = client.get(f"/api/admin/manage/questions/{q['id']}?profile={p}").json()
    assert d["manage_status"] == "reviewing" and d["manage_status_label"] == "复习中"
    assert len(d["reviews"]) == 1 and d["reviews"][0]["result"] == "correct"
    assert d["knowledge_point_links"] and d["knowledge_point_links"][0]["is_primary"] == 1
    assert any(e["field"] == "student_answer" for e in d["edits"])
    # 跨孩子隔离：详情换档案 403
    assert client.get(f"/api/admin/manage/questions/{q['id']}?profile=1").status_code == 403


def test_manage_stats_and_kp_tree():
    p = _profile()
    _mk(p, "统计题一", error_type="计算操作错误")
    _mk(p, "统计题二", error_type="计算操作错误")
    st = client.get(f"/api/admin/manage/stats?profile={p}").json()
    assert st["by_review_status"]["pending"] == 2
    assert {x["error_type"]: x["count"] for x in st["by_error_type"]}["计算操作错误"] == 2
    assert any(x["name"] == "去括号与分配律" and x["total"] == 2
               for x in st["by_knowledge_point"])
    tree = client.get(f"/api/admin/manage/knowledge-points?profile={p}").json()
    assert tree["unclassified"] == 0
    node = [k for k in tree["tree"]["数学"]["代数"] if k["id"] == "math-alg-distributive"][0]
    assert node["question_count"] == 2 and node["pending_review"] == 2
    assert node["mastered"] == 0 and node["last_wrong_at"]


def test_kp_library_crud_with_reassign_guard():
    p = _profile()
    q = _mk(p, "知识点库题")
    # 新增 + 改名/调层级
    r = client.post("/api/knowledge-points/library", json={
        "subject": "数学", "domain": "代数", "name": "测试管理点",
        "aliases": ["测点"], "grades": ["初三"]})
    assert r.status_code == 200, r.text
    kid = r.json()["id"]
    r = client.put(f"/api/knowledge-points/library/{kid}",
                   json={"name": "测试管理点改名", "domain": "数与运算"})
    assert r.status_code == 200, r.text
    assert r.json()["domain"] == "数与运算"
    # 挂一道题上去，再删：不给接收点就 400，不丢关联
    r = client.post(f"/api/questions/{q['id']}/knowledge-points?profile={p}",
                    json={"knowledge_point_ids": [kid]})
    assert r.status_code == 200, r.text
    r = client.delete(f"/api/knowledge-points/library/{kid}")
    assert r.status_code == 400, r.text
    assert "1 道" in r.text
    # 指定接收点（同科标准点）一次挪过去
    r = client.delete(f"/api/knowledge-points/library/{kid}?reassign_to=math-alg-distributive")
    assert r.status_code == 200, r.text
    assert r.json()["moved_questions"] == 1
    kps = client.get(f"/api/questions/{q['id']}/knowledge-points?profile={p}").json()
    assert [k["id"] for k in kps["knowledge_points"]] == ["math-alg-distributive"]
    assert client.get(f"/api/knowledge-points/{kid}?profile={p}").status_code == 404
    # 无关联的点直接删
    r = client.post("/api/knowledge-points/library", json={
        "subject": "数学", "domain": "代数", "name": "待删空点"})
    assert r.status_code == 200, r.text
    assert client.delete(f"/api/knowledge-points/library/{r.json()['id']}").status_code == 200
    # 不分权限：普通用户建库也是 200（2026-12-05 18:19 Tristan 定）
    uname = "u-" + uuid.uuid4().hex[:6]
    r = client.post("/api/admin/users", json={"username": uname, "password": "user12345"})
    assert r.status_code == 200, r.text
    client.post("/api/auth/logout")
    r = client.post("/api/auth/login", json={"username": uname, "password": "user12345"})
    assert r.status_code == 200, r.text
    r = client.post("/api/knowledge-points/library", json={
        "subject": "数学", "domain": "代数", "name": "普通用户建点"})
    assert r.status_code == 200, r.text
    assert client.delete(f"/api/knowledge-points/library/{r.json()['id']}").status_code == 200
    ensure_login(client)
