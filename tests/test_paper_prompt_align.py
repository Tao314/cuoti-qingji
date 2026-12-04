"""整页提示词对齐 Tristan 的 DeepSeek 原文（2026-12-04）。

他直接找 DeepSeek 时用的就是下面这段话，识别没问题；系统里这段话之前
只放在 system 角色，user 消息只剩一句缩写“识别这张整页试卷图里的所有
题目。”，切条时 system 说“整页所有题一道别漏”、user 说“只认这一段”，
两边还互相矛盾。对齐办法：user 消息也用他的原文，一字不改；切条只把
开头一句的作用域缩到这一段，其余五句原文不动。错因清单仍按系统那套动
态注入（system 里 build_system_prompt 拼 error_types_task_line），不写
死进提示词、不进 user 消息。
不真调 API；mock _vision_with_fallback。
"""
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

import llm as llm_mod  # noqa: E402

# Tristan 2026-12-04 20:17 给的提示词原文，一字不改地锁在这里。
TRISTAN_PAPER_PROMPT = """识别这张整页试卷图里的所有题目，一道都不要漏，也不要把一道题拆成两道、不要把两道题并成一道；一页最多 50 道题。
每道题：题干和选项只认印的字（含印的拼音），手写不进题干和选项；孩子答案原样录（含手写拼音），认不准写空。
给出简洁正确答案（不写步骤），不确定留空、不编造；请判断孩子答案是否正确，没判断出来就写 null。
题目本身有配图（几何图、实验图、统计图等）时，给出配图区域 figure_bbox；没有配图的题不给配图区域。
每道题再从错因分类清单里选一个最贴合的错因预填 error_type，选不出来写待判断，不猜；次错因是清单里和主错因不同的另一类，推不出来留空。
这一步只认题目、答案和对错、错因预选，不关联知识点、不给解题步骤（后台另补）。"""


def test_paper_task_prompt_is_tristan_verbatim():
    """代码默认任务说明就是他的原文；改了他的措辞这个测试就挂。"""
    assert llm_mod.PAPER_TASK_PROMPT == TRISTAN_PAPER_PROMPT
    assert llm_mod.TASK_PROMPTS["paper"] == TRISTAN_PAPER_PROMPT


def test_paper_system_prompt_starts_with_tristan_plus_dynamic_error_list():
    """system 提示词：他的原文打头，后面动态拼上当前错因清单（不写死），
    再接固定格式段；DB 里他自己改过的文本不受影响（种子逻辑只更新未改过的行）。"""
    sp = llm_mod.build_system_prompt(
        "paper", error_types=[{"name": "审题理解错误", "description": "没看清题意",
                               "example": "把 12 抄成 21"}])
    assert sp.startswith(TRISTAN_PAPER_PROMPT)
    assert "审题理解错误" in sp and "把 12 抄成 21" in sp
    assert "只输出合法 JSON" in sp  # 固定格式段还在
    assert "knowledge_points" in sp  # 格式段说不要输出知识点（后台另补）


def test_paper_user_text_single_is_tristan_verbatim():
    """整页一次调：user 消息就是他的原文 + 科目/年级，不另写缩写版。"""
    text = llm_mod._paper_user_text(0, 1, subject="科学", grade="小学四年级")
    assert text.startswith(TRISTAN_PAPER_PROMPT)
    assert text.endswith("科目：科学。年级：小学四年级。")
    assert "只认这一段" not in text


def test_paper_user_text_strip_scopes_only_first_line():
    """切条：只把开头一句缩到这一段，其余五句原文不动；不再出现没加作用域的
    “识别这张整页试卷图里的所有题目”这句，避免和 system 的整页要求打架。"""
    text = llm_mod._paper_user_text(0, 2, subject="科学", grade="小学四年级")
    assert text.startswith("下面这张图是整页试卷图的第 1/2 段，"
                          "只认这一段里出现的题目，不要把其他段的题也算进来。")
    assert "识别这张整页试卷图的第 1/2 段里的所有题目，一道都不要漏" in text
    assert "这一段最多 50 道题。" in text
    assert "识别这张整页试卷图里的所有题目，一道都不要漏" not in text
    for line in TRISTAN_PAPER_PROMPT.split("\n")[1:]:
        assert line in text


def test_paper_user_text_second_strip_says_2_of_2(monkeypatch):
    assert "第 2/2 段" in llm_mod._paper_user_text(1, 2)
    assert "第 1/2 段" not in llm_mod._paper_user_text(1, 2)
