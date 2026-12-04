"""视觉识别失败修复测试：response_format 回退、报错透传、超时、双测连接、EXIF 转正。
全部 mock httpx，不联网、不用真 Key。"""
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
import app as appmod  # noqa: E402

CFG = {"provider": "glm", "base_url": "https://open.bigmodel.cn/api/paas/v4",
       "api_key": "test-key", "vision_model": "glm-4.6v-flash",
       "text_model": "glm-4.7-flash"}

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

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("err", request=None, response=self)


class FakeClient:
    """按脚本返回响应/抛异常，并记录每次请求的 response_format。"""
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


def _img_bytes(fmt="JPEG", size=(100, 100)):
    b = io.BytesIO()
    Image.new("RGB", size, "white").save(b, fmt)
    return b.getvalue()


def test_call_drops_response_format_on_400_and_retries(monkeypatch):
    """_call 带 json_object 遇到 400 报 response_format 不支持时，去掉该参数再试一次并成功。
    （视觉主调本身已不带 response_format；这里保的是任何带 json_mode 的调用都不至于死在 400 上。）"""
    err = {"code": "invalid_parameter",
           "message": "response_format of type json_object is not supported with this model"}
    client = _patch(monkeypatch, [FakeResp(400, err=err), FakeResp(200, GOOD_JSON)])
    out = _run(llm_mod._call("glm-4.6v-flash", [{"role": "user", "content": "x"}],
                             CFG["base_url"], CFG["api_key"], json_mode=True))
    assert "选出读音正确的一项" in out
    assert len(client.calls) == 2
    assert "response_format" in client.calls[0]
    assert "response_format" not in client.calls[1]


def test_vision_call_has_no_response_format(tmp_path, monkeypatch):
    """视觉调用第一发就不带 response_format。"""
    img = tmp_path / "t.jpg"
    img.write_bytes(_img_bytes())
    client = _patch(monkeypatch, [FakeResp(200, GOOD_JSON)])
    _run(llm_mod.vision_extract(str(img), subject_hint="语文", config=CFG))
    assert len(client.calls) == 1
    assert "response_format" not in client.calls[0]
    assert client.calls[0]["model"] == "glm-4.6v-flash"


def test_vision_extracts_json_from_non_json_text(tmp_path, monkeypatch):
    """视觉返回带 Markdown 包裹的文本时，能从中抠出 JSON。"""
    img = tmp_path / "t.jpg"
    img.write_bytes(_img_bytes())
    _patch(monkeypatch, [FakeResp(200, "```json\n" + GOOD_JSON + "\n```")])
    out = _run(llm_mod.vision_extract(str(img), subject_hint="语文", config=CFG))
    assert out["correct_answer"] == "B"  # 第一阶段一次调用就给简洁正确答案
    assert out["knowledge_points"] == []  # 第一阶段不输出知识点，后端补空


def test_vision_401_does_not_retry(monkeypatch):
    """视觉 401 只调一次，不重试，报错里带服务端原话。"""
    client = _patch(monkeypatch, [FakeResp(401, err={"code": "invalid_api_key",
                                                     "message": "invalid api key"})])
    with pytest.raises(llm_mod.LLMError) as e:
        _run(llm_mod._call("glm-4.6v-flash", [{"role": "user", "content": "x"}],
                           CFG["base_url"], CFG["api_key"], json_mode=False))
    assert "认证失败 401" in str(e.value)
    assert "invalid api key" in str(e.value)
    assert len(client.calls) == 1


def test_vision_timeout_retries_once(monkeypatch):
    """超时重试 1 次，第二发成功。"""
    client = _patch(monkeypatch, [httpx.TimeoutException("timed out"),
                                  FakeResp(200, "ok")])
    out = _run(llm_mod._call("glm-4.6v-flash", [{"role": "user", "content": "x"}],
                             CFG["base_url"], CFG["api_key"],
                             timeout=llm_mod.VISION_TIMEOUT, json_mode=False))
    assert out == "ok"
    assert len(client.calls) == 2
    assert llm_mod.VISION_TIMEOUT == 60


def test_test_ping_reports_text_and_vision(monkeypatch):
    """测试连接同时报文本/视觉结果；视觉失败时整体 ok=False，文本通也照实说。"""
    async def fake_call(model, messages, base_url, api_key, timeout=None, json_mode=True, **kw):
        if model == "glm-4.7-flash":
            return "ok"
        raise llm_mod.LLMError("请求失败 400：response_format 不支持，不重试")
    monkeypatch.setattr(llm_mod, "_call", fake_call)
    ok, msg, vision_ok, vision_msg = _run(llm_mod.test_ping(CFG))
    assert ok is False
    assert vision_ok is False
    assert "文本" in msg and "视觉" in msg
    assert "400" in vision_msg and "连接失败" in vision_msg


def test_test_ping_both_ok(monkeypatch):
    async def fake_call(model, messages, base_url, api_key, timeout=None, json_mode=True, **kw):
        return "ok"
    monkeypatch.setattr(llm_mod, "_call", fake_call)
    ok, msg, vision_ok, vision_msg = _run(llm_mod.test_ping(CFG))
    assert ok is True and vision_ok is True
    assert "glm-4.7-flash" in msg and "glm-4.6v-flash" in msg


def test_store_original_image_keeps_bytes_and_exif_flag(tmp_path):
    """去压缩（2026-12-04）：横拍照片（EXIF orientation=6）原样存，
    不再按 EXIF 转正——100x50 保持 100x50、字节与原图一致；
    返回值仍只表示有没有 EXIF（有=True）。"""
    src = tmp_path / "src.jpg"
    dst = tmp_path / "dst.jpg"
    im = Image.new("RGB", (100, 50), "white")
    exif = Image.Exif()
    exif[274] = 6  # orientation: 顺时针转 90 度才是正向
    im.save(src, "JPEG", exif=exif)
    assert appmod._store_original_image(src, dst) is True
    assert dst.read_bytes() == src.read_bytes()
    out = Image.open(dst)
    assert out.size == (100, 50)
    assert out.format == "JPEG"


def test_image_mime_detected_from_magic_bytes():
    assert llm_mod._image_mime(b"\x89PNG\r\n\x1a\nxxxx") == "image/png"
    assert llm_mod._image_mime(b"RIFFxxxxWEBPxxxx") == "image/webp"
    assert llm_mod._image_mime(b"\xff\xd8\xff\xe0xxxx") == "image/jpeg"
