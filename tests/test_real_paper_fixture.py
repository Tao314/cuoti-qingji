"""科学 3.3 声音试卷做回归测试（2026-12-04 Tristan 批进公开库）。

图：tests/fixtures/science-sound-2.jpg，科学 3.3 声音试卷，
Tristan 2026-12-04 发的三张样本之一，逐张核过干净：姓名（ ）学号（ ）
栏是空的，没有填过的姓名、学号、分数，只有手写答案，可进公开仓库。
这张图是真实链路的陷阱集合：
- 横拍 90°：纸面顶边在照片右侧，内容是横着的；
- EXIF 方向却是 1（正常）：_store_original_image 认得出“有 EXIF”，
  orientation_status 会记 'ok'，但 EXIF 帮不上忙——方向只能靠上传前
  用户自己转正或审核页人工旋转（2026-12-03 定，不自动摆正）；
- 2026-12-03 去切题后：一张图就是一道题，上传直接识别；
  识别失败留 failed 卡（不建空题行之外的东西），整张图就是单题原图；
  crop-new 后端接口还在，可拿原图框选出卡片。
不真调 API。
"""
import asyncio
import io
import os
import sys
from pathlib import Path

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

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "science-sound-2.jpg")

# 存盘后是原图 1170x2080（2026-12-04 去压缩，不再压到 900x1600）；
# 上传只切题、不转图，切片保持竖条（不摆正）。bbox [x,y,w,h] 0-1000
# 相对坐标，裁剪加 3% 留白（每边扩 3%）。
# bbox [550,168,200,192] -> 宽 200/1000*1170*1.06=248，
# 高 192/1000*2080*1.06=423。
CROP_SIZE = (248, 423)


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


def _fixture_bytes():
    with open(FIXTURE, "rb") as f:
        return f.read()


def _upload(monkeypatch):
    """上传直接识别：识别先失败，留 1 张空文本 failed 卡（单题原图在）。"""
    _clean(1)

    async def _fail(*a, **k):
        raise llm_mod.LLMError("单题识别失败：模型没返回可用内容")

    monkeypatch.setattr(appmod.llm_mod, "vision_recognize_card", _fail)
    monkeypatch.setattr(appmod.llm_mod, "vision_slice_regions", _slice_fail)
    r = client.post("/api/questions/upload",
                    data={"profile": 1, "subject": "科学"},
                    files={"file": ("science-sound-2.jpg", _fixture_bytes(), "image/jpeg")})
    assert r.status_code == 200, r.text
    return r.json()


# ---------- 图本身：EXIF 帮不上忙 ----------
def test_fixture_is_real_sideways_paper_with_useless_exif(tmp_path):
    """1170x2080 的真照片，EXIF 方向=1（正常），内容却是横着的：
    原样存认得出“有 EXIF”就记 ok，但这张图的方向 EXIF 纠不过来，
    只能靠上传前用户自己转正或审核页人工旋转（不自动摆正）——
    这就是线上那批题的遭遇。"""
    assert os.path.exists(FIXTURE), "回归用图缺失：tests/fixtures/science-sound-2.jpg"
    im = Image.open(FIXTURE)
    assert im.size == (1170, 2080) and im.format == "JPEG"
    assert im.getexif().get(274) == 1
    dst = tmp_path / "stored.jpg"
    assert appmod._store_original_image(Path(FIXTURE), dst) is True
    # 原样存还是 1170x2080（去压缩后不再压到 900x1600）：内容仍是横着的，
    # EXIF 没把它摆正。
    assert dst.read_bytes() == Path(FIXTURE).read_bytes()
    assert Image.open(dst).size == (1170, 2080)


# ---------- 一张图一道题：上传直接识别，失败留卡 ----------
def test_upload_real_paper_one_card_whole_image(monkeypatch):
    """真图上传：一张图就是一道题——1 张卡、原图是整张原图（1170x2080，
    竖长条，不转图），识别失败时文本全空、不建分析任务；
    orientation_status='ok' 是因为有 EXIF，不是因为方向真摆正了，
    歪了等审核页手动旋转。"""
    data = _upload(monkeypatch)
    assert data["sliced_count"] == 1 and data["sliced_failed"] == 1
    qs = data["questions"]
    assert len(qs) == 1
    q = qs[0]
    assert q["original_image"].endswith(".jpg")
    assert q["original_sliced"] == 1 and q["needs_manual_crop"] == 0
    assert q["recognition_status"] == "failed"
    assert q["question_text"] == "" and q["correct_answer"] == ""
    assert q["orientation_status"] == "ok"  # 有 EXIF=1，方向靠人工
    assert client.get(f"/api/analysis/tasks?question_id={q['id']}").json() == []
    im = Image.open(appmod.UPLOAD_DIR / q["original_image"])
    assert im.size == (1170, 2080)  # 整张原图，竖长条（不摆正）
    # 附件：原图一行 original
    with appmod.conn() as c:
        atts = c.execute("SELECT file_path, file_type FROM attachments WHERE question_id=?",
                         (q["id"],)).fetchall()
        assert ("original", q["original_image"]) in [(a["file_type"], a["file_path"]) for a in atts]


# ---------- 识别失败：留卡，crop-new 还能框选出卡 ----------
def test_upload_real_paper_failed_keeps_card(monkeypatch):
    """识别失败：留 1 张 failed 卡、不建空题行之外的东西；sliced_failed=1，
    不再走切题/人工框选（manual_crop_sources 为空）；crop-new 后端接口
    还在，可拿这张卡的原图框选出卡片（248x423），非法框选切不了。"""
    _clean(1)  # 先清掉本档案的旧题再取 before：_upload 里也会清，
    # before 必须是不含旧题的空列表，否则“只多失败卡”断言会被旧题干扰。
    before = client.get("/api/questions?profile=1").json()
    data = _upload(monkeypatch)
    assert len(data["questions"]) == 1
    assert data["sliced_count"] == 1 and data["sliced_failed"] == 1
    assert data["manual_crop_sources"] == []
    assert len(client.get("/api/questions?profile=1").json()) == len(before) + 1  # 只多失败卡
    src = data["questions"][0]["original_image"]
    assert Image.open(appmod.UPLOAD_DIR / src).size == (1170, 2080)
    # 人工框选：横向图上的坐标直接切，[550,168,200,192] -> (248,423)
    r = client.post("/api/questions/crop-new", json={
        "profile": 1, "subject": "科学", "source_image": src,
        "bbox": [550, 168, 200, 192]})
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["original_image"].endswith("-crop.jpg")
    assert got["original_sliced"] == 1 and got["question_text"] == ""
    assert Image.open(appmod.UPLOAD_DIR / got["original_image"]).size == CROP_SIZE
    # 非法框选切不了
    r = client.post("/api/questions/crop-new", json={
        "profile": 1, "subject": "科学", "source_image": src,
        "bbox": [0, 0, 10, 10]})
    assert r.status_code == 400


# ---------- 人工切题 + 手动旋转兜底 ----------
def test_manual_crop_new_rotate_then_card(monkeypatch):
    """失败卡的原图（1170x2080 原样）：crop-new 直接按横向图坐标切出切片
    （248x423，竖条）；手动旋转按钮还在，切完左转 90° 变 423x248、
    再右转回 248x423，只动图不动文本；没识别文字，确认还是 400。"""
    data = _upload(monkeypatch)
    src = data["questions"][0]["original_image"]
    r = client.post("/api/questions/crop-new", json={
        "profile": 1, "subject": "科学", "source_image": src,
        "bbox": [550, 168, 200, 192]})
    assert r.status_code == 200, r.text
    got = r.json()
    assert Image.open(appmod.UPLOAD_DIR / got["original_image"]).size == CROP_SIZE
    r = client.post(f"/api/questions/{got['id']}/rotate",
                    json={"profile": 1, "direction": "left"})
    assert r.status_code == 200, r.text
    assert r.json()["orientation_status"] == "confirmed"
    assert Image.open(appmod.UPLOAD_DIR / got["original_image"]).size == (423, 248)
    r = client.post(f"/api/questions/{got['id']}/rotate",
                    json={"profile": 1, "direction": "right"})
    assert r.status_code == 200, r.text
    assert Image.open(appmod.UPLOAD_DIR / got["original_image"]).size == CROP_SIZE
    # 没识别文字：空确认还是 400；家长在确认表单里补填文本才能确认
    r = client.post(f"/api/questions/{got['id']}/confirm?profile=1", json={})
    assert r.status_code in (400, 422)  # 空确认进不了确认流程
    r = client.post(f"/api/questions/{got['id']}/confirm?profile=1", json={
        "question_text": "⑦ 抖空竹是国家级非物质文化遗产。", "correct_answer": "B"})
    assert r.status_code == 200, r.text
