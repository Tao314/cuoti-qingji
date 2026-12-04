"""视觉识别提速测试：慢在模型逐 token 生成长 JSON，不在图片上传
（Tristan 实测一张图只有 302K；2026-12-04 去压缩后图片原样传，
不再压尺寸）。
改动（ChatGPT 评审后，2026-12-02；2026-12-03 ChatGPT 方案：第一阶段一次调用
做完识别题目 + 孩子答案 + 简洁正确答案 + 定位区域，第二阶段只做错因 +
知识点 + 步骤）：
第一阶段做试卷录入员，提示词录题目/孩子答案/简洁答案/区域，不输出
知识点、步骤；认图上所有题目（全对/做错/没做都认）；DeepSeek deepseek-flash 默认开
思考模式是慢的主因，视觉调用关思考（extra_body thinking disabled，GLM 不动）；
视觉输出上限 max_tokens 先测 3000、上传总预算 55 秒；错因/知识点/步骤第二阶段文本模型异步补。
_llm 层全部 mock httpx，不联网、不用真 Key。"""
import asyncio
import io
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

import llm as llm_mod  # noqa: E402

CFG = {"provider": "deepseek", "base_url": "https://api.deepseek.com/v1",
       "api_key": "test-key", "vision_model": "deepseek-flash",
       "vision_fallback_model": "", "text_model": "deepseek-chat"}

GOOD_JSON = ('{"questions": [{"subject": "语文", "question_text": "选出读音正确的一项", '
             '"student_answer": "D", "correct_answer": "B", '
             '"knowledge_points": ["拼音"]}], '
             '"recognition_warnings": []}')


class FakeResp:
    def __init__(self, content):
        self.status_code = 200
        self.headers = {}
        self._content = content
        self.text = ""

    def json(self):
        return {"choices": [{"message": {"content": self._content}}]}


class FakeClient:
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


def _img(tmp_path):
    from PIL import Image
    img = tmp_path / "t.jpg"
    b = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(b, "JPEG")
    img.write_bytes(b.getvalue())
    return str(img)


def test_upload_vision_timeout_is_55():
    """上传总预算 55 秒（proxy_read_timeout 务必 90 秒；60 秒默认值只剩 5 秒余量）。"""
    assert llm_mod.UPLOAD_VISION_TIMEOUT == 55.0


def test_vision_max_tokens_cap():
    """视觉输出上限先测 3000 token：第一阶段只提 3 个字段、不生成步骤，输出量
    已大幅缩水；3000 够 10 道题用，再低会截断 JSON。"""
    assert llm_mod.VISION_MAX_TOKENS == 3000


def test_vision_prompt_is_short_and_limits_output():
    """第一阶段提示词只录题目 + 孩子答案两样，每道题 3 个字段
    （question_text、student_answer、is_wrong），不输出正确答案、知识点、
    解题步骤、不分析错因，模型只当试卷录入员、不当老师。认图上所有题目，
    全对/做错/没做都认。删掉的字段提示词里一个字不提，后端补空、
    第二阶段分析再补。"""
    p = llm_mod.VISION_SYSTEM_PROMPT
    # 提示词两段式（任务说明 + 固定输出格式）：任务在前、格式在后；
    # 2026-12-03 加两轨要求（原图按题切分、一题一张保留、判对错、
    # 干净文本只认印的字、选项和配图要录），再加 bbox 区域状态和答案状态说明，
    # 400 字放不下，改到 800 字以内防膨胀。
    expected = (
        "把图片里的每一道题识别出来，只录题目、孩子答案和简洁正确答案。\n"
        "题干只认印的字（含印的拼音），手写不进题干；孩子答案原样录（含手写拼音），认不准写空。\n"
        "每道题给 bbox（原图按题切分、一题一张）：区域 [x1,y1,x2,y2]，0-1000 左上原点，必须完整覆盖题干、选项、图表、孩子手写答案和演算，不得含其他题；框不准标 uncertain，框不出来标 failed。\n"
        "正确答案只给简洁答案、不写步骤；不确定就留空、不编造，用 answer_status 标 confident / uncertain / not_applicable。\n"
        "干净文本只认印的字：手写答案、批注、涂改不进题干和选项；有配图（图/表/公式图）时给 figure_bbox，和手写分开。\n"
        "判对错只是初判，请判断孩子答案是否正确；没判断出来就写 null，家长审核才是最终确认。\n"
        "以下输出格式为固定约束，优先级高于上面的任务说明。\n"
        "只输出合法 JSON，不输出其他内容：{\"questions\": [...]}。\n"
        "每道题字段：question_text、student_answer、correct_answer、is_wrong、answer_status、bbox、bbox_status。\n"
        "answer_status：confident / uncertain / not_applicable；bbox：[x1,y1,x2,y2]，0-1000 整数，failed 时 null；bbox_status：ok / uncertain / failed。\n"
        "可选（原有干净文本字段，保留）：options（印刷选项，每个元素必须带编号，如 \"A. xxx\"，无就 []，手写不进）、figure_bbox（配图区域 [x,y,w,h]，无 null）。"
    )
    assert p == expected, p
    assert "question_text" in p and "student_answer" in p and "is_wrong" in p
    assert "认不准写空" in p
    for dropped in ("knowledge_points", "question_type",
                    "observed_error", "error_reason", "confidence",
                    "needs_review", "solution_steps"):
        assert dropped not in p, dropped
    assert "最多 3 步" not in p  # 步骤不在第一阶段生成


def test_vision_call_sends_max_tokens_and_disables_thinking(tmp_path, monkeypatch):
    """视觉调用真的把 max_tokens=3000 发给模型（upload_mode 与默认路径都发），
    且 DeepSeek 单模型链不串行兜底：只发 1 次就成功；P0：DeepSeek 关思考模式
    （extra_body thinking disabled），思考默认 high 是慢的主因。"""
    client = FakeClient([FakeResp(GOOD_JSON)])
    monkeypatch.setattr(llm_mod.httpx, "AsyncClient",
                        lambda timeout=None: client)
    out = asyncio.run(llm_mod.vision_extract(_img(tmp_path), subject_hint="语文",
                                             config=CFG, upload_mode=True))
    assert out["correct_answer"] == "B"  # 简洁正确答案第一阶段保留
    assert len(client.calls) == 1  # deepseek-flash 单模型，无兜底串行等待
    assert client.calls[0]["max_tokens"] == 3000
    assert client.calls[0]["model"] == "deepseek-flash"
    assert client.calls[0]["thinking"] == {"type": "disabled"}
    # 第一阶段不生成步骤：步骤空着，第二阶段再补
    assert out["questions"][0]["solution_steps"] == []


def test_glm_vision_call_does_not_disable_thinking(tmp_path, monkeypatch):
    """关思考只对 DeepSeek：GLM 视觉调用不发 thinking 字段，不受影响。"""
    glm_cfg = {"provider": "glm", "base_url": "https://open.bigmodel.cn/api/paas/v4",
               "api_key": "test-key", "vision_model": "glm-5.3-flash",
               "vision_fallback_model": "", "text_model": "glm-4.7-flash"}
    client = FakeClient([FakeResp(GOOD_JSON)])
    monkeypatch.setattr(llm_mod.httpx, "AsyncClient",
                        lambda timeout=None: client)
    asyncio.run(llm_mod.vision_extract(_img(tmp_path), subject_hint="语文",
                                       config=glm_cfg, upload_mode=True))
    assert len(client.calls) == 1
    assert "thinking" not in client.calls[0]
    assert client.calls[0]["model"] == "glm-5.3-flash"


def test_store_original_image_keeps_original_size():
    """去压缩（2026-12-04）：302K 的图上传不是瓶颈，原图原样存，
    3000x2000 保持 3000x2000、字节一致，不再压到 1600px、JPEG 80。"""
    import app as appmod
    from PIL import Image
    import pathlib
    src = pathlib.Path("/tmp/wq_speed_src.jpg")
    dst = pathlib.Path("/tmp/wq_speed_dst.jpg")
    Image.new("RGB", (3000, 2000), "white").save(src, "JPEG", quality=95)
    appmod._store_original_image(src, dst)
    assert dst.read_bytes() == src.read_bytes()
    out = Image.open(dst)
    assert out.size == (3000, 2000)
