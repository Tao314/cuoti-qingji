"""Phase 3 测试：变式题生成、审校队列、每周小结、健康扩展、不写死域名。
复用 /tmp/wq_test.db（与 test_app/test_phase2 同库，见 README）。
变式题的 LLM 调用全部 monkeypatch，不联网；无 Key 场景单独测。
"""
import io
import os
import sys
import uuid
from datetime import date, timedelta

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
    # 随机噪声 1000x1000：切片 sha 不撞共享测试库里的旧卡。
    Image.frombytes("RGB", (1000, 1000), os.urandom(1000 * 1000 * 3)).save(b, "JPEG")
    return b.getvalue()


def _mk(profile=1, wrong=0):
    """建一道已确认的题；wrong>0 时再提交 wrong 次做错（错次数累计）。"""
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": "数学",
                          "question_text": "2(x+3)=14，x=?", "student_answer": "2x+3=14",
                          "correct_answer": "x=4"})
    assert r.status_code == 200, r.text
    q = r.json()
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
    for _ in range(wrong):
        r = client.post("/api/reviews", json={"question_id": q["id"], "profile": profile,
                                              "result": "wrong",
                                              "idempotency_key": f"p3-{uuid.uuid4().hex}"})
        assert r.status_code == 200, r.text
    return client.get(f"/api/questions/{q['id']}?profile={profile}").json()


def _set_fake_key():
    client.put("/api/settings", json={"glm_api_key": FAKE_KEY})


async def _fake_generate(orig, grade="", config=None):
    return {"question_text": "3(x+4)=21，x=?", "correct_answer": "x=3",
            "solution_steps": ["3x+12=21", "3x=9", "x=3"], "difficulty": "normal",
            "ai_raw_json": "{}"}


async def _fake_verify_ok(orig, variant, config=None):
    return True, ""


async def _fake_verify_fail(orig, variant, config=None):
    return False, "步骤推不出答案"


def test_variant_requires_two_wrongs():
    q = _mk(profile=1, wrong=1)
    r = client.post(f"/api/questions/{q['id']}/variant?profile=1")
    assert r.status_code == 400
    assert "2次" in r.text


def test_variant_no_key_returns_502_clear_message(monkeypatch):
    q = _mk(profile=1, wrong=2)
    monkeypatch.setattr(appmod.settings, "get_llm_config",
                        lambda provider=None: {"provider": "glm", "base_url": "https://open.bigmodel.cn/api/paas/v4",
                                               "api_key": "", "vision_model": "glm-4.6v-flash",
                                               "text_model": "glm-4.7-flash"})
    r = client.post(f"/api/questions/{q['id']}/variant?profile=1")
    assert r.status_code == 502
    assert "系统设置" in r.text and "Key" in r.text


def test_variant_success_one_only_not_counted_in_original(monkeypatch):
    _set_fake_key()
    monkeypatch.setattr(appmod.llm_mod, "generate_variant", _fake_generate)
    monkeypatch.setattr(appmod.llm_mod, "verify_variant", _fake_verify_ok)
    q = _mk(profile=2, wrong=2)
    r = client.post(f"/api/questions/{q['id']}/variant?profile=2")
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["is_variant"] == 1 and v["variant_of"] == q["id"]
    assert v["question_text"] == "3(x+4)=21，x=?"
    assert v["needs_review"] == 0 and v["verified"] is True
    assert v["recognition_status"] == "confirmed"
    orig = client.get(f"/api/questions/{q['id']}?profile=2").json()
    assert orig["variant_generated"] == 1 and orig["wrong_count"] == 2
    # 同一道题第二道变式被拒
    r2 = client.post(f"/api/questions/{q['id']}/variant?profile=2")
    assert r2.status_code == 400
    # 变式题不在原题复习次数里：原题 correct_count 仍为 0
    assert orig["correct_count"] == 0


def test_variant_self_check_fail_goes_to_review_queue(monkeypatch):
    _set_fake_key()
    async def _same(orig, grade="", config=None):
        return {"question_text": orig["question_text"], "correct_answer": "x=4",
                "solution_steps": ["2x+6=14", "2x=8", "x=4"], "difficulty": "normal",
                "ai_raw_json": "{}"}
    monkeypatch.setattr(appmod.llm_mod, "generate_variant", _same)
    monkeypatch.setattr(appmod.llm_mod, "verify_variant", _fake_verify_fail)
    q = _mk(profile=1, wrong=2)
    r = client.post(f"/api/questions/{q['id']}/variant?profile=1")
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["needs_review"] == 1 and v["recognition_status"] == "draft"
    assert v["self_check_issues"]  # 规则自检 + LLM 自检都应有问题
    # 进待审校队列
    queue = client.get("/api/admin/review-queue?profile=1").json()
    assert any(x["id"] == v["id"] for x in queue)
    # 审校通过：进复习计划 + 留日志
    r = client.post(f"/api/admin/review/{v['id']}",
                    json={"profile": 1, "action": "approve", "note": "后台复核通过"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["needs_review"] == 0 and body["recognition_status"] == "confirmed"
    assert body["review_log"]["action"] == "approve"
    queue = client.get("/api/admin/review-queue?profile=1").json()
    assert all(x["id"] != v["id"] for x in queue)


def test_review_queue_lists_failed_and_clears_after_confirm(monkeypatch):
    # 低置信度识别进待审校队列（needs_review=1）；识别失败本身不再建空题，
    # 所以这里用 mock 视觉返回一道低置信度的真题来建队列项
    async def fake_low(*a, **k):
        return {"questions": [{"subject": "数学", "question_text": "1+1=?",
                               "question_type": "计算", "student_answer": "3",
                               "correct_answer": "2", "observed_error": "算错",
                               "error_reason": "", "knowledge_points": ["加法"],
                               "solution_steps": ["1+1=2"], "confidence": "low",
                               "needs_review": False,
                               "bbox": [0, 0, 1000, 1000]}],
                "recognition_warnings": [], "ai_raw_json": "{}",
                "vision_model_used": "deepseek-flash"}

    async def fake_slice(*a, **k):
        return {"regions": [{"bbox": [0, 0, 1000, 1000], "bbox_status": "ok"}],
                "recognition_warnings": [], "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}

    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", fake_slice)
    r = client.post("/api/questions/upload", data={"profile": 2, "subject": "数学"},
                    files={"file": ("t.jpg", _img(), "image/jpeg")})
    q = r.json()["questions"][0]
    # 第一步卡片文本是空的，进不了待审校队列；先 re_recognize 填文本
    # （低置信度 → needs_review=1），再走队列/确认/Muse 审核
    monkeypatch.setattr(appmod.llm_mod, "vision_extract", fake_low)
    r = client.post(f"/api/questions/{q['id']}/re-recognize?profile=2")
    assert r.status_code == 200, r.text
    q = r.json()
    assert q["recognition_status"] == "draft" and q["needs_review"] == 1
    queue = client.get("/api/admin/review-queue?profile=2").json()
    assert any(x["id"] == q["id"] for x in queue)
    # 按档案隔离：1 号档案的队列里不能出现 2 号的题（OR/AND 优先级回归）
    q1 = client.get("/api/admin/review-queue?profile=1").json()
    assert all(x["profile_id"] == 1 for x in q1)
    assert all(x["id"] != q["id"] for x in q1)
    # 家长手动确认后：只过家长这道关，Muse 还没审，仍留在待审校（待 Muse 审核）
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=2", json={
        "question_text": "1+1=?", "correct_answer": "2"})
    assert r.status_code == 200
    assert r.json()["needs_review"] == 0
    assert r.json()["parent_reviewed"] == 1
    assert r.json()["collection_status"] == "pending_collected"
    queue = client.get("/api/admin/review-queue?profile=2").json()
    assert any(x["id"] == q["id"] for x in queue)
    assert [x for x in queue if x["id"] == q["id"]][0]["review_reason"] == "待 Muse 审核"
    # Muse 审核通过：两道都过，正式收录，出队列
    r = client.post(f"/api/admin/review/{q['id']}/muse",
                    json={"profile": 2, "action": "approve"})
    assert r.status_code == 200, r.text
    assert r.json()["muse_reviewed"] == 1
    assert r.json()["collection_status"] == "collected"
    queue = client.get("/api/admin/review-queue?profile=2").json()
    assert all(x["id"] != q["id"] for x in queue)


def test_weekly_summary_counts():
    q = _mk(profile=1, wrong=0)
    client.post("/api/reviews", json={"question_id": q["id"], "profile": 1,
                                      "result": "correct",
                                      "idempotency_key": f"wk-{uuid.uuid4().hex}"})
    monday = (date.today() - timedelta(days=date.today().weekday())).isoformat()
    w = client.get(f"/api/weekly?profile=1&week={monday}").json()
    assert w["week_start"] == monday
    assert w["new_count"] >= 1 and w["review_count"] >= 1
    assert 0 <= w["correct_rate"] <= 1
    assert isinstance(w["weak_top3"], list) and "streak" in w


def test_health_reports_db_and_uploads():
    h = client.get("/api/health").json()
    assert h["ok"] is True
    assert h["db_exists"] is True and h["db_size"] > 0
    assert h["uploads_exists"] is True and h["uploads_files"] >= 1
    assert h["settings_secret_exists"] is True


def test_no_hardcoded_deployment_domain():
    """系统不写死域名：代码/前台/文档里不出现部署方域名、服务器名、示例域名；
    前端只用相对路径调接口；反代示例用 <你的域名> 占位。
    注意：本文件自身不在被扫列表里（它含有作为匹配目标的字面量）。"""
    base = os.path.dirname(os.path.dirname(__file__))
    files = ["app.py", "llm.py", "settings_store.py", "static/index.html", "README.md",
             "docs/release.md", "systemd/wrong-question.service"]
    bad = ("tao" + "314", "s" + "j2", "example.com", "wrong.example")
    for rel in files:
        text = open(os.path.join(base, rel), encoding="utf-8").read()
        for b in bad:
            assert b not in text, f"{rel} 含硬编码 {b}"
        assert "http://localhost" not in text and "https://localhost" not in text
    deploy = open(os.path.join(base, "docs/release.md"), encoding="utf-8").read()
    assert "<你的域名>" in deploy
    html = open(os.path.join(base, "static/index.html"), encoding="utf-8").read()
    assert "fetch(`http" not in html and 'fetch("http' not in html
    # 前端只用相对路径调接口；/uploads/ 是原图/配图的相对路径引用
    # （2026-12-03 两轨：原图点“看原图”才展开核对，配图在重做时显示），
    # 不是硬编码域名/地址
    assert "/api/" in html and "/uploads/" in html
    assert "http://uploads" not in html and "https://uploads" not in html
