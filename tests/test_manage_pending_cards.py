"""管理页已确认概念去掉（2026-12-05 21:36/21:38 Tristan 定）。

旧口径（已废）：管理总览 total = confirmed + pending_confirm，管理列表默认
只含已确认题，草稿要走 scope=pending 找，草稿不能进复习。Tristan 截图
“共 14 道，其中已确认 4 道”就是这套口径的产物。

新口径：总量=全部未删除的题，不再分确认没确认；管理列表默认全列；
草稿（有题干的）已是入库题，能进复习、能批量改；总览不再返回
confirmed / pending_confirm；前端不再显示“其中已确认 X 道”，
管理行上的“去重练”不再按确认状态隐藏。旧版残留由 init_db 启动迁移
一次性改已入库（见 tests/test_confirm_removed_migration.py）。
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


def test_overview_no_confirmed_split():
    """总览：total=全部未删除的题，不再返回 confirmed / pending_confirm；
    学科数也含草稿；草稿给定复习日后进待复习、进今日复习。"""
    p = _profile()
    _mk(p, "已确认题一")
    _mk(p, "已确认题二")
    d = _draft(p, "草稿题")
    ov = _overview(p)
    assert ov["total"] == 3
    assert "confirmed" not in ov and "pending_confirm" not in ov
    by_sub = {x["subject"]: x["total"] for x in ov["by_subject"]}
    assert by_sub["数学"] == 3  # 学科数也含草稿，和学科页列表对得上
    assert ov["due"] == 0
    today = date.today().isoformat()
    r = client.put(f"/api/questions/{d['id']}?profile={p}", json={"next_review_date": today})
    assert r.status_code == 200, r.text
    assert _overview(p)["due"] == 1
    today_ids = {q["id"] for q in client.get(f"/api/today?profile={p}").json()["questions"]}
    assert d["id"] in today_ids


def test_orphan_subject_drafts_findable_in_manage_list():
    """复现 Tristan 截图的场景：11 道草稿、0 已确认，学科去掉后学科页无入口，
    但管理页默认列表就能列出这 11 道，不用再走 scope=pending。"""
    p = _profile(["数学", "语文", "英语", "科学", "物理"])
    for i in range(11):
        _draft(p, f"物理草稿{i}", subject="物理")
    ov = _overview(p)
    assert ov["total"] == 11
    assert "confirmed" not in ov and "pending_confirm" not in ov
    assert ov["due"] == 0 and ov["mastered"] == 0  # 和截图数字一致
    # 家长把物理从孩子学科里去掉：学科导航再无物理入口
    r = client.put(f"/api/profiles/{p}", json={"subjects": ["数学", "语文", "英语", "科学"]})
    assert r.status_code == 200, r.text
    assert "物理" not in client.get(f"/api/subjects?profile={p}").json()["subjects"]
    ov = _overview(p)
    assert ov["total"] == 11
    assert ov["orphan_subjects"] == [{"subject": "物理", "total": 11}]
    # 管理列表默认全列；scope 参数保留兼容，不再按确认状态过滤
    assert _list(p)["total"] == 11
    assert _list(p, "&scope=pending")["total"] == 11
    assert _list(p, "&scope=all")["total"] == 11
    assert _list(p, "&scope=pending&subject=物理")["total"] == 11
    assert client.get(f"/api/admin/manage/questions?profile={p}&scope=bogus").status_code == 400


def test_manage_card_filters_due_and_mastered():
    """待复习卡片（due=1）只列到期的题；已掌握卡片只列已掌握的题；
    总量卡片（scope=all）全列；默认列表全列。"""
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
    assert _list(p, "&scope=pending")["total"] == 3
    assert _list(p)["total"] == 3


def test_draft_row_already_in_library_and_confirm_is_idempotent():
    """草稿行本来就在管理库里；再走一次 /confirm 只是幂等更新字段，
    总量不变、仍在列表里。"""
    p = _profile()
    d = _draft(p, "草稿题")
    assert d["id"] in {q["id"] for q in _list(p)["questions"]}
    r = client.post(f"/api/questions/{d['id']}/confirm?profile={p}", json={
        "question_text": "草稿题", "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    ov = _overview(p)
    assert ov["total"] == 1
    assert "confirmed" not in ov and "pending_confirm" not in ov
    assert _list(p)["total"] == 1


def test_manage_cards_clickable_frontend():
    """三个数字卡片点得进去：各带 mgOpenCard 入口；管理行去重练不再按确认
    状态隐藏；总量说明行不再写“其中已确认 X 道”。"""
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
    assert "其中已确认" not in HTML  # 管理页总量行不再分确认没确认
    assert "mgGoReview(${q.id})" in HTML  # 去重练无条件渲染
