"""语文卷子第三份 AI 输出对照（同图，Tristan 发来）。

和前两版都不一样：
- 5 张卡：第二题 1 注音 + 2 圈蔬菜并成一道卡（前两版都拆成两张，
  以这版为准）；其余一、三、四、五题各一道。
- 第二题批复做错了（第 2 小题漏圈了芹菜）：孩子圈了莲藕和辣椒，
  正确答案应圈莲藕、辣椒和芹菜；错因/知识点进卡，is_wrong True。
- 字段标记格式又变了：没有 # 号，卡以 ### 第一题 开头，字段是
  **题目，配图** / **写上孩子的手写答案** / **给出这道题的正确答案** /
  **批复** / **错因** / **知识点** 这种加粗标题；也没有题目解析/
  题目知识点两行（缺的留空，不猜）。
- 答对的卡错因/知识点写的是“（留空）”文字，进卡要为空，不能把
  “留空”二字存进去。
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
        str(img), subject="语文", grade="小学四年级", config=_paper_cfg()))


# 第三版语文 AI 回复（加粗标题，无 # 号；5 张卡；第二题并卡、做错了）。
YUWEN_V3_BOLD_REPLY = """### 第一题
**题目，配图**
一、同学们在一起交流批注的作用，其中说法错误的是哪一项？(  )
A. 方便交流自己的看法
B. 帮助加深对文章的理解
C. 能及时记录内心的想法
D. 有助于仿写其他文章

**写上孩子的手写答案**
D

**给出这道题的正确答案**
D

**批复**
正确

**错因**
（留空）

**知识点**
（留空）

---

### 第二题
**题目，配图**
二、请根据爸爸给小优准备的购菜清单完成练习。
[配图：右侧有购菜清单表格]
韭菜（1斤）        生姜（1块）
芹菜（3棵）        青蒜（1捆）
辣椒（1把）        莲藕（2节）
红薯（2斤）        芋头（1斤）

1. 小优发现清单上有不认识的字，请你帮她注音。
   韭(    )        藕(    )
   薯(    )        芋(    )

2. 小优在蔬菜区看到了以下蔬菜，其中有她要买的吗？请帮她圈出来。
[配图：四张蔬菜实物图，从左到右依次为大白菜、切开的莲藕、青辣椒、芹菜]

**写上孩子的手写答案**
1. 韭( jiǔ )  藕( ǒu )
   薯( shǔ )  芋( yù )
2. 图中圈出了第二幅图（莲藕）和第三幅图（辣椒）。

**给出这道题的正确答案**
1. 韭( jiǔ )  藕( ǒu )  薯( shǔ )  芋( yù )
2. 应圈出第二幅图（莲藕）、第三幅图（辣椒）和第四幅图（芹菜）。

**批复**
做错了（第2小题漏圈了芹菜）

**错因**
第1小题拼音全部正确（声调位置标注均准确）。第2小题中，孩子圈出了莲藕和辣椒，但漏圈了第四幅图（芹菜）。对照购菜清单，清单上明确列有“芹菜（3棵）”，因此芹菜也是需要购买的蔬菜。

**知识点**
生活常识与图文对应能力；汉语拼音拼写及声调标注规则。

---

### 第三题
**题目，配图**
三、在下列句子的横线中依次填入惯用语。（填序号）
①打头阵  ②占上风  ③敲边鼓  ④开绿灯  ⑤挑大梁
小天擅长跑步，班主任希望他在校运会跑步项目中（  ）。在接力赛中，班主任安排他（  ），他顺利完成第一棒，并与其他班拉开很大距离，让我们班的成绩（  ）。队员们齐心协力，最终我们班获得了冠军。

**写上孩子的手写答案**
⑤  ①  ②

**给出这道题的正确答案**
⑤  ①  ②

**批复**
正确

**错因**
（留空）

**知识点**
（留空）

---

### 第四题
**题目，配图**
四、请从心情卡中选一个词语，仿照例句，用动作描写表现你的心情。
心情卡：平静  着急  激动  骄傲  兴奋  悲伤
例：（惊讶）全班同学都愣住了，一个个张大嘴巴望着他。
（  ）________________________________________________

**写上孩子的手写答案**
（着急）演讲就要开始了，可是我找不到稿子了，我在教室里急得团团转，把教室翻了个底朝天。

**给出这道题的正确答案**
示例：（着急）演讲就要开始了，可是我找不到稿子了，我在教室里急得团团转，把教室翻了个底朝天。
（注：答案不唯一，只要能选用心情卡中的词语，并准确运用动作描写表现该心情即可。）

**批复**
正确

**错因**
（留空）

**知识点**
（留空）

---

### 第五题
**题目，配图**
五、把成语补充完整，并选择恰当的成语填入句中括号里。
A. 尺有所(  )，寸有所(  )
B. 差之(  )(  )，谬以(  )(  )
C. 机不可(  )，(  )不再来
D. (  )者见(  )，智者见智
1. 测量工作一定不能粗心大意，不然就可能“(  )”。
2. 俗话说“(  )”，我们都有优点和缺点，应该互相学习，共同进步。
3. 老师经常对我们说：“(  )。”青少年要抓住机会，努力学习。

**写上孩子的手写答案**
填空：A. 短、长；B. 毫、厘、千、里；C. 失、时；D. 仁、仁
选择：1. ( B )  2. ( A )  3. ( C )

**给出这道题的正确答案**
填空：A. 短、长；B. 毫、厘、千、里；C. 失、时；D. 仁、仁
选择：1. ( B )  2. ( A )  3. ( C )

**批复**
正确

**错因**
（留空）

**知识点**
（留空）
"""


def test_paper_bold_five_cards_yuwen_v3(monkeypatch, tmp_path):
    """第三版语文 5 张卡：加粗标题变体解析；第二题 1+2 并成一道、批复
    做错了；答对卡的“（留空）”进卡为空；没有题目解析/题目知识点两行
    的缺了留空。"""
    out = _run_paper(monkeypatch, tmp_path, YUWEN_V3_BOLD_REPLY)
    qs = out["questions"]
    assert len(qs) == 5

    # 9 个字段都不许出现“留空”二字
    for q in qs:
        for v in (q["question_text"], q["student_answer"], q["correct_answer"],
                  q["explanation"], q["figure_text"], q["error_reason"]):
            assert "留空" not in v, q
        assert "留空" not in "、".join(q["knowledge_points"])
        assert "留空" not in "、".join(q["topic_knowledge_points"])

    # 第一题：批注 D，正确；错因/知识点空
    assert qs[0]["is_wrong"] is False
    assert "批注" in qs[0]["question_text"] and "D" in qs[0]["student_answer"]
    assert qs[0]["error_reason"] == "" and qs[0]["knowledge_points"] == []

    # 第二题：1+2 并成一道卡（注音 + 圈蔬菜都在同一张卡里）
    c2 = qs[1]
    assert "注音" in c2["question_text"] and "圈出来" in c2["question_text"]
    assert "jiǔ" in c2["student_answer"] and "莲藕" in c2["student_answer"]
    assert "芹菜" in c2["correct_answer"]  # 正确答案应圈莲藕、辣椒和芹菜
    assert c2["is_wrong"] is True  # 做错了（漏圈芹菜）
    assert "漏圈" in c2["error_reason"] and "芹菜" in c2["error_reason"]
    assert c2["knowledge_points"], c2["knowledge_points"]
    assert any("生活常识" in k or "图文对应" in k for k in c2["knowledge_points"])
    # [配图：…] 行内标注抽进配图字段，不留在题干里
    assert "配图" not in c2["question_text"]
    assert "购菜清单" in c2["figure_text"] and "蔬菜实物图" in c2["figure_text"]

    # 第三、四、五题：正确，错因/知识点空；没有题目解析/题目知识点就留空
    for i in (2, 3, 4):
        assert qs[i]["is_wrong"] is False, qs[i]
        assert qs[i]["error_reason"] == "" and qs[i]["knowledge_points"] == []
        assert qs[i]["explanation"] == "" and qs[i]["topic_knowledge_points"] == []
    assert "⑤" in qs[2]["student_answer"]
    assert "着急" in qs[3]["student_answer"]
    assert "B" in qs[4]["student_answer"] and "A" in qs[4]["student_answer"]


def test_bold_parser_does_not_swallow_hash_format(monkeypatch, tmp_path):
    """# 主路优先：带 # 标记的输出仍走 # 解析，加粗解析只是 # 切不出时的
    变体备选，不抢主路。"""
    reply = """#题目
一、批注的作用是哪一项？（ ）
#配图
无
#孩子的手写答案
D
#这道题的正确答案
D
#批复
正确
#题目解析
批注用于记录阅读想法。
#题目知识点
批注的作用
#错因
（留空）
#知识点
（留空）
"""
    out = _run_paper(monkeypatch, tmp_path, reply)
    qs = out["questions"]
    assert len(qs) == 1
    assert qs[0]["is_wrong"] is False
    assert qs[0]["error_reason"] == "" and qs[0]["knowledge_points"] == []
    assert "批注" in qs[0]["explanation"]
