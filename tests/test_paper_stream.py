"""整页识别流式回显 + 思考设置 + 解析兜底测试（2026-12-05 20:05/20:06/20:07/20:10 Tristan 定）：
- 思考设置：设置里可选手写“带思考 / 不带思考”，默认不带思考；整页和
  单题识别都走这个设置，改了就生效；只对 DeepSeek 发 thinking 字段。
- 流式回显：stream:true 逐段收，# 卡一完整就出一张、不用等全量；
  reasoning_content 不进卡片；流建不起来退回非流式。
- 解析兜底：# 是主路、JSON 只作 fallback；AI 先写摘录再列题号时按题号
  切卡，JSON 失败不再直接判整页失败；"## 卡号" 也认。
_llm 层全部 mock httpx，不联网、不用真 Key。
"""
import asyncio
import io
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

import llm as llm_mod  # noqa: E402

CFG = {"provider": "deepseek", "base_url": "https://api.deepseek.com/v1",
       "api_key": "test-key", "vision_model": "deepseek-flash",
       "vision_fallback_model": "", "text_model": "deepseek-chat"}
GLM_CFG = {"provider": "glm", "base_url": "https://open.bigmodel.cn/api/paas/v4",
           "api_key": "test-key", "vision_model": "glm-5.3-flash",
           "vision_fallback_model": "", "text_model": "glm-4.7-flash"}

HASH_2CARDS = """#卡号 1
#题目
11. 已知△ABC～△DEF，△ABC 的边长是 9
#配图
无
#孩子的手写答案
9
#这道题的正确答案
相似比是 3
#批复
做错了
#卡号 2
#题目
12. 计算 (√5−1)/2 的值
#配图
无
#孩子的手写答案
0.618
#这道题的正确答案
(√5−1)/2
#批复
正确
"""


def _img(tmp_path):
    from PIL import Image
    img = tmp_path / "t.jpg"
    b = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(b, "JPEG")
    img.write_bytes(b.getvalue())
    return str(img)


# ---------- mock httpx ----------

class FakeResp:
    def __init__(self, content):
        self.status_code = 200
        self.headers = {}
        self._content = content
        self.text = ""

    def json(self):
        return {"choices": [{"message": {"content": self._content}}]}


class FakeClient:
    """非流式 mock：post 一次回一段完整内容。"""
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, headers=None, json=None):
        self.calls.append(json)
        return self.script.pop(0)


class FakeStreamResp:
    def __init__(self, lines, status_code=200, body=b""):
        self.status_code = status_code
        self.headers = {}
        self._lines = list(lines)
        self._body = body
        self.consumed = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def aread(self):
        return self._body

    async def aiter_lines(self):
        for ln in self._lines:
            self.consumed += 1
            yield ln


class FakeStreamClient:
    """流式 mock：stream() 回 SSE 行；post 不该被调。"""
    def __init__(self, lines, status_code=200, body=b""):
        self.lines = lines
        self.status_code = status_code
        self.body = body
        self.calls = []
        self.resp = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def stream(self, method, url, headers=None, json=None):
        self.calls.append(json)
        self.resp = FakeStreamResp(self.lines, self.status_code, self.body)
        return self.resp

    async def post(self, url, headers=None, json=None):
        raise AssertionError("流式路径不该调 post")


def _sse_lines(text, chunk_size=40, reasoning=False):
    """把一段完整输出切成 SSE 行；reasoning=True 时先插一段 reasoning_content
    （带思考时的思考流），必须被忽略、不进卡片。"""
    lines = []
    if reasoning:
        lines.append("data: " + json.dumps(
            {"choices": [{"delta": {"reasoning_content": "先想想相似比怎么算"}}]},
            ensure_ascii=False))
    for i in range(0, len(text), chunk_size):
        lines.append("data: " + json.dumps(
            {"choices": [{"delta": {"content": text[i:i + chunk_size]}}]},
            ensure_ascii=False))
    lines.append("data: [DONE]")
    return lines


def _run_stream(monkeypatch, tmp_path, text, cfg=None, chunk_size=40, reasoning=False):
    client = FakeStreamClient(_sse_lines(text, chunk_size, reasoning))
    monkeypatch.setattr(llm_mod.httpx, "AsyncClient", lambda timeout=None: client)
    gen = llm_mod.vision_recognize_paper_stream(_img(tmp_path), config=cfg or CFG)
    return client, gen


async def _collect(gen):
    events = []
    async for ev in gen:
        events.append(ev)
    return events


# ---------- 思考设置 ----------

def test_paper_nonstream_default_disables_thinking(tmp_path, monkeypatch):
    """默认不带思考：整页非流式调用也发 thinking disabled（设置默认 off）。"""
    client = FakeClient([FakeResp(HASH_2CARDS)])
    monkeypatch.setattr(llm_mod.httpx, "AsyncClient", lambda timeout=None: client)
    out = asyncio.run(llm_mod.vision_recognize_paper(_img(tmp_path), config=CFG))
    assert len(out["questions"]) == 2
    assert len(client.calls) == 1
    assert client.calls[0]["thinking"] == {"type": "disabled"}
    assert "stream" not in client.calls[0]
    assert client.calls[0]["max_tokens"] == 12000


def test_paper_thinking_on_sends_no_thinking_field(tmp_path, monkeypatch):
    """设置改成带思考：整页调用不发 thinking 字段、走模型默认。"""
    client = FakeClient([FakeResp(HASH_2CARDS)])
    monkeypatch.setattr(llm_mod.httpx, "AsyncClient", lambda timeout=None: client)
    cfg = dict(CFG, vision_thinking="on")
    out = asyncio.run(llm_mod.vision_recognize_paper(_img(tmp_path), config=cfg))
    assert len(out["questions"]) == 2
    assert "thinking" not in client.calls[0]


def test_single_question_follows_thinking_setting(tmp_path, monkeypatch):
    """单题识别也走设置：off 关思考、on 不发 thinking 字段。"""
    good = ('{"questions": [{"question_text": "2+3=?", "student_answer": "5", '
            '"correct_answer": "5", "is_wrong": false}]}')
    client = FakeClient([FakeResp(good)])
    monkeypatch.setattr(llm_mod.httpx, "AsyncClient", lambda timeout=None: client)
    asyncio.run(llm_mod.vision_extract(_img(tmp_path), config=CFG))
    assert client.calls[0]["thinking"] == {"type": "disabled"}
    client2 = FakeClient([FakeResp(good)])
    monkeypatch.setattr(llm_mod.httpx, "AsyncClient", lambda timeout=None: client2)
    asyncio.run(llm_mod.vision_extract(_img(tmp_path), config=dict(CFG, vision_thinking="on")))
    assert "thinking" not in client2.calls[0]


def test_glm_stream_sends_no_thinking_field(tmp_path, monkeypatch):
    """GLM 不受思考设置影响：流式也不发 thinking 字段。"""
    client, gen = _run_stream(monkeypatch, tmp_path, HASH_2CARDS, cfg=GLM_CFG)
    events = asyncio.run(_collect(gen))
    assert [e[0] for e in events] == ["card", "card", "done"]
    assert client.calls[0]["stream"] is True
    assert "thinking" not in client.calls[0]


# ---------- 流式回显 ----------

def test_paper_stream_yields_cards_in_order(tmp_path, monkeypatch):
    """流式逐张出卡：2 张卡按顺序出，最后是 done，总数/模型都对。"""
    client, gen = _run_stream(monkeypatch, tmp_path, HASH_2CARDS)
    events = asyncio.run(_collect(gen))
    assert [e[0] for e in events] == ["card", "card", "done"]
    c1, c2 = events[0][1], events[1][1]
    assert "△ABC～△DEF" in c1["question_text"] and c1["is_wrong"] is True
    assert "(√5−1)/2" in c2["question_text"] and c2["is_wrong"] is False
    done = events[2][1]
    assert len(done["questions"]) == 2 and done["vision_model_used"] == "deepseek-flash"
    assert client.calls[0]["stream"] is True
    assert client.calls[0]["thinking"] == {"type": "disabled"}


def test_paper_stream_first_card_before_full_text(tmp_path, monkeypatch):
    """真流式、不是等全量再切：第一张卡出的时候，后面的 SSE 行还没被消费。
    （卡 1 全文 + 卡 2 开头放在前 2 行，逐段驱动生成器，第一张卡只消费了 2 行。）"""
    lines = [
        "data: " + json.dumps({"choices": [{"delta": {"content":
            "#卡号 1\n#题目\n11. 已知△ABC～△DEF\n#孩子的手写答案\n9\n#批复\n做错了\n"}}]},
            ensure_ascii=False),
        "data: " + json.dumps({"choices": [{"delta": {"content": "#卡号 2\n"}}]},
            ensure_ascii=False),
        "data: " + json.dumps({"choices": [{"delta": {"content":
            "#题目\n12. 计算 (√5−1)/2 的值\n#批复\n正确\n"}}]}, ensure_ascii=False),
        "data: [DONE]",
    ]
    client = FakeStreamClient(lines)
    monkeypatch.setattr(llm_mod.httpx, "AsyncClient", lambda timeout=None: client)
    gen = llm_mod.vision_recognize_paper_stream(_img(tmp_path), config=CFG)

    async def _drive():
        first = await gen.__anext__()
        consumed_at_first = client.resp.consumed
        rest = []
        async for ev in gen:
            rest.append(ev)
        return first, consumed_at_first, rest

    first, consumed, rest = asyncio.run(_drive())
    assert first[0] == "card" and "△ABC" in first[1]["question_text"]
    assert consumed == 2, consumed  # 只消费了前 2 行，后面的还没到
    assert [e[0] for e in rest] == ["card", "done"]
    assert "(√5−1)/2" in rest[0][1]["question_text"]


def test_paper_stream_ignores_reasoning_content(tmp_path, monkeypatch):
    """带思考时 reasoning_content 流不进卡片：只认 delta.content。"""
    client, gen = _run_stream(monkeypatch, tmp_path, HASH_2CARDS, reasoning=True)
    events = asyncio.run(_collect(gen))
    assert [e[0] for e in events] == ["card", "card", "done"]
    assert "先想想" not in json.dumps(events, ensure_ascii=False)


def test_paper_stream_correction_card_updates_in_place(tmp_path, monkeypatch):
    """同一卡号的纠正卡：后一张为准，done 里只计一张、不多出一张。"""
    text = ("#卡号 1\n#题目\n11. 已知△ABC～△DEF\n#批复\n正确\n"
            "#卡号 1\n#题目\n11. 已知△ABC～△DEF\n#批复\n做错了\n")
    client, gen = _run_stream(monkeypatch, tmp_path, text)
    events = asyncio.run(_collect(gen))
    kinds = [e[0] for e in events]
    assert kinds[-1] == "done"
    assert len(events[-1][1]["questions"]) == 1
    assert events[-1][1]["questions"][0]["is_wrong"] is True  # 纠正后：做错了


def test_paper_stream_free_text_falls_back_at_end(tmp_path, monkeypatch):
    """非 # 格式流里切不出卡，收尾走全量兜底：自由文本按题号切出，不断流。"""
    free = ("## 一、图片文字与图示信息摘录\n\n"
            "图片中可辨识的完整题目为第 11—15 题。\n\n"
            "- 11. 已知△ABC~△DEF，△ABC 的边长是 9\n"
            "- 12. 计算 (√5−1)/2 的值\n")
    client, gen = _run_stream(monkeypatch, tmp_path, free)
    events = asyncio.run(_collect(gen))
    assert [e[0] for e in events] == ["card", "card", "done"]
    assert events[0][1]["question_text"].startswith("已知△ABC")
    assert events[1][1]["question_text"].startswith("计算 (√5−1)/2")


# ---------- 解析兜底：自由文本 / ## 标记 ----------

MATH_EXCERPT = ("## 一、图片文字与图示信息摘录（已对照复核）\n\n"
                "图片中可辨识的完整题目为第 11—15 题；另有“第 16 题图”标签及配图，"
                "但第 16 题题干未显示，无法完整建卡。\n\n"
                "- 11. 已知△ABC~△DEF，△ABC 的边长是 9\n"
                "- 12. 已知∠A=90°，求斜边长\n"
                "- 13. 计算 √2×√3 的值\n"
                "- 14. 化简 (√5−1)/2\n"
                "- 15. 求 x²+2x+1=0 的解\n")


def test_free_text_fallback_cuts_numbered_items(tmp_path, monkeypatch):
    """2026-12-05 数学 11–15 题实报：AI 先写摘录再列题号，JSON 也坏了，
    按题号切出 5 张卡（11–15），第 16 题没题干不建卡，符号原样保留。"""
    items = llm_mod._parse_free_text_paper(MATH_EXCERPT)
    assert [i["card_no"] for i in items] == ["11", "12", "13", "14", "15"]
    assert "△ABC~△DEF" in items[0]["question_text"]
    assert "∠A=90°" in items[1]["question_text"]
    assert "√2×√3" in items[2]["question_text"]
    assert "(√5−1)/2" in items[3]["question_text"]
    assert "x²+2x+1=0" in items[4]["question_text"]
    assert all(i["is_wrong"] is None and i["student_answer"] == "" for i in items)


def test_free_text_ignores_decimals_and_ranges():
    """题号切分不误切：小数 12.5、范围“第 11—15 题”、小题序号 (1) 都不是新题。"""
    raw = ("- 11. 已知△ABC~△DEF\n"
           "12.5 是黄金分割数的近似值\n"
           "(1) 靠什么振动\n"
           "第 11—15 题都在本页\n"
           "- 12. 下一题\n")
    items = llm_mod._parse_free_text_paper(raw)
    assert [i["card_no"] for i in items] == ["11", "12"]
    assert "12.5 是黄金分割数" in items[0]["question_text"]
    assert "(1) 靠什么振动" in items[0]["question_text"]


def test_paper_recognize_once_json_failure_falls_back_to_free_text(monkeypatch, tmp_path):
    """整页识别不再 JSON 失败就判整页失败：# 切不出、JSON 坏了，走自由文本
    兜底出卡；实在切不出才抛。"""
    async def fake_fallback(messages, config, total_timeout, **kw):
        return MATH_EXCERPT, "deepseek-flash"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    out = asyncio.run(llm_mod.vision_recognize_paper(
        _img(tmp_path), subject="数学", grade="初三",
        config={"provider": "deepseek", "base_url": "x", "api_key": "k",
                "vision_model": "deepseek-flash"}))
    assert len(out["questions"]) == 5
    assert out["questions"][0]["question_text"].startswith("已知△ABC")
    assert any("未按 #卡号 格式" in w for w in out["recognition_warnings"])


def test_paper_recognize_once_all_unparseable_still_fails(monkeypatch, tmp_path):
    """实在解析不出才报失败：既没 #、也没 JSON、也没题号。"""
    async def fake_fallback(messages, config, total_timeout, **kw):
        return "今天天气不错，适合出去玩。", "deepseek-flash"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    with pytest.raises(llm_mod.LLMError):
        asyncio.run(llm_mod.vision_recognize_paper(
            _img(tmp_path), config={"provider": "deepseek", "base_url": "x",
                                    "api_key": "k", "vision_model": "deepseek-flash"}))


def test_paper_empty_raw_fails_as_empty_not_json(monkeypatch, tmp_path):
    """2026-12-06 16:45 Tristan 报：整页识别红字“LLM 返回不是 JSON
    （前 100 字：''）”。模型根本没回内容（空串）时，错不在 JSON——
    JSON 只是 # 之后的兜底；报错必须说“没有返回任何内容”，不许再提 JSON。"""
    async def fake_fallback(messages, config, total_timeout, **kw):
        return "", "deepseek-flash"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    with pytest.raises(llm_mod.LLMError) as ei:
        asyncio.run(llm_mod.vision_recognize_paper(
            _img(tmp_path), config={"provider": "deepseek", "base_url": "x",
                                    "api_key": "k", "vision_model": "deepseek-flash"}))
    assert "没有返回任何内容" in str(ei.value)
    assert "不是 JSON" not in str(ei.value)


def test_paper_unparseable_raw_fails_without_blaming_json(monkeypatch, tmp_path):
    """有输出但 #/JSON/题号都切不出题：报错说“没有识别出题目”，
    不许再把 JSON 当整页成败判据（“不是 JSON”不许出现）。"""
    async def fake_fallback(messages, config, total_timeout, **kw):
        return "今天天气不错，适合出去玩。", "deepseek-flash"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    with pytest.raises(llm_mod.LLMError) as ei:
        asyncio.run(llm_mod.vision_recognize_paper(
            _img(tmp_path), config={"provider": "deepseek", "base_url": "x",
                                    "api_key": "k", "vision_model": "deepseek-flash"}))
    assert "没有识别出题目" in str(ei.value)
    assert "不是 JSON" not in str(ei.value)


def test_vision_fallback_blank_content_tries_next_model(monkeypatch):
    """模型回空串不当成功：换下一个模型再试（流式版空流换模型同款处理）；
    都空才报“没有返回内容”，不报超时、不限流、不报 JSON。"""
    calls = []

    async def fake_call(model, *a, **kw):
        calls.append(model)
        if model == GLM_CFG["vision_model"]:
            return ""
        return HASH_2CARDS

    monkeypatch.setattr(llm_mod, "_call", fake_call)
    content, used = asyncio.run(llm_mod._vision_with_fallback(
        [], GLM_CFG, total_timeout=30, max_models=2))
    assert content == HASH_2CARDS
    assert used != GLM_CFG["vision_model"]
    assert calls[0] == GLM_CFG["vision_model"]

    async def fake_call_all_blank(model, *a, **kw):
        return ""

    monkeypatch.setattr(llm_mod, "_call", fake_call_all_blank)
    with pytest.raises(llm_mod.LLMError) as ei:
        asyncio.run(llm_mod._vision_with_fallback(
            [], GLM_CFG, total_timeout=30, max_models=2))
    assert "没有返回内容" in str(ei.value)
    assert "不是 JSON" not in str(ei.value)


# ---------- 流式不丢 #题目解析 / #题目知识点（2026-12-06 根因） ----------
# 生产整页走流式（Worker → vision_recognize_paper_stream），提示词测试走
# 非流式（vision_recognize_paper）：同一份 AI 原文，非流式 6 张卡解析全对，
# 流式按小块收时却丢解析——SSE 块边界正好落在 "#题目解析" / "#题目知识点"
# 里的 "#题目" 后面时，这行被误认成新卡开头，上一张卡提前 yield，解析字段
# 永远丢了（收尾全量解析按 yielded_raw 跳过已 yield 的卡，也补不回来）。

HASH_EXPL_2CARDS = """#卡号 1
#题目
用滑轮组提升 50N 的物体，拉力是多少？
#配图
无
#孩子的手写答案
25N
#这道题的正确答案
25N
#批复
正确
#错因

#题目解析
滑轮组省一半力，注意绳子段数是 2 段。
#题目知识点
滑轮组、省力杠杆

---
#卡号 2
#题目
定滑轮可以省力吗？
#配图
无
#孩子的手写答案
可以
#这道题的正确答案
不可以
#批复
做错了
#错因
定滑轮只改变方向，不省力。
#题目解析
定滑轮的实质是等臂杠杆，只改变力的方向。
#题目知识点
定滑轮
"""


def test_paper_stream_keeps_explanation_with_tiny_chunks(tmp_path, monkeypatch):
    """1 字一块收流：两张卡的 #题目解析 / #题目知识点 都不能丢，
    yield 出的卡和 done 里的一致（修前：6 张全丢，见探针）。"""
    client, gen = _run_stream(monkeypatch, tmp_path, HASH_EXPL_2CARDS, chunk_size=1)
    events = asyncio.run(_collect(gen))
    assert [e[0] for e in events] == ["card", "card", "done"]
    c1, c2 = events[0][1], events[1][1]
    assert c1["explanation"] == "滑轮组省一半力，注意绳子段数是 2 段。"
    assert c1["topic_knowledge_points"] == ["滑轮组", "省力杠杆"]
    assert c2["explanation"] == "定滑轮的实质是等臂杠杆，只改变力的方向。"
    assert c2["topic_knowledge_points"] == ["定滑轮"]
    done = events[2][1]
    assert [q["explanation"] for q in done["questions"]] == [
        "滑轮组省一半力，注意绳子段数是 2 段。",
        "定滑轮的实质是等臂杠杆，只改变力的方向。"]


def test_paper_stream_split_right_after_hash_timu(tmp_path, monkeypatch):
    """块边界精确落在第一张卡 "#题目解析" 里的 "#题目" 后面时，
    这行不能被当成新卡开头，解析不能丢（修前：卡 1 解析、知识点全丢）。"""
    cut = HASH_EXPL_2CARDS.index("#题目解析") + len("#题目")
    segments = [HASH_EXPL_2CARDS[:cut], HASH_EXPL_2CARDS[cut:]]
    lines = ["data: " + json.dumps(
        {"choices": [{"delta": {"content": seg}}]}, ensure_ascii=False)
        for seg in segments]
    lines.append("data: [DONE]")
    client = FakeStreamClient(lines)
    monkeypatch.setattr(llm_mod.httpx, "AsyncClient", lambda timeout=None: client)
    events = asyncio.run(_collect(
        llm_mod.vision_recognize_paper_stream(_img(tmp_path), config=CFG)))
    assert [e[0] for e in events] == ["card", "card", "done"]
    assert events[0][1]["explanation"] == "滑轮组省一半力，注意绳子段数是 2 段。"
    assert events[0][1]["topic_knowledge_points"] == ["滑轮组", "省力杠杆"]


def test_paper_stream_matches_nonstream_on_explanations(tmp_path, monkeypatch):
    """同一份原文，流式和非流式解析出的题目解析 / 题目知识点必须一致
    （提示词测试走非流式能看到解析，生产走流式看不到，就是这条分叉）。"""
    client = FakeClient([FakeResp(HASH_EXPL_2CARDS)])
    monkeypatch.setattr(llm_mod.httpx, "AsyncClient", lambda timeout=None: client)
    out = asyncio.run(llm_mod.vision_recognize_paper(_img(tmp_path), config=CFG))
    nonstream = [(q["explanation"], q["topic_knowledge_points"])
                 for q in out["questions"]]
    client2, gen = _run_stream(monkeypatch, tmp_path, HASH_EXPL_2CARDS, chunk_size=7)
    events = asyncio.run(_collect(gen))
    streamed = [(q["explanation"], q["topic_knowledge_points"])
                for q in events[-1][1]["questions"]]
    assert streamed == nonstream
    assert all(e for e, _ in streamed)


def test_hash_parser_accepts_double_hash_markers():
    """容忍 markdown 二级标题写法："## 卡号：1" / "## 题目" 也认作字段标记；
    "## 一、…"这种章节标题仍跳过。"""
    raw = ("## 卡号：1\n## 题目\n11. 已知△ABC～△DEF\n"
           "## 孩子的手写答案\n9\n## 批复\n做错了\n")
    items = llm_mod._parse_hash_paper(raw)
    assert len(items) == 1
    assert items[0]["card_no"] == "1"
    assert "△ABC～△DEF" in items[0]["question_text"]
    assert items[0]["student_answer"] == "9"
    assert items[0]["is_wrong"] is True
    assert llm_mod._parse_hash_paper("## 一、图片文字与图示信息摘录\n\n没有卡片\n") == []


# ---------- 设置接口 ----------

def test_settings_api_thinking_option():
    """PUT /api/settings 接受 vision_thinking on/off，非法值 400；改完 GET 可见。"""
    import app as appmod
    from fastapi.testclient import TestClient
    from auth_helper import ensure_login
    client = TestClient(appmod.app)
    client.__enter__()
    ensure_login(client)
    try:
        r = client.put("/api/settings", json={"vision_thinking": "maybe"})
        assert r.status_code == 400, r.text
        r = client.put("/api/settings", json={"vision_thinking": "on"})
        assert r.status_code == 200, r.text
        assert r.json()["vision_thinking"] == "on"
        r = client.get("/api/settings")
        assert r.json()["vision_thinking"] == "on"
    finally:
        client.put("/api/settings", json={"vision_thinking": "off"})
        r = client.get("/api/settings")
        assert r.json()["vision_thinking"] == "off"
