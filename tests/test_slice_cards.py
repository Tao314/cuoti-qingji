"""直接识别上传验收（2026-12-03 Tristan 定：不用切图了，直接识别）：
- 一张图就是一道题：上传直接建 1 张卡、立刻调单题识别填文本；
- 识别失败也留卡（recognition_status='failed'），卡上可重试识别或手动填；
- 同一张图重复上传不重复建卡（回已有的卡，duplicates=1）；
- 切题提示词在设置页可改（slice key 留着不用，走 ai_prompt_configs）；
- 卡片里单题原图直接渲染（<img>，不是折叠块）；
- 验收样本：tests/fixtures/yuwen-unit1-local.jpg（语文第一单元试卷局部，
  摆正的、清晰的，无孩子个人信息，可进推单）。
_llm 层全部 mock，不联网、不用真 Key。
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
LOCAL_FIXTURE = Path(ROOT, "tests", "fixtures", "yuwen-unit1-local.jpg")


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
    # 随机噪声 1000x1000：切片 sha 不撞共享测试库里的旧卡。
    Image.frombytes("RGB", (1000, 1000), os.urandom(1000 * 1000 * 3)).save(b, "JPEG")
    return b.getvalue()


def _recognize_fake(**fields):
    """单题识别 mock：一张图认出一道题（规范化后的单题字段）。"""
    out = {"question_text": "昆虫的复眼由许多小眼组成，（ ）作用。",
           "student_answer": "迟钝", "correct_answer": "灵敏", "is_wrong": True,
           "options": ["A. 灵敏", "B. 迟钝"],
           "error_type": "概念不清", "error_reason": "复眼的作用没弄懂",
           "knowledge_points": [], "answer_status": "confident",
           "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}
    out.update(fields)

    async def fake(*a, **k):
        return dict(out)
    return fake


def _recognize_fail(monkeypatch, msg="单题识别失败"):
    async def fake(*a, **k):
        raise llm_mod.LLMError(msg)

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", fake)


def _upload(monkeypatch, data, subject="语文", profile=1):
    r = client.post("/api/questions/upload", data={"profile": profile, "subject": subject},
                    files={"file": ("t.jpg", data, "image/jpeg")})
    assert r.status_code == 200, r.text
    return r.json()


def _count(profile=1):
    with appmod.conn() as c:
        return c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=?",
                         (profile,)).fetchone()[0]


# ---------- 切题提示词在设置页 ----------
def test_slice_prompt_in_settings():
    """设置页“提示词设置”里有切题环节：任务说明写清按题切、bbox 0～1000、
    失败不兜底整张图、不重复、不出空卡；格式段固定只读。"""
    stages = {s["prompt_key"]: s for s in client.get("/api/prompts").json()["stages"]}
    assert "slice" in stages
    s = stages["slice"]
    for frag in ("只定位区域", "不识别文字", "不给答案", "[x1,y1,x2,y2]",
                 "不要重复框", "框不出来", "null", "failed", "返回空数组"):
        assert frag in s["task_instruction"], frag
    assert s["format_prompt"].startswith("以下输出格式为固定约束，优先级高于上面的任务说明")
    assert "每道题只有 2 个字段" in s["format_prompt"]
    assert "bbox" in s["format_prompt"] and "bbox_status" in s["format_prompt"]
    assert "question_text" not in s["format_prompt"]  # 切题只要区域，不要文本
    assert s["task_instruction"] == s["default_instruction"]


def test_slice_prompt_editable_and_restorable():
    """切题任务说明可改、可恢复默认；改完格式段不动。"""
    new_task = "测试改的切题任务说明：按题切，bbox 0～1000。"
    r = client.put("/api/prompts/slice", json={"task_instruction": new_task})
    assert r.status_code == 200, r.text
    stages = {s["prompt_key"]: s for s in client.get("/api/prompts").json()["stages"]}
    assert stages["slice"]["task_instruction"] == new_task
    assert stages["slice"]["is_custom"] is True
    assert "每道题只有 2 个字段" in stages["slice"]["format_prompt"]
    r = client.post("/api/prompts/slice/restore")
    assert r.status_code == 200, r.text
    stages = {s["prompt_key"]: s for s in client.get("/api/prompts").json()["stages"]}
    assert stages["slice"]["task_instruction"] == llm_mod.SLICE_TASK_PROMPT
    assert stages["slice"]["is_custom"] is False


def test_slice_call_uses_slice_key(monkeypatch, tmp_path):
    """切题调用走 build_system_prompt("slice")，不走识别的 key：
    系统提示词是切题任务 + 切题格式，不含识别的任务说明。"""
    captured = []

    async def fake_fallback(messages, config, total_timeout, **kw):
        captured.append(messages)
        return json.dumps({"questions": [{"bbox": [0, 0, 1000, 1000],
                                          "bbox_status": "ok"}]}, ensure_ascii=False), "x"

    monkeypatch.setattr(llm_mod, "_vision_with_fallback", fake_fallback)
    img = tmp_path / "t.jpg"
    img.write_bytes(_img_bytes())
    out = asyncio.run(llm_mod.vision_slice_regions(
        str(img), config={"provider": "deepseek", "base_url": "x", "api_key": "k",
                          "vision_model": "deepseek-flash"}))
    assert len(out["regions"]) == 1
    system = captured[0][0]["content"]
    assert "只定位区域" in system and "每道题只有 2 个字段" in system
    assert "把图片里的每一道题识别出来" not in system  # 识别的任务说明，不走
    assert "question_text" not in system


# ---------- 一张图一道题：上传直接识别 ----------
def test_upload_one_image_one_recognized_card(monkeypatch):
    """一张图就是一道题：上传直接建 1 张卡、立刻单题识别填文本；
    原图就是整张上传图（不是裁出来的切片），不建分析任务（确认时才建）。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fake())
    d = _upload(monkeypatch, _img_bytes())
    assert d["sliced_count"] == 1 and d["sliced_failed"] == 0
    assert len(d["questions"]) == 1
    q = d["questions"][0]
    assert q["original_image"].endswith(".jpg")
    assert q["original_sliced"] == 1 and q["needs_manual_crop"] == 0
    assert q["question_text"] == "昆虫的复眼由许多小眼组成，（ ）作用。"
    assert q["student_answer"] == "迟钝" and q["correct_answer"] == "灵敏"
    assert q["is_wrong"] is True
    assert q["recognition_status"] == "draft"
    assert client.get(f"/api/analysis/tasks?question_id={q['id']}").json() == []


def test_recognize_failed_keeps_failed_card(monkeypatch):
    """识别失败也留卡：1 张 failed 卡（文本空、可重试识别或手动填），
    不建空题行之外的东西，库里只多这一行。"""
    _clean(1)
    before = _count()
    _recognize_fail(monkeypatch, "单题识别失败：模型没返回可用内容")
    d = _upload(monkeypatch, _img_bytes())
    assert len(d["questions"]) == 1
    assert d["sliced_count"] == 1 and d["sliced_failed"] == 1
    q = d["questions"][0]
    assert q["recognition_status"] == "failed"
    assert q["question_text"] == "" and q["correct_answer"] == ""
    assert q["original_image"].endswith(".jpg")
    assert (appmod.UPLOAD_DIR / q["original_image"]).exists()
    assert d["manual_crop_sources"] == []
    assert _count() == before + 1


def test_reupload_same_image_no_duplicate_cards(monkeypatch):
    """同一张图重复上传：不重复建卡，第二遍回已有的卡、duplicates=1，
    也不 500，给一句“已经传过了”。"""
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fake())
    data = _img_bytes()
    d1 = _upload(monkeypatch, data)
    assert len(d1["questions"]) == 1
    before = _count()
    d2 = _upload(monkeypatch, data)
    assert len(d2["questions"]) == 1
    assert d2["questions"][0]["id"] == d1["questions"][0]["id"]
    assert d2["duplicates"] == 1
    assert "已经传过了" in d2.get("message", "")
    assert _count() == before


def test_reupload_failed_card_recognizes_again(monkeypatch):
    """失败卡重传同一张图：失败草稿不挡去重，再认一次，认出来就建新卡
    （旧的失败卡还在，可一键清理）。"""
    _clean(1)
    _recognize_fail(monkeypatch, "单题识别失败：模型没返回可用内容")
    data = _img_bytes()
    d1 = _upload(monkeypatch, data)
    assert d1["questions"][0]["recognition_status"] == "failed"
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fake())
    d2 = _upload(monkeypatch, data)
    assert len(d2["questions"]) == 1
    assert d2["questions"][0]["id"] != d1["questions"][0]["id"]
    assert d2["questions"][0]["recognition_status"] == "draft"
    assert d2["duplicates"] == 0


# ---------- 卡片里切片图直接渲染 ----------
def test_slice_image_rendered_inline_in_card():
    """前端冒烟：草稿卡片 HTML 里切片图是直接渲染的 <img>（max-width:100%
    自适应、加载失败有提示），不是 display:none 的折叠块；“看原图”
    折叠和 toggleOrig 已删。"""
    html = Path(ROOT, "static", "index.html").read_text(encoding="utf-8")
    assert "function sliceImgHtml" in html
    i = html.index("function sliceImgHtml")
    body = html[i:i + 900]
    assert "<img src=" in body and "max-width:100%" in body
    assert "display:none" not in body
    assert "onerror=\"imgFail(this)\"" in body and "图加载失败" in html
    assert "toggleOrig" not in html and "看原图" not in html
    assert "sliceImgHtml(q)" in html  # 草稿卡直接调它渲染


# ---------- 本地验收样本：一张图一道题 ----------
def test_local_fixture_one_image_one_card(monkeypatch):
    """Tristan 发的语文第一单元试卷局部（yuwen-unit1-local.jpg，摆正的、
    清晰的）：一张图就是一道题，上传直接识别出 1 张卡，卡片里直接预览原图。"""
    assert LOCAL_FIXTURE.exists(), "验收样本缺失：tests/fixtures/yuwen-unit1-local.jpg"
    _clean(1)
    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _recognize_fake())
    data = LOCAL_FIXTURE.read_bytes()
    d = _upload(monkeypatch, data)
    assert d["sliced_count"] == 1 and d["sliced_failed"] == 0
    assert len(d["questions"]) == 1
    q = d["questions"][0]
    assert q["original_image"].endswith(".jpg")
    assert q["original_sliced"] == 1
    assert q["question_text"] == "昆虫的复眼由许多小眼组成，（ ）作用。"
    assert (appmod.UPLOAD_DIR / q["original_image"]).exists()
