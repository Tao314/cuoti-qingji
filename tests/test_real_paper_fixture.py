"""昨天那张语文第一单元测试卷做回归测试（2026-12-03 Tristan 定）。

图：tests/fixtures/yuwen-unit1-test.jpg，小学语文第一单元测试卷，
Tristan 2026-12-02 拍的，线上那批待人工切题的题已删，改用这张图本地测。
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

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "yuwen-unit1-test.jpg")

# 图上 5 道题（题干/答案按照片原文；三-2 的“（灵敏）”是孩子手写漏进题干的）。
QUESTIONS = [
    {"question_text": "1. 池塘里，一对彩色的（鸳鸯）正（）地游过，（）与空中的（）相互对望。",
     "student_answer": "鸳鸯", "is_wrong": False,
     "bbox": [550, 168, 200, 192]},
    {"question_text": "2. 春日的公园里，（）轻拂，湖面的冰正要（），我（）拿起相机，想留住它给冰的样子。",
     "student_answer": "微风", "is_wrong": False,
     "bbox": [410, 168, 90, 192]},
    {"question_text": "3. 两个小朋友为谁先（）玩具发生了（），直到双方的妈妈出现才（）吵闹。",
     "student_answer": "兑换", "is_wrong": True,
     "bbox": [256, 168, 85, 192]},
    {"question_text": "1. 下列词语读音、字形都正确的一项是（）",
     "student_answer": "D", "is_wrong": False,
     "options": ["A. 崇高(chóng) 姿势 乌黑", "B. 冗长(rǒng) 逄逢 本领",
                 "C. 蝉蜕(tìn) 画家 活泼", "D. 褐色(hè) 肿胀 纤细"],
     "bbox": [68, 216, 120, 168]},
    {"question_text": "2. 凡是有复眼的昆虫，视觉都很（灵敏）。",
     "student_answer": "灵敏", "is_wrong": True,
     "bbox": [214, 577, 85, 192]},
]

# 存盘后是原图 1170x2081（2026-12-04 去压缩，不再压到 900x1600）；
# 上传只切题、不转图，切片保持竖条（不摆正）。bbox [x,y,w,h] 0-1000
# 相对坐标，裁剪加 3% 留白（每边扩 3%）。
# 234x400 -> 248x424；105x400 -> 112x424；99x400 -> 105x424；
# 140x350 -> 149x370；99x400 -> 105x424。
SLICE_SIZES = [(248, 424), (112, 424), (105, 424), (149, 370), (105, 424)]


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
                    data={"profile": 1, "subject": "语文"},
                    files={"file": ("yuwen-unit1-test.jpg", _fixture_bytes(), "image/jpeg")})
    assert r.status_code == 200, r.text
    return r.json()


# ---------- 图本身：EXIF 帮不上忙 ----------
def test_fixture_is_real_sideways_paper_with_useless_exif(tmp_path):
    """1170x2081 的真照片，EXIF 方向=1（正常），内容却是横着的：
    原样存认得出“有 EXIF”就记 ok，但这张图的方向 EXIF 纠不过来，
    只能靠上传前用户自己转正或审核页人工旋转（不自动摆正）——
    这就是线上那批题的遭遇。"""
    assert os.path.exists(FIXTURE), "回归用图缺失：tests/fixtures/yuwen-unit1-test.jpg"
    im = Image.open(FIXTURE)
    assert im.size == (1170, 2081) and im.format == "JPEG"
    assert im.getexif().get(274) == 1
    dst = tmp_path / "stored.jpg"
    assert appmod._store_original_image(Path(FIXTURE), dst) is True
    # 原样存还是 1170x2081（去压缩后不再压到 900x1600）：内容仍是横着的，
    # EXIF 没把它摆正。
    assert dst.read_bytes() == Path(FIXTURE).read_bytes()
    assert Image.open(dst).size == (1170, 2081)


# ---------- 一张图一道题：上传直接识别，失败留卡 ----------
def test_upload_real_paper_one_card_whole_image(monkeypatch):
    """真图上传：一张图就是一道题——1 张卡、原图是整张原图（1170x2081，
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
    assert im.size == (1170, 2081)  # 整张原图，竖长条（不摆正）
    # 附件：原图一行 original
    with appmod.conn() as c:
        atts = c.execute("SELECT file_path, file_type FROM attachments WHERE question_id=?",
                         (q["id"],)).fetchall()
        assert ("original", q["original_image"]) in [(a["file_type"], a["file_path"]) for a in atts]


# ---------- 识别失败：留卡，crop-new 还能框选出卡 ----------
def test_upload_real_paper_failed_keeps_card(monkeypatch):
    """识别失败：留 1 张 failed 卡、不建空题行之外的东西；sliced_failed=1，
    不再走切题/人工框选（manual_crop_sources 为空）；crop-new 后端接口
    还在，可拿这张卡的原图框选出卡片（248x424），非法框选切不了。"""
    _clean(1)  # 先清掉本档案的旧题再取 before：_upload 里也会清，
    # before 必须是不含旧题的空列表，否则“只多失败卡”断言会被旧题干扰。
    before = client.get("/api/questions?profile=1").json()
    data = _upload(monkeypatch)
    assert len(data["questions"]) == 1
    assert data["sliced_count"] == 1 and data["sliced_failed"] == 1
    assert data["manual_crop_sources"] == []
    assert len(client.get("/api/questions?profile=1").json()) == len(before) + 1  # 只多失败卡
    src = data["questions"][0]["original_image"]
    assert Image.open(appmod.UPLOAD_DIR / src).size == (1170, 2081)
    # 人工框选：横向图上的坐标直接切，[550,168,200,192] -> (248,424)
    r = client.post("/api/questions/crop-new", json={
        "profile": 1, "subject": "语文", "source_image": src,
        "bbox": [550, 168, 200, 192]})
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["original_image"].endswith("-crop.jpg")
    assert got["original_sliced"] == 1 and got["question_text"] == ""
    assert Image.open(appmod.UPLOAD_DIR / got["original_image"]).size == (248, 424)
    # 非法框选切不了
    r = client.post("/api/questions/crop-new", json={
        "profile": 1, "subject": "语文", "source_image": src,
        "bbox": [0, 0, 10, 10]})
    assert r.status_code == 400


# ---------- 人工切题 + 手动旋转兜底 ----------
def test_manual_crop_new_rotate_then_card(monkeypatch):
    """失败卡的原图（1170x2081 原样）：crop-new 直接按横向图坐标切出切片
    （248x424，竖条）；手动旋转按钮还在，切完左转 90° 变 424x248、
    再右转回 248x424，只动图不动文本；没识别文字，确认还是 400。"""
    data = _upload(monkeypatch)
    src = data["questions"][0]["original_image"]
    r = client.post("/api/questions/crop-new", json={
        "profile": 1, "subject": "语文", "source_image": src,
        "bbox": [550, 168, 200, 192]})
    assert r.status_code == 200, r.text
    got = r.json()
    assert Image.open(appmod.UPLOAD_DIR / got["original_image"]).size == (248, 424)
    r = client.post(f"/api/questions/{got['id']}/rotate",
                    json={"profile": 1, "direction": "left"})
    assert r.status_code == 200, r.text
    assert r.json()["orientation_status"] == "confirmed"
    assert Image.open(appmod.UPLOAD_DIR / got["original_image"]).size == (424, 248)
    r = client.post(f"/api/questions/{got['id']}/rotate",
                    json={"profile": 1, "direction": "right"})
    assert r.status_code == 200, r.text
    assert Image.open(appmod.UPLOAD_DIR / got["original_image"]).size == (248, 424)
    # 没识别文字：空确认还是 400；家长在确认表单里补填文本才能确认
    r = client.post(f"/api/questions/{got['id']}/confirm?profile=1", json={})
    assert r.status_code in (400, 422)  # 空确认进不了确认流程
    r = client.post(f"/api/questions/{got['id']}/confirm?profile=1", json={
        "question_text": "1. 池塘里", "correct_answer": "鸳鸯"})
    assert r.status_code == 200, r.text
