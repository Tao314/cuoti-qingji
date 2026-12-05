"""科学双页卷子另一版 AI 输出对照（Tristan 发来，22 张卡）。

Tristan 已定：以最新的为准。各卷子以最新版为准——语文第三版 5 张、
科学双页 22 张这版、科学后半 6 张，不再列两版差异等他定。

这一版 22 张（和上一版 17 张的不同，以这版为准）：
- ①变声正确、②西瓜做错、③暖水瓶做错、④铝片琴孩子 C、正确答案 B、
  做错了、⑤风铃正确、⑥“高”正确、⑦粗细正确、⑧连线做错。
- 钢尺小题拆开单张卡：⑨钢尺(1) 正确、⑩钢尺(2) 没做、⑪钢尺(3) 正确、
  ⑫钢尺(4) 正确、⑬钢尺(5) 正确（17 张版是 (1)(2) 并一道、(3)(4)(5)
  并一道，这版不强行并，以 AI 给的为准）。
- 编钟小题拆开单张卡：⑭编钟(1)、⑮编钟(2)、⑯编钟(3)，都正确。
- ⑰竖笛正确（孩子答案是拼音 kōng qì / yuè dī，原样进卡）、⑱古筝正确
  （孩子答案拼音 jǐn）、⑲AB弦正确。
- ⑳二胡孩子 A、正确答案 B、做错了。
- ㉑吸管笛正确、㉒小提琴孩子 C（标记在④的位置）、正确答案 ④、正确。
- #10 没做卡 AI 给了错因和知识点（“孩子未作答…重复实验目的”），
  按原样进卡，不按“错因只在答错时给”删掉。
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


# 22 张卡：(题干关键词，孩子答案，正确答案，批复，错因，知识点)
_CARDS = [
    ("变声软件改变的是声音的音调", "音调", "音调", "正确", "", ""),
    ("拍打西瓜判断成熟度，发出声音的高低不同", "强弱", "高低", "做错了",
     "混淆了音调和音量", "声音的高低（音调）"),
    ("往暖水瓶中倒水，听到的声音会越来越高", "B", "C", "做错了",
     "不理解空气柱振动与音调的关系", "声音的高低（音调）"),
    ("从左往右依次敲击铝片琴的铝片，发出的声音越来越低", "C", "B", "做错了",
     "铝片越短振动越快音调越高，从左往右铝片变短，声音应越来越高",
     "声音的高低（音调）"),
    ("风铃上的金属管不可能长短粗细都一样", "C", "C", "正确", "", ""),
    ("句子中的“高”指的是音调的是唱不上去", "B", "B", "正确", "", ""),
    ("探究物体发出声音的高低与物体粗细的关系，选用的实验材料",
     "B", "B", "正确", "", ""),
    ("将下列声音的特点用线连一连：振幅大—声音越强", "振幅大—声音越高", "振幅大—声音越强", "做错了",
     "把振幅与频率、音量与音调完全混淆了", "声音的高低与强弱"),
    ("钢尺实验(1) 做实验时，为了防止钢尺敲打桌面而发出敲击声，要使钢尺紧贴桌沿，再用力按住",
     "A", "A", "正确", "", ""),
    ("钢尺实验(2) 该科学兴趣小组的同学们将每次实验都重复了3次，是为了什么",
     "", "避免偶然性，寻找普遍规律", "没做",
     "孩子未作答，重复实验是为了避免偶然性、寻找普遍规律（重复实验目的）",
     "科学探究方法、重复实验目的"),
    ("钢尺实验(3) 钢尺伸出桌面的长度 8、12、16、20 厘米，声音高低填高、较高、较低、低",
     "高、较高、较低、低", "高、较高、较低、低", "正确", "", ""),
    ("钢尺实验(4) 当钢尺伸出桌面的长度为 8 厘米时，钢尺振动得最快，发出的声音最高",
     "8，高", "8，高", "正确", "", ""),
    ("钢尺实验(5) 实验结果与其他同学的不一致，此时应该检查和对比后再重新进行实验",
     "B", "B", "正确", "", ""),
    ("编钟(1) 演奏时，要使编钟发出更强的声音，用更大的力敲击钟体",
     "A", "A", "正确", "", ""),
    ("编钟(2) 编钟的声音是由钟体振动产生的", "B", "B", "正确", "", ""),
    ("编钟(3) 在同一排用相同的力依次从左往右敲击各个钟体，声音会越来越高",
     "B", "B", "正确", "", ""),
    ("竖笛：按住不同的笛孔发出不同的音调，是因为竖笛里的空气柱振动发声，振动越慢，音调越低",
     "kōng qì / yuè dī", "空气柱、越低", "正确", "", ""),
    ("古筝：琴弦发出声音太低时，把琴弦调紧些",
     "jǐn", "紧", "正确", "", ""),
    ("拨动 AB 之间的弦，弦振动发声的部分是 AB 之间的弦",
     "B", "B", "正确", "", ""),
    ("二胡一粗一细两根弦，细弦发出的声音高，粗弦发出的声音低",
     "A", "B", "做错了", "弦越细振动越快音调越高，细弦高、粗弦低",
     "弦的粗细与音调的关系"),
    ("吸管笛：用粗细不同、其他条件都相同的吸管进行实验",
     "C", "C", "正确", "", ""),
    ("小提琴四根弦，用同样的力度拨动，发出的声音最高的是④号弦",
     "C", "④", "正确", "", ""),
]


def _reply():
    parts = []
    for q, sa, ca, verdict, err, kp in _CARDS:
        parts.append(
            "#题目\n" + q +
            "\n#配图\n无"
            "\n#孩子的手写答案\n" + sa +
            "\n#这道题的正确答案\n" + ca +
            "\n#批复\n" + verdict +
            "\n#题目解析\n解析略。"
            "\n#题目知识点\n声音"
            "\n#错因\n" + err +
            "\n#知识点\n" + kp)
    return "\n---\n".join(parts)


def test_paper_22_cards_science_double_v2(monkeypatch, tmp_path):
    """科学双页最新版 22 张卡：钢尺/编钟小题拆开单张卡，不强行并；
    ④铝片琴、⑳二胡以这版为准（做错了）；⑰⑱拼音手写答案原样进卡；
    #10 没做卡的错因/知识点原样进卡，不删。"""
    out = _run_paper(monkeypatch, tmp_path, _reply())
    qs = out["questions"]
    assert len(qs) == 22

    # 批复映射：正确→False、做错了→True、没做→None
    expected_wrong = [False, True, True, True, False, False, False, True,
                      False, None, False, False, False, False, False,
                      False, False, False, False, True, False, False]
    assert [q["is_wrong"] for q in qs] == expected_wrong

    # ④铝片琴（第 4 张）：孩子 C、正确答案 B、做错了
    assert qs[3]["student_answer"].strip() == "C"
    assert qs[3]["correct_answer"].strip() == "B"
    assert qs[3]["is_wrong"] is True and qs[3]["error_reason"]

    # 钢尺小题拆开单张卡：⑨⑩⑪⑫⑬ 各一道，没有并成 (1)(2)/(3)(4)(5)
    for i in (8, 9, 10, 11, 12):
        assert "钢尺" in qs[i]["question_text"]
    assert qs[8]["question_text"] != qs[9]["question_text"]

    # #10 没做卡（第 10 张）：错因/知识点原样进卡，不删
    c10 = qs[9]
    assert c10["is_wrong"] is None  # 没做也建卡
    assert "未作答" in c10["error_reason"]
    assert c10["knowledge_points"]

    # 编钟小题拆开单张卡：⑭⑮⑯ 各一道
    for i in (13, 14, 15):
        assert "编钟" in qs[i]["question_text"]
        assert qs[i]["is_wrong"] is False

    # ⑰竖笛、⑱古筝：拼音手写答案原样进卡
    assert "kōng qì" in qs[16]["student_answer"]
    assert "jǐn" in qs[17]["student_answer"]

    # ⑳二胡（第 20 张）：孩子 A、正确答案 B、做错了
    assert qs[19]["student_answer"].strip() == "A"
    assert qs[19]["correct_answer"].strip() == "B"
    assert qs[19]["is_wrong"] is True and qs[19]["error_reason"]

    # ㉒小提琴（第 22 张）：孩子 C（标记在④的位置）、正确答案 ④、正确
    assert qs[21]["student_answer"].strip() == "C"
    assert "④" in qs[21]["correct_answer"]
    assert qs[21]["is_wrong"] is False

    # 答对的卡错因/知识点留空
    for i, q in enumerate(qs):
        if expected_wrong[i] is False:
            assert q["error_reason"] == "" and q["knowledge_points"] == [], q
