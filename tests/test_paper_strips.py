"""整页切条（2026-12-04 修整页录入一塌糊涂）。

根因：DeepSeek 官方文档——每张图推理前自动缩放到总像素约 1300x1300；
1170x2080 的整页密题缩完小字只剩约 25px，模型看不清；再加一次输出
20 多道题的严格 JSON、思考又被关掉，错漏、截断、判错一起上。Tristan
直接问 DeepSeek App 能认出来，因为 App 里思考是开的、一次只看一屏。
修法：竖长页横切成重叠条、每条单独调一次、思考走模型默认、detail=original、
候选知识点不再进整页提示词（和“不关联知识点”自相矛盾）；认完合并去重、
figure_bbox 换算回整页坐标。
不真调 API；mock _vision_with_fallback。样本图只在本地验几何、不进推单。
"""
import asyncio
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

import pytest  # noqa: E402
from PIL import Image  # noqa: E402

import llm as llm_mod  # noqa: E402


def _img_bytes(w=1170, h=2080):
    b = io.BytesIO()
    Image.new("RGB", (w, h), "white").save(b, "JPEG")
    return b.getvalue()


def _paper_cfg():
    return {"provider": "deepseek", "base_url": "x", "api_key": "k",
            "vision_model": "deepseek-flash"}


def _item(text, bbox=None):
    d = {"question_text": text, "student_answer": "", "correct_answer": "x",
         "is_wrong": None, "options": [], "answer_status": "not_applicable"}
    if bbox is not None:
        d["figure_bbox"] = bbox
    return d


# ---------- 切条几何 ----------

def test_strip_tops_short_page_single():
    assert llm_mod._paper_strip_tops(1375) == [(0, 1375)]
    assert llm_mod._paper_strip_tops(1400) == [(0, 1400)]


def test_strip_tops_tall_page_two_strips_overlap_and_cover():
    tops = llm_mod._paper_strip_tops(2080)
    assert tops == [(0, 1150), (930, 1150)]
    assert tops[0][0] + tops[0][1] > tops[1][0]  # 重叠
    assert tops[-1][0] + tops[-1][1] == 2080  # 盖到页底


def test_strip_tops_very_tall_three_strips():
    tops = llm_mod._paper_strip_tops(3000)
    assert len(tops) == 3
    assert tops[0][0] == 0 and tops[-1][0] + tops[-1][1] == 3000
    for (t1, h1), (t2, _h2) in zip(tops, tops[1:]):
        assert t1 + h1 > t2  # 相邻重叠


def test_strip_bytes_crops_real_size(tmp_path):
    img = tmp_path / "p.jpg"
    img.write_bytes(_img_bytes())
    b1 = llm_mod._paper_strip_bytes(img.read_bytes(), 0, 1150)
    b2 = llm_mod._paper_strip_bytes(img.read_bytes(), 930, 1150)
    assert Image.open(io.BytesIO(b1)).size == (1170, 1150)
    assert Image.open(io.BytesIO(b2)).size == (1170, 1150)


def test_remap_bbox_to_page():
    # 第二条 top=930、条高 1150、页高 2080：条内 y=500、h=100
    assert llm_mod._remap_bbox_to_page([100, 500, 200, 100], 930, 1150, 2080) \
        == [100, 724, 200, 55]
    assert llm_mod._remap_bbox_to_page(None, 0, 1150, 2080) is None


# ---------- 合并去重 ----------

def test_merge_drops_prefix_duplicate_keeps_longer():
    short = _item("⑨笙箫是我国历史悠久的乐器")
    full = _item("⑨笙箫是我国历史悠久的乐器，由很多长短不同的弦组成。")
    assert llm_mod._merge_paper_items([short, full]) == [full]
    assert llm_mod._merge_paper_items([full, short]) == [full]


def test_merge_keeps_sibling_subquestions():
    # 同题干下的 (1)(2) 小问：题干分叉处不同，不是前缀关系，不能误并
    q1 = _item("⑨笙箫是靠弦的振动发出声音的。(1)笙箫是靠什么振动发声的")
    q2 = _item("⑨笙箫是靠弦的振动发出声音的。(2)用相同大小的力弹拨不同长度的弦")
    assert llm_mod._merge_paper_items([q1, q2]) == [q1, q2]


def test_merge_drops_identical():
    q = _item("第一题：2+3=?")
    assert llm_mod._merge_paper_items([q, dict(q)]) == [q]


# ---------- 整页调用：切条 + 不带 KP + 思考默认 + detail ----------

def _paper_img(tmp_path, name="p.jpg", w=1170, h=2080):
    img = tmp_path / name
    img.write_bytes(_img_bytes(w, h))
    return str(img)


def test_paper_tall_page_calls_two_strips_no_kp_thinking_default(monkeypatch, tmp_path):
    """1170x2080 的页调两次：每条一段提示、候选知识点不进消息、思考走默认、
    detail=original；两条结果按顺序合并，bbox 换算回整页坐标。"""
    captured = []

    async def fake_fallback(messages, config, total_timeout, **kw):
        captured.append((messages, kw))
        user_text = messages[1]["content"][0]["text"]
        if "第 1/2 段" in user_text:
            items = [_item("第一段第一题：2+3=?", bbox=[100, 500, 200, 100]),
                     _item("⑨笙箫是我国历史悠久的乐器")]
        else:
            items = [_item("⑨笙箫是我国历史悠久的乐器，由很多长短不同的弦组成。"),
                     _item("第二段第一题：5-2=?")]
        return json.dumps({"questions": items}, ensure_ascii=False), "deepseek-flash"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    out = asyncio.run(llm_mod.vision_recognize_paper(
        _paper_img(tmp_path), subject="科学", grade="小学四年级",
        config=_paper_cfg(),
        candidate_kps=["声音的高低（cnk_1）", "声音的强弱（cnk_2）"]))
    assert len(captured) == 2
    assert [q["question_text"] for q in out["questions"]] == [
        "第一段第一题：2+3=?",
        "⑨笙箫是我国历史悠久的乐器，由很多长短不同的弦组成。",
        "第二段第一题：5-2=?",
    ]
    # 边界劈开的同一道题只留长的那道
    # 第一条的 bbox [100,500,200,100]（条内，top=0）换算回整页：y=276、h=55
    assert out["questions"][0]["figure_bbox"] == [100, 276, 200, 55]
    for messages, kw in captured:
        assert kw.get("thinking") == "default"  # 不关思考，走模型默认
        user_text = messages[1]["content"][0]["text"]
        assert "cnk_1" not in user_text and "声音的高低" not in user_text
        img_url = messages[1]["content"][1]["image_url"]
        assert img_url.get("detail") == "original"


def test_paper_short_page_single_call_full_timeout(monkeypatch, tmp_path):
    """短页（1000x1000）仍一次调完，超时就是整页预算 150 秒整。"""
    captured = {}

    async def fake_fallback(messages, config, total_timeout, **kw):
        captured["timeout"] = total_timeout
        captured["n"] = captured.get("n", 0) + 1
        return json.dumps({"questions": [_item("第一题：2+3=?")]},
                          ensure_ascii=False), "x"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    out = asyncio.run(llm_mod.vision_recognize_paper(
        _paper_img(tmp_path, w=1000, h=1000), subject="数学", grade="初三",
        config=_paper_cfg()))
    assert captured["n"] == 1
    assert captured["timeout"] == llm_mod.PAPER_VISION_TIMEOUT == 150.0
    assert len(out["questions"]) == 1


def test_paper_one_strip_fails_others_kept(monkeypatch, tmp_path):
    """某一条识别失败只记警告、其他条照常保留；不是整页报废。"""
    calls = []

    async def fake_fallback(messages, config, total_timeout, **kw):
        calls.append(messages[1]["content"][0]["text"])
        if "第 1/2 段" in calls[-1]:
            raise llm_mod.LLMError("视觉调用超时（75 秒内未完成）")
        return json.dumps({"questions": [_item("第二段第一题：5-2=?")]},
                          ensure_ascii=False), "x"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    out = asyncio.run(llm_mod.vision_recognize_paper(
        _paper_img(tmp_path), subject="科学", grade="小学四年级",
        config=_paper_cfg()))
    assert len(calls) == 2
    assert [q["question_text"] for q in out["questions"]] == ["第二段第一题：5-2=?"]
    assert any("第 1/2 段识别失败" in w for w in out["recognition_warnings"])


def test_paper_all_strips_fail_raises(monkeypatch, tmp_path):
    async def fake_fallback(messages, config, total_timeout, **kw):
        raise llm_mod.LLMError("视觉调用超时")

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    with pytest.raises(llm_mod.LLMError):
        asyncio.run(llm_mod.vision_recognize_paper(
            _paper_img(tmp_path), subject="科学", grade="小学四年级",
            config=_paper_cfg()))


# ---------- thinking 开关本身 ----------

def test_vision_fallback_thinking_default_sends_no_thinking_param(monkeypatch):
    """thinking='default'：不传 thinking 参数（模型默认开思考）；不传时沿用
    老规则：DeepSeek 关思考。"""
    captured = {}

    async def fake_call(model, messages, base_url, api_key, **kw):
        captured.update(kw)
        return '{"ok": true}'

    monkeypatch.setattr(llm_mod, "_call", fake_call)
    cfg = {"provider": "deepseek", "base_url": "x", "api_key": "k",
           "vision_model": "deepseek-flash"}
    asyncio.run(llm_mod._vision_with_fallback(
        [{"role": "user", "content": "hi"}], cfg, 10, thinking="default"))
    assert captured.get("extra_body") is None
    asyncio.run(llm_mod._vision_with_fallback(
        [{"role": "user", "content": "hi"}], cfg, 10))
    assert captured.get("extra_body") == {"thinking": {"type": "disabled"}}


# ---------- 三张样本图的几何（本地有图才跑，不进推单） ----------

SAMPLES = {
    "4D4B1125-8893-4DAA-AF8B-308D38FA56DD-photo-BFBAB508-D17B-4787-A7BE-8D234387856F.jpg": 1,
    "651D2D46-6AC4-4EA2-8E70-EC8E59BFD97F-photo-EAA90F5A-21D6-4857-BEED-05F7B25D681D.jpg": 2,
    "ED0F88E3-8D07-4978-958F-EF9C6F741949-photo-FBF89759-0D91-48D0-A7B1-03097191FF25.jpg": 2,
}


@pytest.mark.parametrize("name,expected_strips", list(SAMPLES.items()))
def test_sample_pages_strip_counts(name, expected_strips):
    """2026-12-04 三张样本：语文页 1375px 一次调完，两张科学页 2080px 各切两条。
    图不在仓库里时跳过（不许进 GitHub 推单）。"""
    path = os.path.join(os.path.expanduser("~"), "workspace", "user", "files", name)
    if not os.path.exists(path):
        pytest.skip("样本图只在本地，不进仓库")
    with Image.open(path) as im:
        assert len(llm_mod._paper_strip_tops(im.size[1])) == expected_strips
