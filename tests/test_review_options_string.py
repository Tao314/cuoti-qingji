"""重练 options 字符串回归：2026-12-04 Tristan 报，错题重练点开始后
q.options.map is not a function。

根因：_review_candidates 返回原始 sqlite 行，options 列是 JSON 文本
（如 '["A. 1","B. 2"]'），_public_review_question 原样透传字符串，
前端 cleanHtml 里 (q.options||[]).length 为真、.map 不存在就崩。
/api/today 走 row2dict（解析过）所以没崩，只有 /api/review/next 崩。
"""
import json
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)


def _clean(profile=1):
    """清掉本孩子的题目及子表（先子表后本题，否则外键拦删题；同
    test_review_sessions._clean 的顺序）。"""
    with appmod.conn() as c:
        qids = [r[0] for r in c.execute("SELECT id FROM questions WHERE profile_id=?", (profile,))]
        for qid in qids:
            c.execute("DELETE FROM question_knowledge_points WHERE question_id=?", (qid,))
            c.execute("DELETE FROM question_relations WHERE question_id=? OR related_question_id=?", (qid, qid))
            c.execute("DELETE FROM ai_tasks WHERE question_id=?", (qid,))
            c.execute("DELETE FROM review_hints WHERE question_id=?", (qid,))
            c.execute("DELETE FROM reviews WHERE question_id=?", (qid,))
            c.execute("DELETE FROM ai_qa WHERE question_id=?", (qid,))
            c.execute("DELETE FROM admin_reviews WHERE question_id=?", (qid,))
            c.execute("DELETE FROM attachments WHERE question_id=?", (qid,))
            try:
                c.execute("DELETE FROM question_edits WHERE question_id=?", (qid,))
            except Exception:
                pass
        c.execute("DELETE FROM questions WHERE variant_of IN (SELECT id FROM questions WHERE profile_id=?)", (profile,))
        c.execute("DELETE FROM questions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM review_sessions WHERE profile_id=?", (profile,))


def _mk_confirmed(profile=1, options='["A. 1","B. 2"]', figures='["fig.png"]'):
    """直接插一行已确认/已收录/待复习的题，options 按库里原样存 JSON 文本。"""
    today = date.today().isoformat()
    with appmod.conn() as c:
        cur = c.execute(
            """INSERT INTO questions (profile_id, subject, question_text,
                 student_answer, correct_answer, recognition_status,
                 collection_status, mastery_status, review_status,
                 interval_stage, consecutive_wrong, next_review_date,
                 options, figure_images)
               VALUES (?,?,?,?,?,'confirmed','collected','learning','pending',
                 0,0,?,?,?)""",
            (profile, "数学", "1+1=?", "1", "2", today, options, figures))
        return cur.lastrowid


def test_public_review_question_string_options_becomes_list():
    raw = {"id": 1, "profile_id": 1, "subject": "数学", "question_text": "1+1=?",
           "options": '["A. 1","B. 2"]', "figure_images": '["fig.png"]',
           "interval_stage": 0}
    q = appmod._public_review_question(raw)
    assert q["options"] == ["A. 1", "B. 2"]
    assert q["figure_images"] == ["fig.png"]


def test_public_review_question_plain_text_options_split_lines():
    raw = {"id": 1, "profile_id": 1, "subject": "数学", "question_text": "1+1=?",
           "options": "A. 1\nB. 2", "figure_images": "", "interval_stage": 0}
    q = appmod._public_review_question(raw)
    assert q["options"] == ["A. 1", "B. 2"]
    assert q["figure_images"] == []


def test_review_next_returns_options_as_list():
    _clean(1)
    qid = _mk_confirmed(1)
    s = client.post("/api/review/start", json={"profile": 1})
    assert s.status_code == 200, s.text
    d = client.get("/api/review/next",
                   params={"profile": 1, "session_id": s.json()["id"]}).json()
    assert d["question"] is not None, d
    assert d["question"]["id"] == qid
    assert isinstance(d["question"]["options"], list)
    assert d["question"]["options"] == ["A. 1", "B. 2"]
    assert d["question"]["figure_images"] == ["fig.png"]


def test_row2dict_plain_text_options_not_dropped():
    _clean(1)
    qid = _mk_confirmed(1, options="A. 1\nB. 2", figures="")
    got = client.get(f"/api/questions/{qid}?profile=1").json()
    assert got["options"] == ["A. 1", "B. 2"]
    assert got["figure_images"] == []
