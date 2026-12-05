"""总结段坏卡进库 + 识别后点确认才入库（2026-12-05 Tristan 报/定）。

坏卡进库：AI 末尾总结段被建成卡进了错题库。修法：解析先修好（见
test_paper_summary_stop.py）；启动迁移不把题干是总结段的卡置为已入库
（见 test_confirm_removed_migration.py）；已经入库的坏卡走清理入口清掉
（本文件：GET 清单 + POST 清理，只删坏卡，好题不动）。

点确认才入库（2026-12-05 22:53 Tristan 定，纠正 21:36 口径）：识别出来
的卡先不进错题库，停在识别结果区等用户核对；用户点“录入勾选的题”
（/api/questions/batch-confirm）确认后，选中的卡才进错题库；没点确认的
卡不进库。管理总览/列表只含已入库的题。
"""
import os
import sys
import tempfile
import uuid
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)

SUMMARY_1 = "**最终统计**：共生成 **20** 张题卡（卡号1-20），其中做错 12 张。"
SUMMARY_2 = "**题目数量核对**：图片包含4个大题，总计 **20** 题。"
GOOD = "好题 2(x+3)=14"


def _profile():
    r = client.post("/api/profiles", json={
        "name": "清理测试-" + uuid.uuid4().hex[:6], "grade": "初三",
        "subjects": ["数学", "语文"]})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _mk(profile, text, subject="数学"):
    r = client.post("/api/questions/manual", json={
        "profile": profile, "subject": subject, "question_text": text,
        "student_answer": "错解", "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    q = r.json()
    r = client.post(f"/api/questions/{q['id']}/confirm?profile={profile}", json={
        "question_text": text, "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    return r.json()


def _draft(profile, text, subject="数学"):
    r = client.post("/api/questions/manual", json={
        "profile": profile, "subject": subject, "question_text": text,
        "student_answer": "错解", "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    return r.json()


def test_cleanup_lists_and_deletes_only_summary_cards():
    p = _profile()
    good = _mk(p, GOOD)
    _mk(p, SUMMARY_1)
    _mk(p, SUMMARY_2)
    r = client.get(f"/api/admin/manage/summary-cards?profile={p}")
    assert r.status_code == 200, r.text
    assert r.json()["total"] == 2
    assert {c["id"] for c in r.json()["cards"]} != {good["id"]}
    # 清理后坏卡没了，好题还在管理库里
    r = client.post("/api/admin/manage/cleanup-summary-cards", json={"profile": str(p)})
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] == 2
    assert client.get(f"/api/admin/manage/summary-cards?profile={p}").json()["total"] == 0
    lst = client.get(f"/api/admin/manage/questions?profile={p}").json()
    assert lst["total"] == 1 and lst["questions"][0]["id"] == good["id"]
    assert client.get(f"/api/admin/manage/overview?profile={p}").json()["total"] == 1


def test_cleanup_empty_when_no_summary_cards():
    p = _profile()
    _mk(p, GOOD)
    assert client.get(f"/api/admin/manage/summary-cards?profile={p}").json()["total"] == 0
    r = client.post("/api/admin/manage/cleanup-summary-cards", json={"profile": str(p)})
    assert r.status_code == 200 and r.json()["deleted"] == 0


def test_unconfirmed_draft_not_in_manage_until_batch_confirm():
    """识别卡（草稿）没点确认不进错题库：总览/列表都不含它；点
    “录入勾选的题”（batch-confirm）后才进库。"""
    p = _profile()
    d = _draft(p, "待确认题 5(x+1)=11")
    assert client.get(f"/api/admin/manage/overview?profile={p}").json()["total"] == 0
    assert client.get(f"/api/admin/manage/questions?profile={p}").json()["total"] == 0
    # 没点确认前，题在识别结果区（学科页 /api/questions 仍列出草稿，等核对）
    assert d["id"] in {q["id"] for q in client.get(f"/api/questions?profile={p}").json()}
    r = client.post("/api/questions/batch-confirm", json={
        "profile": p, "items": [{"id": d["id"], "question_text": "待确认题 5(x+1)=11",
                                 "student_answer": "错解", "correct_answer": "正解",
                                 "knowledge_points": ["去括号"], "solution_steps": ["步骤一"]}]})
    assert r.status_code == 200, r.text
    assert r.json()["confirmed"] == [d["id"]]
    assert client.get(f"/api/admin/manage/overview?profile={p}").json()["total"] == 1
    lst = client.get(f"/api/admin/manage/questions?profile={p}").json()
    assert lst["total"] == 1 and lst["questions"][0]["id"] == d["id"]


def test_insert_paper_card_skips_summary_item():
    """入库守卫：_insert_paper_card 遇题干是总结段的卡返回 None、不建行；
    正常卡照常建。临时库，不碰共享测试库。"""
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    old = appmod.DB_PATH
    appmod.DB_PATH = Path(tmp.name)
    try:
        appmod.init_db()
        with appmod.conn() as c:
            cur = c.execute(
                "INSERT INTO profiles (name, grade, subjects) VALUES (?,?,?)",
                ("守卫孩子", "初三", '["数学"]'))
            pid = cur.lastrowid
            prof = {"id": pid, "grade": "初三"}
            sub = Path(tempfile.mkdtemp())
            bad = _insert(c, prof, pid, sub, SUMMARY_1)
            assert bad is None
            good = _insert(c, prof, pid, sub, GOOD)
            assert good is not None and good["id"]
            n = c.execute("SELECT COUNT(*) FROM questions").fetchone()[0]
            assert n == 1
    finally:
        appmod.DB_PATH = old
        os.unlink(tmp.name)


def _insert(c, prof, pid, sub, text):
    return appmod._insert_paper_card(
        c, prof, pid, "数学", sub, "page.jpg", "1/page.jpg", "ok",
        {"card_no": "1", "question_text": text, "student_answer": "错解",
         "correct_answer": "正解", "is_wrong": True, "explanation": "",
         "topic_knowledge_points": [], "error_reason": "", "knowledge_points": []},
        "")
