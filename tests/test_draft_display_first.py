"""识别结果错题卡默认展示态、编辑为辅（2026-12-05 21:21 Tristan 定）。
纯前端静态检查，不联网、不用真 Key。"""
import os

ROOT = os.path.dirname(os.path.dirname(__file__))


def _html():
    return open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()


def test_draft_card_defaults_to_display_with_edit_button():
    """卡出来直接是展示态：展示区默认可见、编辑区默认隐藏，右上角有编辑按钮。"""
    html = _html()
    assert 'id="draft-view-${id}"' in html
    assert 'id="draft-edit-${id}" style="display:none"' in html
    assert 'id="draft-edit-btn-${id}" onclick="toggleDraftEdit(${id})">编辑</button>' in html
    assert "function draftViewHtml(q)" in html
    assert "function toggleDraftEdit(id)" in html
    assert "function cancelDraftEdit(id)" in html
    assert "function refreshDraftView(id)" in html


def test_draft_display_renders_math_and_field_order():
    """展示态渲染 LaTeX（.qtext 里留原始 $...$ 供 tex()/KaTeX 渲染，失败留原文）；
    10 字段顺序不变：卡号 → 题目 → 选项 → 配图 → 单题原图 → 孩子答案/正确
    答案 → 批复 → 错因 → 解析（含题目知识点） → 知识点 → 正确步骤
    （2026-12-06 01:16 版提示词顺序：#错因 在 #批复 后、#题目解析、
    #题目知识点 在最后）。"""
    html = _html()
    v = html[html.index("function draftViewHtml(q)"):]
    v = v[:v.index("function draftFormValues")]
    assert "mathHtml(splitStemOptions(q).stem" in v
    assert "批复：${esc(wrongText(q))}" in v
    assert "ansPair(q)" in v and "figsHtml(q,true)" in v and "sliceImgHtml(q)" in v
    assert "explLine(q)" in v and "errLine(q)" in v and "kpHtml(q)" in v
    order = [v.index(s) for s in (
        "card_no", "mathHtml(splitStemOptions(q).stem", "opts.map",
        "figsHtml(q,true)", "sliceImgHtml(q)", "ansPair(q)",
        "wrongText(q)", "errLine(q)", "explLine(q)", "kpHtml(q)",
        "steps.map")]
    assert order == sorted(order), order


def test_draft_edit_keeps_raw_text_and_confirm_ids():
    """编辑框仍是原始文本（textarea 里 esc 原文），且录入读取的 d-* id 不动；
    只看错题/全选/录入/取消录入逻辑不动。"""
    html = _html()
    assert '<textarea id="d-q-${id}" rows="2"' in html
    assert "mathPreview('mp-q-'+id" in html
    assert "function confirmBodyFor(id,fresh)" in html
    assert "$('d-q-'+id).value" in html
    assert "function toggleBatchOnlyWrong" in html
    assert "function toggleBatchAll" in html
    assert "function confirmSelected" in html
    assert "function cancelBatchEntry" in html
