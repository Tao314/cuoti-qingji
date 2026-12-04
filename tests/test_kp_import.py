"""阶段三导入（2026-12-04 Tristan 定）：cn-math-taxonomy 子集导入脚本 +
AI 匹配按 external_id 直链。脚本用 fixture 小数据跑，不依赖 /tmp 的真 clone。"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("WQ_DB", "/tmp/wq_test.db")

from fastapi.testclient import TestClient  # noqa: E402

import app as appmod  # noqa: E402
from auth_helper import ensure_login  # noqa: E402

client = TestClient(appmod.app)
ensure_login(client)

REPO = os.path.dirname(os.path.dirname(__file__))
SCRIPT = os.path.join(REPO, "scripts", "import_knowledge.py")

# fixture：数学 2 点（九年级配方法 + 四年级两位数乘法）+ 闭包 2 点
# （完全平方公式、直接开平方法）+ 语文 3 点（2 篇课文聚合 + 1 个单点）。
TOPICS = [
    {"id": "cnm_221", "name": "配方法", "subject": None, "grade": 9,
     "domain": "数与代数", "description": "通过配方解方程",
     "mastery_criteria": ["能完成配方"]},
    {"id": "cnm_220", "name": "直接开平方法", "subject": None, "grade": 9,
     "domain": "数与代数", "description": "直接开平方", "mastery_criteria": []},
    {"id": "cnm_148", "name": "完全平方公式", "subject": None, "grade": 8,
     "domain": "数与代数", "description": "平方公式", "mastery_criteria": []},
    {"id": "cnm_050", "name": "两位数乘两位数", "subject": None, "grade": 4,
     "domain": "数与代数", "description": "乘法", "mastery_criteria": []},
    {"id": "cnc_j131", "name": "阅读《想和做》", "subject": "语文", "grade": 9,
     "domain": "阅读理解", "description": "读文章", "mastery_criteria": []},
    {"id": "cnc_j132", "name": "阅读《怀疑与学问》", "subject": "语文", "grade": 9,
     "domain": "阅读理解", "description": "读文章", "mastery_criteria": []},
    {"id": "cnc_j127", "name": "词《沁园春·雪》", "subject": "语文", "grade": 9,
     "domain": "古诗文积累", "description": "读词", "mastery_criteria": []},
]
DEPS = [
    {"topicId": "cnm_221", "prerequisiteId": "cnm_220", "strength": "hard",
     "reason": "配方后用直接开平方"},
    {"topicId": "cnm_221", "prerequisiteId": "cnm_148", "strength": "hard",
     "reason": "配方依据完全平方公式"},
    {"topicId": "cnm_220", "prerequisiteId": "cnm_148", "strength": "soft",
     "reason": "开平方要用到平方"},
]


def _write_fixture(tmp_path):
    d = tmp_path / "data"
    d.mkdir(exist_ok=True)
    (d / "topics.json").write_text(json.dumps(TOPICS, ensure_ascii=False), encoding="utf-8")
    (d / "dependencies.json").write_text(json.dumps(DEPS, ensure_ascii=False), encoding="utf-8")
    return d


def _run(db, data_dir, *extra):
    r = subprocess.run([sys.executable, SCRIPT, "--db", str(db),
                        "--data-dir", str(data_dir), *extra],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_import_math_pilot_and_closure(tmp_path):
    """数学试点：选 1 个九年级点 + 闭包 2 层带回 2 个先修点，边 3 条全进。"""
    db = tmp_path / "t.db"
    rep = _run(db, _write_fixture(tmp_path), "--subjects", "math")
    assert rep["selected_points"] == 3  # 九年级 221/220 + 四年级 050
    assert rep["inserted"] == 4  # 选中的 3 点 + 闭包带回的完全平方公式
    assert rep["edges_inserted"] == 3
    import sqlite3
    con = sqlite3.connect(db)
    rows = {r[0]: r[1] for r in con.execute("SELECT id, external_id FROM knowledge_points")}
    assert rows["kp-cnm_221"] == "cnm_221"
    assert rows["kp-cnm_148"] == "cnm_148"
    # external_id 不当主键：内部 id 是 kp- 前缀
    assert con.execute("SELECT COUNT(*) FROM knowledge_prerequisites").fetchone()[0] == 3
    con.close()


def test_import_chinese_aggregation_and_singleton(tmp_path):
    """语文聚合：2 篇课文合成 1 组（现代文阅读理解）；单篇的词不聚合，还原原点。"""
    db = tmp_path / "t.db"
    rep = _run(db, _write_fixture(tmp_path), "--subjects", "chinese")
    assert rep["aggregated_groups"] == 1
    import sqlite3
    con = sqlite3.connect(db)
    names = {r[0]: r[1] for r in con.execute("SELECT external_id, name FROM knowledge_points")}
    assert names["cnc_agg_yuedu"] == "现代文阅读理解"
    assert names["cnc_j127"] == "词《沁园春·雪》"  # 单点不聚合
    aliases = json.loads(con.execute(
        "SELECT aliases FROM knowledge_points WHERE external_id='cnc_agg_yuedu'").fetchone()[0])
    assert "阅读《想和做》" in aliases and "阅读《怀疑与学问》" in aliases
    con.close()


def test_import_merges_manual_point_and_idempotent(tmp_path):
    """同名手工点合并（只补 external_id，手工行不动）；重跑幂等，不重复建点建边。"""
    db = tmp_path / "t.db"
    import sqlite3
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE IF NOT EXISTS knowledge_points (id TEXT PRIMARY KEY, subject TEXT NOT NULL,"
                " domain TEXT NOT NULL DEFAULT '', name TEXT NOT NULL, aliases TEXT NOT NULL DEFAULT '[]',"
                " grades TEXT NOT NULL DEFAULT '[]', parent_id TEXT, is_active INTEGER NOT NULL DEFAULT 1,"
                " external_id TEXT UNIQUE, description TEXT NOT NULL DEFAULT '',"
                " created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')))")
    con.execute("INSERT INTO knowledge_points (id, subject, name, grades) VALUES (?,?,?,?)",
                ("manual-1", "数学", "配方法", '["初三"]'))
    con.commit()
    con.close()
    rep = _run(db, _write_fixture(tmp_path), "--subjects", "math")
    assert rep["merged_manual"] == 1 and rep["inserted"] == 3
    rep2 = _run(db, _write_fixture(tmp_path), "--subjects", "math")
    assert rep2["inserted"] == 0 and rep2["skipped_existing"] == 4
    assert rep2["edges_inserted"] == 0
    con = sqlite3.connect(db)
    row = con.execute("SELECT id, external_id FROM knowledge_points WHERE name='配方法'").fetchone()
    assert row == ("manual-1", "cnm_221")  # 手工 id 保留，只补了编号
    con.close()


def test_match_by_external_id_and_unmatched():
    """AI 回“配方法（cnm_221）”或裸编号都能直链；编的号匹配不上 → None（待归类）。"""
    with appmod.conn() as c:
        c.execute("INSERT OR IGNORE INTO knowledge_points "
                  "(id, subject, domain, name, aliases, grades, external_id) VALUES (?,?,?,?,?,?,?)",
                  ("kp-test-ext", "数学", "数与代数", "测试配方法", "[]", '["初三"]', "cnm_999"))
        c.commit()
        try:
            assert appmod._match_kp_id(c, "数学", "测试配方法（cnm_999）", grade="初三") == "kp-test-ext"
            assert appmod._match_kp_id(c, "数学", "cnm_999", grade="初三") == "kp-test-ext"
            assert appmod._match_kp_id(c, "数学", "cnm_888", grade="初三") is None
            assert appmod._match_kp_id(c, "数学", "测试配方法（cnm_999）", grade="小学四年级") is None
            cands = dict(appmod._kp_candidates(c, "数学", "初三"))
            assert cands["kp-test-ext"] == "测试配方法（cnm_999）"
        finally:
            c.execute("DELETE FROM question_knowledge_points WHERE knowledge_point_id='kp-test-ext'")
            c.execute("DELETE FROM knowledge_points WHERE id='kp-test-ext'")
            c.commit()


def test_prerequisites_endpoint_returns_real_edges():
    """前置查询接口返回真边（不再是阶段四存根的空列表）。"""
    with appmod.conn() as c:
        c.execute("INSERT OR IGNORE INTO knowledge_points (id, subject, name) VALUES ('kp-t1','数学','甲')")
        c.execute("INSERT OR IGNORE INTO knowledge_points (id, subject, name) VALUES ('kp-t2','数学','乙')")
        c.execute("INSERT OR IGNORE INTO knowledge_prerequisites "
                  "(topic_id, prerequisite_id, strength, reason) VALUES ('kp-t1','kp-t2','hard','要先会乙')")
        c.commit()
        try:
            r = client.get("/api/knowledge-points/kp-t1/prerequisites")
            assert r.status_code == 200
            body = r.json()
            assert body["status"] == "ready"
            assert len(body["prerequisites"]) == 1
            assert body["prerequisites"][0]["prerequisite_id"] == "kp-t2"
            assert body["prerequisites"][0]["strength"] == "hard"
            assert client.get("/api/knowledge-points/kp-nope/prerequisites").status_code == 404
        finally:
            c.execute("DELETE FROM knowledge_prerequisites WHERE topic_id='kp-t1'")
            c.execute("DELETE FROM knowledge_points WHERE id IN ('kp-t1','kp-t2')")
            c.commit()
