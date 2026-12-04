"""收集导入线验收测试（最小可用线）：拍照 / PDF / Word 导入 → 两层确认 →
逐题分析（知识点候选匹配 + 错因固定分类）→ 进错题库 → 旧复习接口能跑。

新场次引擎、变式、知识点总结、打印、菜单重排、知识图谱导入不在本批验收范围。
"""
import asyncio
import io
import json
import os
import re
import sys
from datetime import date, timedelta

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
            c.execute("DELETE FROM question_knowledge_points WHERE question_id=?", (qid,))
            c.execute("DELETE FROM question_relations WHERE question_id=? OR related_question_id=?", (qid, qid))
            c.execute("DELETE FROM ai_tasks WHERE question_id=?", (qid,))
            c.execute("DELETE FROM review_hints WHERE question_id=?", (qid,))
            c.execute("DELETE FROM reviews WHERE question_id=?", (qid,))
            c.execute("DELETE FROM ai_qa WHERE question_id=?", (qid,))
            c.execute("DELETE FROM admin_reviews WHERE question_id=?", (qid,))
            c.execute("DELETE FROM attachments WHERE question_id=?", (qid,))
        c.execute("DELETE FROM questions WHERE variant_of IN (SELECT id FROM questions WHERE profile_id=?)", (profile,))
        c.execute("DELETE FROM questions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM review_sessions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM student_knowledge_stats WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM student_knowledge_summaries WHERE profile_id=?", (profile,))


def _img_bytes():
    b = io.BytesIO()
    # 随机噪声：切片 sha256 不撞共享测试库里的旧卡（去重会跳过重复切片），
    # 全框裁出来 1000x1000，过 _crop_region 像素边校验。
    Image.frombytes("RGB", (1000, 1000), os.urandom(1000 * 1000 * 3)).save(b, "JPEG")
    return b.getvalue()


def _pdf_bytes(n_pages=2):
    import pymupdf
    doc = pymupdf.open()
    for i in range(n_pages):
        page = doc.new_page()
        page.insert_text((72, 72), f"Question page {i + 1}", fontsize=14)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _docx_bytes(paras):
    from docx import Document
    d = Document()
    for p in paras:
        d.add_paragraph(p)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _drive_worker():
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


async def _page_slice(path, *a, **k):
    """旧切题 mock（留着给 docx 测试占位，上传已不再调它）。"""
    return {"regions": [{"bbox": [0, 0, 1000, 1000], "bbox_status": "ok"}],
            "recognition_warnings": [], "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}


def _recognize_fake(**fields):
    """单题识别 mock：一张图认出一道数学题（规范化后的单题字段）。"""
    out = {"question_text": "2(x+3)=14，x=?", "student_answer": "2x+3=14",
           "correct_answer": "x=4", "is_wrong": True,
           "options": [], "error_type": "计算操作错误", "error_reason": "计算时进位算错了",
           "knowledge_points": [], "answer_status": "confident",
           "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}
    out.update(fields)

    async def fake(*a, **k):
        return dict(out)
    return fake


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
    """Muse 审核通过（两道关里的 Muse 那道）。"""
    body = {"profile": profile, "action": "approve"}
    body.update(fields)
    r = client.post(f"/api/admin/review/{qid}/muse", json=body)
    assert r.status_code == 200, r.text
    return r.json()


# ---------- 收集：拍照 ----------
def test_photo_upload_one_image_one_recognized_draft(monkeypatch):
    """拍照上传：一张图就是一道题 → 1 张卡片，上传直接识别填文本；
    不建分析任务（确认时才建）。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fake())
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    assert r.status_code == 200, r.text
    ds = r.json()["questions"]
    assert len(ds) == 1
    assert ds[0]["recognition_status"] == "draft"
    assert ds[0]["collection_status"] == "pending_collected"
    assert ds[0]["analysis_status"] == "pending"
    assert ds[0]["original_image"].endswith(".jpg")
    assert ds[0]["question_text"] == "2(x+3)=14，x=?"
    assert ds[0]["correct_answer"] == "x=4"
    assert ds[0]["original_sliced"] == 1
    assert client.get(f"/api/analysis/tasks?question_id={ds[0]['id']}").json() == []


# ---------- 收集：PDF ----------
def test_pdf_upload_two_pages_two_drafts(monkeypatch):
    """PDF 上传：2 页各 1 道 → 2 张卡片，每页直接识别填文本，
    原图是各页的渲染图（一页一张）。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fake())
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.pdf", _pdf_bytes(2), "application/pdf")})
    assert r.status_code == 200, r.text
    ds = r.json()["questions"]
    assert len(ds) == 2
    assert all(d["question_text"] == "2(x+3)=14，x=?" for d in ds)
    assert ds[0]["original_image"] != ds[1]["original_image"]
    assert all(d["original_image"].endswith(".png") for d in ds)
    assert all(d["recognition_status"] == "draft" for d in ds)


def test_pdf_upload_caps_at_10_pages(monkeypatch):
    """PDF 超过 10 页只识别前 10 页，并提示截断。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fake())
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.pdf", _pdf_bytes(11), "application/pdf")})
    assert r.status_code == 200, r.text
    assert len(r.json()["questions"]) == 10
    assert any("10 页" in (w or "") for w in r.json().get("recognition_warnings") or [])


def test_pdf_upload_recognize_failed_keeps_failed_drafts(monkeypatch):
    """PDF 每页识别失败：每页仍留 1 张 failed 卡（不丢页图），卡上可重试识别。"""
    _clean(1)

    async def _fail(*a, **k):
        raise llm_mod.LLMError("单题识别失败：模型没返回可用内容")

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _fail)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.pdf", _pdf_bytes(2), "application/pdf")})
    assert r.status_code == 200, r.text
    ds = r.json()["questions"]
    assert len(ds) == 2
    assert all(d["recognition_status"] == "failed" for d in ds)
    assert all(d["question_text"] == "" for d in ds)
    assert all((appmod.UPLOAD_DIR / d["original_image"]).exists() for d in ds)


# ---------- 收集：Word ----------
def test_docx_upload_splits_by_question_number(monkeypatch):
    """Word 上传：按题号切题，3 道进库；不调视觉识别；答案空着等确认时补。"""
    _clean(1)

    async def _no_vision(*a, **k):
        raise AssertionError("Word 切题不调视觉识别")

    monkeypatch.setattr(appmod.llm_mod, "vision_extract", _no_vision)
    paras = ["1. 2(x+3)=14，x=?",
             "2. 3(x+1)=12，x=?",
             "   这是第二题的补充说明行",
             "3. 选出读音正确的一项"]
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.docx", _docx_bytes(paras),
                                   "application/vnd.openxmlformats-officedocument.wordprocessingml.document")})
    assert r.status_code == 200, r.text
    ds = r.json()["questions"]
    assert len(ds) == 3
    assert ds[0]["question_text"] == "2(x+3)=14，x=?"
    assert "补充说明行" in ds[1]["question_text"]
    assert ds[2]["question_text"] == "选出读音正确的一项"
    assert all(d["student_answer"] == "" and d["original_image"] == "" for d in ds)
    assert all(d["recognition_status"] == "draft" for d in ds)


def test_docx_upload_no_numbers_is_one_question(monkeypatch):
    """Word 没题号：整篇算一道；超过 30 块只取前 30 块（切分函数单测）。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fake())
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "语文"},
                    files={"file": ("t.docx", _docx_bytes(["选出读音正确的一项", "A. 拼音 B. 字形"]),
                                   "application/vnd.openxmlformats-officedocument.wordprocessingml.document")})
    assert r.status_code == 200, r.text
    assert len(r.json()["questions"]) == 1
    assert "选出读音正确的一项" in r.json()["questions"][0]["question_text"]
    paras = [f"{i}. 第{i}题" for i in range(1, 36)]
    assert len(appmod._split_docx_questions(paras)) == 30


def test_unsupported_upload_rejected():
    """不支持的文件：旧版 .doc 明确提示转 .docx；.txt 直接拒绝。"""
    _clean(1)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.doc", b"fake", "application/msword")})
    assert r.status_code == 400 and ".docx" in r.text
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.txt", b"hello", "text/plain")})
    assert r.status_code == 400


# ---------- 确认 → 分析 → 进库 ----------
def test_confirm_then_analysis_enters_bank(monkeypatch):
    """确认后进错题库：recognition_status=confirmed，建分析任务；
    Worker 跑完分析成功，答案/错因/知识点/步骤补齐。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fake())
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    q = r.json()["questions"][0]
    out = _confirm(q["id"])
    assert out["recognition_status"] == "confirmed"
    assert out["analysis_task"] is not None
    _drive_worker()
    got = _wait_for(q["id"], lambda g: g["analysis_status"] == "success")
    assert got["analysis_status"] == "success"
    assert got["correct_answer"] == "x=4" and got["error_reason"] == "计算时进位算错了"
    assert got["solution_steps"] == ["2x+6=14", "2x=8", "x=4"]
    bank = client.get("/api/questions?profile=1").json()
    assert any(b["id"] == q["id"] for b in bank)


def test_analysis_receives_grade_subject_candidates(monkeypatch):
    """知识点接入：Worker 调分析时传候选（年级+学科筛过）；
    初三候选里没有小学四年级才有的“小数运算”。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fake())
    seen = {}

    async def _cap(*a, **k):
        seen.update(k)
        return {"correct_answer": "x=4", "error_reason": "计算时进位算错了",
                "knowledge_points": ["去括号"], "solution_steps": ["2x+6=14"]}

    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _cap)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    q = r.json()["questions"][0]
    _confirm(q["id"])
    _drive_worker()
    cands = seen.get("candidate_kps") or []
    assert "去括号与分配律" in cands
    assert "小数运算" not in cands  # 小学四年级才有，不进初三候选
    # 候选只进 user 消息，不动 system 提示词
    assert "去括号与分配律" not in llm_mod.ANALYZE_SYSTEM_PROMPT


def test_analyze_user_message_carries_candidates(monkeypatch):
    """llm 层：candidate_kps 只拼进 user 消息，系统提示词一字不动。"""
    captured = []

    async def fake_call(model, messages, base_url, api_key, **kw):
        captured.append(messages)
        return json.dumps({"correct_answer": "B", "error_reason": "计算错了",
                           "knowledge_points": ["去括号"], "solution_steps": ["一"]},
                          ensure_ascii=False)

    monkeypatch.setattr(llm_mod, "_call", fake_call)
    out = asyncio.run(llm_mod.analyze_question(
        "题", "D", subject="数学", grade="初三",
        config={"provider": "deepseek", "base_url": "x", "api_key": "k",
                "text_model": "deepseek-chat"},
        candidate_kps=["去括号与分配律", "解一元一次方程"]))
    blob = json.dumps(captured, ensure_ascii=False)
    assert "去括号与分配律" in blob
    assert out["knowledge_points"] == ["去括号"]


def test_kp_matched_and_unmatched_states(monkeypatch):
    """匹配状态：标准名 → matched（链上标准库，主 1 辅 ≤2）；
    编不出来的名 → unmatched（自由文字保留，允许自定义），进待归类列表。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fake())
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    q1, q2 = r.json()["questions"][0], None
    # 第二道：拍照 mock 只回一道，手动再建一道编不上名的
    r2 = client.post("/api/questions/manual",
                     json={"profile": 1, "subject": "数学", "question_text": "编不上名的题",
                           "student_answer": "错解", "correct_answer": "正解"})
    q2 = r2.json()
    _confirm(q1["id"])  # 知识点 去括号 → 标准库有
    _confirm(q2["id"], question_text="编不上名的题", knowledge_points=["自创知识点名"])
    _drive_worker()
    g1 = _wait_for(q1["id"], lambda g: g["analysis_status"] == "success")
    g2 = _wait_for(q2["id"], lambda g: g["analysis_status"] == "success")
    assert g1["kp_match_status"] == "matched"
    links = client.get(f"/api/questions/{q1['id']}/knowledge-points",
                       params={"profile": 1}).json()["knowledge_points"]
    assert links[0]["id"] == "math-alg-distributive" and links[0]["is_primary"] == 1
    assert g2["kp_match_status"] == "unmatched"
    assert g2["knowledge_points"] == ["自创知识点名"]  # 自由文字保留
    un = client.get("/api/knowledge-points/unclassified", params={"profile": 1}).json()
    assert any(u["id"] == q2["id"] for u in un)
    assert all(u["id"] != q1["id"] for u in un)


def test_error_classification_fixed_7_and_manual_wins(monkeypatch):
    """错因 10 类 + 待判断：AI 错因“计算时进位算错了”→ 计算操作错误；
    对不上关键词 → 待判断；家长确认时填了主错因，分析不覆盖（人工优先），
    但 AI 原始判断仍存 ai_error_type 备查。"""
    assert appmod.ERROR_TYPES == ("概念不清", "公式规则不熟", "知识点遗漏", "方法不会",
                                  "知识迁移困难", "审题理解错误", "思路判断错误",
                                  "计算操作错误", "书写表达错误", "注意检查不足", "待判断")
    assert appmod._classify_error_type("计算时进位算错了") == "计算操作错误"
    assert appmod._classify_error_type("完全看不出哪里错") == "待判断"
    assert appmod._classify_error_type("概念没弄懂") == "概念不清"
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fake())
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    q = r.json()["questions"][0]
    _confirm(q["id"], error_type="审题理解错误")  # 家长确认时改主错因
    _drive_worker()
    got = _wait_for(q["id"], lambda g: g["analysis_status"] == "success")
    assert got["error_type"] == "审题理解错误"  # 人工优先，分析不覆盖
    assert got["ai_error_type"] == "计算操作错误"  # AI 原始判断保留
    assert got["error_type_manual"] == 1
    # 不在清单里的错因不 400 拦入库，归待判断、原文另存 error_reason；
    # 次错因没主错因拒绝；次错因和主错因相同归空
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=1", json={
        "question_text": "2(x+3)=14，x=?", "correct_answer": "x=4",
        "error_type": "公式记错了"})
    assert r.status_code == 200, r.text
    assert r.json()["error_type"] == "待判断"
    r = client.put(f"/api/questions/{q['id']}?profile=1",
                   json={"error_type": "计算操作错误", "error_type_secondary": "计算操作错误"})
    assert r.status_code == 200, r.text
    assert r.json()["error_type_secondary"] == ""
    r = client.put(f"/api/questions/{q['id']}?profile=1",
                   json={"error_type_secondary": "注意检查不足"})
    assert r.status_code == 200, r.text
    assert r.json()["error_type_secondary"] == "注意检查不足"
    # 错题库按错因筛选
    lst = client.get("/api/questions?profile=1&error_type=计算操作错误").json()
    assert any(x["id"] == q["id"] for x in lst)
    assert client.get("/api/questions?profile=1&error_type=概念不清").json() == []


def test_manual_link_grade_check(monkeypatch):
    """手动归类校验：ID 要存在、科目要对、年级要适用；
    小学四年级才有的“小数运算”不能链到初三题上。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fake())
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    q = r.json()["questions"][0]
    _confirm(q["id"], knowledge_points=[])
    r = client.post(f"/api/questions/{q['id']}/knowledge-points?profile=1",
                    json={"knowledge_point_ids": ["math-num-decimal"]})
    assert r.status_code == 400  # 小数运算只适用小学四年级，初三不能链
    r = client.post(f"/api/questions/{q['id']}/knowledge-points?profile=1",
                    json={"knowledge_point_ids": ["math-alg-distributive"]})
    assert r.status_code == 200, r.text
    got = client.get(f"/api/questions/{q['id']}?profile=1").json()
    assert got["kp_match_status"] == "matched" and got["kp_manual"] == 1


def test_library_meta_records_source_version():
    """知识点库来源许可和数据版本记在系统里（阶段三 seed-3：已导 634 点、906 条先修边）。"""
    meta = client.get("/api/knowledge-points/library/meta").json()
    assert meta["version"] == "seed-3"
    assert meta["phase"] == "3"
    assert meta["target_points"] == "634"
    assert "35" in meta["source"]
    assert "CC BY-NC" in meta["license"]


# ---------- 老库升级 ----------
def test_old_db_upgrades_without_crash(tmp_path):
    """旧库升级回归：bbbf555c 时代的库（没有本批新列）启动时必须能迁移成功，
    不能因为 SCHEMA 里的新列索引先跑而报 no such column 起不来。
    用子进程全新解释器 import app（模块级跑 init_db），断言退出 0 且新列/索引都在。"""
    import sqlite3
    import subprocess
    db = tmp_path / "old.db"
    c = sqlite3.connect(db)
    c.executescript("""
CREATE TABLE questions (id INTEGER PRIMARY KEY AUTOINCREMENT, profile_id INTEGER NOT NULL,
  subject TEXT NOT NULL DEFAULT '', question_text TEXT NOT NULL DEFAULT '',
  student_answer TEXT DEFAULT '', correct_answer TEXT DEFAULT '',
  observed_error TEXT DEFAULT '', error_reason TEXT DEFAULT '',
  knowledge_points TEXT DEFAULT '[]', solution_steps TEXT DEFAULT '[]',
  original_image TEXT DEFAULT '',
  recognition_status TEXT NOT NULL DEFAULT 'draft',
  confidence TEXT DEFAULT 'low',
  difficulty TEXT NOT NULL DEFAULT 'normal',
  interval_stage INTEGER NOT NULL DEFAULT 0, next_review_date TEXT DEFAULT '',
  mastery_status TEXT NOT NULL DEFAULT 'learning',
  wrong_count INTEGER NOT NULL DEFAULT 0, correct_count INTEGER NOT NULL DEFAULT 0,
  is_wrong INTEGER NOT NULL DEFAULT 1, variant_generated INTEGER NOT NULL DEFAULT 0,
  variant_of INTEGER, is_variant INTEGER NOT NULL DEFAULT 0,
  needs_review INTEGER NOT NULL DEFAULT 0, reviewed_at TEXT DEFAULT '',
  ai_raw_json TEXT DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')));
CREATE TABLE reviews (id INTEGER PRIMARY KEY AUTOINCREMENT,
  question_id INTEGER NOT NULL, profile_id INTEGER NOT NULL,
  review_date TEXT NOT NULL, result TEXT NOT NULL,
  duration_seconds INTEGER NOT NULL DEFAULT 0, answer_note TEXT DEFAULT '',
  idempotency_key TEXT UNIQUE);
CREATE TABLE profiles (id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL, grade TEXT NOT NULL, daily_limit INTEGER NOT NULL DEFAULT 5);
INSERT INTO questions (profile_id, subject, question_text, correct_answer)
  VALUES (1, '数学', '老题：2(x+3)=14，x=?', 'x=4');
""")
    c.commit()
    c.close()
    env = dict(os.environ)
    env["WQ_DB"] = str(db)
    code = ("import app; "
            "c = app.conn(); "
            "cols = [r[1] for r in c.execute(\"PRAGMA table_info(questions)\")]; "
            "assert 'review_status' in cols and 'deleted_at' in cols and 'error_type' in cols; "
            "idx = [r[0] for r in c.execute(\"SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_questions%'\")]; "
            "assert 'idx_questions_profile_status' in idx and 'idx_questions_review_due' in idx; "
            "print('old-db upgrade OK, questions:', c.execute('SELECT COUNT(*) FROM questions').fetchone()[0])")
    r = subprocess.run([sys.executable, "-c", code],
                       cwd=os.path.dirname(os.path.dirname(__file__)),
                       env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-800:]
    assert "old-db upgrade OK, questions: 1" in r.stdout


# ---------- 进错题库 → 每天复习能跑（现有接口） ----------
def test_bank_and_daily_review_run(monkeypatch):
    """最小可用复习：进库的题出现在 /api/today；旧 /api/reviews 答对推进一档，
    （不限量不限时，到期题全返回）。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fake())
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.jpg", _img_bytes(), "image/jpeg")})
    q = r.json()["questions"][0]
    _confirm(q["id"])
    _muse_approve(q["id"])
    _drive_worker()
    _wait_for(q["id"], lambda g: g["analysis_status"] == "success")
    today = client.get("/api/today?profile=1").json()
    assert any(t["id"] == q["id"] for t in today["questions"])
    r = client.post("/api/reviews", json={"question_id": q["id"], "profile": 1,
                                          "result": "correct", "idempotency_key": "mvp-1"})
    assert r.status_code == 200, r.text
    got = client.get(f"/api/questions/{q['id']}?profile=1").json()
    assert got["interval_stage"] == 1
    assert got["next_review_date"] == (date.today() + timedelta(days=appmod.INTERVALS[1])).isoformat()
