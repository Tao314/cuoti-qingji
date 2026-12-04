"""GLM 429 限流修复测试：指数退避重试、图片再压小、重试识别接口。
_llm 层全部 mock httpx，不联网、不用真 Key；sleep 也 mock，只记秒数不真等。
重识接口走 TestClient + 测试库（与 test_multi_upload 同库）。"""
import asyncio
import io
import os
import sys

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
       "api_key": "test-key", "vision_model": "glm-4.6v-flash",
       "text_model": "glm-4.7-flash"}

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

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("err", request=None, response=self)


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
    """把 asyncio.sleep 换成只记秒数的假函数（不真等 5/10/20 秒）。"""
    sleeps = []

    async def fake(s):
        sleeps.append(s)

    monkeypatch.setattr(llm_mod.asyncio, "sleep", fake)
    return sleeps


def _err429():
    return {"code": "rate_limit", "message": "Rate limit exceeded"}


def test_429_with_retry_after_waits_that_long(monkeypatch):
    """429 带 retry-after=2：等 2 秒再试，第二发成功。"""
    sleeps = _fake_sleep(monkeypatch)
    client = _patch(monkeypatch, [FakeResp(429, err=_err429(), headers={"retry-after": "2"}),
                                  FakeResp(200, GOOD_JSON)])
    out = _run(llm_mod._call("glm-4.6v-flash", [{"role": "user", "content": "x"}],
                             CFG["base_url"], CFG["api_key"], json_mode=False))
    assert "选出读音正确的一项" in out
    assert len(client.calls) == 2
    assert sleeps == [2.0]


def test_429_without_retry_after_backs_off_5_10(monkeypatch):
    """429 无 retry-after：按 5、10 秒指数退避，第三发成功。"""
    sleeps = _fake_sleep(monkeypatch)
    client = _patch(monkeypatch, [FakeResp(429, err=_err429()),
                                  FakeResp(429, err=_err429()),
                                  FakeResp(200, GOOD_JSON)])
    out = _run(llm_mod._call("glm-4.6v-flash", [{"role": "user", "content": "x"}],
                             CFG["base_url"], CFG["api_key"], json_mode=False))
    assert "选出读音正确的一项" in out
    assert len(client.calls) == 3
    assert sleeps == [5.0, 10.0]


def test_429_retries_at_most_3_times(monkeypatch):
    """429 一直失败：共发 4 次（首发+3 次重试），退避 5/10/20，报错写清已重试 3 次。"""
    sleeps = _fake_sleep(monkeypatch)
    client = _patch(monkeypatch, [FakeResp(429, err=_err429())] * 4)
    with pytest.raises(llm_mod.LLMError) as e:
        _run(llm_mod._call("glm-4.6v-flash", [{"role": "user", "content": "x"}],
                           CFG["base_url"], CFG["api_key"], json_mode=False))
    assert len(client.calls) == 4
    assert sleeps == [5.0, 10.0, 20.0]
    assert "限流 429" in str(e.value) and "已重试 3 次" in str(e.value)


def test_store_original_image_keeps_size_and_format(tmp_path):
    """去压缩（2026-12-04）：上传图原样存，3000x2000 不压到 1600、
    不转格式——字节与原图完全一致，仍为 JPEG。"""
    src = tmp_path / "src.jpg"
    dst = tmp_path / "dst.jpg"
    Image.new("RGB", (3000, 2000), "white").save(src, "JPEG", quality=95)
    assert appmod._store_original_image(src, dst) is False  # 没 EXIF
    assert dst.read_bytes() == src.read_bytes()
    out = Image.open(dst)
    assert out.size == (3000, 2000)
    assert out.format == "JPEG"


def test_frontend_throttle_and_retry_button():
    """前台：多图两路并行传（上限 2，2026-12-04 替代每张歇 2 秒的节流），
    失败卡有“重试识别”按钮；服务端 429 仍有退避重试。"""
    html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                             "static/index.html"), encoding="utf-8").read()
    assert "Promise.all([uploadOne(),uploadOne()])" in html
    assert "setTimeout(r,2000)" not in html
    assert "retryRecognize(" in html and "重试识别" in html
    assert "re-recognize?profile=" in html


def _img():
    b = io.BytesIO()
    # 随机噪声 1000x1000：切片 sha 不撞共享测试库里的旧卡。
    Image.frombytes("RGB", (1000, 1000), os.urandom(1000 * 1000 * 3)).save(b, "JPEG")
    return b.getvalue()


def _upload_failed(client, monkeypatch):
    """先上传直接识别建 1 张卡（带单题原图，可重识），再 re_recognize 填文本，
    最后标成 failed，模拟识别失败后重识的起点。"""
    async def fake_recognize(*a, **k):
        return {"question_text": "选出读音正确的一项", "student_answer": "D",
                "correct_answer": "B", "is_wrong": True, "options": [],
                "error_type": "待判断", "error_reason": "",
                "knowledge_points": [], "answer_status": "confident",
                "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", fake_recognize)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "语文"},
                    files={"file": ("t.jpg", _img(), "image/jpeg")})
    assert r.status_code == 200, r.text
    q = r.json()["questions"][0]
    assert q["recognition_status"] == "draft"
    assert q["original_image"]

    async def fake_ok(*a, **k):
        return _good_fields()

    monkeypatch.setattr(appmod.llm_mod, "vision_extract", fake_ok)
    r = client.post(f"/api/questions/{q['id']}/re-recognize?profile=1")
    assert r.status_code == 200, r.text
    q = r.json()
    assert q["question_text"] == "选出读音正确的一项"
    # 再把这道题标成 failed，模拟识别失败后重识的起点
    with appmod.conn() as c:
        c.execute("UPDATE questions SET recognition_status='failed', needs_review=1 WHERE id=?",
                  (q["id"],))
    return q


def _good_fields():
    return {"subject": "语文", "question_text": "选出读音正确的一项",
            "question_type": "选择题", "student_answer": "D", "correct_answer": "B",
            "observed_error": "选错", "error_reason": "",
            "knowledge_points": ["拼音"], "solution_steps": ["看拼音"],
            "bbox": [0, 0, 1000, 1000],
            "recognition_warnings": [], "confidence": "high", "needs_review": False,
            "ai_raw_json": GOOD_JSON}


def test_re_recognize_success(monkeypatch):
    """重试识别成功：用已存原图再识别，不用重新上传，变 draft。"""
    client = TestClient(appmod.app)
    ensure_login(client)
    q = _upload_failed(client, monkeypatch)

    async def fake_extract(*a, **k):
        return _good_fields()

    monkeypatch.setattr(appmod.llm_mod, "vision_extract", fake_extract)
    r = client.post(f"/api/questions/{q['id']}/re-recognize?profile=1")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["recognition_status"] == "draft"
    assert d["question_text"] == "选出读音正确的一项"
    assert d["correct_answer"] == "B"


def test_re_recognize_429_still_failed_with_friendly_message(monkeypatch):
    """重试识别仍 429：返回 200 + failed，警告写清“等一两分钟再点重试识别，不要连点”。"""
    client = TestClient(appmod.app)
    ensure_login(client)
    q = _upload_failed(client, monkeypatch)

    async def fake_extract(*a, **k):
        raise llm_mod.LLMError("限流 429，已重试 3 次：Rate limit exceeded。GLM 限流了，等一两分钟再点重试，不要连点")

    monkeypatch.setattr(appmod.llm_mod, "vision_extract", fake_extract)
    r = client.post(f"/api/questions/{q['id']}/re-recognize?profile=1")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["recognition_status"] == "failed"
    assert d["recognition_warnings"]
    assert "限流" in d["recognition_warnings"][0]
    assert "重试识别" in d["recognition_warnings"][0]
