"""两轨录入 + 家长确认收录验收测试（2026-12-03 Tristan 定）：
原始图只存切片（一题一张，只含这一道题）、干净文本不含手写痕迹、
家长确认即收录进复习（Muse 审核不再是关卡）；原图永久保留、只改文本。
"""
import io
import json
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


def _img_bytes(w=1000, h=1000):
    b = io.BytesIO()
    Image.new("RGB", (w, h), "white").save(b, "JPEG")
    return b.getvalue()


def _pdf_bytes(n_pages=2):
    import pymupdf
    doc = pymupdf.open()
    for i in range(n_pages):
        page = doc.new_page(width=600, height=800)
        page.insert_text((72, 72), f"Question page {i + 1}", fontsize=14)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _drive_worker():
    import asyncio
    while asyncio.run(appmod._process_ai_tasks_once()):
        pass


def _wait_for(qid, pred, timeout=5, profile=1):
    import time as _time
    deadline = _time.monotonic() + timeout
    got = client.get(f"/api/questions/{qid}?profile={profile}").json()
    while not pred(got) and _time.monotonic() < deadline:
        _time.sleep(0.1)
        got = client.get(f"/api/questions/{qid}?profile={profile}").json()
    return got


async def _good_analyze(*a, **k):
    return {"correct_answer": "x=4", "error_reason": "计算时进位算错了",
            "knowledge_points": ["去括号"], "solution_steps": ["2x+6=14", "2x=8", "x=4"]}


def _confirm(qid, profile=1, **fields):
    body = {"question_text": "2(x+3)=14，x=?", "student_answer": "2x+3=14",
            "correct_answer": "x=4", "knowledge_points": ["去括号"],
            "solution_steps": ["2x+6=14", "2x=8", "x=4"]}
    body.update(fields)
    r = client.post(f"/api/questions/{qid}/confirm?profile={profile}", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _muse_approve(qid, profile=1, **fields):
    body = {"profile": profile, "action": "approve"}
    body.update(fields)
    r = client.post(f"/api/admin/review/{qid}/muse", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _upload_files(profile=1):
    d = appmod.UPLOAD_DIR / str(profile)
    return {p.name for p in d.iterdir()} if d.exists() else set()


async def _slice_two(path, *a, **k):
    """切题 mock：一图两题，都给了区域坐标（只框区域、不回文字）。"""
    return {"regions": [{"bbox": [0, 0, 1000, 400], "bbox_status": "ok"},
                        {"bbox": [0, 400, 1000, 600], "bbox_status": "ok"}],
            "recognition_warnings": [], "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}


async def _slice_no_bbox(path, *a, **k):
    """切题 mock：一图两题，都没框出来。"""
    return {"regions": [{"bbox": None, "bbox_status": "failed"},
                        {"bbox": None, "bbox_status": "failed"}],
            "recognition_warnings": [], "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}


async def _vision_two_bbox(path, *a, **k):
    """第二步识别 mock（re_recognize 用）：单题切片上认出文字 + 选项 + 配图区域。"""
    return {"questions": [
        {"question_text": "第一题：2+3=?", "student_answer": "6", "is_wrong": True,
         "options": ["A. 4", "B. 5", "C. 6"], "bbox": [0, 0, 1000, 400],
         "figure_bbox": [100, 100, 200, 200]},
        {"question_text": "第二题：3+4=?", "student_answer": "7", "is_wrong": False,
         "options": ["A. 6", "B. 7"], "bbox": [0, 400, 1000, 600]}],
        "recognition_warnings": [], "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}


def _legacy_manual_crop_rows(n=2, text="第一题：2+3=?"):
    """直接插老行：待人工切题（needs_manual_crop=1），共用一张暂存整图。"""
    sub = appmod.UPLOAD_DIR / "1"
    sub.mkdir(exist_ok=True)
    (sub / "src.jpg").write_bytes(_img_bytes())
    ids = []
    with appmod.conn() as c:
        for _ in range(n):
            cur = c.execute(
                """INSERT INTO questions (profile_id, subject, question_text,
                     student_answer, correct_answer, original_image, original_sliced,
                     needs_manual_crop, source_image, analysis_status,
                     recognition_status, collection_status)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (1, "数学", text, "6", "", "", 0, 1, "1/src.jpg", "pending",
                 "draft", "pending_collected"))
            ids.append(cur.lastrowid)
    return ids, "1/src.jpg"


# ---------- 原始图只存切片 ----------
def test_upload_slices_per_question_and_drops_whole_image(monkeypatch):
    """第一步只切题：每题一张切片（只含这一道题），文本全空；整张临时图删掉，
    不留存；选项/配图/判题是第二步识别才填的，这一步没有。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_two)
    before = _upload_files(1)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    assert r.status_code == 200, r.text
    qs = r.json()["questions"]
    assert len(qs) == 2
    q1, q2 = qs
    # 切片：一题一张，路径不同，都是裁出来的图
    assert q1["original_image"] and q1["original_image"] != q2["original_image"]
    assert q1["original_image"].endswith("-crop.jpg")
    assert q2["original_image"].endswith("-crop.jpg")
    assert q1["original_sliced"] == 1 and q2["original_sliced"] == 1
    assert q1["needs_manual_crop"] == 0 and q2["needs_manual_crop"] == 0
    assert q1["source_image"] == "" and q2["source_image"] == ""
    assert q1["question_text"] == "" and q2["question_text"] == ""
    for q in qs:
        assert (appmod.UPLOAD_DIR / q["original_image"]).exists()
    # 附件：每题一行 original（切片）；配图是第二步的事，这一步没有
    with appmod.conn() as c:
        atts1 = c.execute("SELECT file_path, file_type FROM attachments WHERE question_id=?",
                          (q1["id"],)).fetchall()
        atts2 = c.execute("SELECT file_path, file_type FROM attachments WHERE question_id=?",
                          (q2["id"],)).fetchall()
    assert ("original", q1["original_image"]) in [(a["file_type"], a["file_path"]) for a in atts1]
    assert not any(a["file_type"] == "figure" for a in atts1)
    assert ("original", q2["original_image"]) in [(a["file_type"], a["file_path"]) for a in atts2]
    assert not any(a["file_type"] == "figure" for a in atts2)
    # 新增文件只有切片，没有整张临时图
    new_files = _upload_files(1) - before
    assert new_files, "应有新增切片文件"
    assert all(n.endswith("-crop.jpg") for n in new_files), new_files


def test_upload_without_bbox_marks_manual_crop_and_blocks_gates(monkeypatch):
    """没框出来不建空卡：0 张卡片、sliced_failed=2，整张图留下来给人工框选。
    待人工切题的老行（needs_manual_crop=1）：队列里标“待人工切题”，
    家长确认和 Muse 兼容接口都拦，非法框选也切不了。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_no_bbox)
    before = client.get("/api/questions?profile=1").json()
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    assert r.status_code == 200, r.text
    assert r.json()["questions"] == []
    assert r.json()["sliced_count"] == 0 and r.json()["sliced_failed"] == 2
    assert r.json()["manual_crop_sources"]
    assert (appmod.UPLOAD_DIR / r.json()["manual_crop_sources"][0]).exists()
    assert client.get("/api/questions?profile=1").json() == before  # 没建空题行
    # 待切题老行：队列理由 + 家长确认拦
    ids, src = _legacy_manual_crop_rows(2)
    q1 = ids[0]
    queue = client.get("/api/admin/review-queue?profile=1").json()
    got = [x for x in queue if x["id"] == q1]
    assert got and got[0]["review_reason"] == "待人工切题"
    r = client.post(f"/api/questions/{q1}/confirm?profile=1", json={
        "question_text": "第一题：2+3=?", "correct_answer": "5"})
    assert r.status_code == 400
    r = client.post(f"/api/admin/review/{q1}/muse",
                    json={"profile": 1, "action": "approve"})
    assert r.status_code == 400
    # 非法框选也切不了
    r = client.post(f"/api/questions/{q1}/crop",
                    json={"profile": 1, "bbox": [0, 0, 10, 10]})
    assert r.status_code == 400


def test_manual_crop_then_parent_confirm_admits(monkeypatch):
    """人工框选切题出卡片（crop-new）：切完才能过审；家长确认即收录进复习；
    源图是上传结果里的、框选可反复用，不删。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_no_bbox)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    src = r.json()["manual_crop_sources"][0]
    # 切第一题：出卡片（空文本）
    r = client.post("/api/questions/crop-new", json={
        "profile": 1, "subject": "数学", "source_image": src,
        "bbox": [0, 0, 1000, 500]})
    assert r.status_code == 200, r.text
    got = r.json()
    q1 = got
    assert got["original_image"].endswith("-crop.jpg")
    assert got["original_sliced"] == 1 and got["needs_manual_crop"] == 0
    assert got["source_image"] == ""
    assert (appmod.UPLOAD_DIR / got["original_image"]).exists()
    assert (appmod.UPLOAD_DIR / src).exists()  # 源图留着，还能再框选
    # 已经切过的卡片不能再走老 /crop 接口切
    r = client.post(f"/api/questions/{q1['id']}/crop",
                    json={"profile": 1, "bbox": [0, 0, 1000, 500]})
    assert r.status_code == 400
    # 切第二题：同一张源图再框选，出第二张卡
    r = client.post("/api/questions/crop-new", json={
        "profile": 1, "subject": "数学", "source_image": src,
        "bbox": [0, 500, 1000, 500]})
    assert r.status_code == 200, r.text
    assert (appmod.UPLOAD_DIR / src).exists()
    # 家长确认即收录：确认前不在今日复习，分析跑完后在今日复习，不等 Muse
    out = _confirm(q1["id"], question_text="第一题：2+3=?", correct_answer="5")
    assert out["parent_reviewed"] == 1 and out["collection_status"] == "collected"
    _drive_worker()
    _wait_for(q1["id"], lambda g: g["analysis_status"] == "success")
    today = client.get("/api/today?profile=1").json()
    assert any(t["id"] == q1["id"] for t in today["questions"])


def test_parent_confirm_admits_and_review_open(monkeypatch):
    """家长确认即收录：不收录前不进复习、直接交卷被拦；确认后收录，
    直接交卷放行，不等 Muse（分析跑完进今日复习由上一测试覆盖）。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_two)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    q = r.json()["questions"][0]
    # 第一步卡片文本是空的，进不了待审校队列；先 re_recognize 填文本
    # （第二步识别走这个接口），再走家长确认收录
    monkeypatch.setattr(appmod.llm_mod, "vision_extract", _vision_two_bbox)
    r = client.post(f"/api/questions/{q['id']}/re-recognize?profile=1")
    assert r.status_code == 200, r.text
    assert r.json()["question_text"] == "第一题：2+3=?"
    queue = client.get("/api/admin/review-queue?profile=1").json()
    assert [x for x in queue if x["id"] == q["id"]][0]["review_reason"] == "待家长确认"
    r = client.post("/api/reviews", json={"question_id": q["id"], "profile": 1,
                                          "result": "correct", "idempotency_key": "gate-0"})
    assert r.status_code == 400  # 还没确认收录，不能复习
    out = _confirm(q["id"], question_text="第一题：2+3=?", correct_answer="5")
    assert out["parent_reviewed"] == 1 and out["muse_reviewed"] == 0
    assert out["collection_status"] == "collected"
    queue = client.get("/api/admin/review-queue?profile=1").json()
    assert all(x["id"] != q["id"] for x in queue)
    r = client.post("/api/reviews", json={"question_id": q["id"], "profile": 1,
                                          "result": "correct", "idempotency_key": "gate-1"})
    assert r.status_code == 200, r.text  # 确认收录后直接交卷放行，不等 Muse
    _drive_worker()
    _wait_for(q["id"], lambda g: g["analysis_status"] == "success")
    # 注意：上面已交卷一次（答对进一档），今日复习里这道题已不在待复习之列；
    # 这里只验“确认收录后直接交卷放行”，进今日复习由上一测试覆盖。


def test_muse_approve_first_then_parent(monkeypatch):
    """Muse 兼容接口先调：队列理由仍是“待家长确认”，家长确认后收录
    （Muse 先调也不提前收录，收录只看家长确认）。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_two)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    q = r.json()["questions"][0]
    monkeypatch.setattr(appmod.llm_mod, "vision_extract", _vision_two_bbox)
    r = client.post(f"/api/questions/{q['id']}/re-recognize?profile=1")
    assert r.status_code == 200, r.text
    out = _muse_approve(q["id"])
    assert out["muse_reviewed"] == 1 and out["collection_status"] == "pending_collected"
    queue = client.get("/api/admin/review-queue?profile=1").json()
    assert [x for x in queue if x["id"] == q["id"]][0]["review_reason"] == "待家长确认"
    out = _confirm(q["id"], question_text="第一题：2+3=?", correct_answer="5")
    assert out["collection_status"] == "collected"


# ---------- 审核能改文本，原图不动；重分析不覆盖人工改的 ----------
def test_muse_review_can_edit_text_and_analysis_does_not_overwrite(monkeypatch):
    """Muse 兼容接口改题干/答案/选项/判题/知识点：改完为准，重分析不覆盖，
    原图不动（不再是收录关卡，只改文本）。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_two)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    q = r.json()["questions"][0]
    monkeypatch.setattr(appmod.llm_mod, "vision_extract", _vision_two_bbox)
    r = client.post(f"/api/questions/{q['id']}/re-recognize?profile=1")
    assert r.status_code == 200, r.text
    q = r.json()
    orig = q["original_image"]
    out = _muse_approve(q["id"], action="fix", question_text="第一题改：2+3=?",
                        correct_answer="B", options=["A. 4", "B. 5"],
                        is_wrong=False, knowledge_points=["去括号"])
    assert out["question_text"] == "第一题改：2+3=?"
    assert out["correct_answer"] == "B" and out["options"] == ["A. 4", "B. 5"]
    assert out["is_wrong"] == 0 and out["knowledge_points"] == ["去括号"]
    assert out["original_image"] == orig  # 文本改了，原图不动
    assert out["review_log"]["action"] == "muse-fix"
    # 家长确认 + 分析跑完：人工改过的正确答案/知识点不被 AI 覆盖
    _confirm(q["id"], question_text="第一题改：2+3=?", correct_answer="B")
    _drive_worker()
    got = _wait_for(q["id"], lambda g: g["analysis_status"] == "success")
    assert got["correct_answer"] == "B"
    assert got["knowledge_points"] == ["去括号"]
    assert got["original_image"] == orig


def test_muse_reject_stays_in_queue(monkeypatch):
    """Muse 兼容接口驳回：只记日志、不卡收录，题仍留在待审校（家长还没确认）；
    之后家长确认照样收录。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_two)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    q = r.json()["questions"][0]
    monkeypatch.setattr(appmod.llm_mod, "vision_extract", _vision_two_bbox)
    r = client.post(f"/api/questions/{q['id']}/re-recognize?profile=1")
    assert r.status_code == 200, r.text
    r = client.post(f"/api/admin/review/{q['id']}/muse",
                    json={"profile": 1, "action": "reject", "note": "题干认错了"})
    assert r.status_code == 200, r.text
    assert r.json()["muse_reviewed"] == 0
    assert r.json()["collection_status"] == "pending_collected"
    queue = client.get("/api/admin/review-queue?profile=1").json()
    assert any(x["id"] == q["id"] for x in queue)
    # 驳回不卡收录：家长确认照样收录
    out = _confirm(q["id"], question_text="第一题：2+3=?", correct_answer="5")
    assert out["collection_status"] == "collected"
    _muse_approve(q["id"])
    assert client.get(f"/api/questions/{q['id']}?profile=1").json()["muse_reviewed"] == 1


def test_original_image_immutable_on_edit_and_rerecognize(monkeypatch):
    """原图底线：编辑、重识别都只改文本，原图路径和文件字节一律不动。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_two)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    q = r.json()["questions"][0]
    orig = q["original_image"]
    before = (appmod.UPLOAD_DIR / orig).read_bytes()

    async def _re_vision(path, *a, **k):
        return {"questions": [{"question_text": "重识的题干：9+9=?",
                              "student_answer": "18", "is_wrong": True,
                              "bbox": [0, 0, 500, 500]}],
                "recognition_warnings": [], "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}

    # 家长编辑只改文本
    r = client.put(f"/api/questions/{q['id']}?profile=1",
                   json={"question_text": "家长改的题干", "is_wrong": False,
                         "options": ["A. 1", "B. 2"]})
    assert r.status_code == 200, r.text
    assert r.json()["original_image"] == orig
    assert (appmod.UPLOAD_DIR / orig).read_bytes() == before
    # 重识别改文本，不拿新 bbox 重切已有的切片
    monkeypatch.setattr(appmod.llm_mod, "vision_extract", _re_vision)
    r = client.post(f"/api/questions/{q['id']}/re-recognize?profile=1")
    assert r.status_code == 200, r.text
    assert r.json()["question_text"] == "重识的题干：9+9=?"
    assert r.json()["original_image"] == orig
    assert (appmod.UPLOAD_DIR / orig).read_bytes() == before
    with appmod.conn() as c:
        atts = c.execute("SELECT file_path, file_type FROM attachments WHERE question_id=?",
                         (q["id"],)).fetchall()
    assert [(a["file_type"], a["file_path"]) for a in atts].count(("original", orig)) == 1


def test_re_recognize_auto_slices_from_source(monkeypatch):
    """待切题重识别：模型这次给了坐标，就自动切出切片（不用人工切）。
    （切题没框出来的上传不建卡，用待切题老行测这条退化路径。）"""
    _clean(1)
    ids, src = _legacy_manual_crop_rows(2)
    q = client.get(f"/api/questions/{ids[0]}?profile=1").json()
    assert q["needs_manual_crop"] == 1

    async def _with_bbox(path, *a, **k):
        return {"questions": [{"question_text": "第一题：2+3=?",
                              "student_answer": "6", "is_wrong": True,
                              "bbox": [0, 0, 1000, 500]}],
                "recognition_warnings": [], "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}

    monkeypatch.setattr(appmod.llm_mod, "vision_extract", _with_bbox)
    r = client.post(f"/api/questions/{q['id']}/re-recognize?profile=1")
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["original_image"].endswith("-crop.jpg")
    assert got["needs_manual_crop"] == 0 and got["source_image"] == ""
    # 另一道题还挂着同一个源，源文件还在
    assert (appmod.UPLOAD_DIR / src).exists()


# ---------- 干净文本不含手写痕迹 ----------
def test_clean_text_scrubs_handwriting_in_parens(monkeypatch):
    """手写答案漏进填空括号的，还原成空括号；没进括号的文本一字不动。
    （干净文本在第二步识别里洗，re_recognize 逐题调。）"""
    _clean(1)

    async def _leak1(path, *a, **k):
        return {"questions": [
            {"question_text": "选出正确的词（兑换）", "student_answer": "兑换",
             "is_wrong": True, "options": ["A. （兑换）", "B. 停止"],
             "bbox": [0, 0, 1000, 500]}],
            "recognition_warnings": [], "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}

    async def _leak2(path, *a, **k):
        return {"questions": [
            {"question_text": "3. 兑换人民币", "student_answer": "兑换",
             "is_wrong": True, "bbox": [0, 500, 1000, 500]}],
            "recognition_warnings": [], "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}

    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_two)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "语文"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    q1, q2 = r.json()["questions"]
    monkeypatch.setattr(appmod.llm_mod, "vision_extract", _leak1)
    r = client.post(f"/api/questions/{q1['id']}/re-recognize?profile=1")
    assert r.status_code == 200, r.text
    q1 = r.json()
    assert q1["question_text"] == "选出正确的词（）"
    assert q1["options"] == ["A. （）", "B. 停止"]
    assert q1["student_answer"] == "兑换"  # 孩子答案原样保留在答案字段，不丢
    monkeypatch.setattr(appmod.llm_mod, "vision_extract", _leak2)
    r = client.post(f"/api/questions/{q2['id']}/re-recognize?profile=1")
    assert r.status_code == 200, r.text
    assert r.json()["question_text"] == "3. 兑换人民币"  # 没进括号的不动


# ---------- PDF/Word 也走同一套 ----------
def test_pdf_pages_sliced_per_question(monkeypatch):
    """PDF 每页是独立的图：每页的题按 bbox 切片，页图用完删掉。"""
    _clean(1)

    async def _page_slice(path, *a, **k):
        return {"regions": [{"bbox": [0, 0, 1000, 500], "bbox_status": "ok"}],
                "recognition_warnings": [], "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}

    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _page_slice)
    before = _upload_files(1)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.pdf", _pdf_bytes(2), "application/pdf")})
    assert r.status_code == 200, r.text
    qs = r.json()["questions"]
    assert len(qs) == 2
    assert all(q["original_image"].endswith("-crop.jpg") for q in qs)
    assert all(q["needs_manual_crop"] == 0 for q in qs)
    new_files = _upload_files(1) - before
    assert new_files and all(n.endswith("-crop.jpg") for n in new_files), new_files


def test_docx_embedded_image_becomes_figure(monkeypatch):
    """Word 内嵌图是印刷配图：直接当题目配图，不经过视觉识别。"""
    _clean(1)
    from docx import Document
    from docx.shared import Inches
    d = Document()
    d.add_paragraph("1. 看图列式：图中有几个苹果？")
    d.add_paragraph().add_run().add_picture(io.BytesIO(_img_bytes(200, 200)), width=Inches(1))
    d.add_paragraph("2. 3+4=?")
    buf = io.BytesIO()
    d.save(buf)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.docx", buf.getvalue(),
                                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document")})
    assert r.status_code == 200, r.text
    qs = r.json()["questions"]
    assert len(qs) == 2
    assert len(qs[0]["figure_images"]) == 1
    assert (appmod.UPLOAD_DIR / qs[0]["figure_images"][0]).exists()
    assert qs[1]["figure_images"] == []
    assert qs[0]["original_image"] == "" and qs[0]["needs_manual_crop"] == 0


# ---------- 提示词两段式 + 种子升级 ----------
def test_prompt_two_part_vision_and_seed_upgrade():
    """识别/分析各用各的 prompt_key；识别任务说明写清两轨要求，格式段固定；
    代码默认变了，没改过的行跟进新默认（版本+1、记历史），家长改过的不动。"""
    vision = llm_mod.build_system_prompt("vision")
    assert "把图片里的每一道题识别出来" in vision
    assert "原图按题切分" in vision and "干净文本只认印的字" in vision
    assert "figure_bbox" in vision and "options" in vision
    assert "questions" in llm_mod.OUTPUT_FORMATS["vision"]
    assert "bbox" in llm_mod.OUTPUT_FORMATS["vision"]
    assert llm_mod.build_system_prompt("vision") != llm_mod.build_system_prompt("analyze")
    assert "判题" in llm_mod.build_system_prompt("analyze") or "对错" in llm_mod.build_system_prompt("analyze")

    with appmod.conn() as c:
        pre = c.execute("SELECT task_instruction, default_instruction, version"
                        " FROM ai_prompt_configs WHERE prompt_key='vision'").fetchone()
        pre_task, pre_default, pre_ver = pre["task_instruction"], pre["default_instruction"], pre["version"]
        # 模拟旧默认：没被家长改过的行
        c.execute("UPDATE ai_prompt_configs SET task_instruction='OLD', default_instruction='OLD',"
                  " version=1 WHERE prompt_key='vision'")
        appmod._seed_prompt_configs(c)
        row = c.execute("SELECT task_instruction, default_instruction, version"
                        " FROM ai_prompt_configs WHERE prompt_key='vision'").fetchone()
        assert row["task_instruction"] == llm_mod.TASK_PROMPTS["vision"]
        assert row["default_instruction"] == llm_mod.TASK_PROMPTS["vision"]
        assert row["version"] == 2
        hist = c.execute("SELECT * FROM ai_prompt_history WHERE prompt_key='vision'"
                         " AND version=2").fetchone()
        assert hist and hist["changed_by"] == "system"
        # 模拟家长改过：task 不动，只更新 default
        c.execute("UPDATE ai_prompt_configs SET task_instruction='家长改的'"
                  " WHERE prompt_key='vision'")
        appmod._seed_prompt_configs(c)
        row = c.execute("SELECT task_instruction, default_instruction, version"
                        " FROM ai_prompt_configs WHERE prompt_key='vision'").fetchone()
        assert row["task_instruction"] == "家长改的"
        assert row["default_instruction"] == llm_mod.TASK_PROMPTS["vision"]
        assert row["version"] == 2
        # 恢复现场：回填改动前的值
        c.execute("UPDATE ai_prompt_configs SET task_instruction=?, default_instruction=?,"
                  " version=? WHERE prompt_key='vision'", (pre_task, pre_default, pre_ver))
        appmod._seed_prompt_configs(c)


# ---------- 前端：家长确认一道关 + 两轨展示 ----------
def test_frontend_two_track_markup():
    html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                             "static/index.html"), encoding="utf-8").read()
    for frag in ("function gateHtml", "function cleanHtml", "function sliceImgHtml",
                 "function cropHtml", "function cropSave", "function cropNewSave",
                 "function recognizeCard",
                 "家长审核", "待人工切题", "识别错题",
                 "切题卡片", "图加载失败",
                 "d-opt-", "d-wrong-", "e-opt", "e-wrong", "框选"):
        assert frag in html, f"missing frontend fragment: {frag}"
    # Muse 不再是收录关卡：前端不再留 Muse 通过按钮/审核标签
    for gone in ("function museApprove", "Muse 通过", "Muse 审核", "待 Muse"):
        assert gone not in html, f"stale Muse gate fragment still in frontend: {gone}"
    # 复习页仍用 ansPair（错解/正确答案对照），再加干净选项/配图
    assert "${ansPair(q)}" in html and "${cleanHtml(q)}" in html
