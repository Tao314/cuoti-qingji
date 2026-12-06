"""收集缺口修补回归（2026-12-03 Tristan 定，先修收集再做重练）：
1. P0 空文本切片卡找不回来：/api/questions 与待审校队列要返回空文本卡；
   首页/草稿区刷新后也能加载草稿（前端 loadSubject 按当前学科重拉），不只在上传响应里渲染。
2. P0 Word 导入断：Word 文本卡（original_image=''）点“识别错题”不再必 400，
   走纯文本识别；正确答案/错因/知识点全空时确认能走，带手填提示，不静默 400。
3. P1 PDF 识别失败页面不丢图：某页识别失败时该页留 failed 卡、页图还在，
   卡上可重试识别；整份 PDF 都失败也不丢页图。
4. P1 确认后进今日复习：确认后立即进复习，不卡在分析补步骤成功上
   （候选池 + 场次内作答 strict 关口都不再要求 analysis_status='success'）。
_llm 层全部 mock，不联网、不用真 Key。
"""
import asyncio
import io
import os
import sys
from pathlib import Path

from PIL import Image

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


def _clean(profile):
    with appmod.conn() as c:
        qids = [r[0] for r in c.execute("SELECT id FROM questions WHERE profile_id=?", (profile,))]
        for qid in qids:
            for tbl in ("question_knowledge_points", "ai_tasks", "reviews",
                        "ai_qa", "admin_reviews", "attachments"):
                c.execute(f"DELETE FROM {tbl} WHERE question_id=?", (qid,))
            c.execute("DELETE FROM question_relations WHERE question_id=? OR related_question_id=?", (qid, qid))
        c.execute("DELETE FROM questions WHERE variant_of IN (SELECT id FROM questions WHERE profile_id=?)", (profile,))
        c.execute("DELETE FROM questions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM review_sessions WHERE profile_id=?", (profile,))


def _img_bytes():
    b = io.BytesIO()
    Image.frombytes("RGB", (1000, 1000), os.urandom(1000 * 1000 * 3)).save(b, "JPEG")
    return b.getvalue()


def _pdf_bytes(n_pages=2):
    import pymupdf
    doc = pymupdf.open()
    for i in range(n_pages):
        page = doc.new_page()
        page.insert_text((72, 72), f"Question page {i + 1}", fontsize=14)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _docx_bytes(paras):
    from docx import Document
    d = Document()
    for p in paras:
        d.add_paragraph(p)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _slice_two(path, *a, **k):
    return {"regions": [{"bbox": [0, 0, 1000, 500], "bbox_status": "ok"},
                        {"bbox": [0, 500, 1000, 500], "bbox_status": "ok"}],
            "recognition_warnings": [], "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}


async def _slice_two_async(path, *a, **k):
    return _slice_two(path, *a, **k)


async def _good_analyze(*a, **k):
    return {"correct_answer": "x=4", "error_reason": "计算时进位算错了",
            "knowledge_points": ["去括号"], "solution_steps": ["2x+6=14", "2x=8", "x=4"]}


def _drive_worker():
    while asyncio.run(appmod._process_ai_tasks_once()):
        pass


def _upload_docx(monkeypatch, paras=("1. 2(x+3)=14，x=?", "2. 3y-5=10，y=?")):
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.docx", _docx_bytes(list(paras)),
                                   "application/vnd.openxmlformats-officedocument.wordprocessingml.document")})
    assert r.status_code == 200, r.text
    return r.json()


# ---------- 缺口 1：空文本失败卡找得回来 ----------
def test_empty_text_failed_card_listed_and_queued(monkeypatch):
    """拍照识别失败留 1 张空文本 failed 卡：/api/questions 与待审校队列都返回它，
    刷新/切页后找得回来（以前两处都按题干/答案非空过滤，直接丢了）。"""
    _clean(1)

    async def _fail(*a, **k):
        raise llm_mod.LLMError("单题识别失败：模型没返回可用内容")

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _fail)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    assert r.status_code == 200, r.text
    cards = r.json()["questions"]
    assert len(cards) == 1
    assert all((c["question_text"] or "") == "" for c in cards)
    bank = client.get("/api/questions?profile=1").json()
    assert all(any(b["id"] == c["id"] for b in bank) for c in cards)
    queue = client.get("/api/admin/review-queue?profile=1").json()
    assert all(any(q["id"] == c["id"] for q in queue) for c in cards)


def test_frontend_loads_drafts_on_refresh():
    """草稿区刷新后也能加载：进学科页即由 loadSubject 按当前档案+当前学科
    拉 /api/questions?subject= 里的未确认草稿（不是只在上传响应里渲染）；
    全局 loadDrafts 已删（2026-12-03 修草稿跨学科泄露，草稿并进错题列表）。"""
    html = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()
    assert "loadDrafts" not in html
    assert "isUnconfirmed(q)?draftCard(q,i):qCard(q,false,true)" in html
    assert "/api/questions?profile=${pid}&subject=${encodeURIComponent(sub)}" in html


# ---------- 缺口 2：Word 导入不断 ----------
def test_docx_card_text_recognize_no_400(monkeypatch):
    """Word 文本卡（original_image=''）点“识别错题”：不再 400，走纯文本识别，
    补错因/知识点/步骤；正确答案算不出来，留空等家长手填。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    out = _upload_docx(monkeypatch)
    q = out["questions"][0]
    assert q["original_image"] == "" and (q["question_text"] or "").strip()
    r = client.post(f"/api/questions/{q['id']}/recognize?profile=1")
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["error_reason"] == "计算时进位算错了"
    assert got["knowledge_points"] == ["去括号"]
    assert got["solution_steps"] == ["2x+6=14", "2x=8", "x=4"]
    assert got["correct_answer"] == ""  # 文本识别不算答案，等家长手填
    assert got["recognition_status"] == "draft"


def test_docx_card_text_recognize_failure_keeps_text(monkeypatch):
    """Word 文本识别失败（限流）：返回 200 + failed，不覆盖原题干，卡上可再点一次。"""
    _clean(1)

    async def _fail(*a, **k):
        raise llm_mod.LLMError("限流 429：1302")

    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _fail)
    out = _upload_docx(monkeypatch)
    q = out["questions"][0]
    r = client.post(f"/api/questions/{q['id']}/recognize?profile=1")
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["recognition_status"] == "failed"
    assert got["question_text"] == q["question_text"]
    assert "429" in (got.get("recognition_warnings") or [""])[0]
    # 失败卡上的“重试识别”走同一文本路径，不 400
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    r = client.post(f"/api/questions/{q['id']}/re-recognize?profile=1")
    assert r.status_code == 200, r.text
    assert r.json()["error_reason"] == "计算时进位算错了"


def test_confirm_without_correct_answer_admits_with_hint(monkeypatch):
    """正确答案/错因/知识点全空也能确认：不静默 400，进库进复习，
    响应带 confirm_hint 提示家长手填答案；答案状态不谎称 confident。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    out = _upload_docx(monkeypatch)
    q = out["questions"][0]
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=1", json={
        "question_text": q["question_text"], "student_answer": "",
        "correct_answer": "", "knowledge_points": [], "solution_steps": []})
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["recognition_status"] == "confirmed"
    assert got["collection_status"] == "collected"
    assert got["answer_status"] == "uncertain"
    assert "confirm_hint" in got and "正确答案还没填" in got["confirm_hint"]


def test_frontend_word_card_has_recognize_button():
    """Word 卡前端也有“识别错题”入口：draftCard 里文本卡（没图、有题干、
    正确答案空着）同样出按钮，不只切片图卡才有。"""
    html = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()
    assert "textRecognize" in html
    assert "没图走文本识别" in html


# ---------- 缺口 3：PDF 识别失败的页不丢图 ----------
def test_pdf_failed_page_kept_as_failed_draft(monkeypatch):
    """PDF 第 1 页识别成功、第 2 页识别失败：第 2 页留 1 张 failed 卡，
    页图还在磁盘上，卡上可重试识别。"""
    _clean(1)

    async def _recognize_mixed(path, *a, **k):
        if "-p2.png" in str(path):
            raise llm_mod.LLMError("单题识别失败：模型没返回可用内容")
        return {"question_text": "2(x+3)=14，x=?", "student_answer": "2x+3=14",
                "correct_answer": "x=4", "is_wrong": True, "options": [],
                "error_type": "待判断", "error_reason": "",
                "knowledge_points": [], "answer_status": "confident",
                "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_mixed)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.pdf", _pdf_bytes(2), "application/pdf")})
    assert r.status_code == 200, r.text
    out = r.json()
    assert len(out["questions"]) == 2
    assert out["questions"][0]["recognition_status"] == "draft"
    assert out["questions"][1]["recognition_status"] == "failed"
    kept = out["questions"][1]["original_image"]
    assert (appmod.UPLOAD_DIR / kept).exists()


def test_pdf_all_pages_failed_keep_failed_drafts(monkeypatch):
    """整份 PDF 都识别失败：每页留 1 张 failed 卡，页图全留着、不删，
    卡上可重试识别。"""
    _clean(1)

    async def _fail(*a, **k):
        raise llm_mod.LLMError("单题识别失败：模型没返回可用内容")

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _fail)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.pdf", _pdf_bytes(2), "application/pdf")})
    assert r.status_code == 200, r.text
    out = r.json()
    assert len(out["questions"]) == 2
    assert all(q["recognition_status"] == "failed" for q in out["questions"])
    for q in out["questions"]:
        assert (appmod.UPLOAD_DIR / q["original_image"]).exists()
    assert len(client.get("/api/questions?profile=1").json()) == 2


# ---------- 缺口 4：确认后立即进今日复习，不卡分析 ----------
def test_confirm_enters_today_review_before_analysis(monkeypatch):
    """Word 卡识别 + 确认（正确答案空着也确认）：分析跑失败（不是成功），
    /api/today 里已经有这道题；场次内作答也不被 strict 关口拦。
    （后台 Worker 可能先跑，失败 mock 让任务走完 3 次重试变 failed 再断言。）"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    out = _upload_docx(monkeypatch)
    q = out["questions"][0]
    client.post(f"/api/questions/{q['id']}/recognize?profile=1")

    async def _fail_analyze(*a, **k):
        raise llm_mod.LLMError("限流 429：1302")

    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _fail_analyze)
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=1", json={
        "question_text": q["question_text"], "student_answer": "",
        "correct_answer": "", "knowledge_points": [], "solution_steps": []})
    assert r.status_code == 200, r.text
    _drive_worker()
    import time as _time
    deadline = _time.monotonic() + 5
    got = client.get(f"/api/questions/{q['id']}?profile=1").json()
    while got["analysis_status"] not in ("failed", "pending") and _time.monotonic() < deadline:
        _time.sleep(0.1)
        got = client.get(f"/api/questions/{q['id']}?profile=1").json()
    while got["analysis_status"] == "pending" and _time.monotonic() < deadline:
        _drive_worker()
        _time.sleep(0.1)
        got = client.get(f"/api/questions/{q['id']}?profile=1").json()
    assert got["analysis_status"] in ("failed", "pending"), got  # 分析没成功
    today = client.get("/api/today?profile=1").json()
    assert any(t["id"] == q["id"] for t in today["questions"])
    sess = client.post("/api/review/start", json={"profile": 1}).json()
    assert sess["status"] == "active", sess
    nxt = client.get(f"/api/review/next?profile=1&session_id={sess['id']}").json()
    assert nxt["question"] and nxt["question"]["id"] == q["id"], nxt
    r = client.post("/api/review/answer", json={
        "question_id": q["id"], "profile": 1, "session_id": sess["id"],
        "result": "correct", "idempotency_key": "gap4-1"})
    assert r.status_code == 200, r.text


# ---------- 补充：只留收集 + 重练两条线，前端入口隐藏 ----------
def test_frontend_only_collection_and_review_entries():
    """导航只剩收集/重练线：分析/变式/计划入口不在页面上；设置页只留 LLM +
    提示词设置 + 孩子管理（用户管理/清理空题入口隐藏，代码和接口留着）。
    孩子管理 2026-12-03 23:13 Tristan 让找回来：设置页卡片恢复显示，
    进设置页即调 loadKids 拉列表。"""
    html = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()
    assert 'data-page="analysis"' not in html
    assert 'data-page="variant"' not in html
    assert 'data-page="plan"' not in html
    assert "本周小结" not in html
    assert "setSec('kids-card','block')" not in html
    assert "setSec('users-card','block')" not in html
    assert 'style="display:none"><h3>清理空题</h3>' in html
    assert 'data-page="review"' in html and 'data-page="reviewq"' not in html
    assert "提示词设置" in html and "系统设置 · LLM" in html
    # 孩子管理已恢复：进设置页调 loadKids；2026-12-04 起设置页改二级菜单，
    # 卡片默认 display:none，点菜单“孩子管理”才显示（showSettingsPage('kids')）。
    assert 'id="kids-card"' in html
    assert "showSettingsPage('kids')" in html
    assert "loadPrompts(); loadKids();" in html
