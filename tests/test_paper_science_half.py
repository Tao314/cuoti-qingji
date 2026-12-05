"""科学后半卷子 AI 输出对照（Tristan 发来，6 张卡）。

- 题卡 1 ⑦空竹：B，正确。
- 题卡 2 ⑧判断：孩子 √，正确答案 ×，做错了，错因一根弦按不同位置
  也能发多种音调。
- 题卡 3 ⑨箜篌 (1)-(4) 并一道：(1) 弦、从高到低（孩子）vs 从低到高
  （正确）做错，(2) A 对，(3) B 对，(4) B（孩子）vs A（正确）做错；
  批复是“第(1)题第二空做错了；第(4)题做错了”这种部分做错。
- 题卡 4 ⑩试管+尤克里里 (1)-(4) 并一道：(1) A 对，(2) 水（孩子）vs
  空气柱（正确）做错，(3) ③；③（孩子）vs ③；①（正确）第二空做错，
  (4)① A 对、② B 对；批复“第(2)题做错了；第(3)题第二空做错了”。
- 题卡 5 ⑩(4)① 单独一卡：A，正确（和题卡 4 的 (4)① 重复，AI 自己
  注明的拆分，系统不去重合并，以 AI 给的为准）。
- 题卡 6 ⑩(4)② 单独一卡：B，正确（同样和题卡 4 重复）。
不真调 API；mock _vision_with_fallback。
"""
import asyncio
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from PIL import Image  # noqa: E402

import llm as llm_mod  # noqa: E402


def _img_bytes(w=1000, h=1000):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), "white").save(buf, format="JPEG")
    return buf.getvalue()


def _paper_cfg():
    return {"provider": "deepseek", "base_url": "https://x",
            "api_key": "k", "vision_model": "deepseek-flash",
            "text_model": "deepseek-chat"}


def _run_paper(monkeypatch, tmp_path, reply):
    img = tmp_path / "p.jpg"
    img.write_bytes(_img_bytes())

    async def fake_fallback(messages, config, total_timeout, **kw2):
        return reply, "deepseek-flash"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    return asyncio.run(llm_mod.vision_recognize_paper(
        str(img), subject="科学", grade="小学四年级", config=_paper_cfg()))


# 科学后半卷子 AI 回复（# 文本，6 张卡）。
SCIENCE_HALF_HASH_REPLY = """#题目
⑦〔新素材〕空竹抖空竹是国家级非物质文化遗产。如图所示，空竹外侧有若干大小不同的气腔，当空竹转动时，空气在气腔中流动使空竹发出声音。根据物体振动频率越高，音调越高的原理，下列说法中，正确的是（ ）。
A. 气腔越小，空气振动越快，发出声音的音调越低
B. 气腔越小，空气振动越快，发出声音的音调越高
C. 气腔越大，空气振动越快，发出声音的音调越低
#配图
空竹和气腔示意图
#孩子的手写答案
B
#这道题的正确答案
B
#批复
正确
#题目解析
气腔越小，空气振动越快，音调越高。
#题目知识点
声音的高低与振动快慢
#错因

#知识点

---
#题目
⑧〔判断〕若小北想让弦乐器发出至少 4 种音调，则至少要用 4 根不同的琴弦。（ ）
#配图
无
#孩子的手写答案
√
#这道题的正确答案
×
#批复
做错了
#题目解析
一根弦按不同位置也能发出多种音调，不一定需要 4 根不同的琴弦。
#题目知识点
弦乐器发声
#错因
一根弦按不同位置也能发多种音调，不是一根弦只能发一种音调。
#知识点
弦乐器发声

---
#题目
⑨ 箜篌（如图所示）是我国历史悠久的乐器，由很多长短、粗细不同的弦组成。
(1) 箜篌是靠____的振动发出各种声音的。使用相同大小的力从细弦拨到粗弦，声音的变化是从____。
(2) 用相同大小的力弹拨不同长度的弦，发出声音最低的是（ ）。
A. 最长的弦 B. 中等长度的弦 C. 最短的弦
(3) 弦发出的声音越高，说明它振动得（ ）。
A. 越慢 B. 越快 C. 忽快忽慢
(4) 当演奏者停止拨动弦时，箜篌还能持续发出声音，主要原因是（ ）。
A. 琴弦还在振动 B. 空气还在传播声音 C. 人们的耳朵比较灵敏
#配图
箜篌图
#孩子的手写答案
(1) 弦、从高到低 (2) A (3) B (4) B
#这道题的正确答案
(1) 弦、从低到高 (2) A (3) B (4) A
#批复
第(1)题第二空做错了；第(4)题做错了
#题目解析
(1) 从细弦拨到粗弦，振动由快变慢，音调由高变低，第二空应为从低到高；(4) 演奏者停止拨动后琴弦还在振动，所以还能持续发声。
#题目知识点
弦的长短粗细与音调
#错因
(1) 第二空把音调变化方向写反了；(4) 混淆了琴弦振动与空气传播。
#知识点
弦的长短粗细与音调

---
#题目
⑩〔情境创设〕如图所示，小北用相同的试管和水制作一种既可以吹又可以敲的乐器。
(1) 分别轻敲和重敲①号试管，听到的两个声音主要是（ ）不同。
A. 音量 B. 音调 C. 音量和音调
(2) 用嘴吹试管时能听到声音，其中发声的物体是试管内的____。
(3) 用①②③号试管进行演奏，用嘴对着试管口吹气，____（填序号，下同）号试管发出的声音最低；用相同的力敲击，____号试管发出的声音最低。
(4) 接着，小北又拿出了尤克里里，他观察到尤克里里有四根粗细不同的琴弦（如图所示），按压琴弦的不同位置，会改变声音的高低。
①小北用手指分别按压位置④和⑤，是为了探究声音的高低与琴弦（ ）的关系。
A. 长短 B. 粗细 C. 松紧程度
②想要探究声音的高低与琴弦粗细的关系，手指应分别按压位置（ ）。
A. ①④ B. ①⑤ C. ②⑤
#配图
试管三支和尤克里里图
#孩子的手写答案
(1) A (2) 水 (3) ③；③ (4)① A ② B
#这道题的正确答案
(1) A (2) 空气柱 (3) ③；① (4)① A ② B
#批复
第(2)题做错了；第(3)题第二空做错了
#题目解析
(2) 吹试管时发声的是管内的空气柱，不是水；(3) 吹气时水最多的③号空气柱最短、音调最高，敲击时水最少的①号音调最低。
#题目知识点
试管乐器与空气柱振动
#错因
(2) 把发声物体认成了水；(3) 第二空把敲击时音调最低的试管认错了。
#知识点
试管乐器与空气柱振动

---
#题目
⑩(4)①小北用手指分别按压位置④和⑤，是为了探究声音的高低与琴弦（ ）的关系。
A. 长短 B. 粗细 C. 松紧程度
#配图
尤克里里琴弦图
#孩子的手写答案
A
#这道题的正确答案
A
#批复
正确
#题目解析
按压位置④和⑤改变的是琴弦的有效长度，探究的是声音高低与琴弦长短的关系。
#题目知识点
弦的长短与音调
#错因

#知识点

---
#题目
⑩(4)②想要探究声音的高低与琴弦粗细的关系，手指应分别按压位置（ ）。
A. ①④ B. ①⑤ C. ②⑤
#配图
尤克里里琴弦图
#孩子的手写答案
B
#这道题的正确答案
B
#批复
正确
#题目解析
①和⑤是同一根弦的不同位置，粗细相同；要探究粗细关系应选不同粗细的弦，如①⑤。
#题目知识点
弦的粗细与音调
#错因

#知识点
"""


def test_paper_six_cards_science_half(monkeypatch, tmp_path):
    """科学后半 6 张卡：题卡 5、6 和题卡 4 内容重复，系统不去重合并，
    以 AI 给的为准，6 张都建；题卡 3、4 批复是部分做错，按混合批复保真
    （is_wrong 待判断 + 原始批复写进题目解析开头）。"""
    out = _run_paper(monkeypatch, tmp_path, SCIENCE_HALF_HASH_REPLY)
    qs = out["questions"]
    assert len(qs) == 6

    # 题卡 1 空竹：B，正确
    assert qs[0]["is_wrong"] is False
    assert qs[0]["student_answer"].strip() == "B"
    assert qs[0]["error_reason"] == "" and qs[0]["knowledge_points"] == []

    # 题卡 2 判断：孩子 √，正确答案 ×，做错了，错因进卡
    assert qs[1]["is_wrong"] is True
    assert "√" in qs[1]["student_answer"] and "×" in qs[1]["correct_answer"]
    assert "不同位置" in qs[1]["error_reason"]
    assert qs[1]["knowledge_points"]

    # 题卡 3 箜篌 (1)-(4) 并一道：部分做错→待判断保真，不判整卡做错
    c3 = qs[2]
    assert "(1)" in c3["question_text"] and "(4)" in c3["question_text"]
    assert c3["is_wrong"] is None  # 部分做错，单档装不下，等家长核对
    assert c3["explanation"].startswith("批复：第(1)题第二空做错了；第(4)题做错了。")
    assert "写反" in c3["error_reason"]
    assert c3["knowledge_points"]

    # 题卡 4 试管+尤克里里 (1)-(4) 并一道：部分做错→待判断保真
    c4 = qs[3]
    assert "(1)" in c4["question_text"] and "(4)" in c4["question_text"]
    assert c4["is_wrong"] is None
    assert c4["explanation"].startswith("批复：第(2)题做错了；第(3)题第二空做错了。")
    assert "空气柱" in c4["correct_answer"]
    assert c4["error_reason"] and c4["knowledge_points"]

    # 题卡 5、6：和题卡 4 的 (4)①② 内容重复，AI 自己拆的，系统不去重
    assert qs[4]["is_wrong"] is False and qs[4]["student_answer"].strip() == "A"
    assert "④和⑤" in qs[4]["question_text"]
    assert qs[5]["is_wrong"] is False and qs[5]["student_answer"].strip() == "B"
    assert "粗细" in qs[5]["question_text"]
    # 重复的卡都建了，没有被合并掉
    assert qs[4]["question_text"] != qs[3]["question_text"]
    assert qs[5]["question_text"] != qs[3]["question_text"]


def test_partial_wrong_verdict_not_whole_card(monkeypatch, tmp_path):
    """对照：整卡一句话判的“做错了（第2小题漏圈了芹菜）”仍是整卡做错
    （is_wrong True），不是部分做错——只有以“第…题”列举错的小题开头
    的批复才按部分做错保真。"""
    reply = """#题目
二、购菜清单练习。1. 注音。2. 圈蔬菜。
#配图
无
#孩子的手写答案
1. 全对 2. 圈了莲藕和辣椒
#这道题的正确答案
1. 全对 2. 应圈莲藕、辣椒和芹菜
#批复
做错了（第2小题漏圈了芹菜）
#题目解析
漏圈了芹菜。
#题目知识点
生活常识
#错因
漏圈了芹菜。
#知识点
生活常识
"""
    out = _run_paper(monkeypatch, tmp_path, reply)
    qs = out["questions"]
    assert len(qs) == 1
    assert qs[0]["is_wrong"] is True
    assert "漏圈" in qs[0]["error_reason"]
