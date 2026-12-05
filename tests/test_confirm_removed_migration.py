"""旧版待确认残留改已入库（2026-12-05 21:36/21:38 Tristan 定）。

根因：2026-12-05 17:37 的简化只拆了确认的“拦截”（缺字段不再 400），
没拆确认的“状态流转”——识别/文本录入/直接上传建卡时仍写
recognition_status='draft' + collection_status='pending_collected'，
只有点录入（/confirm / /batch-confirm）才翻成已确认/已收录。
没点过录入的卡就一直留在“未确认”，管理页“共 14 道，其中已确认 4 道”
就是这么来的；管理总览、列表、统计、复习入口又都按确认状态过滤，
这 10 道题在管理页看不到、进不了复习。

修法：init_db 启动迁移一次性把有题干的旧残留行置为已入库、可复习
（不删题）；管理/统计/复习入口不再按确认状态过滤。
迁移测试用临时库（monkeypatch DB_PATH），不碰共享测试库。
"""
import os
import sys
import tempfile
import uuid
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)

TOMORROW = (date.today() + timedelta(days=1)).isoformat()


def _profile():
    r = client.post("/api/profiles", json={
        "name": "迁移测试-" + uuid.uuid4().hex[:6], "grade": "初三",
        "subjects": ["数学", "语文"]})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _draft(profile, text="草稿题干"):
    r = client.post("/api/questions/manual", json={
        "profile": profile, "subject": "数学", "question_text": text,
        "student_answer": "错解", "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    return r.json()


def _legacy_db():
    """临时库 + 一个孩子 + 按旧版残留状态直接插行，返回 (db_path, profile_id)。"""
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    old = appmod.DB_PATH
    appmod.DB_PATH = Path(tmp.name)
    try:
        appmod.init_db()
        with appmod.conn() as c:
            cur = c.execute(
                "INSERT INTO profiles (name, grade, subjects) VALUES (?,?,?)",
                ("迁移孩子", "初三", '["数学", "语文"]'))
            pid = cur.lastrowid
        return tmp.name, pid
    finally:
        appmod.DB_PATH = old


def _insert_legacy(db_path, pid, text, status="draft", collection="pending_collected",
                   correct="正解", next_date=None, created_at="2026-12-05 12:00:00"):
    # 默认 created_at 在 22:53 截止之前：这批是 21:36 口径要转的旧残留；
    # 22:53 之后建的行是新流程的待确认卡，启动迁移不再替它们入库。
    old = appmod.DB_PATH
    appmod.DB_PATH = Path(db_path)
    try:
        with appmod.conn() as c:
            cur = c.execute(
                """INSERT INTO questions (profile_id, subject, question_text,
                     student_answer, correct_answer, recognition_status,
                     collection_status, next_review_date, parent_reviewed,
                     confirmed_answer, answer_status, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (pid, "数学", text, "错解", correct, status, collection,
                 next_date, 0, "", "uncertain", created_at))
            return cur.lastrowid
    finally:
        appmod.DB_PATH = old


def _row(qid, db_path):
    old = appmod.DB_PATH
    appmod.DB_PATH = Path(db_path)
    try:
        with appmod.conn() as c:
            return dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
    finally:
        appmod.DB_PATH = old


def test_migration_converts_legacy_unconfirmed_to_collected():
    """有题干的旧残留（draft / failed / 确认了但未收录）→ 已入库、可复习；
    下次复习日默认明天（已有值不动）；答案状态跟着正确答案走。"""
    db_path, pid = _legacy_db()
    try:
        d = _insert_legacy(db_path, pid, "旧草稿题 2(x+3)=14")
        f = _insert_legacy(db_path, pid, "旧失败题 3(x+1)=12", status="failed")
        pc = _insert_legacy(db_path, pid, "确认未收录题 4(x+2)=10", status="confirmed")
        keep = _insert_legacy(db_path, pid, "已有日期题 5(x+1)=11", next_date="2026-12-20")
        old = appmod.DB_PATH
        appmod.DB_PATH = Path(db_path)
        try:
            appmod.init_db()
            appmod.init_db()  # 幂等：跑两遍结果一样
        finally:
            appmod.DB_PATH = old
        for qid in (d, f, pc, keep):
            r = _row(qid, db_path)
            assert r["recognition_status"] == "confirmed", r
            assert r["collection_status"] == "collected", r
            assert r["parent_reviewed"] == 1, r
            assert r["interval_stage"] == 0, r
            assert r["needs_review"] == 0, r
            assert r["confirmed_answer"] == "正解", r
            assert r["answer_status"] == "confident", r
        assert _row(d, db_path)["next_review_date"] == TOMORROW
        assert _row(f, db_path)["next_review_date"] == TOMORROW
        assert _row(keep, db_path)["next_review_date"] == "2026-12-20"
    finally:
        os.unlink(db_path)


def test_migration_skips_summary_cards():
    """题干是总结/统计段的坏卡不转已入库（2026-12-05 Tristan 报）：仍是草稿，
    等清理入口删，不进错题库。"""
    db_path, pid = _legacy_db()
    try:
        s1 = _insert_legacy(db_path, pid, "**最终统计**：共生成 **20** 张题卡（卡号1-20）")
        s2 = _insert_legacy(db_path, pid, "**题目数量核对**：图片包含4个大题，总计 **20** 题。")
        good = _insert_legacy(db_path, pid, "旧草稿题 2(x+3)=14")
        old = appmod.DB_PATH
        appmod.DB_PATH = Path(db_path)
        try:
            appmod.init_db()
        finally:
            appmod.DB_PATH = old
        for qid in (s1, s2):
            r = _row(qid, db_path)
            assert r["recognition_status"] == "draft", r
            assert r["collection_status"] == "pending_collected", r
        r = _row(good, db_path)
        assert r["recognition_status"] == "confirmed" and r["collection_status"] == "collected"
    finally:
        os.unlink(db_path)


def test_migration_skips_post_cutoff_drafts():
    """22:53 之后建的待确认卡是新流程（识别后点确认才入库），启动迁移不再
    替它们入库：仍是草稿，等用户点“录入勾选的题”。"""
    db_path, pid = _legacy_db()
    try:
        new = _insert_legacy(db_path, pid, "新流程草稿题 6(x+1)=12",
                             created_at="2026-12-05 23:30:00")
        old = appmod.DB_PATH
        appmod.DB_PATH = Path(db_path)
        try:
            appmod.init_db()
            appmod.init_db()  # 幂等：跑两遍还是草稿
        finally:
            appmod.DB_PATH = old
        r = _row(new, db_path)
        assert r["recognition_status"] == "draft", r
        assert r["collection_status"] == "pending_collected", r
    finally:
        os.unlink(db_path)


def test_migration_skips_empty_text_and_mastered():
    """空题干的行不动（仍是草稿，走一键清理空题删）；已掌握的行不动阶段。"""
    db_path, pid = _legacy_db()
    try:
        empty = _insert_legacy(db_path, pid, "   ")
        m = _insert_legacy(db_path, pid, "已掌握题 6(x+1)=12", status="confirmed",
                           collection="collected")
        old = appmod.DB_PATH
        appmod.DB_PATH = Path(db_path)
        try:
            with appmod.conn() as c:
                c.execute("UPDATE questions SET mastery_status='mastered',"
                          " interval_stage=6 WHERE id=?", (m,))
            appmod.init_db()
        finally:
            appmod.DB_PATH = old
        r = _row(empty, db_path)
        assert r["recognition_status"] == "draft" and r["collection_status"] == "pending_collected"
        r = _row(m, db_path)
        assert r["mastery_status"] == "mastered" and r["interval_stage"] == 6
    finally:
        os.unlink(db_path)


def test_stats_counts_draft_and_draft_can_be_reviewed():
    """统计不再按确认状态过滤；没确认的草稿给定复习日后能进今日复习、
    能提交复习结果（apply_review_result 不再拦）。"""
    p = _profile()
    d = _draft(p, "统计草稿题 7(x+2)=16")
    st = client.get(f"/api/stats?profile={p}").json()
    assert st["total"] == 1
    assert st["by_subject"][0]["total"] == 1
    today = date.today().isoformat()
    r = client.put(f"/api/questions/{d['id']}?profile={p}", json={"next_review_date": today})
    assert r.status_code == 200, r.text
    assert _today_ids(p, d["id"])
    r = client.post("/api/reviews", json={
        "question_id": d["id"], "profile": p, "result": "correct",
        "idempotency_key": "mig-" + uuid.uuid4().hex[:8]})
    assert r.status_code == 200, r.text


def _today_ids(profile, qid):
    today = {q["id"] for q in client.get(f"/api/today?profile={profile}").json()["questions"]}
    return qid in today
