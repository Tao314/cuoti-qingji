"""科学双页卷子 17 张卡对照验建卡（Tristan 发的 DeepSeek AI 结果原文格式：
### 大题标题 + **#题目N** 卡号头 + # 标记字段 + 文末总结段）。

- 17 张卡：#1-#8 各一道，#9 钢尺 (1)(2) 并一道，#10 钢尺 (3)(4)(5) 并一道，
  #11 编钟 (1)(2)(3) 并一道，#12-#17 各一道。
- 做错的 3 张（#2、#3、#8）错因/知识点进卡；答对的错因/知识点留空。
- #9 混合批复“(1) 正确；(2) 没做”：is_wrong 记 None（待判断），原始批复
  原样写进题目解析开头，不丢 (1) 正确的信息。
- 标题行（### 第一大题、**#题目2**、文末总结段）不许污染任何字段。
不真调 API；mock _vision_with_fallback。
"""
import asyncio
import io
import json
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


SCIENCE_HASH_REPLY = """### 第一大题：基础起跑线（3.5 声音的高低）

**#题目1**
#题目：小北发现有一种“变声软件”，可以把男生的声音变成女生的声音，也可以把女生的声音变成男生的声音，小北推测，“变声软件”改变的是声音的（  ）（填“音量”或“音调”）。
#配图：无
#孩子的手写答案：音调
#这道题的正确答案：音调
#批复：正确
#题目解析：声音的高低叫音调，由振动频率决定；声音的强弱叫音量，由振动幅度决定。
#题目知识点：声音的高低（音调）
#错因

#知识点

---
**#题目2**
#题目：小北看到妈妈在挑选西瓜时，会通过拍打西瓜来判断其成熟度，这是因为成熟度不同的西瓜被拍打时，发出声音的（  ）（填“高低”或“强弱”）不同。
#配图：无
#孩子的手写答案：强弱
#这道题的正确答案：高低
#批复：做错了
#题目解析：拍打西瓜时，西瓜的振动频率不同，发出声音的音调（高低）不同。
#题目知识点：声音的高低（音调）
#错因：混淆了音调和音量。拍打西瓜判断成熟度主要是听音调的高低，而不是声音的强弱。
#知识点：声音的高低（音调）

---
**#题目3**
#题目：小北将烧好的开水倒入暖水瓶时，随着水越来越满，听到的声音会（  ）。A. 越来越强 B. 越来越弱 C. 越来越高
#配图：无
#孩子的手写答案：B
#这道题的正确答案：C
#批复：做错了
#题目解析：往暖水瓶中倒水时，瓶内空气柱的长度会随着水位上升而变短，振动频率越快，音调就越高。
#题目知识点：声音的高低（音调）
#错因：不理解空气柱振动与音调的关系，误以为水满声音就小。
#知识点：声音的高低（音调）

---
**#题目4**
#题目：如图所示，小北从左往右依次敲击铝片琴的铝片，发出的声音（  ）。A. 越来越强 B. 越来越高 C. 越来越低
#配图：一个铝片琴，从左到右铝片依次变长。
#孩子的手写答案：C
#这道题的正确答案：C
#批复：正确
#题目解析：铝片越短，振动越快，音调越高；铝片越长，振动越慢，音调越低。
#题目知识点：声音的高低（音调）
#错因

#知识点

---
**#题目5**
#题目：小北房间的窗户外挂了一串风铃，风一吹过，就可以发出高低不同的风铃声，风铃上的金属管不可能（  ）。A. 长短不一样 B. 粗细不一样 C. 长短粗细都一样
#配图：一串管状风铃。
#孩子的手写答案：C
#这道题的正确答案：C
#批复：正确
#题目解析：如果长短粗细都一样，振动频率相同，就只能发出相同音调的声音了。
#题目知识点：声音的高低（音调）
#错因

#知识点

---
**#题目6**
#题目：小北发现，中国汉语博大精深，经常遇到字同却意义不同的情况。下列句子中的“高”指的是音调的是（  ）。A. 你朗读的声音太低了，我们听不到，希望你声音再高一点 B. 这个歌曲调太高了，我唱不上去 C. 引吭高歌
#配图：无
#孩子的手写答案：B
#这道题的正确答案：B
#批复：正确
#题目解析：A选项指音量太小；B选项指音调太高；C选项“引吭高歌”中的“高”指音量。
#题目知识点：声音的高低（音调）与音量的区分
#错因

#知识点

---
**#题目7**
#题目：小北想要探究物体发出声音的高低与物体粗细的关系，则选用的实验材料应是（  ）。A. 粗细相同、长短不同的物体 B. 长短相同、粗细不同的物体 C. 长短粗细都相同的物体
#配图：三组物体。A是一组长短不同的细管；B是一组长短相同但粗细不同的圆管；C是一组长度相同但材质或截面不同的棒。
#孩子的手写答案：B
#这道题的正确答案：B
#批复：正确
#题目解析：探究粗细对音调的影响，必须控制变量，保持长短等其他条件相同，只改变粗细。
#题目知识点：声音的高低（音调）与控制变量法
#错因

#知识点

---
**#题目8**
#题目：请帮小北将下列声音的特点用线连一连。
#配图：连线题。左侧：物体振动的幅度越大、物体振动的幅度越小、物体振动得越快、物体振动得越慢。右侧：声音越高、声音越强、声音越低、声音越弱。
#孩子的手写答案：连线为：振幅大——声音越高；振幅小——声音越弱；振动快——声音越强；振动慢——声音越低。
#这道题的正确答案：物体振动的幅度越大——声音越强；物体振动的幅度越小——声音越弱；物体振动得越快——声音越高；物体振动得越慢——声音越低。
#批复：做错了
#题目解析：振幅决定音量：幅度越大声音越强，幅度越小声音越弱。频率决定音调：振动越快声音越高，振动越慢声音越低。孩子把两组概念完全混淆了。
#题目知识点：声音的高低与强弱
#错因：把振幅与频率、音量与音调两组概念完全混淆了。
#知识点：声音的高低与强弱

---
### 第二大题：探究加速线

**#题目9（包含第1、2小题）**
#题目：(1) 做实验时，为了防止钢尺敲打桌面而发出敲击声，要使钢尺（  ）。A. 紧贴桌沿，再用力按住 B. 紧贴桌沿，再轻轻按住 C. 远离桌沿，再用力按住 (2) 该科学兴趣小组的同学们将每次实验都重复了3次，是为了____________________。
#配图：钢尺伸出桌面的实验装置图。
#孩子的手写答案：(1) A； (2) 空白未写。
#这道题的正确答案：(1) A； (2) 避免偶然性，寻找普遍规律（或减小实验误差）。
#批复：(1) 正确；(2) 没做
#题目解析：(1) 防止钢尺敲击桌面发出杂音，需要将钢尺紧贴桌沿并用力按住；(2) 重复实验是为了避免偶然性，提高实验结果的可靠性。
#题目知识点：实验操作规范与科学探究方法
#错因

#知识点

---
**#题目10（包含第3、4、5小题）**
#题目：(3) 如表所示为实验记录单，请用“低”、“较低”、“较高”或“高”填空。(4) 当钢尺伸出桌面的长度为____厘米时，钢尺振动得最快，发出的声音最____。(5) 小北发现自己的实验结果与其他同学的不一致，此时他应该（  ）。A. 把实验结果改成与其他同学一致 B. 检查和对比后再重新进行实验 C. 坚持自己的结果是正确的
#配图：实验数据记录表。
#孩子的手写答案：(3) 填写为：高、较高、较低、低；(4) 8，高；(5) B
#这道题的正确答案：(3) 高、较高、较低、低；(4) 8，高；(5) B
#批复：正确
#题目解析：钢尺伸出桌面越短，振动越快，音调越高。伸出长度为8厘米时最短，振动最快，声音最高。
#题目知识点：声音的高低与振动快慢的关系
#错因

#知识点

---
### 第三大题：素养小刻练

**#题目11**
#题目：我国是最早制造和使用编钟的国家。编钟由不同大小的钟按顺序排列而成。(1) 演奏时，要使编钟发出更强的声音，下列做法中，可行的是（  ）。A. 用更大的力敲击钟体 B. 敲击更大的钟体 C. 敲击更小的钟体 (2) 编钟的声音是由（  ）振动产生的。A. 钟架 B. 钟体 C. 木槌 (3) 在同一排用相同的力依次从左往右敲击如图所示的各个钟体，声音会（  ）。A. 越来越弱 B. 越来越高 C. 越来越低
#配图：一套编钟，从左到右钟体逐渐变小。
#孩子的手写答案：(1) A； (2) B； (3) B
#这道题的正确答案：(1) A； (2) B； (3) B
#批复：正确
#题目解析：(1) 用力越大，振幅越大，声音越强；(2) 编钟发声是钟体在振动；(3) 编钟越小，振动越快，音调越高。
#题目知识点：声音的产生与高低强弱
#错因

#知识点

---
### 第四大题：基础起跑线（3.4 乐器的声音变化）

**#题目12**
#题目：小北吹奏竖笛时，按住不同的笛孔发出不同的音调，是因为竖笛里的____振动发声，振动越慢，音调____。
#配图：竖笛。
#孩子的手写答案：空气柱，越低
#这道题的正确答案：空气柱，越低
#批复：正确
#题目解析：吹奏管乐器时，是管内的空气柱振动发声。空气柱越长，振动越慢，音调越低。
#题目知识点：管乐器发声原理与音调
#错因

#知识点

---
**#题目13**
#题目：古筝是一种民族乐器，小北通过弹拨琴弦发出声音，当琴弦发出声音太低时，小北需要把琴弦调____些。
#配图：古筝。
#孩子手写答案：紧
#这道题的正确答案：紧
#批复：正确
#题目解析：弦乐器发声太低，说明振动太慢。把琴弦调紧，可以使琴弦振动变快，从而提高音调。
#题目知识点：弦乐器音调的调节
#错因

#知识点

---
**#题目14**
#题目：小北发现拨动AB之间的弦，能发出声音。弦振动发声的部分是（  ）。A. 整根弦 B. AB之间的弦 C. AB之外的弦
#配图：一根两端固定的弦，中间有AB两个支撑点，振动部分在AB之间。
#孩子的手写答案：B
#这道题的正确答案：B
#批复：正确
#题目解析：弦乐器发声是靠有效弦长部分的振动，即两个支撑点AB之间的弦在振动。
#题目知识点：弦乐器发声部位
#错因

#知识点

---
**#题目15**
#题目：二胡是我国的传统弦乐器，它有一粗一细两根弦，它们发出声音的特点是（  ）。A. 细弦发出的声音低，粗弦发出的声音高 B. 细弦发出的声音高，粗弦发出的声音低 C. 细弦发出的声音高，粗弦发出的声音强
#配图：二胡。
#孩子的手写答案：B
#这道题的正确答案：B
#批复：正确
#题目解析：弦越细，振动越快，音调越高；弦越粗，振动越慢，音调越低。
#题目知识点：弦的粗细与音调的关系
#错因

#知识点

---
**#题目16**
#题目：小北利用吸管制作了一个小乐器——吸管笛，他猜想吸管笛所用的吸管越粗，发出的声音越低。为了检验他的猜想，下列做法中，合理的是（  ）。A. 用颜色不同、其他条件都相同的吸管进行实验 B. 用长短不同、其他条件都相同的吸管进行实验 C. 用粗细不同、其他条件都相同的吸管进行实验
#配图：吸管笛。
#孩子的手写答案：C
#这道题的正确答案：C
#批复：正确
#题目解析：要探究“粗细”对音调的影响，必须控制变量，保持长短等其他条件相同，只改变粗细。
#题目知识点：控制变量法在声音探究中的应用
#错因

#知识点

---
**#题目17**
#题目：如图所示，小提琴共有四根弦，小北用同样的力度拨动这四根弦，发出的声音最高的是（  ）。A. ① B. ② C. ④
#配图：小提琴的四根弦，标注了①②③④，其中④弦最细，①弦最粗。
#孩子的手写答案：C
#这道题的正确答案：C
#批复：正确
#题目解析：用同样的力度拨动，音调高低与弦的粗细有关。弦越细，振动越快，音调越高。图中④弦最细，发出的声音最高。
#题目知识点：弦的粗细与音调的关系
#错因

#知识点

---
### 总结
1. 完成度：除第9题第2小题未作答外，其余题目均有作答。
2. 正确率：已作答的题目大部分正确。
"""


def test_paper_hash_seventeen_cards_science(monkeypatch, tmp_path):
    """科学双页 17 张卡一字不差进卡；做错的 3 张错因/知识点进卡；
    答对的错因/知识点留空；#9/#10/#11 并卡各一道；标题行不污染字段。"""
    out = _run_paper(monkeypatch, tmp_path, SCIENCE_HASH_REPLY)
    qs = out["questions"]
    assert len(qs) == 17  # 无论对错都要建卡

    # 每张卡都有题目解析和题目知识点（区别于最后的 #知识点）
    for q in qs:
        assert q["explanation"], q
        assert q["topic_knowledge_points"], q

    # 标题行不许污染任何字段（**#题目N**、### 大题标题、文末总结段）
    for q in qs:
        for v in (q["question_text"], q["student_answer"], q["correct_answer"],
                  q["explanation"], q["figure_text"]):
            assert "**#" not in v and "###" not in v, q
        assert all("题目" not in kp or "知识点" in kp
                   for kp in q["topic_knowledge_points"]), q
        assert all("总结" not in kp and "完成度" not in kp
                   for kp in q["knowledge_points"]), q
        assert "总结" not in q["explanation"] and "完成度" not in q["explanation"]

    # #1 变声软件：音调 / 正确
    assert qs[0]["student_answer"] == "音调"
    assert qs[0]["correct_answer"] == "音调" and qs[0]["is_wrong"] is False
    assert qs[0]["error_reason"] == "" and qs[0]["knowledge_points"] == []

    # #2 拍西瓜：孩子强弱，正确答案高低 / 做错了，错因进卡
    assert qs[1]["student_answer"] == "强弱"
    assert qs[1]["correct_answer"] == "高低" and qs[1]["is_wrong"] is True
    assert "混淆了音调和音量" in qs[1]["error_reason"]
    assert qs[1]["knowledge_points"] == ["声音的高低（音调）"]

    # #3 暖水瓶：孩子 B，正确答案 C / 做错了
    assert qs[2]["student_answer"] == "B"
    assert qs[2]["correct_answer"] == "C" and qs[2]["is_wrong"] is True
    assert "空气柱" in qs[2]["error_reason"]
    assert qs[2]["knowledge_points"] == ["声音的高低（音调）"]

    # #4 铝片琴 C / 正确，配图文字进卡
    assert qs[3]["is_wrong"] is False and "铝片琴" in qs[3]["figure_text"]
    # #5 风铃 C / 正确
    assert qs[4]["is_wrong"] is False and "风铃" in qs[4]["figure_text"]
    # #6 “高”指音调 B / 正确
    assert qs[5]["student_answer"] == "B" and qs[5]["is_wrong"] is False
    # #7 粗细实验材料 B / 正确
    assert qs[6]["student_answer"] == "B" and qs[6]["is_wrong"] is False

    # #8 连线：孩子连错 / 做错了，错因和知识点进卡
    assert qs[7]["is_wrong"] is True
    assert "混淆" in qs[7]["error_reason"]
    assert qs[7]["knowledge_points"] == ["声音的高低与强弱"]
    assert "连线题" in qs[7]["figure_text"]

    # #9 钢尺 (1)(2) 并一道：混合批复 (1) 正确；(2) 没做
    assert "(1)" in qs[8]["question_text"] and "(2)" in qs[8]["question_text"]
    assert qs[8]["student_answer"] == "(1) A； (2) 空白未写。"
    assert qs[8]["is_wrong"] is None  # 混合批复记待判断，等家长核对
    assert qs[8]["explanation"].startswith("批复：(1) 正确；(2) 没做。")
    assert "(1) 正确" in qs[8]["explanation"]  # (1) 正确的信息没丢

    # #10 钢尺 (3)(4)(5) 并一道 / 正确
    assert "(3)" in qs[9]["question_text"] and "(5)" in qs[9]["question_text"]
    assert qs[9]["is_wrong"] is False
    assert qs[9]["student_answer"].startswith("(3) 填写为：高、较高、较低、低")

    # #11 编钟 (1)(2)(3) 并一道 / 正确
    assert "(1)" in qs[10]["question_text"] and "(3)" in qs[10]["question_text"]
    assert qs[10]["student_answer"] == "(1) A； (2) B； (3) B"
    assert qs[10]["is_wrong"] is False

    # #12-#17 各一道，全对
    assert qs[11]["student_answer"] == "空气柱，越低" and qs[11]["is_wrong"] is False
    assert qs[12]["student_answer"] == "紧" and qs[12]["is_wrong"] is False
    assert qs[13]["student_answer"] == "B" and qs[13]["is_wrong"] is False
    assert qs[14]["student_answer"] == "B" and qs[14]["is_wrong"] is False
    assert qs[15]["student_answer"] == "C" and qs[15]["is_wrong"] is False
    assert qs[16]["student_answer"] == "C" and qs[16]["is_wrong"] is False
    assert "④弦最细" in qs[16]["explanation"]


def test_paper_hash_mixed_verdict_json_path(monkeypatch, tmp_path):
    """混合批复 JSON 备选路径也一样：记 None（待判断），原文进题目解析开头。"""
    out = _run_paper(monkeypatch, tmp_path, json.dumps({"questions": [
        {"question_text": "混合批复题 (1)(2)", "student_answer": "(1) A；(2) 空",
         "correct_answer": "(1) A；(2) B", "is_wrong": "(1) 正确；(2) 没做",
         "options": [], "answer_status": "confident",
         "error_type": "待判断", "error_type_secondary": "",
         "error_reason": "", "knowledge_points": [],
         "explanation": "解析正文", "topic_knowledge_points": ["声音"]},
    ]}, ensure_ascii=False))
    q = out["questions"][0]
    assert q["is_wrong"] is None
    assert q["explanation"].startswith("批复：(1) 正确；(2) 没做。")
    assert q["explanation"].endswith("解析正文")
