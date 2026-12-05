"""程序不参与对错判断（2026-12-04 Tristan 定）：
- is_wrong 只认 AI 返回的；AI 没给就是 None（待判断），不算对也不算错；
- 后端不再按字符串相等/不等重算 is_wrong、correctness：单题识别、确认、
  分析回填、测试预览、文本录入默认勾选都不重算；
- 提示词不给 AI 预设判题标准：不写“意思对就是答对、表述不同不算错、
  意思错/步骤错/结论错才是做错、选择题按字母判”这类句子，只保留
  “请判断孩子答案是否正确”这一要求，没判断出来就写 null。
_llm 层全部 mock，不联网、不用真 Key。
"""
import io
import os
import sys
from pathlib import Path

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
import llm as llm_mod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)
ROOT = os.path.dirname(os.path.dirname(__file__))


def _clean(profile):
    with appmod.conn() as c:
        qids = [r[0] for r in c.execute("SELECT id FROM questions WHERE profile_id=?", (profile,))]
        for qid in qids:
            for tbl in ("question_knowledge_points", "ai_tasks", "review_hints", "reviews",
                        "ai_qa", "admin_reviews", "attachments"):
                c.execute(f"DELETE FROM {tbl} WHERE question_id=?", (qid,))
            c.execute("DELETE FROM question_relations WHERE question_id=? OR related_question_id=?", (qid, qid))
        c.execute("DELETE FROM questions WHERE variant_of IN (SELECT id FROM questions WHERE profile_id=?)", (profile,))
        c.execute("DELETE FROM questions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM review_sessions WHERE profile_id=?", (profile,))


def _img_bytes():
    b = io.BytesIO()
    Image.frombytes("RGB", (1000, 1000), os.urandom(1000 * 1000 * 3)).save(b, "JPEG")
    return b.getvalue()


async def _slice_fail(*a, **k):
    raise llm_mod.LLMError("切题失败：模型没返回可用内容")


def _upload_empty_card(monkeypatch):
    async def fail(*a, **k):
        raise llm_mod.LLMError("单题识别失败：模型没返回可用内容")

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", fail)
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_fail)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "语文"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    assert r.status_code == 200, r.text
    return r.json()["questions"][0]


def _recognize_fake(**fields):
    out = {"question_text": "解方程 2x+3=11，求 x。",
           "student_answer": "x=4", "correct_answer": "x=4", "is_wrong": False,
           "options": [], "error_type": "待判断", "error_type_secondary": "",
           "error_reason": "", "knowledge_points": [],
           "solution_steps": [], "answer_status": "confident",
           "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}
    out.update(fields)

    async def fake(path, *a, **k):
        return dict(out)
    return fake


# 上一批加的判题标准句，全部不许再出现在提示词里。
BANNED_CRITERIA = ("按语义判", "按语义判断", "意思对就是答对", "表述不同不算错",
                   "意思错", "步骤错", "结论错", "选择题按字母判", "一致是答对",
                   "不一致是答错")


def test_prompts_have_no_judgment_criteria():
    """vision/recognize 两处提示词只让 AI 判对错，不写什么算对、什么算错；
    analyze 不再提判题。paper 用 Tristan 2026-12-05 00:41 新版原文：
    “判断孩子的作业是否正确”+ 批复三档（正确/做错了/没做），不走
    build_system_prompt——直接查 PAPER_TASK_PROMPT。"""
    blob = Path(os.path.dirname(os.path.dirname(__file__)), "llm.py").read_text()
    for banned in BANNED_CRITERIA:
        assert banned not in blob, banned
    for key in ("vision", "recognize"):
        prompt = llm_mod.build_system_prompt(key)
        assert "请判断孩子答案是否正确" in prompt, key
        assert "写 null" in prompt, key
        for banned in BANNED_CRITERIA:
            assert banned not in prompt, (key, banned)
    prompt = llm_mod.PAPER_TASK_PROMPT
    assert "判断孩子的作业是否正确" in prompt
    assert "没做" in prompt
    for banned in BANNED_CRITERIA:
        assert banned not in prompt, ("paper", banned)
    assert "判题" not in llm_mod.build_system_prompt("analyze")


def test_reworded_correct_answer_is_not_wrong(monkeypatch):
    """解答题核心场景：孩子答案“解得 x 等于 4”和正确答案“x=4”字符串
    不一样，但意思对，AI 判 is_wrong=false——后端不许按字符串重算
    成做错，correctness 也要是 correct。"""
    _clean(1)
    q = _upload_empty_card(monkeypatch)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card",
                        _recognize_fake(student_answer="解得 x 等于 4",
                                        correct_answer="x=4", is_wrong=False))
    r = client.post(f"/api/questions/{q['id']}/recognize?profile=1")
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["is_wrong"] is False
    assert got["correctness"] == "correct"


def test_ai_wrong_judgment_wins_over_identical_text(monkeypatch):
    """反向：孩子答案和正确答案字符串完全一样，但 AI 判做错
    （比如步骤错、只抄了结论）——以 AI 的判为准，不许字符串重算
    成答对。"""
    _clean(1)
    q = _upload_empty_card(monkeypatch)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card",
                        _recognize_fake(student_answer="x=4", correct_answer="x=4",
                                        is_wrong=True, error_type="方法不会",
                                        error_reason="只抄了结论，步骤错"))
    r = client.post(f"/api/questions/{q['id']}/recognize?profile=1")
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["is_wrong"] is True
    assert got["correctness"] == "wrong"


def test_missing_is_wrong_is_unknown(monkeypatch):
    """AI 没给 is_wrong 就是待判断：_correctness_of 无 is_wrong 时回
    unknown（不按字符串比对猜对错）；没写答案仍是没做。"""
    assert appmod._correctness_of("x=5", None) == "unknown"
    assert appmod._correctness_of("x=4", None) == "unknown"
    assert appmod._correctness_of("", None) == "not_done"
    assert appmod._correctness_of("x=5", True) == "wrong"
    assert appmod._correctness_of("x=4", False) == "correct"
    _clean(1)
    q = _upload_empty_card(monkeypatch)
    fake = _recognize_fake(student_answer="x=5", correct_answer="x=4")

    async def no_wrong(path, *a, **k):
        out = await fake(path, *a, **k)
        out.pop("is_wrong", None)
        return out

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", no_wrong)
    r = client.post(f"/api/questions/{q['id']}/recognize?profile=1")
    assert r.status_code == 200, r.text
    assert r.json()["is_wrong"] is None
    assert r.json()["correctness"] == "unknown"


def test_confirm_keeps_ai_judgment_when_answer_reworded(monkeypatch):
    """确认时家长只改了正确答案的表述（“x=4”改成“x 等于 4”），没显式
    改判题——库里的 AI 判保留，不按字符串重算。"""
    _clean(1)
    q = _upload_empty_card(monkeypatch)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card",
                        _recognize_fake(student_answer="解得 x 等于 4",
                                        correct_answer="x=4", is_wrong=False))
    r = client.post(f"/api/questions/{q['id']}/recognize?profile=1")
    assert r.json()["is_wrong"] is False
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=1", json={
        "question_text": "解方程 2x+3=11，求 x。",
        "student_answer": "解得 x 等于 4", "correct_answer": "x 等于 4"})
    assert r.status_code == 200, r.text
    assert r.json()["is_wrong"] is False


def test_analysis_backfill_never_changes_is_wrong(monkeypatch):
    """分析回填只补错因/知识点/步骤，不动 is_wrong：确认时 AI 判做错，
    分析跑完判还是做错。"""
    _clean(1)
    q = _upload_empty_card(monkeypatch)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card",
                        _recognize_fake(student_answer="x=5", correct_answer="x=4",
                                        is_wrong=True, error_type="计算操作错误",
                                        error_reason="算错了"))
    r = client.post(f"/api/questions/{q['id']}/recognize?profile=1")
    assert r.json()["is_wrong"] is True
    with appmod.conn() as c:
        assert appmod._apply_analysis_result(
            c, q["id"], {"error_reason": "算错了", "knowledge_points": [],
                         "solution_steps": ["先移项"]}) is True
        row = c.execute("SELECT is_wrong FROM questions WHERE id=?", (q["id"],)).fetchone()
    assert row["is_wrong"] == 1


def test_test_recog_preview_trusts_model(monkeypatch):
    """测试端口预览也只认模型 is_wrong：答案不同但模型判对，
    预览显示做对；模型没给就待判断（None），不按字符串猜。"""
    item = {"student_answer": "解得 x 等于 4", "correct_answer": "x=4",
            "is_wrong": False}
    assert appmod._test_recog_is_wrong(item) is False
    assert appmod._test_recog_is_wrong({"student_answer": "x=5", "correct_answer": "x=4"}) is None
    assert appmod._test_recog_preview(
        {"student_answer": "x=5", "correct_answer": "x=4"})["is_wrong"] is None
    # 只认 AI 的判：模型说做错，程序不拿“没写答案”改判。
    assert appmod._test_recog_is_wrong({"student_answer": "", "correct_answer": "x=4",
                                        "is_wrong": True}) is True


def test_text_entry_default_checked_only_by_ai_or_error_signals():
    """文本录入默认勾选只认三样：AI 判错、错因非空、教学反馈含×。
    AI 没判、无错因、无× → 待判断（None），默认不勾选，等家长逐张核对；
    AI 明确判对 → 不勾选。"""
    e = {"error_reason": "", "teaching_feedback": "√",
         "student_answer": "解得 x 等于 4", "correct_answer": "x=4"}
    assert appmod._text_entry_is_wrong(e) is None
    e2 = dict(e, error_reason="步骤错了")
    assert appmod._text_entry_is_wrong(e2) is True
    e3 = dict(e, teaching_feedback="×")
    assert appmod._text_entry_is_wrong(e3) is True
    e4 = dict(e, is_wrong=True)
    assert appmod._text_entry_is_wrong(e4) is True
    e5 = dict(e, is_wrong=False)
    assert appmod._text_entry_is_wrong(e5) is False
