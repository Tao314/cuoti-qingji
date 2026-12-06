"""Markdown 展示（2026-12-05 23:33 Tristan 报：第 26 题化学题实验数据表被压成一行）。

AI 回复里有 Markdown 表格、段落、换行，展示时保留段落和换行，Markdown
表格渲染成真正的表格，换行、分段、列表按原文显示。只改展示，不改存库数据。
"""
from pathlib import Path

HTML = (Path(__file__).parent.parent / "static" / "index.html").read_text(encoding="utf-8")


def test_md_table_helper_present():
    """mathHtml 先 esc 再转 GFM 表格；单行无表文本输出与 esc 一致。"""
    assert "function mdTableHtml(t)" in HTML
    assert "function mathHtml(t){ return mdTableHtml(esc(t)); }" in HTML
    assert "function _splitTableRow(line)" in HTML  # 切单元格时跳过 $...$ 里的 |


def test_prose_fields_use_math_html():
    """题干/错解/正确答案/解析/错因/步骤都走 mathHtml，才有表格+换行保留。"""
    assert "function ansPair(q)" in HTML  # 错解/正确答案：mathHtml
    assert "mathHtml(q.student_answer" in HTML
    assert "mathHtml(q.correct_answer" in HTML
    assert "mathHtml(e)" in HTML  # explLine：题目解析
    assert "mathHtml(r)" in HTML  # errLine：错因
    assert "mathHtml(s)" in HTML  # 步骤


def test_md_table_css_and_preline():
    """真表格样式（卡内横滑不撑破）+ 段落换行保留（pre-line）。"""
    assert ".md-table-wrap{overflow-x:auto" in HTML
    assert ".md-table{border-collapse:collapse" in HTML
    assert ".md-table th{background:#F0FDF4" in HTML
    assert "white-space:pre-line" in HTML
    assert ".qtext,.ans-box,.opts,.steps li,.err-line,.math-view,.print-qtext,.print-opts,.formula,.expl,.card p,.print-steps li,.nl{white-space:pre-line}" in HTML


def test_explanation_wrapper_is_block():
    """题目解析改用 div 包裹（<p> 里不能放 <table>，浏览器会拆散结构）。"""
    assert '<div class="expl">题目解析：${mathHtml(e)}</div>' in HTML
