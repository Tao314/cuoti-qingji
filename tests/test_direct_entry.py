"""直接录入两条线验收（2026-12-03 Tristan 定）：
- 单题：POST /api/questions/direct-entry，一张单题图 → AI 直接读图
  （recognize key），一次返回/入库题目、孩子答案、判对错、正确答案、
  错因分析（主+次）、知识点、正确步骤；不切图、不预处理、不人工框选。
- 整页：POST /api/questions/paper-entry，一张整页试卷图 → AI 直接读整页
  （paper key，两段式：任务说明放 ai_prompt_configs 设置页可改，输出格式
  放代码 OUTPUT_FORMATS 固定只读），一次认出所有题目，认出几道录几道。
- 两条线都进待确认（draft / pending_collected），家长确认后才正式入库；
  识别失败留 failed 卡可重试；没做题判“没做”不算错。
_llm 层全部 mock，不联网、不用真 Key。
"""
import asyncio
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


def _img_bytes():
    b = io.BytesIO()
    Image.frombytes("RGB", (1000, 1000), os.urandom(1000 * 1000 * 3)).save(b, "JPEG")
    return b.getvalue()


def _single_item(**over):
    item = {"question_text": "第一题：2(x+3)=14，x=?", "student_answer": "2x+3=14",
            "correct_answer": "x=4", "is_wrong": True,
            "options": ["A. x=3", "B. x=4", "C. x=5"],
            "error_type": "计算操作错误", "error_type_secondary": "注意检查不足",
            "error_reason": "去括号漏乘 3，计算时进位算错了",
            "knowledge_points": ["去括号", "分数运算"],
            "solution_steps": ["2x+6=14", "2x=8", "x=4"],
            "answer_status": "confident",
            "ai_raw_json": "{}", "vision_model_used": "x"}
    item.update(over)
    return item


def _recognize_ok(*a, **k):
    async def _f(*a, **k):
        return _single_item()
    return _f


def _paper_ok(*a, **k):
    async def _f(*a, **k):
        return {"questions": [
            _single_item(),
            _single_item(question_text="第二题：3+4=?", student_answer="",
                         correct_answer="7", is_wrong=True,
                         options=["A. 6", "B. 7"], error_type="待判断",
                         error_type_secondary="", error_reason="",
                         knowledge_points=["分数运算"],
                         solution_steps=["3+4=7"], answer_status="not_applicable"),
        ], "recognition_warnings": [], "ai_raw_json": "{}",
            "vision_model_used": "x"}
    return _f


async def _recognize_fail(*a, **k):
    raise llm_mod.LLMError("单题识别失败：模型没返回可用内容")


async def _paper_fail(*a, **k):
    raise llm_mod.LLMError("整页识别失败：模型没返回可用内容")


def _post_direct(data, subject="数学"):
    return client.post("/api/questions/direct-entry", data={"profile": 1, "subject": subject},
                       files={"file": ("t.jpg", data, "image/jpeg")})


def _post_paper(data, subject="数学"):
    return client.post("/api/questions/paper-entry", data={"profile": 1, "subject": subject},
                       files={"file": ("t.jpg", data, "image/jpeg")})


# ---------- 单题直接录入 ----------
def test_direct_entry_success_full_analysis(monkeypatch):
    """单题成功：一次返回/入库题目+答案+判对错+正确答案+错因分析（主+次）+
    知识点+步骤；进待确认，不进今日复习、不建分析任务；整张图就是单题原图。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_ok())
    data = _img_bytes()
    r = _post_direct(data)
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["questions"]) == 1
    q = body["questions"][0]
    assert q["question_text"] == "第一题：2(x+3)=14，x=?"
    assert q["student_answer"] == "2x+3=14" and q["correct_answer"] == "x=4"
    assert q["options"] == ["A. x=3", "B. x=4", "C. x=5"]
    assert q["is_wrong"] is True and body["correctness"] == "wrong"
    assert q["error_type"] == "计算操作错误" and q["error_type_secondary"] == "注意检查不足"
    assert q["error_reason"] == "去括号漏乘 3，计算时进位算错了"
    # 知识点只留能匹配上标准库的名字（别名“去括号”归到标准名），1 主最多 2 辅
    assert q["knowledge_points"] == ["去括号与分配律", "分数运算"]
    assert q["solution_steps"] == ["2x+6=14", "2x=8", "x=4"]
    assert body["analysis"] == {"error_type": "计算操作错误", "error_type_secondary": "注意检查不足",
                                "error_reason": "去括号漏乘 3，计算时进位算错了",
                                "knowledge_points": ["去括号与分配律", "分数运算"],
                                "solution_steps": ["2x+6=14", "2x=8", "x=4"]}
    assert q["recognition_status"] == "draft"
    assert q["collection_status"] == "pending_collected"
    assert q["original_image"] and q["original_image"].endswith(".jpg")
    assert q["original_sliced"] == 1 and q["needs_manual_crop"] == 0
    assert (appmod.UPLOAD_DIR / q["original_image"]).exists()
    assert client.get(f"/api/analysis/tasks?question_id={q['id']}").json() == []
    today = client.get("/api/today?profile=1").json()
    assert all(t["id"] != q["id"] for t in today["questions"])  # 待确认，不进复习
    queue = client.get("/api/admin/review-queue?profile=1").json()
    assert [x for x in queue if x["id"] == q["id"]][0]["review_reason"] == "待家长确认"


def test_direct_entry_failed_keeps_card_retryable(monkeypatch):
    """单题识别失败：200 + failed 卡（文本空、分析空、correctness 空），
    卡上有单题原图，点“识别错题”可重试填上，不建空题。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fail)
    r = _post_direct(_img_bytes())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["recognition_status"] == "failed"
    assert len(body["questions"]) == 1
    q = body["questions"][0]
    assert q["question_text"] == "" and q["correctness"] == ""
    assert body["analysis"] == {"error_type": "", "error_type_secondary": "",
                                "error_reason": "", "knowledge_points": [],
                                "solution_steps": []}
    assert q["original_image"] and (appmod.UPLOAD_DIR / q["original_image"]).exists()
    assert body["recognition_warnings"], body
    # 重试：卡上的 /recognize 用同一张原图再认一次，填上文本
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_ok())
    r = client.post(f"/api/questions/{q['id']}/recognize?profile=1")
    assert r.status_code == 200, r.text
    assert r.json()["question_text"] == "第一题：2(x+3)=14，x=?"
    assert r.json()["recognition_status"] == "draft"


def test_direct_entry_not_done_is_not_wrong(monkeypatch):
    """没做题：孩子答案空着，模型判 is_wrong=true 就原样保留（程序不改判）；
    correctness=not_done（没写答案=没做），answer_status=not_applicable。"""
    _clean(1)

    async def _not_done(*a, **k):
        return _single_item(student_answer="", is_wrong=True,
                            answer_status="confident")
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _not_done)
    r = _post_direct(_img_bytes())
    assert r.status_code == 200, r.text
    q = r.json()["questions"][0]
    assert q["student_answer"] == "" and q["is_wrong"] is True
    assert r.json()["correctness"] == "not_done"
    assert q["answer_status"] == "not_applicable"


def test_direct_entry_format_rules(monkeypatch):
    """格式校验（llm 规范化 + _apply 双层）：错因不在清单里尽量映射最接近的
    （错因文字“进位算错了”→ 计算操作错误），映射不了才归待判断；
    次错因和主错因相同/不在清单里留空；步骤最多 3 步、知识点最多 3 个。"""
    _clean(1)

    async def _bad(*a, **k):
        return _single_item(error_type="瞎编的错因", error_type_secondary="计算操作错误",
                            knowledge_points=["去括号", "分数运算", "比与比例", "多余的第四个"],
                            solution_steps=["s1", "s2", "s3", "s4"])
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _bad)
    r = _post_direct(_img_bytes())
    assert r.status_code == 200, r.text
    q = r.json()["questions"][0]
    assert q["error_type"] == "计算操作错误"  # AI 给的错因名不在清单里，按错因文字映射最接近的
    assert q["error_type_secondary"] == ""  # 次错因和映射后的主错因相同，留空
    assert q["knowledge_points"] == ["去括号与分配律", "分数运算", "比与比例"]
    assert q["solution_steps"] == ["s1", "s2", "s3"]


def test_recognize_card_normalizes_secondary_and_steps(monkeypatch):
    """llm 层直接验：vision_recognize_card 走 recognize key，次错因=主错因
    归空、步骤最多 3 步、没写答案 answer_status=not_applicable。"""
    captured = []

    async def fake_fallback(messages, config, total_timeout, **kw):
        captured.append(messages)
        return json.dumps({
            "question_text": "2+3=?", "student_answer": "", "correct_answer": "5",
            "is_wrong": True, "error_type": "计算操作错误", "error_type_secondary": "计算操作错误",
            "error_reason": "", "knowledge_points": ["去括号"],
            "solution_steps": ["a", "b", "c", "d"],
            "answer_status": "confident"}, ensure_ascii=False), "x"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    import tempfile
    from pathlib import Path
    img = Path(tempfile.mkdtemp()) / "t.jpg"
    img.write_bytes(_img_bytes())
    out = asyncio.run(llm_mod.vision_recognize_card(
        str(img), subject="数学", grade="初三",
        config={"provider": "deepseek", "base_url": "x", "api_key": "k",
                "vision_model": "deepseek-flash"}))
    assert out["error_type_secondary"] == ""  # 和主错因相同，留空
    assert out["solution_steps"] == ["a", "b", "c"]
    assert out["answer_status"] == "not_applicable"  # 没写答案
    system = captured[0][0]["content"]
    assert "只认印的字" in system and "error_type_secondary" in system
    assert "solution_steps" in system


def test_direct_entry_duplicate_and_rejects(monkeypatch):
    """同一张图重复传：第二次只回已有的卡，不重复建卡；非图片/错科目 400。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_ok())
    data = _img_bytes()
    r1 = _post_direct(data)
    assert r1.status_code == 200, r1.text
    n1 = len(client.get("/api/questions?profile=1").json())
    r2 = _post_direct(data)
    assert r2.status_code == 200, r2.text
    assert r2.json()["duplicates"] == 1
    assert len(r2.json()["questions"]) == 1
    assert r2.json()["questions"][0]["id"] == r1.json()["questions"][0]["id"]
    assert len(client.get("/api/questions?profile=1").json()) == n1
    r = client.post("/api/questions/direct-entry", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.pdf", b"%PDF", "application/pdf")})
    assert r.status_code == 400
    r = client.post("/api/questions/direct-entry", data={"profile": 1, "subject": "不存在的科目"},
                    files={"file": ("t.jpg", data, "image/jpeg")})
    assert r.status_code == 400


def test_direct_entry_confirm_can_edit_analysis(monkeypatch):
    """家长确认时能看到分析、能改：改次错因/步骤/错因文字，确认后正式入库，
    改的值落库，collection_status=collected。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_ok())
    q = _post_direct(_img_bytes()).json()["questions"][0]
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=1", json={
        "question_text": "第一题：2(x+3)=14，x=?", "student_answer": "2x+3=14",
        "correct_answer": "x=4", "error_type": "计算操作错误",
        "error_type_secondary": "审题理解错误", "error_reason": "家长改的错因",
        "knowledge_points": ["去括号与分配律"],
        "solution_steps": ["家长改的步骤一", "家长改的步骤二"]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["collection_status"] == "collected"
    assert out["error_type_secondary"] == "审题理解错误"
    assert out["error_reason"] == "家长改的错因"
    assert out["solution_steps"] == ["家长改的步骤一", "家长改的步骤二"]


# ---------- 整页试卷录入 ----------
def test_paper_entry_success_multi(monkeypatch):
    """整页成功：一次认出 2 道，认出几道录几道；每道都有判对错+分析+步骤；
    都进待确认；整页图不存作原图（original_image 留空），只记 source_image
    作去重锚点；每道已建分析任务（视觉只做轻识别，分析 Worker 文本另补）。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper", _paper_ok())
    r = _post_paper(_img_bytes())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["recognized_count"] == 2 and body["sliced_count"] == 0
    assert body["manual_crop_sources"] == []
    assert body["recognition_status"] == "draft"
    qs = body["questions"]
    assert len(qs) == 2
    q1, q2 = qs
    assert q1["question_text"] == "第一题：2(x+3)=14，x=?"
    assert q1["is_wrong"] is True and q1["correctness"] == "wrong"
    assert q1["error_type"] == "计算操作错误" and q1["error_type_secondary"] == "注意检查不足"
    assert q1["knowledge_points"] == ["去括号与分配律", "分数运算"]
    assert q1["solution_steps"] == ["2x+6=14", "2x=8", "x=4"]
    assert q2["question_text"] == "第二题：3+4=?"
    assert q2["student_answer"] == "" and q2["is_wrong"] is True  # 只认 AI 的判，程序不拿“没写答案”改判
    assert q2["correctness"] == "not_done"
    assert q2["answer_status"] == "not_applicable"
    assert q2["knowledge_points"] == ["分数运算"]
    assert q2["solution_steps"] == ["3+4=7"]
    for q in qs:
        assert q["recognition_status"] == "draft"
        assert q["collection_status"] == "pending_collected"
        assert q["needs_manual_crop"] == 0
    assert q1["original_image"] == "" and q2["original_image"] == ""  # 整页图不存作原图
    assert q1["original_sliced"] == 0 and q2["original_sliced"] == 0
    assert q1["source_image"] == q2["source_image"]  # 同一张整页图，只作去重锚点
    assert (appmod.UPLOAD_DIR / q1["source_image"]).exists()
    assert q1["figure_images"] == [] and q2["figure_images"] == []  # mock 没给配图区域
    with appmod.conn() as c:
        for q in qs:
            assert c.execute("SELECT COUNT(*) FROM ai_tasks WHERE question_id=? AND task_type='analysis'",
                             (q["id"],)).fetchone()[0] == 1
    today = client.get("/api/today?profile=1").json()
    assert all(t["id"] not in (q1["id"], q2["id"]) for t in today["questions"])


def test_paper_entry_failed_keeps_one_card_and_reupload_retries(monkeypatch):
    """整页识别失败：200 + 只留 1 张 failed 卡（整页图在）；重传同一张图
    再认一次（失败卡不算重复），这次认出 2 道。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper", _paper_fail)
    data = _img_bytes()
    r = _post_paper(data)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["recognition_status"] == "failed"
    assert body["recognized_count"] == 0 and len(body["questions"]) == 1
    q = body["questions"][0]
    assert q["question_text"] == "" and q["correctness"] == ""
    assert (appmod.UPLOAD_DIR / q["original_image"]).exists()
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper", _paper_ok())
    r = _post_paper(data)
    assert r.status_code == 200, r.text
    assert r.json()["recognition_status"] == "draft"
    assert r.json()["recognized_count"] == 2
    # 失败卡还在库里（1 张）+ 新认出的 2 道，共 3 行
    assert len(client.get("/api/questions?profile=1").json()) == 3


def test_paper_entry_duplicate_and_rejects(monkeypatch):
    """同一张试卷重复传：第二次回已有的 2 道，不重复建卡；非图片 400。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper", _paper_ok())
    data = _img_bytes()
    r1 = _post_paper(data)
    assert r1.status_code == 200, r1.text
    n1 = len(client.get("/api/questions?profile=1").json())
    r2 = _post_paper(data)
    assert r2.status_code == 200, r2.text
    assert r2.json()["duplicates"] == 2
    assert len(r2.json()["questions"]) == 2
    assert {q["id"] for q in r2.json()["questions"]} == \
        {q["id"] for q in r1.json()["questions"]}
    assert len(client.get("/api/questions?profile=1").json()) == n1
    r = client.post("/api/questions/paper-entry", data={"profile": 1, "subject": "数学"},
                    files={"file": ("t.txt", b"hello", "text/plain")})
    assert r.status_code == 400


def test_paper_entry_confirm_one_row_only(monkeypatch):
    """整页录入的每道逐道确认：确认第 1 道只收录第 1 道，第 2 道仍待确认。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper", _paper_ok())
    qs = _post_paper(_img_bytes()).json()["questions"]
    r = client.post(f"/api/questions/{qs[0]['id']}/confirm?profile=1", json={
        "question_text": qs[0]["question_text"], "student_answer": "2x+3=14",
        "correct_answer": "x=4", "error_type": "计算操作错误",
        "error_type_secondary": "注意检查不足",
        "solution_steps": ["2x+6=14", "2x=8", "x=4"]})
    assert r.status_code == 200, r.text
    assert r.json()["collection_status"] == "collected"
    assert r.json()["solution_steps"] == ["2x+6=14", "2x=8", "x=4"]
    got2 = client.get(f"/api/questions/{qs[1]['id']}?profile=1").json()
    assert got2["collection_status"] == "pending_collected"


# ---------- 整页提示词：同一套两段式 ----------
def test_paper_prompt_two_part_mechanism(monkeypatch):
    """paper 提示词走同一套两段式：任务说明在 ai_prompt_configs（设置页可改、
    可恢复默认），输出格式在代码 OUTPUT_FORMATS（固定只读，前端覆盖不认）。"""
    stages = {s["prompt_key"]: s for s in client.get("/api/prompts").json()["stages"]}
    assert "paper" in stages, stages.keys()
    s = stages["paper"]
    assert "所有题目" in s["task_instruction"]
    assert "不编造" in s["task_instruction"] and "错因预选" in s["task_instruction"]
    assert "不关联知识点" in s["task_instruction"]
    assert s["format_prompt"].startswith("以下输出格式为固定约束，优先级高于上面的任务说明")
    for f in ("question_text", "student_answer", "correct_answer", "is_wrong",
              "options", "error_type", "error_type_secondary", "error_reason",
              "knowledge_points", "solution_steps", "answer_status"):
        assert f in s["format_prompt"], f
    assert "figure_bbox" in s["format_prompt"]  # 只要题目自己的配图区域
    # 格式里只有 figure_bbox 这一个带 bbox 的字段，没有题目区域字段
    assert s["format_prompt"].count("bbox") == s["format_prompt"].count("figure_bbox")
    assert s["task_instruction"] == s["default_instruction"]
    assert s["task_instruction"] == llm_mod.PAPER_TASK_PROMPT
    assert s["format_prompt"] == llm_mod.PAPER_FORMAT_PROMPT
    # 家长改任务说明：改完只动任务段，格式段不动；恢复默认回得来
    new_task = "测试改的整页识别任务说明：认出所有题目，错因不猜。"
    r = client.put("/api/prompts/paper", json={"task_instruction": new_task})
    assert r.status_code == 200, r.text
    stages = {x["prompt_key"]: x for x in client.get("/api/prompts").json()["stages"]}
    assert stages["paper"]["task_instruction"] == new_task
    assert stages["paper"]["is_custom"] is True
    assert stages["paper"]["format_prompt"] == llm_mod.PAPER_FORMAT_PROMPT
    r = client.post("/api/prompts/paper/restore")
    assert r.status_code == 200, r.text
    stages = {x["prompt_key"]: x for x in client.get("/api/prompts").json()["stages"]}
    assert stages["paper"]["task_instruction"] == llm_mod.PAPER_TASK_PROMPT
    assert stages["paper"]["is_custom"] is False


def test_paper_llm_uses_paper_key(monkeypatch):
    """vision_recognize_paper 走 build_system_prompt("paper")，不走单题/
    切题/整图识别的 key；逐题规范化复用单题同一套校验。"""
    captured = []

    async def fake_fallback(messages, config, total_timeout, **kw):
        captured.append(messages)
        return json.dumps({"questions": [
            {"question_text": "第一题：2+3=?", "student_answer": "6", "correct_answer": "5",
             "is_wrong": True, "options": ["A. 4", "B. 5"],
             "error_type": "瞎编的错因", "error_type_secondary": "计算操作错误",
             "error_reason": "算错了", "knowledge_points": ["去括号"],
             "solution_steps": ["a", "b", "c", "d"], "answer_status": "confident"},
            {"question_text": "", "student_answer": "", "correct_answer": ""},
        ]}, ensure_ascii=False), "x"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    import tempfile
    from pathlib import Path
    img = Path(tempfile.mkdtemp()) / "t.jpg"
    img.write_bytes(_img_bytes())
    out = asyncio.run(llm_mod.vision_recognize_paper(
        str(img), subject="数学", grade="初三",
        config={"provider": "deepseek", "base_url": "x", "api_key": "k",
                "vision_model": "deepseek-flash"},
        candidate_kps=["去括号与分配律"]))
    assert len(out["questions"]) == 1  # 双空的题丢掉，认出几道回几道
    item = out["questions"][0]
    assert item["error_type"] == "待判断"  # 不在固定值里，不猜
    assert item["error_type_secondary"] == "计算操作错误"  # 合法且与主错因不同，保留
    assert item["solution_steps"] == ["a", "b", "c"]
    system = captured[0][0]["content"]
    assert "所有题目" in system and "figure_bbox" in system
    # paper 也预选错因：任务说明段带当前清单，格式段只禁错因文字/知识点/步骤
    assert "不要输出 error_reason" in system
    assert "错因分类清单" in system
    assert system.count("bbox") == system.count("figure_bbox")  # 只有配图区域，没有题目区域


# ---------- 前端：两个入口在，切图流程不动 ----------
def test_frontend_direct_and_paper_entries():
    html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                             "static/index.html"), encoding="utf-8").read()
    for frag in ("直接录入", "试卷录入", "btn-direct-entry", "btn-paper-entry",
                 "direct-photo", "paper-photo", "function directEntry",
                 "function paperEntry", "/api/questions/direct-entry",
                 "/api/questions/paper-entry",
                 "补充配图", "框选配图", "function uploadFigure",
                 "function toggleFigureCrop", "function figureCropSave",
                 "拍照录入", "btn-camera", "camera-photo",
                 "function cameraPhoto", "function cameraUpload", "function isMobile"):
        assert frag in html, f"missing frontend fragment: {frag}"
    # 切图流程原样不动：框选/切题卡片/待切标签还在
    for frag in ("function cropHtml", "function cropSave", "function cropNewSave",
                 "待人工切题", "切题卡片", "框选"):
        assert frag in html, f"slice flow fragment missing: {frag}"
    # 确认表单本就能看/改分析：主错因、次错因、正确步骤字段在
    for frag in ("d-et-", "d-et2-", "d-steps-"):
        assert frag in html, f"missing confirm analysis fragment: {frag}"


# ---------- 整页上限 50 道 + 截断抢救（llm 层） ----------
def _paper_img(tmp_name="t.jpg"):
    import tempfile
    from pathlib import Path
    img = Path(tempfile.mkdtemp()) / tmp_name
    img.write_bytes(_img_bytes())
    return str(img)


def _paper_cfg():
    return {"provider": "deepseek", "base_url": "x", "api_key": "k",
            "vision_model": "deepseek-flash"}


def test_paper_cap_50_and_warning(monkeypatch):
    """整页上限 50 道：模型回 55 道只取前 50 道，警告明说，不静默截断；
    走整页专用预算（150 秒 / 12000 token），不占上传那套 55 秒。"""
    captured = {}

    async def fake_fallback(messages, config, total_timeout, **kw):
        captured["timeout"] = total_timeout
        captured["max_tokens"] = kw.get("max_tokens")
        items = [{"question_text": f"第{i}题：{i}+{i}=?", "student_answer": "",
                  "correct_answer": str(i + i), "is_wrong": False,
                  "options": [], "answer_status": "not_applicable"}
                 for i in range(1, 56)]
        return json.dumps({"questions": items}, ensure_ascii=False), "x"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    out = asyncio.run(llm_mod.vision_recognize_paper(
        _paper_img(), subject="数学", grade="初三", config=_paper_cfg()))
    assert llm_mod.PAPER_MAX_QUESTIONS == 50
    assert len(out["questions"]) == 50
    assert out["questions"][0]["question_text"].startswith("第1题")
    assert out["questions"][-1]["question_text"].startswith("第50题")
    assert any("55 道题" in w and "前 50 道" in w for w in out["recognition_warnings"])
    assert captured["timeout"] == llm_mod.PAPER_VISION_TIMEOUT == 150.0
    assert captured["max_tokens"] == llm_mod.PAPER_MAX_TOKENS == 12000


def test_paper_truncated_json_salvages_complete_questions(monkeypatch):
    """整页输出被截断：已写完的题抢救回来 + 警告，不整页报废；
    一个都救不出来才按解析失败抛。"""
    items = [{"question_text": f"第{i}题：{i}+{i}=?", "student_answer": "x",
              "correct_answer": str(i + i), "is_wrong": True,
              "options": [], "answer_status": "confident"} for i in (1, 2, 3)]
    full = json.dumps({"questions": items}, ensure_ascii=False)
    raw_cut = full[:full.index("第3题") + 5]  # 第三道写一半截断

    async def fake_cut(messages, config, total_timeout, **kw):
        return raw_cut, "x"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_cut)
    out = asyncio.run(llm_mod.vision_recognize_paper(
        _paper_img(), subject="数学", grade="初三", config=_paper_cfg()))
    assert len(out["questions"]) == 2
    assert out["questions"][0]["question_text"].startswith("第1题")
    assert any("截断" in w for w in out["recognition_warnings"])

    async def fake_garbage(messages, config, total_timeout, **kw):
        return "模型胡言乱语，没有 JSON", "x"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_garbage)
    with pytest.raises(llm_mod.LLMError):
        asyncio.run(llm_mod.vision_recognize_paper(
            _paper_img(), subject="数学", grade="初三", config=_paper_cfg()))


# ---------- 整页配图：AI 截取 + 人工上传 + 人工框选 ----------
def _paper_fig(*a, **k):
    async def _f(*a, **k):
        return {"questions": [
            _single_item(figure_bbox=[100, 100, 200, 200]),
            _single_item(question_text="第二题：3+4=?", student_answer="",
                         correct_answer="7", is_wrong=True,
                         options=["A. 6", "B. 7"], error_type="待判断",
                         error_type_secondary="", error_reason="",
                         knowledge_points=["分数运算"],
                         solution_steps=["3+4=7"], answer_status="not_applicable",
                         figure_bbox=[0, 0, 5, 5]),
        ], "recognition_warnings": [], "ai_raw_json": "{}",
            "vision_model_used": "x"}
    return _f


def test_paper_entry_figure_bbox_cropped(monkeypatch):
    """AI 给配图区域：合法的框从整页图截出存配图；太小的框不建图、不拿整页图冒充；
    整页图本身不存作原图。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper", _paper_fig())
    r = _post_paper(_img_bytes())
    assert r.status_code == 200, r.text
    qs = r.json()["questions"]
    assert len(qs[0]["figure_images"]) == 1
    assert (appmod.UPLOAD_DIR / qs[0]["figure_images"][0]).exists()
    assert qs[0]["original_image"] == ""  # 整页图不存作原图
    assert qs[1]["figure_images"] == []


def _post_figure(qid, data, name="fig.jpg"):
    return client.post(f"/api/questions/{qid}/figure?profile=1",
                       files={"file": (name, data, "image/jpeg")})


def _paper_draft_ids(monkeypatch):
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper", _paper_ok())
    return _post_paper(_img_bytes()).json()["questions"]


def test_paper_figure_upload_add_and_replace(monkeypatch):
    """补充配图：没配图的题传一张截图补上；再传一张替换旧的（只留一张，旧文件删掉）；
    文本和原图状态不动；非图片 400。"""
    _clean(1)
    qs = _paper_draft_ids(monkeypatch)
    qid = qs[0]["id"]
    assert qs[0]["figure_images"] == []
    r = _post_figure(qid, _img_bytes())
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["figure_images"]) == 1
    first = body["figure_images"][0]
    assert (appmod.UPLOAD_DIR / first).exists()
    assert body["question_text"] == "第一题：2(x+3)=14，x=?"
    assert body["original_image"] == ""
    r = _post_figure(qid, _img_bytes())
    assert r.status_code == 200, r.text
    assert len(r.json()["figure_images"]) == 1
    assert r.json()["figure_images"][0] != first
    assert not (appmod.UPLOAD_DIR / first).exists()  # 旧配图删掉
    r = client.post(f"/api/questions/{qid}/figure?profile=1",
                    files={"file": ("t.txt", b"hello", "text/plain")})
    assert r.status_code == 400


def test_paper_figure_crop_from_source(monkeypatch):
    """人工框选配图：在整页图（source_image）上拖框，后端裁剪存配图；再框一次替换旧的；
    框太小 400；没图的题 400。"""
    _clean(1)
    qs = _paper_draft_ids(monkeypatch)
    qid = qs[0]["id"]
    src = qs[0]["source_image"]
    assert src and (appmod.UPLOAD_DIR / src).exists()
    r = client.post(f"/api/questions/{qid}/figure-crop",
                    json={"profile": 1, "bbox": [100, 100, 200, 200]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["figure_images"]) == 1
    first = body["figure_images"][0]
    assert (appmod.UPLOAD_DIR / first).exists()
    assert body["original_image"] == "" and body["source_image"] == src  # 源图不动
    assert body["question_text"] == "第一题：2(x+3)=14，x=?"
    r = client.post(f"/api/questions/{qid}/figure-crop",
                    json={"profile": 1, "bbox": [400, 400, 100, 100]})
    assert r.status_code == 200, r.text
    assert len(r.json()["figure_images"]) == 1
    assert r.json()["figure_images"][0] != first
    assert not (appmod.UPLOAD_DIR / first).exists()
    r = client.post(f"/api/questions/{qid}/figure-crop",
                    json={"profile": 1, "bbox": [0, 0, 5, 5]})
    assert r.status_code == 400
    m = client.post("/api/questions/manual", json={"profile": 1, "subject": "数学",
                                                   "question_text": "手动题：1+1=?"})
    assert m.status_code == 200, m.text
    r = client.post(f"/api/questions/{m.json()['id']}/figure-crop",
                    json={"profile": 1, "bbox": [100, 100, 200, 200]})
    assert r.status_code == 400


# ---------- 移动端拍照录入 ----------
def test_camera_entry_mobile_only():
    """拍照录入只移动端：相机 input 带 capture="environment"（后置摄像头），
    桌面端 direct/paper 两个上传 input 不带 capture；按钮只在粗指针时由
    setAddBtn 显示，桌面端不出现；拍完单题/整页各走对应接口。"""
    html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                             "static/index.html"), encoding="utf-8").read()
    assert 'id="camera-photo" accept="image/*" capture="environment"' in html
    # 桌面端 direct/paper 两个上传 input 不带 capture，上传入口不变
    assert 'id="direct-photo" accept="image/*" style="display:none"' in html
    assert 'id="paper-photo" accept="image/*" style="display:none"' in html
    assert "pointer: coarse" in html and "btn-camera" in html
    assert "cameraUpload('/api/questions/direct-entry'" in html
    # 拍照整页走异步（cameraPaperEntry → paper-entry-async + 轮询），
    # 不再同步调 paper-entry（手机 60 秒断连报 Load failed）
    assert "cameraPaperEntry(this)" in html
    assert "paper-entry-async" in html
