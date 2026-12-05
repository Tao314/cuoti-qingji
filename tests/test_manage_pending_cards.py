"""管理页待确认 bug + 数字卡片点进列表（2026-12-04 Tristan 报/定）。

根因（实测复现）：管理总览 total 只数已确认+已收录的题，pending_confirm 却数
全部未确认的题——11 道草稿、0 道已确认时显示“总量 0、待确认 11”；而管理
列表默认也是已确认口径，学科页导航只列孩子当前学科——草稿所在学科被家长
从孩子学科里去掉（或建于学科范围校验之前）后，学科页没有任何入口能找到
它们，管理页也列不出来。修法：总量=全部未删除的题（total = confirmed +
pending_confirm），总览另给 orphan_subjects（题在、学科已不在孩子学科里），
管理列表加 scope=pending/all + due=1，四个数字卡片点进按范围筛列表，
待确认行上可直接确认录入/编辑/删除，已确认行可去重练。
"""
import os
import re
import sys
import uuid
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)

ROOT = os.path.dirname(os.path.dirname(__file__))
HTML = open(os.path.join(ROOT, "static/index.html"), encoding="utf-8").read()


def _profile(subjects=None):
    r = client.post("/api/profiles", json={
        "name": "管理卡片-" + uuid.uuid4().hex[:6], "grade": "初三",
        "subjects": subjects or ["数学", "语文", "英语", "科学"]})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _draft(profile, text, subject="数学"):
    r = client.post("/api/questions/manual", json={
        "profile": profile, "subject": subject, "question_text": text,
        "student_answer": "错解", "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    return r.json()


def _mk(profile, text, subject="数学"):
    q = _draft(profile, text, subject)
    r = client.post(f"/api/questions/{q['id']}/confirm?profile={profile}", json={
        "question_text": text, "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    return r.json()


def _overview(p):
    return client.get(f"/api/admin/manage/overview?profile={p}").json()


def _list(p, extra=""):
    return client.get(f"/api/admin/manage/questions?profile={p}{extra}").json()


def test_overview_total_counts_drafts_and_confirmed():
    """总量口径：total = confirmed + pending_confirm，不再出现“总量 0、待确认 N”。"""
    p = _profile()
    _mk(p, "已确认题一")
    _mk(p, "已确认题二")
    _draft(p, "待确认草稿")
    ov = _overview(p)
    assert ov["total"] == 3 and ov["confirmed"] == 2 and ov["pending_confirm"] == 1
    assert ov["total"] == ov["confirmed"] + ov["pending_confirm"]
    by_sub = {x["subject"]: x["total"] for x in ov["by_subject"]}
    assert by_sub["数学"] == 3  # 学科数也含草稿，和学科页列表对得上


def test_orphan_subject_drafts_findable_via_pending_card():
    """复现 Tristan 截图：11 道草稿、0 已确认，学科去掉后学科页无入口，
    但管理页“待确认”卡片（scope=pending）能列出这 11 道。"""
    p = _profile(["数学", "语文", "英语", "科学", "物理"])
    for i in range(11):
        _draft(p, f"物理草稿{i}", subject="物理")
    ov = _overview(p)
    assert ov["total"] == 11 and ov["confirmed"] == 0 and ov["pending_confirm"] == 11
    assert ov["due"] == 0 and ov["mastered"] == 0  # 和截图数字一致
    # 家长把物理从孩子学科里去掉：学科导航再无物理入口
    r = client.put(f"/api/profiles/{p}", json={"subjects": ["数学", "语文", "英语", "科学"]})
    assert r.status_code == 200, r.text
    assert "物理" not in client.get(f"/api/subjects?profile={p}").json()["subjects"]
    ov = _overview(p)
    assert ov["total"] == 11 and ov["pending_confirm"] == 11
    assert ov["orphan_subjects"] == [{"subject": "物理", "total": 11}]
    # 管理列表默认仍只含已确认（老行为），待确认卡片走 scope=pending
    assert _list(p)["total"] == 0
    assert _list(p, "&scope=pending")["total"] == 11
    assert _list(p, "&scope=all")["total"] == 11
    assert _list(p, "&scope=pending&subject=物理")["total"] == 11
    assert client.get(f"/api/admin/manage/questions?profile={p}&scope=bogus").status_code == 400


def test_manage_card_filters_due_and_mastered():
    """待复习卡片（due=1）只列到期的已确认题；已掌握卡片只列已掌握的题；
    总量卡片（scope=all）全列。"""
    p = _profile()
    a = _mk(p, "到期题")
    b = _mk(p, "未到期题")
    c = _mk(p, "已掌握题")
    today = date.today().isoformat()
    client.put(f"/api/questions/{a['id']}?profile={p}", json={"next_review_date": today})
    client.put(f"/api/questions/{c['id']}?profile={p}", json={"mastery_status": "mastered"})
    assert _list(p, "&due=1")["total"] == 1
    assert _list(p, "&due=1")["questions"][0]["id"] == a["id"]
    assert _list(p, "&review_status=mastered")["total"] == 1
    assert _list(p, "&review_status=mastered")["questions"][0]["id"] == c["id"]
    assert _list(p, "&scope=all")["total"] == 3
    assert _list(p, "&scope=pending")["total"] == 0


def test_pending_row_can_be_confirmed_from_manage_list():
    """待确认行确认后：pending 减 1、confirmed 加 1、总量不变。"""
    p = _profile()
    d = _draft(p, "待确认草稿")
    assert _overview(p)["pending_confirm"] == 1
    assert d["id"] in {q["id"] for q in _list(p, "&scope=pending")["questions"]}
    r = client.post(f"/api/questions/{d['id']}/confirm?profile={p}", json={
        "question_text": "待确认草稿", "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    ov = _overview(p)
    assert ov["pending_confirm"] == 0 and ov["confirmed"] == 1 and ov["total"] == 1
    assert _list(p)["total"] == 1


def test_manage_cards_clickable_frontend():
    """三个数字卡片点得进去：各带 mgOpenCard 入口；已确认行去重练、
    总量口径说明都在前端；2026-12-05 17:37 Tristan 定：待确认卡片和
    待确认行确认录入已取消。"""
    for key in ("total", "due", "mastered"):
        assert f"onclick=\"mgOpenCard('{key}')\"" in HTML, key
    assert "mgOpenCard('pending')" not in HTML
    assert "function mgConfirmQ(id,btn)" not in HTML
    assert 'id="mg-total-note"' in HTML
    assert 'id="mg-card-filter"' in HTML
    assert "function mgOpenCard(key)" in HTML
    assert "function mgGoReview(id)" in HTML
    assert "p.set('scope','pending')" not in HTML
    assert "p.set('scope','all')" in HTML
    assert "p.set('due','1')" in HTML
    assert "已确认" in HTML and "待确认" in HTML  # 总量口径说明行
