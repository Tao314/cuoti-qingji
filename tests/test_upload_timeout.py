"""上传 HTTP 504 超时修复测试：上传视觉总耗时封顶 55 秒、兜底最多 2 个模型、
429 同一模型只重试 1 次（只等 5 秒）、前端 504 文案。
_llm 层全部 mock httpx，不联网、不用真 Key；sleep 也 mock，只记秒数不真等。
重识/上传接口走 TestClient + 测试库（与 test_multi_upload 同库）。"""
import asyncio
import io
import os
import sys
import time

import httpx
import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

import llm as llm_mod  # noqa: E402
import app as appmod  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

CFG = {"provider": "glm", "base_url": "https://open.bigmodel.cn/api/paas/v4",
       "api_key": "test-key", "vision_model": "glm-5.3-flash",
       "vision_fallback_model": "", "text_model": "glm-4.7-flash"}

GOOD_JSON = ('{"subject": "语文", "question_text": "选出读音正确的一项", '
             '"question_type": "选择题", "student_answer": "D", "correct_answer": "B", '
             '"observed_error": "选错", "error_reason": "", "knowledge_points": ["拼音"], '
             '"solution_steps": ["看拼音"], "recognition_warnings": [], '
             '"confidence": "high", "needs_review": false}')


class FakeResp:
    def __init__(self, status, content=None, err=None, headers=None):
        self.status_code = status
        self.headers = headers or {}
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


def _fake_sleep(monkeypatch):
    """把 asyncio.sleep 换成只记秒数的假函数（不真等 5 秒）。"""
    sleeps = []

    async def fake(s):
        sleeps.append(s)

    monkeypatch.setattr(llm_mod.asyncio, "sleep", fake)
    return sleeps


def _img(tmp_path):
    img = tmp_path / "t.jpg"
    b = io.BytesIO()
    Image.frombytes("RGB", (1000, 1000), os.urandom(1000 * 1000 * 3)).save(b, "JPEG")
    img.write_bytes(b.getvalue())
    return str(img)


def _err429():
    return {"code": 1302, "message": "该模型当前访问量过大，请您稍后再试"}


def test_upload_vision_constants():
    """上传封顶常量：总预算 55 秒（proxy_read_timeout 务必 90 秒，60 秒默认值只剩 5 秒余量）、最多 2 个模型、
    429 只重试 1 次、只等 5 秒；通用视觉超时仍是 60 秒（不改其他路径）。"""
    assert llm_mod.UPLOAD_VISION_TIMEOUT == 55
    assert llm_mod.UPLOAD_VISION_MAX_MODELS == 2
    assert llm_mod.UPLOAD_RATE_LIMIT_MAX_RETRIES == 1
    assert llm_mod.UPLOAD_RATE_LIMIT_BACKOFF == [5.0]
    assert llm_mod.UPLOAD_RATE_LIMIT_MAX_DELAY == 5.0
    assert llm_mod.VISION_TIMEOUT == 60


def test_upload_vision_total_timeout_caps(tmp_path, monkeypatch):
    """上传视觉总耗时封顶：模型调用挂起时，upload_mode 下 2 秒预算内就报超时，
    不干等到 nginx 先 504（预算用 monkeypatch 缩到 2 秒测，生产值是 55 秒）。"""
    monkeypatch.setattr(llm_mod, "UPLOAD_VISION_TIMEOUT", 2.0)
    calls = []

    async def fake_call(model, messages, base_url, api_key, timeout=None,
                        json_mode=True, **kw):
        calls.append(model)
        await asyncio.sleep(10)  # 挂起：等不到就该被预算卡断
        return GOOD_JSON

    monkeypatch.setattr(llm_mod, "_call", fake_call)
    started = time.monotonic()
    with pytest.raises(llm_mod.LLMError) as e:
        _run(llm_mod.vision_extract(_img(tmp_path), subject_hint="语文",
                                    config=CFG, upload_mode=True))
    elapsed = time.monotonic() - started
    assert len(calls) == 1  # 真发了一次，不是没发就直接超时
    assert "超时" in str(e.value)
    assert "重试识别" in str(e.value)
    assert elapsed < 5


def test_upload_429_retries_only_once_and_waits_5s(tmp_path, monkeypatch):
    """上传时 429：同一模型只重试 1 次、只等 5 秒，第二发仍 429 就换下一个模型，
    不再 5/10/20 秒三连。"""
    sleeps = _fake_sleep(monkeypatch)
    client = _patch(monkeypatch, [FakeResp(429, err=_err429()),
                                  FakeResp(429, err=_err429()),
                                  FakeResp(200, GOOD_JSON)])
    out = _run(llm_mod.vision_extract(_img(tmp_path), subject_hint="语文",
                                      config=CFG, upload_mode=True))
    assert out["correct_answer"] == "B"  # 简洁正确答案第一阶段保留
    assert out["vision_model_used"] == "glm-4.6v-flash"
    assert len(client.calls) == 3  # 主模型 2 发 + 备用模型 1 发
    assert [c["model"] for c in client.calls] == [
        "glm-5.3-flash", "glm-5.3-flash", "glm-4.6v-flash"]
    assert sleeps == [5.0]


def test_upload_429_retry_after_capped_at_5s(tmp_path, monkeypatch):
    """上传时 429 带 retry-after=30：也不等 30 秒，只等 5 秒就重试，第二发成功。"""
    sleeps = _fake_sleep(monkeypatch)
    client = _patch(monkeypatch, [FakeResp(429, err=_err429(),
                                           headers={"retry-after": "30"}),
                                  FakeResp(200, GOOD_JSON)])
    out = _run(llm_mod.vision_extract(_img(tmp_path), subject_hint="语文",
                                      config=CFG, upload_mode=True))
    assert out["correct_answer"] == "B"  # 简洁正确答案第一阶段保留
    assert out["vision_model_used"] == "glm-5.3-flash"
    assert len(client.calls) == 2
    assert sleeps == [5.0]


def test_upload_fallback_tries_at_most_two_models(tmp_path, monkeypatch):
    """上传时兜底最多 2 个模型：主模型和第一个备用都 429（各重试 1 次）后就报错，
    不试 glm-4v-flash / glm-4.1v-thinking-flash；非上传路径仍走整条链
    （见 test_vision_fallback.test_vision_all_models_429_reports_code）。"""
    sleeps = _fake_sleep(monkeypatch)
    client = _patch(monkeypatch, [FakeResp(429, err=_err429())] * 4)
    with pytest.raises(llm_mod.LLMError) as e:
        _run(llm_mod.vision_extract(_img(tmp_path), subject_hint="语文",
                                    config=CFG, upload_mode=True))
    assert len(client.calls) == 4  # 2 个模型 × 各 2 发
    assert [c["model"] for c in client.calls] == [
        "glm-5.3-flash", "glm-5.3-flash", "glm-4.6v-flash", "glm-4.6v-flash"]
    assert sleeps == [5.0, 5.0]
    assert "glm-5.3-flash" in str(e.value) and "glm-4.6v-flash" in str(e.value)
    assert "glm-4v-flash" not in str(e.value)
    assert "1302" in str(e.value)


def test_upload_frontend_504_message():
    """前端静态：上传 504 时写清“服务器等太久了（504），请点重试识别，不要重新拍”，
    且 504 的失败卡不再 append“可重新拍这张再传”。"""
    html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                             "static", "index.html"), encoding="utf-8").read()
    assert "服务器等太久了（504），请点重试识别，不要重新拍" in html
    i = html.index("async function upload()")
    body = html[i:i + 4000]
    assert "/504/.test(m)" in body
    j = html.index("function renderDrafts(")
    assert "is504" in html[j:j + 3000]


def _img_bytes():
    b = io.BytesIO()
    # 随机噪声 1000x1000：切片 sha 不撞共享测试库里的旧卡。
    Image.frombytes("RGB", (1000, 1000), os.urandom(1000 * 1000 * 3)).save(b, "JPEG")
    return b.getvalue()


def _good_fields():
    return {"subject": "语文", "question_text": "选出读音正确的一项",
            "question_type": "选择题", "student_answer": "D", "correct_answer": "B",
            "observed_error": "选错", "error_reason": "",
            "knowledge_points": ["拼音"], "solution_steps": ["看拼音"],
            "recognition_warnings": [], "confidence": "high", "needs_review": False,
            "ai_raw_json": GOOD_JSON}


def test_upload_passes_upload_mode(monkeypatch):
    """上传直接识别走上传预算（接线测试：55 秒封顶 / 2 模型 / 429 只重试 1 次
    只在上传路径生效，单题识别调用经 _vision_with_fallback 传这些参数）。"""
    import json as _json
    client = TestClient(appmod.app)
    ensure_login(client)
    seen = {}

    async def fake_fallback(messages, config, total_timeout, **kw):
        seen.update({"total_timeout": total_timeout, **kw})
        raw = _json.dumps({"question_text": "选出读音正确的一项",
                           "student_answer": "D", "correct_answer": "B",
                           "is_wrong": True, "options": [],
                           "error_type": "待判断", "error_reason": "",
                           "knowledge_points": [], "answer_status": "confident"},
                          ensure_ascii=False)
        return raw, "deepseek-flash"

    monkeypatch.setattr(appmod.llm_mod, "_vision_with_fallback", fake_fallback)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "语文"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    assert r.status_code == 200, r.text
    assert r.json()["recognition_status"] == "draft"
    assert seen.get("total_timeout") == llm_mod.UPLOAD_VISION_TIMEOUT == 55
    assert seen.get("max_models") == 2
    assert seen.get("rate_limit_max_retries") == 1


def test_re_recognize_passes_upload_mode_and_timeout_warning(monkeypatch):
    """重识接口同样走 upload_mode；视觉超时时核对卡写“识别超时，请点重试识别”。"""
    client = TestClient(appmod.app)
    ensure_login(client)

    async def fake_recognize(*a, **k):
        return {"question_text": "选出读音正确的一项", "student_answer": "D",
                "correct_answer": "B", "is_wrong": True, "options": [],
                "error_type": "待判断", "error_reason": "",
                "knowledge_points": [], "answer_status": "confident",
                "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", fake_recognize)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "语文"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    assert r.status_code == 200, r.text
    q = r.json()["questions"][0]
    assert q["recognition_status"] == "draft"  # 上传直接识别成功，先建一张卡
    seen = {}

    async def fake_extract(*a, **k):
        seen.update(k)
        raise llm_mod.LLMError("视觉调用超时（55 秒内未完成），请点重试识别，不要重新拍")

    monkeypatch.setattr(appmod.llm_mod, "vision_extract", fake_extract)
    r = client.post(f"/api/questions/{q['id']}/re-recognize?profile=1")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["recognition_status"] == "failed"
    assert seen.get("upload_mode") is True
    assert d["recognition_warnings"]
    assert "识别超时，请点“重试识别”" in d["recognition_warnings"][0]
