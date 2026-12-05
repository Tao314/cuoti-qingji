"""候选项展示分行（2026-12-05 23:18/23:19 Tristan 定）+ 横向溢出（23:17）。

只改展示，不改存库数据、不改 AI 原文：题干一段，A/B/C/D 每项一行；
options 数组有就用它，没有就拆题干里嵌着的选项；管理页列表行只显示
拆后的题干（紧凑行不展开选项，点详情看完整选项）。
"""
from pathlib import Path

HTML = (Path(__file__).parent.parent / "static" / "index.html").read_text(encoding="utf-8")


def test_split_helper_present_and_used():
    for frag in ("function splitStemOptions(q)", "function optsHtml(q)",
                 "splitStemOptions(q).stem", "splitStemOptions(d).stem",
                 "${optsHtml(d)}"):
        assert frag in HTML, frag


def test_display_renderers_no_longer_show_raw_stem_with_options():
    """重做页、管理列表行、管理详情、识别结果、打印题目都不再直接渲染含选项的原题干。
    例外：设置测试面板 testQCard 是诊断视图，照原样显示解析结果。"""
    assert "mathHtml(q.question_text||'(无题干)')" not in HTML
    assert "mathHtml(d.question_text||'(无题干)')" not in HTML
    assert "mathHtml(q.question_text||'（空）')" in HTML  # testQCard 诊断视图留原文


def test_overflow_guards():
    """横向溢出总闸（照 fund-valuation 的做法）：页面不撑破、长文本换行、块级公式内滑。"""
    for frag in ("overflow-x:hidden;overflow-x:clip;overscroll-behavior-x:none",
                 "img,input,select,button,textarea{max-width:100%}",
                 ".katex-display{overflow-x:auto",
                 ".qtext{font-size:15px;font-weight:600;overflow-wrap:anywhere",
                 "main{flex:1;padding:18px 20px 40px;width:100%;max-width:960px;min-width:0"):
        assert frag in HTML, frag


def test_mobile_nav_stays_internally_scrolling():
    """手机端导航横滑不截断（fund 的 chip-row 做法）：导航行内横滑，链接不压缩。"""
    assert "aside nav{display:flex;flex-wrap:nowrap;overflow-x:auto" in HTML
    assert "aside nav a{white-space:nowrap;flex:0 0 auto" in HTML
