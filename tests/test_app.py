import io
import os
import sys
from datetime import date, timedelta

import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ["WQ_DB"] = "/tmp/wq_test.db"
if os.path.exists("/tmp/wq_test.db"):
    os.remove("/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402
import app as appmod  # noqa: E402

client = TestClient(appmod.app)
from auth_helper import ensure_login  # noqa: E402

ensure_login(client)


def _img():
    b = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(b, "JPEG")
    return b.getvalue()


def _mk(profile=1, confirm=True):
    # 手动录入建草稿（无 Key 上传失败不再自动留空草稿，见 test_multi_question）
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": "数学",
                          "question_text": "2(x+3)=14，x=?", "student_answer": "2x+3=14",
                          "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    q = r.json()
    if confirm:
        r = client.post(f"/api/questions/{q['id']}/confirm?profile={profile}", json={
            "question_text": "2(x+3)=14，x=?", "student_answer": "2x+3=14",
            "correct_answer": "x=4", "observed_error": "去括号漏乘 3",
            "error_reason": "", "knowledge_points": ["去括号"],
            "solution_steps": ["2x+6=14", "2x=8", "x=4"]})
        assert r.status_code == 200, r.text
        q = r.json()
        # 两道审核：家长确认后补 Muse 审核，否则进不了复习
        r = client.post(f"/api/admin/review/{q['id']}/muse",
                        json={"profile": profile, "action": "approve"})
        assert r.status_code == 200, r.text
        q = r.json()
    return q


def test_profiles_seeded():
    ps = client.get("/api/profiles").json()
    assert len(ps) == 2 and ps[0]["grade"] == "初三" and ps[1]["grade"] == "小学四年级"


def test_upload_without_key_creates_failed_draft_for_retry():
    # 无真 Key：LLM 失败，留 1 张 failed 卡（文本空、图在），卡上可重试识别
    # 或手动填；不建空题行之外的东西
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img(), "image/jpeg")})
    assert r.status_code == 200, r.text
    q = r.json()
    assert len(q["questions"]) == 1 and q["recognition_status"] == "failed"
    assert q["questions"][0]["question_text"] == ""
    assert q["questions"][0]["original_image"]
    assert q["recognition_warnings"]
    got = client.get(f"/api/questions/{q['questions'][0]['id']}?profile=1").json()
    assert got["recognition_status"] == "failed"


def test_confirm_requires_question_and_answer():
    # 2026-12-05 17:37 Tristan 定：错题卡不需要待确认，录入直接入库，
    # 空题干/空答案也不再拦（进库后在错题管理里编辑补）。
    q = _mk(confirm=False)
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=1",
                    json={"question_text": "", "correct_answer": ""})
    assert r.status_code == 200, r.text


def test_isolation_other_profile_cannot_read_or_review():
    q = _mk(profile=1)
    assert client.get(f"/api/questions/{q['id']}?profile=2").status_code == 403
    r = client.post("/api/reviews", json={"question_id": q["id"], "profile": 2,
                                          "result": "correct", "idempotency_key": "iso-1"})
    assert r.status_code == 403


def test_review_correct_advances_next_date_from_actual_day():
    q = _mk(profile=1)
    # 把下次复习日改到今天，让它到期
    client.put(f"/api/questions/{q['id']}?profile=1",
               json={"next_review_date": date.today().isoformat()})
    r = client.post("/api/reviews", json={"question_id": q["id"], "profile": 1,
                                          "result": "correct", "idempotency_key": "rev-1"})
    assert r.status_code == 200, r.text
    got = client.get(f"/api/questions/{q['id']}?profile=1").json()
    assert got["interval_stage"] == 1
    assert got["next_review_date"] == (date.today() + timedelta(days=2)).isoformat()


def test_review_wrong_resets_to_first_stage_tomorrow():
    q = _mk(profile=1)
    client.post("/api/reviews", json={"question_id": q["id"], "profile": 1,
                                      "result": "wrong", "idempotency_key": "rev-2"})
    got = client.get(f"/api/questions/{q['id']}?profile=1").json()
    assert got["interval_stage"] == 0 and got["wrong_count"] == 1
    assert got["next_review_date"] == (date.today() + timedelta(days=1)).isoformat()


def test_idempotent_review_not_double_counted():
    q = _mk(profile=1)
    body = {"question_id": q["id"], "profile": 1, "result": "correct",
            "idempotency_key": "dup-1"}
    a = client.post("/api/reviews", json=body).json()
    b = client.post("/api/reviews", json=body).json()
    assert b["duplicate"] is True and a["review"]["id"] == b["review"]["id"]
    assert client.get(f"/api/questions/{q['id']}?profile=1").json()["correct_count"] == 1


def test_today_no_quantity_or_time_cap_and_weak_points():
    # 不限量不限时：3 道 hard 题全返回，不按题量/时间截断
    for i in range(3):
        q = _mk(profile=2)
        client.put(f"/api/questions/{q['id']}?profile=2",
                   json={"next_review_date": date.today().isoformat(), "difficulty": "hard"})
    t = client.get("/api/today?profile=2").json()
    assert "minutes_used" not in t and "minutes_budget" not in t
    assert len(t["questions"]) == 3 and t["total_due"] == 3
    w = client.get("/api/weak-points?profile=2").json()
    assert any(x["knowledge_point"] == "去括号" for x in w)


def test_card_no_column_put_and_get():
    """卡号进库（2026-12-05 11:43 新版）：questions 表有 card_no 列（老库
    启动迁移补列）；PUT 可改卡号，GET 原样返回；不传卡号时不清空已有值。"""
    import sqlite3
    with sqlite3.connect("/tmp/wq_test.db") as c:
        cols = {r[1] for r in c.execute("PRAGMA table_info(questions)")}
    assert "card_no" in cols
    q = _mk(profile=1)
    r = client.put(f"/api/questions/{q['id']}?profile=1", json={"card_no": "3"})
    assert r.status_code == 200, r.text
    assert r.json()["card_no"] == "3"
    got = client.get(f"/api/questions/{q['id']}?profile=1").json()
    assert got["card_no"] == "3"
    # 只改别的字段时卡号不动
    r = client.put(f"/api/questions/{q['id']}?profile=1",
                   json={"question_text": "2(x+3)=14，x=?"})
    assert r.status_code == 200, r.text
    assert r.json()["card_no"] == "3"
