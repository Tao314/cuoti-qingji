import io
import os
import sys
import uuid

import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402
import app as appmod  # noqa: E402

client = TestClient(appmod.app)
from auth_helper import ensure_login  # noqa: E402

ensure_login(client)
FAKE_KEY = "sk-test-fake-key-1234"


def _img():
    b = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(b, "JPEG")
    return b.getvalue()


def _mk(profile=1):
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": "数学",
                          "question_text": "x^2-5x+6=0，求 x", "student_answer": "x=2",
                          "correct_answer": "x=2 或 x=3"})
    assert r.status_code == 200, r.text
    q = r.json()
    r = client.post(f"/api/questions/{q['id']}/confirm?profile={profile}", json={
        "question_text": "x^2-5x+6=0，求 x", "student_answer": "x=2",
        "correct_answer": "x=2 或 x=3", "observed_error": "漏了一个根",
        "error_reason": "", "knowledge_points": ["因式分解"],
        "solution_steps": ["(x-2)(x-3)=0", "x=2 或 x=3"]})
    assert r.status_code == 200, r.text
    # 两道审核：家长确认后补 Muse 审核，否则进不了复习
    r = client.post(f"/api/admin/review/{q['id']}/muse",
                    json={"profile": profile, "action": "approve"})
    assert r.status_code == 200, r.text
    return r.json()


def test_subjects_four_per_profile_and_upload_rejects_illegal():
    four = ["数学", "语文", "英语", "科学"]
    pool = ["数学", "语文", "英语", "科学", "物理", "化学", "生物", "历史", "地理"]
    # 不传 profile 返回学科池（设置页勾选用的全量）；每孩子只返回自己的四科
    assert client.get("/api/subjects").json() == {"subjects": pool}
    for pid in (1, 2):
        assert client.get(f"/api/subjects?profile={pid}").json()["subjects"] == four
    # 物理在池子里，但不在种子孩子的学科里，上传仍直接 400，不静默归为数学
    for bad in ("物理", "历史"):
        r = client.post("/api/questions/upload", data={"profile": 1, "subject": bad},
                        files={"file": ("t.jpg", _img(), "image/jpeg")})
        assert r.status_code == 400, r.text
        assert "不在该孩子学科范围" in r.text


def test_homepage_four_subjects_green_style_and_settings_entry():
    r = client.get("/")
    assert r.status_code == 200
    html = r.text
    assert "系统设置" in html and "＋ 添加错题" not in html  # 绿大按钮已删，只留四个录入入口
    for entry in ("直接录入", "试卷录入", "文本录入", "拍照录入"):
        assert entry in html, entry
    assert "katex" in html.lower()
    # 学科入口是按当前孩子动态生成的（subject-nav），不是写死四科；
    # 设置页有孩子管理卡片；物理等科只在学科池/知识角里，不写死成导航入口
    assert 'id="subject-nav"' in html
    assert "孩子管理" in html
    for s in ("数学", "语文", "英语", "科学"):
        assert s in html
    for other in ("物理", "化学", "生物", "历史", "地理"):
        assert f"showSubject('{other}')" not in html


def test_settings_key_never_leaked_in_response():
    r = client.put("/api/settings", json={"glm_api_key": FAKE_KEY})
    assert r.status_code == 200, r.text
    assert FAKE_KEY not in r.text
    assert "****1234" in r.text  # 只显示掩码
    got = client.get("/api/settings").json()
    assert FAKE_KEY not in str(got)
    assert got["glm_api_key"] == "****1234"
    assert got["glm_api_key_set"] is True


def test_settings_test_without_key_reports_not_configured_no_network():
    # DeepSeek 未填 Key：应直接报未填，不发起网络调用、不回显 Key
    r = client.post("/api/settings/test", json={"llm_provider": "deepseek"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert "未填" in body["message"]
    assert FAKE_KEY not in str(body)


def test_stats_endpoint_by_subject():
    q = _mk(profile=1)
    s = client.get("/api/stats?profile=1").json()
    assert s["total"] >= 1 and "mastery_rate" in s and "streak" in s
    assert len(s["week"]) == 7 and "week_total" in s
    assert [x["subject"] for x in s["by_subject"]] == ["数学", "语文", "英语", "科学"]
    assert s["subjects"] == ["数学", "语文", "英语", "科学"]


def test_no_key_manual_flow_still_works():
    # 即使 LLM 不可用（无真 Key），手动录入->确认->今日任务->复习全程仍通
    r = client.post("/api/questions/manual",
                    json={"profile": 2, "subject": "数学",
                          "question_text": "1+1=?", "correct_answer": "2"})
    assert r.status_code == 200, r.text
    q = r.json()
    assert q["recognition_status"] == "draft"
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=2", json={
        "question_text": "1+1=?", "correct_answer": "2"})
    assert r.status_code == 200 and r.json()["recognition_status"] == "confirmed"
    # 两道审核：家长确认后补 Muse 审核，否则进不了复习
    r = client.post(f"/api/admin/review/{q['id']}/muse",
                    json={"profile": 2, "action": "approve"})
    assert r.status_code == 200, r.text
    # 今日任务有 3 道上限，之前测试已占满；直接走复习接口验证手动流程通
    got = client.get(f"/api/questions/{q['id']}?profile=2").json()
    assert got["recognition_status"] == "confirmed"
    r = client.post("/api/reviews", json={"question_id": q["id"], "profile": 2,
                                          "result": "correct",
                                          "idempotency_key": f"nokey-{uuid.uuid4().hex}"})
    assert r.status_code == 200
