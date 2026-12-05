"""解析原样透传 + 整页 analysis_status 写回验收（2026-12-05：sj2 实测）：
- AI 解读成什么样子就是什么样子，不合卡：科学后半卷子 ⑩ 被 AI 拆成
  两张卡（“10 (1)(2)(3)”一张、“10 (4)”一张），解析原样建 5 张卡，
  不并回去。
- ⑩(4)②：孩子 ①A②B，系统给的正确答案 ①A②A——解析只原样透传 AI
  的答案，不重算、不换位：测解析输入“②A”就出“②A”，输入“①；③”
  就出“①；③”，证明错在 AI 不在解析（sj2 上最终以 ai_raw_json 为准）。
- 文案：整页识别写回后 analysis_status 应为 success（视觉一次已给齐
  错因/知识点/解析，不建 analysis 任务）；确认已分析完的卡不再新建
  analysis 任务。
不调 API，解析只测函数；analysis_status 走 TestClient + mock 视觉。
"""
import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

import app as appmod  # noqa: E402
import llm as llm_mod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
client.__enter__()
ensure_login(client)


def _parse_cards(raw):
    items = [x for x in (llm_mod._normalize_recognize_item(d)
                         for d in llm_mod._parse_hash_paper(raw)) if x]
    return items


_SJ2_RAW = """
#卡号 1
#题目 7 [新情境] 空竹是国家级非物质文化遗产。
#孩子的手写答案 B
#这道题的正确答案 B
#批复 正确
#题目解析 气腔越小，振动越快，音调越高。
#题目知识点 声音的高低
#错因
#知识点

#卡号 2
#题目 8 [判断] 若小北想让弦乐器发出至少4种音调，则至少要用4根不同的琴弦。
#孩子的手写答案 √
#这道题的正确答案 ×
#批复 做错了
#题目解析 一根弦按不同位置也能发出多种音调。
#题目知识点 声音的高低与物体长短的关系
#错因 孩子没有理解改变音调的方法。
#知识点 声音的高低与物体长短、粗细、松紧的关系

#卡号 3
#题目 9 [探究加速线] 箜篌是我国历史悠久的乐器。
#孩子的手写答案 (1) 弦，从高到低 (2) A (3) B (4) B
#这道题的正确答案 (1) 弦，从高到低 (2) A (3) B (4) A
#批复 做错了
#题目解析 (4) 停止拨动后琴弦还在振动。
#题目知识点 声音的产生
#错因 (4) 选 B 错了，琴弦还在振动才是原因。
#知识点 声音的产生（物体振动）

#卡号 4
#题目 10 [情境创设] 小北用相同的试管和水制作一种乐器。
#孩子的手写答案 (1) A (2) 水 (3) ③，③
#这道题的正确答案 (1) A (2) 空气柱 (3) ①，③
#批复 做错了
#题目解析 (2) 吹试管是空气柱振动；(3) 吹最低是①，敲最低是③。
#题目知识点 声音的产生
#错因 (2) 写水错了；(3) 第一空错了。
#知识点 声音的产生

#卡号 5
#题目 10 (4) 接着，小北又拿出了尤克里里，他观察到尤克里里有四根粗细不同的琴弦。
#孩子的手写答案 ① A ② B
#这道题的正确答案 ① A ② A
#批复 做错了
#题目解析 想要探究粗细关系，手指应按压位置①⑤。
#题目知识点 声音的高低与琴弦粗细的关系
#错因 ②选 B 错了。
#知识点 声音的高低与琴弦粗细的关系
"""


def test_paper_keeps_ai_cards_as_is():
    """sj2 原样复现：AI 回 5 张就建 5 张，⑩ 的 (4) 单独成卡，不并回
    (1)(2)(3) 那张。"""
    items = _parse_cards(_SJ2_RAW)
    assert len(items) == 5, [q["question_text"][:20] for q in items]
    q10 = [q for q in items if q["question_text"].startswith("10 ")]
    assert len(q10) == 2
    q10_4 = [q for q in q10 if "(4)" in q["question_text"]][0]
    assert "尤克里里" in q10_4["question_text"]
    assert "① A ② B" in q10_4["student_answer"]
    assert q10_4["is_wrong"] is True


def test_parse_keeps_ai_correct_answer_verbatim():
    """解析不重算、不换位：AI 给 ②A 就存 ②A（错在 AI 不在解析）；
    (3) 给 ①；③ 就存 ①；③，给 ③；① 就存 ③；①。"""
    items = _parse_cards(_SJ2_RAW)
    q10_4 = [q for q in items if "尤克里里" in q["question_text"]][0]
    assert "② A" in q10_4["correct_answer"]  # AI 原文就是 ②A，原样透传
    raw_swapped = _SJ2_RAW.replace("(3) ①，③", "(3) ③，①")
    items2 = _parse_cards(raw_swapped)
    q10_main = [q for q in items2 if q["question_text"].startswith("10 [情境创设]")][0]
    assert "③，①" in q10_main["correct_answer"]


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
        c.execute("DELETE FROM paper_jobs WHERE profile_id=?", (profile,))


def _img_bytes():
    b = io.BytesIO()
    Image.frombytes("RGB", (100, 100), os.urandom(100 * 100 * 3)).save(b, "JPEG")
    return b.getvalue()


def _paper_two(monkeypatch):
    async def _f(*a, **k):
        return {"questions": [
            {"question_text": "第一题：2+3=?", "student_answer": "5", "correct_answer": "5",
             "is_wrong": False, "options": [], "error_type": "待判断",
             "error_type_secondary": "", "error_reason": "", "knowledge_points": [],
             "solution_steps": [], "answer_status": "confident",
             "explanation": "加法", "topic_knowledge_points": ["加法"]},
            {"question_text": "第二题：3+4=?", "student_answer": "6", "correct_answer": "7",
             "is_wrong": True, "options": [], "error_type": "计算操作错误",
             "error_type_secondary": "", "error_reason": "加错了",
             "knowledge_points": ["加法"], "solution_steps": [],
             "answer_status": "confident",
             "explanation": "加法", "topic_knowledge_points": ["加法"]},
        ], "recognition_warnings": [], "ai_raw_json": "{}",
            "vision_model_used": "x"}
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper", _f)


def test_paper_entry_marks_analysis_success_no_task(monkeypatch):
    """整页识别写回后 analysis_status='success'，且不建 analysis 任务——
    卡上不再显示“AI 分析中：稍后自动补上”。"""
    _paper_two(monkeypatch)
    _clean(1)
    r = client.post("/api/questions/paper-entry",
                    data={"profile": 1, "subject": "数学"},
                    files={"file": ("paper.jpg", _img_bytes(), "image/jpeg")})
    assert r.status_code == 200, r.text
    assert r.json()["recognized_count"] == 2
    qids = [q["id"] for q in r.json()["questions"]]
    with appmod.conn() as c:
        rows = c.execute("SELECT analysis_status FROM questions WHERE id IN (?,?)",
                         (qids[0], qids[1])).fetchall()
        assert [row[0] for row in rows] == ["success", "success"]
        n = c.execute("SELECT COUNT(*) FROM ai_tasks WHERE task_type='analysis' "
                      "AND question_id IN (?,?)", (qids[0], qids[1])).fetchone()[0]
        assert n == 0


def test_confirm_vision_card_creates_no_analysis_task(monkeypatch):
    """视觉已分析完的卡，确认时不再新建 analysis 任务。"""
    _paper_two(monkeypatch)
    _clean(1)
    r = client.post("/api/questions/paper-entry",
                    data={"profile": 1, "subject": "数学"},
                    files={"file": ("paper.jpg", _img_bytes(), "image/jpeg")})
    qid = r.json()["questions"][0]["id"]
    r2 = client.post(f"/api/questions/{qid}/confirm?profile=1", json={
        "question_text": "第一题：2+3=?", "student_answer": "5", "correct_answer": "5"})
    assert r2.status_code == 200, r2.text
    assert r2.json()["analysis_task"] is None
    with appmod.conn() as c:
        n = c.execute("SELECT COUNT(*) FROM ai_tasks WHERE question_id=?", (qid,)).fetchone()[0]
        assert n == 0
        st = c.execute("SELECT analysis_status FROM questions WHERE id=?", (qid,)).fetchone()[0]
        assert st == "success"
