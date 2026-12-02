"""四科扩科目测试：数学/语文/英语/科学（2026-12-02 Tristan 改主意，原先只数学）。"""
import io
import os
import sys

import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402
import app as appmod  # noqa: E402
import llm as llm_mod  # noqa: E402

client = TestClient(appmod.app)
from auth_helper import ensure_login  # noqa: E402

ensure_login(client)
FOUR = ["数学", "语文", "英语", "科学"]


def _img():
    b = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(b, "JPEG")
    return b.getvalue()


def _upload(profile, subject):
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": subject,
                          "question_text": f"[{subject}] 测试题", "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    return r.json()


def _confirm(qid, profile, subject):
    r = client.post(f"/api/questions/{qid}/confirm?profile={profile}", json={
        "question_text": f"[{subject}] 测试题", "student_answer": "错解",
        "correct_answer": "正解", "knowledge_points": ["测试点"],
        "solution_steps": ["第一步"]})
    assert r.status_code == 200, r.text
    return r.json()


def test_subjects_both_profiles_four():
    for pid in (1, 2):
        body = client.get(f"/api/subjects?profile={pid}").json()
        assert body["subjects"] == FOUR
        assert body["grade"] in ("初三", "小学四年级")
    # 不传 profile 返回学科池（9 科，供设置页勾选）
    pool = client.get("/api/subjects").json()["subjects"]
    assert pool == FOUR + ["物理", "化学", "生物", "历史", "地理"]


def test_upload_each_of_four_subjects_kept():
    for subject in FOUR:
        q = _upload(1, subject)
        assert q["subject"] == subject
        _confirm(q["id"], 1, subject)


def test_upload_illegal_subject_rejected_no_question_created():
    before = len(client.get("/api/questions?profile=1").json())
    for bad in ("物理", "化学", "历史", "地理", "生物", "美术"):
        r = client.post("/api/questions/upload", data={"profile": 1, "subject": bad},
                        files={"file": ("t.jpg", _img(), "image/jpeg")})
        assert r.status_code == 400, (bad, r.text)
        assert "不在该孩子学科范围" in r.text
    after = len(client.get("/api/questions?profile=1").json())
    assert after == before


def test_confirm_and_put_illegal_subject_rejected():
    q = _upload(2, "英语")
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=2", json={
        "question_text": "test", "correct_answer": "ok", "subject": "物理"})
    assert r.status_code == 400
    r = client.put(f"/api/questions/{q['id']}?profile=2", json={"subject": "历史"})
    assert r.status_code == 400
    # 合法改科通过
    r = client.put(f"/api/questions/{q['id']}?profile=2", json={"subject": "语文"})
    assert r.status_code == 200 and r.json()["subject"] == "语文"


def test_stats_by_subject_and_list_filter():
    before = {x["subject"]: x["total"]
              for x in client.get("/api/stats?profile=2").json()["by_subject"]}
    q = _confirm(_upload(2, "科学")["id"], 2, "科学")
    stats = client.get("/api/stats?profile=2").json()
    by = {x["subject"]: x["total"] for x in stats["by_subject"]}
    assert by["科学"] == before["科学"] + 1
    assert sum(by.values()) == stats["total"]
    rows = client.get("/api/questions?profile=2&subject=科学").json()
    assert rows and all(r["subject"] == "科学" for r in rows)
    rows = client.get("/api/questions?profile=2&subject=语文").json()
    assert all(r["subject"] == "语文" for r in rows)


def test_llm_subject_notes_distinct():
    notes = {s: llm_mod.subject_vision_note(s) for s in FOUR}
    assert all(notes.values())  # 四科都有专属提示词
    assert len(set(notes.values())) == 4
    assert "LaTeX" in notes["数学"] and "错别字" in notes["语文"]
    assert "时态" in notes["英语"] and "单位" in notes["科学"]
    # 学科池里的 5 科也有专属提示词（孩子勾选后识别就按科走）
    assert "受力" in llm_mod.subject_vision_note("物理")
    assert "方程式" in llm_mod.subject_vision_note("化学")
    assert "遗传" in llm_mod.subject_vision_note("生物")
    assert "年代" in llm_mod.subject_vision_note("历史")
    assert "经纬度" in llm_mod.subject_vision_note("地理")
    assert "语文变式" in llm_mod.variant_system_prompt("语文")
    assert "数学变式" in llm_mod.variant_system_prompt("数学")
    assert "科学变式" in llm_mod.variant_system_prompt("科学")


def test_homepage_has_four_subject_pages_not_future():
    html = client.get("/").text
    for s in FOUR:
        assert s in html
    # 学科导航是动态生成的：静态页里只有容器，没有写死的物理等科入口
    assert 'id="subject-nav"' in html
    for future in ("物理", "化学", "生物", "历史", "地理"):
        assert f"showSubject('{future}')" not in html
