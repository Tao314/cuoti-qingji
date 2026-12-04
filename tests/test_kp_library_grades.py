"""知识点库独立建库 + 关联年级（2026-12-04 Tristan 定）：
库列表按年级筛 / 新建多选年级 / 改关联年级 / 非法年级 400 /
AI 候选与匹配按年级过滤 / 未分年级适用全部 / 种子数据不动。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)


def _cleanup(ids):
    with appmod.conn() as c:
        for kid in ids:
            c.execute("DELETE FROM question_knowledge_points WHERE knowledge_point_id=?", (kid,))
            c.execute("DELETE FROM student_knowledge_stats WHERE knowledge_point_id=?", (kid,))
            c.execute("DELETE FROM student_knowledge_summaries WHERE knowledge_point_id=?", (kid,))
            c.execute("DELETE FROM knowledge_points WHERE id=?", (kid,))


def test_library_grade_filter():
    """库列表按年级筛：年级对不上的不进候选；未分年级只列未标年级的点。"""
    lib = client.get("/api/knowledge-points/library", params={"grade": "初三"}).json()
    ids = {k["id"] for k in lib}
    assert "math-alg-quadratic" in ids  # 仅初三
    assert "math-num-decimal" not in ids  # 仅小学四年级
    lib4 = client.get("/api/knowledge-points/library", params={"grade": "小学四年级"}).json()
    ids4 = {k["id"] for k in lib4}
    assert "math-num-decimal" in ids4
    assert "math-alg-quadratic" not in ids4
    # 未分年级：自建一个不标年级的点，只它出现、已标年级的种子不出现
    r = client.post("/api/knowledge-points/library",
                    json={"subject": "数学", "domain": "数与运算", "name": "测试未分年级点"})
    assert r.status_code == 200, r.text
    kid = r.json()["id"]
    try:
        assert r.json()["grades"] == []
        ungraded = client.get("/api/knowledge-points/library",
                              params={"grade": "未分年级"}).json()
        uids = {k["id"] for k in ungraded}
        assert kid in uids
        assert "math-alg-distributive" not in uids
        # 未分年级的点在按年级筛时也出现（适用全部年级）
        assert kid in {k["id"] for k in client.get(
            "/api/knowledge-points/library", params={"grade": "初三"}).json()}
    finally:
        _cleanup([kid])
    # 非法年级 400
    assert client.get("/api/knowledge-points/library",
                      params={"grade": "大学一年级"}).status_code == 400


def test_library_create_grades_multi_and_invalid():
    """新建知识点年级可多选（按 12 年级顺序归一）；非法年级 400；不填为未分年级。"""
    r = client.post("/api/knowledge-points/library",
                    json={"subject": "数学", "domain": "代数", "name": "测试多选年级点",
                          "grades": ["小学二年级", "小学一年级", "小学一年级"]})
    assert r.status_code == 200, r.text
    kid = r.json()["id"]
    try:
        assert r.json()["grades"] == ["小学一年级", "小学二年级"]
        bad = client.post("/api/knowledge-points/library",
                          json={"subject": "数学", "domain": "代数", "name": "测试非法年级点",
                                "grades": ["大学一年级"]})
        assert bad.status_code == 400
        r2 = client.post("/api/knowledge-points/library",
                         json={"subject": "数学", "domain": "代数", "name": "测试不填年级点"})
        assert r2.status_code == 200, r2.text
        assert r2.json()["grades"] == []
        _cleanup([r2.json()["id"]])
    finally:
        _cleanup([kid])


def test_library_update_grades():
    """改关联年级：可改、可清空回未分年级；非法年级 400 且原值不动；只改名不动年级。"""
    r = client.post("/api/knowledge-points/library",
                    json={"subject": "数学", "domain": "代数", "name": "测试改年级点",
                          "grades": ["初三"]})
    assert r.status_code == 200, r.text
    kid = r.json()["id"]
    try:
        r = client.put(f"/api/knowledge-points/library/{kid}",
                       json={"grades": ["高二", "高一"]})
        assert r.status_code == 200, r.text
        assert r.json()["grades"] == ["高一", "高二"]
        r = client.put(f"/api/knowledge-points/library/{kid}", json={"grades": []})
        assert r.status_code == 200, r.text
        assert r.json()["grades"] == []  # 清空 = 回未分年级，点不丢
        r = client.put(f"/api/knowledge-points/library/{kid}",
                       json={"grades": ["幼儿园大班"]})
        assert r.status_code == 400
        assert kid in {k["id"] for k in client.get(
            "/api/knowledge-points/library", params={"grade": "未分年级"}).json()}
        r = client.put(f"/api/knowledge-points/library/{kid}",
                       json={"name": "测试改年级点改名"})
        assert r.status_code == 200, r.text
        assert r.json()["grades"] == []
    finally:
        _cleanup([kid])


def test_candidates_and_match_grade_filter():
    """AI 候选与匹配按年级过滤：年级对不上的不进候选、不建关联；
    未分年级的点对所有年级都适用。"""
    with appmod.conn() as c:
        c.execute("INSERT OR IGNORE INTO knowledge_points "
                  "(id, subject, domain, name, aliases, grades) "
                  "VALUES ('test-ungraded', '数学', '代数', '测试未分年级候选', '[]', '[]')")
        cands3 = {i for i, _ in appmod._kp_candidates(c, "数学", "初三")}
        assert "math-alg-quadratic" in cands3
        assert "math-num-decimal" not in cands3
        assert "test-ungraded" in cands3
        cands4 = {i for i, _ in appmod._kp_candidates(c, "数学", "小学四年级")}
        assert "math-num-decimal" in cands4
        assert "math-alg-quadratic" not in cands4
        assert "test-ungraded" in cands4
        assert appmod._match_kp_id(c, "数学", "小数运算", grade="初三") is None
        assert appmod._match_kp_id(c, "数学", "小数运算",
                                   grade="小学四年级") == "math-num-decimal"
    _cleanup(["test-ungraded"])


def test_seed_grades_untouched():
    """现有知识点数据不动：35 条种子都在、都有年级、年级值都在 12 个年级里。"""
    lib = client.get("/api/knowledge-points/library").json()
    by_id = {k["id"]: k for k in lib}
    assert len([k for k in lib if not k["id"].startswith("custom-")
                and not k["id"].startswith("test-")]) >= 35
    seeds = {kid: by_id[kid] for kid, *_ in appmod.KP_SEED}
    assert len(seeds) == 35
    for k in seeds.values():
        assert k["grades"], k["id"]
        assert all(g in appmod.GRADES for g in k["grades"]), k["id"]
    assert by_id["math-num-decimal"]["grades"] == ["小学四年级"]
    assert set(by_id["math-alg-distributive"]["grades"]) == {"初三", "小学四年级"}
