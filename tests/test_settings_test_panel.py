"""系统设置页“测试端口”（2026-12-04 Tristan 定）：LLM 连通测试（耗时+返回摘要）、
识别测试、文本拆卡测试、接口自检，确认入库才建草稿。

独立库 /tmp/wq_testpanel_test.db（test_auth.py 同款做法），不碰共享测试库
/tmp/wq_test.db：全量跑时各文件串行，但别的子代理可能同时跑全量，共享库
会被并发写坏；本文件隔离自测。全部 mock，不联网、不用真 Key。
"""
import asyncio
import importlib.util
import io
import os
import sys

import pytest
from PIL import Image

BASE = os.path.dirname(os.path.dirname(__file__))
DB = "/tmp/wq_testpanel_test.db"
for suffix in ("", "-wal", "-shm"):
    if os.path.exists(DB + suffix):
        os.remove(DB + suffix)
os.environ["WQ_DB"] = DB
sys.path.insert(0, BASE)

from fastapi.testclient import TestClient  # noqa: E402
import llm as llm_mod  # noqa: E402


def _load_app():
    spec = importlib.util.spec_from_file_location("app_testpanel", os.path.join(BASE, "app.py"))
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

CFG = {"provider": "glm", "base_url": "https://open.bigmodel.cn/api/paas/v4",
       "api_key": "test-key", "vision_model": "glm-5.3-flash",
       "vision_fallback_model": "", "text_model": "glm-4.7-flash"}


def _img():
    b = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(b, "JPEG")
    return b.getvalue()


def _qcount(profile=1):
    return len(admin.get(f"/api/questions?profile={profile}").json())


# ---------- 1 · LLM 连通测试：耗时 + 返回摘要 ----------

def test_ping_detailed_reports_elapsed_and_reply(monkeypatch):
    """test_ping_detailed：文本/视觉各报耗时（毫秒）和返回摘要，旧 test_ping
    四元组口径不变（消息文案与原来逐字相同）。"""

    async def fake_call(model, messages, base_url, api_key, timeout=None,
                        json_mode=True, **kw):
        await asyncio.sleep(0.01)
        return "ok"

    async def fake_vision(messages, config, total_timeout, **kw):
        await asyncio.sleep(0.01)
        return "ok", config["vision_model"]

    monkeypatch.setattr(llm_mod, "_call", fake_call)
    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_vision)
    d = asyncio.run(llm_mod.test_ping_detailed(CFG))
    assert d["ok"] is True
    assert d["text"]["ok"] is True and d["text"]["reply"] == "ok"
    assert d["text"]["elapsed_ms"] >= 0
    assert d["vision"]["ok"] is True and d["vision"]["reply"] == "ok"
    assert d["vision"]["elapsed_ms"] >= 0
    assert d["vision"]["model_used"] == "glm-5.3-flash"
    assert d["elapsed_ms"] >= d["text"]["elapsed_ms"]
    ok, msg, vision_ok, vision_msg = asyncio.run(llm_mod.test_ping(CFG))
    assert ok is True and vision_ok is True
    assert "文本：连接正常" in msg and "视觉：连接正常" in msg


def test_settings_test_endpoint_returns_timing(monkeypatch):
    """POST /api/settings/test：旧字段全留（ok/message/vision_ok），新加
    文本/视觉耗时与返回摘要、实际用到的视觉模型。"""

    async def fake_detailed(config):
        return {"ok": True, "provider": "glm", "text_model": "glm-4.7-flash",
                "vision_model": "glm-5.3-flash", "elapsed_ms": 300,
                "text": {"ok": True, "elapsed_ms": 120, "reply": "ok", "message": "连接正常"},
                "vision": {"ok": True, "elapsed_ms": 180, "reply": "ok",
                           "message": "连接正常", "model_used": "glm-5.3-flash"}}

    monkeypatch.setattr(appmod.llm_mod, "test_ping_detailed", fake_detailed)
    r = admin.post("/api/settings/test", json={"llm_provider": "glm"})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["ok"] is True and b["vision_ok"] is True
    assert b["text_elapsed_ms"] == 120 and b["text_reply"] == "ok"
    assert b["vision_elapsed_ms"] == 180 and b["vision_reply"] == "ok"
    assert b["vision_model_used"] == "glm-5.3-flash" and b["elapsed_ms"] == 300


# ---------- 2 · 识别测试：不入库；切题+逐道识别；兜底整张直认 ----------

def test_recognize_test_does_not_write_db(monkeypatch):
    """识别测试：切题 1 道→切片识别出题干/答案/判对；不写 questions 表；
    返回 sliced_count、切题耗时、总耗时、视觉模型。"""

    async def fake_slice(image_path, config=None, **kw):
        return {"regions": [{"bbox": [0, 0, 500, 500], "bbox_status": "ok"}],
                "recognition_warnings": [], "ai_raw_json": "{}",
                "vision_model_used": "glm-5.3-flash"}

    async def fake_card(image_path, subject="", grade="", config=None, **kw):
        return {"question_text": "2(x+3)=14，x=?", "student_answer": "x=5",
                "correct_answer": "x=4", "is_wrong": True, "options": [],
                "error_type": "计算操作错误", "error_type_secondary": "",
                "error_reason": "去括号漏乘", "knowledge_points": ["去括号"],
                "solution_steps": ["2x+6=14"], "answer_status": "confident",
                "figure_bbox": None, "ai_raw_json": "{}",
                "vision_model_used": "glm-5.3-flash"}

    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", fake_slice)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", fake_card)
    before = _qcount()
    r = admin.post("/api/settings/test/recognize",
                   data={"profile": 1, "subject": "数学"},
                   files={"file": ("test.jpg", _img(), "image/jpeg")})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["ok"] is True and b["stored"] is False
    assert b["count"] == 1 and b["sliced_count"] == 1
    q = b["questions"][0]
    assert q["question_text"] == "2(x+3)=14，x=?"
    assert q["student_answer"] == "x=5" and q["correct_answer"] == "x=4"
    assert q["is_wrong"] is True  # 模型判做错
    assert q["error_type"] == "计算操作错误"
    assert b["elapsed_ms"] >= 0 and b["slice_elapsed_ms"] >= 0
    assert b["vision_model_used"] == "glm-5.3-flash"
    assert _qcount() == before  # 测试结果不进题库


def test_recognize_test_falls_back_to_whole_image(monkeypatch):
    """切题调不通时改走整张图直接识别（和上传同一兜底），仍不入库。"""
    calls = []

    async def fake_slice(image_path, config=None, **kw):
        raise RuntimeError("slice boom")

    async def fake_card(image_path, subject="", grade="", config=None, **kw):
        calls.append(image_path)
        return {"question_text": "整张图一道题", "student_answer": "",
                "correct_answer": "x=4", "is_wrong": False, "options": [],
                "error_type": "待判断", "error_type_secondary": "",
                "error_reason": "", "knowledge_points": [],
                "solution_steps": [], "answer_status": "not_applicable",
                "figure_bbox": None, "ai_raw_json": "{}",
                "vision_model_used": "glm-5.3-flash"}

    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", fake_slice)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", fake_card)
    before = _qcount()
    r = admin.post("/api/settings/test/recognize",
                   data={"profile": 1, "subject": "数学"},
                   files={"file": ("test.jpg", _img(), "image/jpeg")})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["ok"] is True and b["count"] == 1 and len(calls) == 1
    assert b["questions"][0]["question_text"] == "整张图一道题"
    assert b["questions"][0]["is_wrong"] is False  # 没写答案=没做，不算做错
    assert any("切题失败" in w for w in b["warnings"])
    assert _qcount() == before


def test_recognize_test_all_fail_returns_ok_false(monkeypatch):
    """切片和直接识别都失败：返回 200 + ok=False，原因写清，不入库。"""

    async def fake_slice(image_path, config=None, **kw):
        raise RuntimeError("slice boom")

    async def fake_card(image_path, subject="", grade="", config=None, **kw):
        raise RuntimeError("vision boom")

    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", fake_slice)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", fake_card)
    before = _qcount()
    r = admin.post("/api/settings/test/recognize",
                   data={"profile": 1, "subject": "数学"},
                   files={"file": ("test.jpg", _img(), "image/jpeg")})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["ok"] is False and b["count"] == 0
    assert "直接识别也失败" in b["message"] or "vision boom" in b["message"]
    assert _qcount() == before


# ---------- 3 · 文本拆卡测试：复用 parse_text_entry，不入库 ----------

TEXT_SAMPLE = """题号：1
题目内容：2(x+3)=14，x=？
孩子答案：x=5
正确答案：x=4
错因：计算操作错误
知识点：去括号
---
题号：2
题目内容：3y-7=11，y=？
孩子答案：y=6
"""

def test_text_split_preview_does_not_write_db():
    before = _qcount()
    r = admin.post("/api/settings/test/text-split", json={"text": TEXT_SAMPLE})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["ok"] is True and b["stored"] is False and b["count"] == 2
    assert b["entries"][0]["question_text"] == "2(x+3)=14，x=？"
    assert b["entries"][0]["missing_fields"] == []
    assert b["entries"][0]["is_wrong"] is True
    # 第 2 道缺正确答案和知识点，进缺失清单
    assert "correct_answer" in b["entries"][1]["missing_fields"]
    assert "knowledge_points" in b["entries"][1]["missing_fields"]
    assert b["incomplete_count"] == 1
    assert _qcount() == before


def test_text_split_rejects_bad_text():
    r = admin.post("/api/settings/test/text-split", json={"text": "没有题号的文本"})
    assert r.status_code == 400
    assert "题号" in r.json()["detail"]
    r = admin.post("/api/settings/test/text-split", json={"text": "   "})
    assert r.status_code == 400


# ---------- 确认入库：点确认才建草稿，空题干跳过 ----------

def test_confirm_inserts_drafts_and_skips_empty():
    before = _qcount()
    r = admin.post("/api/settings/test/confirm", json={
        "profile": 1, "subject": "数学", "questions": [
            {"question_text": "2(x+3)=14，x=?", "student_answer": "x=5",
             "correct_answer": "x=4", "error_type": "计算操作错误",
             "error_reason": "", "knowledge_points": ["去括号"],
             "solution_steps": ["2x+6=14"]},
            {"question_text": "   ", "student_answer": "", "correct_answer": ""}]})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["inserted"] == 1 and b["skipped"] == 1
    assert _qcount() == before + 1
    q = admin.get(f"/api/questions/{b['question_ids'][0]}?profile=1").json()
    assert q["recognition_status"] == "draft"  # 草稿，学科页核对确认后才进题库
    assert q["error_type"] == "计算操作错误"
    assert q["is_wrong"] is None  # 提交里没带 is_wrong，AI 没判 → 待判断


# ---------- 4 · 接口自检 ----------

def test_self_check_all_ok():
    r = admin.get("/api/settings/test/self-check?profile=1")
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["ok"] is True
    keys = [i["key"] for i in b["items"]]
    assert keys == ["health", "questions", "review"]
    assert all(i["ok"] for i in b["items"])
    assert all(i["detail"] for i in b["items"])


def test_self_check_bad_profile_explains_reason():
    r = admin.get("/api/settings/test/self-check?profile=999")
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["ok"] is False
    by_key = {i["key"]: i for i in b["items"]}
    assert by_key["health"]["ok"] is True  # 健康检查本身没坏
    assert by_key["questions"]["ok"] is False and by_key["questions"]["reason"]
    assert by_key["review"]["ok"] is False and by_key["review"]["reason"]
    assert "trash" not in by_key  # 回收站已取消，自检不再有这一项


# ---------- 权限：测试端口不分权限，任何账号都能用 ----------

def test_test_panel_open_to_any_account(monkeypatch):
    """测试端口不分权限（2026-12-05 18:19 Tristan 定）：普通账号调识别测试/
    拆卡测试/确认入库/接口自检都是 200，不再 403。"""
    async def fake_slice(image_path, config=None, **kw):
        return {"regions": [{"bbox": [0, 0, 500, 500], "bbox_status": "ok"}],
                "recognition_warnings": [], "ai_raw_json": "{}",
                "vision_model_used": "glm-5.3-flash"}

    async def fake_card(image_path, subject="", grade="", config=None, **kw):
        return {"question_text": "2(x+3)=14，x=?", "student_answer": "x=5",
                "correct_answer": "x=4", "is_wrong": True, "options": [],
                "error_type": "计算操作错误", "error_type_secondary": "",
                "error_reason": "去括号漏乘", "knowledge_points": ["去括号"],
                "solution_steps": ["2x+6=14"], "answer_status": "confident",
                "figure_bbox": None, "ai_raw_json": "{}",
                "vision_model_used": "glm-5.3-flash"}

    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", fake_slice)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", fake_card)
    r = viewer.post("/api/settings/test/text-split",
                    json={"text": TEXT_SAMPLE})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    r = viewer.post("/api/settings/test/recognize",
                    data={"profile": 1, "subject": "数学"},
                    files={"file": ("test.jpg", _img(), "image/jpeg")})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True and r.json()["stored"] is False
    before = _qcount()
    r = viewer.post("/api/settings/test/confirm",
                    json={"profile": 1, "questions": [
                        {"question_text": "x=?"}]})
    assert r.status_code == 200, r.text
    assert r.json()["inserted"] == 1 and _qcount() == before + 1
    r = viewer.get("/api/settings/test/self-check?profile=1")
    assert r.status_code == 200, r.text


# ---------- 前端：入口只在系统设置页，任何账号都能进 ----------

def test_frontend_test_panel_only_in_settings_open_to_all():
    html = open(os.path.join(BASE, "static", "index.html"), encoding="utf-8").read()
    i = html.index('id="test-panel-card"')
    assert 'style="display:none"' in html[i:i + 80]  # 默认隐藏
    # 卡片在设置 section 内（sec-settings 之后、提示词卡片之前）；
    # 2026-12-04 起菜单里也写着“提示词设置”，改按提示词卡片 id 定位。
    assert html.index('id="sec-settings"') < i < html.index('id="settings-card-prompts"')
    assert "测试端口" in html[i:i + 200]
    assert "不入库" in html[i:i + 800]
    assert "确认入库" in html
    # 不分权限（2026-12-05 18:19 定）：测试端口菜单项默认就显示，不按角色显隐；
    # loadSettings 里不再有按 ME.role 控制的开关。
    j = html.index('id="settings-menu-test"')
    assert 'style="display:none"' not in html[j:j + 80]
    k = html.index("async function loadSettings()")
    assert "settingsTestVisible" not in html[k:k + 1500]
    assert "role===" not in html[k:k + 1500]
    # 四块都在：LLM 连通 / 识别测试 / 文本拆卡 / 接口自检
    for name in ("testLLMPanel", "testRecognize", "testTextSplit", "runSelfCheck",
                 "confirmTestPreview", "test-recog-file", "test-text-input"):
        assert name in html, name
