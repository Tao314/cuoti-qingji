"""整页录入异步验收（2026-12-04：修 iPhone 上传 Load failed）：
- 根因：整页识别最长 150 秒，同步等结果时手机浏览器 60 秒没收到数据
  就断连（Safari 报 Load failed）、反代默认 60 秒也断；同步接口在手机
  上根本走不完。思考开关两边一样，不是差异（2026-12-04 20:22 纠正）。
- 修法：POST /api/questions/paper-entry-async 只收图、落盘、建
  paper_jobs 任务，秒回 job_id；Worker 在后台认（_process_paper_jobs_once），
  前端拿 job_id 轮询 /api/questions/paper-entry-status，认完自动出现。
  重复上传允许（2026-12-05 Tristan 定）：同一张图再传也建新任务、再建一套卡。
- 同步 /api/questions/paper-entry 保留（桌面端/测试/兼容），前端手机端
  不再走它；失败时 Worker 只留一张 failed 卡，卡上可重试识别。
_llm 层全部 mock，不联网、不用真 Key。
"""
import asyncio
import io
import json
import os
import sys
import time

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
# 后台 Worker 要在请求之间继续跑：不用 with 时 TestClient 每个请求各用各的
# 临时 portal，请求一完 portal 就关、create_task 的 kick 跟着被取消，
# 整页任务会卡在 processing。模块级常驻 portal + lifespan，测完随进程退出。
client.__enter__()
ensure_login(client)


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
    Image.frombytes("RGB", (1000, 1000), os.urandom(1000 * 1000 * 3)).save(b, "JPEG")
    return b.getvalue()


def _single_item(**over):
    item = {"question_text": "第一题：2(x+3)=14，x=?", "student_answer": "2x+3=14",
            "correct_answer": "x=4", "is_wrong": True,
            "options": ["A. x=3", "B. x=4", "C. x=5"],
            "error_type": "计算操作错误", "error_type_secondary": "注意检查不足",
            "error_reason": "去括号漏乘 3",
            "knowledge_points": ["去括号"], "solution_steps": ["2x+6=14"],
            "answer_status": "confident",
            "ai_raw_json": "{}", "vision_model_used": "x"}
    item.update(over)
    return item


def _paper_ok(*a, **k):
    async def _f(*a, **k):
        return {"questions": [
            _single_item(),
            _single_item(question_text="第二题：3+4=?", student_answer="",
                         correct_answer="7", is_wrong=True,
                         options=["A. 6", "B. 7"], error_type="待判断",
                         error_type_secondary="", error_reason="",
                         knowledge_points=[], solution_steps=[],
                         answer_status="not_applicable"),
        ], "recognition_warnings": [], "ai_raw_json": "{}",
            "vision_model_used": "x"}
    return _f


def _paper_fail(*a, **k):
    async def _f(*a, **k):
        raise llm_mod.LLMError("整页识别失败：模型没返回可用内容")
    return _f


async def _analyze_ok(*a, **k):
    return {"error_reason": "概念不清", "error_type": "概念不清",
            "error_type_secondary": "", "knowledge_points": [],
            "solution_steps": []}


def _mock_llm(monkeypatch, paper=_paper_ok):
    # _paper_ok/_paper_slow/_paper_fail 都是工厂：调一次才拿到 async 函数
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper", paper())
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _analyze_ok)


def _post_async(data, subject="数学"):
    return client.post("/api/questions/paper-entry-async",
                       data={"profile": 1, "subject": subject},
                       files={"file": ("IMG_6003.jpeg", data, "image/jpeg")})


def _poll_status(job_id, timeout=15):
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = client.get(f"/api/questions/paper-entry-status?job_id={job_id}")
        assert r.status_code == 200, r.text
        st = r.json()
        if st["status"] in ("success", "failed"):
            return st
        time.sleep(0.3)
    raise AssertionError(f"job {job_id} {timeout}s 内没跑完")


def _paper_slow(*a, **k):
    """识别故意慢 3 秒：证明提交秒回时识别还没跑完、题表里还没新题。"""
    async def _f(*a, **k):
        await asyncio.sleep(3)
        return await _paper_ok()(*a, **k)
    return _f


def test_async_submit_returns_job_immediately(monkeypatch):
    """异步提交秒回 job_id + pending，识别还没跑、题表里还没新题。"""
    _mock_llm(monkeypatch, _paper_slow)
    _clean(1)
    data = _img_bytes()
    r = _post_async(data)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["job_id"], body
    assert body["status"] == "pending"
    with appmod.conn() as c:
        n = c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=1").fetchone()[0]
        job = c.execute("SELECT * FROM paper_jobs WHERE id=?", (body["job_id"],)).fetchone()
    assert n == 0
    assert job is not None and job["image_rel"].endswith(".jpg")
    # 慢识别随后跑完：轮询能拿到 success（不丢任务）
    st = _poll_status(body["job_id"])
    assert st["status"] == "success", st


def test_worker_processes_job_and_status_turns_success(monkeypatch):
    """Worker 跑完任务：状态变 success，2 道草稿进待确认，question_ids 对得上。"""
    _mock_llm(monkeypatch)
    _clean(1)
    job_id = _post_async(_img_bytes()).json()["job_id"]
    st = _poll_status(job_id)
    assert st["status"] == "success", st
    assert st["recognized_count"] == 2
    assert len(st["question_ids"]) == 2
    assert len(st["questions"]) == 2
    with appmod.conn() as c:
        rows = c.execute("SELECT recognition_status, collection_status FROM questions "
                         "WHERE id IN (%s)" % ",".join("?" * len(st["question_ids"])),
                         st["question_ids"]).fetchall()
    assert len(rows) == 2
    assert all(r[0] == "draft" and r[1] == "pending_collected" for r in rows)


def test_worker_failure_leaves_failed_card(monkeypatch):
    """识别失败：任务 failed，题表里只留一张 failed 卡（卡上可重试识别）。"""
    _mock_llm(monkeypatch, _paper_fail)
    _clean(1)
    job_id = _post_async(_img_bytes()).json()["job_id"]
    st = _poll_status(job_id)
    assert st["status"] == "failed", st
    assert "整页识别失败" in (st["message"] or ""), st
    assert len(st["question_ids"]) == 1
    with appmod.conn() as c:
        row = c.execute("SELECT recognition_status FROM questions WHERE id=?",
                        (st["question_ids"][0],)).fetchone()
    assert row[0] == "failed"


def test_duplicate_upload_builds_new_job(monkeypatch):
    """同一张图传两次（2026-12-05 Tristan 定：重复只提醒、不拦截）：
    第二次也建新任务、再认出 2 道新卡，paper_jobs 共 2 条。"""
    _mock_llm(monkeypatch)
    _clean(1)
    data = _img_bytes()
    first = _post_async(data).json()
    assert first["job_id"]
    st1 = _poll_status(first["job_id"])
    assert st1["status"] == "success" and len(st1["question_ids"]) == 2
    second = _post_async(data).json()
    assert second["duplicates"] == 0, second
    assert second.get("job_id") and second["job_id"] != first["job_id"]
    assert second["status"] == "pending"
    st2 = _poll_status(second["job_id"])
    assert st2["status"] == "success" and len(st2["question_ids"]) == 2
    assert set(st2["question_ids"]).isdisjoint(set(st1["question_ids"]))
    with appmod.conn() as c:
        n = c.execute("SELECT COUNT(*) FROM paper_jobs WHERE profile_id=1").fetchone()[0]
    assert n == 2


def test_status_404_for_unknown_job():
    r = client.get("/api/questions/paper-entry-status?job_id=999999")
    assert r.status_code == 404


def test_frontend_paper_entry_goes_async():
    """前端整页入口走异步：试卷录入/拍照整页都调 paper-entry-async +
    轮询 paper-entry-status，不再同步调 paper-entry。"""
    html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                             "static/index.html"), encoding="utf-8").read()
    assert "paperEntryUploadAsync" in html
    assert "/api/questions/paper-entry-async" in html
    assert "/api/questions/paper-entry-status?job_id=" in html
    assert "confirmEntryPreview(this)" in html
    assert "setTimeout(r,3000)" in html


def test_frontend_streaming_banner_and_thinking_option():
    """流式回显提醒 + 思考选项（2026-12-05 20:05/20:06 Tristan 定）：
    生成中提示“卡片还在生成中，已出 X 张，请稍等，不要离开页面”；
    设置里有“识别时思考”选项（默认不带思考），前后端都接 vision_thinking。"""
    html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                             "static/index.html"), encoding="utf-8").read()
    assert "卡片还在生成中，已出 ${n} 张，请稍等，不要离开页面" in html
    assert "_paperStreamingHtml" in html
    assert 'id="s-thinking"' in html
    assert "不带思考（默认，更快）" in html and "带思考（更慢，可能更准）" in html
    assert "vision_thinking" in html


def _paper_stream_slow(*a, **k):
    """流式 mock：先出一张卡、停 2 秒、再出一张卡、结束；证明轮询中途能看到已出的卡。"""
    async def _gen(*a, **k):
        yield ("card", _single_item())
        await asyncio.sleep(2)
        yield ("card", _single_item(question_text="第二题：3+4=?", student_answer="",
                                    correct_answer="7", is_wrong=True,
                                    options=["A. 6", "B. 7"], error_type="待判断",
                                    error_type_secondary="", error_reason="",
                                    knowledge_points=[], solution_steps=[],
                                    answer_status="not_applicable"))
        yield ("done", {"questions": [], "recognition_warnings": [],
                        "ai_raw_json": "{}", "vision_model_used": "x"})
    return _gen


def test_worker_streams_cards_incrementally(monkeypatch):
    """Worker 流式认：第一张卡插完后、第二张卡还没出时，轮询已能看到 1 张卡
    （status=processing、recognized_count=1），不用等全量；跑完 success 共 2 张。"""
    import threading
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper_stream", _paper_stream_slow())
    _clean(1)
    data = _img_bytes()
    sub = appmod.UPLOAD_DIR / "1"
    sub.mkdir(exist_ok=True)
    name = "unit-test-paper-stream.jpg"
    (sub / name).write_bytes(data)
    with appmod.conn() as c:
        cur = c.execute("INSERT INTO paper_jobs (profile_id, subject, image_rel, orientation_status) "
                        "VALUES (1,'数学',?, 'ok')", (f"1/{name}",))
        job_id = cur.lastrowid
    t = threading.Thread(target=lambda: asyncio.run(appmod._process_paper_jobs_once()))
    t.start()
    try:
        # 2 秒窗口内轮询，等 processing + 1 张卡出现
        seen_partial = False
        deadline = time.time() + 4
        while time.time() < deadline:
            r = client.get(f"/api/questions/paper-entry-status?job_id={job_id}")
            assert r.status_code == 200, r.text
            st = r.json()
            if st["status"] == "processing" and st["recognized_count"] == 1:
                seen_partial = True
                break
            if st["status"] == "success":
                break
            time.sleep(0.2)
        assert seen_partial, "流式中途没看到已出的 1 张卡"
    finally:
        t.join(timeout=15)
    st = _poll_status(job_id)
    assert st["status"] == "success", st
    assert st["recognized_count"] == 2
    assert len(st["question_ids"]) == 2


def test_sync_paper_entry_still_works(monkeypatch):
    """同步口子保留（桌面端/测试/兼容）：直接调仍一次返回 2 道草稿。"""
    _mock_llm(monkeypatch)
    _clean(1)
    r = client.post("/api/questions/paper-entry", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    assert r.status_code == 200, r.text
    assert r.json()["recognized_count"] == 2


def test_process_paper_job_once_direct(monkeypatch):
    """Worker 单步可直接调：插一条 pending 任务，跑一次变 success、出 2 道题。
    轮询的 Worker 循环（常驻 portal 的 lifespan）可能先领走任务，两种情况
    都等它跑完再断言，不赌谁先领。"""
    _mock_llm(monkeypatch)
    _clean(1)
    data = _img_bytes()
    sub = appmod.UPLOAD_DIR / "1"
    sub.mkdir(exist_ok=True)
    name = "unit-test-paper.jpg"
    (sub / name).write_bytes(data)
    with appmod.conn() as c:
        cur = c.execute("INSERT INTO paper_jobs (profile_id, subject, image_rel, orientation_status) "
                        "VALUES (1,'数学',?, 'ok')", (f"1/{name}",))
        job_id = cur.lastrowid
    deadline = time.time() + 15
    while True:
        asyncio.run(appmod._process_paper_jobs_once())
        with appmod.conn() as c:
            job = c.execute("SELECT * FROM paper_jobs WHERE id=?", (job_id,)).fetchone()
        if job["status"] == "success" or time.time() > deadline:
            break
        time.sleep(0.2)
    assert job["status"] == "success"
    assert len(json.loads(job["question_ids"])) == 2
