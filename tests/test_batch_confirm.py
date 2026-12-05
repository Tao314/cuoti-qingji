"""串行扫查修卡顿（2026-12-04）：批量确认 + PDF 并行识别 + 前端并行取数。

扫查出的串行逐个调接口处：
- 确认勾选 / 一键全部录入：逐道 POST 单条 /confirm → 一次调批量确认
  POST /api/questions/batch-confirm（复用单条确认逻辑，失败一道只记
  failed、不影响其他道）。
- 多图上传：逐张串行传 + 每张歇 2 秒 → 两路并行传（上限 2）。
- PDF 上传：逐页串行识别 → 两路并行认（上限 2，保序）。
- 首页/学科页/重练页：两个独立 GET 串行 → Promise.all 一次并行。
- AI 分析回填 Worker：故意单线程串行（LLM 限流），不动。
- 重练提交：一次只答一道题，单请求，本来就不串行，不动。
"""
import asyncio
import io
import os
import re
import subprocess
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
import llm as llm_mod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)
ROOT = os.path.dirname(os.path.dirname(__file__))
SRC = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()


def _clean(profile):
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


def _draft(profile=1, text="2(x+3)=14，x=?"):
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": "数学", "question_text": text,
                          "student_answer": "2x+3=14", "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    return r.json()


def _item(q, text="2(x+3)=14，x=?"):
    return {"id": q["id"], "question_text": text, "student_answer": "2x+3=14",
            "correct_answer": "x=4", "knowledge_points": ["去括号"],
            "solution_steps": ["2x+6=14", "2x=8", "x=4"]}


def _status(qid, profile=1):
    return client.get(f"/api/questions/{qid}?profile={profile}").json()


# ---------- 批量确认 ----------
def test_batch_confirm_confirms_all_in_one_request():
    """一次请求确认 3 道：都变 confirmed、明天下次复习、分析任务已建。"""
    _clean(1)
    qs = [_draft(1, f"题{i}") for i in range(3)]
    r = client.post("/api/questions/batch-confirm",
                    json={"profile": 1, "items": [_item(q, f"题{i}") for i, q in enumerate(qs)]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["confirmed"] == [q["id"] for q in qs]
    assert body["failed"] == []
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    for q in qs:
        got = _status(q["id"])
        assert got["recognition_status"] == "confirmed"
        assert got["next_review_date"] == tomorrow
        tasks = client.get(f"/api/analysis/tasks?question_id={q['id']}").json()
        assert len(tasks) == 1


def test_batch_confirm_partial_failure_keeps_others():
    """2026-12-05 17:37 Tristan 定：没题干不再拦入库——三道都确认，
    failed 为空；跨档案、已掌握等仍逐道失败，不整批回滚。"""
    _clean(1)
    qs = [_draft(1, f"题{i}") for i in range(3)]
    items = [_item(q, f"题{i}") for i, q in enumerate(qs)]
    items[1]["question_text"] = "   "
    r = client.post("/api/questions/batch-confirm", json={"profile": 1, "items": items})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["confirmed"] == [q["id"] for q in qs]
    assert body["failed"] == []
    assert _status(qs[1]["id"])["recognition_status"] == "confirmed"


def test_batch_confirm_wrong_profile_fails_per_item():
    """跨档案的题逐道失败，不确认、不抛整批 400。"""
    _clean(1)
    _clean(2)
    q = _draft(1, "别家孩子的题")
    r = client.post("/api/questions/batch-confirm",
                    json={"profile": 2, "items": [_item(q, "别家孩子的题")]})
    assert r.status_code == 200, r.text
    assert r.json()["confirmed"] == []
    assert len(r.json()["failed"]) == 1
    assert _status(q["id"])["recognition_status"] in ("draft", "failed")


def test_batch_confirm_empty_and_too_many():
    _clean(1)
    assert client.post("/api/questions/batch-confirm",
                       json={"profile": 1, "items": []}).status_code == 400
    big = [{"id": 1, "question_text": "x", "correct_answer": "y"}] * 201
    assert client.post("/api/questions/batch-confirm",
                       json={"profile": 1, "items": big}).status_code == 400


def test_batch_confirm_single_confirm_unchanged():
    """2026-12-05 17:37 Tristan 定：错题卡不需要待确认，录入直接入库，
    没题干也不再拦（进库后在错题管理里编辑补）；确认后仍进复习。"""
    _clean(1)
    q = _draft(1, "单条确认")
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=1",
                    json={"question_text": " ", "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    assert _status(q["id"])["recognition_status"] == "confirmed"
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=1",
                    json={"question_text": "单条确认", "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    assert _status(q["id"])["recognition_status"] == "confirmed"


# ---------- PDF 并行识别 ----------
def _pdf_bytes(n_pages=4):
    import pymupdf
    doc = pymupdf.open()
    for _ in range(n_pages):
        page = doc.new_page(width=200, height=200)
        page.insert_text((20, 100), "2(x+3)=14")
    return doc.tobytes()


def test_pdf_pages_recognized_in_parallel_capped_at_2(monkeypatch):
    """4 页 PDF 两路并行认：最大并发正好 2，卡片顺序仍按页码。"""
    _clean(1)
    state = {"cur": 0, "max": 0}

    async def _slow_fake(*a, **k):
        state["cur"] += 1
        state["max"] = max(state["max"], state["cur"])
        try:
            await asyncio.sleep(0.4)
        finally:
            state["cur"] -= 1
        return {"question_text": "2(x+3)=14，x=?", "student_answer": "2x+3=14",
                "correct_answer": "x=4", "is_wrong": True, "knowledge_points": [],
                "solution_steps": [], "error_reason": "", "options": []}

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _slow_fake)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.pdf", _pdf_bytes(4), "application/pdf")})
    assert r.status_code == 200, r.text
    ds = r.json()["questions"]
    assert len(ds) == 4
    assert len({d["original_image"] for d in ds}) == 4  # 每页一张图，顺序即页码
    assert state["max"] == 2, f"PDF 并行识别最大并发应为 2，实测 {state['max']}"


# ---------- 前端：串行点已改批量/并行 ----------
def test_frontend_serial_loops_replaced():
    # 确认勾选：最新值 5 路并行拉 + 一次批量确认，不再逐道 GET+POST
    assert "mapCapped(checked" in SRC
    assert "api('/api/questions/batch-confirm'" in SRC
    assert "for(const id of checked){ try{ const r=await confirmOne(id)" not in SRC
    # 批量确认（2026-12-05：一键全部录入随旧学科页工具栏一起撤了，批量确认
    # 只走本批视图的 confirmSelected）：一次批量确认
    fn = SRC[SRC.index("async function confirmSelected"):]
    fn = fn[:fn.index("async function loadVersion")]
    assert "api('/api/questions/batch-confirm'" in fn
    assert "await api(`/api/questions/${q.id}/confirm" not in fn
    assert "confirmAllUnconfirmed" not in SRC
    # 多图上传：两路并行，上限 2；2 秒节流已删
    up = SRC[SRC.index("async function upload()"):]
    up = up[:up.index("// 直接录入两条线")]
    assert "Promise.all([uploadOne(),uploadOne()])" in up
    assert "歇 2 秒再发下一个" not in up
    # 首页就是错题录入页，不再拉 stats/today；学科页仍一次并行取
    # （2026-12-04 修“学科页没了”：stats/today 各带 catch，任一挂了也不把
    # 学科页入口一起带走，并行一次取不变）；重练页 2026-12-05 23:41 起不再拉
    # overview（到期总览去掉，只拉 session），overview 只剩 finishReview
    # 结束时取一次已完成数。
    _home = SRC[SRC.index("async function loadHome"):SRC.index("async function loadSubject")]
    assert "/api/stats" not in _home and "/api/today" not in _home
    assert "Promise.all([api(`/api/stats?profile=${pid}`),api(`/api/questions?profile=${pid}&subject=" in SRC
    assert "Promise.all([api(`/api/review/overview?profile=${pid}`)" not in SRC
    assert "/api/review/overview?profile=${pid}" in SRC


def test_frontend_smoke_passes():
    r = subprocess.run(["node", "tests/frontend_smoke.js", "static/index.html"],
                       cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "FRONTEND_SMOKE_PASS" in r.stdout
