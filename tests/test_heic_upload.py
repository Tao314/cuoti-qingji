"""HEIC 上传 + 确认等待状态验收（2026-12-05 修确认即回退 bug）。

根因（Playwright 真浏览器复现，mock AI）：
- iPhone 相册照片默认 HEIC（IMG_xxxx.HEIC），后端只认 JPG/PNG/WebP，
  POST /api/questions/paper-entry-async 直接 400；
- 报错写进 #subject-feedback，它藏在 display:none 的 #entry-results 里，
  用户只看到“点了确认、立马回原界面”，什么都没发生。
修法：
- 后端 _decode_upload_image：HEIC 转 JPEG 再走原有流程（只转格式，
  不压缩裁剪），入口校验放开 .heic/.heif（整页异步/同步、直接录入、
  切题上传、配图补充、设置测试识别六处同口径）。
- 前端：确认把预览时已拿到手的 File 对象直接传给上传函数，不再重读
  input.files（重读为空就静默 return）；进度/报错先展开 #entry-results
  再写；没拿到文件报错明说，不静默 return。
- 确认后等待状态：显示正在识别、已用秒数、预计最长约 150 秒、不要离开
  页面；识别完展示题卡+总览。
"""
import asyncio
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

ROOT = os.path.dirname(os.path.dirname(__file__))
HTML = open(os.path.join(ROOT, "static/index.html"), encoding="utf-8").read()

client = TestClient(appmod.app)
ensure_login(client)


def _heic_bytes():
    pytest.importorskip("pillow_heif")
    from pillow_heif import register_heif_opener
    register_heif_opener()
    src = Image.open(os.path.join(ROOT, "tests/fixtures/yuwen-paper-sample.jpg"))
    buf = io.BytesIO()
    src.save(buf, format="HEIF")
    return buf.getvalue()


def _jpg_bytes():
    buf = io.BytesIO()
    Image.open(os.path.join(ROOT, "tests/fixtures/yuwen-paper-sample.jpg")).save(buf, format="JPEG")
    return buf.getvalue()


def _paper_ok(*a, **k):
    async def _f(*a, **k):
        return {"questions": [{
            "question_text": "第一题：2(x+3)=14，x=?", "student_answer": "2x+3=14",
            "correct_answer": "x=4", "is_wrong": True, "options": [],
            "error_type": "待判断", "error_type_secondary": "", "error_reason": "",
            "knowledge_points": [], "solution_steps": [], "answer_status": "confident",
            "ai_raw_json": "{}", "vision_model_used": "x"}],
            "recognition_warnings": [], "ai_raw_json": "{}",
            "vision_model_used": "x"}
    return _f


async def _analyze_ok(*a, **k):
    return {"error_reason": "", "error_type": "待判断",
            "error_type_secondary": "", "knowledge_points": [],
            "solution_steps": []}


def _clean(profile=1):
    with appmod.conn() as c:
        qids = [r[0] for r in c.execute("SELECT id FROM questions WHERE profile_id=?", (profile,))]
        for qid in qids:
            for tbl in ("question_knowledge_points", "ai_tasks", "review_hints", "reviews",
                        "ai_qa", "admin_reviews", "attachments", "question_edits"):
                c.execute(f"DELETE FROM {tbl} WHERE question_id=?", (qid,))
            c.execute("DELETE FROM question_relations WHERE question_id=? OR related_question_id=?", (qid, qid))
        c.execute("DELETE FROM questions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM paper_jobs WHERE profile_id=?", (profile,))


def test_heic_paper_async_returns_job_not_400(monkeypatch):
    """整页异步入口：真 HEIC 不再 400，秒回 job_id，后台认完 success。"""
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper", _paper_ok())
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _analyze_ok)
    _clean()
    r = client.post("/api/questions/paper-entry-async",
                    data={"profile": 1, "subject": "数学"},
                    files={"file": ("IMG_6003.HEIC", _heic_bytes(), "image/heic")})
    assert r.status_code == 200, r.text
    job_id = r.json().get("job_id")
    assert job_id, r.text
    st = client.get(f"/api/questions/paper-entry-status?job_id={job_id}").json()
    assert st["status"] in ("pending", "processing", "success"), st
    asyncio.run(appmod._process_paper_jobs_once())
    st = client.get(f"/api/questions/paper-entry-status?job_id={job_id}").json()
    assert st["status"] == "success", st
    assert len(st["question_ids"]) == 1


def test_heic_direct_entry_accepts(monkeypatch):
    """直接录入入口：真 HEIC 也接受，转 JPEG 后识别建卡。"""
    async def _recog(*a, **k):
        return {"question_text": "第一题", "student_answer": "x=5",
                "correct_answer": "x=4", "is_wrong": True, "options": [],
                "error_type": "待判断", "error_type_secondary": "",
                "error_reason": "", "knowledge_points": [],
                "solution_steps": [], "answer_status": "confident"}
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recog)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _analyze_ok)
    _clean()
    r = client.post("/api/questions/direct-entry",
                    data={"profile": 1, "subject": "数学"},
                    files={"file": ("IMG_6003.HEIC", _heic_bytes(), "image/heic")})
    assert r.status_code == 200, r.text


def test_heic_decode_unit():
    """_decode_upload_image：HEIC 转 JPEG、非 HEIC 原样。"""
    raw, ext = appmod._decode_upload_image(_heic_bytes(), "IMG_6003.HEIC")
    assert ext == ".jpg"
    assert raw[:2] == b"\xff\xd8"  # JPEG magic
    raw2, ext2 = appmod._decode_upload_image(_jpg_bytes(), "a.jpg")
    assert ext2 == ".jpg" and raw2 == _jpg_bytes()


def test_confirm_passes_captured_files_and_shows_waiting():
    """确认链路前端：确认把预览已拿到的 File 对象传给上传函数；等待状态
    显示进度/预计时间/不要离开页面；没文件报错明说；报错先展开结果区。"""
    assert "taken?taken.files:null" in HTML
    assert "paperEntryUploadAsync(inputId,btnId,'正在识别整页试卷" in HTML
    assert "_showEntryResults()" in HTML
    assert "预计最长约 150 秒" in HTML
    assert "请不要离开页面" in HTML
    assert "没有选中图片，上传没有发出去" in HTML
    # 预览认 HEIC 当图片（iPhone 照片默认 HEIC，Safari 能直接预览）
    assert "heic|heif" in HTML
    # 轮询每 tick 刷新已用秒数 + 已出卡数（流式回显：生成中提示已出 X 张）
    assert "_paperStreamingHtml(Math.round((Date.now()-t0)/1000), st.questions||[])" in HTML
    assert "卡片还在生成中，已出 ${n} 张" in HTML
