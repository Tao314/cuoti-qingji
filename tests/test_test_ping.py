"""测试连接“点了没反应”修复 + 探针图 1x1 报 400/1210 修复。
全部 mock，不联网、不用真 Key。
"""
import asyncio
import base64
import io
import os
import sys
import time

import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

import llm as llm_mod  # noqa: E402

CFG = {"provider": "glm", "base_url": "https://open.bigmodel.cn/api/paas/v4",
       "api_key": "test-key", "vision_model": "glm-5.3-flash",
       "vision_fallback_model": "", "text_model": "glm-4.7-flash"}


def _run(coro):
    return asyncio.run(coro)


def test_probe_is_64x64_not_1x1():
    """探针图必须是 64x64：GLM 不认 1x1 的图，会报 400（code 1210 图片格式/解析错误）。"""
    raw = base64.b64decode(llm_mod.PROBE_PNG_B64)
    im = Image.open(io.BytesIO(raw))
    assert im.format == "PNG"
    assert im.size == (64, 64)


def test_test_ping_total_timeout_caps_at_30s(monkeypatch):
    """整轮封顶：文本模型挂起 10 秒时，test_ping 在总预算内就报文本超时，
    不干等一分钟；视觉仍正常测完。"""
    monkeypatch.setattr(llm_mod, "TEST_PING_TOTAL_TIMEOUT", 2.0)

    async def fake_call(model, messages, base_url, api_key, timeout=None,
                        json_mode=True, **kw):
        if model == "glm-4.7-flash":
            await asyncio.sleep(10)  # 文本挂起：等不到就该超时
        return "ok"

    monkeypatch.setattr(llm_mod, "_call", fake_call)
    started = time.monotonic()
    ok, msg, vision_ok, vision_msg = _run(llm_mod.test_ping(CFG))
    elapsed = time.monotonic() - started
    assert ok is False
    assert vision_ok is True
    assert "超时" in msg
    assert elapsed < 5  # 总预算 2 秒 + 视觉 5 秒下限，远不到一分钟


def test_test_ping_frontend_gives_immediate_feedback():
    """前端静态：testSettings 先写“正在测试…”、按钮改“测试中…”、测完恢复原文字；
    失败写 settings-status 页面上（不只靠 alert）；前端再兜一道 40 秒超时；
    withBtn 对 null 按钮不抛错（finally 一定恢复 disabled）。"""
    html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                             "static", "index.html"), encoding="utf-8").read()
    i = html.index("async function testSettings()")
    body = html[i:i + 1600]
    assert "正在测试" in body
    assert "测试中" in body
    assert "测试失败" in body and "settings-status" in body
    assert "40000" in body  # 前端 40 秒兜底超时
    assert "btn.textContent=orig" in body
    j = html.index("async function withBtn(")
    assert "if(!btn)" in html[j:j + 200]
    assert "finally{ btn.disabled=false; }" in html[j:j + 400]
