"""提示词测试（Tristan 2026-12-06 11:00/11:01 定）：设置页提示词设置里，
家长改完提示词直接测——选一张图（不选就用语文示例图），按框里正在改的
整页提示词跑一次整页识别，只显示结果、不入库、不留卡；测完先贴 AI 原文
（原样，不加工、不摘要），再贴解析后的卡片（只原样呈现，不评判缺不缺字段）。

独立库 /tmp/wq_prompt_test.db，不碰共享测试库 /tmp/wq_test.db。
全部 mock，不联网、不用真 Key。
"""
import asyncio
import importlib.util
import io
import os
import sys

import pytest
from PIL import Image

BASE = os.path.dirname(os.path.dirname(__file__))
DB = "/tmp/wq_prompt_test.db"
for suffix in ("", "-wal", "-shm"):
    if os.path.exists(DB + suffix):
        os.remove(DB + suffix)
os.environ["WQ_DB"] = DB
sys.path.insert(0, BASE)

from fastapi.testclient import TestClient  # noqa: E402
import llm as llm_mod  # noqa: E402


def _load_app():
    spec = importlib.util.spec_from_file_location("app_prompttest", os.path.join(BASE, "app.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


appmod = _load_app()
admin = TestClient(appmod.app)
viewer = TestClient(appmod.app)

ADMIN_PASS = "admin12345"


def _login(c, username, password):
    r = c.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text


r = admin.post("/api/auth/register", json={"username": "admin", "password": ADMIN_PASS})
assert r.status_code == 200, r.text
r = admin.post("/api/admin/users", json={"username": "viewer", "password": "viewer123", "role": "user"})
assert r.status_code == 200, r.text
_login(viewer, "viewer", "viewer123")


def _img():
    b = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(b, "JPEG")
    return b.getvalue()


def _qcount(profile=1):
    return len(admin.get(f"/api/questions?profile={profile}").json())


RAW_REPLY = """#卡号 1
#题目
一、2+3=？
#配图
无
#孩子的手写答案
5
#这道题的正确答案
5
#批复
正确
#错因

#题目解析
2 加 3 等于 5。
#题目知识点
加法

---
#卡号：2
#题目
二、9-4=？
#配图
无
#孩子的手写答案
6
#这道题的正确答案
5
#批复
做错了
#错因

#题目解析
9 减 4 等于 5。
#题目知识点

核对说明：共 2 张
"""

FAKE_QUESTIONS = [
    {"question_text": "一、2+3=？", "student_answer": "5", "correct_answer": "5",
     "is_wrong": False, "error_type": "待判断", "error_reason": "",
     "knowledge_points": [], "explanation": "2 加 3 等于 5。",
     "topic_knowledge_points": ["加法"], "figure_text": "",
     "answer_status": "confident", "card_no": "1"},
    {"question_text": "二、9-4=？", "student_answer": "6", "correct_answer": "5",
     "is_wrong": True, "error_type": "概念不清", "error_reason": "",
     "knowledge_points": [], "explanation": "9 减 4 等于 5。",
     "topic_knowledge_points": [], "figure_text": "",
     "answer_status": "confident", "card_no": "2"},
]


def _fake_paper_factory(captured):
    async def fake_paper(image_path, subject="", grade="", config=None,
                         task_instruction=None, candidate_kps=None, error_types=None):
        captured.append({"image_path": image_path, "task_instruction": task_instruction})
        return {"questions": [dict(q) for q in FAKE_QUESTIONS],
                "recognition_warnings": [],
                "ai_raw_json": RAW_REPLY,
                "vision_model_used": "glm-5.3-flash"}
    return fake_paper


def test_llm_paper_task_instruction_override_sends_verbatim(monkeypatch, tmp_path):
    """只有提示词测试传 task_instruction 时才发那段文本（一字不改、不加补充）；
    不传仍走默认原文。生产录入不传，不受影响。"""
    img = tmp_path / "p.jpg"
    img.write_bytes(_img())
    captured = []

    async def fake_fallback(messages, config, total_timeout, **kw):
        captured.append(messages)
        return RAW_REPLY, "glm-5.3-flash"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    out = asyncio.run(llm_mod.vision_recognize_paper(
        str(img), config={"provider": "glm", "base_url": "x", "api_key": "k",
                          "vision_model": "glm-5.3-flash"},
        task_instruction="自定义提示词：只认第一题"))
    assert len(out["questions"]) == 2
    assert captured[0][0]["content"][0]["text"] == "自定义提示词：只认第一题"
    # 不传 task_instruction：还是 Tristan 的原文
    captured.clear()
    out2 = asyncio.run(llm_mod.vision_recognize_paper(
        str(img), config={"provider": "glm", "base_url": "x", "api_key": "k",
                          "vision_model": "glm-5.3-flash"}))
    assert len(out2["questions"]) == 2
    assert captured[0][0]["content"][0]["text"] == llm_mod.PAPER_TASK_PROMPT


def test_paper_test_upload_returns_raw_and_cards_no_db_write(monkeypatch):
    """上传一张图 + 框里的提示词：回 AI 原文（原样）、解析后的卡片（字段原样、
    不带 missing_fields）、stored=False；库里不留题。"""
    captured = []
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper",
                        _fake_paper_factory(captured))
    before = _qcount()
    r = admin.post("/api/prompts/paper/test",
                   files={"file": ("paper.jpg", _img(), "image/jpeg")},
                   data={"task_instruction": "框里正在改的提示词原文"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] is True
    assert d["stored"] is False
    assert d["count"] == 2
    assert d["prompt_source"] == "edited"
    assert d["ai_raw"] == RAW_REPLY  # AI 原文原样返回，不加工、不摘要
    assert d["vision_model_used"] == "glm-5.3-flash"
    q1, q2 = d["questions"]
    assert "missing_fields" not in q1 and "missing_fields" not in q2
    assert q1["card_no"] == "1"
    assert q1["question_text"] == "一、2+3=？" and q1["student_answer"] == "5"
    assert q1["correct_answer"] == "5" and q1["explanation"] == "2 加 3 等于 5。"
    assert q1["topic_knowledge_points"] == ["加法"]  # 做对的卡也有 #题目知识点
    assert q2["card_no"] == "2"
    assert q2["question_text"] == "二、9-4=？" and q2["student_answer"] == "6"
    assert q2["correct_answer"] == "5" and q2["explanation"] == "9 减 4 等于 5。"
    assert q2["topic_knowledge_points"] == [] and q2["error_reason"] == ""
    assert captured[0]["task_instruction"] == "框里正在改的提示词原文"
    assert _qcount() == before  # 不入库、不留卡


def test_paper_test_sample_image_no_upload(monkeypatch):
    """不选图就用语文示例图：同样跑一次识别、同样不入库。"""
    captured = []
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper",
                        _fake_paper_factory(captured))
    assert appmod.PROMPT_PAPER_TEST_SAMPLE.exists()
    r = admin.post("/api/prompts/paper/test", data={"task_instruction": "测示例图"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] is True and d["count"] == 2 and d["stored"] is False
    assert len(captured) == 1


def test_paper_test_empty_instruction_uses_default(monkeypatch):
    """task_instruction 为空串 = 没改，走默认原文（prompt_source=default）。"""
    captured = []
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper",
                        _fake_paper_factory(captured))
    r = admin.post("/api/prompts/paper/test",
                   files={"file": ("paper.jpg", _img(), "image/jpeg")},
                   data={"task_instruction": ""})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] is True and d["prompt_source"] == "default"
    assert captured[0]["task_instruction"] is None


def test_paper_test_bad_extension_400(monkeypatch):
    """非图片 400；不调 AI。"""
    captured = []
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper",
                        _fake_paper_factory(captured))
    r = admin.post("/api/prompts/paper/test",
                   files={"file": ("paper.txt", b"hello", "text/plain")},
                   data={"task_instruction": "x"})
    assert r.status_code == 400
    assert captured == []


def test_paper_test_llm_failure_returns_ok_false(monkeypatch):
    """AI 失败也返回 200 + ok=False，不入库、不抛 500。"""
    async def fake_fail(*a, **kw):
        raise llm_mod.LLMError("视觉调用超时")

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper", fake_fail)
    before = _qcount()
    r = admin.post("/api/prompts/paper/test",
                   files={"file": ("paper.jpg", _img(), "image/jpeg")},
                   data={"task_instruction": "x"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] is False and d["stored"] is False
    assert d["questions"] == [] and d["ai_raw"] == ""
    assert "超时" in d["message"]
    assert _qcount() == before


def test_paper_test_open_to_any_account(monkeypatch):
    """不分权限：普通账号也能测（和测试端口同一口径）。"""
    captured = []
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper",
                        _fake_paper_factory(captured))
    r = viewer.post("/api/prompts/paper/test", data={"task_instruction": "x"})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True


def test_paper_test_frontend_block_exists():
    """提示词设置页里有测试区：选图入口、两个测按钮、结果区、AI 原文区文案。"""
    html = open(os.path.join(BASE, "static", "index.html"), encoding="utf-8").read()
    assert 'id="prompt-paper-test-file"' in html
    assert 'onclick="testPaperPrompt(this,false)"' in html
    assert 'onclick="testPaperPrompt(this,true)"' in html
    assert 'id="prompt-paper-test-result"' in html
    assert "AI 原文" in html
    assert "testPaperPrompt" in html


def test_paper_test_no_file_falls_back_to_sample_instead_of_alert():
    """2026-12-06 16:37 Tristan 报：没选图点“上传并测一张图”只弹 alert 就没了；
    说明文案（不选就用语文示例图）与后端（file=None 走示例图）本来就是自动
    用示例图，只前端 alert+return 把路拦了。修后：没选图自动当示例图测，
    不再弹那个 alert、不再 return。"""
    html = open(os.path.join(BASE, "static", "index.html"), encoding="utf-8").read()
    assert "请先选一张试卷图" not in html
    assert "if(!useSample&&(!f||!f.files.length)) useSample=true;" in html
