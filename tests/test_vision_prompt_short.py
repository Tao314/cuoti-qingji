"""第一阶段一次调用做完识别题目 + 孩子答案 + 简洁正确答案 + 定位区域
（2026-12-03 ChatGPT 方案）：视觉提示词录题目、孩子答案、简洁答案、区域；
错因、知识点、解题步骤由第二阶段每道题单独做 AI 分析
（analyze_question，文本模型，不传图），失败字段留空后补、不丢题。
错解必须原样录下来（含手写拼音）。
识别范围：图上所有题目都认，全对/做错/没做都进结果，is_wrong 标明是否做错，
用户自己勾选哪些进题库。
_llm 层全部 mock，不联网、不用真 Key；上传那条走 mock 的 vision_extract。"""
import asyncio
import io
import json
import os
import sys

import pytest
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


def _img_bytes():
    b = io.BytesIO()
    # 随机噪声 1000x1000：切片 sha 不撞共享测试库里的旧卡。
    Image.frombytes("RGB", (1000, 1000), os.urandom(1000 * 1000 * 3)).save(b, "JPEG")
    return b.getvalue()


def _run_extract(monkeypatch, tmp_path, raw, subject_hint="语文"):
    async def fake_fallback(messages, config, total_timeout, **kw):
        return raw, "deepseek-flash"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    img = tmp_path / "t.jpg"
    img.write_bytes(_img_bytes())
    return asyncio.run(llm_mod.vision_extract(
        str(img), subject_hint=subject_hint,
        config={"provider": "deepseek", "base_url": "x", "api_key": "k",
                "vision_model": "deepseek-flash"}))


def test_prompt_is_tristans_sentence_and_under_400_chars():
    p = llm_mod.VISION_SYSTEM_PROMPT
    # 第一阶段一次调用做完识别题目 + 孩子答案 + 简洁正确答案 + 定位区域
    # （2026-12-03 ChatGPT 方案）：题干只认印的字（含印的拼音），手写不进题干；
    # 孩子答案原样录（含手写拼音）；正确答案只给简洁答案、不写步骤，不确定留空。
    # 提示词两段式（任务说明 + 固定输出格式）：任务在前、格式在后；
    # 2026-12-03 加两轨要求（原图按题切分、一题一张保留、判对错、
    # 干净文本只认印的字、选项和配图要录），再加 bbox 区域状态和答案状态说明，
    # 400 字放不下，改到 800 字以内防膨胀。
    expected = (
        "把图片里的每一道题识别出来，只录题目、孩子答案和简洁正确答案。\n"
        "题干只认印的字（含印的拼音），手写不进题干；孩子答案原样录（含手写拼音），认不准写空。\n"
        "每道题给 bbox（原图按题切分、一题一张）：区域 [x1,y1,x2,y2]，0-1000 左上原点，必须完整覆盖题干、选项、图表、孩子手写答案和演算，不得含其他题；框不准标 uncertain，框不出来标 failed。\n"
        "正确答案只给简洁答案、不写步骤；不确定就留空、不编造，用 answer_status 标 confident / uncertain / not_applicable。\n"
        "干净文本只认印的字：手写答案、批注、涂改不进题干和选项；有配图（图/表/公式图）时给 figure_bbox，和手写分开。\n"
        "判对错只是初判：is_wrong 按初步判断给，家长审核才是最终确认。\n"
        "以下输出格式为固定约束，优先级高于上面的任务说明。\n"
        "只输出合法 JSON，不输出其他内容：{\"questions\": [...]}。\n"
        "每道题字段：question_text、student_answer、correct_answer、is_wrong、answer_status、bbox、bbox_status。\n"
        "answer_status：confident / uncertain / not_applicable；bbox：[x1,y1,x2,y2]，0-1000 整数，failed 时 null；bbox_status：ok / uncertain / failed。\n"
        "可选（原有干净文本字段，保留）：options（印刷选项，每个元素必须带编号，如 \"A. xxx\"，无就 []，手写不进）、figure_bbox（配图区域 [x,y,w,h]，无 null）。"
    )
    assert p == expected, p
    assert len(p) < 800
    # 7 个字段：题目/孩子答案/简洁答案/is_wrong/答案状态/区域/区域状态；
    # 知识点、步骤不在第一阶段生成
    for field in ("question_text", "student_answer", "correct_answer", "is_wrong",
                  "answer_status", "bbox", "bbox_status"):
        assert field in p, field
    assert "solution_steps" not in p
    for dropped in ("knowledge_points", "subject",
                    "question_type", "observed_error", "error_reason",
                    "confidence", "needs_review"):
        assert dropped not in p, dropped


def test_four_field_only_response_gets_backend_defaults(monkeypatch, tmp_path):
    """模型回了正确答案：第一阶段保留（简洁答案）；知识点仍丢掉，后端补空
    （第二阶段分析再补）；只保留题目 + 孩子答案 + 答案；没回 is_wrong
    默认 true（没正确答案推断不了）。"""
    raw = json.dumps({"questions": [{
        "question_text": "选出读音正确的一项",
        "student_answer": "D", "correct_answer": "B",
        "knowledge_points": ["拼音"]}]},
        ensure_ascii=False)
    out = _run_extract(monkeypatch, tmp_path, raw, subject_hint="语文")
    assert len(out["questions"]) == 1
    q = out["questions"][0]
    assert q["question_text"] == "选出读音正确的一项"
    assert q["student_answer"] == "D"
    assert q["correct_answer"] == "B" and q["knowledge_points"] == []
    assert q["solution_steps"] == []  # 第一阶段不生成步骤
    assert q["subject"] == "语文"  # 上传时选的科目
    assert q["question_type"] == "" and q["observed_error"] == "" and q["error_reason"] == ""
    assert q["confidence"] == "medium" and q["needs_review"] is True
    assert q["is_wrong"] is True  # 没回 is_wrong 默认 true
    # 顶层保留第一道题，默认值同样补齐
    assert out["confidence"] == "medium" and out["needs_review"] is True


def test_long_steps_and_knowledge_points_truncated(monkeypatch, tmp_path):
    """第一阶段回的知识点/步骤一律丢掉（第二阶段分析时再截断到 2 个 / 3 步）。"""
    raw = json.dumps({"questions": [{
        "question_text": "一道题", "student_answer": "A", "correct_answer": "B",
        "knowledge_points": ["点1", "点2", "点3"],
        "solution_steps": ["一", "二", "三", "四", "五"]}]}, ensure_ascii=False)
    out = _run_extract(monkeypatch, tmp_path, raw)
    q = out["questions"][0]
    assert q["knowledge_points"] == []
    assert q["solution_steps"] == []
    assert q["correct_answer"] == "B"  # 简洁正确答案第一阶段保留


def test_legacy_full_field_response_still_works(monkeypatch, tmp_path):
    """旧格式（11 个字段全回）仍兼容：题目 + 孩子答案 + 简洁正确答案保留，
    显式 is_wrong 保留；第一阶段不输出的字段（知识点/步骤/错因）一律丢掉、
    后端补空；科目/置信度/needs_review 显式给的值保留。"""
    raw = json.dumps({"questions": [{
        "subject": "数学", "question_text": "1+1=?", "question_type": "计算题",
        "student_answer": "3", "correct_answer": "2",
        "observed_error": "算错", "error_reason": "进位错",
        "knowledge_points": ["加法"], "solution_steps": ["1+1=2"],
        "confidence": "high", "needs_review": False, "is_wrong": True}]}, ensure_ascii=False)
    out = _run_extract(monkeypatch, tmp_path, raw, subject_hint="语文")
    q = out["questions"][0]
    assert q["subject"] == "数学"
    assert q["question_text"] == "1+1=?" and q["student_answer"] == "3"
    assert q["correct_answer"] == "2" and q["knowledge_points"] == []
    assert q["solution_steps"] == [] and q["observed_error"] == "" and q["error_reason"] == ""
    assert q["confidence"] == "high" and q["needs_review"] is False
    assert q["is_wrong"] is True


def test_upload_four_field_item_uses_uploaded_subject_and_defaults(monkeypatch):
    """上传端到端：第一步只切题（科目=上传时选的科目）；第二步 re_recognize
    做完识别题目 + 孩子答案 + 简洁正确答案，置信度 medium，needs_review=1
    （进待审校），题型空，步骤是空的；确认时建分析任务，Worker 跑完把
    错因、知识点、步骤补进库里（失败字段留空、不丢题）。"""
    async def fake(*a, **k):
        return {"questions": [{
            "question_text": "选出读音正确的一项", "student_answer": "D",
            "correct_answer": "", "knowledge_points": [],
            "bbox": [0, 0, 1000, 1000]}],
            "recognition_warnings": [], "ai_raw_json": "{}",
            "vision_model_used": "deepseek-flash"}

    async def fake_slice(*a, **k):
        return {"regions": [{"bbox": [0, 0, 1000, 1000], "bbox_status": "ok"}],
                "recognition_warnings": [], "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}

    async def fake_analyze(*a, **k):
        return {"correct_answer": "B", "error_reason": "拼音认错",
                "knowledge_points": ["拼音"],
                "solution_steps": ["先看拼音", "再辨字形", "选 B"]}

    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", fake_slice)
    monkeypatch.setattr(appmod.llm_mod, "vision_extract", fake)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", fake_analyze)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "语文"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    assert r.status_code == 200, r.text
    d = r.json()
    assert len(d["questions"]) == 1
    q = d["questions"][0]
    assert q["question_text"] == ""  # 第一步只切题，文本全空
    r = client.post(f"/api/questions/{q['id']}/re-recognize?profile=1")
    assert r.status_code == 200, r.text
    q = r.json()
    assert q["subject"] == "语文" and q["question_type"] == ""
    assert q["confidence"] == "medium" and q["needs_review"] == 1
    assert q["is_wrong"] is True  # 没回 is_wrong 默认 true，默认勾选
    assert q["question_text"] == "选出读音正确的一项"
    assert q["correct_answer"] == "" and q["solution_steps"] == []  # 识别先回空展示草稿
    # 确认时建分析任务，Worker 跑完补分析：轮询等它写库（最多 5 秒）
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=1", json={
        "question_text": "选出读音正确的一项", "student_answer": "D",
        "correct_answer": "B", "knowledge_points": [], "solution_steps": []})
    assert r.status_code == 200, r.text
    while asyncio.run(appmod._process_ai_tasks_once()):
        pass
    import time as _time
    deadline = _time.monotonic() + 5
    got = client.get(f"/api/questions/{q['id']}?profile=1").json()
    while got["solution_steps"] != ["先看拼音", "再辨字形", "选 B"] and _time.monotonic() < deadline:
        _time.sleep(0.1)
        got = client.get(f"/api/questions/{q['id']}?profile=1").json()
    assert got["solution_steps"] == ["先看拼音", "再辨字形", "选 B"]
    assert got["correct_answer"] == "B" and got["error_reason"] == "拼音认错"
    assert got["knowledge_points"] == ["拼音"]


def test_generate_solution_steps_success_and_failure(monkeypatch):
    """第二阶段：文本模型回 JSON 步骤取最多 3 步；调用失败/返回不合法时回 []，
    步骤空着后补，永不抛异常、不丢题。"""
    async def fake_call_ok(model, messages, base_url, api_key, **kw):
        assert "solution_steps" in messages[0]["content"]  # 只让文本模型补步骤，不传图
        return '{"solution_steps": ["一", "二", "三", "四"]}'

    monkeypatch.setattr(llm_mod, "_call", fake_call_ok)
    out = asyncio.run(llm_mod.generate_solution_steps(
        "1+1=?", "3", "2", ["加法"], subject="数学",
        config={"provider": "deepseek", "base_url": "x", "api_key": "k",
                "text_model": "deepseek-chat"}))
    assert out == ["一", "二", "三"]  # 最多 3 步

    async def fake_call_bad(model, messages, base_url, api_key, **kw):
        raise llm_mod.LLMError("限流 429")

    monkeypatch.setattr(llm_mod, "_call", fake_call_bad)
    out = asyncio.run(llm_mod.generate_solution_steps(
        "1+1=?", "3", "2", ["加法"],
        config={"provider": "deepseek", "base_url": "x", "api_key": "k",
                "text_model": "deepseek-chat"}))
    assert out == []
