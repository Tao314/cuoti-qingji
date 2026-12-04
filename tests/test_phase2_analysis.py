"""第二阶段 AI 分析测试（2026-12-02 Tristan 定，2026-12-03 ChatGPT 方案改）：
第一阶段一次调用做完识别题目 + 孩子答案 + 简洁正确答案 + 定位区域；
第二阶段对每道题单独做 AI 分析，用另一套提示词 ANALYZE_SYSTEM_PROMPT
（文本模型，不传图），只补错因、知识点、正确步骤（最多 3 步），不再算答案；
正确答案家长确认的优先，没有就用第一阶段的初判。分析失败不丢题，字段留空
可后补；只补空字段，人工已填的不覆盖。
_llm 层全部 mock，不联网、不用真 Key；上传那条走 mock 的切题接口
（第一步只切题、不建分析任务），确认时才建分析任务、Worker 补字段。"""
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
    # 随机噪声 1000x1000：切片 sha 不撞共享测试库里的旧卡。
    Image.frombytes("RGB", (1000, 1000), os.urandom(1000 * 1000 * 3)).save(b, "JPEG")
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
    只传题目 + 孩子答案 + 正确答案的文本，不发图；只补错因、知识点、
    步骤 3 样，不再算答案。"""
    assert llm_mod.ANALYZE_SYSTEM_PROMPT != llm_mod.VISION_SYSTEM_PROMPT
    assert "image_url" not in llm_mod.ANALYZE_SYSTEM_PROMPT
    for field in ("error_reason", "knowledge_points", "solution_steps"):
        assert field in llm_mod.ANALYZE_SYSTEM_PROMPT, field
    assert "correct_answer" not in llm_mod.ANALYZE_SYSTEM_PROMPT
    captured = []

    async def fake_call(model, messages, base_url, api_key, **kw):
        captured.append(messages)
        return json.dumps({"error_reason": "拼音认错",
                           "knowledge_points": ["拼音"],
                           "solution_steps": ["先看拼音", "选 B"]},
                          ensure_ascii=False)

    monkeypatch.setattr(llm_mod, "_call", fake_call)
    out = asyncio.run(llm_mod.analyze_question(
        "选出读音正确的一项", "D", subject="语文", config=_cfg(),
        correct_answer="B"))
    assert out == {"error_reason": "拼音认错", "error_type": "",
                   "error_type_secondary": "", "knowledge_points": ["拼音"],
                   "solution_steps": ["先看拼音", "选 B"]}
    assert "correct_answer" not in out
    blob = json.dumps(captured, ensure_ascii=False)
    assert "image_url" not in blob and "base64" not in blob
    assert "选出读音正确的一项" in blob and "D" in blob
    assert "B" in blob  # 正确答案当上下文给，不用再算


def test_analyze_truncates_and_failure_returns_empty(monkeypatch):
    """知识点超 2 个、步骤超 3 步截断；调用失败/返回不合法时全空、不抛异常。"""
    out = _run_analyze(monkeypatch, json.dumps({
        "correct_answer": "B", "error_reason": "错了",
        "knowledge_points": ["点1", "点2", "点3"],
        "solution_steps": ["一", "二", "三", "四"]}, ensure_ascii=False))
    assert out == {"error_reason": "错了", "error_type": "",
                   "error_type_secondary": "", "knowledge_points": ["点1", "点2"],
                   "solution_steps": ["一", "二", "三"]}  # 答案字段第二阶段不再回
    assert "correct_answer" not in out

    async def fake_bad(model, messages, base_url, api_key, **kw):
        raise llm_mod.LLMError("限流 429")

    monkeypatch.setattr(llm_mod, "_call", fake_bad)
    out = asyncio.run(llm_mod.analyze_question(
        "一道题", "A", subject="数学", config=_cfg()))
    assert out == {"error_reason": "", "error_type": "",
                   "error_type_secondary": "",
                   "knowledge_points": [], "solution_steps": []}


def _upload_one(monkeypatch, analyze):
    """上传直接识别先失败：留 1 张空文本 failed 卡，不建分析任务。"""
    async def fake_fail(*a, **k):
        raise llm_mod.LLMError("单题识别失败：模型没返回可用内容")

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", fake_fail)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", analyze)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "语文"},
                    files={"file": ("t.jpg", _img(), "image/jpeg")})
    assert r.status_code == 200, r.text
    return r.json()["questions"][0]


def _confirm(qid, **fields):
    """收录确认：确认时建分析任务；确认时家长核对答案，
    记 confirmed_answer，第二阶段优先用它判题。"""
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
    """上传识别失败留空文本卡、不建分析任务；确认时建任务，Worker 跑完把错因、知识点、
    步骤补进库；正确答案确认时家长补 B；孩子答案 D ≠ 答案 B，
    is_wrong 仍是待判断（确认时家长没判，分析回填不动它）。"""
    async def fake_analyze(*a, **k):
        return {"error_reason": "拼音认错",
                "knowledge_points": ["拼音"],
                "solution_steps": ["先看拼音", "选 B"]}

    q = _upload_one(monkeypatch, fake_analyze)
    assert q["correct_answer"] == ""  # 第一步只切题，文本全空
    assert q["question_text"] == ""
    assert client.get(f"/api/analysis/tasks?question_id={q['id']}").json() == []
    _confirm(q["id"])  # 确认时家长补正确答案 B（端点要求必填），错因/知识点/步骤留空等分析补
    tasks = client.get(f"/api/analysis/tasks?question_id={q['id']}").json()
    assert len(tasks) == 1 and tasks[0]["status"] in ("pending", "processing", "success")
    _drive_worker()
    got = _wait_for(q["id"], lambda g: g["error_reason"] == "拼音认错")
    assert got["correct_answer"] == "B" and got["error_reason"] == "拼音认错"
    assert got["knowledge_points"] == ["拼音"]
    assert got["solution_steps"] == ["先看拼音", "选 B"]
    assert got["is_wrong"] is None


def test_backfill_analysis_never_changes_is_wrong(monkeypatch):
    """分析回填不再动 is_wrong（2026-12-04 Tristan 定：判对错只认 AI 的判 /
    家长确认的判，不按答案字符串重算）：家长确认时显式判答对，
    分析补完错因/知识点/步骤后判仍是答对。"""
    async def fake_analyze(*a, **k):
        return {"error_reason": "",
                "knowledge_points": ["拼音"], "solution_steps": ["就是 D"]}

    q = _upload_one(monkeypatch, fake_analyze)
    _confirm(q["id"], correct_answer="D", is_wrong=False)  # 家长显式判答对
    _drive_worker()
    got = _wait_for(q["id"], lambda g: g["is_wrong"] is False)
    assert got["correct_answer"] == "D"
    assert got["is_wrong"] is False
    assert got["solution_steps"] == ["就是 D"]


def test_backfill_analysis_never_overwrites_manual_values(monkeypatch):
    """人工已填的答案不被分析覆盖：确认时人工补了答案 C，分析只补
    空的错因/知识点/步骤，答案保持 C。"""
    async def fake_analyze(*a, **k):
        return {"error_reason": "拼音认错",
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
