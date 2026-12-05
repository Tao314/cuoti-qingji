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
                                "solution_steps": ["2x+6=14", "2x=8", "x=4"],
                                "explanation": "", "topic_knowledge_points": [],
                                "figure_text": ""}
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
                                "solution_steps": [], "explanation": "",
                                "topic_knowledge_points": [], "figure_text": ""}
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


def test_direct_entry_reupload_allowed_and_rejects(monkeypatch):
    """同一张图重复传（2026-12-05 Tristan 定：重复只提醒、不拦截）：
    第二次照常识别建新卡（新 id、duplicates=0），库里多一道；非图片/错科目 400。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_ok())
    data = _img_bytes()
    r1 = _post_direct(data)
    assert r1.status_code == 200, r1.text
    n1 = len(client.get("/api/questions?profile=1").json())
    r2 = _post_direct(data)
    assert r2.status_code == 200, r2.text
    assert r2.json()["duplicates"] == 0
    assert len(r2.json()["questions"]) == 1
    assert r2.json()["questions"][0]["id"] != r1.json()["questions"][0]["id"]
    assert len(client.get("/api/questions?profile=1").json()) == n1 + 1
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
    作去重锚点；不建分析任务（2026-12-04 23:53 分工：只原样归类，不补字段）。"""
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
                             (q["id"],)).fetchone()[0] == 0  # 不建分析任务，只原样归类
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


def test_paper_entry_reupload_allowed_and_rejects(monkeypatch):
    """同一张试卷重复传（2026-12-05 Tristan 定：重复只提醒、不拦截）：
    第二次照常识别、再建 2 道新卡（新 id、duplicates=0），库里多 2 道；非图片 400。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper", _paper_ok())
    data = _img_bytes()
    r1 = _post_paper(data)
    assert r1.status_code == 200, r1.text
    n1 = len(client.get("/api/questions?profile=1").json())
    r2 = _post_paper(data)
    assert r2.status_code == 200, r2.text
    assert r2.json()["duplicates"] == 0
    assert len(r2.json()["questions"]) == 2
    assert {q["id"] for q in r2.json()["questions"]}.isdisjoint(
        {q["id"] for q in r1.json()["questions"]})
    assert len(client.get("/api/questions?profile=1").json()) == n1 + 2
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
    """paper 提示词（2026-12-05 Tristan 定）：整页识别只发他的原文，不发格式约束。
    /api/prompts 里 paper 环节的 format_prompt 为空串；任务说明仍走两段式存储
    （设置页可改、可恢复默认），但调用时不生效——vision_recognize_paper 只发原文。"""
    stages = {s["prompt_key"]: s for s in client.get("/api/prompts").json()["stages"]}
    assert "paper" in stages, stages.keys()
    s = stages["paper"]
    assert "获取图片上的所有文字图片信息" in s["task_instruction"]
    assert "#题目解析" in s["task_instruction"] and "#题目知识点" in s["task_instruction"]
    assert "每一道题目" not in s["task_instruction"]  # 旧版措辞不在了
    assert s["format_prompt"] == ""  # 不发格式约束
    assert s["task_instruction"] == s["default_instruction"]
    assert s["task_instruction"] == llm_mod.PAPER_TASK_PROMPT
    # 家长改任务说明：API 层面照常改/恢复，但调用时仍只发原文（见回归测试）
    new_task = "测试改的整页识别任务说明：认出所有题目，错因不猜。"
    r = client.put("/api/prompts/paper", json={"task_instruction": new_task})
    assert r.status_code == 200, r.text
    stages = {x["prompt_key"]: x for x in client.get("/api/prompts").json()["stages"]}
    assert stages["paper"]["task_instruction"] == new_task
    assert stages["paper"]["is_custom"] is True
    assert stages["paper"]["format_prompt"] == ""
    r = client.post("/api/prompts/paper/restore")
    assert r.status_code == 200, r.text
    stages = {x["prompt_key"]: x for x in client.get("/api/prompts").json()["stages"]}
    assert stages["paper"]["task_instruction"] == llm_mod.PAPER_TASK_PROMPT
    assert stages["paper"]["is_custom"] is False


def test_paper_llm_uses_paper_key(monkeypatch):
    """vision_recognize_paper 只发 Tristan 原文（一条 user 消息），不走
    build_system_prompt、不拼错因清单/候选知识点；逐题规范化复用单题同一套校验。"""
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
    msgs = captured[0]
    assert len(msgs) == 1 and msgs[0]["role"] == "user"  # 只发一条 user 消息
    user_text = msgs[0]["content"][0]["text"]
    assert user_text == llm_mod.PAPER_TASK_PROMPT  # 就是他的原文，没有附加内容
    assert "错因分类清单" not in user_text and "去括号" not in user_text
    assert "只输出合法 JSON" not in user_text and "科目：" not in user_text


# ---------- 前端：两个入口在，切图流程不动 ----------
def test_frontend_direct_and_paper_entries():
    html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                             "static/index.html"), encoding="utf-8").read()
    for frag in ("上传图片", "btn-upload", "function photoEntry",
                 "function confirmEntryPreview", "function cancelEntryPreview",
                 "/api/questions/direct-entry",
                 "/api/questions/paper-entry-async",
                 "框选配图", "function uploadFigure",
                 "function toggleFigureCrop", "function figureCropSave",
                 "function delFigure",
                 "拍照录入", "btn-camera", "camera-photo",
                 "function cameraPhoto", "function isMobile"):
        assert frag in html, f"missing frontend fragment: {frag}"
    # 2026-12-06 00:49 Tristan 定：只保留框选配图——“添加配图”按钮及那段
    # 说明文字已去掉（后端 /figure 接口和 uploadFigure 留着不动）。
    assert "添加配图" not in html, "removed figure-upload button still present"
    assert "AI 没截出配图" not in html
    # 其他入口已撤：直接/试卷/文本录入按钮不在了（2026-12-05 只留上传图片、拍照）
    for frag in ("btn-direct-entry", "btn-paper-entry", "btn-text-entry",
                 "direct-photo", "paper-photo", "function directEntry(",
                 "function paperEntry(", "function showTextEntry"):
        assert frag not in html, f"removed entry still present: {frag}"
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


def test_paper_figure_upload_appends(monkeypatch):
    """补充配图改追加（2026-12-05 Tristan 定：一道题可配多张）：没配图的题传一张
    补上；再传一张追加成两张，第一张还在、文件还在；文本和原图状态不动；
    非图片 400。"""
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
    figs = r.json()["figure_images"]
    assert len(figs) == 2
    assert figs[0] == first  # 第一张还在，不覆盖
    assert (appmod.UPLOAD_DIR / first).exists()
    assert (appmod.UPLOAD_DIR / figs[1]).exists()
    r = client.post(f"/api/questions/{qid}/figure?profile=1",
                    files={"file": ("t.txt", b"hello", "text/plain")})
    assert r.status_code == 400


def test_paper_figure_crop_from_source(monkeypatch):
    """人工框选配图改追加（2026-12-05）：在整页图（source_image）上拖框，后端裁剪
    存配图；再框一次追加成两张，第一张还在；框太小 400；没图的题 400。"""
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
    figs = r.json()["figure_images"]
    assert len(figs) == 2
    assert figs[0] == first  # 第一张还在，不覆盖
    assert (appmod.UPLOAD_DIR / first).exists()
    assert (appmod.UPLOAD_DIR / figs[1]).exists()
    r = client.post(f"/api/questions/{qid}/figure-crop",
                    json={"profile": 1, "bbox": [0, 0, 5, 5]})
    assert r.status_code == 400
    m = client.post("/api/questions/manual", json={"profile": 1, "subject": "数学",
                                                   "question_text": "手动题：1+1=?"})
    assert m.status_code == 200, m.text
    r = client.post(f"/api/questions/{m.json()['id']}/figure-crop",
                    json={"profile": 1, "bbox": [100, 100, 200, 200]})
    assert r.status_code == 400




def test_paper_figure_delete_one_by_one(monkeypatch):
    """逐张删配图（2026-12-05 Tristan 定）：两张里删一张只删那一张，另一张和
    题目都不受影响；删最后一张变空；删不在列表里的 404。"""
    _clean(1)
    qs = _paper_draft_ids(monkeypatch)
    qid = qs[0]["id"]
    f1 = _post_figure(qid, _img_bytes()).json()["figure_images"][0]
    f2 = _post_figure(qid, _img_bytes()).json()["figure_images"][1]
    assert (appmod.UPLOAD_DIR / f1).exists() and (appmod.UPLOAD_DIR / f2).exists()
    r = client.delete(f"/api/questions/{qid}/figure?profile=1&file={f1}")
    assert r.status_code == 200, r.text
    assert r.json()["figure_images"] == [f2]
    assert not (appmod.UPLOAD_DIR / f1).exists()
    assert (appmod.UPLOAD_DIR / f2).exists()
    assert r.json()["question_text"] == "第一题：2(x+3)=14，x=?"
    r = client.delete(f"/api/questions/{qid}/figure?profile=1&file={f2}")
    assert r.status_code == 200, r.text
    assert r.json()["figure_images"] == []
    r = client.delete(f"/api/questions/{qid}/figure?profile=1&file={f2}")
    assert r.status_code == 404


def test_no_figure_card_has_manual_crop_entry(monkeypatch):
    """无 figure_bbox 的卡上有手动补配图入口（2026-12-05 00:44 Tristan 定）：
    AI 没给配图区域的草稿卡有 source_image（可框选的原图），卡上有“框选配图”
    按钮（点开在原图里框）和逐张删除函数；有配图的卡也能再框一张追加。"""
    _clean(1)
    qs = _paper_draft_ids(monkeypatch)
    qid = qs[0]["id"]
    assert qs[0]["figure_images"] == []  # mock 没给配图区域
    assert qs[0]["source_image"]  # 整页图在，可框选
    html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                             "static/index.html"), encoding="utf-8").read()
    assert "toggleFigureCrop" in html and "框选配图" in html
    assert "function figureCropSave" in html
    assert "/api/questions/{qid}/figure-crop" not in html  # 模板字面量不写死 id
    assert "figure-crop" in html
    assert "function delFigure" in html
    # 前端“框选配图”按钮的显示条件：只要有 source_image/original_image 就有
    assert "(q.source_image||q.original_image)?`<button class=\"ghost\" onclick=\"toggleFigureCrop" in html
    # 后端框选入口在无配图卡上能点出来用
    r = client.post(f"/api/questions/{qid}/figure-crop",
                    json={"profile": 1, "bbox": [100, 100, 200, 200]})
    assert r.status_code == 200, r.text
    assert len(r.json()["figure_images"]) == 1


def test_paper_entry_stores_new_fields(monkeypatch):
    """整页新字段落库：题目解析、题目知识点、配图文字原样存进卡；
    topic_knowledge_points 不走知识库匹配；PUT 能改这三个字段。"""
    _clean(1)

    async def _f(*a, **k):
        return {"questions": [{
            "question_text": "第一题：2+3=?", "student_answer": "5", "correct_answer": "5",
            "is_wrong": False, "options": [], "answer_status": "confident",
            "error_type": "待判断", "error_type_secondary": "", "error_reason": "",
            "knowledge_points": [], "solution_steps": [],
            "explanation": "2 加 3 等于 5。",
            "topic_knowledge_points": ["加法", "口算"],
            "figure_text": "图中有 3 个苹果",
        }], "recognition_warnings": [], "ai_raw_json": "{}", "vision_model_used": "x"}

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper", _f)
    r = _post_paper(_img_bytes())
    assert r.status_code == 200, r.text
    q = r.json()["questions"][0]
    assert q["explanation"] == "2 加 3 等于 5。"
    assert q["topic_knowledge_points"] == ["加法", "口算"]
    assert q["figure_text"] == "图中有 3 个苹果"
    assert q["analysis"]["explanation"] == "2 加 3 等于 5。"
    assert q["analysis"]["topic_knowledge_points"] == ["加法", "口算"]
    assert q["analysis"]["figure_text"] == "图中有 3 个苹果"
    r = client.put(f"/api/questions/{q['id']}?profile=1", json={
        "explanation": "改过的解析", "topic_knowledge_points": ["加法"],
        "figure_text": "改过的配图文字"})
    assert r.status_code == 200, r.text
    assert r.json()["explanation"] == "改过的解析"
    assert r.json()["topic_knowledge_points"] == ["加法"]
    assert r.json()["figure_text"] == "改过的配图文字"


# ---------- 移动端拍照录入 ----------
def test_camera_entry_mobile_only():
    """拍照录入只移动端：相机 input 带 capture="environment"（后置摄像头），
    桌面端 direct/paper 两个上传 input 不带 capture；拍完先预览确认，
    确认后走整页识别。"""
    html = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                             "static/index.html"), encoding="utf-8").read()
    assert 'id="camera-photo" accept="image/*" capture="environment"' in html
    # 直接/试卷两个上传 input 已撤：上传图片只留 #photo 一个入口
    assert 'id="direct-photo"' not in html
    assert 'id="paper-photo"' not in html
    assert 'id="photo" accept="image/*,.pdf,.docx" multiple' in html
    assert "pointer: coarse" in html and "btn-camera" in html
    assert "confirmEntryPreview(this)" in html
    # 拍照整页走异步（confirmEntryPreview → paper-entry-async + 轮询），
    # 不再同步调 paper-entry（手机 60 秒断连报 Load failed）
    assert "paper-entry-async" in html


# ---------- 答案状态默认值误报（2026-12-06 Tristan 定） ----------
def _paper_no_status(*a, **k):
    async def _f(*a, **k):
        base = {"question_text": "第一题：2(x+3)=14，x=?", "student_answer": "2x+3=14",
                "correct_answer": "x=4", "is_wrong": True, "options": [],
                "error_type": "待判断", "error_reason": "",
                "knowledge_points": [], "solution_steps": [],
                "ai_raw_json": "{}", "vision_model_used": "x"}
        return {"questions": [
            dict(base),  # 不带 answer_status，有答案
            dict(base, question_text="第二题：3+4=?", student_answer="5",
                 correct_answer="", is_wrong=True),  # 不带 status，没答案
            dict(base, question_text="第三题：1+1=?", student_answer="2",
                 correct_answer="2", is_wrong=False,
                 answer_status="uncertain"),  # AI 自己说不确定，保留
        ], "recognition_warnings": [], "ai_raw_json": "{}",
            "vision_model_used": "x"}
    return _f


def test_paper_entry_no_status_with_answer_not_uncertain(monkeypatch):
    """整页端到端：AI 没给 answer_status 时，有答案的卡不再挂 uncertain，
    没答案的仍 uncertain（提示填答案），AI 明确 uncertain 的保留。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_paper", _paper_no_status())
    r = _post_paper(_img_bytes())
    assert r.status_code == 200, r.text
    qs = r.json()["questions"]
    assert len(qs) == 3
    assert qs[0]["answer_status"] == "confident"
    assert qs[1]["answer_status"] == "uncertain"
    assert qs[2]["answer_status"] == "uncertain"


def test_direct_entry_no_status_with_answer_not_uncertain(monkeypatch):
    """单题路：识别结果不带 answer_status、有答案 → confident，不挂红字。"""
    _clean(1)

    async def _f(*a, **k):
        return {"question_text": "第一题：2(x+3)=14，x=?", "student_answer": "2x+3=14",
                "correct_answer": "x=4", "is_wrong": True, "options": [],
                "error_type": "待判断", "error_reason": "",
                "knowledge_points": [], "solution_steps": [],
                "ai_raw_json": "{}", "vision_model_used": "x"}

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _f)
    r = _post_direct(_img_bytes())
    assert r.status_code == 200, r.text
    assert r.json()["questions"][0]["answer_status"] == "confident"


def test_manual_entry_with_answer_not_uncertain():
    """手动路：手填了正确答案 → confident；没填 → uncertain。"""
    _clean(1)
    r = client.post("/api/questions/manual", json={
        "profile": 1, "subject": "数学", "question_text": "3+4=?",
        "student_answer": "7", "correct_answer": "7"})
    assert r.status_code == 200, r.text
    assert r.json()["answer_status"] == "confident"
    r = client.post("/api/questions/manual", json={
        "profile": 1, "subject": "数学", "question_text": "5+5=?",
        "student_answer": "9", "correct_answer": ""})
    assert r.status_code == 200, r.text
    assert r.json()["answer_status"] == "uncertain"
