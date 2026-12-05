"""语文卷子第二份 AI 输出对照（同图，不同跑法，Tristan 发来）。

- 6 张卡，其余 5 张和第一版基本一致（都是正确，字段齐全）。
- 差异只在题卡 3（圈蔬菜）：第一版说“图片上未看到圈画痕迹”、批复没做；
  这一版说孩子圈出了第二幅图（莲藕）和第三幅图（辣椒），正确答案也是圈
  莲藕和辣椒，批复正确。系统不重判、以 AI 给的为准，不判断图上到底圈没圈；
  这个差异要报给 Tristan 定以哪版为准。
- 这一版的 #错因/#知识点是空字符串（不是“（正确，留空）”文字），空字段
  进卡为空，不把“留空”两个字存进去。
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


# 第二版语文 AI 回复（# 文本，6 张卡精简版；题卡 3 与第一版不同）。
YUWEN_V2_HASH_REPLY = """#题目
一、同学们在一起交流批注的作用，其中说法错误的是哪一项？（ ）A. 方便交流自己的看法 B. 帮助加深对文章的理解 C. 能及时记录内心的想法 D. 有助于仿写其他文章
#配图
无
#孩子的手写答案
D
#这道题的正确答案
D
#批复
正确
#题目解析
批注的作用主要在于阅读时记录自己的感受、疑问、看法，从而加深对文本的理解。
#题目知识点
批注的作用、阅读理解策略
#错因

#知识点

---
#题目
二、请根据爸爸给小优准备的购菜清单完成练习。1. 小优发现清单上有不认识的字，请你帮她注音。韭菜(1斤)、生姜(1块)、芹菜(3棵)、青蒜(1捆)、辣椒(1把)、莲藕(2节)、红薯(2斤)、芋头(1斤)。需要注音的字：韭(  )、藕(  )、薯(  )、芋(  )
#配图
无
#孩子的手写答案
韭( jiǔ ) 藕( ǒu ) 薯( shǔ ) 芋( yù )
#这道题的正确答案
韭( jiǔ ) 藕( ǒu ) 薯( shǔ ) 芋( yù )
#批复
正确
#题目解析
“韭”读作jiǔ，第三声；“藕”读作ǒu，第三声；“薯”读作shǔ，第三声；“芋”读作yù，第四声。
#题目知识点
汉字拼音、声调标注
#错因

#知识点

---
#题目
二、请根据爸爸给小优准备的购菜清单完成练习。2. 小优在蔬菜区看到了以下蔬菜，其中有她要买的吗？请帮她圈出来。（图片依次为：大白菜、莲藕、辣椒、芹菜）
#配图
四幅蔬菜图片：第一幅为大白菜，第二幅为莲藕，第三幅为辣椒，第四幅为芹菜。
#孩子的手写答案
圈出了第二幅图（莲藕）和第三幅图（辣椒）
#这道题的正确答案
应圈出：莲藕（第二幅图）、辣椒（第三幅图）
#批复
正确
#题目解析
根据购菜清单，小优需要买韭菜、生姜、芹菜、青蒜、辣椒、莲藕、红薯、芋头。清单包含辣椒和莲藕，不包含大白菜和芹菜。因此应圈出莲藕和辣椒。
#题目知识点
生活常识、观察与信息提取
#错因

#知识点

---
#题目
三、在下列句子的横线中依次填入惯用语。（填序号）①打头阵 ②占上风 ③敲边鼓 ④开绿灯 ⑤挑大梁
#配图
无
#孩子的手写答案
第一空：⑤ 第二空：① 第三空：②
#这道题的正确答案
第一空：⑤ 第二空：① 第三空：②
#批复
正确
#题目解析
“挑大梁”指承担主要任务；“打头阵”指冲在最前面；“占上风”指处于优势地位。
#题目知识点
惯用语的含义与语境运用
#错因

#知识点

---
#题目
四、请从心情卡中选一个词语，仿照例句，用动作描写表现你的心情。心情卡：平静、着急、激动、骄傲、兴奋、悲伤
#配图
无
#孩子的手写答案
（着急）演讲就要开始了，可是我找不到稿子了，我在教室里急得团团转，把教室翻了个底朝天
#这道题的正确答案
（参考答案）着急：演讲就要开始了，可是我找不到稿子了，我在教室里急得团团转，把书桌翻了个底朝天。
#批复
正确
#题目解析
孩子选择了“着急”，并用“急得团团转”“翻了个底朝天”等动作生动地表现了着急的心理，符合题目要求。
#题目知识点
动作描写、心理描写、仿写句子
#错因

#知识点

---
#题目
五、把成语补充完整，并选择恰当的成语填入句中括号里。A. 尺有所____，寸有所____ B. 差之____，谬以____ C. 机不可____，时____再来 D. 仁者____，智者见智
#配图
无
#孩子的手写答案
成语补充：A. 短，长 B. 毫，千 C. 失，不 D. 见仁。选择填空：1. （ B ） 2. （ A ） 3. （ C ）
#这道题的正确答案
成语补充：A. 尺有所短，寸有所长 B. 差之毫厘，谬以千里 C. 机不可失，时不再来 D. 仁者见仁，智者见智。选择填空：1. （ B ） 2. （ A ） 3. （ C ）
#批复
正确
#题目解析
成语补充完全正确，三道选择题均正确。
#题目知识点
成语积累与运用、谚语俗语
#错因

#知识点
"""


def test_paper_hash_six_cards_yuwen_v2(monkeypatch, tmp_path):
    """第二版语文 6 张卡：题卡 3 与第一版批复不同（正确 vs 没做），系统不重判、
    以本版 AI 给的“正确”为准；空 #错因/#知识点进卡为空，不存“留空”二字。"""
    out = _run_paper(monkeypatch, tmp_path, YUWEN_V2_HASH_REPLY)
    qs = out["questions"]
    assert len(qs) == 6

    # 空字段进卡为空：任何字段都不许出现“留空”二字
    for q in qs:
        assert q["error_reason"] == "" and q["knowledge_points"] == []
        for v in (q["question_text"], q["student_answer"], q["correct_answer"],
                  q["explanation"], q["figure_text"]):
            assert "留空" not in v, q

    # 其余 5 张和第一版一致，都是正确
    for i in (0, 1, 3, 4, 5):
        assert qs[i]["is_wrong"] is False, qs[i]

    # 题卡 3（圈蔬菜）：这一版批复正确，孩子圈出了莲藕和辣椒
    c3 = qs[2]
    assert "莲藕" in c3["student_answer"] and "辣椒" in c3["student_answer"]
    assert "莲藕" in c3["correct_answer"] and "辣椒" in c3["correct_answer"]
    assert c3["is_wrong"] is False  # 以本版 AI 给的为准，不重判
    assert "莲藕" in c3["figure_text"]
    assert "不包含大白菜" in c3["explanation"] or "清单包含辣椒和莲藕" in c3["explanation"]
