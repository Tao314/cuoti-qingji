"""整页提示词最终版（Tristan 2026-12-06 10:59 给的原文，一字不改）+ # 标记解析。

- 发给 AI 的只有这一版原文：没有 system 消息、没有格式约束、没有错因清单、
  没有候选知识点、没有科目/年级后缀、没有示例（00:46 硬要求，回归测试锁死）。
- 解析主路是 # 标记切自由文本（_parse_hash_paper），JSON 只作备选；
  AI 输出不再保证是干净 JSON，解析不到的字段留空、不猜。
- 对照 Tristan 发的 DeepSeek 语文卷子 6 张卡验建卡：8 个字段一字不差进卡，
  “没做”的题也要建卡；科学卷子两张的 AI 结果还没发，先按语文这 6 张验。
不真调 API；mock _vision_with_fallback。
"""
import asyncio
import base64
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from PIL import Image  # noqa: E402

import llm as llm_mod  # noqa: E402

# Tristan 2026-12-06 10:59 给的提示词原文，一字不改地锁在这里（取代 2026-12-06 01:16 那版）。
TRISTAN_PAPER_PROMPT = """你是资深的中小学教师，获取图片上的所有文字图片信息并摘录，获取后，再次对照图片核查，如果有遗漏，将信息补全。然后识别孩子的答案，并给出每道题的正确答案，判断孩子的作业是否正确，并按照下方格式给每道题建立题卡，无论孩子的答案对错，都需要建卡，建卡的顺序要按照图片上的文字顺序来，题号必须和图片上的题号一致，建卡的格式务必遵循下方格式。

#卡号，这个是我们自己的编号，从1开始按顺序计数，每张卡一个号码
#题目，务必包含题目编号前的描述性文字，以及本身的题目和所有候选项，包括本大题下所有的小题，此外，如果几道题目有关联性，那么它们算作一道题目，属于同一大题的不同小题都要放在一起，属于同一题卡。如果小题与小题之间没有，则无需把它们放在同一张卡里。同一题卡内的题目必须要有连贯性。
#配图
#孩子的手写答案
#这道题的正确答案
#批复，给出“正确”或者“做错了”，或者“没做”
#错因，如果孩子答案错误，指出错误原因，如果正确，此处留空
#题目解析，深入浅出的解析这道题目应该怎么做，要注意什么，有什么坑
#题目知识点，指出本题的相关知识点，公式，句法语法

建完卡后，再次核图片，统计题目数量，对比卡片数量，是否有遗漏，再次核对孩子的答案与正确答案，再次核查卡片格式，还有题目如有误判，按错题卡格式，用相同卡号再次创建卡片

最后，统计卡片数量，相同的题卡有更新的只算一张卡。"""

# Tristan 发的 DeepSeek 语文卷子 AI 回复（# 文本，6 张卡精简版，按 10:59 版
# 新字段顺序改写：#错因 在 #批复 后、#题目解析、#题目知识点 在最后，#知识点头
# 已删；10:59 版 #题目知识点 每题都填，卡 1 给了“多音字”，其余 AI 没给就留空）：
# 题卡 1 批注 D/正确、题卡 2 注音/正确、题卡 3 圈蔬菜/没做、
# 题卡 4 惯用语 ⑤①②/正确、题卡 5 心情卡仿写/正确/正确答案参考答案、
# 题卡 6 成语 A-D + 选择 B/A/C/正确。
Yuwen_HASH_REPLY = """#题目
一、读一读，给下列词语中加点的字选择正确的读音，打“√”。批注：A. pī zhù B. pī zhù C. pì zhù D. pī zhù
#配图
无
#孩子的手写答案
D
#这道题的正确答案
D
#批复
正确
#错因

#题目解析
“批”的读音是 pī，“注”的读音是 zhù，选 D。
#题目知识点
多音字

---
#题目
二、看拼音，写词语。dà dì
#配图
无
#孩子的手写答案
大地
#这道题的正确答案
大地
#批复
正确
#错因

#题目解析
dà dì 对应的词语是“大地”。
#题目知识点

---
#题目
三、请根据爸爸给小优准备的购菜清单完成练习。圈出清单里的蔬菜。白菜、苹果、萝卜、西瓜
#配图
购菜清单图
#孩子的手写答案
（图片上未看到圈画痕迹）
#这道题的正确答案
白菜、萝卜
#批复
没做
#错因

#题目解析
蔬菜是白菜和萝卜，苹果和西瓜是水果。
#题目知识点

---
#题目
四、把下列惯用语补充完整，并按顺序写序号。①胸有成竹 ②画龙点睛 ⑤守株待兔
#配图
无
#孩子的手写答案
⑤①②
#这道题的正确答案
⑤①②
#批复
正确
#错因

#题目解析
按惯用语的顺序排列是 ⑤①②。
#题目知识点

---
#题目
五、心情卡：今天我很开心，因为我学会了骑自行车。请你也写一张心情卡。
#配图
心情卡图
#孩子的手写答案
今天我很快乐，因为我得到了老师的表扬。
#这道题的正确答案
参考答案：写出自己的心情和原因即可。
#批复
正确
#错因

#题目解析
仿写心情卡，写出心情和原因，语句通顺即可。
#题目知识点

---
#题目
六、选择正确的成语填空。A. 一心一意 B. 三心二意 C. 专心致志 D. 心不在焉（1）上课要（ ）听讲。（2）做事不能（ ）。（3）他（ ）地看着书。
#配图
无
#孩子的手写答案
B、A、C
#这道题的正确答案
B、A、C
#批复
正确
#错因

#题目解析
（1）选 B 一心一意，（2）选 A 三心二意，（3）选 C 专心致志。
#题目知识点
"""


def test_paper_task_prompt_is_tristan_verbatim():
    """代码默认任务说明就是他的最终版原文；改了他的措辞这个测试就挂。"""
    assert llm_mod.PAPER_TASK_PROMPT == TRISTAN_PAPER_PROMPT
    assert llm_mod.TASK_PROMPTS["paper"] == TRISTAN_PAPER_PROMPT
    # 最终版关键句都在：编号前的描述性文字、#题目解析、#题目知识点、错因只指错误原因
    assert "务必包含题目编号前的描述性文字" in llm_mod.PAPER_TASK_PROMPT
    assert "#题目解析" in llm_mod.PAPER_TASK_PROMPT
    assert "#题目知识点" in llm_mod.PAPER_TASK_PROMPT
    assert "指出错误原因，如果正确，此处留空" in llm_mod.PAPER_TASK_PROMPT
    assert "#题目解析，深入浅出的解析这道题目应该怎么做，要注意什么，有什么坑" in llm_mod.PAPER_TASK_PROMPT
    assert "#题目知识点，指出本题的相关知识点，公式，句法语法" in llm_mod.PAPER_TASK_PROMPT
    # 10:59 新版四处变化都在：① 开头加“建卡的格式务必遵循下方格式”；
    # ② #题目解析是“深入浅出……”那句；③ #题目知识点是“指出本题的相关
    # 知识点，公式，句法语法”，每题都填，不再只在答错时填；④ 建完卡后加
    # “再次核查卡片格式”。另：“如果小题与小题之间没有”去掉了（关联性）括号。
    assert "建卡的格式务必遵循下方格式" in llm_mod.PAPER_TASK_PROMPT
    assert "再次核查卡片格式" in llm_mod.PAPER_TASK_PROMPT
    assert "还有题目如有误判" in llm_mod.PAPER_TASK_PROMPT
    assert "如果小题与小题之间没有，则无需把它们放在同一张卡里" in llm_mod.PAPER_TASK_PROMPT
    assert "如果小题与小题之间没有（关联性）" not in llm_mod.PAPER_TASK_PROMPT
    assert "#题目知识点，如果孩子答案错误，指出本题的相关知识点" not in llm_mod.PAPER_TASK_PROMPT
    # 01:16 版变化仍在：#错因 在 #批复 后、#题目解析、#题目知识点 在最后；
    # #知识点头没了（其内容由 #题目知识点 接过去）
    assert "同一题卡内的题目必须要有连贯性" in llm_mod.PAPER_TASK_PROMPT
    assert llm_mod.PAPER_TASK_PROMPT.index("#错因") < llm_mod.PAPER_TASK_PROMPT.index("#题目解析") < llm_mod.PAPER_TASK_PROMPT.index("#题目知识点")
    assert "#知识点" not in llm_mod.PAPER_TASK_PROMPT
    # 00:44 新版变化仍在：建卡顺序按图片文字顺序、题号必须和图片一致；
    # #卡号是我们自己的编号、从 1 开始按顺序计数；#题目含本大题下所有小题、
    # 同一大题的不同小题放一起、同一题卡（2026-12-06 00:45 Tristan 定：
    # 这只是提示词给 AI 的规则，系统不合卡——AI 拆几张建几张、合一张建一张）
    assert "建卡的顺序要按照图片上的文字顺序来" in llm_mod.PAPER_TASK_PROMPT
    assert "题号必须和图片上的题号一致" in llm_mod.PAPER_TASK_PROMPT
    assert "这个是我们自己的编号，从1开始按顺序计数，每张卡一个号码" in llm_mod.PAPER_TASK_PROMPT
    assert "包括本大题下所有的小题" in llm_mod.PAPER_TASK_PROMPT
    assert "属于同一大题的不同小题都要放在一起，属于同一题卡" in llm_mod.PAPER_TASK_PROMPT
    # 11:43 版四处变化仍在：摘录后再次核查补全、#卡号 第一个字段、
    # 建完卡再核图片（误判同卡号再建纠正卡）、最后统计同一卡号只算一张
    assert "再次对照图片核查，如果有遗漏，将信息补全" in llm_mod.PAPER_TASK_PROMPT
    assert "#卡号" in llm_mod.PAPER_TASK_PROMPT
    assert llm_mod.PAPER_TASK_PROMPT.index("#卡号") < llm_mod.PAPER_TASK_PROMPT.index("#题目")
    assert "用相同卡号再次创建卡片" in llm_mod.PAPER_TASK_PROMPT
    assert "相同的题卡有更新的只算一张卡" in llm_mod.PAPER_TASK_PROMPT
    # 旧版措辞不在了
    assert "（需要重复核查，确保没有遗漏）" not in llm_mod.PAPER_TASK_PROMPT
    assert "把它们放在一起，算一道题" not in llm_mod.PAPER_TASK_PROMPT
    assert "特别要关注他写的拼音声调的位置" not in llm_mod.PAPER_TASK_PROMPT
    # 格式约束已删：PAPER_FORMAT_PROMPT 常量不存在，OUTPUT_FORMATS["paper"] 为空
    assert not hasattr(llm_mod, "PAPER_FORMAT_PROMPT")
    assert not hasattr(llm_mod, "PAPER_SYSTEM_PROMPT")
    assert llm_mod.OUTPUT_FORMATS["paper"] == ""


def test_paper_user_text_is_tristan_verbatim_no_suffix():
    """user 消息就是他的原文，一字不改，不加科目/年级后缀、不加任何补充。"""
    assert llm_mod._paper_user_text(subject="科学", grade="小学四年级") == TRISTAN_PAPER_PROMPT
    assert llm_mod._paper_user_text() == TRISTAN_PAPER_PROMPT


def _img_bytes(w=1170, h=2080):
    b = io.BytesIO()
    Image.new("RGB", (w, h), "white").save(b, "JPEG")
    return b.getvalue()


def _paper_cfg():
    return {"provider": "deepseek", "base_url": "x", "api_key": "k",
            "vision_model": "deepseek-flash"}


def _run_paper(monkeypatch, tmp_path, reply, **kw):
    img = tmp_path / "p.jpg"
    img.write_bytes(_img_bytes())
    captured = []

    async def fake_fallback(messages, config, total_timeout, **kw2):
        captured.append((messages, total_timeout, kw2))
        return reply, "deepseek-flash"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    out = asyncio.run(llm_mod.vision_recognize_paper(
        str(img), subject="语文", grade="小学四年级", config=_paper_cfg(),
        candidate_kps=["声音的高低（cnk_1）"], **kw))
    return out, captured


def test_paper_prompt_regression_no_extras(monkeypatch, tmp_path):
    """回归检查（每次改提示词相关代码、每次推之前都要过这一关）：
    整页识别发给 AI 的 prompt（system 和 user 消息拼起来）就是他那版原文、
    没有附加内容——错因清单、候选知识点、格式约束、科目/年级后缀、示例，
    有任何附加文字测试就挂。"""
    out, captured = _run_paper(monkeypatch, tmp_path, Yuwen_HASH_REPLY)
    assert len(out["questions"]) == 6
    assert len(captured) == 1
    messages, timeout, kw = captured[0]
    assert timeout == llm_mod.PAPER_VISION_TIMEOUT == 150.0
    assert kw.get("thinking") is None  # 整页也关思考（2026-12-05 20:04 Tristan 定）：不再传 thinking="default"，走关思考默认
    # 只发一条 user 消息，没有 system 消息
    assert len(messages) == 1
    assert messages[0]["role"] == "user"
    parts = messages[0]["content"]
    assert len(parts) == 2  # 文本 + 图
    assert parts[0]["type"] == "text"
    assert parts[0]["text"] == TRISTAN_PAPER_PROMPT  # 一字不差，没有附加内容
    assert parts[1]["type"] == "image_url"
    joined = parts[0]["text"]
    for banned in ("错因分类清单", "只输出合法 JSON", "候选知识点", "cnk_1",
                   "声音的高低", "科目：", "年级：", "以下输出格式为固定约束",
                   "figure_bbox", "error_type", "---"):
        assert banned not in joined, banned
    # build_system_prompt("paper") 已不可用：整页识别不再走它
    import pytest
    with pytest.raises(ValueError):
        llm_mod.build_system_prompt("paper")


def test_paper_sends_original_image_once_no_strips(monkeypatch, tmp_path):
    """原图直传：1170x2080 的竖长页只调一次，传的就是原图字节，不切条；
    思考关（和单题一致）、detail=original；候选知识点不进消息；超时是整页预算 150 秒。"""
    data = _img_bytes()
    img = tmp_path / "p.jpg"
    img.write_bytes(data)
    captured = []

    async def fake_fallback(messages, config, total_timeout, **kw):
        captured.append((messages, total_timeout, kw))
        return Yuwen_HASH_REPLY, "deepseek-flash"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    out = asyncio.run(llm_mod.vision_recognize_paper(
        str(img), subject="语文", grade="小学四年级", config=_paper_cfg(),
        candidate_kps=["声音的高低（cnk_1）"]))
    assert len(captured) == 1
    messages, timeout, kw = captured[0]
    assert timeout == llm_mod.PAPER_VISION_TIMEOUT == 150.0
    assert kw.get("thinking") is None  # 整页也关思考（2026-12-05 20:04 Tristan 定）：不再传 thinking="default"，走关思考默认
    user_text = messages[0]["content"][0]["text"]
    assert user_text == TRISTAN_PAPER_PROMPT
    assert "cnk_1" not in user_text and "声音的高低" not in user_text
    img_url = messages[0]["content"][1]["image_url"]
    assert img_url.get("detail") == "original"
    sent = base64.b64decode(img_url["url"].split(",", 1)[1])
    assert sent == data  # 传的就是原图字节，没切没改
    assert len(out["questions"]) == 6


def test_paper_hash_six_cards_yuwen(monkeypatch, tmp_path):
    """语文卷 6 张卡：8 个字段一字不差进卡；批复映射（正确→False、没做→None）；
    题卡 3 没做也建了且错因留空；答对的错因留空；题目解析每张
    都有；#题目知识点 每题都填（10:59 版），卡 1 给了“多音字”，其余 AI
    没给就留空；题卡 5 系统不重判（is_wrong 以 AI 给的 False 为准，即使孩子答案和参考
    答案文本不一样）。"""
    out, _ = _run_paper(monkeypatch, tmp_path, Yuwen_HASH_REPLY)
    qs = out["questions"]
    assert len(qs) == 6  # 无论对错都要建卡
    c1, c2, c3, c4, c5, c6 = qs

    # 题卡 1：批注 D / 正确
    assert c1["question_text"] == "一、读一读，给下列词语中加点的字选择正确的读音，打“√”。批注：A. pī zhù B. pī zhù C. pì zhù D. pī zhù"
    assert c1["figure_text"] == ""  # 配图写“无”=没有配图
    assert c1["student_answer"] == "D"
    assert c1["correct_answer"] == "D"
    assert c1["is_wrong"] is False
    assert c1["explanation"] == "“批”的读音是 pī，“注”的读音是 zhù，选 D。"
    assert c1["topic_knowledge_points"] == ["多音字"]  # 10:59 版：每题都填，做对的卡也有 #题目知识点
    assert c1["error_reason"] == "" and c1["knowledge_points"] == []

    # 题卡 2：注音 / 正确
    assert c2["question_text"] == "二、看拼音，写词语。dà dì"
    assert c2["student_answer"] == "大地" and c2["correct_answer"] == "大地"
    assert c2["is_wrong"] is False
    assert c2["explanation"] == "dà dì 对应的词语是“大地”。"
    assert c2["topic_knowledge_points"] == []
    assert c2["error_reason"] == "" and c2["knowledge_points"] == []

    # 题卡 3：圈蔬菜 / 没做——题干含编号前的描述性文字，孩子答案原样保留
    assert c3["question_text"] == "三、请根据爸爸给小优准备的购菜清单完成练习。圈出清单里的蔬菜。白菜、苹果、萝卜、西瓜"
    assert "请根据爸爸给小优准备的购菜清单完成练习。" in c3["question_text"]
    assert c3["figure_text"] == "购菜清单图"
    assert c3["student_answer"] == "（图片上未看到圈画痕迹）"
    assert c3["correct_answer"] == "白菜、萝卜"
    assert c3["is_wrong"] is None  # 没做
    assert c3["explanation"] == "蔬菜是白菜和萝卜，苹果和西瓜是水果。"
    assert c3["topic_knowledge_points"] == []
    assert c3["error_reason"] == "" and c3["knowledge_points"] == []  # 没做也留空

    # 题卡 4：惯用语 ⑤①② / 正确
    assert c4["student_answer"] == "⑤①②" and c4["correct_answer"] == "⑤①②"
    assert c4["is_wrong"] is False
    assert c4["topic_knowledge_points"] == []
    assert c4["error_reason"] == "" and c4["knowledge_points"] == []

    # 题卡 5：心情卡仿写 / 正确 / 正确答案是参考答案——系统不重判
    assert c5["question_text"] == "五、心情卡：今天我很开心，因为我学会了骑自行车。请你也写一张心情卡。"
    assert c5["student_answer"] == "今天我很快乐，因为我得到了老师的表扬。"
    assert c5["correct_answer"] == "参考答案：写出自己的心情和原因即可。"
    assert c5["is_wrong"] is False  # AI 给的 False 为准，不按文本比对重判
    assert c5["explanation"] == "仿写心情卡，写出心情和原因，语句通顺即可。"
    assert c5["topic_knowledge_points"] == []
    assert c5["error_reason"] == "" and c5["knowledge_points"] == []

    # 题卡 6：成语 A-D + 选择 B/A/C / 正确
    assert c6["question_text"].startswith("六、选择正确的成语填空。A. 一心一意")
    assert c6["student_answer"] == "B、A、C" and c6["correct_answer"] == "B、A、C"
    assert c6["is_wrong"] is False
    assert c6["topic_knowledge_points"] == []
    assert c6["error_reason"] == "" and c6["knowledge_points"] == []

    # 每张卡都有题目解析；#题目知识点 每题都填，AI 没给的留空（卡 1 给了“多音字”）
    for q in qs:
        assert q["explanation"], q
    assert qs[0]["topic_knowledge_points"] == ["多音字"]
    assert all(q["topic_knowledge_points"] == [] for q in qs[1:]), qs


def test_paper_items_pass_through_ungrouped(monkeypatch, tmp_path):
    """同一大题的关联小题由模型按提示词并成一道卡发回来，系统不拆不并、
    不去重：回几道就留几道，原样归类（JSON 备选路径也一样）。"""
    img = tmp_path / "p.jpg"
    img.write_bytes(_img_bytes(1000, 1000))

    async def fake_fallback(messages, config, total_timeout, **kw):
        items = [
            {"question_text": "⑨笙箫是靠弦的振动发声的。(1)靠什么振动(2)用相同力弹拨不同长度的弦",
             "student_answer": "弦", "correct_answer": "弦", "is_wrong": False,
             "options": [], "answer_status": "confident",
             "error_type": "待判断", "error_type_secondary": "",
             "error_reason": "", "knowledge_points": []},
            {"question_text": "⑨笙箫是靠弦的振动发声的。(1)靠什么振动(2)用相同力弹拨不同长度的弦",
             "student_answer": "弦", "correct_answer": "弦", "is_wrong": False,
             "options": [], "answer_status": "confident",
             "error_type": "待判断", "error_type_secondary": "",
             "error_reason": "", "knowledge_points": []},
        ]
        return json.dumps({"questions": items}, ensure_ascii=False), "x"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    out = asyncio.run(llm_mod.vision_recognize_paper(
        str(img), subject="科学", grade="小学四年级", config=_paper_cfg()))
    assert len(out["questions"]) == 2  # 不合并、不去重


def test_paper_verdict_mapping_and_wrong_only_fields(monkeypatch, tmp_path):
    """批复映射：正确→is_wrong false 且错因/知识点留空；做错了→true 且
    错因文字和知识点原样保留；没做→null（JSON 备选路径）。"""
    img = tmp_path / "p.jpg"
    img.write_bytes(_img_bytes(1000, 1000))

    async def fake_fallback(messages, config, total_timeout, **kw):
        items = [
            {"question_text": "对的题", "student_answer": "A", "correct_answer": "A",
             "is_wrong": False, "options": [], "answer_status": "confident",
             "error_type": "待判断", "error_type_secondary": "",
             "error_reason": "", "knowledge_points": []},
            {"question_text": "错的题", "student_answer": "B", "correct_answer": "A",
             "is_wrong": True, "options": [], "answer_status": "confident",
             "error_type": "概念不清", "error_type_secondary": "",
             "error_reason": "把概念记混了", "knowledge_points": ["声音的高低"]},
            {"question_text": "没做的题", "student_answer": "", "correct_answer": "A",
             "is_wrong": None, "options": [], "answer_status": "not_applicable",
             "error_type": "待判断", "error_type_secondary": "",
             "error_reason": "", "knowledge_points": []},
        ]
        return json.dumps({"questions": items}, ensure_ascii=False), "x"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    out = asyncio.run(llm_mod.vision_recognize_paper(
        str(img), subject="科学", grade="小学四年级", config=_paper_cfg()))
    assert len(out["questions"]) == 3  # 无论对错都要建卡
    ok, wrong, undone = out["questions"]
    assert ok["is_wrong"] is False and ok["error_reason"] == ""
    assert ok["knowledge_points"] == []
    assert wrong["is_wrong"] is True
    assert wrong["error_reason"] == "把概念记混了"
    assert wrong["knowledge_points"] == ["声音的高低"]
    assert undone["is_wrong"] is None and undone["answer_status"] == "not_applicable"


def test_paper_json_compat(monkeypatch, tmp_path):
    """JSON 兼容：AI 回旧 JSON 也能解析（备选路径）；新字段缺了留空、不猜。"""
    out, _ = _run_paper(monkeypatch, tmp_path, json.dumps({"questions": [
        {"question_text": "旧格式题：2+3=?", "student_answer": "5",
         "correct_answer": "5", "is_wrong": False, "options": [],
         "answer_status": "confident",
         "error_type": "待判断", "error_type_secondary": "",
         "error_reason": "", "knowledge_points": []},
    ]}, ensure_ascii=False))
    assert len(out["questions"]) == 1
    q = out["questions"][0]
    assert q["question_text"] == "旧格式题：2+3=?"
    assert q["is_wrong"] is False
    assert q["explanation"] == "" and q["topic_knowledge_points"] == []
    assert q["figure_text"] == ""


def test_paper_all_fail_raises(monkeypatch, tmp_path):
    img = tmp_path / "p.jpg"
    img.write_bytes(_img_bytes(1000, 1000))

    async def fake_fallback(messages, config, total_timeout, **kw):
        raise llm_mod.LLMError("视觉调用超时")

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    import pytest
    with pytest.raises(llm_mod.LLMError):
        asyncio.run(llm_mod.vision_recognize_paper(
            str(img), subject="科学", grade="小学四年级", config=_paper_cfg()))


# ---------- 2026-12-05 11:43 新版三点 ----------

# 同一卡号的纠正卡：卡 1 先判正确，核对后发现误判，同卡号 1 再建一张
# （做错了）；卡 2 三种卡号写法都要认：#卡号 1 / #卡号：2 / 卡号 3（不带 #）。
# 字段顺序按 10:59 版：#错因 在 #批复 后、#题目解析、#题目知识点 在最后；
# #知识点头已删，纠正卡的知识点只走 #题目知识点（每题都填）。
CORRECTION_HASH_REPLY = """#卡号 1
#题目
一、2+3=？
#配图
无
#孩子的手写答案
5
#这道题的正确答案
5
#批复
正确
#错因

#题目解析
2 加 3 等于 5。
#题目知识点

---
#卡号：1
#题目
一、2+3=？
#配图
无
#孩子的手写答案
4
#这道题的正确答案
5
#批复
做错了
#错因
口算错误
#题目解析
2 加 3 等于 5，不是 4。
#题目知识点
加法

---
#卡号：2
#题目
二、9-4=？
#配图
无
#孩子的手写答案
5
#这道题的正确答案
5
#批复
正确
#错因

#题目解析
9 减 4 等于 5。
#题目知识点

---
卡号 3
#题目
三、5+5=？
#配图
无
#孩子的手写答案
10
#这道题的正确答案
10
#批复
正确
#错因

#题目解析
5 加 5 等于 10。
#题目知识点

核对说明：共 3 张
"""


def test_paper_card_no_variants_and_correction_override(monkeypatch, tmp_path):
    """#卡号 三种写法都认（#卡号 1 / #卡号：2 / 卡号 3）；同一卡号的纠正卡
    以后一张为准、计数只算一张：卡 1 两张变一张，内容是纠正卡那张（做错了、
    答案 4、错因口算错误）；三张卡号 1/2/3，AI 报共 3 张，对得上不告警。"""
    out, _ = _run_paper(monkeypatch, tmp_path, CORRECTION_HASH_REPLY)
    qs = out["questions"]
    assert len(qs) == 3
    assert [q["card_no"] for q in qs] == ["1", "2", "3"]
    c1 = qs[0]
    assert c1["student_answer"] == "4"  # 纠正卡的内容为准
    assert c1["is_wrong"] is True
    assert c1["error_reason"] == "口算错误"
    assert c1["explanation"] == "2 加 3 等于 5，不是 4。"
    assert c1["topic_knowledge_points"] == ["加法"]  # 10:59 版：每题都填 #题目知识点
    assert c1["knowledge_points"] == []  # #知识点头已删，新回复不再给 knowledge_points
    assert qs[1]["card_no"] == "2" and qs[1]["is_wrong"] is False
    assert qs[2]["card_no"] == "3" and qs[2]["is_wrong"] is False
    assert not out["recognition_warnings"]


def test_paper_card_count_mismatch_no_warning_ai_count_is_final(monkeypatch, tmp_path):
    """2026-12-06 00:46 Tristan 定：AI 说有几题就几题——AI 报“核对说明：共 3 张”，
    实际只解析出 2 张（卡 3 被截掉/漏了），系统也不数题、不告警、不补卡：
    解析出几张就建几张，原样呈现，顺序按 AI 回的来（卡号 1、2 不重排）；
    数题/核对是 AI 自己的事，提示词里的统计只是让 AI 自己核对。"""
    out, _ = _run_paper(monkeypatch, tmp_path, CORRECTION_HASH_REPLY.replace(
        "卡号 3\n#题目\n三、5+5=？\n#配图\n无\n#孩子的手写答案\n10\n#这道题的正确答案\n10\n#批复\n正确\n#错因\n\n#题目解析\n5 加 5 等于 10。\n#题目知识点\n\n", ""))
    qs = out["questions"]
    assert len(qs) == 2  # 纠正卡去重后 2 张，AI 说几张就几张，不补卡
    assert [q["card_no"] for q in qs] == ["1", "2"]  # 顺序、卡号按 AI 原样，不重排
    assert not any("共 3 张" in w for w in out["recognition_warnings"]), \
        out["recognition_warnings"]


def test_paper_no_stated_count_no_warning(monkeypatch, tmp_path):
    """AI 没报卡数时不告警：Yuwen 语文卷 6 张卡无计数文字，warnings 为空。"""
    out, _ = _run_paper(monkeypatch, tmp_path, Yuwen_HASH_REPLY)
    assert len(out["questions"]) == 6
    assert out["recognition_warnings"] == []
    assert all(q["card_no"] == "" for q in out["questions"])  # 旧输出无卡号


def test_paper_stated_count_ignores_body_numbers(monkeypatch, tmp_path):
    """计数文字只认末尾的计数表述：题干/解析里的“共 6 张”不算数，
    不因此误告警。"""
    reply = """#卡号 1
#题目
一、桌上有 6 张卡片，共 6 张都要数一数。
#配图
无
#孩子的手写答案
6
#这道题的正确答案
6
#批复
正确
#错因

#题目解析
一共 6 张卡片都数对了。
#题目知识点

核对说明：共 1 张
"""
    out, _ = _run_paper(monkeypatch, tmp_path, reply)
    assert len(out["questions"]) == 1
    assert out["recognition_warnings"] == []
