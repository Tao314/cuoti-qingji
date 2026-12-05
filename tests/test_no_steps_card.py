"""无单独的解题步骤卡（2026-12-05 Tristan 定）。

学科页/卡片展示里不需要解题步骤卡：原来学科页顶部那块单独的
“解题步骤卡”面板（#steps-card，由 showSteps 填充）已撤掉。
题目解析仍是题卡里的一个字段（AI 原样给的 #题目解析），题卡内
“看解析”折叠区（#steps-{id}）和复习对照区的步骤展示还在，
那是题卡自身的一部分，不是单独的卡。
"""
import os

ROOT = os.path.dirname(os.path.dirname(__file__))
HTML = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()


def test_no_separate_steps_card_panel():
    assert "解题步骤卡" not in HTML
    assert "steps-card" not in HTML
    assert "看步骤" not in HTML


def test_card_inline_expand_still_exists():
    # 题卡内“看解析”折叠区还在：点看解析在卡内展开，不再填单独面板。
    assert "steps-" in HTML
    assert "showSteps" in HTML
    assert "看解析" in HTML
