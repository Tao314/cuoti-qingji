"""题干只认印的字，手写只进答案（2026-12-02 Tristan 纠正）+ 认完不再显示原图。

背景：提示词以前要求字段必须填，AI 为了填满 question_text，就把孩子手写
的字当成题干认进去了。题干是试卷上印的题目，手写的字是孩子的答案，两者
不能混。修法：提示词明确区分印字/手写，题干认不准就写空；question_text
允许为空（题干和答案双空才是真空题），空题干但答案在的草稿保留、等人工
补题干，确认进题库时才要求题干必填；重识回来的空题干不覆盖原有题干。

另一条（Tristan 2026-12-03 15:30 改）：切题卡片里的切片图默认直接显示
（打开页面就能看到，不用点开）；识别完成后列表/复习页只显示已识别的
题目文本。第二阶段（补步骤、变式、问答）本来就只用已识别的文本、不传图，
这里加回归测试锁住：全站只有第一阶段识别/切题和测试连接探针能发图。
_llm 层全部 mock，不联网、不用真 Key；上传那条走 mock 的切题接口，
文本走 re_recognize（第二步识别）填。"""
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


def _img():
    b = io.BytesIO()
    # 随机噪声 1000x1000：切片 sha 不撞共享测试库里的旧卡。
    Image.frombytes("RGB", (1000, 1000), os.urandom(1000 * 1000 * 3)).save(b, "JPEG")
    return b.getvalue()


async def _slice_one(*a, **k):
    """切题 mock：框出 1 道（整张图框），只回区域、不回文字。"""
    return {"regions": [{"bbox": [0, 0, 1000, 1000], "bbox_status": "ok"}],
            "recognition_warnings": [], "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}


def _fields(items):
    # 模型给了区域坐标：上传按题切分出切片，不过“待人工切题”那道关
    for it in items:
        it.setdefault("bbox", [0, 0, 1000, 1000])
    return {"questions": items, "recognition_warnings": [],
            "ai_raw_json": '{"questions": []}', "vision_model_used": "deepseek-flash"}


def _upload_with_fake(monkeypatch, fake):
    """上传直接识别先失败（留 1 张空文本卡），再 re_recognize（mock
    vision_extract）填文本；返回填完文本后的卡片。"""
    async def _fail(*a, **k):
        raise llm_mod.LLMError("单题识别失败：模型没返回可用内容")

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _fail)
    r = client.post("/api/questions/upload", data={"profile": 1, "subject": "语文"},
                    files={"file": ("t.jpg", _img(), "image/jpeg")})
    assert r.status_code == 200, r.text
    assert len(r.json()["questions"]) == 1, r.json()
    qid = r.json()["questions"][0]["id"]
    monkeypatch.setattr(appmod.llm_mod, "vision_extract", fake)
    r = client.post(f"/api/questions/{qid}/re-recognize?profile=1")
    assert r.status_code == 200, r.text
    return {"questions": [r.json()]}


# ---------- 1. 提示词区分印字/手写 ----------

def test_prompt_distinguishes_printed_stem_from_handwriting():
    """提示词里必须有这句：题干只认印的字，手写只进答案；题干认不准写空，
    不要拿手写字凑。"""
    p = llm_mod.VISION_SYSTEM_PROMPT
    assert "题干只认印的字（含印的拼音），手写不进题干" in p
    assert "孩子答案原样录（含手写拼音）" in p
    assert "认不准写空" in p
    assert "question_text" in p and "student_answer" in p


# ---------- 2. 题干允许为空 ----------

def test_normalize_keeps_empty_stem_with_answer():
    """空题干但答案在：保留（等人工补题干）；题干答案双空：丢掉。"""
    kept = llm_mod._normalize_vision_item(
        {"question_text": "  ", "student_answer": "敏锐",
         "correct_answer": "灵敏", "knowledge_points": ["近义词"]}, "语文")
    assert kept is not None
    assert kept["question_text"] == "" and kept["student_answer"] == "敏锐"
    assert kept["correct_answer"] == "灵敏"  # 简洁正确答案第一阶段保留
    assert llm_mod._normalize_vision_item(
        {"question_text": "", "student_answer": "  ",
         "correct_answer": ""}, "语文") is None
    assert llm_mod._normalize_vision_item(
        {"question_text": "选词填空", "student_answer": ""}, "语文") is not None


def test_upload_empty_stem_with_answer_creates_draft(monkeypatch):
    """上传：模型回空题干 + 手写答案“敏锐” + 正确答案“灵敏”，建 1 行草稿
    （题干空、答案在），双空的那条不建库；草稿能在列表和待审校里找到，
    等人工补题干。"""
    async def fake(*a, **k):
        return _fields([
            {"subject": "语文", "question_text": "", "student_answer": "敏锐",
             "correct_answer": "灵敏", "knowledge_points": ["近义词"]},
            {"subject": "语文", "question_text": " ", "student_answer": " ",
             "correct_answer": ""},
        ])

    d = _upload_with_fake(monkeypatch, fake)
    assert len(d["questions"]) == 1
    q = d["questions"][0]
    assert q["question_text"] == "" and q["student_answer"] == "敏锐"
    assert q["correct_answer"] == "灵敏" and q["recognition_status"] == "draft"
    rows = client.get("/api/questions?profile=1&subject=语文").json()
    assert any(r["id"] == q["id"] for r in rows)
    queue = client.get("/api/admin/review-queue?profile=1&subject=语文").json()
    items = queue if isinstance(queue, list) else queue.get("items", queue)
    assert any(r["id"] == q["id"] for r in items)


def test_re_recognize_empty_stem_keeps_original_stem(monkeypatch):
    """重识回来的题干是空的（印的题干认不准、只留手写答案）：不拿空题干
    覆盖原来已有的题干，只更新答案等其他字段。"""
    async def fake_ok(*a, **k):
        return _fields([{"subject": "语文", "question_text": "选词填空",
                         "student_answer": "敏锐", "correct_answer": "灵敏",
                         "knowledge_points": ["近义词"]}])

    d = _upload_with_fake(monkeypatch, fake_ok)
    qid = d["questions"][0]["id"]

    async def fake_empty_stem(*a, **k):
        return _fields([{"subject": "语文", "question_text": "",
                         "student_answer": "灵敏", "correct_answer": "灵敏",
                         "knowledge_points": ["近义词"]}])

    monkeypatch.setattr(appmod.llm_mod, "vision_extract", fake_empty_stem)
    r = client.post(f"/api/questions/{qid}/re-recognize?profile=1")
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["question_text"] == "选词填空"  # 原题干没被空题干覆盖
    assert got["student_answer"] == "灵敏"


def test_cleanup_keeps_empty_stem_with_answer(monkeypatch):
    """一键清理：题干空但答案在的草稿是等人工补题干的真题，不删；题干答案
    双空的真空草稿才删。"""
    async def fake(*a, **k):
        return _fields([{"subject": "语文", "question_text": "",
                         "student_answer": "敏锐", "correct_answer": "灵敏",
                         "knowledge_points": ["近义词"]}])

    d = _upload_with_fake(monkeypatch, fake)
    qid = d["questions"][0]["id"]
    with appmod.conn() as c:
        cur = c.execute(
            """INSERT INTO questions (profile_id, subject, question_text, correct_answer,
                 original_image, recognition_status, confidence, needs_review)
               VALUES (?,?,?,?,?,?,?,?)""",
            (1, "语文", "", "", "1/x.jpg", "failed", "low", 1))
        empty_id = cur.lastrowid
    r = client.post("/api/questions/cleanup-empty-drafts?profile=1")
    assert r.status_code == 200, r.text
    assert empty_id in r.json()["ids"]
    assert qid not in r.json()["ids"]
    assert client.get(f"/api/questions/{qid}?profile=1").status_code == 200


def test_confirm_still_requires_stem(monkeypatch):
    """确认进题库时题干仍必填：空题干确认 400；补了题干再确认就通过。"""
    async def fake(*a, **k):
        return _fields([{"subject": "语文", "question_text": "",
                         "student_answer": "敏锐", "correct_answer": "灵敏",
                         "knowledge_points": ["近义词"]}])

    d = _upload_with_fake(monkeypatch, fake)
    qid = d["questions"][0]["id"]
    r = client.post(f"/api/questions/{qid}/confirm?profile=1",
                    json={"question_text": "", "correct_answer": "灵敏"})
    assert r.status_code == 400
    r = client.post(f"/api/questions/{qid}/confirm?profile=1",
                    json={"question_text": "选词填空", "correct_answer": "灵敏"})
    assert r.status_code == 200, r.text


# ---------- 3. 第二阶段及后续处理不再发图 ----------

def _capture_call(monkeypatch):
    captured = []

    async def fake_call(model, messages, base_url, api_key, **kw):
        captured.append(messages)
        return '{"solution_steps": ["一", "二"]}'

    monkeypatch.setattr(llm_mod, "_call", fake_call)
    return captured


def test_second_stage_steps_use_text_only(monkeypatch):
    """补解题步骤：只传已识别的文本（题目/错解/答案/知识点），不发图。"""
    captured = _capture_call(monkeypatch)
    out = asyncio.run(llm_mod.generate_solution_steps(
        "选词填空", "敏锐", "灵敏", ["近义词"], subject="语文",
        config={"provider": "deepseek", "base_url": "x", "api_key": "k",
                "text_model": "deepseek-chat"}))
    assert out == ["一", "二"]
    assert captured, "补步骤没有调模型"
    blob = json.dumps(captured, ensure_ascii=False)
    assert "image_url" not in blob and "base64" not in blob
    assert "选词填空" in blob and "敏锐" in blob and "灵敏" in blob


def test_ask_and_variant_use_text_only(monkeypatch):
    """问这道题、变式生成、变式核验：都只传已识别的文本，不发图。
    问答走 httpx 直连（不用 _call），单独 mock 客户端抓包。"""
    captured = _capture_call(monkeypatch)

    class _FakeResp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": "答：因为灵敏形容视觉。"}}]}

    class _FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None):
            captured.append(json["messages"])
            return _FakeResp()

    monkeypatch.setattr(llm_mod.httpx, "AsyncClient",
                        lambda timeout=None: _FakeClient())
    out = asyncio.run(llm_mod.question_answer(
        "选词填空", ["步骤一"], "为什么选灵敏？",
        config={"provider": "deepseek", "base_url": "x", "api_key": "k",
                "text_model": "deepseek-chat"}, subject="语文"))
    assert "灵敏" in out
    orig = {"question_text": "选词填空", "question_type": "选择题",
            "subject": "语文", "correct_answer": "灵敏",
            "solution_steps": ["步骤一"], "knowledge_points": ["近义词"]}
    variant = asyncio.run(llm_mod.generate_variant(
        orig, grade="小学四年级",
        config={"provider": "deepseek", "base_url": "x", "api_key": "k",
                "text_model": "deepseek-chat"}))
    assert isinstance(variant, dict)
    ok, _reason = asyncio.run(llm_mod.verify_variant(
        orig, {"question_text": "变式题", "correct_answer": "灵敏",
               "solution_steps": ["步骤一"]},
        config={"provider": "deepseek", "base_url": "x", "api_key": "k",
                "text_model": "deepseek-chat"}))
    assert isinstance(ok, bool)
    blob = json.dumps(captured, ensure_ascii=False)
    assert "image_url" not in blob and "base64" not in blob


def test_image_url_only_in_vision_extract_and_test_ping():
    """静态锁：全站只有第一阶段识别（vision_extract）、第一步切题
    （vision_slice_regions）、第二步单题识别（vision_recognize_card，
    只发单题切片图）、整页识别（vision_recognize_paper，只发整页试卷图）
    和测试连接探针（test_ping，64x64 纯色小图）
    能发图，其他地方一律不许出现 image_url。"""
    src = Path(llm_mod.__file__).read_text()
    # "image_url" 出现在 5 行里（每行 type + key 各一次），
    # 一行在第一阶段识别，一行在切题，一行在单题识别，一行在整页识别，
    # 一行在测试连接探针
    lines = [ln for ln in src.splitlines() if "image_url" in ln]
    assert len(lines) == 5, lines
    assert "data:image/png;base64,{PROBE_PNG_B64}" in src  # 探针图
    ve = src[src.index("async def vision_extract"):src.index("async def generate_solution_steps")]
    assert "image_url" in ve
    sl = src[src.index("async def vision_slice_regions"):src.index("async def generate_solution_steps")]
    assert "image_url" in sl
    rc = src[src.index("async def vision_recognize_card"):src.index("async def generate_solution_steps")]
    assert "image_url" in rc
    pp = src[src.index("async def _paper_recognize_once"):src.index("async def generate_solution_steps")]
    assert "image_url" in pp  # 整页识别：发图在 _paper_recognize_once（切条后每条调一次）


# ---------- 4. 识别完成后页面不再显示原图 ----------

def test_no_original_image_displayed_in_frontend():
    """前端静态检查（2026-12-03 15:30 Tristan 定：切题卡片里的切片图默认
    直接显示，不用点开；“看原图”折叠已删）：切片图用 sliceImgHtml 直接渲染
    <img>，加载失败显示“图加载失败，可重试”；原图用相对路径 /uploads/
    引用，不写死域名。"""
    html = Path(ROOT, "static/index.html").read_text()
    assert "sliceImgHtml" in html and "toggleOrig" not in html  # 切片图直接显示，不折叠
    assert "看原图" not in html
    assert "图加载失败" in html and "imgFail" in html
    assert "original_image" in html and "/uploads/" in html  # 相对路径，不写死域名
    for field in ("d-q-", "d-s-", "d-a-", "d-k-", "d-steps-"):
        assert field in html, field
