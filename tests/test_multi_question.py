"""一张图一道题 + 空题不建库 + 一键清理 + 待审校计数/筛选。

DeepSeek 真机现场（2026-12-02 22:15-22:19，灿灿语文）：一页试卷只认出 1 道，
其余 9 条全是“(无题干)”空草稿；待审校页头计数与卡片数对不上、切档案/科目
筛选不起作用。2026-12-03 去切题后：一张图就是一道题，上传直接识别；
识别失败留 failed 卡（不建空题行之外的东西），空题仍可一键清理。
本文件覆盖：单题建库、识别失败留卡、重识不清空、清理空题、review-queue
科目/档案筛选、weekly 新增不算空题、前端静态检查。
"""
import asyncio
import io
import os
import sys

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
import llm as llm_mod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)
ROOT = os.path.dirname(os.path.dirname(__file__))


def _img():
    b = io.BytesIO()
    # 1000x1000 随机噪声：切题条带 [0, i*80, 1000, 80] 裁出来 80px 高，
    # 过得了 _crop_region 的像素边 ≥10px 校验；每张图内容都不同，
    # 切片 sha256 不会撞上共享测试库里已有的卡（去重会跳过重复切片）。
    Image.frombytes("RGB", (1000, 1000), os.urandom(1000 * 1000 * 3)).save(b, "JPEG")
    return b.getvalue()


def _item(i, subject="语文"):
    return {"subject": subject, "question_text": f"第 {i} 题：选出读音正确的一项",
            "question_type": "选择题", "student_answer": "D", "correct_answer": "B",
            "observed_error": "选错", "error_reason": "",
            "knowledge_points": ["拼音"], "solution_steps": ["看拼音"],
            "confidence": "high", "needs_review": False}


def _fields(items):
    return {"questions": items, "recognition_warnings": [],
            "ai_raw_json": '{"questions": []}', "vision_model_used": "deepseek-flash"}


def _recognize_fake(item=None):
    """单题识别 mock：一张图认出一道题（规范化后的单题字段）。"""
    out = {"question_text": "第 1 题：选出读音正确的一项",
           "student_answer": "D", "correct_answer": "B", "is_wrong": True,
           "options": [], "error_type": "待判断", "error_reason": "",
           "knowledge_points": [], "answer_status": "confident",
           "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}
    if item:
        out.update(item)

    async def fake(*a, **k):
        return dict(out)
    return fake


def _upload_with_fake(monkeypatch, fake):
    # 上传先切题、切题调不通走直接识别兜底：这里把切题 mock 成失败，
    # 走兜底调单题识别建 1 张卡；fake raising 时留 failed 卡。
    # _item/_fields 仍留给 re_recognize（第二步识别）用。
    async def slice_fail(*a, **k):
        raise llm_mod.LLMError("切题失败：模型没返回可用内容")

    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", slice_fail)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", fake)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "语文"},
                    files={"file": ("t.jpg", _img(), "image/jpeg")})
    assert r.status_code == 200, r.text
    return r.json()


def _count(profile=1):
    with appmod.conn() as c:
        return c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=?",
                         (profile,)).fetchone()[0]


def _seed_empty(profile=1, n=2, status="failed"):
    """直接插空题（模拟旧版本攒下的“(无题干)”草稿），返回 id 列表。"""
    ids = []
    with appmod.conn() as c:
        for _ in range(n):
            cur = c.execute(
                """INSERT INTO questions (profile_id, subject, question_text, correct_answer,
                     original_image, recognition_status, confidence, needs_review)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (profile, "语文", "", "", "1/x.jpg", status, "low", 1))
            ids.append(cur.lastrowid)
    return ids


def test_vision_extract_returns_questions_array(monkeypatch, tmp_path):
    """视觉层：模型返回 questions 数组时，vision_extract 原样带回数组，
    顶层字段保留第一道题（旧调用方照常读 correct_answer）。"""
    import json as _json
    raw = _json.dumps({"questions": [
        {"subject": "语文", "question_text": "第 1 题", "correct_answer": "B",
         "knowledge_points": ["拼音"], "solution_steps": ["看拼音"],
         "confidence": "high", "needs_review": False},
        {"subject": "语文", "question_text": "第 2 题", "correct_answer": "A",
         "knowledge_points": ["字词"], "solution_steps": ["辨字形"],
         "confidence": "medium", "needs_review": False}],
        "recognition_warnings": []}, ensure_ascii=False)

    async def fake_fallback(messages, config, total_timeout, **kw):
        return raw, "deepseek-flash"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    img = tmp_path / "t.jpg"
    img.write_bytes(_img())
    out = asyncio.run(llm_mod.vision_extract(str(img), subject_hint="语文",
                                             config={"provider": "deepseek", "base_url": "x",
                                                     "api_key": "k", "vision_model": "deepseek-flash"}))
    assert len(out["questions"]) == 2
    assert out["questions"][1]["question_text"] == "第 2 题"
    assert out["correct_answer"] == "B"  # 第一阶段一次调用就给简洁正确答案；顶层 = 第一道题
    assert out["vision_model_used"] == "deepseek-flash"


def test_upload_one_image_creates_one_recognized_question(monkeypatch):
    """一张图就是一道题：建 1 张卡，上传直接识别填文本、判对错；
    原图就是整张上传图（original_sliced=1），顶层保留这道题，旧调用方不变。"""
    before = _count()
    d = _upload_with_fake(monkeypatch, _recognize_fake())
    assert len(d["questions"]) == 1
    assert _count() == before + 1
    q = d["questions"][0]
    assert q["is_wrong"] is True
    assert q["question_text"] == "第 1 题：选出读音正确的一项"
    assert q["student_answer"] == "D" and q["correct_answer"] == "B"
    assert q["original_sliced"] == 1
    assert q["recognition_status"] == "draft"
    assert d["id"] == q["id"]  # 顶层保留这道题，旧调用方不变


def test_upload_recognize_failed_keeps_failed_card(monkeypatch):
    """识别失败：留 1 张 failed 卡（文本空、可重试识别或手动填），
    不建空题行之外的东西，sliced_failed=1。"""
    before = _count()

    async def fake_fail(*a, **k):
        raise llm_mod.LLMError("单题识别失败：模型没返回可用内容")

    d = _upload_with_fake(monkeypatch, fake_fail)
    assert len(d["questions"]) == 1
    assert _count() == before + 1
    assert d["sliced_failed"] == 1
    q = d["questions"][0]
    assert q["recognition_status"] == "failed"
    assert q["question_text"] == "" and q["correct_answer"] == ""
    assert q["original_image"] and (appmod.UPLOAD_DIR / q["original_image"]).exists()
    assert d["manual_crop_sources"] == []


def test_upload_single_format_still_one_row(monkeypatch):
    """只传 1 道：仍建 1 张卡。"""
    before = _count()
    d = _upload_with_fake(monkeypatch, _recognize_fake())
    assert len(d["questions"]) == 1
    assert _count() == before + 1


def test_upload_recognize_empty_content_keeps_failed_card(monkeypatch):
    """识别回双空内容（题干答案都空）：按失败处理，留 1 张 failed 卡，
    不拿空字段建真空题。"""
    before = _count()

    async def fake_empty(*a, **k):
        raise llm_mod.LLMError("单题识别没有返回可用内容（题干和孩子答案都空）")

    d = _upload_with_fake(monkeypatch, fake_empty)
    assert len(d["questions"]) == 1
    assert _count() == before + 1
    assert d["questions"][0]["recognition_status"] == "failed"
    assert d["questions"][0]["question_text"] == ""


def test_upload_failure_keeps_failed_card_not_empty_row(monkeypatch):
    """识别超时：留 1 张 failed 卡 + 超时原因，库里只多这一行。"""
    async def fake(*a, **k):
        raise llm_mod.LLMError("视觉调用超时（55 秒内未完成），请点重试识别，不要重新拍")

    before = _count()
    d = _upload_with_fake(monkeypatch, fake)
    assert len(d["questions"]) == 1
    assert d["recognition_status"] == "failed"
    assert d["recognition_warnings"] and "超时" in d["recognition_warnings"][0]
    assert _count() == before + 1


def test_upload_recognize_failed_no_manual_crop_sources(monkeypatch):
    """识别失败：不再走切题/人工框选，manual_crop_sources 为空。"""
    before = _count()

    async def fake_fail(*a, **k):
        raise llm_mod.LLMError("单题识别失败")

    d = _upload_with_fake(monkeypatch, fake_fail)
    assert len(d["questions"]) == 1
    assert d["manual_crop_sources"] == []
    assert _count() == before + 1


def test_re_recognize_empty_keeps_original_text(monkeypatch):
    """重识一道有效题都没认出来：不动原题文本，只标 failed。
    （先上传直接识别填文本，再重识走 re-recognize。）"""
    async def fake_ok(*a, **k):
        return _fields([_item(1)])

    d = _upload_with_fake(monkeypatch, _recognize_fake())
    qid = d["questions"][0]["id"]
    monkeypatch.setattr(appmod.llm_mod, "vision_extract", fake_ok)
    r = client.post(f"/api/questions/{qid}/re-recognize?profile=1")
    assert r.status_code == 200, r.text
    assert r.json()["question_text"] == "第 1 题：选出读音正确的一项"

    async def fake_empty(*a, **k):
        return _fields([])

    monkeypatch.setattr(appmod.llm_mod, "vision_extract", fake_empty)
    r = client.post(f"/api/questions/{qid}/re-recognize?profile=1")
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["recognition_status"] == "failed"
    assert got["question_text"] == "第 1 题：选出读音正确的一项"


def test_cleanup_empty_drafts_deletes_only_empty(monkeypatch):
    """一键清理：删掉空题草稿/失败题，已确认的题不动。"""
    # 一道有内容的已确认题（清理后必须还在）
    d = _upload_with_fake(monkeypatch, _recognize_fake())
    qid = d["questions"][0]["id"]
    client.post(f"/api/questions/{qid}/confirm?profile=1",
                json={"question_text": "第 1 题：选出读音正确的一项",
                      "correct_answer": "B"})
    empty_ids = _seed_empty(profile=1, n=2)
    r = client.post("/api/questions/cleanup-empty-drafts?profile=1")
    assert r.status_code == 200, r.text
    # 共享测试库 /tmp/wq_test.db 里可能残留更早轮次建的空题，删数只断言下界，
    # 且本次种的 2 道必须在删除名单里
    assert r.json()["deleted"] >= 2
    assert set(empty_ids) <= set(r.json()["ids"])
    assert client.get(f"/api/questions/{qid}?profile=1").status_code == 200
    # 再清一次：没有空题了，删 0 道
    r = client.post("/api/questions/cleanup-empty-drafts?profile=1")
    assert r.json()["deleted"] == 0


def test_manual_entry_requires_question_text():
    """手动录入：题目为空 400，不建空题；有题干才建草稿。"""
    r = client.post("/api/questions/manual",
                    json={"profile": 1, "subject": "语文", "question_text": "  ",
                          "correct_answer": "B"})
    assert r.status_code == 400
    r = client.post("/api/questions/manual",
                    json={"profile": 1, "subject": "语文",
                          "question_text": "手动录入的题", "correct_answer": "B"})
    assert r.status_code == 200, r.text
    assert r.json()["recognition_status"] == "draft"
    assert r.json()["question_text"] == "手动录入的题"


def test_review_queue_subject_filter_and_profile_isolation(monkeypatch):
    """待审校：subject 参数真过滤（数学/语文切了卡片就变），profile 也隔离。"""
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fake())
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img(), "image/jpeg")})
    math_q = r.json()["questions"][0]
    # 上传直接识别已填文本；这里直接标 needs_review，只测队列的科目/档案筛选。
    with appmod.conn() as c:
        c.execute("UPDATE questions SET needs_review=1, question_text='数学题' WHERE id=?",
                  (math_q["id"],))
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "语文"},
                    files={"file": ("t.jpg", _img(), "image/jpeg")})
    cn_q = r.json()["questions"][0]
    with appmod.conn() as c:
        c.execute("UPDATE questions SET needs_review=1, question_text='语文题' WHERE id=?",
                  (cn_q["id"],))
    all_q = client.get("/api/admin/review-queue?profile=1").json()
    ids = {x["id"] for x in all_q}
    assert math_q["id"] in ids and cn_q["id"] in ids
    math_only = client.get("/api/admin/review-queue?profile=1&subject=数学").json()
    # 共享测试库里可能有更早轮次留下的数学待审题，只断言包含关系
    assert math_q["id"] in {x["id"] for x in math_only}
    assert cn_q["id"] not in {x["id"] for x in math_only}
    cn_only = client.get("/api/admin/review-queue?profile=1&subject=语文").json()
    assert cn_q["id"] in {x["id"] for x in cn_only}
    assert math_q["id"] not in {x["id"] for x in cn_only}
    # 另一个档案的队列里不能出现 1 号的题
    other = client.get("/api/admin/review-queue?profile=2").json()
    assert all(x["profile_id"] == 2 for x in other)
    assert math_q["id"] not in {x["id"] for x in other}


def test_review_queue_shows_empty_failed_cards():
    """空文本失败卡进待审校队列（2026-12-03 缺口 1：卡还在库里，刷新/切页后
    要找得回来，不要只在上传响应里出现）；真空题清理仍走一键清理空题。"""
    ids = _seed_empty(profile=1, n=1)
    q = client.get("/api/admin/review-queue?profile=1").json()
    got = [x for x in q if x["id"] in ids]
    assert got and got[0]["review_reason"] == "识别失败"
    r = client.post("/api/questions/cleanup-empty-drafts?profile=1")
    assert set(ids) <= set(r.json()["ids"])


def test_weekly_new_count_excludes_empty():
    """本周新增只算有题干的真题：空题不算。"""
    before = client.get("/api/weekly?profile=1").json()["new_count"]
    _seed_empty(profile=1, n=3)
    after = client.get("/api/weekly?profile=1").json()["new_count"]
    assert after == before
    client.post("/api/questions/cleanup-empty-drafts?profile=1")


def test_frontend_single_question_upload_and_subject_unconfirmed_markup():
    html = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()
    # 上传提示：先切题再逐题识别（按钮旁、空列表引导、上传进行中卡片三处统一）
    assert "一张图可含多道题，AI 先切题再逐题识别" in html
    assert "每次只传一道题" not in html
    assert "切出 ${items.length} 道题" not in html
    # 每道草稿卡都有“录入这道题”勾选，序号按道不按张图
    assert "录入这道题（第 ${idx+1} 道）" in html
    # 失败卡可手动录入；normalizeDrafts 对 questions=[] 返回空数组（不建假卡）
    assert "manualAdd" in html and "/api/questions/manual" in html
    assert "Array.isArray(q.questions)" in html
    # 待审校页已删（2026-12-03）：入口、页面、TITLES、加载函数都不留；
    # 后端 /api/admin/review-queue 接口留着兼容，但前端不再走它。
    assert 'data-page="reviewq"' not in html and 'id="sec-reviewq"' not in html
    assert "loadReviewQueue" not in html and "reviewq-count" not in html
    assert "/api/admin/review-queue" not in html
    # 未确认题只在首页本次录入视图处理，录入直接入库（2026-12-05 17:37
    # Tristan 定：逐张“确认录入”按钮已去掉）；草稿卡和题库卡都有删除
    # （走原单删接口，直接删）；旧学科页工具栏（一键全部录入、清空未确认、
    # 批量删除）已随已入库卡列表一起撤掉，批量确认只走本批视图的
    # confirmSelected，批量删除只在管理页。
    assert "confirmFromCard" not in html
    assert "/api/questions/batch-confirm" in html
    assert "delDraft" in html and "delQ" in html
    assert 'id="btn-confirm-all-unconfirmed"' not in html and "confirmAllUnconfirmed" not in html
    assert 'id="btn-clear-unconfirmed"' not in html and "clearUnconfirmed" not in html
    assert 'id="batch-del-btn"' not in html and "batchDelete" not in html
    assert "confirmSelected" in html and "mgBatchDelete" in html
    # 批量确认直接入库（2026-12-05 17:37 Tristan 定：确认入库关口已去掉）
    assert "recognition_status==='failed'" in html
    assert "还没题干" not in html and "还没有单题原图" not in html
    # 全站扫一遍：学科 <select> 只剩导航那一处（导航是链接不是下拉）；
    # 其余 <select> 只能是档案/提供商/年级/角色，id 里不许带 subject；
    # 例外：文本录入表单的 te-subject（2026-12-04 Tristan 定：贴文本时选
    # 档案+学科，选项随档案刷新、后端再校验科目归属，不串档案）；
    # 编辑抽屉的 e-subject（2026-12-13 Tristan 定：重新编辑错题可改
    # 孩子/学科归属，选项随 e-profile 刷新、后端校验科目归属）。
    import re as _re
    _sel_ids = _re.findall(r'<select id="([^"]+)"', html)
    assert _sel_ids and all('subject' not in s or s in ('te-subject', 'entry-subject', 'e-subject') for s in _sel_ids), _sel_ids
    # 设置页清理空题按钮
    assert "cleanupEmpty" in html and "cleanup-empty-drafts" in html
    # 切档案时学科页按新档案重载（待审校页已删，不再有待审校页的重载分支）
    assert "reloadCurrentPage" in html and "loadReviewQueue" not in html
    # 学科入口只留一处：顶栏拍照科目下拉已删，标题旁只留“+ 添加错题”；
    # 上传/手动录入的科目跟当前学科页（curSubject，导航切换的那一处）；
    # 确认时读草稿卡上的学科下拉（默认当前学科，家长可在卡上改）。
    assert 'id="up-subject"' not in html
    assert 'id="btn-add"' not in html and "＋ 添加错题" not in html  # 绿大按钮已删，只留两个录入入口
    for entry in ("btn-upload", "btn-camera"):
        assert entry in html, entry
    for entry in ("btn-direct-entry", "btn-paper-entry", "btn-text-entry"):
        assert entry not in html, entry
    assert "fd.append('subject',curSubject)" in html
    assert 'class="subject-filter"' in html
    assert "d-sub-" in html
    assert "subject:($('d-sub-'+id)?$('d-sub-'+id).value:curSubject)" in html
