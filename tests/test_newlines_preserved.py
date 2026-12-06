"""换行保留（2026-12-06 Tristan 定）：AI 传来的题目信息里有回车，解析建卡
要留着、呈现时也要按原样分行显示，不能压成一大段。

解析：# 切字段 / 加粗标题 / 自由文本 / 文本录入四路，字段内的换行和空行
都保留（空行拼成 \\n\\n），首尾多余的去掉；呈现：识别结果卡（流式回显）、
管理详情、重做对照、打印——凡是显示 AI 原文的地方换行都要保留。
只改解析+呈现，不改存库数据、不改 AI 原文。
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

import llm as llm_mod  # noqa: E402
import app as appmod  # noqa: E402

HTML = (Path(__file__).parent.parent / "static" / "index.html").read_text(encoding="utf-8")

# DeepSeek 原文 #16 的形态：题目每句/每空换行，句间还有空行。
HASH_RAW = """#卡号：16
#题目：小明有 5 个苹果
妈妈又给了他 3 个

他一共有多少个苹果？
#孩子的手写答案：8 个
#这道题的正确答案：8 个
#批复：正确
#题目解析：5+3=8
先算加法

再写单位
#错因：（留空）
#题目知识点：加法
"""


def test_hash_parse_keeps_line_breaks():
    """# 主路：题目多行换行保留，句间空行拼成 \\n\\n，解析也不丢行。"""
    cards = llm_mod._parse_hash_paper(HASH_RAW)
    assert len(cards) == 1
    q = cards[0]
    assert q["question_text"] == "小明有 5 个苹果\n妈妈又给了他 3 个\n\n他一共有多少个苹果？"
    assert q["explanation"] == "5+3=8\n先算加法\n\n再写单位"
    assert q["student_answer"] == "8 个"
    assert q["correct_answer"] == "8 个"


def test_hash_parse_strips_blank_lines_at_edges():
    """字段首尾的空行不留进卡（不存成首尾 \\n），只留字段内的换行。"""
    raw = "#题目：\n\n第一行\n第二行\n\n#孩子的手写答案：\n\n5\n\n#批复：正确\n"
    cards = llm_mod._parse_hash_paper(raw)
    assert len(cards) == 1
    assert cards[0]["question_text"] == "第一行\n第二行"
    assert cards[0]["student_answer"] == "5"


def test_paper_items_from_raw_keeps_line_breaks():
    """整页全量解析出口：换行一路带到规范化卡片，不压成空格。"""
    items, _warnings = llm_mod._paper_items_from_raw(HASH_RAW)
    assert len(items) == 1
    assert items[0]["question_text"] == "小明有 5 个苹果\n妈妈又给了他 3 个\n\n他一共有多少个苹果？"
    assert items[0]["explanation"] == "5+3=8\n先算加法\n\n再写单位"
    assert "个 妈妈" not in items[0]["question_text"]  # 换行没被压成空格


def test_bold_parse_keeps_line_breaks():
    """加粗标题变体：题目跨行、句间空行同样保留。"""
    raw = """### 第一题
**题目** 小明有 5 个苹果
妈妈又给了他 3 个

他一共有多少个？
**写上孩子的手写答案** 8 个
**给出这道题的正确答案** 8 个
**批复** 正确
**题目解析** 5+3=8
先算加法
"""
    cards = llm_mod._parse_bold_paper(raw)
    assert len(cards) == 1
    assert cards[0]["question_text"] == "小明有 5 个苹果\n妈妈又给了他 3 个\n\n他一共有多少个？"
    assert cards[0]["explanation"] == "5+3=8\n先算加法"


def test_free_text_parse_keeps_line_breaks():
    """自由文本兜底：按题号切出的题干多行换行保留。"""
    raw = "16. 小明有 5 个苹果\n妈妈又给了他 3 个\n\n他一共有多少个？"
    cards = llm_mod._parse_free_text_paper(raw)
    assert len(cards) == 1
    assert cards[0]["question_text"] == "小明有 5 个苹果\n妈妈又给了他 3 个\n\n他一共有多少个？"


def test_text_entry_parse_keeps_line_breaks():
    """文本录入（粘贴 DeepSeek 文本）：字段续行拼 \\n，空行拼成 \\n\\n。"""
    text = ("题号：16\n题目内容：小明有 5 个苹果\n妈妈又给了他 3 个\n\n"
            "他一共有多少个？\n孩子答案：8 个\n正确答案：8 个\n")
    entries = appmod.parse_text_entry(text)
    assert len(entries) == 1
    assert entries[0]["question_text"] == "小明有 5 个苹果\n妈妈又给了他 3 个\n\n他一共有多少个？"
    assert entries[0]["student_answer"] == "8 个"


def test_preline_rule_covers_nl_and_print_steps():
    """换行保留的 CSS 口径：新增的 .nl 兜底类和打印步骤行都在 pre-line 里。"""
    assert ".print-steps li,.nl{white-space:pre-line}" in HTML
    assert ".qtext,.ans-box,.opts,.steps li,.err-line,.math-view,.print-qtext,.print-opts,.formula,.expl,.card p,.print-steps li,.nl{white-space:pre-line}" in HTML


def test_streaming_progress_keeps_line_breaks():
    """识别结果卡（流式回显“卡片还在生成中”）：题干、孩子答案/正确答案
    不再是裸 div，挂 .nl 走 pre-line 分行显示。"""
    assert '<div class="nl">${esc((q.question_text||' in HTML
    assert '<div class="nl muted">孩子答案：${esc(q.student_answer||' in HTML


def test_test_preview_cards_keep_line_breaks():
    """设置页识别测试预览卡（testQCard）：题干/答案/错因/解析/知识点/
    配图七处都挂 .nl，换行按原文显示。"""
    assert '<div class="nl">题干：${mathHtml(q.question_text||' in HTML
    assert '<div class="nl muted">孩子答案：${mathHtml(q.student_answer||' in HTML
    # 2026-12-06 待判断规则：有错因文字时只显示文字（错因：文字），没文字
    # 时才显示类型行；div 仍挂 .nl，换行按原文显示。
    assert '<div class="nl muted">${(q.error_reason||' in HTML
    assert '错因：${esc(q.error_type)} · ${mathHtml(q.error_reason)}' in HTML
    assert '<div class="nl">题目解析：${mathHtml(q.explanation)}</div>' in HTML
    assert '<div class="nl muted">题目知识点：' in HTML
    assert '<div class="nl muted">知识点：' in HTML
    assert '<div class="nl muted">配图：${mathHtml(q.figure_text)}</div>' in HTML


def test_print_answers_keep_line_breaks():
    """打印答案版：正确答案、解析挂 .nl，解题步骤行进 pre-line 口径。"""
    assert '<div class="nl"><b>正确答案：</b>${mathHtml(q.correct_answer||' in HTML
    assert '<div class="nl" style="margin-top:6px"><b>解析：</b>${mathHtml(expl)}</div>' in HTML


def test_covered_views_still_use_preline_classes():
    """已覆盖的视图不动：识别结果卡/管理详情/重做对照的题干、错解/
    正确答案、解析、错因仍走 pre-line 容器（.qtext/.ans-box/.expl/
    .err-line），不是裸 div。"""
    assert '<div class="qtext">${mathHtml(splitStemOptions(q).stem' in HTML
    assert '<div class="qtext">${mathHtml(_sp.stem' in HTML  # 重做题干
    assert "function ansPair(q)" in HTML
    assert '<div class="expl">题目解析：${mathHtml(e)}</div>' in HTML
    assert '<p class="err-line">错因：${mathHtml(r)}' in HTML
