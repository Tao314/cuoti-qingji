"""提示词设置前端入口：设置页有提示词卡片，每环节任务说明可编辑、
输出格式只读展示、有保存/恢复默认按钮；后端接口不变，只接线。
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

HTML = os.path.join(os.path.dirname(os.path.dirname(__file__)),
                    "static", "index.html")
SRC = open(HTML, encoding="utf-8").read()


def test_settings_page_has_prompt_section():
    assert "提示词设置" in SRC
    assert 'id="prompts-list"' in SRC
    assert 'id="prompts-status"' in SRC
    # 任务说明可编辑 textarea、输出格式只读展示（pre，不是可编辑框）
    assert 'id="prompt-task-${k}"' in SRC
    assert "输出格式（只读，不能改）" in SRC
    assert "savePrompt(" in SRC and "restorePrompt(" in SRC


def test_prompt_ui_wires_real_backend_endpoints():
    """按 app.py 实际接口接线：GET /api/prompts、PUT /api/prompts/{key}、
    POST /api/prompts/{key}/restore；保存失败把报错写在页面上。"""
    assert "api('/api/prompts')" in SRC
    assert "method:'PUT'" in SRC and "/api/prompts/${encodeURIComponent(key)}" in SRC
    assert "/api/prompts/${encodeURIComponent(key)}/restore" in SRC
    assert "保存失败：" in SRC and "恢复失败：" in SRC
    # 保存只传 task_instruction，不传 format_prompt：输出格式只读，后端也不接受覆盖
    assert "JSON.stringify({task_instruction:ta.value})" in SRC


def test_prompt_ui_loaded_from_settings():
    assert "loadPrompts()" in SRC  # loadSettings 里调起


def test_frontend_smoke_passes():
    r = subprocess.run(["node", "tests/frontend_smoke.js", "static/index.html"],
                       cwd=os.path.dirname(os.path.dirname(__file__)),
                       capture_output=True, text=True)
    assert "FRONTEND_SMOKE_PASS" in r.stdout, r.stdout + r.stderr
