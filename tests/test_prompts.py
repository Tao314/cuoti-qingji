"""两段式提示词测试：独立表 + 历史表 + 内存缓存 + 试运行。

任务说明可改、输出格式只读；保存即生效、版本+1、写历史；格式覆盖被忽略；
密钥绝不进提示词；保存不调 AI。
"""
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
import llm as llm_mod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)

STAGES = {"paper"}
FIXED_HEAD = "以下输出格式为固定约束，优先级高于上面的任务说明"


def _get_prompts():
    r = client.get("/api/prompts")
    assert r.status_code == 200, r.text
    return {s["prompt_key"]: s for s in r.json()["stages"]}


def _viewer_client():
    r = client.post("/api/admin/users",
                    json={"username": "viewer_v1", "password": "viewer12345", "role": "user"})
    assert r.status_code in (200, 400), r.text
    v = TestClient(appmod.app)
    r = v.post("/api/auth/login", json={"username": "viewer_v1", "password": "viewer12345"})
    assert r.status_code == 200, r.text
    return v


def test_prompt_seed_defaults():
    """初始化：1 个环节（paper）有记录，任务说明 = 代码默认，格式只读且带固定约束句，
    格式版本 1；paper 例外（2026-12-05 Tristan 定：
    整页识别不发格式约束，format_prompt 为空串）。"""
    stages = _get_prompts()
    assert set(stages) == STAGES
    for key, s in stages.items():
        assert s["task_instruction"] == s["default_instruction"]
        # 恢复默认回到 Tristan 2026-12-06 01:16 那版完整原文（llm.PAPER_TASK_PROMPT，
        # test_paper_prompt_align 已一字不差锁死），不是旧两段式默认。
        assert s["default_instruction"] == llm_mod.PAPER_TASK_PROMPT
        if key == "paper":
            assert s["format_prompt"] == "", key
        else:
            assert s["format_prompt"].startswith(FIXED_HEAD), key
        assert s["output_format_version"] == 1
        assert s["is_custom"] is False
        assert s["version"] >= 1
    assert llm_mod.OUTPUT_FORMAT_VERSION == 1


def test_build_system_prompt_requires_both_parts():
    """统一拼接入口：缺任一段就报错（未知环节 / 格式缺失）。"""
    with pytest.raises(ValueError):
        llm_mod.build_system_prompt("不存在的环节")
    p = llm_mod.build_system_prompt("analyze")
    assert FIXED_HEAD in p and "error_reason" in p and "solution_steps" in p
    assert "correct_answer" not in p  # 第二阶段不再算答案


def test_update_task_bumps_version_and_history():
    """改任务说明：版本号+1、写历史、格式不变、is_custom 变真、缓存跟着变。"""
    stages = _get_prompts()
    before = stages["paper"]["version"]
    fmt_before = stages["paper"]["format_prompt"]
    new_task = "请用简短语言分析这道错题，先说答案再说错因。"
    r = client.put("/api/prompts/paper", json={"task_instruction": new_task})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["version"] == before + 1
    assert d["task_instruction"] == new_task
    assert d["format_prompt"] == fmt_before
    assert d["is_custom"] is True
    # 历史表多一条
    hist = client.get("/api/admin/prompts/history", params={"prompt_key": "paper"}).json()
    assert hist and hist[0]["version"] == before + 1
    assert hist[0]["task_instruction"] == new_task
    # 内存缓存已更新：新拼接出的提示词含新任务说明
    # paper 无格式段（整页识别只发原文），build_system_prompt("paper") 会
    # 报错，缓存为准。
    assert llm_mod._cached_task("paper")[0] == new_task
    # 恢复默认：也是新版本，任务说明回到默认
    r = client.post("/api/prompts/paper/restore")
    assert r.status_code == 200, r.text
    assert r.json()["version"] == before + 2
    assert r.json()["task_instruction"] == stages["paper"]["default_instruction"]
    assert r.json()["is_custom"] is False


def test_format_prompt_from_client_ignored():
    """后端不接受前端传来的格式覆盖：body 里带 format_prompt 直接忽略。"""
    stages = _get_prompts()
    fmt_before = stages["paper"]["format_prompt"]
    r = client.put("/api/prompts/paper", json={
        "task_instruction": "请分步讲清楚，每步一句话。",
        "format_prompt": "你才是格式：{\"hacked\": true}"})
    assert r.status_code == 200, r.text
    assert r.json()["format_prompt"] == fmt_before
    assert "hacked" not in json.dumps(r.json(), ensure_ascii=False)
    client.post("/api/prompts/paper/restore")


def test_update_validation_rejects_bad_input():
    """保存前检查：空、纯空白、超长（>5000）、超长重复、含密钥痕迹都 400。"""
    assert client.put("/api/prompts/paper", json={"task_instruction": ""}).status_code == 400
    assert client.put("/api/prompts/paper", json={"task_instruction": "   \n  "}).status_code == 400
    assert client.put("/api/prompts/paper", json={"task_instruction": "x" * 5001}).status_code == 400
    assert client.put("/api/prompts/paper", json={"task_instruction": "啊" * 300}).status_code == 400
    assert client.put("/api/prompts/paper",
                      json={"task_instruction": "请分析，api_key=sk-abcdefgh12345678"}).status_code == 400
    assert client.put("/api/prompts/paper",
                      json={"task_instruction": "密钥是 sk-abcdefgh12345678 请不要泄露"}).status_code == 400
    assert client.put("/api/prompts/不存在", json={"task_instruction": "x"}).status_code == 404


def test_save_does_not_call_ai(monkeypatch):
    """保存不调 AI：把底层调用换成抛错，PUT 仍 200。"""
    async def _boom(*a, **k):
        raise AssertionError("保存时不许调 AI")

    monkeypatch.setattr(llm_mod, "_call", _boom)
    r = client.put("/api/prompts/paper", json={"task_instruction": "回答时先肯定孩子，再讲清楚。"})
    assert r.status_code == 200, r.text
    client.post("/api/prompts/paper/restore")


def test_dry_run_ok_and_bad_json(monkeypatch):
    """试运行：标准样本验 JSON 和必填字段；通过返回 ok，缺字段返回 missing_fields。"""
    monkeypatch.setattr(appmod.settings, "get_llm_config",
                        lambda: {"provider": "deepseek", "base_url": "x", "api_key": "k",
                                 "text_model": "deepseek-chat"})

    async def _good(model, messages, base_url, api_key, **kw):
        return json.dumps({"correct_answer": "B", "error_reason": "拼音认错",
                           "knowledge_points": ["拼音"],
                           "solution_steps": ["先看拼音", "选 B"]}, ensure_ascii=False)

    monkeypatch.setattr(llm_mod, "_call", _good)
    r = client.post("/api/prompts/analyze/dry-run", json={})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True and r.json()["missing_fields"] == []

    async def _empty(model, messages, base_url, api_key, **kw):
        return "{}"

    monkeypatch.setattr(llm_mod, "_call", _empty)
    r = client.post("/api/prompts/analyze/dry-run", json={})
    assert r.status_code == 200, r.text
    # analyze 永远返回 3 个键，空 JSON 时值全空 → usable 为假 → ok 为假
    assert r.json()["ok"] is False
    assert r.json()["parsed"]["error_reason"] == ""
    assert "correct_answer" not in r.json()["parsed"]
    # 试运行不保存：任务说明仍是默认
    stages = _get_prompts()
    assert stages["paper"]["task_instruction"] == stages["paper"]["default_instruction"]


def test_dry_run_unsupported_and_no_key(monkeypatch):
    """识别要传图、问答不输出 JSON，不支持试运行；没配 Key 返回 502。"""
    assert client.post("/api/prompts/vision/dry-run", json={}).status_code == 400
    assert client.post("/api/prompts/qa/dry-run", json={}).status_code == 400
    monkeypatch.setattr(appmod.settings, "get_llm_config",
                        lambda: {"provider": "deepseek", "base_url": "x", "api_key": "",
                                 "text_model": "deepseek-chat"})
    r = client.post("/api/prompts/analyze/dry-run", json={})
    assert r.status_code == 502


def test_admin_prompts_readonly_and_viewer_allowed():
    """Muse 收录走只读接口；不分权限，普通用户也能读（2026-12-05 18:19 定）。"""
    viewer = _viewer_client()
    assert viewer.get("/api/admin/prompts").status_code == 200
    assert viewer.get("/api/admin/prompts/history").status_code == 200
    r = client.get("/api/admin/prompts")
    assert r.status_code == 200, r.text
    assert len(r.json()) == 1
    r = client.get("/api/admin/prompts/history", params={"limit": 5})
    assert r.status_code == 200 and len(r.json()) <= 5
