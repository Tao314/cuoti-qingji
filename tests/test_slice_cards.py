"""第一步切题建卡验收（2026-12-03 Tristan 定）：
- 卡片数 = 成功切出的题目数，一题一卡，不多不少；
- 重叠 bbox 去重、同一张图重复上传不重复建卡；
- 没切出来的不建空卡，只提示“有 N 道没切出来”+ 待人工切题；
- 切题提示词在设置页可改（slice key，走 ai_prompt_configs）；
- 卡片里切片图直接渲染（<img>，不是折叠块）；
- 验收样本：tests/fixtures/yuwen-unit1-local.jpg（语文第一单元试卷局部，
  摆正的、清晰的，4 道题，无孩子个人信息，可进推单）。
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


def _slice_fake(regions):
    async def fake(*a, **k):
        return {"regions": regions, "recognition_warnings": [],
                "ai_raw_json": "{}", "vision_model_used": "deepseek-flash"}
    return fake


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


# ---------- 卡片数 = 切出的题数 ----------
def test_upload_cards_equal_slices(monkeypatch):
    """切出 3 道 → 3 张卡片，一题一卡；卡片只有切片图、文本全空、不建分析任务。"""
    _clean(1)
    regions = [{"bbox": [0, 0, 1000, 333], "bbox_status": "ok"},
               {"bbox": [0, 333, 1000, 333], "bbox_status": "ok"},
               {"bbox": [0, 666, 1000, 334], "bbox_status": "ok"}]
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_fake(regions))
    d = _upload(monkeypatch, _img_bytes())
    assert d["sliced_count"] == 3 and d["sliced_failed"] == 0
    assert len(d["questions"]) == 3
    for q in d["questions"]:
        assert q["original_image"].endswith("-crop.jpg")
        assert q["original_sliced"] == 1 and q["needs_manual_crop"] == 0
        assert q["question_text"] == "" and q["correct_answer"] == ""
        assert client.get(f"/api/analysis/tasks?question_id={q['id']}").json() == []
    assert len({q["original_image"] for q in d["questions"]}) == 3


def test_overlapping_bboxes_dedup_to_one_card(monkeypatch):
    """重叠 bbox 算同一道题：IoU 过高（0.96）只留一张卡；中心点几乎相同
    的也只留一张。"""
    _clean(1)
    regions = [{"bbox": [0, 0, 1000, 500], "bbox_status": "ok"},
               {"bbox": [0, 10, 1000, 500], "bbox_status": "ok"},   # IoU ~0.96
               {"bbox": [5, 5, 990, 490], "bbox_status": "ok"}]     # 中心几乎相同
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_fake(regions))
    d = _upload(monkeypatch, _img_bytes())
    assert len(d["questions"]) == 1
    assert d["sliced_count"] == 1


def test_all_bboxes_failed_no_cards(monkeypatch):
    """全失败：0 张卡片、不建空题行；上传结果写清“有 2 道没切出来”，
    整张图留下来给人工框选。"""
    _clean(1)
    before = _count()
    regions = [{"bbox": None, "bbox_status": "failed"},
               {"bbox": None, "bbox_status": "failed"}]
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_fake(regions))
    d = _upload(monkeypatch, _img_bytes())
    assert d["questions"] == []
    assert d["sliced_count"] == 0 and d["sliced_failed"] == 2
    assert "2 道没切出来" in d.get("message", "")
    assert d["manual_crop_sources"]
    assert (appmod.UPLOAD_DIR / d["manual_crop_sources"][0]).exists()
    assert _count() == before


def test_reupload_same_image_no_duplicate_cards(monkeypatch):
    """同一张图重复上传：不重复建卡，第二遍 0 张新卡、duplicates=2，
    也不 500，给一句“已经切过卡片了”。"""
    _clean(1)
    regions = [{"bbox": [0, 0, 1000, 500], "bbox_status": "ok"},
               {"bbox": [0, 500, 1000, 500], "bbox_status": "ok"}]
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_fake(regions))
    data = _img_bytes()
    d1 = _upload(monkeypatch, data)
    assert len(d1["questions"]) == 2
    before = _count()
    d2 = _upload(monkeypatch, data)
    assert d2["questions"] == []
    assert d2["duplicates"] == 2
    assert "已经切过卡片了" in d2.get("message", "")
    assert _count() == before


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


# ---------- 本地验收样本：4 道题 → 4 张卡片 ----------
def test_local_fixture_four_questions_four_cards(monkeypatch):
    """Tristan 发的语文第一单元试卷局部（yuwen-unit1-local.jpg，摆正的、
    清晰的，4 道题）：mock 视觉回 4 个 bbox → 4 张卡片，一题一卡，
    卡片里直接预览切片图。"""
    assert LOCAL_FIXTURE.exists(), "验收样本缺失：tests/fixtures/yuwen-unit1-local.jpg"
    _clean(1)
    regions = [{"bbox": [0, 0, 1000, 250], "bbox_status": "ok"},
               {"bbox": [0, 250, 1000, 250], "bbox_status": "ok"},
               {"bbox": [0, 500, 1000, 250], "bbox_status": "ok"},
               {"bbox": [0, 750, 1000, 250], "bbox_status": "ok"}]
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_fake(regions))
    data = LOCAL_FIXTURE.read_bytes()
    d = _upload(monkeypatch, data)
    assert d["sliced_count"] == 4 and d["sliced_failed"] == 0
    assert len(d["questions"]) == 4
    for q in d["questions"]:
        assert q["original_image"].endswith("-crop.jpg")
        assert q["original_sliced"] == 1
        assert q["question_text"] == ""
        assert (appmod.UPLOAD_DIR / q["original_image"]).exists()
    assert len({q["original_image"] for q in d["questions"]}) == 4
