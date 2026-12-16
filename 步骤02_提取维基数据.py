"""第 2 步：按深度逐层查找相邻实体，提取 Wikidata 原始陈述。

示例：python -X utf8 步骤02_提取维基数据.py
自动读取第 1 步保存的知识点和深度。
"""

import sys
from collections import defaultdict
from datetime import datetime, timezone
from time import monotonic
from uuid import uuid4

import requests

sys.dont_write_bytecode = True
from 步骤01_定位知识点 import DEFAULT_OUTPUT, LANGUAGES, LOCATION_FILE, NON_MATH, QID, Wikidata, read, write

EXTRACTION_FILE = "02_Wikidata原始陈述.json"
SPARQL = "https://query.wikidata.org/sparql"
# 通用 Wikidata 属性范围。实体邻接和公式、符号分别通过这些属性读取。
RELATIONS = ("P1552", "P2159", "P9030", "P2384", "P7719", "P527", "P361", "P279", "P1269")
INCOMING = tuple(pid for pid in RELATIONS if pid != "P1552")
LITERALS = {"P2534": "公式", "P7235": "符号", "P7973": "符号", "P913": "符号", "P416": "符号"}
FALLBACK_SECONDS = 45


def term(entity, field, default=""):
    """按语言优先级取实体的标签或描述。"""
    values = entity.get(field, {})
    return next((values[lang]["value"] for lang in LANGUAGES if lang in values), default)


def statements(entity, pid):
    """过滤废弃陈述，并优先采用 Wikidata 标为 preferred 的陈述。"""
    claims = [claim for claim in entity.get("claims", {}).get(pid, [])
              if claim["rank"] != "deprecated" and claim["mainsnak"]["snaktype"] == "value"]
    preferred = [claim for claim in claims if claim["rank"] == "preferred"]
    return preferred or claims


def snak_value(snak):
    """从 Wikidata 的属性值结构中取出实体 QID 或字面值。"""
    value = snak.get("datavalue", {}).get("value")
    return value.get("id", value.get("text")) if isinstance(value, dict) else value


def incoming_by_property(api, targets, properties, limit):
    """逐项查询备用索引，超出等待上限时停止本轮。"""
    deadline = monotonic() + FALLBACK_SECONDS
    rows = []
    truncated = set()
    total = len(targets) * len(properties)
    for number, (target, pid) in enumerate(((q, p) for q in targets for p in properties), 1):
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise ValueError(f"备用反向查询已等待 {FALLBACK_SECONDS} 秒，完成 {number - 1}/{total} 项，请稍后重跑第 2 步。")
        if api.progress:
            print(f"备用查询 {number}/{total}：{target} {pid}", flush=True)
        timeout = (min(3, remaining / 3), min(6, remaining / 3))
        data = api.api(timeout=timeout, action="query", list="search", srnamespace=0,
                       srsearch=f"haswbstatement:{pid}={target}", srlimit=limit + 1)
        hits = data["query"]["search"]
        if len(hits) > limit:
            truncated.add((target, pid))
        rows.extend((row["title"], target, pid) for row in hits[:limit])
    return rows, truncated


def incoming(api, targets, properties, limit):
    """批量收集当前层的反向候选，查询结果随后与原始陈述核对。"""
    rows = []
    truncated = set()
    target_values = " ".join(f"wd:{target}" for target in targets)
    property_values = " ".join(f"wdt:{pid}" for pid in properties)
    query_limit = min(max(100, len(targets) * len(properties) * (limit + 1)), 3000)
    query = (
        "PREFIX wd: <http://www.wikidata.org/entity/>\n"
        "PREFIX wdt: <http://www.wikidata.org/prop/direct/>\n"
        "SELECT ?source ?target ?prop WHERE { "
        f"VALUES ?target {{ {target_values} }} "
        f"VALUES ?prop {{ {property_values} }} "
        "?source ?prop ?target . "
        "} LIMIT " + str(query_limit)
    )
    if api.progress:
        print(f"查询 {len(targets)} 个当前层实体的反向关系...", flush=True)
    try:
        bindings = api.request(SPARQL, {"format": "json", "query": query})["results"]["bindings"]
    except (requests.RequestException, ValueError) as error:
        if api.progress:
            status = getattr(getattr(error, "response", None), "status_code", None)
            reason = f"HTTP {status}" if status else type(error).__name__
            print(f"反向关系批量查询失败（{reason}），切换到备用接口。", flush=True)
        return incoming_by_property(api, targets, properties, limit)
    if len(bindings) >= query_limit:
        if api.progress:
            print("反向关系达到批量查询上限，切换到逐项查询。", flush=True)
        return incoming_by_property(api, targets, properties, limit)

    # 反向索引返回候选后，后续仍会检查实体 claims 中的原始方向。
    counts = {}
    for row in bindings:
        source, target, pid = (row[key]["value"].rsplit("/", 1)[-1]
                               for key in ("source", "target", "prop"))
        key = target, pid
        counts[key] = counts.get(key, 0) + 1
        if counts[key] <= limit:
            rows.append((source, target, pid))
        else:
            truncated.add(key)
    if api.progress:
        print(f"反向查询返回 {len(rows)} 条候选关系。", flush=True)
    return rows, truncated


def claims_between(entities, sources):
    """遍历 Wikidata 原生关系属性，保留主体到客体的方向。"""
    for source in sources:
        item = entities[source]
        for pid in RELATIONS:
            for claim in statements(item, pid):
                target = snak_value(claim["mainsnak"])
                if isinstance(target, str) and QID.fullmatch(target) and source != target:
                    yield source, target, pid, claim


def eligible(entity):
    """过滤没有标签或描述显示为消歧义、媒体等非数学条目的实体。"""
    descriptions = " ".join(value["value"] for value in entity.get("descriptions", {}).values())
    return bool(term(entity, "labels")) and not NON_MATH.search(descriptions)


def neighbors(api, frontier, sample_limit):
    """合并本层实体的出向陈述和反向索引结果，生成下一层候选。"""
    center_items = api.entities(frontier)
    outgoing = set(frontier)
    for _, target, _, _ in claims_between(center_items, frontier):
        outgoing.add(target)
    inbound, limited = incoming(api, frontier, INCOMING, sample_limit)
    entities = api.entities(outgoing | {source for source, _, _ in inbound})
    entities = {qid: item for qid, item in entities.items() if qid == item["id"]}
    indexed = set(inbound)
    centers = set(frontier)
    suggestions = defaultdict(set)
    for source, target, pid, _ in claims_between(entities, entities):
        if source in centers and target in entities:
            suggestions[target].add((pid, source, "out"))
        if target in centers and (source, target, pid) in indexed:
            suggestions[source].add((pid, target, "in"))
    return entities, suggestions, limited


def priority(links, qid):
    # 用关系属性、已确认的邻接数和 QID 确定稳定的候选顺序。
    order = min(RELATIONS.index(pid) for pid, _, _ in links)
    return order, -len(links), int(qid[1:])


def extract(api, location):
    """从种子实体开始按层扩展，并保存本轮选中的实体及其层数。"""
    seed = location["seed"]
    settings = location["settings"]
    if api.progress:
        print(f"开始提取「{location['resolved_label']}」，目标深度 {settings['深度']}。", flush=True)
    entities = api.entities([seed])
    if seed not in entities:
        raise ValueError(f"Wikidata 实体 {seed} 已不可用，请重新定位。")
    depths = {seed: 0}
    frontier = [seed]
    limited = set()
    omitted = 0
    for depth in range(1, settings["深度"] + 1):
        # 每一轮只扩展上一层，并遵守每层和实体总数上限。
        if len(depths) >= settings["实体上限"]:
            if api.progress:
                print("达到实体数量上限，停止扩展。", flush=True)
            break
        if api.progress:
            print(f"第 {depth}/{settings['深度']} 层：从 {len(frontier)} 个实体扩展。", flush=True)
        candidates, links, partial = neighbors(api, frontier, settings["反向上限"])
        limited.update(partial)
        order = sorted((qid for qid in links if qid not in depths and eligible(candidates[qid])),
                       key=lambda qid: priority(links[qid], qid))
        frontier = order[:min(settings["每层上限"], settings["实体上限"] - len(depths))]
        omitted += len(order) - len(frontier)
        if not frontier:
            if api.progress:
                print(f"第 {depth} 层没有新的数学实体，停止扩展。", flush=True)
            break
        for qid in frontier:
            entities[qid] = candidates[qid]
            depths[qid] = depth
        if api.progress:
            print(f"第 {depth} 层新增 {len(frontier)} 个实体，累计 {len(depths)} 个。", flush=True)

    if api.progress:
        print(f"已选取 {len(entities)} 个实体，正在读取原始陈述和属性名称。", flush=True)
    # 获取属性中文名称，供第三步写入关系标签和溯源信息。
    props = api.entities(list(RELATIONS) + list(LITERALS))
    return {
        "location": location, "entities": entities, "properties": props, "depths": depths,
        "reverse_truncated": sorted(limited),
        "omitted_by_entity_limit": omitted,
    }


def main():
    # 从第一步产物读取课题，执行分层 API 提取并保存原始陈述。
    started = monotonic()
    try:
        location = read(DEFAULT_OUTPUT / LOCATION_FILE)
        result = extract(Wikidata(progress=True), location)
        result["extraction_id"] = uuid4().hex
        result["extracted_at"] = datetime.now(timezone.utc).isoformat()
        print("查询完成，正在保存原始陈述。", flush=True)
        write(DEFAULT_OUTPUT / EXTRACTION_FILE, result)
    except KeyboardInterrupt:
        print("\n已取消本轮提取。", file=sys.stderr)
        return 130
    except requests.Timeout:
        print("提取失败：Wikidata 请求超时，请稍后重跑第 2 步。", file=sys.stderr)
        return 1
    except (requests.RequestException, ValueError, OSError, KeyError) as error:
        print(f"提取失败：{error}", file=sys.stderr)
        return 1
    print(f'已提取 {len(result["entities"])} 个实体的原始陈述，用时 {monotonic() - started:.1f} 秒。')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
