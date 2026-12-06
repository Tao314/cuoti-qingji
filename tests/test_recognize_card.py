"""第二步单题识别验收（2026-12-03 Tristan 定）：
- 卡片上“识别错题”：拿单题原图再识别一次，填题干（只认印的字，选项也转
  文字）、孩子答案、正确答案、判对错、错因（固定 7 类 + 待判断，不猜）、
  知识点（只从标准库候选里选，1 主最多 2 辅，匹配不上的名字丢掉）；
  单题原图路径不动，只改文本；
- 能点：有单题原图、还没确认的草稿卡；已确认的题、没原图的题点不了（400）；
- 识别失败不覆盖原题、只标 failed，卡上可再点一次；
- 家长在卡片上确认（没问题就确认，有问题直接改），确认后直接正式收录
  （collection_status=collected），不经过 Muse 审核、不留“待 Muse 审核”状态；
  分析补完步骤后进今日复习。
_llm 层全部 mock，不联网、不用真 Key。
验收样本：tests/fixtures/yuwen-paper-sample.jpg（语文）和
tests/fixtures/science-sound-2.jpg（科学 3.3，横拍回归图，
2026-12-04 Tristan 批进公开库的三张样本之二）。
"""
import asyncio
import io
import json
import os
import sys
from pathlib import Path

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
import llm as llm_mod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)
ROOT = os.path.dirname(os.path.dirname(__file__))
LOCAL_FIXTURE = Path(ROOT, "tests", "fixtures", "yuwen-paper-sample.jpg")
OLD_FIXTURE = Path(ROOT, "tests", "fixtures", "science-sound-2.jpg")


async def _slice_fail(*a, **k):
    """切题 mock 成失败：上传走单题直接识别兜底（不依赖无 Key 环境）。"""
    raise llm_mod.LLMError("切题失败：模型没返回可用内容")


def _clean(profile):
    with appmod.conn() as c:
        qids = [r[0] for r in c.execute("SELECT id FROM questions WHERE profile_id=?", (profile,))]
        for qid in qids:
            for tbl in ("question_knowledge_points", "ai_tasks", "reviews",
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


def _upload(monkeypatch, data, subject="语文", profile=1):
    """上传时识别先失败，留 1 张空文本卡（单题原图在），再由本文件各测试
    单独调 /recognize 填文本。"""
    async def fail(*a, **k):
        raise llm_mod.LLMError("单题识别失败：模型没返回可用内容")

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", fail)
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_fail)
    r = client.post("/api/questions/upload", data={"profile": profile, "subject": subject},
                    files={"file": ("t.jpg", data, "image/jpeg")})
    assert r.status_code == 200, r.text
    return r.json()


def _recognize_fake(captured=None, **fields):
    out = {"question_text": "昆虫的复眼由许多小眼组成，（ ）作用。",
           "student_answer": "迟钝", "correct_answer": "灵敏", "is_wrong": True,
           "options": ["A. 灵敏", "B. 迟钝"],
           "error_type": "概念不清", "error_reason": "复眼的作用没弄懂",
           "knowledge_points": ["易错字辨析", "不存在的知识点名", "阅读理解"],
           "explanation": "复眼由许多小眼组成，每个小眼都能感光，所以作用灵敏。",
           "topic_knowledge_points": ["昆虫的复眼"],
           "answer_status": "confident",
           "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}
    out.update(fields)

    async def fake(path, *a, **k):
        if captured is not None:
            captured["path"] = path
            captured["candidate_kps"] = k.get("candidate_kps")
            captured["subject"] = k.get("subject")
        return dict(out)
    return fake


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


async def _good_analyze(*a, **k):
    return {"error_reason": "复眼的作用没弄懂",
            "knowledge_points": ["易错字辨析"], "solution_steps": ["复眼由小眼组成", "作用是灵敏"]}


# ---------- 提示词：recognize 各用各的 key ----------
def test_recognize_prompt_not_in_settings_but_code_default_works():
    """2026-12-05 Tristan 定：提示词设置区只留建卡一套（paper），
    recognize 不在设置区（GET 里没有，PUT/restore 404）；但单题识别的
    代码默认还在，调用仍走 build_system_prompt("recognize")，任务说明
    只认印的字、不猜错因、知识点只从候选里选，格式段固定含以下字段、不含 bbox。
    2026-12-06 Tristan 定：识别结果卡上要展示题目解析和题目知识点——
    单题识别以前没要这两个字段，卡上永远显示不出来，这次一起补进提示词。"""
    stages = {s["prompt_key"]: s for s in client.get("/api/prompts").json()["stages"]}
    assert "recognize" not in stages
    assert set(stages) == {"paper"}
    assert client.put("/api/prompts/recognize",
                      json={"task_instruction": "x"}).status_code == 404
    assert client.post("/api/prompts/recognize/restore").status_code == 404
    task = llm_mod.TASK_PROMPTS["recognize"]
    for frag in ("只认印的字", "不编造", "待判断", "只从给出的候选里选",
                 "1 个主知识点", "最多 2 个辅助", "题目解析", "题目知识点"):
        assert frag in task, frag
    fmt = llm_mod.OUTPUT_FORMATS["recognize"]
    assert fmt.startswith("以下输出格式为固定约束，优先级高于上面的任务说明")
    for f in ("question_text", "student_answer", "correct_answer", "is_wrong",
              "options", "error_type", "error_reason", "knowledge_points", "answer_status",
              "explanation", "topic_knowledge_points"):
        assert f in fmt, f
    assert "bbox" not in fmt
    assert task != llm_mod.TASK_PROMPTS["slice"]


def test_vision_recognize_card_uses_recognize_key(monkeypatch, tmp_path):
    """单题识别调用走 build_system_prompt("recognize")，不走切题/整图识别的 key；
    错因不在固定值里归待判断，知识点最多 3 个。"""
    captured = []

    async def fake_fallback(messages, config, total_timeout, **kw):
        captured.append(messages)
        return json.dumps({
            "question_text": "2+3=?", "student_answer": "6", "correct_answer": "5",
            "is_wrong": True, "options": ["A. 4", "B. 5"],
            "error_type": "瞎编的错因", "error_reason": "算错了",
            "knowledge_points": ["去括号与分配律", "分数运算", "比与比例", "多余的第四个"],
            "explanation": "先算括号里的，再算乘法。",
            "topic_knowledge_points": ["四则运算"],
            "answer_status": "confident"}, ensure_ascii=False), "x"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    img = tmp_path / "t.jpg"
    img.write_bytes(_img_bytes())
    out = asyncio.run(llm_mod.vision_recognize_card(
        str(img), subject="数学", grade="初三",
        config={"provider": "deepseek", "base_url": "x", "api_key": "k",
                "vision_model": "deepseek-flash"},
        candidate_kps=["去括号与分配律", "分数运算"]))
    assert out["question_text"] == "2+3=?"
    assert out["error_type"] == "待判断"  # 不在固定值里，不猜
    assert out["knowledge_points"] == ["去括号与分配律", "分数运算", "比与比例"]
    assert out["explanation"] == "先算括号里的，再算乘法。"
    assert out["topic_knowledge_points"] == ["四则运算"]
    system = captured[0][0]["content"]
    assert "只认印的字" in system and "error_type" in system
    assert "题目解析" in system and "题目知识点" in system
    assert "只定位区域" not in system  # 切题的任务说明，不走
    assert "把图片里的每一道题识别出来" not in system  # 整图识别的任务说明，不走
    assert "bbox" not in system


# ---------- 卡片识别：写库 ----------
def test_upload_then_recognize_card_fills_fields(monkeypatch):
    """新发一张单题图：上传先留 1 张空文本卡 → 点“识别错题” → 题干/选项/
    孩子答案/正确答案/判对错/错因/知识点/题目解析/题目知识点全写库；匹配不上标准库的知识点名
    丢掉；单题原图路径和文件字节都不动；调的是这张卡的单题原图。"""
    assert LOCAL_FIXTURE.exists()
    _clean(1)
    captured = {}
    d = _upload(monkeypatch, LOCAL_FIXTURE.read_bytes())
    assert len(d["questions"]) == 1
    q = d["questions"][0]
    assert q["question_text"] == "" and q["original_image"].endswith(".jpg")
    before = (appmod.UPLOAD_DIR / q["original_image"]).read_bytes()
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fake(captured))
    r = client.post(f"/api/questions/{q['id']}/recognize?profile=1")
    assert r.status_code == 200, r.text
    got = r.json()
    assert captured["path"].endswith(q["original_image"])
    assert captured["subject"] == "语文"
    assert "易错字辨析" in (captured["candidate_kps"] or [])
    assert got["question_text"] == "昆虫的复眼由许多小眼组成，（ ）作用。"
    assert got["student_answer"] == "迟钝" and got["correct_answer"] == "灵敏"
    assert got["options"] == ["A. 灵敏", "B. 迟钝"]
    assert got["is_wrong"] is True
    assert got["error_type"] == "概念不清"
    assert got["error_reason"] == "复眼的作用没弄懂"
    # “不存在的知识点名”丢掉，只留匹配上标准库的 2 个（1 主 + 1 辅）
    assert got["knowledge_points"] == ["易错字辨析", "阅读理解"]
    # 2026-12-06 Tristan 定：识别结果卡上要展示题目解析和题目知识点——
    # 单题识别也一起回这两个字段、写库，卡上 explLine 直接显示
    assert got["explanation"] == "复眼由许多小眼组成，每个小眼都能感光，所以作用灵敏。"
    assert got["topic_knowledge_points"] == ["昆虫的复眼"]
    assert got["kp_match_status"] == "matched"
    links = client.get(f"/api/questions/{q['id']}/knowledge-points",
                       params={"profile": 1}).json()["knowledge_points"]
    assert links[0]["id"] == "chi-char-wrong" and links[0]["is_primary"] == 1
    assert [x["id"] for x in links] == ["chi-char-wrong", "chi-reading"]
    assert got["original_image"] == q["original_image"]
    assert (appmod.UPLOAD_DIR / q["original_image"]).read_bytes() == before
    assert got["recognition_status"] == "draft"  # 识别完还是草稿，等家长确认


def test_recognize_on_science_fixture_and_empty_answer_not_wrong(monkeypatch):
    """科学那张试卷也一样能认；孩子没写答案 = 没做，correctness 是 not_done；
    is_wrong 只认 AI 的判（模型说做错就原样保留 true），程序不拿“没写答案”
    改判。"""
    assert OLD_FIXTURE.exists()
    _clean(1)
    d = _upload(monkeypatch, OLD_FIXTURE.read_bytes())
    q = d["questions"][0]
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card",
                        _recognize_fake(student_answer="", correct_answer="5",
                                        is_wrong=True, error_type="待判断",
                                        error_reason="", knowledge_points=[]))
    r = client.post(f"/api/questions/{q['id']}/recognize?profile=1")
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["student_answer"] == "" and got["correct_answer"] == "5"
    assert got["is_wrong"] is True
    assert got["error_type"] == "待判断"
    assert got["knowledge_points"] == []


# ---------- 能点 / 不能点 ----------
def test_recognize_requires_single_image_card(monkeypatch):
    """没单题原图的题点不了：手动录入的草稿（没图）400；已确认的题 400；
    待人工切题的老行（needs_manual_crop=1）400。"""
    _clean(1)
    r = client.post("/api/questions/manual",
                    json={"profile": 1, "subject": "数学", "question_text": "2+3=?",
                          "student_answer": "6", "correct_answer": "5"})
    assert r.status_code == 200, r.text
    qid = r.json()["id"]
    r = client.post(f"/api/questions/{qid}/recognize?profile=1")
    assert r.status_code == 400
    # 确认后也不能再识别
    r = client.post(f"/api/questions/{qid}/confirm?profile=1",
                    json={"question_text": "2+3=?", "correct_answer": "5"})
    assert r.status_code == 200, r.text
    r = client.post(f"/api/questions/{qid}/recognize?profile=1")
    assert r.status_code == 400
    # 待人工切题的老行也不能点（题干空着，不走文本识别分支，直达切题守卫）
    sub = appmod.UPLOAD_DIR / "1"
    sub.mkdir(exist_ok=True)
    (sub / "src.jpg").write_bytes(_img_bytes())
    with appmod.conn() as c:
        cur = c.execute(
            """INSERT INTO questions (profile_id, subject, question_text,
                 original_image, original_sliced, needs_manual_crop, source_image,
                 recognition_status, collection_status)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (1, "数学", "", "", 0, 1, "1/src.jpg", "draft", "pending_collected"))
        old_id = cur.lastrowid
    r = client.post(f"/api/questions/{old_id}/recognize?profile=1")
    assert r.status_code == 400


def test_recognize_failure_keeps_text_and_marks_failed(monkeypatch):
    """识别失败（限流）：不覆盖原题、只标 failed + 原因，卡上可再点一次。"""
    _clean(1)
    d = _upload(monkeypatch, _img_bytes())
    q = d["questions"][0]

    async def _fail(*a, **k):
        raise llm_mod.LLMError("限流 429：1302")

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _fail)
    r = client.post(f"/api/questions/{q['id']}/recognize?profile=1")
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["recognition_status"] == "failed"
    assert got["question_text"] == ""  # 空字段没被覆盖
    assert "429" in (got.get("recognition_warnings") or [""])[0]
    assert got["original_image"] == q["original_image"]


# ---------- 家长确认 → 直接收录，不经过 Muse ----------
def test_recognize_then_parent_confirm_admits_without_muse(monkeypatch):
    """识别 → 家长确认（卡上改都行，这里直接确认识别结果）→ 立即正式收录，
    不调 Muse 接口、不留“待 Muse 审核”；分析补完步骤后进今日复习。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "analyze_question", _good_analyze)
    d = _upload(monkeypatch, LOCAL_FIXTURE.read_bytes(), subject="语文")
    q = d["questions"][0]
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fake())
    r = client.post(f"/api/questions/{q['id']}/recognize?profile=1")
    assert r.status_code == 200, r.text
    got = r.json()
    r = client.post(f"/api/questions/{q['id']}/confirm?profile=1", json={
        "question_text": got["question_text"], "student_answer": got["student_answer"],
        "correct_answer": got["correct_answer"], "error_type": got["error_type"],
        "knowledge_points": got["knowledge_points"],
        "options": got["options"], "is_wrong": got["is_wrong"]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["recognition_status"] == "confirmed"
    assert out["parent_reviewed"] == 1 and out["muse_reviewed"] == 0
    assert out["collection_status"] == "collected"  # 家长确认即收录，不等 Muse
    queue = client.get("/api/admin/review-queue?profile=1").json()
    assert all(x["id"] != q["id"] for x in queue)
    assert all("Muse" not in (x.get("review_reason") or "") for x in queue)
    _drive_worker()
    _wait_for(q["id"], lambda g: g["analysis_status"] == "success")
    today = client.get("/api/today?profile=1").json()
    assert any(t["id"] == q["id"] for t in today["questions"])


# ---------- 前端：识别按钮在，Muse 关卡不在 ----------
def test_frontend_recognize_button_and_no_muse_gate():
    html = Path(ROOT, "static", "index.html").read_text(encoding="utf-8")
    assert "function recognizeCard" in html
    assert "识别错题" in html
    assert "/api/questions/${id}/recognize?profile=${pid}" in html
    assert "museApprove" not in html
    assert "Muse 通过" not in html
    assert "Muse 审核" not in html
    assert "待 Muse" not in html
    assert "家长审核" in html  # 只剩家长这一道确认
