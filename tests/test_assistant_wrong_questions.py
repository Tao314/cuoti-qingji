"""Kristen 批卷错题输入口（2026-12-13 Tristan 定）。

登录后先 GET context 确认孩子/学科/错因，再 POST 批量录入错题：
默认待确认、confirm=true 直接入库、request_id 幂等、整批事务、
题干判重只警告不拦截、不建 AI 分析任务。
"""
import json
import os
import sys
import uuid
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)
PROFILE = 2  # 四年级孩子


def _clean(profile=PROFILE):
    with appmod.conn() as c:
        qids = [r[0] for r in c.execute(
            "SELECT id FROM questions WHERE profile_id=?", (profile,))]
        for qid in qids:
            c.execute("DELETE FROM question_knowledge_points WHERE question_id=?", (qid,))
            c.execute("DELETE FROM question_relations WHERE question_id=? OR related_question_id=?",
                      (qid, qid))
            c.execute("DELETE FROM ai_tasks WHERE question_id=?", (qid,))
            c.execute("DELETE FROM reviews WHERE question_id=?", (qid,))
            c.execute("DELETE FROM ai_qa WHERE question_id=?", (qid,))
            c.execute("DELETE FROM admin_reviews WHERE question_id=?", (qid,))
            c.execute("DELETE FROM attachments WHERE question_id=?", (qid,))
            c.execute("DELETE FROM question_edits WHERE question_id=?", (qid,))
        c.execute("DELETE FROM questions WHERE variant_of IN "
                  "(SELECT id FROM questions WHERE profile_id=?)", (profile,))
        c.execute("DELETE FROM questions WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM assistant_wrong_question_requests WHERE profile_id=?", (profile,))
        c.execute("DELETE FROM review_sessions WHERE profile_id=?", (profile,))


def _question(**over):
    q = {
        "card_no": "1",
        "question_no": "5",
        "question_text": "北京到青岛全程 653 千米，第二段路程的速度是多少？",
        "options": ["①②③", "①②③④", "①③⑤", "①②⑤"],
        "figure_text": "无配图",
        "student_answer": "D",
        "correct_answer": "C",
        "error_reason": "漏用了第一段已行驶的 188 千米，误选无关信息。",
        "error_type": "知识点遗漏",
        "error_type_secondary": "审题理解错误",
        "explanation": "第二段路程为 653-188=465 千米，再除以 5 小时。",
        "topic_knowledge_points": ["筛选有用信息", "速度=路程÷时间"],
        "knowledge_points": ["去括号"],
        "solution_steps": ["653-188=465（千米）", "465÷5=93（千米/时）"],
        "difficulty": "easy",
        "user_note": "批卷备注",
    }
    q.update(over)
    return q


def _payload(questions=None, **over):
    body = {
        "profile_id": PROFILE,
        "subject": "数学",
        "source_title": "四年级数学单元卷",
        "source_date": "2026-12-13",
        "request_id": f"test-{uuid.uuid4().hex}",
        "confirm": False,
        "questions": questions if questions is not None else [_question()],
    }
    body.update(over)
    return body


def _row(qid):
    with appmod.conn() as c:
        return dict(c.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())


def test_assistant_endpoints_require_login():
    anon = TestClient(appmod.app)
    assert anon.get("/api/assistant/wrong-question-context").status_code == 401
    assert anon.post("/api/assistant/wrong-questions", json=_payload()).status_code == 401


def test_assistant_context_lists_profiles_subjects_and_error_types():
    r = client.get("/api/assistant/wrong-question-context")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["profiles"]
    assert all({"id", "name", "grade", "subjects"} <= set(p) for p in body["profiles"])
    assert "数学" in next(p for p in body["profiles"] if p["id"] == PROFILE)["subjects"]
    assert "计算操作错误" in [t["name"] for t in body["error_types"]]
    assert body["difficulty_values"] == ["easy", "normal", "hard"]
    assert body["example"]["request_id"]
    assert body["example"]["questions"][0]["explanation"]


def test_assistant_default_pending_and_fields_complete():
    _clean()
    body = _payload()
    r = client.post("/api/assistant/wrong-questions", json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["created_count"] == 1
    assert out["collection_status"] == "pending_collected"
    assert out["idempotent_replay"] is False
    qid = out["question_ids"][0]
    assert out["questions"][0]["id"] == qid
    assert out["questions"][0]["card_no"] == "1"
    assert out["questions"][0]["duplicate_of"] is None
    assert out["questions"][0]["collection_status"] == "pending_collected"
    assert out["questions"][0]["knowledge_point_links"][0]["name"] == "去括号与分配律"
    assert out["questions"][0]["knowledge_points_unlinked"] == [
        "筛选有用信息", "速度=路程÷时间"]
    row = _row(qid)
    assert row["profile_id"] == PROFILE and row["subject"] == "数学"
    assert row["recognition_status"] == "draft"
    assert row["collection_status"] == "pending_collected"
    assert not row["collected_at"]
    assert row["is_wrong"] == 1
    assert row["analysis_status"] == "success"
    assert row["muse_reviewed"] == 1 and row["parent_reviewed"] == 0
    assert row["answer_status"] == "confident" and row["confidence"] == "high"
    assert row["card_no"] == "1" and row["figure_text"] == "无配图"
    assert row["student_answer"] == "D" and row["correct_answer"] == "C"
    assert row["error_type"] == "知识点遗漏"
    assert row["error_type_secondary"] == "审题理解错误"
    assert row["explanation"].startswith("第二段路程")
    assert json.loads(row["topic_knowledge_points"]) == ["筛选有用信息", "速度=路程÷时间"]
    assert json.loads(row["knowledge_points"]) == ["去括号与分配律"]  # 别名归一为标准库正式名
    assert json.loads(row["solution_steps"])[0].startswith("653-188")
    assert json.loads(row["options"]) == ["A. ①②③", "B. ①②③④", "C. ①③⑤", "D. ①②⑤"]
    assert row["difficulty"] == "simple"  # 输入 easy，库内沿用现有 simple
    assert row["user_note"] == "批卷备注"
    raw = json.loads(row["ai_raw_json"])
    assert raw["source"] == "kristen-grading"
    assert raw["request_id"] == body["request_id"]
    assert raw["source_title"] == "四年级数学单元卷"
    assert raw["source_date"] == "2026-12-13"
    assert raw["submitted_by"] == "admin" and raw["question_no"] == "5"
    with appmod.conn() as c:
        assert c.execute("SELECT COUNT(*) FROM ai_tasks WHERE question_id=?",
                         (qid,)).fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM question_knowledge_points WHERE question_id=?",
                         (qid,)).fetchone()[0] == 1


def test_assistant_confirm_true_collects_with_collected_at_and_blank_student_answer():
    _clean()
    r = client.post("/api/assistant/wrong-questions", json=_payload(
        [_question(student_answer="", error_reason="整道题漏做，没有写答案。")],
        confirm=True))
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["collection_status"] == "collected"
    row = _row(out["question_ids"][0])
    assert row["student_answer"] == "" and row["is_wrong"] == 1
    assert row["recognition_status"] == "confirmed"
    assert row["collection_status"] == "collected"
    assert (row["collected_at"] or "").startswith(date.today().isoformat())
    assert row["parent_reviewed"] == 1
    assert row["next_review_date"]


def test_assistant_error_type_normalized_without_losing_reason():
    _clean()
    reason = "竖式计算时进位算错，得到 45400。"
    r = client.post("/api/assistant/wrong-questions", json=_payload([
        _question(error_type="不存在的分类", error_type_secondary="粗心失误",
                  error_reason=reason)]))
    assert r.status_code == 200, r.text
    row = _row(r.json()["question_ids"][0])
    assert row["error_type"] == "计算操作错误"
    assert row["error_type_secondary"] == "注意检查不足"
    assert row["error_reason"] == reason


def test_assistant_whole_batch_validation_failure_inserts_nothing():
    _clean()
    body = _payload([
        _question(card_no="1", question_text="第一道批卷错题，计算 12×13。"),
        _question(card_no="2", question_text="第二道批卷错题，计算 14×15。",
                  difficulty="very-hard"),
    ])
    r = client.post("/api/assistant/wrong-questions", json=body)
    assert r.status_code == 400, r.text
    with appmod.conn() as c:
        assert c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=?",
                         (PROFILE,)).fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM assistant_wrong_question_requests "
                         "WHERE request_id=?", (body["request_id"],)).fetchone()[0] == 0
    # 校验失败不占 request_id：改好后同号重发可以成功。
    body["questions"][1]["difficulty"] = "hard"
    r2 = client.post("/api/assistant/wrong-questions", json=body)
    assert r2.status_code == 200, r2.text
    assert r2.json()["created_count"] == 2


def test_assistant_request_id_idempotent_replay():
    _clean()
    body = _payload()
    first = client.post("/api/assistant/wrong-questions", json=body)
    assert first.status_code == 200, first.text
    second = client.post("/api/assistant/wrong-questions", json=body)
    assert second.status_code == 200, second.text
    assert second.json()["idempotent_replay"] is True
    assert second.json()["question_ids"] == first.json()["question_ids"]
    with appmod.conn() as c:
        assert c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=?",
                         (PROFILE,)).fetchone()[0] == 1


def test_assistant_duplicate_warning_links_but_does_not_block():
    _clean()
    first = client.post("/api/assistant/wrong-questions", json=_payload())
    assert first.status_code == 200, first.text
    first_id = first.json()["question_ids"][0]
    second = client.post("/api/assistant/wrong-questions", json=_payload())
    assert second.status_code == 200, second.text
    out = second.json()
    assert out["created_count"] == 1
    assert out["questions"][0]["duplicate_of"] == first_id
    with appmod.conn() as c:
        assert c.execute(
            "SELECT COUNT(*) FROM question_relations WHERE relation_type='duplicate' "
            "AND ((question_id=? AND related_question_id=?) OR "
            "(question_id=? AND related_question_id=?))",
            (first_id, out["question_ids"][0], out["question_ids"][0], first_id),
        ).fetchone()[0] == 1


def test_assistant_rejects_bad_profile_subject_and_batch_size():
    _clean()
    assert client.post("/api/assistant/wrong-questions",
                       json=_payload(profile_id=999999)).status_code == 404
    assert client.post("/api/assistant/wrong-questions",
                       json=_payload(subject="不存在的学科")).status_code == 400
    assert client.post("/api/assistant/wrong-questions",
                       json=_payload(questions=[])).status_code == 400
    assert client.post("/api/assistant/wrong-questions",
                       json=_payload(questions=[_question()] * 51)).status_code == 400
    with appmod.conn() as c:
        assert c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=?",
                         (PROFILE,)).fetchone()[0] == 0


def test_assistant_context_gives_kp_candidates_for_grade_and_subject():
    r = client.get(f"/api/assistant/wrong-question-context?profile_id={PROFILE}&subject=数学")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["knowledge_point_context"]["profile_id"] == PROFILE
    assert body["knowledge_point_context"]["subject"] == "数学"
    cand = {c["id"]: c for c in body["knowledge_point_candidates"]}
    assert cand["math-alg-distributive"]["name"] == "去括号与分配律"
    assert "external_id" in cand["math-alg-distributive"]
    # 初三专属点不进四年级候选（年级口径与匹配一致）。
    assert "math-geo-pythagoras" not in cand
    bad = client.get(f"/api/assistant/wrong-question-context?profile_id={PROFILE}&subject=物理")
    assert bad.status_code == 400, bad.text


def test_assistant_kp_by_id_links_standard_library():
    _clean()
    r = client.post("/api/assistant/wrong-questions", json=_payload([
        _question(knowledge_points=["math-alg-distributive"],
                  topic_knowledge_points=["去括号"])]))
    assert r.status_code == 200, r.text
    q = r.json()["questions"][0]
    assert [link["id"] for link in q["knowledge_point_links"]] == ["math-alg-distributive"]
    assert q["knowledge_point_links"][0]["name"] == "去括号与分配律"
    assert q["knowledge_point_links"][0]["is_primary"] is True
    assert q["knowledge_points_unlinked"] == []
    assert q["kp_match_status"] == "matched"
    row = _row(q["id"])
    assert json.loads(row["knowledge_points"]) == ["去括号与分配律"]
    assert json.loads(row["topic_knowledge_points"]) == ["去括号与分配律"]
    with appmod.conn() as c:
        links = c.execute(
            "SELECT knowledge_point_id, is_primary FROM question_knowledge_points "
            "WHERE question_id=?", (q["id"],)).fetchall()
    assert [(x[0], x[1]) for x in links] == [("math-alg-distributive", 1)]


def test_assistant_kp_by_name_and_alias_links_standard_library():
    _clean()
    r = client.post("/api/assistant/wrong-questions", json=_payload([
        _question(knowledge_points=["去括号与分配律"],
                  topic_knowledge_points=["分配律"])]))
    assert r.status_code == 200, r.text
    q = r.json()["questions"][0]
    assert [link["id"] for link in q["knowledge_point_links"]] == ["math-alg-distributive"]
    assert q["knowledge_points_unlinked"] == []


def test_assistant_kp_unmatched_keeps_original_text_pending():
    _clean()
    r = client.post("/api/assistant/wrong-questions", json=_payload([
        _question(knowledge_points=["不存在的知识点甲"],
                  topic_knowledge_points=["不存在的知识点乙"])]))
    assert r.status_code == 200, r.text
    q = r.json()["questions"][0]
    assert q["knowledge_point_links"] == []
    assert q["knowledge_points_unlinked"] == ["不存在的知识点甲", "不存在的知识点乙"]
    assert q["kp_match_status"] == "unmatched"
    row = _row(q["id"])
    assert json.loads(row["knowledge_points"]) == ["不存在的知识点甲"]
    assert json.loads(row["topic_knowledge_points"]) == ["不存在的知识点乙"]
    with appmod.conn() as c:
        assert c.execute("SELECT COUNT(*) FROM question_knowledge_points WHERE question_id=?",
                         (q["id"],)).fetchone()[0] == 0


# ---------- 图片附件：multipart 优先，JSON base64/data URL 可选 ----------

import base64  # noqa: E402
import io  # noqa: E402

from PIL import Image  # noqa: E402


def _image_bytes(fmt="PNG", color=(220, 40, 40)):
    buf = io.BytesIO()
    Image.new("RGB", (24, 18), color).save(buf, fmt)
    return buf.getvalue()


def _upload_snapshot():
    sub = appmod.UPLOAD_DIR / str(PROFILE)
    if not sub.exists():
        return set()
    return {f"{PROFILE}/{p.name}" for p in sub.iterdir() if p.is_file()}


def _remove_uploads(rels):
    for rel in rels:
        (appmod.UPLOAD_DIR / rel).unlink(missing_ok=True)


def test_assistant_multipart_source_and_figure_images_saved_and_accessible():
    _clean()
    source1 = _image_bytes("PNG", (255, 0, 0))
    source2 = _image_bytes("JPEG", (0, 255, 0))
    figure = _image_bytes("GIF", (0, 0, 255))
    body = _payload(
        [_question(figure_images=[{"attachment_key": "figure-1"}])],
        source_images=[
            {"attachment_key": "source-1", "filename": "paper-1.png"},
            {"attachment_key": "source-2", "filename": "paper-2.jpg"},
        ])
    r = client.post(
        "/api/assistant/wrong-questions",
        files=[
            ("payload", (None, json.dumps(body, ensure_ascii=False),
                         "application/json")),
            ("source-1", ("paper-1.png", source1, "image/png")),
            ("source-2", ("paper-2.jpg", source2, "image/jpeg")),
            ("figure-1", ("figure.gif", figure, "image/gif")),
        ])
    assert r.status_code == 200, r.text
    out = r.json()
    q = out["questions"][0]
    assert out["source_image_count"] == 2
    assert out["figure_image_count"] == 1
    assert out["attachment_count"] == 3
    assert q["source_image"] == q["source_images"][0]
    assert len(q["source_images"]) == 2 and len(q["figure_images"]) == 1
    assert q["source_image_count"] == 2 and q["figure_image_count"] == 1
    assert q["attachment_count"] == 3
    row = _row(q["id"])
    assert row["source_image"] == q["source_images"][0]
    assert json.loads(row["figure_images"]) == q["figure_images"]
    raw = json.loads(row["ai_raw_json"])
    assert raw["source_images"] == q["source_images"]
    assert [x["attachment_key"] for x in raw["source_image_attachments"]] == [
        "source-1", "source-2"]
    assert raw["figure_images"] == q["figure_images"]
    with appmod.conn() as c:
        attachments = c.execute(
            "SELECT file_path, file_type FROM attachments WHERE question_id=? "
            "ORDER BY file_type, file_path", (q["id"],)).fetchall()
    assert {(x[0], x[1]) for x in attachments} == {
        (q["source_images"][0], "source"),
        (q["source_images"][1], "source"),
        (q["figure_images"][0], "figure"),
    }
    for rel, expected in [
            (q["source_images"][0], source1),
            (q["source_images"][1], source2),
            (q["figure_images"][0], figure)]:
        got = client.get(f"/uploads/{rel}")
        assert got.status_code == 200, got.text
        assert got.content == expected  # 原图字节保存，不压缩、不裁剪
    _remove_uploads(q["source_images"] + q["figure_images"])


def test_assistant_json_base64_data_url_and_traversal_filename_sanitized():
    _clean()
    source = _image_bytes("PNG", (10, 20, 30))
    figure = _image_bytes("WEBP", (40, 50, 60))
    body = _payload(
        [_question(figure_images=[
            "data:image/webp;base64," + base64.b64encode(figure).decode()])],
        source_images=[{
            "filename": "../../evil.png",
            "content_type": "image/png",
            "data_base64": base64.b64encode(source).decode(),
        }])
    r = client.post("/api/assistant/wrong-questions", json=body)
    assert r.status_code == 200, r.text
    q = r.json()["questions"][0]
    assert q["source_image"].startswith(f"{PROFILE}/")
    assert q["source_image"].endswith(".png")
    assert "evil" not in q["source_image"] and ".." not in q["source_image"]
    assert q["figure_images"][0].endswith(".webp")
    row = _row(q["id"])
    raw = json.loads(row["ai_raw_json"])
    assert raw["source_image_attachments"][0]["filename"] == "evil.png"
    assert client.get(f"/uploads/{q['source_image']}").content == source
    assert client.get(f"/uploads/{q['figure_images'][0]}").content == figure
    _remove_uploads(q["source_images"] + q["figure_images"])


def test_assistant_invalid_image_rolls_back_whole_batch_without_orphans():
    _clean()
    before = _upload_snapshot()
    body = _payload(
        [_question(figure_images=[{
            "filename": "not-image.jpg",
            "content_type": "image/jpeg",
            "data_base64": base64.b64encode(b"this is not an image").decode(),
        }])],
        source_images=[{
            "filename": "paper.png",
            "content_type": "image/png",
            "data_base64": base64.b64encode(_image_bytes()).decode(),
        }])
    r = client.post("/api/assistant/wrong-questions", json=body)
    assert r.status_code == 400, r.text
    assert _upload_snapshot() == before
    with appmod.conn() as c:
        assert c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=?",
                         (PROFILE,)).fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM assistant_wrong_question_requests "
                         "WHERE request_id=?", (body["request_id"],)).fetchone()[0] == 0
    # 失败不占 request_id，换成真图片后同号重发成功。
    body["questions"][0]["figure_images"] = [{
        "filename": "figure.png", "content_type": "image/png",
        "data_base64": base64.b64encode(_image_bytes()).decode(),
    }]
    r2 = client.post("/api/assistant/wrong-questions", json=body)
    assert r2.status_code == 200, r2.text
    q = r2.json()["questions"][0]
    _remove_uploads(q["source_images"] + q["figure_images"])


def test_assistant_multipart_idempotent_replay_does_not_rewrite_images():
    _clean()
    body = _payload(
        [_question(figure_images=[{"attachment_key": "figure-1"}])],
        source_images=[{"attachment_key": "source-1"}])
    files = [
        ("payload", (None, json.dumps(body, ensure_ascii=False),
                     "application/json")),
        ("source-1", ("paper.png", _image_bytes("PNG", (1, 2, 3)), "image/png")),
        ("figure-1", ("figure.png", _image_bytes("PNG", (4, 5, 6)), "image/png")),
    ]
    first = client.post("/api/assistant/wrong-questions", files=files)
    assert first.status_code == 200, first.text
    after_first = _upload_snapshot()
    second = client.post("/api/assistant/wrong-questions", files=files)
    assert second.status_code == 200, second.text
    assert second.json()["idempotent_replay"] is True
    assert second.json()["question_ids"] == first.json()["question_ids"]
    assert second.json()["source_images"] == first.json()["source_images"]
    assert _upload_snapshot() == after_first
    q = first.json()["questions"][0]
    _remove_uploads(q["source_images"] + q["figure_images"])


def test_assistant_multipart_missing_or_unused_attachment_rejected_without_orphans():
    _clean()
    before = _upload_snapshot()
    missing = _payload(source_images=[{"attachment_key": "source-missing"}])
    r = client.post(
        "/api/assistant/wrong-questions",
        files=[("payload", (None, json.dumps(missing), "application/json"))])
    assert r.status_code == 400, r.text

    unused = _payload()
    r = client.post(
        "/api/assistant/wrong-questions",
        files=[
            ("payload", (None, json.dumps(unused), "application/json")),
            ("extra-1", ("extra.png", _image_bytes(), "image/png")),
        ])
    assert r.status_code == 400, r.text
    assert _upload_snapshot() == before
    with appmod.conn() as c:
        assert c.execute("SELECT COUNT(*) FROM questions WHERE profile_id=?",
                         (PROFILE,)).fetchone()[0] == 0


def test_assistant_image_count_limits_and_context_upload_instructions():
    _clean()
    before = _upload_snapshot()
    too_many_figures = _payload([_question(figure_images=[
        {"attachment_key": "figure-1"}] * 6)])
    r = client.post(
        "/api/assistant/wrong-questions",
        files=[
            ("payload", (None, json.dumps(too_many_figures), "application/json")),
            ("figure-1", ("figure.png", _image_bytes(), "image/png")),
        ])
    assert r.status_code == 400, r.text
    assert _upload_snapshot() == before

    ctx = client.get(
        f"/api/assistant/wrong-question-context?profile_id={PROFILE}&subject=数学")
    assert ctx.status_code == 200, ctx.text
    body = ctx.json()
    assert body["image_upload"]["preferred"] == "multipart/form-data"
    assert body["image_upload"]["payload_field"] == "payload"
    assert "attachment_key" in body["image_upload"]["file_field_rule"]
    assert "data_base64" in body["image_upload"]["json_alternative"]
    assert body["example"]["source_images"][0]["attachment_key"] == "source-1"
    assert body["example"]["questions"][0]["figure_images"][0][
        "attachment_key"] == "figure-1"
