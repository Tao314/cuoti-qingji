"""管理库只含已入库的题（2026-12-05 22:53 Tristan 定，纠正 21:36 口径）。

21:36 旧口径（已废）：管理总览 total = 全部未删除的题，管理列表默认全列，
草稿也是入库题。问题：识别出来的卡没点确认就进了错题库（启动迁移 + 不
过滤，两道口子）。

新口径：识别出来的卡先不进错题库，停在识别结果区等用户核对；用户点
“录入勾选的题”（batch-confirm）确认后，选中的卡才进错题库；没点确认的
卡不进库。管理总览/列表/统计只含已入库（collection_status='collected'）
的题。22:53 之前的旧残留由 init_db 启动迁移一次性改已入库（见
tests/test_confirm_removed_migration.py）。

管理页三张大统计卡已撤（2026-12-05 22:58 Tristan 定）：总量/待复习/
已掌握大卡、mgOpenCard 点进筛选、“正在看”重复行一起去掉；统计信息只留
复习状态那一组和“共 X 道”那一行；学科筛选移到孩子选择同一行。
"""
import os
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


def test_overview_counts_only_collected():
    """总览：total=已入库的题，不再含未确认的草稿；学科数也只含已入库的。"""
    p = _profile()
    _mk(p, "已确认题一")
    _mk(p, "已确认题二")
    _draft(p, "草稿题")
    ov = _overview(p)
    assert ov["total"] == 2
    assert "confirmed" not in ov and "pending_confirm" not in ov
    by_sub = {x["subject"]: x["total"] for x in ov["by_subject"]}
    assert by_sub["数学"] == 2
    assert ov["due"] == 0


def test_orphan_subject_collected_findable_in_manage_list():
    """学科去掉后学科页无入口，但管理页默认列表就能列出已入库的孤儿题。"""
    p = _profile(["数学", "语文", "英语", "科学", "物理"])
    for i in range(11):
        _mk(p, f"物理题{i}", subject="物理")
    ov = _overview(p)
    assert ov["total"] == 11
    assert "confirmed" not in ov and "pending_confirm" not in ov
    assert ov["due"] == 0 and ov["mastered"] == 0
    # 家长把物理从孩子学科里去掉：学科导航再无物理入口
    r = client.put(f"/api/profiles/{p}", json={"subjects": ["数学", "语文", "英语", "科学"]})
    assert r.status_code == 200, r.text
    assert "物理" not in client.get(f"/api/subjects?profile={p}").json()["subjects"]
    ov = _overview(p)
    assert ov["total"] == 11
    assert ov["orphan_subjects"] == [{"subject": "物理", "total": 11}]
    # 管理列表默认全列已入库的；scope 参数保留兼容
    assert _list(p)["total"] == 11
    assert _list(p, "&scope=pending")["total"] == 11
    assert _list(p, "&scope=all")["total"] == 11
    assert _list(p, "&scope=pending&subject=物理")["total"] == 11
    assert client.get(f"/api/admin/manage/questions?profile={p}&scope=bogus").status_code == 400


def test_manage_card_filters_due_and_mastered():
    """待复习卡片（due=1）只列到期的题；已掌握卡片只列已掌握的题；
    总量卡片（scope=all）全列已入库的；默认列表全列已入库的。"""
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


def test_draft_not_in_library_until_confirm():
    """没点确认的草稿不在管理库里；走一次 /confirm 后才进库，总量跟着变。"""
    p = _profile()
    d = _draft(p, "草稿题")
    assert d["id"] not in {q["id"] for q in _list(p)["questions"]}
    assert _list(p)["total"] == 0
    assert _overview(p)["total"] == 0
    r = client.post(f"/api/questions/{d['id']}/confirm?profile={p}", json={
        "question_text": "草稿题", "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    ov = _overview(p)
    assert ov["total"] == 1
    assert "confirmed" not in ov and "pending_confirm" not in ov
    assert _list(p)["total"] == 1
    # 再走一次 /confirm 只是幂等更新字段，总量不变、仍在列表里
    r = client.post(f"/api/questions/{d['id']}/confirm?profile={p}", json={
        "question_text": "草稿题", "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    assert _overview(p)["total"] == 1
    assert _list(p)["total"] == 1


def test_manage_page_has_no_big_stat_cards():
    """三张大统计卡已撤（2026-12-05 22:58 Tristan 定）：总量/待复习/已掌握
    大卡、mgOpenCard 点进筛选、“正在看”重复行一起去掉；统计信息只留
    复习状态那一组和“共 X 道”那一行；学科筛选移到孩子选择同一行；
    设置中心错题管理入口与管理页返回设置按钮一起去掉。"""
    assert 'id="mg-total"' not in HTML
    assert 'id="mg-due"' not in HTML
    assert 'id="mg-mastered"' not in HTML
    assert "mgOpenCard" not in HTML
    assert 'id="mg-profile-note"' not in HTML
    assert "正在看：" not in HTML  # “正在看：彤彤（初三）”重复行已去掉（注释里“正在看的孩子”不算）
    assert 'id="mg-total-note"' in HTML  # “共 X 道”那一行留着
    assert 'id="mg-status-line"' in HTML  # 复习状态那一组留着
    assert 'id="mg-stats"' not in HTML  # “基础统计”卡已撤（2026-12-05 23:11）
    assert "基础统计" not in HTML
    assert 'id="mg-list"' in HTML
    # 学科筛选在上面孩子选择同一行，不在下面搜索区
    assert HTML.index('id="mg-subj"') < HTML.index("搜索、筛选、排序")
    assert HTML.index('id="mg-profile"') < HTML.index('id="mg-subj"')
    # 清理总结段误建卡入口在
    assert "mgCleanupSummaryCards" in HTML and "清理总结段误建卡" in HTML
    # 设置中心错题管理入口已撤（主菜单是唯一入口）；管理页返回设置按钮已撤
    assert '<span>错题管理</span><button' not in HTML
    assert HTML.count("返回设置菜单") == 1  # 只剩设置子页自己的返回按钮
    assert "function mgGoReview(id)" in HTML
    assert "mgGoReview(${q.id})" in HTML  # 去重练无条件渲染
