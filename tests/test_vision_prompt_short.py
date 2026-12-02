"""视觉提示词大幅精简测试（2026-12-02，ChatGPT 评审后定，照 Tristan 在 DeepSeek
网页版的用法）：第一阶段只做试卷录入员，提示词约 150-250 字（不含 JSON 示例行），
核心一句“把图片里的每一道题识别出来”，每道题 5 个字段（题目/孩子答案/
正确答案/知识点/is_wrong）；删掉的字段（科目/题型/看到的错/推测错因/置信度/needs_review）
由后端补默认值：题型空、科目用上传时选的科目、置信度 medium、needs_review true；
解题步骤不在第一阶段生成，第二阶段由文本模型异步补，失败步骤空、不丢题。
错解必须原样录下来（Tristan 补：复习时对照错解和正确答案看为什么错）。
识别范围（2026-12-02 Tristan 定）：图上所有题目都认，全对/做错/没做都进结果，
is_wrong 标明是否做错，用户自己勾选哪些进题库。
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
    Image.new("RGB", (100, 100), "white").save(b, "JPEG")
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
    # Tristan 定的最终版，一字不改（2026-12-02）
    expected = (
        "把图片里的每一道题识别出来。\n"
        "只输出合法 JSON，不输出其他内容：{\"questions\": [...]}。\n"
        "每道题只有 5 个字段：question_text、student_answer、correct_answer、knowledge_points、is_wrong。\n"
        "认不准的字段写空，不要猜。"
    )
    assert p == expected, p
    # 5 个字段：题目/孩子答案/正确答案/知识点/is_wrong；解题步骤不在第一阶段生成
    for field in ("question_text", "student_answer", "correct_answer",
                  "knowledge_points", "is_wrong"):
        assert field in p, field
    assert "solution_steps" not in p
    for dropped in ("subject", "question_type", "observed_error",
                    "error_reason", "confidence", "needs_review"):
        assert dropped not in p, dropped


def test_four_field_only_response_gets_backend_defaults(monkeypatch, tmp_path):
    """模型只回 4 个字段：后端补题型空、科目=上传时选的科目、置信度 medium、
    needs_review true，错因类字段空；步骤空着（第二阶段再补），4 个字段原样保留。"""
    raw = json.dumps({"questions": [{
        "question_text": "选出读音正确的一项",
        "student_answer": "D", "correct_answer": "B",
        "knowledge_points": ["拼音"]}]},
        ensure_ascii=False)
    out = _run_extract(monkeypatch, tmp_path, raw, subject_hint="语文")
    assert len(out["questions"]) == 1
    q = out["questions"][0]
    assert q["question_text"] == "选出读音正确的一项"
    assert q["student_answer"] == "D" and q["correct_answer"] == "B"
    assert q["knowledge_points"] == ["拼音"]
    assert q["solution_steps"] == []  # 第一阶段不生成步骤
    assert q["subject"] == "语文"  # 上传时选的科目
    assert q["question_type"] == "" and q["observed_error"] == "" and q["error_reason"] == ""
    assert q["confidence"] == "medium" and q["needs_review"] is True
    # 没回 is_wrong 时按答案推断：错解 D ≠ 答案 B → 做错了
    assert q["is_wrong"] is True
    # 顶层保留第一道题，默认值同样补齐
    assert out["confidence"] == "medium" and out["needs_review"] is True


def test_long_steps_and_knowledge_points_truncated(monkeypatch, tmp_path):
    """步骤超过 3 步、知识点超过 2 个：后端截断到 3 步 / 2 个，不让输出无限长。"""
    raw = json.dumps({"questions": [{
        "question_text": "一道题", "student_answer": "A", "correct_answer": "B",
        "knowledge_points": ["点1", "点2", "点3"],
        "solution_steps": ["一", "二", "三", "四", "五"]}]}, ensure_ascii=False)
    out = _run_extract(monkeypatch, tmp_path, raw)
    q = out["questions"][0]
    assert q["knowledge_points"] == ["点1", "点2"]
    assert q["solution_steps"] == ["一", "二", "三"]


def test_legacy_full_field_response_still_works(monkeypatch, tmp_path):
    """旧格式（11 个字段全回）仍兼容：模型显式给的值保留，不被默认值覆盖。"""
    raw = json.dumps({"questions": [{
        "subject": "数学", "question_text": "1+1=?", "question_type": "计算题",
        "student_answer": "3", "correct_answer": "2",
        "observed_error": "算错", "error_reason": "进位错",
        "knowledge_points": ["加法"], "solution_steps": ["1+1=2"],
        "confidence": "high", "needs_review": False}]}, ensure_ascii=False)
    out = _run_extract(monkeypatch, tmp_path, raw, subject_hint="语文")
    q = out["questions"][0]
    assert q["subject"] == "数学" and q["question_type"] == "计算题"
    assert q["observed_error"] == "算错" and q["error_reason"] == "进位错"
    assert q["confidence"] == "high" and q["needs_review"] is False
    assert q["is_wrong"] is True  # 错解 3 ≠ 答案 2，推断为做错了


def test_upload_four_field_item_uses_uploaded_subject_and_defaults(monkeypatch):
    """上传端到端：4 字段返回建库，科目=上传时选的科目，置信度 medium，
    needs_review=1（进待审校），题型空；第一阶段返回时步骤是空的，第二阶段
    后台任务随后把步骤补进库里（失败步骤空、不丢题）。"""
    async def fake(*a, **k):
        return {"questions": [{
            "question_text": "选出读音正确的一项", "student_answer": "D",
            "correct_answer": "B", "knowledge_points": ["拼音"]}],
            "recognition_warnings": [], "ai_raw_json": "{}",
            "vision_model_used": "deepseek-flash"}

    async def fake_steps(*a, **k):
        return ["先看拼音", "再辨字形", "选 B"]

    monkeypatch.setattr(appmod.llm_mod, "vision_extract", fake)
    monkeypatch.setattr(appmod.llm_mod, "generate_solution_steps", fake_steps)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "语文"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    assert r.status_code == 200, r.text
    d = r.json()
    assert len(d["questions"]) == 1
    q = d["questions"][0]
    assert q["subject"] == "语文" and q["question_type"] == ""
    assert q["confidence"] == "medium" and q["needs_review"] == 1
    assert q["is_wrong"] is True  # 错解 D ≠ 答案 B → 做错了，默认勾选
    assert q["question_text"] == "选出读音正确的一项"
    assert q["solution_steps"] == []  # 第一阶段不阻塞：先回空步骤展示草稿
    # 后台第二阶段随后补步骤：轮询等它写库（最多 5 秒）
    import time as _time
    deadline = _time.monotonic() + 5
    got = client.get(f"/api/questions/{q['id']}?profile=1").json()
    while got["solution_steps"] != ["先看拼音", "再辨字形", "选 B"] and _time.monotonic() < deadline:
        _time.sleep(0.1)
        got = client.get(f"/api/questions/{q['id']}?profile=1").json()
    assert got["solution_steps"] == ["先看拼音", "再辨字形", "选 B"]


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
