"""一张试卷认多道题 + 空题不建库 + 一键清理 + 待审校计数/筛选。

DeepSeek 真机现场（2026-12-02 22:15-22:19，灿灿语文）：一页试卷只认出 1 道，
其余 9 条全是“(无题干)”空草稿；待审校页头计数与卡片数对不上、切档案/科目
筛选不起作用。本文件覆盖：多题建库、空题过滤、失败不建库、重识不清空、
清理空题、review-queue 科目/档案筛选、weekly 新增不算空题、前端静态检查。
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


def _slice_fake(n, failed=0):
    """mock 切题：回 n 个区域，其中 failed 个没框出来（bbox=None）。"""
    async def fake(*a, **k):
        regions = []
        for i in range(n):
            if i < failed:
                regions.append({"bbox": None, "bbox_status": "failed"})
            else:
                regions.append({"bbox": [0, i * 80, 1000, 80], "bbox_status": "ok"})
        return {"regions": regions, "recognition_warnings": [],
                "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}
    return fake


def _upload_with_fake(monkeypatch, fake):
    # 两步录入第一步只切题：上传 mock 切题接口，卡片只有切片图、文本全空；
    # _item/_fields 仍留给 re_recognize（第二步识别）用。
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", fake)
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


def test_upload_one_image_creates_three_questions(monkeypatch):
    """一张图切出 3 道题：建 3 张卡片，一题一张切片图、文本全空（第二步才识别）。"""
    before = _count()
    d = _upload_with_fake(monkeypatch, _slice_fake(3))
    assert len(d["questions"]) == 3
    assert _count() == before + 3
    # 还没判对错，is_wrong 默认 true（确认勾选默认勾上，等第二步再定）
    assert all(x["is_wrong"] is True for x in d["questions"])
    assert all(x["question_text"] == "" for x in d["questions"])
    assert len({x["original_image"] for x in d["questions"]}) == 3  # 一题一张切片
    assert all(x["recognition_status"] == "draft" for x in d["questions"])
    assert d["id"] == d["questions"][0]["id"]  # 顶层保留第一道，旧调用方不变


def test_upload_empty_items_filtered_no_empty_row(monkeypatch):
    """区域里夹着没框出来的 1 道：只建切出来的 2 张卡，没切出来的不建空卡。"""
    before = _count()
    d = _upload_with_fake(monkeypatch, _slice_fake(3, failed=1))
    assert len(d["questions"]) == 2
    assert _count() == before + 2
    assert d["sliced_failed"] == 1


def test_upload_legacy_single_format_still_one_row(monkeypatch):
    """只切出 1 道：仍建 1 张卡。"""
    before = _count()
    d = _upload_with_fake(monkeypatch, _slice_fake(1))
    assert len(d["questions"]) == 1
    assert _count() == before + 1


def test_upload_more_than_ten_capped(monkeypatch):
    """一张图切出 12 道：只取前 10 道，警告里说明。
    （mock _vision_with_fallback 走真的 vision_slice_regions，cap 在那层。）"""
    import json as _json
    regions = [{"bbox": [0, i * 80, 1000, (i + 1) * 80], "bbox_status": "ok"}
               for i in range(12)]
    raw = _json.dumps({"questions": regions}, ensure_ascii=False)

    async def fake_fallback(messages, config, total_timeout, **kw):
        return raw, "deepseek-flash"

    monkeypatch.setattr(appmod.llm_mod, "_vision_with_fallback", fake_fallback)
    before = _count()
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "语文"},
                    files={"file": ("t.jpg", _img(), "image/jpeg")})
    assert r.status_code == 200, r.text
    d = r.json()
    assert len(d["questions"]) == 10
    assert _count() == before + 10
    assert "10" in (d["recognition_warnings"] or [""])[0]


def test_upload_failure_creates_no_row(monkeypatch):
    """切题失败/超时：不建空题，只回 questions=[] + 失败原因，库里不多一行。"""
    async def fake(*a, **k):
        raise llm_mod.LLMError("视觉调用超时（55 秒内未完成），请点重试识别，不要重新拍")

    before = _count()
    d = _upload_with_fake(monkeypatch, fake)
    assert d["questions"] == []
    assert d["recognition_status"] == "failed"
    assert d["recognition_warnings"] and "超时" in d["recognition_warnings"][0]
    assert _count() == before


def test_upload_no_wrong_question_creates_no_row(monkeypatch):
    """切题返回 regions=[]（图上一道题都没框出来）：同样不建库，
    整张图留下来给人工框选。"""
    before = _count()
    d = _upload_with_fake(monkeypatch, _slice_fake(0))
    assert d["questions"] == []
    assert d["manual_crop_sources"]
    assert _count() == before


def test_re_recognize_empty_keeps_original_text(monkeypatch):
    """重识一道有效题都没认出来：不动原题文本，只标 failed。
    （先切 1 张卡、再重识填文本，第二步识别走 re-recognize。）"""
    async def fake_ok(*a, **k):
        return _fields([_item(1)])

    d = _upload_with_fake(monkeypatch, _slice_fake(1))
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
    d = _upload_with_fake(monkeypatch, _slice_fake(1))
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
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_fake(1))
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img(), "image/jpeg")})
    math_q = r.json()["questions"][0]
    # 切题卡片文本是空的，进不了待审校队列；这里直接补题干 + 标 needs_review
    # （只测队列的科目/档案筛选，文本来源是第二步识别，不在这测）。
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


def test_review_queue_hides_empty_drafts():
    """空题不进待审校队列：列表里不再出现“(无题干)”的空卡。"""
    _seed_empty(profile=1, n=1)
    q = client.get("/api/admin/review-queue?profile=1").json()
    assert all((x["question_text"] or "").strip() for x in q)


def test_weekly_new_count_excludes_empty():
    """本周新增只算有题干的真题：空题不算。"""
    before = client.get("/api/weekly?profile=1").json()["new_count"]
    _seed_empty(profile=1, n=3)
    after = client.get("/api/weekly?profile=1").json()["new_count"]
    assert after == before
    client.post("/api/questions/cleanup-empty-drafts?profile=1")


def test_frontend_multi_question_and_reviewq_markup():
    html = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()
    # 上传进度写清“切出 y 道题”
    assert "切出 ${items.length} 道题" in html
    assert "一张图切出多道题" in html
    # 每道草稿卡都有“录入这道题”勾选，序号按道不按张图
    assert "录入这道题（第 ${idx+1} 道）" in html
    # 失败卡可手动录入；normalizeDrafts 对 questions=[] 返回空数组（不建假卡）
    assert "manualAdd" in html and "/api/questions/manual" in html
    assert "Array.isArray(q.questions)" in html
    # 待审校：页头计数取同一份数组；学科下拉已删，筛选跟随导航当前学科
    assert 'id="reviewq-subject"' not in html and 'id="reviewq-count"' in html
    assert "共 ${qs.length} 条待审校" in html
    assert "const sub=curSubject" in html
    assert "subject=${encodeURIComponent(sub)}" in html
    # 全站扫一遍：学科 <select> 只剩导航那一处（导航是链接不是下拉）；
    # 其余 <select> 只能是档案/提供商/年级/角色，id 里不许带 subject
    import re as _re
    _sel_ids = _re.findall(r'<select id="([^"]+)"', html)
    assert _sel_ids and all('subject' not in s for s in _sel_ids), _sel_ids
    # 设置页清理空题按钮
    assert "cleanupEmpty" in html and "cleanup-empty-drafts" in html
    # 切档案时待审校页正开着也重载
    assert "sec-reviewq" in html and "loadReviewQueue()" in html
    # 学科入口只留一处：顶栏拍照科目下拉已删，标题旁只留“+ 添加错题”；
    # 上传/手动录入的科目跟当前学科页（curSubject，导航切换的那一处）；
    # 确认时读草稿卡上的学科下拉（默认当前学科，家长可在卡上改）。
    assert 'id="up-subject"' not in html
    assert 'id="btn-add"' in html and "＋ 添加错题" in html
    assert "fd.append('subject',curSubject)" in html
    assert 'class="subject-filter"' in html
    assert "d-sub-" in html
    assert "subject:($('d-sub-'+id)?$('d-sub-'+id).value:curSubject)" in html
