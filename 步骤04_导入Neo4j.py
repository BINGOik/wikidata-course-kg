"""第 4 步：核对本轮文件，将图谱写入 Neo4j 并查询验证。

运行：python 步骤04_导入Neo4j.py
连接信息在终端输入，认证密码不写入文件。
"""

from getpass import getpass
import json
import re
import sys
from datetime import datetime, timezone

from neo4j import GraphDatabase
from neo4j.exceptions import Neo4jError, ServiceUnavailable

sys.dont_write_bytecode = True
from 步骤01_定位知识点 import DEFAULT_OUTPUT, LOCATION_FILE, read, same_run, write
from 步骤02_提取维基数据 import EXTRACTION_FILE
from 步骤03_构建知识图谱 import GRAPH_FILE

LABEL = "课程知识点"
OWNER = "Wikidata课程知识图谱"
REPORT_FILE = "04_入库报告.json"
STYLE_FILE = "Neo4j图谱样式.grass"
VIEW_QUERY = """MATCH (n:课程知识点 {生成器:'Wikidata课程知识图谱'})
OPTIONAL MATCH (n)-[r {生成器:'Wikidata课程知识图谱'}]->
  (m:课程知识点 {生成器:'Wikidata课程知识图谱'})
RETURN n, r, m;"""


def browser_style():
    """生成 Neo4j Browser 样式，设置节点标题、颜色和中文关系标签。"""
    return {
        f"node.{LABEL}": {
            "caption": "{name}",
            "color": "#FFB2C4",
            "border-color": "#E68EA7",
            "diameter": "85px",
            "font-size": "12px",
            "text-color-internal": "#231F23",
        },
        "relationship": {
            "caption": "<type>",
            "color": "#9EA5AD",
            "shaft-width": "2px",
            "font-size": "11px",
            "text-color-external": "#5A626E",
        },
    }


def replace(tx, graph):
    """在一个事务中替换本流程图谱，保留其他数据并核验数量。"""
    relationship_rows = []
    for row in graph["edges"]:
        if not re.fullmatch(r"P[1-9][0-9]*", row["pid"]):
            raise ValueError(f"无效的属性编号：{row['pid']}")
        relationship_name = row["name"].strip()
        relationship_type = relationship_name if re.search(r"[\u3400-\u9fff]", relationship_name) else "维基数据关系"
        relationship_rows.append({
            "source": row["source"], "target": row["target"], "名称": row["name"],
            "类型": relationship_type,
            "属性": row["pid"], "属性链接": row["url"],
            "陈述证据": json.dumps(row["evidence"], ensure_ascii=False),
        })
    # 使用唯一槽位锁定当前图，串行化重复导入并定位本流程已有节点。
    tx.run(f"MERGE (n:{LABEL} {{图谱位置:$owner}}) SET n.生成器=$owner, n.导入批次=$batch",
           owner=OWNER, batch=graph["extraction_id"]).consume()
    tx.run(f"MATCH (a:{LABEL} {{生成器:$owner}})-[r {{生成器:$owner}}]->"
           f"(b:{LABEL} {{生成器:$owner}}) DELETE r", owner=OWNER).consume()
    tx.run(f"MATCH (n:{LABEL} {{生成器:$owner}}) WHERE n.图谱位置 IS NULL DELETE n",
           owner=OWNER).consume()
    rows = [{"name": node["name"], "编号": node["id"], "名称": node["name"],
             "类别": node["kind"], "深度": node["depth"],
             "知识点深度": node.get("knowledge_depth", node["depth"]),
             "起点": node["seed"], "描述": node.get("description"), "来源": node.get("url"),
             "原始名称": node.get("source_name"),
             "原始值": node.get("value")} for node in graph["nodes"]]
    root, = [row for row in rows if row["起点"]]
    tx.run(f"MATCH (n:{LABEL} {{图谱位置:$owner}}) SET n += $row", owner=OWNER, row=root).consume()
    tx.run(f"UNWIND $rows AS row CREATE (n:{LABEL}) SET n = row, n.生成器=$owner",
           rows=[row for row in rows if not row["起点"]], owner=OWNER).consume()
    # 按 Wikidata 中文属性名动态创建关系类型，原始 P 编号保存在关系属性中。
    tx.run(
        f"""UNWIND $rows AS row
        MATCH (a:{LABEL} {{编号:row.source, 生成器:$owner}}), (b:{LABEL} {{编号:row.target, 生成器:$owner}})
        CREATE (a)-[r:$(row.类型)]->(b)
        SET r.名称 = row.名称, r.属性 = row.属性, r.属性链接 = row.属性链接,
            r.陈述证据 = row.陈述证据, r.生成器 = $owner""",
        rows=relationship_rows, owner=OWNER,
    ).consume()
    nodes = tx.run(f"MATCH (n:{LABEL} {{生成器:$owner}}) RETURN count(n) AS total",
                   owner=OWNER).single(strict=True)["total"]
    edges = tx.run(f"MATCH (:{LABEL} {{生成器:$owner}})-[r {{生成器:$owner}}]->"
                   f"(:{LABEL} {{生成器:$owner}}) RETURN count(r) AS total",
                   owner=OWNER).single(strict=True)["total"]
    actual = nodes, edges
    if actual != (len(graph["nodes"]), len(graph["edges"])):
        raise RuntimeError(f"入库数量核验失败：{actual}")
    return actual


def database(graph):
    """从终端获取 Neo4j 连接信息，不把密码写入项目文件。"""
    uri = input("Neo4j 地址（回车用 bolt://127.0.0.1:7687）：").strip() or "bolt://127.0.0.1:7687"
    name = input("数据库名称（回车用 neo4j）：").strip() or "neo4j"
    username = input("Neo4j 用户名（关闭认证的本地库直接回车）：").strip()
    auth = (username, getpass("Neo4j 密码：")) if username else None
    with GraphDatabase.driver(uri, auth=auth, connection_timeout=5) as driver:
        with driver.session(database=name) as session:
            session.run(f"CREATE CONSTRAINT course_wikidata_current_graph IF NOT EXISTS "
                        f"FOR (n:{LABEL}) REQUIRE n.图谱位置 IS UNIQUE").consume()
            return session.execute_write(replace, graph)


def main():
    # 检查三步产物来自同一轮，再连接数据库、写图并保存报告。
    try:
        location = read(DEFAULT_OUTPUT / LOCATION_FILE)
        extraction = read(DEFAULT_OUTPUT / EXTRACTION_FILE)
        result = read(DEFAULT_OUTPUT / GRAPH_FILE)
        same_run(location, result["run_id"])
        same_run(location, extraction["location"]["run_id"])
        if result["extraction_id"] != extraction["extraction_id"]:
            raise ValueError("提取结果已更新，请重新构图后再入库。")
        nodes, edges = database(result)
        write(DEFAULT_OUTPUT / REPORT_FILE, {
            "run_id": result["run_id"], "extraction_id": result["extraction_id"],
            "topic": result["topic"], "nodes": nodes, "edges": edges,
            "imported_at": datetime.now(timezone.utc).isoformat(),
        })
    except (ValueError, OSError, RuntimeError, KeyError, EOFError, Neo4jError, ServiceUnavailable) as error:
        print(f"入库失败：{error}", file=sys.stderr)
        return 1
    print(f"已核验入库数量：{nodes} 个节点、{edges} 条关系。")
    style_path = DEFAULT_OUTPUT / STYLE_FILE
    write(style_path, browser_style())
    print(f"在 Neo4j Browser 输入 :style，通过 Upload 载入 {style_path}，再执行下方查询。")
    print(VIEW_QUERY)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
