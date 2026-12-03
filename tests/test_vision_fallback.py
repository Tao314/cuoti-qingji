"""视觉模型兜底链测试：主模型 429 时换模型再试，报错带 GLM 的 code/message。
全部 mock httpx，不联网、不用真 Key；429 不睡不重试，立刻换模型。"""
import asyncio
import io
import os
import sys

import httpx
import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

import llm as llm_mod  # noqa: E402
import settings_store as settings  # noqa: E402

CFG = {"provider": "glm", "base_url": "https://open.bigmodel.cn/api/paas/v4",
       "api_key": "test-key", "vision_model": "glm-5.3-flash",
       "vision_fallback_model": "", "text_model": "glm-4.7-flash"}

GOOD_JSON = ('{"subject": "语文", "question_text": "选出读音正确的一项", '
             '"question_type": "选择题", "student_answer": "D", "correct_answer": "B", '
             '"observed_error": "选错", "error_reason": "", "knowledge_points": ["拼音"], '
             '"solution_steps": ["看拼音"], "recognition_warnings": [], '
             '"confidence": "high", "needs_review": false}')


class FakeResp:
    def __init__(self, status, content=None, err=None):
        self.status_code = status
        self.headers = {}
        self._content = content
        self._err = err
        self.text = "" if err is None else str(err)

    def json(self):
        if self._err is not None:
            return {"error": self._err}
        return {"choices": [{"message": {"content": self._content}}]}


class FakeClient:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, headers=None, json=None):
        self.calls.append(json)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _run(coro):
    return asyncio.run(coro)


def _patch(monkeypatch, script):
    client = FakeClient(script)
    monkeypatch.setattr(llm_mod.httpx, "AsyncClient",
                        lambda timeout=None: client)
    return client


def _img(tmp_path):
    img = tmp_path / "t.jpg"
    b = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(b, "JPEG")
    img.write_bytes(b.getvalue())
    return str(img)


def _err429_1302():
    return {"code": 1302, "message": "该模型当前访问量过大，请您稍后再试"}


def test_default_vision_model_is_glm_5_3_flash():
    """默认视觉模型是 glm-5.3-flash：llm.py 环境变量默认、settings_store 默认、
    空配置走兜底链时首位都是它。"""
    assert llm_mod.GLM_VISION_MODEL == "glm-5.3-flash"
    assert settings.DEFAULTS["glm_vision_model"] == "glm-5.3-flash"
    assert llm_mod.vision_fallback_chain({}) == [
        "glm-5.3-flash", "glm-4.6v-flash", "glm-4v-flash", "glm-4.1v-thinking-flash"]


def test_fallback_chain_defaults():
    """留空=默认链：glm-5.3-flash → glm-4.6v-flash → glm-4v-flash → glm-4.1v-thinking-flash。"""
    assert llm_mod.vision_fallback_chain(CFG) == [
        "glm-5.3-flash", "glm-4.6v-flash", "glm-4v-flash", "glm-4.1v-thinking-flash"]


def test_fallback_chain_custom_backup_only():
    """填了备用模型：只用 [主模型, 填的那个]，不走默认链其余模型。"""
    cfg = dict(CFG, vision_fallback_model="glm-4v-flash")
    assert llm_mod.vision_fallback_chain(cfg) == ["glm-5.3-flash", "glm-4v-flash"]


def test_vision_429_falls_back_to_second_model(tmp_path, monkeypatch):
    """主模型 429（code 1302）时立刻换 glm-4.6v-flash，第二发成功；
    每个模型只调 1 次，不睡、不重试同一模型；返回记 vision_model_used。"""
    client = _patch(monkeypatch, [FakeResp(429, err=_err429_1302()),
                                  FakeResp(200, GOOD_JSON)])
    out = _run(llm_mod.vision_extract(_img(tmp_path), subject_hint="语文", config=CFG))
    assert out["correct_answer"] == ""  # 第一阶段只录题目+孩子答案，不输出正确答案
    assert out["vision_model_used"] == "glm-4.6v-flash"
    assert len(client.calls) == 2
    assert [c["model"] for c in client.calls] == ["glm-5.3-flash", "glm-4.6v-flash"]


def test_vision_all_models_429_reports_code(tmp_path, monkeypatch):
    """四个模型都 429：共 4 发，报错里带 GLM 的 code 1302 和原话，不只写“限流 429”。"""
    client = _patch(monkeypatch, [FakeResp(429, err=_err429_1302())] * 4)
    with pytest.raises(llm_mod.LLMError) as e:
        _run(llm_mod.vision_extract(_img(tmp_path), subject_hint="语文", config=CFG))
    assert len(client.calls) == 4
    assert "1302" in str(e.value)
    assert "访问量过大" in str(e.value)
    assert "glm-4.1v-thinking-flash" in str(e.value)


def test_vision_non_429_does_not_fallback(tmp_path, monkeypatch):
    """401 不是配额问题：只调 1 次，不换模型白烧调用，报错带服务端原话。"""
    client = _patch(monkeypatch, [FakeResp(401, err={"code": "invalid_api_key",
                                                     "message": "invalid api key"})])
    with pytest.raises(llm_mod.LLMError) as e:
        _run(llm_mod.vision_extract(_img(tmp_path), subject_hint="语文", config=CFG))
    assert len(client.calls) == 1
    assert "invalid api key" in str(e.value)


def test_error_detail_top_level_code_and_overload():
    """_error_detail：顶层 code/msg 也能抠出；1305 服务过载原话保留。"""
    class R:
        status_code = 429
        headers = {}
        text = ""

        def json(self):
            return {"code": 1305, "message": "服务过载，请稍后再试"}

    assert llm_mod._error_detail(R()) == "1305: 服务过载，请稍后再试"


def test_test_ping_vision_uses_fallback(monkeypatch):
    """测试连接视觉也走兜底：主模型 429、备用成功时 vision_ok=True，
    且消息里写明实际用到的备用模型名。"""
    async def fake_call(model, messages, base_url, api_key, timeout=None,
                        json_mode=True, **kw):
        if model == "glm-4.7-flash":
            return "ok"
        if model == "glm-5.3-flash":
            raise llm_mod.LLMError("限流 429：1302: 该模型当前访问量过大，请您稍后再试")
        return "ok"

    monkeypatch.setattr(llm_mod, "_call", fake_call)
    ok, msg, vision_ok, vision_msg = _run(llm_mod.test_ping(CFG))
    assert ok is True and vision_ok is True
    assert "glm-4.6v-flash" in vision_msg


def test_test_ping_reports_default_vision_model(monkeypatch):
    """测试连接视觉探针走新默认模型 glm-5.3-flash，消息里报它的名字。"""
    async def fake_call(model, messages, base_url, api_key, timeout=None,
                        json_mode=True, **kw):
        return "ok"

    monkeypatch.setattr(llm_mod, "_call", fake_call)
    ok, msg, vision_ok, vision_msg = _run(llm_mod.test_ping(CFG))
    assert ok is True and vision_ok is True
    assert "glm-5.3-flash" in vision_msg


def test_settings_fallback_model_roundtrip():
    """设置页备用模型字段能存进 get_llm_config（空串=默认链）。"""
    settings.set_setting("glm_vision_fallback_model", "glm-4v-flash")
    try:
        cfg = settings.get_llm_config("glm")
        assert cfg["vision_fallback_model"] == "glm-4v-flash"
        assert llm_mod.vision_fallback_chain(cfg) == ["glm-5.3-flash", "glm-4v-flash"]
    finally:
        settings.set_setting("glm_vision_fallback_model", "")
    assert settings.get_llm_config("glm")["vision_fallback_model"] == ""
