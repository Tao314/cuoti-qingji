"""三批回归测试（2026-12-03 Tristan 定）：
1. 单题原图：老行整张图回填待人工切题、前端单题原图只认已切片、
   重识别老行按待切题处理；上传不再切图，一张图就是一道题；
2. 正确答案：上传直接识别给简洁答案，第二阶段只补
   错因/知识点/步骤；分析任务在收录确认时建（上传不提前建）；
   分析失败可见、可重试；
3. 不自动摆正（2026-12-03 Tristan 定）：上传不按模型方向转图、不做
   方向检测，上传前用户自己把图转正，审核页手动旋转兜底。
_llm 层全部 mock，不联网、不用真 Key；切片尺寸用真图验。"""
import asyncio
import io
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

import app as appmod  # noqa: E402
import llm as llm_mod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)


async def _slice_fail(*a, **k):
    """切题 mock 成失败：上传走单题直接识别兜底（不依赖无 Key 环境）。"""
    raise llm_mod.LLMError("切题失败：模型没返回可用内容")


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


def _img_bytes(w=1000, h=1000, color="white"):
    b = io.BytesIO()
    Image.new("RGB", (w, h), color).save(b, "JPEG")
    return b.getvalue()


def _drive_worker():
    while asyncio.run(appmod._process_ai_tasks_once()):
        pass


def _wait_for(qid, pred, timeout=5, profile=1):
    deadline = time.monotonic() + timeout
    got = client.get(f"/api/questions/{qid}?profile={profile}").json()
    while not pred(got) and time.monotonic() < deadline:
        time.sleep(0.1)
        got = client.get(f"/api/questions/{qid}?profile={profile}").json()
    return got


async def _good_analyze(*a, **k):
    return {"error_reason": "去括号漏乘",
            "knowledge_points": ["去括号"], "solution_steps": ["2x+6=14", "2x=8", "x=4"]}


# ---------- llm 层：bbox 对外 [x1,y1,x2,y2]，内部转 [x,y,w,h] ----------
def test_bbox_xyxy_converts_to_internal_xywh():
    """模型回 [x1,y1,x2,y2]：校验（x1<x2、y1<y2、在 0～1000、宽高≥20）
    后转内部 [x,y,w,h]；不合法的返回 None，不拿坏坐标裁图。"""
    assert llm_mod._parse_bbox_xyxy([550, 168, 750, 360]) == [550.0, 168.0, 200.0, 192.0]
    assert llm_mod._parse_bbox_xyxy([0, 0, 1000, 1000]) == [0.0, 0.0, 1000.0, 1000.0]
    assert llm_mod._parse_bbox_xyxy([750, 360, 550, 168]) is None  # x1>x2
    assert llm_mod._parse_bbox_xyxy([0, 0, 10, 10]) is None  # 区域过小
    assert llm_mod._parse_bbox_xyxy([900, 0, 1200, 100]) is None  # 越界
    assert llm_mod._parse_bbox_xyxy([0, 0, 1000]) is None
    assert llm_mod._parse_bbox_xyxy(None) is None


def test_normalize_vision_item_keeps_answer_and_statuses():
    """第一阶段规范化：简洁正确答案保留，answer_status / bbox_status 落库；
    bbox failed 时 bbox=None、不生成单题图；uncertain 时照常裁剪。"""
    item = {"question_text": "1+1=?", "student_answer": "3",
            "correct_answer": "2", "is_wrong": True,
            "answer_status": "confident",
            "bbox": [100, 100, 300, 400], "bbox_status": "ok"}
    out = llm_mod._normalize_vision_item(item)
    assert out["correct_answer"] == "2"
    assert out["answer_status"] == "confident"
    assert out["bbox"] == [100.0, 100.0, 200.0, 300.0]
    assert out["bbox_status"] == "ok"
    # confident 却没给答案：降成 uncertain，不标 confident
    out2 = llm_mod._normalize_vision_item(
        {"question_text": "1+1=?", "student_answer": "3",
         "correct_answer": "", "answer_status": "confident"})
    assert out2["answer_status"] == "uncertain"
    # bbox failed：不生成单题图
    out3 = llm_mod._normalize_vision_item(
        {"question_text": "1+1=?", "student_answer": "3",
         "bbox": [100, 100, 300, 400], "bbox_status": "failed"})
    assert out3["bbox"] is None and out3["bbox_status"] == "failed"
    # bbox 越界：直接判 failed
    out4 = llm_mod._normalize_vision_item(
        {"question_text": "1+1=?", "student_answer": "3",
         "bbox": [900, 0, 1200, 100]})
    assert out4["bbox"] is None and out4["bbox_status"] == "failed"
    # uncertain：bbox 留着，等家长检查
    out5 = llm_mod._normalize_vision_item(
        {"question_text": "1+1=?", "student_answer": "3",
         "bbox": [100, 100, 300, 400], "bbox_status": "uncertain"})
    assert out5["bbox"] == [100.0, 100.0, 200.0, 300.0]
    assert out5["bbox_status"] == "uncertain"


def test_vision_prompt_has_new_fields_and_no_direction(monkeypatch, tmp_path):
    """第一阶段提示词：任务说明含新字段（answer_status / bbox_status /
    [x1,y1,x2,y2]）和原有短语；第二阶段提示词里不再有 correct_answer。
    不再让模型判断方向：用户消息里没有方向判断要求、不回 image_rotation；
    切题提示词走 slice 的 key（只框区域、不识别文字）。"""
    p = llm_mod.build_system_prompt("vision")
    for frag in ("把图片里的每一道题识别出来", "原图按题切分", "干净文本只认印的字",
                 "answer_status", "bbox_status", "[x1,y1,x2,y2]",
                 "figure_bbox", "options", "bbox"):
        assert frag in p, frag
    assert "correct_answer" in p
    assert "correct_answer" not in llm_mod.build_system_prompt("analyze")
    for frag in ("error_reason", "knowledge_points", "solution_steps"):
        assert frag in llm_mod.build_system_prompt("analyze"), frag
    sp = llm_mod.build_system_prompt("slice")
    for frag in ("只定位区域", "bbox", "bbox_status", "[x1,y1,x2,y2]"):
        assert frag in sp, frag
    assert "question_text" not in sp and "correct_answer" not in sp
    captured = []

    async def fake_fallback(messages, config, total_timeout, **kw):
        captured.append(messages)
        return json.dumps({"questions": [{"question_text": "1+1=?",
                                          "student_answer": "3"}]},
                          ensure_ascii=False), "x"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    img = tmp_path / "t.jpg"
    img.write_bytes(_img_bytes(100, 100))
    asyncio.run(llm_mod.vision_extract(
        str(img), config={"provider": "deepseek", "base_url": "x", "api_key": "k",
                          "vision_model": "deepseek-flash"}))
    user_text = json.dumps(captured[0], ensure_ascii=False)
    assert "从左往右读" not in user_text and "拼音声调" not in user_text
    assert "image_rotation" not in user_text


# ---------- 不自动摆正：上传不转图，方向检测已删 ----------


def test_upload_ignores_model_direction_keeps_image(monkeypatch):
    """上传：不转图。没 EXIF 的图方向标 unknown，歪了等审核页手动旋转。
    上传直接识别失败时留空文本卡片，不建分析任务。"""
    _clean(1)

    async def _fail(*a, **k):
        raise llm_mod.LLMError("单题识别失败：模型没返回可用内容")

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _fail)
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_fail)
    # 左半红右半蓝 200x100：不转图，原图还是 200x100、左半红
    im = Image.new("RGB", (200, 100), "blue")
    im.paste(Image.new("RGB", (100, 100), "red"), (0, 0))
    b = io.BytesIO()
    im.save(b, "JPEG")
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", b.getvalue(), "image/jpeg")})
    assert r.status_code == 200, r.text
    assert r.json()["sliced_count"] == 1 and r.json()["sliced_failed"] == 1
    q = r.json()["questions"][0]
    assert q["orientation_status"] == "unknown"
    assert q["original_sliced"] == 1 and q["needs_manual_crop"] == 0
    assert q["question_text"] == "" and q["correct_answer"] == ""
    assert q["recognition_status"] == "failed"
    assert client.get(f"/api/analysis/tasks?question_id={q['id']}").json() == []
    got = Image.open(appmod.UPLOAD_DIR / q["original_image"])
    assert got.size == (200, 100)
    assert got.getpixel((10, 50))[0] > 200  # 左边还是红
    assert got.getpixel((190, 50))[2] > 200  # 右边还是蓝


def test_crop_region_adds_margin_and_clamps(tmp_path):
    """后端裁剪校验：坐标夹到图内再验，裁剪加 3% 留白；过小仍拒绝。"""
    src = tmp_path / "w.jpg"
    Image.new("RGB", (1000, 1000), "white").save(src)
    dst = tmp_path / "c.jpg"
    assert appmod._crop_region(src, [100, 100, 200, 200], dst) is not None
    assert Image.open(dst).size == (212, 212)  # 每边扩 3%（6/1000）
    assert appmod._crop_region(src, [0, 0, 1000, 1000], dst) is not None
    assert Image.open(dst).size == (1000, 1000)  # 全框：留白夹到图边，不变
    assert appmod._crop_region(src, [900, 0, 200, 100], dst) is not None  # 越界夹取
    assert appmod._crop_region(src, [0, 0, 10, 10], dst) is None  # 区域过小


# ---------- Bug 1：老行回填 + 前端只认已切片 ----------
def _legacy_row(profile, original_image, sliced=0, analysis_status="success",
                correct_answer="", with_success_task=False):
    with appmod.conn() as c:
        cur = c.execute(
            """INSERT INTO questions (profile_id, subject, question_text,
                 student_answer, correct_answer, original_image, original_sliced,
                 needs_manual_crop, source_image, analysis_status,
                 recognition_status, collection_status)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (profile, "语文", "老题：选择题", "D", correct_answer,
             original_image, sliced, 0, "", analysis_status,
             "draft", "pending_collected"))
        qid = cur.lastrowid
        if with_success_task:
            c.execute("INSERT INTO ai_tasks (question_id, task_type, status)"
                      " VALUES (?, 'analysis', 'success')", (qid,))
        return qid


def test_legacy_whole_image_migrates_to_manual_crop(monkeypatch):
    """老行回填：original_image 是整张图、original_sliced=0 的行，
    整张图挪到 source_image、original_image 置空、标待人工切题、
    区域状态 failed；真正已切的行（sliced=1 或 *-crop.jpg）不动；
    文件已丢的行也置空、不显示假图。"""
    _clean(1)
    sub = appmod.UPLOAD_DIR / "1"
    sub.mkdir(exist_ok=True)
    whole = sub / "legacy-whole.jpg"
    whole.write_bytes(_img_bytes(200, 100))
    crop = sub / "old-abc-crop.jpg"
    crop.write_bytes(_img_bytes(100, 100))
    q1 = _legacy_row(1, "1/legacy-whole.jpg")
    q2 = _legacy_row(1, "1/old-abc-crop.jpg", sliced=0)
    q3 = _legacy_row(1, "1/old-def-crop.jpg", sliced=1)
    q4 = _legacy_row(1, "1/gone.jpg")
    appmod.init_db()
    g1 = client.get(f"/api/questions/{q1}?profile=1").json()
    assert g1["original_image"] == "" and g1["source_image"] == "1/legacy-whole.jpg"
    assert g1["needs_manual_crop"] == 1 and g1["bbox_status"] == "failed"
    g2 = client.get(f"/api/questions/{q2}?profile=1").json()
    assert g2["original_image"] == "1/old-abc-crop.jpg" and g2["needs_manual_crop"] == 0
    g3 = client.get(f"/api/questions/{q3}?profile=1").json()
    assert g3["original_image"] == "1/old-def-crop.jpg" and g3["bbox_status"] == "ok"
    g4 = client.get(f"/api/questions/{q4}?profile=1").json()
    assert g4["original_image"] == "" and g4["needs_manual_crop"] == 1


def test_legacy_analysis_status_no_longer_lies_success():
    """老行分析状态回填：没成功任务且答案为空的 success 行变 pending，
    不补建任务（第一步不提前建分析任务）；已有成功任务的行保持 success。"""
    _clean(1)
    q1 = _legacy_row(1, "", analysis_status="success", correct_answer="")
    q2 = _legacy_row(1, "", analysis_status="success", correct_answer="",
                     with_success_task=True)
    q3 = _legacy_row(1, "", analysis_status="success", correct_answer="B")
    appmod.init_db()
    assert client.get(f"/api/questions/{q1}?profile=1").json()["analysis_status"] == "pending"
    assert client.get(f"/api/analysis/tasks?question_id={q1}").json() == []
    assert client.get(f"/api/questions/{q2}?profile=1").json()["analysis_status"] == "success"
    assert client.get(f"/api/questions/{q3}?profile=1").json()["analysis_status"] == "success"


def test_frontend_single_image_only_when_sliced():
    """前端：单题原图只在 original_sliced=1 且 original_image 非空时显示；
    分析失败/重试入口还在；切题/人工框选入口已去掉。"""
    html = (appmod.BASE / "static" / "index.html").read_text(encoding="utf-8")
    assert "if(!q.original_image||!q.original_sliced) return ''" in html
    assert "function analysisHtml" in html and "function retryAnalysis" in html
    assert "重试分析" in html and "分析失败" in html
    assert "function answerHintHtml" in html and "初步答案不确定" in html
    assert "function cropHtml" in html
    assert "待切原图" in html and "待人工切题" in html


def test_re_recognize_legacy_whole_image_as_manual_crop(monkeypatch):
    """重识别老行：original_image 是整张图、sliced=0 的行按待切题处理，
    模型这次给了坐标就切出切片；没给坐标就变成待人工切题、原图置空。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    sub = appmod.UPLOAD_DIR / "1"
    sub.mkdir(exist_ok=True)
    (sub / "legacy2.jpg").write_bytes(_img_bytes(1000, 1000))
    q1 = _legacy_row(1, "1/legacy2.jpg")
    # init_db 已在导入时跑过一次；这里直接测重识别路径（不依赖迁移）
    async def _with_bbox(path, *a, **k):
        return {"questions": [{"question_text": "老题：选择题",
                              "student_answer": "D", "is_wrong": True,
                              "correct_answer": "B", "answer_status": "confident",
                              "bbox": [0, 0, 1000, 500], "bbox_status": "ok"}],
                "recognition_warnings": [], "ai_raw_json": "{}", "vision_model_used": "x"}

    monkeypatch.setattr(appmod.llm_mod, "vision_extract", _with_bbox)
    r = client.post(f"/api/questions/{q1}/re-recognize?profile=1")
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["original_image"].endswith("-crop.jpg")
    assert got["original_sliced"] == 1 and got["needs_manual_crop"] == 0
    assert got["source_image"] == "" and got["bbox_status"] == "ok"
    # 没给坐标：变待人工切题，整张图当切题源
    (sub / "legacy3.jpg").write_bytes(_img_bytes(1000, 1000))
    q2 = _legacy_row(1, "1/legacy3.jpg")

    async def _no_bbox(path, *a, **k):
        return {"questions": [{"question_text": "老题：选择题",
                              "student_answer": "D", "is_wrong": True}],
                "recognition_warnings": [], "ai_raw_json": "{}", "vision_model_used": "x"}

    monkeypatch.setattr(appmod.llm_mod, "vision_extract", _no_bbox)
    r = client.post(f"/api/questions/{q2}/re-recognize?profile=1")
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["original_image"] == "" and got["needs_manual_crop"] == 1
    assert got["source_image"] == "1/legacy3.jpg"


# ---------- 上传直接识别：识别失败留空文本卡片、不建任务；确认时建任务 ----------
def test_upload_failed_recognize_has_empty_text_and_no_task_confirm_creates_task(monkeypatch):
    """上传识别失败：卡片只有图、文本全空，不建分析任务；家长确认时
    （题目+答案在确认表单里给）才建任务，Worker 跑完补错因/知识点/步骤，
    确认记 confirmed_answer、答案 confident，不重复建任务。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)

    async def _fail(*a, **k):
        raise llm_mod.LLMError("单题识别失败：模型没返回可用内容")

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _fail)
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_fail)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "语文"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    assert r.status_code == 200, r.text
    assert r.json()["sliced_count"] == 1
    q = r.json()["questions"][0]
    assert q["question_text"] == "" and q["correct_answer"] == ""
    assert q["recognition_status"] == "failed" and q["original_sliced"] == 1
    assert client.get(f"/api/analysis/tasks?question_id={q['id']}").json() == []
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=1", json={
        "question_text": "选出读音正确的一项", "student_answer": "D",
        "correct_answer": "B", "knowledge_points": [], "solution_steps": []})
    assert r.status_code == 200, r.text
    assert r.json()["confirmed_answer"] == "B"
    assert r.json()["answer_status"] == "confident"
    assert len(client.get(f"/api/analysis/tasks?question_id={q['id']}").json()) == 1
    _drive_worker()
    got = _wait_for(q["id"], lambda g: g["analysis_status"] == "success")
    assert got["correct_answer"] == "B"
    assert got["error_reason"] == "去括号漏乘"
    assert got["solution_steps"] == ["2x+6=14", "2x=8", "x=4"]


def test_upload_recognize_failed_keeps_failed_card(monkeypatch):
    """识别失败：留 1 张 failed 卡（文本空），不建空题行之外的东西；
    crop-new 后端接口还在，可拿这张卡的原图框选出卡片。"""
    _clean(1)
    before = client.get("/api/questions?profile=1").json()

    async def _fail(*a, **k):
        raise llm_mod.LLMError("单题识别失败：模型没返回可用内容")

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _fail)
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_fail)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    assert r.status_code == 200, r.text
    assert len(r.json()["questions"]) == 1
    assert r.json()["sliced_count"] == 1 and r.json()["sliced_failed"] == 1
    assert r.json()["manual_crop_sources"] == []
    assert r.json()["questions"][0]["recognition_status"] == "failed"
    assert len(client.get("/api/questions?profile=1").json()) == len(before) + 1  # 只多失败卡
    # 人工框选切好后出卡片（后端接口留着）
    src = r.json()["questions"][0]["original_image"]
    r = client.post("/api/questions/crop-new", json={
        "profile": 1, "subject": "数学", "source_image": src,
        "bbox": [0, 0, 1000, 1000]})
    assert r.status_code == 200, r.text
    assert r.json()["original_image"].endswith("-crop.jpg")
    assert r.json()["original_sliced"] == 1 and r.json()["question_text"] == ""


def test_analysis_failure_visible_and_retryable(monkeypatch):
    """分析失败：题不丢，任务 3 次后 failed；重试接口把任务和题目状态
    都打回 pending，再跑 Worker 成功补上。任务在收录确认时建。"""
    _clean(1)

    async def _fail(*a, **k):
        raise llm_mod.LLMError("限流 429")

    async def _recognize_fail(*a, **k):
        raise llm_mod.LLMError("单题识别失败：模型没返回可用内容")

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fail)
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_fail)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _fail)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "语文"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    q = r.json()["questions"][0]
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=1", json={
        "question_text": "选出读音正确的一项", "student_answer": "D",
        "correct_answer": "B"})
    assert r.status_code == 200, r.text
    _drive_worker()
    got = _wait_for(q["id"], lambda g: g["analysis_status"] == "failed")
    assert got["correct_answer"] == "B"  # 确认时填的答案还在
    tasks = client.get(f"/api/analysis/tasks?question_id={q['id']}").json()
    assert tasks and tasks[0]["status"] == "failed" and tasks[0]["retry_count"] == 3
    r = client.post(f"/api/analysis/{tasks[0]['id']}/retry")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "pending" and r.json()["retry_count"] == 0
    assert client.get(f"/api/questions/{q['id']}?profile=1").json()["analysis_status"] == "pending"
    assert client.post(f"/api/analysis/{tasks[0]['id']}/retry").status_code == 400
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    _drive_worker()
    got = _wait_for(q["id"], lambda g: g["analysis_status"] == "success")
    assert got["error_reason"] == "去括号漏乘"


def test_confirm_keeps_is_wrong_unless_parent_changes_it(monkeypatch):
    """确认不再按答案字符串重算 is_wrong（2026-12-04 Tristan 定：程序不参与
    对错判断，只认 AI 的判 / 家长显式改的判）：家长不显式改判题，
    库里的判保留；家长显式传 is_wrong=false 才改成答对。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    r = client.post("/api/questions/manual",
                    json={"profile": 1, "subject": "数学", "question_text": "2+3=?",
                          "student_answer": "5", "correct_answer": "5"})
    qid = r.json()["id"]
    assert r.json()["is_wrong"] is None  # 手动录入不经过 AI，没判对错就是待判断
    r = client.post(f"/api/questions/{qid}/confirm?profile=1", json={
        "question_text": "2+3=?", "student_answer": "5", "correct_answer": "5"})
    assert r.status_code == 200, r.text
    assert r.json()["is_wrong"] is None  # 没显式改判，不按字符串重算
    assert r.json()["confirmed_answer"] == "5"
    r = client.post(f"/api/questions/{qid}/confirm?profile=1", json={
        "question_text": "2+3=?", "student_answer": "5", "correct_answer": "5",
        "is_wrong": False})
    assert r.status_code == 200, r.text
    assert r.json()["is_wrong"] is False  # 家长显式改判才生效


def test_empty_analysis_result_counts_as_failure(monkeypatch):
    """分析回全空字段（模型失败时 analyze_question 的兜底）不等同于成功：
    按失败走重试，3 次后标 failed，不谎称 success。"""
    _clean(1)

    async def _empty(*a, **k):
        return {"error_reason": "", "knowledge_points": [], "solution_steps": []}

    async def _recognize_fail(*a, **k):
        raise llm_mod.LLMError("单题识别失败：模型没返回可用内容")

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fail)
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_fail)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _empty)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "语文"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    q = r.json()["questions"][0]
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=1", json={
        "question_text": "选出读音正确的一项", "student_answer": "D",
        "correct_answer": "B"})
    assert r.status_code == 200, r.text
    _drive_worker()
    got = _wait_for(q["id"], lambda g: g["analysis_status"] == "failed")
    assert got["analysis_status"] == "failed"


# ---------- 答案状态默认值误报（2026-12-06 Tristan 定） ----------
def test_parse_answer_status_missing_with_answer_is_confident():
    """没给 answer_status、给了正确答案 → confident，不再默认 uncertain
    （整页 # 文本根本不带 answer_status，默认 uncertain 让每张卡都挂红字
    “初步答案不确定，请核对”，全对的也挂）。"""
    assert llm_mod._parse_answer_status(None, "x=4") == "confident"
    assert llm_mod._parse_answer_status("", "B") == "confident"
    assert llm_mod._parse_answer_status("bogus", "7") == "confident"


def test_parse_answer_status_missing_without_answer_stays_uncertain():
    """没给答案 → uncertain（卡上提示填答案）；AI 明确 uncertain 保留；
    confident 却没给答案降成 uncertain。"""
    assert llm_mod._parse_answer_status(None, "") == "uncertain"
    assert llm_mod._parse_answer_status(None, "   ") == "uncertain"
    assert llm_mod._parse_answer_status("uncertain", "x=4") == "uncertain"
    assert llm_mod._parse_answer_status("confident", "") == "uncertain"
    assert llm_mod._parse_answer_status("confident", "x=4") == "confident"


def test_normalize_recognize_item_paper_no_status():
    """整页 # 解析路：item 不带 answer_status（真实 # 文本就这样），
    有答案 → confident；没答案 → uncertain；没写答案 → not_applicable。"""
    base = {"question_text": "2(x+3)=14，x=?", "student_answer": "2x+3=14",
            "correct_answer": "x=4", "is_wrong": True, "options": [],
            "error_type": "待判断", "error_reason": "",
            "knowledge_points": [], "solution_steps": []}
    assert llm_mod._normalize_recognize_item(dict(base))["answer_status"] == "confident"
    assert llm_mod._normalize_recognize_item(
        dict(base, correct_answer=""))["answer_status"] == "uncertain"
    assert llm_mod._normalize_recognize_item(
        dict(base, student_answer=""))["answer_status"] == "not_applicable"
    assert llm_mod._normalize_recognize_item(
        dict(base, answer_status="uncertain"))["answer_status"] == "uncertain"
