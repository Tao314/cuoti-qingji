#!/usr/bin/env python3
"""一次性导入 cn-math-taxonomy 知识点子集（阶段三），不进运行时。

来源：https://github.com/xiaoyang111222/cn-math-taxonomy（CC BY-NC 4.0，
家庭自用可导入，署名见 README 与设置页版本卡）。
依据：~/workspace/cn-math-taxonomy-research.md 第 6 节。

取子集（只取两个孩子用得到的年级）：
  数学 124 点（九年级 82 + 四年级 42）+ 指向它们的先修闭包（向上 2 层）；
  语文 146 点（九年级 63 + 四年级 83），含《》或以“阅读”开头的课文式点
    按 domain 聚合去碎（不逐课列点）；
  英语只取 domain=语法/词汇（九年级 + 四年级共 66 点）；
  科学四年级 48 点。
先修边只导两端都在导入集里的边（hard/soft、reason 原样保留）。

写入 knowledge_points（内部 id = "kp-" + external_id，external_id 存
cnm_*/cnc_*/cne_*/cns_*，绝不拿 external_id 当主键）+ knowledge_prerequisites。
已有手工点不删不覆盖：同名（同学科）点合并（只给手工行补 external_id），
同 external_id 的跳过。幂等：重复跑只跳过，不重复建点、不重复建边。

用法：
  python3 scripts/import_knowledge.py --subjects math            # 只导数学试点
  python3 scripts/import_knowledge.py --subjects all             # 全量 453 点子集
  python3 scripts/import_knowledge.py --subjects all --dry-run   # 只算数不写库
  python3 scripts/import_knowledge.py --db wrong_questions.db --data-dir /tmp/cn-math-taxonomy/data
"""
import argparse
import hashlib
import json
import re
import sqlite3
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

SUBJECT_BY_PREFIX = {
    "cnm": "数学", "cnc": "语文", "cne": "英语", "cns": "科学",
    "cnp": "物理", "cnk": "化学", "cnb": "生物", "cnh": "历史",
    "cng": "地理", "cnd": "道德与法治", "cnz": "思想政治",
}
GRADE_LABEL = {1: "小学一年级", 2: "小学二年级", 3: "小学三年级", 4: "小学四年级",
               5: "小学五年级", 6: "小学六年级", 7: "初一", 8: "初二", 9: "初三",
               10: "高一", 11: "高二", 12: "高三"}
# grade 13-16 是高中选必，闭包里万一出现也保留，标“高中选修”。

# 语文聚合：课文式点按 domain 聚合（调研第 2 节：语文粒度偏细、偏“课”）。
AGG_NAME = {"阅读理解": "现代文阅读理解", "文言文阅读": "文言文阅读理解",
            "古诗文积累": "古诗文阅读与积累", "名著阅读": "名著阅读"}
AGG_SLUG = {"阅读理解": "yuedu", "文言文阅读": "wenyan",
            "古诗文积累": "gushi", "名著阅读": "mingzhu"}


def grade_label(g):
    if isinstance(g, int) and g in GRADE_LABEL:
        return GRADE_LABEL[g]
    if isinstance(g, int) and 13 <= g <= 16:
        return "高中选修"
    return ""


def norm_name(s):
    return re.sub(r"\s+", "", str(s or "")).strip().lower()


def is_aggregatable(topic):
    """语文课文式点：含《》或以“阅读”开头（如“阅读《怀疑与学问》”）。"""
    name = topic.get("name") or ""
    return "《" in name or name.startswith("阅读")


def agg_key(topic):
    domain = topic.get("domain") or ""
    slug = AGG_SLUG.get(domain, "d" + hashlib.md5(domain.encode()).hexdigest()[:6])
    return f"cnc_agg_{slug}"


def agg_name(topic):
    return AGG_NAME.get(topic.get("domain") or "", f"{topic.get('domain') or '语文'}（综合）")


def select_topics(topics, subjects):
    """按学科取子集。返回 {topic_id: topic}（未聚合的原始点）。"""
    out = {}
    for t in topics:
        tid = t.get("id") or ""
        prefix = tid.split("_")[0] if "_" in tid else tid[:3]
        subject = SUBJECT_BY_PREFIX.get(prefix)
        if subject not in ("数学", "语文", "英语", "科学"):
            continue  # 阶段三只导四科；物理/化学/生物等以后再扩
        g = t.get("grade")
        if subjects == "math" and subject != "数学":
            continue
        if subjects == "chinese" and subject != "语文":
            continue
        if subjects == "english" and subject != "英语":
            continue
        if subjects == "science" and subject != "科学":
            continue
        if subject == "数学" and g not in (9, 4):
            continue
        if subject == "语文" and g not in (9, 4):
            continue
        if subject == "英语" and (g not in (9, 4) or t.get("domain") not in ("语法", "词汇")):
            continue
        if subject == "科学" and g != 4:
            continue
        out[tid] = t
    return out


def transform(selected, by_id, deps):
    """原始点 → 导入行（聚合 + 先修闭包向上 2 层）。
    返回 (rows, edges)：rows 是 {external_id: 行 dict}，edges 是
    {(topic_ext, prereq_ext, strength, reason)}（两端都已映射到导入集）。"""
    # 先修闭包：从已选点向上走 2 层，闭包点不设年级/学科过滤，照原样收。
    closure = {}
    frontier = set(selected)
    for _ in range(2):
        nxt = set()
        for tid in frontier:
            for d in deps.get(tid, ()):  # deps: topicId -> [prereqIds]
                if d not in selected and d not in closure and d in by_id:
                    nxt.add(d)
        closure.update({tid: by_id[tid] for tid in nxt})
        frontier = nxt
    all_topics = dict(selected)
    all_topics.update(closure)

    # 聚合：只聚子集内的语文课文式点（闭包点是先修回溯用的，单独立行、
    # 不并进聚合组，否则聚合行会横跨 1～8 年级、年级过滤失效）。
    # 成组不足 2 个的还原成原点，不造“XX（综合）”这种空壳。
    rows = {}
    ext_of_topic = {}  # 原始 topic id -> 导入 external_id（聚合后指向聚合行）
    for tid, t in all_topics.items():
        prefix = tid.split("_")[0]
        subject = SUBJECT_BY_PREFIX.get(prefix)
        if subject not in ("数学", "语文", "英语", "科学"):
            continue  # 阶段三只导四科；闭包里其他学科的先修点不收
        if subject == "语文" and is_aggregatable(t) and tid in selected:
            ext = agg_key(t)
            ext_of_topic[tid] = ext
            row = rows.get(ext)
            if row is None:
                rows[ext] = {
                    "external_id": ext, "subject": "语文", "domain": t.get("domain") or "",
                    "name": agg_name(t), "aliases": [t.get("name") or ""],
                    "grades": [grade_label(t.get("grade"))] if grade_label(t.get("grade")) else [],
                    "description": f"聚合自 cn-math-taxonomy 的课文式知识点（{t.get('domain') or ''}），"
                                   f"课文名只作别名，不逐课列点。",
                    "source_ids": [tid], "aggregated": True,
                }
            else:
                if t.get("name") and t["name"] not in row["aliases"]:
                    row["aliases"].append(t["name"])
                row["source_ids"].append(tid)
                gl = grade_label(t.get("grade"))
                if gl and gl not in row["grades"]:
                    row["grades"].append(gl)
            continue
        ext_of_topic[tid] = tid
        desc = (t.get("description") or "").strip()
        crit = [str(x).strip() for x in (t.get("mastery_criteria") or []) if str(x).strip()]
        if crit:
            desc = (desc + "掌握标准：" + "；".join(crit)) if desc else ("掌握标准：" + "；".join(crit))
        rows[tid] = {
            "external_id": tid, "subject": subject, "domain": t.get("domain") or "",
            "name": (t.get("name") or "").strip(), "aliases": [],
            "grades": [grade_label(t.get("grade"))] if grade_label(t.get("grade")) else [],
            "description": desc, "source_ids": [tid], "aggregated": False,
        }

    # 单点成组还原：聚合组里只有一个原点的，还原成原点本身。
    for ext, row in list(rows.items()):
        if row["aggregated"] and len(row["source_ids"]) == 1:
            tid = row["source_ids"][0]
            t = by_id[tid]
            desc = (t.get("description") or "").strip()
            crit = [str(x).strip() for x in (t.get("mastery_criteria") or []) if str(x).strip()]
            if crit:
                desc = (desc + "掌握标准：" + "；".join(crit)) if desc else ("掌握标准：" + "；".join(crit))
            rows[tid] = {
                "external_id": tid, "subject": row["subject"], "domain": row["domain"],
                "name": (t.get("name") or "").strip(), "aliases": [],
                "grades": [grade_label(t.get("grade"))] if grade_label(t.get("grade")) else [],
                "description": desc, "source_ids": [tid], "aggregated": False,
            }
            ext_of_topic[tid] = tid
            del rows[ext]

    # 边：两端都映射到导入集才留；聚合产生的自环去掉。
    edges = set()
    for tid in all_topics:
        for d in deps.get(tid, ()):
            if d not in ext_of_topic or tid not in ext_of_topic:
                continue
            a, b = ext_of_topic[tid], ext_of_topic[d]
            if a == b:
                continue
            edges.add((a, b))
    # 边带 strength/reason：从 dependencies.json 原始记录取。
    # 同一对（聚合后）可能出现 soft+hard 两条：只留一条，hard 优先。
    edge_rows = []
    best = {}
    for rec in deps_raw:
        a = ext_of_topic.get(rec.get("topicId"))
        b = ext_of_topic.get(rec.get("prerequisiteId"))
        if not a or not b or a == b or (a, b) not in edges:
            continue
        key = (a, b)
        cur = {"topic_ext": a, "prereq_ext": b,
               "strength": rec.get("strength") or "soft",
               "reason": (rec.get("reason") or "").strip()}
        prev = best.get(key)
        if prev is None or (prev["strength"] != "hard" and cur["strength"] == "hard"):
            best[key] = cur
    edge_rows = [best[k] for k in sorted(best)]
    return rows, edge_rows


deps_raw = []  # transform 用：原始 dependencies 记录（带 strength/reason）


def ensure_schema(c):
    c.execute("""CREATE TABLE IF NOT EXISTS knowledge_points (
      id TEXT PRIMARY KEY, subject TEXT NOT NULL, domain TEXT NOT NULL DEFAULT '',
      name TEXT NOT NULL, aliases TEXT NOT NULL DEFAULT '[]',
      grades TEXT NOT NULL DEFAULT '[]',
      parent_id TEXT REFERENCES knowledge_points(id),
      is_active INTEGER NOT NULL DEFAULT 1,
      external_id TEXT UNIQUE, description TEXT NOT NULL DEFAULT '',
      created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')))""")
    cols = {r[1] for r in c.execute("PRAGMA table_info(knowledge_points)")}
    for col, ddl in (
            ("external_id", "ALTER TABLE knowledge_points ADD COLUMN external_id TEXT"),
            ("description", "ALTER TABLE knowledge_points ADD COLUMN description TEXT NOT NULL DEFAULT ''")):
        if col not in cols:
            c.execute(ddl)
    # UNIQUE 不能写在 ALTER ADD COLUMN 里（SQLite 拒绝），另建唯一索引。
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_kp_external_id "
              "ON knowledge_points(external_id)")
    c.execute("""CREATE TABLE IF NOT EXISTS knowledge_prerequisites (
      topic_id TEXT NOT NULL REFERENCES knowledge_points(id),
      prerequisite_id TEXT NOT NULL REFERENCES knowledge_points(id),
      strength TEXT NOT NULL CHECK (strength IN ('hard','soft')),
      reason TEXT NOT NULL DEFAULT '',
      PRIMARY KEY(topic_id, prerequisite_id))""")


def main(argv=None):
    global deps_raw
    ap = argparse.ArgumentParser(description="导入 cn-math-taxonomy 知识点子集")
    ap.add_argument("--db", default=str(REPO / "wrong_questions.db"))
    ap.add_argument("--data-dir", default="/tmp/cn-math-taxonomy/data")
    ap.add_argument("--subjects", choices=["math", "chinese", "english", "science", "all"],
                    default="all", help="math=只导数学试点124点，all=全量453点子集")
    ap.add_argument("--dry-run", action="store_true", help="只算数不写库")
    args = ap.parse_args(argv)
    data_dir = Path(args.data_dir)
    topics_path = data_dir / "topics.json"
    deps_path = data_dir / "dependencies.json"
    if not topics_path.exists():
        print(f"数据不存在：{topics_path}（先 clone https://github.com/xiaoyang111222/cn-math-taxonomy）",
              file=sys.stderr)
        return 2
    topics = json.loads(topics_path.read_text(encoding="utf-8"))
    deps_raw = json.loads(deps_path.read_text(encoding="utf-8")) if deps_path.exists() else []
    by_id = {t["id"]: t for t in topics if t.get("id")}
    deps = {}
    for d in deps_raw:
        deps.setdefault(d.get("topicId"), []).append(d.get("prerequisiteId"))

    selected = select_topics(topics, args.subjects)
    rows, edge_rows = transform(selected, by_id, deps)
    report = {"subjects": args.subjects, "selected_points": len(selected),
              "import_rows": len(rows),
              "aggregated_groups": sum(1 for r in rows.values() if r["aggregated"]),
              "edges": len(edge_rows),
              "inserted": 0, "merged_manual": 0, "skipped_existing": 0,
              "edges_inserted": 0, "edges_skipped": 0}
    if args.dry_run:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    con = sqlite3.connect(args.db)
    con.execute("PRAGMA foreign_keys=ON")
    try:
        ensure_schema(con)
        c = con.cursor()
        existing = c.execute("SELECT id, subject, name, external_id FROM knowledge_points").fetchall()
        ext_to_internal = {}
        manual_by_name = {}
        for kid, subj, name, ext in existing:
            if ext:
                ext_to_internal[ext] = kid
            manual_by_name[(subj, norm_name(name))] = kid
        for ext, r in sorted(rows.items()):
            if ext in ext_to_internal:
                report["skipped_existing"] += 1
                continue
            manual_id = manual_by_name.get((r["subject"], norm_name(r["name"])))
            if manual_id:
                # 同名手工点合并：只补 external_id/description，手工行本身不动。
                cur = c.execute("SELECT description FROM knowledge_points WHERE id=?", (manual_id,)).fetchone()
                c.execute("UPDATE knowledge_points SET external_id=? WHERE id=?", (ext, manual_id))
                if cur and not (cur[0] or "").strip():
                    c.execute("UPDATE knowledge_points SET description=? WHERE id=?",
                              (r["description"], manual_id))
                ext_to_internal[ext] = manual_id
                report["merged_manual"] += 1
                continue
            kid = "kp-" + ext
            c.execute("INSERT OR IGNORE INTO knowledge_points "
                      "(id, subject, domain, name, aliases, grades, external_id, description)"
                      " VALUES (?,?,?,?,?,?,?,?)",
                      (kid, r["subject"], r["domain"], r["name"],
                       json.dumps(r["aliases"], ensure_ascii=False),
                       json.dumps(r["grades"], ensure_ascii=False), ext, r["description"]))
            ext_to_internal[ext] = kid
            report["inserted"] += 1
        for e in edge_rows:
            a, b = ext_to_internal.get(e["topic_ext"]), ext_to_internal.get(e["prereq_ext"])
            if not a or not b:
                report["edges_skipped"] += 1
                continue
            cur = c.execute("INSERT OR IGNORE INTO knowledge_prerequisites "
                            "(topic_id, prerequisite_id, strength, reason) VALUES (?,?,?,?)",
                            (a, b, e["strength"], e["reason"]))
            report["edges_inserted"] += cur.rowcount
        con.commit()
    finally:
        con.close()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
