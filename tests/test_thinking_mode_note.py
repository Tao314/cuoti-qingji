"""识别时提示当前深度思考模式（2026-12-05 21:55 Tristan 定）。

- 识别等待/生成中提示里加一行当前模式说明：用深度思考时写
  “当前使用深度思考模式，识别会慢一些”；没用时写“当前未使用深度思考
  模式，识别更快；如果结果有误，请到设置中心开启深度思考模式再重新识别”。
- 识别完成后的本批总览处也顺带提示一次。
- 模式以服务端设置为准（/api/settings 的 vision_thinking），不读设置页
  表单的未保存值；拉不到就不写这行，不瞎猜。
"""

import os

ROOT = os.path.dirname(os.path.dirname(__file__))


def _html():
    return open(os.path.join(ROOT, "static/index.html"), encoding="utf-8").read()


def test_thinking_note_exact_wording():
    """两档文案一字不差（Tristan 原话）。"""
    html = _html()
    assert "当前使用深度思考模式，识别会慢一些" in html
    assert "当前未使用深度思考模式，识别更快；如果结果有误，请到设置中心开启深度思考模式再重新识别" in html


def test_thinking_mode_from_server_settings():
    """模式走服务端设置：getVisionThinking 拉 /api/settings 的 vision_thinking
    缓存，thinkingNoteHtml 按缓存出两档文案，拉不到返回空串不瞎猜。"""
    html = _html()
    assert "let visionThinkingCache=null" in html
    assert "async function getVisionThinking()" in html
    assert "api('/api/settings')" in html
    assert "vision_thinking==='on'" in html
    assert "function thinkingNoteHtml()" in html
    # 拉不到不瞎猜：catch 里不写默认值，thinkingNoteHtml 兜底返回空串
    seg = html.split("async function getVisionThinking()")[1].split("function thinkingNoteHtml()")[0]
    assert "catch" in seg
    assert "return '';" in html.split("function thinkingNoteHtml()")[1].split("function batchSummaryHtml")[0]


def test_waiting_and_streaming_prompts_show_thinking_note():
    """等待提示（_paperProgressHtml）与生成中提示（_paperStreamingHtml）都带模式说明。"""
    html = _html()
    seg = html.split("function _paperProgressHtml")[1].split("function _paperStreamingHtml")[0]
    assert "thinkingNoteHtml()" in seg
    seg2 = html.split("function _paperStreamingHtml")[1].split("async function paperEntryUploadAsync")[0]
    assert "thinkingNoteHtml()" in seg2
    # 原有提示文案还在
    assert "预计最长约 150 秒" in html
    assert "卡片还在生成中，已出 ${n} 张" in html


def test_paper_entry_primes_thinking_mode_before_progress():
    """整页识别开始先拉模式再显示等待提示，首屏就有模式说明。"""
    html = _html()
    seg = html.split("async function paperEntryUploadAsync")[1].split("function showEntryPreview")[0]
    assert "await getVisionThinking()" in seg
    assert seg.index("await getVisionThinking()") < seg.index("_paperProgressHtml(0)")


def test_batch_summary_shows_thinking_note():
    """识别完成后的本批总览（batchSummaryHtml）也带模式说明；没拉过设置时
    渲染处补拉一次再追加，不覆盖已回填的重复数。"""
    html = _html()
    seg = html.split("function batchSummaryHtml(qs)")[1].split("function refreshBatchDupCount")[0]
    assert "thinkingNoteHtml()" in seg
    lst = html.split("function renderSubjectList()")[1].split("function qStatusLabel")[0]
    assert "getVisionThinking().then(" in lst
    assert "s2.innerHTML+=thinkingNoteHtml()" in lst


def test_settings_test_panel_and_settings_sync():
    """设置页测试面板的识别等待也带模式说明；进设置页即同步模式缓存，
    改了设置不用刷新页面也准。"""
    html = _html()
    seg = html.split("async function testRecognize")[1].split("async function upload()")[0]
    assert "await getVisionThinking()" in seg
    assert "thinkingNoteHtml()" in seg
    load = html.split("async function loadSettings()")[1].split("async function loadPrompts()")[0]
    assert "visionThinkingCache=s.vision_thinking" in load
