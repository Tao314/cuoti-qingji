"""提示词设置前端入口（2026-12-06 单提示词）：设置页只有一段可编辑的
提示词（Tristan 2026-12-06 01:16 那版完整原文），保存即生效；没有
“任务说明/输出格式”两段区分、没有只读输出格式块；恢复默认回到新版原文。
后端接口不变，只接线。
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

HTML = os.path.join(os.path.dirname(os.path.dirname(__file__)),
                    "static", "index.html")
SRC = open(HTML, encoding="utf-8").read()


def test_settings_page_has_single_prompt_section():
    assert "提示词设置" in SRC
    assert 'id="prompts-list"' in SRC
    assert 'id="prompts-status"' in SRC
    # 单段可编辑提示词 textarea，有保存/恢复默认按钮
    assert 'id="prompt-${k}"' in SRC
    assert "提示词（可改）" in SRC
    assert "savePrompt(" in SRC and "restorePrompt(" in SRC
    # 两段式残留一律不许出现：说明文字、两段标签、只读格式块
    assert "两段" not in SRC
    assert "任务说明" not in SRC
    assert "输出格式" not in SRC
    assert "保存这段" not in SRC


def test_prompt_ui_wires_real_backend_endpoints():
    """按 app.py 实际接口接线：GET /api/prompts、PUT /api/prompts/{key}、
    POST /api/prompts/{key}/restore；保存失败把报错写在页面上。"""
    assert "api('/api/prompts')" in SRC
    assert "method:'PUT'" in SRC and "/api/prompts/${encodeURIComponent(key)}" in SRC
    assert "/api/prompts/${encodeURIComponent(key)}/restore" in SRC
    assert "保存失败：" in SRC and "恢复失败：" in SRC
    # 保存只传 task_instruction（后端字段名不变）；不传格式字段
    assert "JSON.stringify({task_instruction:ta.value})" in SRC
    assert "format_prompt" not in SRC


def test_prompt_ui_loaded_from_settings():
    assert "loadPrompts()" in SRC  # loadSettings 里调起


def test_frontend_smoke_passes():
    r = subprocess.run(["node", "tests/frontend_smoke.js", "static/index.html"],
                       cwd=os.path.dirname(os.path.dirname(__file__)),
                       capture_output=True, text=True)
    assert "FRONTEND_SMOKE_PASS" in r.stdout, r.stdout + r.stderr
