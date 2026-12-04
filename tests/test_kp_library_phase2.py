"""知识点库阶段一 + 阶段二（2026-12-04 Tristan 定）：
父子层级（parent_id：挂上级/清上级/防环/删父先清子）/ 停用（is_active：
默认不出库、不进候选、不参与匹配，可恢复；有启用中子点时不许停用）/
阶段二种子（只建小学四年级 + 初三，每科少量核心点）/
年级优先顺序（小学四年级、初三排前面，其他年级收后面）/
阶段三/四只留接口（导入来源、前置查询存根，未实做）。
"""
import json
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

# 阶段二每（学科，年级）种子数：基础 35 点 + 阶段二 59 点 = 94 点
EXPECTED_COUNTS = {
    ("数学", "小学四年级"): 12, ("数学", "初三"): 15,
    ("语文", "小学四年级"): 11, ("语文", "初三"): 11,
    ("英语", "小学四年级"): 11, ("英语", "初三"): 11,
    ("科学", "小学四年级"): 10,
    ("物理", "初三"): 10, ("化学", "初三"): 10,
}


def _cleanup(ids):
    with appmod.conn() as c:
        for kid in ids:
            c.execute("DELETE FROM question_knowledge_points WHERE knowledge_point_id=?", (kid,))
            c.execute("DELETE FROM student_knowledge_stats WHERE knowledge_point_id=?", (kid,))
            c.execute("DELETE FROM student_knowledge_summaries WHERE knowledge_point_id=?", (kid,))
        # 先删子点再删父点（parent_id 外键）：有上级的先删，剩下的再删
        for kid in ids:
            row = c.execute("SELECT parent_id FROM knowledge_points WHERE id=?", (kid,)).fetchone()
            if row and row["parent_id"]:
                c.execute("DELETE FROM knowledge_points WHERE id=?", (kid,))
        for kid in ids:
            c.execute("DELETE FROM knowledge_points WHERE id=?", (kid,))


def _mk(kid, subject="数学", domain="代数", name="测试点", **kw):
    body = {"id": kid, "subject": subject, "domain": domain, "name": name}
    body.update(kw)
    r = client.post("/api/knowledge-points/library", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_phase2_seed_counts_and_grades():
    """阶段二只建四年级和初三：每科数量对得上、总数 94、种子都有年级；
    其他 10 个年级一个种子点都没有（架子留着、不填数据）。"""
    lib = client.get("/api/knowledge-points/library").json()
    assert len(lib) == 94
    by_id = {k["id"]: k for k in lib}
    seed_ids = {e[0] for e in appmod.KP_SEED} | {e[0] for e in appmod.KP_SEED_PHASE2}
    assert len(seed_ids) == 94
    assert set(by_id) >= seed_ids
    for (subj, grade), n in EXPECTED_COUNTS.items():
        got = [k for k in lib if k["subject"] == subj and grade in k["grades"]]
        assert len(got) == n, (subj, grade, len(got))
    for kid in seed_ids:
        assert by_id[kid]["grades"], kid
        assert set(by_id[kid]["grades"]) <= {"小学四年级", "初三"}, kid
    for g in appmod.GRADES:
        if g in ("小学四年级", "初三"):
            continue
        got = client.get("/api/knowledge-points/library", params={"grade": g}).json()
        assert not (seed_ids & {k["id"] for k in got}), g
    # 阶段二里 6 个点挂了真上级（细分点归到总纲下），其余是顶级点
    assert by_id["math-num-decimal-mul"]["parent_id"] == "math-num-decimal"
    assert by_id["math-num-decimal-div"]["parent_id"] == "math-num-decimal"
    assert by_id["math-num-discriminant"]["parent_id"] == "math-alg-quadratic"
    assert by_id["chi-write-scene"]["parent_id"] == "chi-writing"
    assert by_id["chi-write-narrative"]["parent_id"] == "chi-writing"
    assert by_id["che-formula-write"]["parent_id"] == "che-valence"
    assert by_id["math-func-quadratic"]["parent_id"] is None
    kids = client.get("/api/knowledge-points/library",
                      params={"parent_id": "math-num-decimal"}).json()
    assert {k["id"] for k in kids} == {"math-num-decimal-mul", "math-num-decimal-div"}


def test_parent_child_crud_and_validation():
    """父子层级：建子点挂上级、改上级、清上级；上级不存在/跨学科/自己/成环都 400；
    有子点时父点删不掉，清走子点后才能删。"""
    ids = ["test-p2-parent", "test-p2-child", "test-p2-other"]
    try:
        p = _mk("test-p2-parent", name="测试父点")
        assert p["parent_id"] is None and p["is_active"] == 1
        ch = _mk("test-p2-child", name="测试子点", parent_id="test-p2-parent")
        assert ch["parent_id"] == "test-p2-parent"
        # 上级不存在 / 跨学科 / 自己
        assert client.post("/api/knowledge-points/library",
                           json={"id": "test-p2-bad1", "subject": "数学", "domain": "代数",
                                 "name": "坏上级点", "parent_id": "no-such-kp"}).status_code == 400
        assert client.post("/api/knowledge-points/library",
                           json={"id": "test-p2-bad2", "subject": "数学", "domain": "代数",
                                 "name": "跨学科点", "parent_id": "chi-pinyin"}).status_code == 400
        assert client.post("/api/knowledge-points/library",
                           json={"id": "test-p2-self", "subject": "数学", "domain": "代数",
                                 "name": "自己当上级", "parent_id": "test-p2-self"}).status_code == 400
        # 成环：把父点挂到子点下 400
        r = client.put("/api/knowledge-points/library/test-p2-parent",
                       json={"parent_id": "test-p2-child"})
        assert r.status_code == 400, r.text
        # 有子点时父点删不掉
        assert client.delete("/api/knowledge-points/library/test-p2-parent").status_code == 400
        # 改上级到另一个点、再清掉上级，清掉后父点可删
        _mk("test-p2-other", name="测试另一父点")
        r = client.put("/api/knowledge-points/library/test-p2-child",
                       json={"parent_id": "test-p2-other"})
        assert r.status_code == 200 and r.json()["parent_id"] == "test-p2-other"
        r = client.put("/api/knowledge-points/library/test-p2-child", json={"parent_id": ""})
        assert r.status_code == 200 and r.json()["parent_id"] is None
        assert client.delete("/api/knowledge-points/library/test-p2-parent").status_code == 200
        ids.remove("test-p2-parent")
    finally:
        _cleanup(ids)


def test_deactivate_hides_from_library_candidates_match():
    """停用：库默认列表不出、include_inactive=1 才出；候选与名字匹配都排除；
    启用后恢复；有启用中的子点时不许停用。"""
    ids = ["test-p2-deact-parent", "test-p2-deact-child"]
    try:
        _mk("test-p2-deact-parent", name="测试停用父点", aliases=["测试停用别名甲"])
        _mk("test-p2-deact-child", name="测试停用子点", parent_id="test-p2-deact-parent")
        r = client.put("/api/knowledge-points/library/test-p2-deact-parent",
                       json={"is_active": 0})
        assert r.status_code == 400, r.text  # 有启用中的子点
        r = client.put("/api/knowledge-points/library/test-p2-deact-child",
                       json={"is_active": 0})
        assert r.status_code == 200 and r.json()["is_active"] == 0
        lib = client.get("/api/knowledge-points/library").json()
        assert "test-p2-deact-child" not in {k["id"] for k in lib}
        lib_all = client.get("/api/knowledge-points/library",
                             params={"include_inactive": 1}).json()
        assert "test-p2-deact-child" in {k["id"] for k in lib_all}
        with appmod.conn() as c:
            assert "test-p2-deact-child" not in {i for i, _ in appmod._kp_candidates(c, "数学", "")}
            assert appmod._match_kp_id(c, "数学", "测试停用子点") is None
        r = client.put("/api/knowledge-points/library/test-p2-deact-child",
                       json={"is_active": 1})
        assert r.status_code == 200 and r.json()["is_active"] == 1
        assert "test-p2-deact-child" in {k["id"] for k in
                                         client.get("/api/knowledge-points/library").json()}
        with appmod.conn() as c:
            assert appmod._match_kp_id(c, "数学", "测试停用子点") == "test-p2-deact-child"
        # 子点启用后父点可停用；停用后父点的子点查询仍按 parent_id 走
        r = client.put("/api/knowledge-points/library/test-p2-deact-parent",
                       json={"is_active": 0})
        assert r.status_code == 400, r.text  # 子点已启用，仍不许
        client.put("/api/knowledge-points/library/test-p2-deact-child",
                   json={"is_active": 0})
        r = client.put("/api/knowledge-points/library/test-p2-deact-parent",
                       json={"is_active": 0})
        assert r.status_code == 200, r.text
        kids = client.get("/api/knowledge-points/library",
                          params={"parent_id": "test-p2-deact-parent",
                                  "include_inactive": 1}).json()
        assert [k["id"] for k in kids] == ["test-p2-deact-child"]
        assert client.put("/api/knowledge-points/library/test-p2-deact-parent",
                          json={"is_active": 2}).status_code == 400
    finally:
        _cleanup(ids)


def test_grade_priority_order():
    """年级优先顺序：小学四年级、初三排前面，其他年级按学段收在后面；
    新建/改年级时存的顺序也按这个排；meta 里也记一份。"""
    assert appmod.GRADE_ORDER[:2] == ["小学四年级", "初三"]
    assert appmod.GRADE_ORDER[2:] == [g for g in appmod.GRADES
                                      if g not in ("小学四年级", "初三")]
    assert appmod._validate_kp_grades(["高一", "初三", "小学四年级"]) == \
        ["小学四年级", "初三", "高一"]
    meta = client.get("/api/knowledge-points/library/meta").json()
    assert json.loads(meta["priority_grades"]) == ["小学四年级", "初三"]
    assert meta["phase"] == "3"


def test_kp_tree_is_global_not_per_child():
    """设置页知识点库是全局的（2026-12-04 Tristan 定）：树不传 profile 时
    计全部孩子的题；传 profile 时只计该孩子（兼容旧调用）；不存在的档案 404。"""
    with appmod.conn() as c:
        per = {}
        for r in c.execute("""SELECT q.profile_id p, COUNT(*) n
                               FROM question_knowledge_points l
                               JOIN questions q ON q.id=l.question_id
                               WHERE l.knowledge_point_id='math-alg-distributive'
                               AND q.deleted_at IS NULL
                               AND q.recognition_status IN ('confirmed','mastered')
                               AND q.collection_status='collected'
                               GROUP BY q.profile_id"""):
            per[r["p"]] = r["n"]
    g = client.get("/api/admin/manage/knowledge-points").json()
    assert g["profile"] is None
    node = [k for k in g["tree"]["数学"]["代数"] if k["id"] == "math-alg-distributive"][0]
    assert node["question_count"] == sum(per.values())
    assert "parent_id" in node and "is_active" in node  # 树节点也带层级/停用
    for p, n in per.items():
        t = client.get("/api/admin/manage/knowledge-points", params={"profile": p}).json()
        node_p = [k for k in t["tree"]["数学"]["代数"] if k["id"] == "math-alg-distributive"][0]
        assert node_p["question_count"] == n
    assert client.get("/api/admin/manage/knowledge-points",
                      params={"profile": 99999}).status_code == 404


def test_phase3_phase4_stubs_only():
    """阶段三已落地（2026-12-04）：导入来源返回真状态（点数/边数从库里实时数，
    CC BY-NC 4.0、要署名）；前置查询返回真边，不再是空列表存根。
    阶段四只剩薄弱分析/回溯诊断待做，前置查询本身已接真数据。"""
    src = client.get("/api/knowledge-points/library/import-sources").json()
    assert src["sources"][0]["id"] == "cn-math-taxonomy"
    assert src["sources"][0]["license"] == "CC BY-NC 4.0"
    assert src["sources"][0]["attribution_required"] is True
    assert src["status"] in ("planned", "imported")
    with appmod.conn() as c:
        n = c.execute("SELECT COUNT(*) FROM knowledge_points"
                      " WHERE external_id IS NOT NULL AND external_id<>''").fetchone()[0]
    assert src["sources"][0]["points"] == n
    pre = client.get("/api/knowledge-points/math-alg-distributive/prerequisites").json()
    assert pre["status"] == "ready" and isinstance(pre["prerequisites"], list)
    assert client.get("/api/knowledge-points/no-such-kp/prerequisites").status_code == 404
