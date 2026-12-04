"""错解与正确答案并排显示测试（2026-12-02 Tristan 补：要录入错误答案，方便以后
回顾为什么错了）。核对卡、编辑卡、解析卡、复习页上，错解和正确答案必须并排
同时出现，不要只显示正确答案；错解是手写错误答案的原样记录。
纯前端静态检查，不联网、不用真 Key。"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

ROOT = os.path.dirname(os.path.dirname(__file__))


def _html():
    return open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()


def test_ans_pair_css_is_two_columns():
    """并排容器：两列等宽，手机上也保持两列（不像 .grid2 那样折成一列）。"""
    html = _html()
    assert ".ans-pair{display:grid;grid-template-columns:1fr 1fr" in html
    assert ".ans-box.wrong" in html and ".ans-box.right" in html


def test_ans_pair_helper_shows_wrong_and_correct_together():
    """共用 helper：一次同时渲染错解和正确答案，两边缺一不可。"""
    html = _html()
    assert "function ansPair(q)" in html
    assert "孩子错解" in html and "正确答案" in html
    assert "q.student_answer" in html and "q.correct_answer" in html
    # 解析卡（步骤卡 + 行内步骤）和复习页都用它，不再只写正确答案
    assert "ansPair(q)" in html
    assert "${ansPair(q)}" in html


def test_draft_card_wrong_and_correct_side_by_side():
    """核对卡：错解 textarea 和正确答案 textarea 在同一个 ans-pair 里并排，
    不是上下堆叠；错解标签只留“孩子错解”四个字（2026-12-04 Tristan 定，括号说明啰嗦、去掉）。"""
    html = _html()
    assert 'id="d-s-${id}"' in html and 'id="d-a-${id}"' in html
    m = re.search(r'<div class="ans-pair">.*?id="d-s-\$\{id\}".*?id="d-a-\$\{id\}".*?</div></div>',
                  html, re.S)
    assert m, "核对卡的错解/正确答案不在同一个 ans-pair 里"
    assert "手写错误答案，原样" not in html
    assert "<label>孩子错解</label>" in html


def test_edit_card_wrong_and_correct_side_by_side():
    """编辑卡：错解和正确答案同样并排。"""
    html = _html()
    assert 'id="e-s"' in html and 'id="e-a"' in html
    m = re.search(r'<div class="ans-pair">.*?id="e-s".*?id="e-a".*?</div></div>',
                  html, re.S)
    assert m, "编辑卡的错解/正确答案不在同一个 ans-pair 里"


def test_review_round_shows_both_not_only_wrong_answer():
    """复习页：本轮题目同时显示错解和正确答案（对照看为什么错），不再是
    只显示错解、正确答案要点“看解析”才见，也不再是只显示正确答案。"""
    html = _html()
    # renderRound 用 ansPair，不再是单独一行“孩子错解：…”
    assert "孩子错解：${mathHtml(q.student_answer" not in html
    assert "${ansPair(q)}" in html
    # 解析卡也不再是孤零零一行“正确答案：…”
    assert '<p class="muted">正确答案：${mathHtml(q.correct_answer' not in html
