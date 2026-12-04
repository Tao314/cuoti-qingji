"""错题卡知识点关联到知识库条目（2026-12-04 Tristan 定）：
确认卡/编辑抽屉里从 knowledge_points 库里选、可多选（最多 5 个），
按学科+年级过滤、可搜名字；已有关联保留显示，自由文本老数据不丢
（显示为“未关联标准库”，可替换成库条目）；AI 预选仍走老匹配逻辑。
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

MATH5 = ["math-alg-distributive", "math-alg-equation", "math-num-fraction",
         "math-num-ratio", "math-alg-quadratic"]
MATH6 = MATH5 + ["math-geo-pythagoras"]


def _clean(profile):
    """清掉本孩子的题目及全部子表（顺序无关的隔离，照 test_knowledge_points 的写法）。"""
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
            c.execute("DELETE FROM question_edits WHERE question_id=?", (qid,))
        c.execute("DELETE FROM questions WHERE variant_of IN (SELECT id FROM questions WHERE profile_id=?)", (profile,))
        c.execute("DELETE FROM questions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM review_sessions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM student_knowledge_stats WHERE profile_id=?", (profile,))


def _mk_draft(profile=1, text="2(x+3)=14，x=?"):
    """手动建一条草稿（不确认），带一个没链上库的自由文本知识点。"""
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": "数学", "question_text": text,
                          "student_answer": "2x+3=14", "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    return r.json()


def test_confirm_with_kp_ids_links_and_keeps_unlinked():
    """确认时按 ID 建关联（最多 5 个）：5 个链上，自由文本老数据保留为未关联。"""
    _clean(1)
    q = _mk_draft()
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=1", json={
        "question_text": "2(x+3)=14，x=?", "student_answer": "2x+3=14",
        "correct_answer": "x=4",
        "knowledge_points": ["老师讲的去括号技巧"],
        "knowledge_point_ids": MATH5})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["knowledge_point_ids"] == MATH5
    assert [l["name"] for l in d["knowledge_point_links"]] == [
        "去括号与分配律", "解一元一次方程", "分数运算", "比与比例", "一元二次方程"]
    assert d["knowledge_point_links"][0]["is_primary"] is True
    assert d["knowledge_points_unlinked"] == ["老师讲的去括号技巧"]
    assert d["knowledge_points"] == [
        "去括号与分配律", "解一元一次方程", "分数运算", "比与比例", "一元二次方程",
        "老师讲的去括号技巧"]
    assert d["kp_match_status"] == "matched"


def test_confirm_with_six_kp_ids_rejected():
    """确认时 6 个关联 ID 直接 400，一个都不建。"""
    _clean(1)
    q = _mk_draft()
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=1", json={
        "question_text": "2(x+3)=14，x=?", "student_answer": "2x+3=14",
        "correct_answer": "x=4", "knowledge_points": ["去括号"],
        "knowledge_point_ids": MATH6})
    assert r.status_code == 400
    got = client.get(f"/api/questions/{q['id']}?profile=1").json()
    assert got["knowledge_point_ids"] == []


def test_confirm_without_ids_falls_back_to_name_match():
    """确认时没动选择器（不传 IDs）：仍按名字走老匹配，AI 预选的关联不丢。"""
    _clean(1)
    q = _mk_draft()
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=1", json={
        "question_text": "2(x+3)=14，x=?", "student_answer": "2x+3=14",
        "correct_answer": "x=4", "knowledge_points": ["去括号"]})
    assert r.status_code == 200, r.text
    assert r.json()["knowledge_point_ids"] == ["math-alg-distributive"]


def test_put_with_kp_ids_replaces_and_empty_clears():
    """编辑抽屉按 ID 改关联：换成 2 个，再用空列表清掉，自由文本保留。"""
    _clean(1)
    q = _mk_draft()
    client.post(f"/api/questions/{q['id']}/confirm?profile=1", json={
        "question_text": "2(x+3)=14，x=?", "student_answer": "2x+3=14",
        "correct_answer": "x=4", "knowledge_points": ["老师讲的去括号技巧"],
        "knowledge_point_ids": MATH5})
    r = client.put(f"/api/questions/{q['id']}?profile=1", json={
        "knowledge_point_ids": ["math-alg-equation", "math-geo-pythagoras"],
        "knowledge_points": ["老师讲的去括号技巧"]})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["knowledge_point_ids"] == ["math-alg-equation", "math-geo-pythagoras"]
    assert d["knowledge_points_unlinked"] == ["老师讲的去括号技巧"]
    r = client.put(f"/api/questions/{q['id']}?profile=1", json={"knowledge_point_ids": []})
    assert r.status_code == 200, r.text
    assert r.json()["knowledge_point_ids"] == []
    # 清掉关联不丢名字：之前链过的名都留下来当未关联文本，可再链回去
    assert r.json()["knowledge_points_unlinked"] == [
        "解一元一次方程", "勾股定理", "老师讲的去括号技巧"]


def test_put_with_wrong_subject_kp_rejected():
    """编辑时科目不符的知识点 ID 直接 400，原关联不动。"""
    _clean(1)
    q = _mk_draft()
    client.post(f"/api/questions/{q['id']}/confirm?profile=1", json={
        "question_text": "2(x+3)=14，x=?", "student_answer": "2x+3=14",
        "correct_answer": "x=4", "knowledge_point_ids": ["math-alg-distributive"]})
    r = client.put(f"/api/questions/{q['id']}?profile=1",
                   json={"knowledge_point_ids": ["chi-pinyin"]})
    assert r.status_code == 400
    got = client.get(f"/api/questions/{q['id']}?profile=1").json()
    assert got["knowledge_point_ids"] == ["math-alg-distributive"]


def test_list_returns_kp_links():
    """列表接口回关联 ID + 未关联名，前端卡片不用逐题再查。"""
    _clean(1)
    q = _mk_draft()
    client.post(f"/api/questions/{q['id']}/confirm?profile=1", json={
        "question_text": "2(x+3)=14，x=?", "student_answer": "2x+3=14",
        "correct_answer": "x=4", "knowledge_points": ["老师讲的去括号技巧"],
        "knowledge_point_ids": ["math-alg-distributive"]})
    rows = client.get("/api/questions?profile=1&subject=数学").json()
    row = [x for x in rows if x["id"] == q["id"]][0]
    assert row["knowledge_point_ids"] == ["math-alg-distributive"]
    assert row["knowledge_points_unlinked"] == ["老师讲的去括号技巧"]


def test_frontend_has_kp_picker():
    """前端：确认卡与编辑抽屉用知识库选择器（搜名字、最多 5 个），
    不再是逗号分隔的自由文本框；展示区分已关联与未关联标准库。"""
    html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                             "static", "index.html"), encoding="utf-8").read()
    assert "知识点（逗号分隔）" not in html
    assert "kpPickerHtml" in html
    assert "最多 5 个" in html
    assert "未关联标准库" in html
    assert "kpSearch" in html and "kpAddChip" in html
    assert "knowledge_point_ids" in html
    assert "KP_MAX_LINKS=5" in html
    # 选择器按学科+年级取库
    assert "/api/knowledge-points/library?subject=" in html
