"""文末总结/统计段不再进卡（2026-12-05 Tristan 报：整页识别末尾的
“题目数量核对：图片包含 4 个大题……总计 20 题”“最终统计：共生成 20 张
题卡”“孩子答案与正确率复核：正确题目：1, 2, 5, 6……”被切进卡、进了题库）。

修法：建卡解析时总结/统计段出现即停，不进任何卡的字段（# 主路、加粗标题、
自由文本兜底、文本录入四路）；题干本身就是总结段的卡不建（_paper_items_
from_raw 兜底过滤，带 warning）；入库守卫在 app 层（见
test_manage_summary_cleanup.py）。
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

import llm as llm_mod  # noqa: E402
import app as appmod  # noqa: E402


SUMMARY_FREE = """1. 第一题题干 2(x+3)=14
2. 第二题题干 3(x+1)=12
**题目数量核对**：图片包含4个大题，第一、二、三部分各5小题，第四部分一篇短文含5个空格，总计 **20** 题。
"""

SUMMARY_FREE_2 = """1. 题A
2. 题B
**最终统计**：共生成 **20** 张题卡（卡号1-20），其中做错 12 张。
**孩子答案与正确率复核**：**正确题目**：1, 2, 5, 6……
"""

SUMMARY_HASH = """#卡号：1
#题目：第一题题干 2(x+3)=14
#正确答案：x=4
#批复：做错了
#卡号：2
#题目：第二题题干 3(x+1)=12
#正确答案：x=3
#批复：正确
**题目数量核对**：图片包含4个大题，总计 **20** 题。
"""

SUMMARY_BOLD = """### 第一题
**题目**：第一题题干
**正确答案**：A
### 第二题
**题目**：第二题题干
**正确答案**：B
**最终统计**：共生成 **20** 张题卡
"""


def _all_text(items):
    return "\n".join(str(v) for it in items for v in it.values() if isinstance(v, str))


def test_free_text_stops_at_summary():
    cards = llm_mod._parse_free_text_paper(SUMMARY_FREE)
    assert len(cards) == 2
    assert "题目数量核对" not in _all_text(cards)
    assert "总计" not in _all_text(cards)
    assert cards[0]["question_text"].startswith("第一题题干")


def test_free_text_stops_at_final_stats_and_review():
    cards = llm_mod._parse_free_text_paper(SUMMARY_FREE_2)
    assert len(cards) == 2
    blob = _all_text(cards)
    assert "最终统计" not in blob
    assert "正确率复核" not in blob
    assert "共生成" not in blob


def test_hash_stops_at_summary():
    cards = llm_mod._parse_hash_paper(SUMMARY_HASH)
    assert len(cards) == 2
    assert "题目数量核对" not in _all_text(cards)
    assert cards[1]["question_text"].startswith("第二题题干")


def test_bold_stops_at_summary():
    cards = llm_mod._parse_bold_paper(SUMMARY_BOLD)
    assert len(cards) == 2
    assert "最终统计" not in _all_text(cards)


def test_summary_line_detector():
    for line in (
            "**题目数量核对**：图片包含4个大题，总计 **20** 题。",
            "题目数量核对：共 20 题",
            "**最终统计**：共生成 **20** 张题卡（卡号1-20）",
            "**孩子答案与正确率复核**：**正确题目**：1, 2, 5, 6",
            "核对说明：共 6 张",
            "总结：本次共 20 题",
            "## 总结",
            "共生成 20 张题卡",
            "总计 20 题"):
        assert llm_mod.is_summary_line(line), line
    for line in (
            "计算 3(x+2)=12",
            "统计图显示小明跑了多少米？",
            "总结一下本课学到的内容",
            "看统计表回答问题",
            "1. 第一题题干"):
        assert not llm_mod.is_summary_line(line), line


def test_is_summary_text_only_checks_first_line():
    assert llm_mod.is_summary_text("**最终统计**：共生成 **20** 张题卡")
    assert llm_mod.is_summary_text("\n\n**题目数量核对**：图片包含4个大题")
    assert not llm_mod.is_summary_text("计算 3(x+2)=12\n总结：这道题用去括号")
    assert not llm_mod.is_summary_text("")


def test_paper_items_from_raw_drops_summary_card():
    raw = json.dumps({"questions": [
        {"question_text": "第一题 2(x+3)=14", "correct_answer": "x=4"},
        {"question_text": "**最终统计**：共生成 **20** 张题卡（卡号1-20）",
         "correct_answer": ""},
    ]}, ensure_ascii=False)
    items, warnings = llm_mod._paper_items_from_raw(raw)
    assert len(items) == 1
    assert items[0]["question_text"].startswith("第一题")
    assert any("跳过 1 道" in w for w in warnings)


def test_paper_items_from_raw_free_text_stops_at_summary():
    items, warnings = llm_mod._paper_items_from_raw(SUMMARY_FREE_2)
    assert len(items) == 2
    assert any("已按题号切出 2 道" in w for w in warnings)
    assert "最终统计" not in _all_text(items)


def test_text_entry_stops_at_summary():
    text = ("题号：1\n题目内容：第一题题干\n正确答案：A\n"
            "题号：2\n题目内容：第二题题干\n正确答案：B\n"
            "**最终统计**：共生成 **20** 张题卡")
    entries = appmod.parse_text_entry(text)
    assert len(entries) == 2
    blob = "\n".join(e["question_text"] + e["correct_answer"] for e in entries)
    assert "最终统计" not in blob
    assert entries[1]["question_text"] == "第二题题干"
