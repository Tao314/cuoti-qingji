"""多图上传 + 逐题勾选确认。

后端一次一张（接口不变），前端一次选多张逐张调；这里用测试库跑
多张上传流程：两张成功一张失败时另两张照常进草稿、只确认勾选的题
才进复习；另做前端静态检查 + Node 真实 JS 冒烟（show/showSubject
不抛 null 错、勾选开关确认按钮）。
"""
import io
import os
import re
import subprocess
import sys

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ["WQ_DB"] = "/tmp/wq_test.db"

from fastapi.testclient import TestClient  # noqa: E402
import app as appmod  # noqa: E402

client = TestClient(appmod.app)
from auth_helper import ensure_login  # noqa: E402

ensure_login(client)
ROOT = os.path.dirname(os.path.dirname(__file__))


def _img():
    b = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(b, "JPEG")
    return b.getvalue()


def _upload(profile, subject):
    r = client.post("/api/questions/manual",
                    json={"profile": profile, "subject": subject,
                          "question_text": "手动测试题", "correct_answer": "正解"})
    assert r.status_code == 200, r.text
    return r.json()


def _confirm(qid, profile, subject="数学"):
    r = client.post(f"/api/questions/{qid}/confirm?profile={profile}", json={
        "question_text": "2(x+3)=14，x=?", "student_answer": "2x+3=14",
        "correct_answer": "x=4", "observed_error": "去括号漏乘 3",
        "error_reason": "", "knowledge_points": ["去括号"],
        "solution_steps": ["2x+6=14", "2x=8", "x=4"], "subject": subject})
    assert r.status_code == 200, r.text
    return r.json()


def _status(qid, profile=1):
    return client.get(f"/api/questions/{qid}?profile={profile}").json()["recognition_status"]


def test_multi_upload_two_ok_one_failed_others_kept():
    # 模拟前端逐张调：两张成功、一张非法科目被拒
    q1 = _upload(1, "数学")
    q2 = _upload(1, "语文")
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "物理"},
                    files={"file": ("t.jpg", _img(), "image/jpeg")})
    assert r.status_code == 400
    # 失败那张不建题，另两张照常进草稿（无 Key 时为 failed，可手动填）
    assert _status(q1["id"]) in ("draft", "failed")
    assert _status(q2["id"]) in ("draft", "failed")


def test_confirm_only_checked_questions_enter_review():
    # 模拟前端逐题勾选：只确认勾选的那道，不勾的不进复习
    q1 = _upload(1, "数学")
    q2 = _upload(1, "数学")
    _confirm(q1["id"], 1)
    assert _status(q1["id"]) == "confirmed"
    assert _status(q2["id"]) in ("draft", "failed")
    today = client.get("/api/today?profile=1").json()
    assert all(t["id"] != q2["id"] for t in today["questions"])


def test_frontend_multi_upload_markup_and_null_guards():
    html = open(os.path.join(ROOT, "static/index.html"), encoding="utf-8").read()
    photo_line = [l for l in html.splitlines() if 'id="photo"' in l][0]
    assert "multiple" in photo_line, "file input must allow multiple"
    assert "capture=" not in photo_line, "capture forces single camera shot, conflicts with multiple"
    assert "录入勾选的题" in html and "draft-check" in html
    assert "confirmSelected" in html and "normalizeDrafts" in html
    # TITLES 里的每一页都有对应 section：show/showSubject 再也不会读 null.style
    titles = re.search(r"const TITLES=\{([^}]*)\}", html).group(1)
    keys = re.findall(r"(\w+):", titles)
    sec_ids = set(re.findall(r'id="sec-(\w+)"', html))
    assert set(keys) <= sec_ids, f"TITLES keys without section: {set(keys) - sec_ids}"
    assert "$('sec-'+x).style" not in html, "unguarded section style access remains"
    # 剩下的 .style 访问都带 ?. 或在 if(判空) 后
    for line in html.splitlines():
        if ".style" in line and "setSec" not in line:
            assert "?." in line or "if(" in line, f"unguarded .style: {line.strip()}"


def test_frontend_js_smoke_via_node():
    r = subprocess.run(["node", "tests/frontend_smoke.js", "static/index.html"],
                       cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "FRONTEND_SMOKE_PASS" in r.stdout
