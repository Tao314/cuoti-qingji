"""重做入口两种模式（2026-12-05 17:40 Tristan 定）。

选孩子后，选“随机做”或选指定科目再做：
- 随机做：全部科目、随机顺序（reviewSubject=''，reviewOrder='random'）。
- 做这科：指定科目、按录入顺序（reviewSubject=选中科目，reviewOrder='created'）。
顺序下拉已删，两种模式写死在 startReview(mode) 里；后端 /api/review/next
的 order/subject 参数照旧。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)
HTML = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                         "static", "index.html"), encoding="utf-8").read()


def _fn(name):
    seg = HTML.split("function " + name)[1]
    return seg[:seg.index("\nfunction ")] if "\nfunction " in seg else seg


def _clean(profile=1):
    with appmod.conn() as c:
        qids = [r[0] for r in c.execute("SELECT id FROM questions WHERE profile_id=?", (profile,))]
        for qid in qids:
            for tbl in ("question_knowledge_points", "ai_tasks", "review_hints", "reviews",
                        "ai_qa", "admin_reviews", "attachments", "question_edits"):
                c.execute(f"DELETE FROM {tbl} WHERE question_id=?", (qid,))
            c.execute("DELETE FROM question_relations WHERE question_id=? OR related_question_id=?", (qid, qid))
        c.execute("DELETE FROM questions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM review_sessions WHERE profile_id=?", (profile,))


def _mk(subject, n=1):
    ids = []
    for i in range(n):
        r = client.post("/api/questions/manual",
                        json={"profile": 1, "subject": subject, "question_text": f"重做入口题 {subject}-{i} 2(x+3)=14",
                              "correct_answer": "x=4"})
        assert r.status_code == 200, r.text
        qid = r.json()["id"]
        r = client.post(f"/api/questions/{qid}/confirm?profile=1",
                        json={"question_text": f"重做入口题 {subject}-{i} 2(x+3)=14", "student_answer": "x=5",
                              "correct_answer": "x=4", "subject": subject, "is_wrong": True})
        assert r.status_code == 200, r.text
        ids.append(qid)
    return ids


def test_random_mode_takes_any_subject():
    """随机做（order=random，不传 subject）：数学、科学的题都能取到。"""
    _clean()
    _mk("数学")
    _mk("科学")
    r = client.post("/api/review/start", json={"profile": 1})
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    seen = set()
    for _ in range(2):
        r = client.get(f"/api/review/next?profile=1&session_id={sid}&order=random")
        assert r.status_code == 200, r.text
        q = r.json().get("question")
        assert q, r.text
        seen.add(q["subject"])
        client.post("/api/review/answer",
                    json={"question_id": q["id"], "profile": 1, "session_id": sid,
                          "result": "correct", "idempotency_key": f"rnd-{q['id']}"})
    assert seen == {"数学", "科学"}, seen


def test_subject_mode_only_that_subject():
    """做这科（order=created，subject=数学）：只取数学的题。"""
    _clean()
    _mk("数学")
    _mk("科学")
    r = client.post("/api/review/start", json={"profile": 1})
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    r = client.get(f"/api/review/next?profile=1&session_id={sid}&order=created&subject=数学")
    assert r.status_code == 200, r.text
    q = r.json().get("question")
    assert q and q["subject"] == "数学", r.text


def test_frontend_two_entry_modes():
    """前端：随机做 / 按录入先后顺序做两个入口，随机写死 random、按录入先后顺序做读科目选择框。"""
    body = _fn("startReview")
    assert "mode==='random'" in body
    assert "reviewSubject=''" in body and "reviewOrder='random'" in body
    assert "reviewSubject=sel?sel.value:''" in body
    assert "reviewOrder='created'" in body
    assert 'id="review-order"' not in HTML  # 顺序下拉已删（wq-review-order 只是旧场次恢复用的存储键）
