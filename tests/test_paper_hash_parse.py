"""_parse_hash_paper 单元测试（2026-12-05 Tristan 定）：
按带 # 的标记切字段——#题目、#配图、#孩子的手写答案、#这道题的正确答案、
#批复、#题目解析、#题目知识点、#错因、#知识点，别按纯文本猜，字段名以 #
后面的文字为准。不调 API，只测解析函数。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

import llm as llm_mod  # noqa: E402


def _norm(raw):
    return [x for x in (llm_mod._normalize_recognize_item(d) for d in llm_mod._parse_hash_paper(raw)) if x]


def test_hash_markers_split_fields():
    """# 标记切字段：9 个字段各归其位，内容可跨行。"""
    raw = """#题目
一、2+3=？
（1）列式计算
#配图
图中有 3 个苹果
#孩子的手写答案
5
#这道题的正确答案
5
#批复
正确
#题目解析
2 加 3 等于 5。
#题目知识点
加法、口算
#错因

#知识点
"""
    items = _norm(raw)
    assert len(items) == 1
    q = items[0]
    assert q["question_text"] == "一、2+3=？\n（1）列式计算"
    assert q["figure_text"] == "图中有 3 个苹果"
    assert q["student_answer"] == "5"
    assert q["correct_answer"] == "5"
    assert q["is_wrong"] is False
    assert q["explanation"] == "2 加 3 等于 5。"
    assert q["topic_knowledge_points"] == ["加法", "口算"]
    assert q["error_reason"] == ""
    assert q["knowledge_points"] == []


def test_hash_topic_kp_vs_kp_not_mixed():
    """#题目知识点 与 #知识点 是两个不同字段，别混：前者每道都有、原样存，
    后者只在答错时给。"""
    raw = """#题目
错题：9-4=？
#配图
无
#孩子的手写答案
6
#这道题的正确答案
5
#批复
做错了
#题目解析
9 减 4 等于 5。
#题目知识点
减法、退位减法
#错因
把 9 看成了 10，多算了 1
#知识点
退位减法
"""
    items = _norm(raw)
    assert len(items) == 1
    q = items[0]
    assert q["is_wrong"] is True
    assert q["topic_knowledge_points"] == ["减法", "退位减法"]
    assert q["knowledge_points"] == ["退位减法"]
    assert q["error_reason"] == "把 9 看成了 10，多算了 1"


def test_hash_verdict_three_way():
    """批复三档：正确→False、做错了→True、没做→None。"""
    raw = """#题目
题一
#孩子的手写答案
A
#这道题的正确答案
A
#批复
正确
#题目解析
对。
#题目知识点
甲
#错因

#知识点

---
#题目
题二
#孩子的手写答案
B
#这道题的正确答案
A
#批复
做错了
#题目解析
错了。
#题目知识点
乙
#错因
选错了
#知识点
乙
---
#题目
题三
#孩子的手写答案

#这道题的正确答案
A
#批复
没做
#题目解析
没写。
#题目知识点
丙
#错因

#知识点
"""
    items = _norm(raw)
    assert [q["is_wrong"] for q in items] == [False, True, None]
    assert len(items) == 3  # 没做的也建卡


def test_hash_separator_and_empty_fields():
    """--- 分隔多卡；空字段留空、不猜；#配图 写“无”不建图。"""
    raw = """#题目
第一题
#配图
无
#孩子的手写答案
x
#这道题的正确答案
y
#批复
做错了
#题目解析

#题目知识点

#错因
不知道
#知识点

---
#题目
第二题
#配图

#孩子的手写答案
z
#这道题的正确答案
z
#批复
正确
#题目解析
解析二
#题目知识点
点二
#错因

#知识点
"""
    parsed = llm_mod._parse_hash_paper(raw)
    assert len(parsed) == 2
    assert parsed[0]["figure_text"] == "" and parsed[0]["figure_bbox"] is None
    assert parsed[0]["explanation"] == "" and parsed[0]["topic_knowledge_points"] == []
    assert parsed[1]["figure_text"] == ""
    items = _norm(raw)
    assert items[0]["error_reason"] == "不知道"
    assert items[1]["explanation"] == "解析二"


def test_hash_figure_bbox_from_numbers():
    """#配图 里含 [x,y,w,h] 数字也解析成 figure_bbox；多个框都留。"""
    raw = """#题目
几何题
#配图
三角形图 [100, 100, 200, 200]，角标注 [300, 300, 100, 100]
#孩子的手写答案
3
#这道题的正确答案
3
#批复
正确
#题目解析
看图。
#题目知识点
几何
#错因

#知识点
"""
    parsed = llm_mod._parse_hash_paper(raw)
    assert len(parsed) == 1
    assert parsed[0]["figure_bbox"] == [100.0, 100.0, 200.0, 200.0]
    assert parsed[0]["figure_bboxes"] == [[100.0, 100.0, 200.0, 200.0],
                                          [300.0, 300.0, 100.0, 100.0]]
    assert parsed[0]["figure_text"] == "三角形图 [100, 100, 200, 200]，角标注 [300, 300, 100, 100]"


def test_hash_non_hash_text_returns_empty():
    """非 # 文本返回空列表（没有 #题目 就没有卡）。"""
    assert llm_mod._parse_hash_paper("") == []
    assert llm_mod._parse_hash_paper("模型胡言乱语，没有标记") == []
    assert llm_mod._parse_hash_paper('{"questions": []}') == []
    assert llm_mod._parse_hash_paper(None) == []
    # 只有别的 # 标记、没有 #题目，也不建卡
    assert llm_mod._parse_hash_paper("#配图\n图\n#批复\n正确") == []


def test_hash_marker_with_colon_and_spaces():
    """标记后面可带冒号/空格/同行内容，都认。"""
    raw = """#题目：第一题：1+1=？
#孩子的手写答案：2
#这道题的正确答案：2
#批复：正确
#题目解析：很简单。
#题目知识点：加法
#错因：
#知识点：
#配图：无
"""
    items = _norm(raw)
    assert len(items) == 1
    q = items[0]
    assert q["question_text"] == "第一题：1+1=？"
    assert q["student_answer"] == "2"
    assert q["is_wrong"] is False
    assert q["explanation"] == "很简单。"


def test_hash_card_no_first_field_variants():
    """#卡号 是每张卡第一个字段（2026-12-05 11:43 新版）：三种写法都认——
    “#卡号 1”“#卡号：2”“卡号 3”（不带 #）；卡号进卡，不丢。"""
    raw = """#卡号 1
#题目
一、2+3=？
#孩子的手写答案
5
#这道题的正确答案
5
#批复
正确
#题目解析
2 加 3 等于 5。
#题目知识点
加法
#错因

#知识点

---
#卡号：2
#题目
二、9-4=？
#孩子的手写答案
5
#这道题的正确答案
5
#批复
正确
#题目解析
9 减 4 等于 5。
#题目知识点
减法
#错因

#知识点

---
卡号 3
#题目
三、5+5=？
#孩子的手写答案
10
#这道题的正确答案
10
#批复
正确
#题目解析
5 加 5 等于 10。
#题目知识点
加法
#错因

#知识点
"""
    items = _norm(raw)
    assert len(items) == 3
    assert [q["card_no"] for q in items] == ["1", "2", "3"]


def test_hash_card_no_bare_line_not_swallowed_by_body():
    """裸写“卡号 …”只有编号样才认：题干/解析里的“卡号 1 对了”这种句子
    不抢、不丢内容。"""
    raw = """#卡号 1
#题目
一、卡号 1 对了是什么意思？
#孩子的手写答案
对
#这道题的正确答案
对
#批复
正确
#题目解析
卡号 1 对了就是做对了。
#题目知识点
阅读
#错因

#知识点
"""
    items = _norm(raw)
    assert len(items) == 1
    q = items[0]
    assert q["card_no"] == "1"
    assert q["question_text"] == "一、卡号 1 对了是什么意思？"
    assert q["explanation"] == "卡号 1 对了就是做对了。"


def test_hash_no_card_no_stays_empty():
    """旧输出没有 #卡号：card_no 留空，不猜、不编。"""
    raw = """#题目
一、2+3=？
#孩子的手写答案
5
#这道题的正确答案
5
#批复
正确
#题目解析
2 加 3 等于 5。
#题目知识点
加法
#错因

#知识点
"""
    items = _norm(raw)
    assert len(items) == 1
    assert items[0]["card_no"] == ""


def test_dedupe_by_card_no_later_wins_no_card_untouched():
    """同一卡号以后一张为准；无卡号的卡不参与去重。"""
    items = [
        {"card_no": "1", "question_text": "旧", "student_answer": "4"},
        {"card_no": "1", "question_text": "新", "student_answer": "5"},
        {"card_no": "", "question_text": "无号 A", "student_answer": "x"},
        {"card_no": "", "question_text": "无号 A", "student_answer": "x"},
        {"card_no": "2", "question_text": "二", "student_answer": "y"},
    ]
    out, dropped = llm_mod._dedupe_cards_by_no(items)
    assert dropped == 1
    assert len(out) == 4
    assert out[0]["question_text"] == "新"  # 位置不变、内容以后一张为准
    assert out[0]["student_answer"] == "5"
    assert [q["card_no"] for q in out] == ["1", "", "", "2"]


def test_stated_card_count_parse():
    """AI 末尾计数文字识别：只认计数表述，题干里的数字不算。"""
    assert llm_mod._parse_stated_card_count("核对说明：共 6 张") == 6
    assert llm_mod._parse_stated_card_count("卡片数量：6") == 6
    assert llm_mod._parse_stated_card_count("最后统计：6 张卡") == 6
    assert llm_mod._parse_stated_card_count("一、桌上有 6 张卡片，共 6 张都要数。") is None
    assert llm_mod._parse_stated_card_count("一共 6 张卡片都数对了。") is None
    assert llm_mod._parse_stated_card_count("") is None


def test_check_card_count_warns_only_on_mismatch():
    """计数核对：对得上 / 没报数不告警；对不上告警且写明两边数字。"""
    assert llm_mod._check_card_count("核对说明：共 3 张", [{}, {}, {}]) is None
    assert llm_mod._check_card_count("没有计数文字", [{}, {}]) is None
    w = llm_mod._check_card_count("核对说明：共 3 张", [{}, {}])
    assert w is not None and "3" in w and "2" in w
