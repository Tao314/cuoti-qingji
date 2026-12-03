"""第二阶段 AI 分析测试（2026-12-02 Tristan 定）：第一阶段只录题目 + 孩子答案；
第二阶段对每道题单独做 AI 分析，用另一套提示词 ANALYZE_SYSTEM_PROMPT
（文本模型，不传图），分析出正确答案、错因、知识点、正确步骤（最多 3 步），
补到这道题上。分析失败不丢题，字段留空可后补；只补空字段，人工已填的不覆盖。
_llm 层全部 mock，不联网、不用真 Key；上传那条走 mock 的 vision_extract /
analyze_question。"""
import asyncio
import io
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

import app as appmod  # noqa: E402
import llm as llm_mod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)


def _img():
    b = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(b, "JPEG")
    return b.getvalue()


def _cfg():
    return {"provider": "deepseek", "base_url": "x", "api_key": "k",
            "text_model": "deepseek-chat"}


def _run_analyze(monkeypatch, raw, **kw):
    async def fake_call(model, messages, base_url, api_key, **kw2):
        return raw

    monkeypatch.setattr(llm_mod, "_call", fake_call)
    return asyncio.run(llm_mod.analyze_question(
        "选出读音正确的一项", "D", subject="语文", config=_cfg(), **kw))


def test_analyze_prompt_is_separate_and_text_only(monkeypatch):
    """分析提示词单独放 ANALYZE_SYSTEM_PROMPT，不和视觉提示词混在一起；
    只传题目 + 孩子答案的文本，不发图；要答案、错因、知识点、步骤 4 样。"""
    assert llm_mod.ANALYZE_SYSTEM_PROMPT != llm_mod.VISION_SYSTEM_PROMPT
    assert "image_url" not in llm_mod.ANALYZE_SYSTEM_PROMPT
    for field in ("correct_answer", "error_reason",
                  "knowledge_points", "solution_steps"):
        assert field in llm_mod.ANALYZE_SYSTEM_PROMPT, field
    captured = []

    async def fake_call(model, messages, base_url, api_key, **kw):
        captured.append(messages)
        return json.dumps({"correct_answer": "B", "error_reason": "拼音认错",
                           "knowledge_points": ["拼音"],
                           "solution_steps": ["先看拼音", "选 B"]},
                          ensure_ascii=False)

    monkeypatch.setattr(llm_mod, "_call", fake_call)
    out = asyncio.run(llm_mod.analyze_question(
        "选出读音正确的一项", "D", subject="语文", config=_cfg()))
    assert out["correct_answer"] == "B" and out["error_reason"] == "拼音认错"
    assert out["knowledge_points"] == ["拼音"]
    assert out["solution_steps"] == ["先看拼音", "选 B"]
    blob = json.dumps(captured, ensure_ascii=False)
    assert "image_url" not in blob and "base64" not in blob
    assert "选出读音正确的一项" in blob and "D" in blob


def test_analyze_truncates_and_failure_returns_empty(monkeypatch):
    """知识点超 2 个、步骤超 3 步截断；调用失败/返回不合法时全空、不抛异常。"""
    out = _run_analyze(monkeypatch, json.dumps({
        "correct_answer": "B", "error_reason": "错了",
        "knowledge_points": ["点1", "点2", "点3"],
        "solution_steps": ["一", "二", "三", "四"]}, ensure_ascii=False))
    assert out["knowledge_points"] == ["点1", "点2"]
    assert out["solution_steps"] == ["一", "二", "三"]

    async def fake_bad(model, messages, base_url, api_key, **kw):
        raise llm_mod.LLMError("限流 429")

    monkeypatch.setattr(llm_mod, "_call", fake_bad)
    out = asyncio.run(llm_mod.analyze_question(
        "一道题", "A", subject="数学", config=_cfg()))
    assert out == {"correct_answer": "", "error_reason": "",
                   "knowledge_points": [], "solution_steps": []}


def _upload_one(monkeypatch, analyze):
    async def fake_vision(*a, **k):
        return {"questions": [{
            "question_text": "选出读音正确的一项", "student_answer": "D",
            "correct_answer": "", "knowledge_points": [], "is_wrong": True,
            "bbox": [0, 0, 1000, 1000]}],
            "recognition_warnings": [], "ai_raw_json": "{}",
            "vision_model_used": "deepseek-flash"}

    monkeypatch.setattr(appmod.llm_mod, "vision_extract", fake_vision)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", analyze)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "语文"},
                    files={"file": ("t.jpg", _img(), "image/jpeg")})
    assert r.status_code == 200, r.text
    return r.json()["questions"][0]


def _confirm(qid, **fields):
    """收录确认：确认后才建分析任务（未确认不分析）。"""
    body = {"question_text": "选出读音正确的一项", "student_answer": "D",
            "correct_answer": "B", "knowledge_points": [], "solution_steps": []}
    body.update(fields)
    r = client.post(f"/api/questions/{qid}/confirm?profile=1", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _drive_worker():
    """把待处理任务跑完（失败重试最多 3 次也跑完；确认时的 kick 可能已抢跑，
    领任务是原子操作，重复跑安全）。"""
    while asyncio.run(appmod._process_ai_tasks_once()):
        pass


def _wait_for(qid, pred, timeout=5):
    deadline = time.monotonic() + timeout
    got = client.get(f"/api/questions/{qid}?profile=1").json()
    while not pred(got) and time.monotonic() < deadline:
        time.sleep(0.1)
        got = client.get(f"/api/questions/{qid}?profile=1").json()
    return got


def test_backfill_analysis_fills_empty_fields(monkeypatch):
    """收录确认后才建分析任务，Worker 跑完把答案、错因、知识点、步骤补进库；
    孩子答案 D ≠ 答案 B，is_wrong 仍是 true。上传后未确认不建任务、不分析。"""
    async def fake_analyze(*a, **k):
        return {"correct_answer": "B", "error_reason": "拼音认错",
                "knowledge_points": ["拼音"],
                "solution_steps": ["先看拼音", "选 B"]}

    q = _upload_one(monkeypatch, fake_analyze)
    assert q["correct_answer"] == ""  # 第一阶段先回空
    assert client.get(f"/api/analysis/tasks?question_id={q['id']}").json() == []
    _confirm(q["id"])  # 确认时家长补正确答案 B（端点要求必填），错因/知识点/步骤留空等分析补
    _drive_worker()
    got = _wait_for(q["id"], lambda g: g["error_reason"] == "拼音认错")
    assert got["correct_answer"] == "B" and got["error_reason"] == "拼音认错"
    assert got["knowledge_points"] == ["拼音"]
    assert got["solution_steps"] == ["先看拼音", "选 B"]
    assert got["is_wrong"] is True


def test_backfill_analysis_recomputes_is_wrong(monkeypatch):
    """分析出答案后重算 is_wrong：孩子答案写对了就不是错题，默认勾选随之改。"""
    async def fake_analyze(*a, **k):
        return {"correct_answer": "D", "error_reason": "",
                "knowledge_points": ["拼音"], "solution_steps": ["就是 D"]}

    q = _upload_one(monkeypatch, fake_analyze)
    _confirm(q["id"], correct_answer="D")  # 确认时家长补答案 D，和孩子答案一致
    _drive_worker()
    got = _wait_for(q["id"], lambda g: g["error_reason"] == "" and g["is_wrong"] is False)
    assert got["correct_answer"] == "D"
    assert got["is_wrong"] is False


def test_backfill_analysis_never_overwrites_manual_values(monkeypatch):
    """人工已填的答案不被分析覆盖：确认时人工补了答案 C，分析回 B 也只补
    空的错因/知识点/步骤，答案保持 C。"""
    async def fake_analyze(*a, **k):
        return {"correct_answer": "B", "error_reason": "拼音认错",
                "knowledge_points": ["拼音"], "solution_steps": ["选 B"]}

    q = _upload_one(monkeypatch, fake_analyze)
    _confirm(q["id"], correct_answer="C")  # 确认时人工补答案
    _drive_worker()
    got = _wait_for(q["id"], lambda g: g["error_reason"] == "拼音认错")
    assert got["correct_answer"] == "C"  # 人工填的不覆盖
    assert got["error_reason"] == "拼音认错"
    assert got["solution_steps"] == ["选 B"]


def test_backfill_analysis_failure_keeps_question(monkeypatch):
    """分析失败：题不丢，字段留空可后补；任务有限重试（3 次）后标 failed，
    题目 analysis_status='failed'，可手动重试。"""
    async def fake_analyze(*a, **k):
        raise llm_mod.LLMError("限流 429")

    q = _upload_one(monkeypatch, fake_analyze)
    _confirm(q["id"])
    _drive_worker()
    got = _wait_for(q["id"], lambda g: g["analysis_status"] == "failed")
    assert got["question_text"] == "选出读音正确的一项"
    # 确认时家长填的答案 B 还在；分析补的错因/步骤没补上，留空可后补
    assert got["correct_answer"] == "B"
    assert got["error_reason"] == "" and got["solution_steps"] == [] and got["knowledge_points"] == []
    tasks = client.get(f"/api/analysis/tasks?question_id={q['id']}").json()
    assert tasks and tasks[0]["status"] == "failed" and tasks[0]["retry_count"] == 3
    assert "限流 429" in (tasks[0]["error_message"] or "")
