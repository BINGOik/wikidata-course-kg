"""第 3 步：根据原始陈述离线生成节点、关系和陈述证据。

示例：python -X utf8 步骤03_构建知识图谱.py
"""

import hashlib
import sys
from collections import defaultdict

sys.dont_write_bytecode = True
from 步骤01_定位知识点 import DEFAULT_OUTPUT, LOCATION_FILE, read, same_run, write
from 步骤02_提取维基数据 import EXTRACTION_FILE, LITERALS, claims_between, snak_value, statements, term

GRAPH_FILE = "03_知识图谱.json"
THEOREM_TYPE = "Q65943"


def item_node(item, depth, seed):
    """生成一个知识实体节点，保留名称、类型、提取层数和来源地址。"""
    qid = item["id"]
    name = term(item, "labels", qid)
    description = term(item, "descriptions")
    classes = {snak_value(claim["mainsnak"]) for claim in statements(item, "P31")}
    english = item.get("descriptions", {}).get("en", {}).get("value", "")
    if "推论" in name or "corollary" in english.lower():
        kind = "推论"
    elif THEOREM_TYPE in classes or "定理" in name or "theorem" in english.lower():
        kind = "定理"
    else:
        kind = "概念"
    return {"id": qid, "name": name, "source_name": name, "kind": kind, "qid": qid, "depth": depth,
            "seed": qid == seed, "description": description,
            "url": f"https://www.wikidata.org/wiki/{qid}"}


def graph(extraction):
    """把第二步的 Wikidata claims 转成 Neo4j 可视化图结构。"""
    location = extraction["location"]
    settings = location["settings"]
    seed = location["seed"]
    entities = extraction["entities"]
    props = extraction["properties"]
    depths = extraction["depths"]
    literal_limit = settings["字面值上限"]
    nodes = {qid: item_node(item, depths[qid], seed) for qid, item in entities.items()}
    edges = {}
    literal_groups = defaultdict(set)

    def edge(source, target, pid, owner, claim, main_pid=None):
        # 关系保留原属性编号、中文名称、方向及可追溯的 statement ID。
        key = (source, target, pid)
        record = edges.setdefault(key, {
            "source": source, "target": target, "pid": pid, "name": term(props.get(pid, {}), "labels", pid),
            "url": f"https://www.wikidata.org/wiki/Property:{pid}", "evidence": [],
        })
        evidence = {"owner": owner, "statement": claim["id"], "rank": claim["rank"],
                    "revision": entities[owner].get("lastrevid"), "qualifies": main_pid}
        if evidence not in record["evidence"]:
            record["evidence"].append(evidence)

    def literal(source, pid, value, owner, claim, main_pid=None):
        # 公式和符号作为知识点的附属节点加入图中，并受字面值上限约束。
        if not isinstance(value, str) or not value.strip():
            return
        value = value.strip()
        scope = owner if main_pid and pid == "P2534" else source
        key = hashlib.sha256(f"{source}\0{scope}\0{LITERALS[pid]}\0{value}".encode()).hexdigest()[:24]
        group = literal_groups[(source, scope, LITERALS[pid])]
        if key not in nodes:
            if len(group) >= literal_limit:
                return
            group.add(key)
            display = value.replace(r"\pi", "π").replace("^2", "²")
            label = f"{nodes[owner]['name']}：{display}" if scope != source else display
            # 附属字面值在图上比所属知识点多一条关系边。
            owner_depth = depths[source]
            nodes[key] = {
                "id": key, "name": label, "kind": LITERALS[pid], "value": value,
                "depth": owner_depth + 1, "knowledge_depth": owner_depth, "seed": False,
            }
        edge(source, key, pid, owner, claim, main_pid)

    # 先构建知识实体之间的 Wikidata 关系及其限定符公式。
    for source, target, pid, claim in claims_between(entities, entities):
        if target not in nodes:
            continue
        edge(source, target, pid, source, claim)
        for math_pid in LITERALS:
            for snak in claim.get("qualifiers", {}).get(math_pid, []):
                literal(target, math_pid, snak_value(snak), source, claim, pid)
    # 再处理实体直接声明的公式、变量和符号。
    for source, item in entities.items():
        for pid in LITERALS:
            for claim in statements(item, pid):
                literal(source, pid, snak_value(claim["mainsnak"]), source, claim)
    return {
        "run_id": location["run_id"], "topic": settings["知识点"], "seed": seed,
        "resolved_label": location.get("resolved_label") or nodes[seed]["name"], "depth": settings["深度"],
        "depth_semantics": "深度表示图上关系跳数；公式和符号附属于知识点，在该知识点层数上增加一跳。知识点扩展由配置深度限制。",
        "entity_limit": settings["实体上限"], "entity_limit_per_depth": settings["每层上限"],
        "literal_limit_per_kind_and_context": literal_limit,
        "reverse_limit_per_property": settings["反向上限"],
        "reverse_truncated": extraction["reverse_truncated"],
        "omitted_by_entity_limit": extraction["omitted_by_entity_limit"],
        "entity_count": len(entities), "nodes": list(nodes.values()), "edges": list(edges.values()),
    }


def main():
    # 读取同一轮的定位、提取产物，离线生成第三步知识图谱 JSON。
    try:
        location = read(DEFAULT_OUTPUT / LOCATION_FILE)
        extraction = read(DEFAULT_OUTPUT / EXTRACTION_FILE)
        same_run(location, extraction["location"]["run_id"])
        result = graph(extraction)
        result["extraction_id"] = extraction["extraction_id"]
        write(DEFAULT_OUTPUT / GRAPH_FILE, result)
    except (ValueError, OSError, KeyError) as error:
        print(f"构图失败：{error}", file=sys.stderr)
        return 1
    print(f'{result["topic"]} {result["seed"]} · {len(result["nodes"])} 个节点、{len(result["edges"])} 条关系')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
