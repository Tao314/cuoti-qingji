"""草稿展示顺序（2026-12-05 Tristan 定：卡片展示按 AI 给的顺序）：
GET /api/questions?sort=drafts_asc —— 草稿（未确认）段在前按 id ASC
（建卡顺序 = AI 返回顺序），已确认段在后保持默认倒序；分界口径与
_PENDING_SQL 一致。默认排序、管理页排序一概不动；解析/入库/判题不动。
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
        "name": "草稿排序-" + uuid.uuid4().hex[:6], "grade": "初三",
        "subjects": ["数学", "语文"]})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _mk(profile, text):
    r = client.post("/api/questions/manual", json={
        "profile": profile, "subject": "数学", "question_text": text,
        "student_answer": "错解", "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    q = r.json()
    r = client.post(f"/api/questions/{q['id']}/confirm?profile={profile}", json={
        "question_text": text, "student_answer": "错解", "correct_answer": "正解",
        "solution_steps": ["步骤一"]})
    # 注意：确认时不带 error_type——错因分类是全站共用（删分类按名字全局计数），
    # 带了会污染后跑的 test_error_types；本题只测排序，不需要错因。
    assert r.status_code == 200, r.text
    return r.json()


def _draft(profile, text):
    r = client.post("/api/questions/manual", json={
        "profile": profile, "subject": "数学", "question_text": text,
        "student_answer": "错解", "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    return r.json()


def _ids(rows):
    return [q["id"] for q in rows]


def test_drafts_asc_same_batch_drafts_in_ai_order_confirmed_still_desc():
    p = _profile()
    # 先建 3 道已确认（id 递增），再建同批 3 张草稿（id 递增 = AI 返回顺序）
    c = [_mk(p, f"已确认题{i} 2(x+3)=14") for i in (1, 2, 3)]
    d = [_draft(p, f"同批草稿题{i} 3(x+1)=12") for i in (1, 2, 3)]
    base = f"/api/questions?profile={p}&subject=数学"
    # 默认：全量倒序，同批草稿 3、2、1 倒着排（本次修的 bug 现象）
    assert _ids(client.get(base).json()) == [d[2]["id"], d[1]["id"], d[0]["id"],
                                             c[2]["id"], c[1]["id"], c[0]["id"]]
    # drafts_asc：草稿段正序 1、2、3，已确认段仍倒序
    assert _ids(client.get(base + "&sort=drafts_asc").json()) == [
        d[0]["id"], d[1]["id"], d[2]["id"], c[2]["id"], c[1]["id"], c[0]["id"]]
    # sort=earliest 是纯正序（全量都翻过来），与 drafts_asc 不是一回事
    assert _ids(client.get(base + "&sort=earliest").json()) == [
        c[0]["id"], c[1]["id"], c[2]["id"], d[0]["id"], d[1]["id"], d[2]["id"]]
    # 非法 sort 仍 400
    assert client.get(base + "&sort=bogus").status_code == 400


def test_drafts_asc_pagination_and_manage_includes_drafts():
    p = _profile()
    c = [_mk(p, f"已确认题{i} 2(x+3)=14") for i in (1, 2, 3)]
    d = [_draft(p, f"同批草稿题{i} 3(x+1)=12") for i in (1, 2, 3)]
    base = f"/api/questions?profile={p}&subject=数学"
    # 分页在分段排序之后算：前两条就是同批草稿的第 1、2 张
    assert _ids(client.get(base + "&sort=drafts_asc&limit=2").json()) == [
        d[0]["id"], d[1]["id"]]
    # 管理页：默认倒序、草稿也是入库题、全列（2026-12-05 已确认概念去掉）
    mg = client.get(f"/api/admin/manage/questions?profile={p}").json()
    assert mg["total"] == 6
    assert _ids(mg["questions"]) == [d[2]["id"], d[1]["id"], d[0]["id"],
                                     c[2]["id"], c[1]["id"], c[0]["id"]]
    assert _ids(client.get(
        f"/api/admin/manage/questions?profile={p}&sort=earliest"
    ).json()["questions"]) == [c[0]["id"], c[1]["id"], c[2]["id"],
                              d[0]["id"], d[1]["id"], d[2]["id"]]


def test_loadsubject_carries_drafts_asc_only():
    html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                             "static", "index.html"), encoding="utf-8").read()
    # 学科页 loadSubject 是唯一拉 /api/questions 列表的地方，带 drafts_asc
    assert ("/api/questions?profile=${pid}&subject=${encodeURIComponent(sub)}"
            "&sort=drafts_asc") in html
    assert html.count("/api/questions?profile=${pid}&subject=") == 1
    # 管理页仍走自己的接口，不带这个参数
    assert "/api/admin/manage/questions" in html
