"""第 1 步：在终端输入知识点和深度，定位 Wikidata 实体。

运行：python 步骤01_定位知识点.py
依赖：python -m pip install requests==2.34.2 neo4j==5.28.8
"""

import hashlib
import json
import os
import re
import sys
import tempfile
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry

API = "https://www.wikidata.org/w/api.php"
# 实体标签按简体中文、中文变体和英文顺序显示。
LANGUAGES = ("zh-hans", "zh-cn", "zh", "en")
QID = re.compile(r"Q[1-9][0-9]*")
NON_MATH = re.compile(
    r"消歧义|维基媒体|姓氏|中日韩文字|学术文章|"
    r"disambiguation|wikimedia|family name|unicode character|scientific article|scholarly article"
    r"|fictional character|political party"
    r"|\b(?:film|movie|television|album|song|politician|footballer|actor|"
    r"village|municipality|taxon|surname)\b", re.I
)
ROOT = Path(__file__).resolve().parent
DEFAULT_OUTPUT = ROOT.with_name(f"{ROOT.name}_数据")
LOCATION_FILE = "01_实体定位.json"
DEFAULT_LIMITS = {
    "实体上限": 19,
    "每层上限": 9, "反向上限": 14, "字面值上限": 2,
}
DEFAULT_DEPTH = 2


class Wikidata:
    """提供 Wikidata 搜索、实体读取、缓存和网络请求进度输出。"""

    def __init__(self, progress=False):
        self.progress = progress
        self.cache = Path(tempfile.gettempdir()) / "wikidata-course-graph-v1"
        self.cache.mkdir(exist_ok=True)
        self.items = {}
        self.session = requests.Session()
        self.session.headers["User-Agent"] = (
            "CourseMathGraph/1.0 (local educational graph; Python requests) "
            + os.environ.get("WIKIDATA_CONTACT", "")
        ).rstrip()
        retries = Retry(total=1, connect=1, read=0, status=0, respect_retry_after_header=False)
        self.session.mount("https://", HTTPAdapter(max_retries=retries))

    def request(self, endpoint, params, *, timeout=(6, 18)):
        # 请求参数生成缓存键，近期重复请求直接读取本地 JSON。
        key = hashlib.sha256(json.dumps([endpoint, params], sort_keys=True).encode()).hexdigest()
        path = self.cache / (key + ".json")
        if path.exists() and time.time() - path.stat().st_mtime < 43200:
            if self.progress:
                print(f"读取请求缓存：{params.get('action', 'Wikidata SPARQL')}", flush=True)
            return json.loads(path.read_text(encoding="utf-8"))
        label = params.get("action", "Wikidata SPARQL")
        if self.progress:
            print(f"正在请求：{label}", flush=True)
        started = time.monotonic()
        response = self.session.get(endpoint, params=params, timeout=timeout)
        response.raise_for_status()
        data = response.json()
        if "error" in data:
            raise ValueError(data["error"]["info"])
        with tempfile.NamedTemporaryFile(mode="w", dir=self.cache, encoding="utf-8", delete=False) as file:
            json.dump(data, file, ensure_ascii=False)
        Path(file.name).replace(path)
        if self.progress:
            print(f"请求完成，用时 {time.monotonic() - started:.1f} 秒。", flush=True)
        return data

    def api(self, *, timeout=(6, 18), **params):
        return self.request(API, {"format": "json", **params}, timeout=timeout)

    def search(self, name):
        """按用户输入的原始名称搜索 Wikidata 条目。"""
        return self.api(action="wbsearchentities", search=name, language="zh-hans",
                        uselang="zh-hans", type="item", limit=15)["search"]

    def entities(self, ids):
        """批量读取实体的标签、描述和 claims，处理重定向。"""
        missing = sorted(set(ids) - self.items.keys())
        for start in range(0, len(missing), 45):
            batch = missing[start:start + 45]
            if self.progress:
                print(f"读取实体批次 {start // 45 + 1}/{(len(missing) + 44) // 45}，本批 {len(batch)} 个。", flush=True)
            data = self.api(action="wbgetentities", ids="|".join(batch), redirects="yes",
                            props="info|labels|descriptions|claims", languages="|".join(LANGUAGES))
            entities = data["entities"]
            self.items.update(entities)
            for redirect in data.get("redirects", []):
                self.items[redirect["from"]] = entities[redirect["to"]]
        return {qid: self.items[qid] for qid in ids if qid in self.items and "missing" not in self.items[qid]}


def read(path):
    """读取上一步生成的 JSON 文件。"""
    if not path.is_file():
        raise ValueError(f"缺少 {path}，请先完成上一步。")
    with path.open(encoding="utf-8-sig") as source:
        return json.load(source)


def write(path, data):
    """用临时文件原子写入 JSON，避免留下半成品。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    print(path.resolve(), flush=True)


def same_run(location, run_id):
    """校验相邻步骤是否使用同一轮的中间文件。"""
    if location["run_id"] != run_id:
        raise ValueError("上一步的产物来自较早的运行，请从当前输入重新执行该步骤。")


def normalized(text):
    """统一全角字符和大小写，比较用户输入与实体标签。"""
    return unicodedata.normalize("NFKC", text).strip().casefold()


def resolve(api, title):
    """将用户输入唯一映射到 Wikidata QID，存在歧义时由用户选择。"""
    qid = title.upper()
    if not QID.fullmatch(qid):
        hits = [row for row in api.search(title)
                if not NON_MATH.search(row.get("description") or "")]
        exact = [row for row in hits if normalized(title) in
                 {normalized(row.get("label", "")), normalized(row.get("match", {}).get("text", ""))}]
        if len(exact) == 1:
            return exact[0]["id"], exact[0].get("label") or title
        # 不自动猜测含义，列出少量候选供用户选择。
        candidates = (exact or hits)[:5]
        print(f"无法唯一定位「{title}」。")
        for number, row in enumerate(candidates, 1):
            print(f"{number}. {row.get('label') or row['id']} ({row['id']}) {row.get('description') or ''}")
        while True:
            qid = input("请输入候选序号或 Wikidata QID，回车退出：").strip().upper()
            if not qid:
                raise ValueError("未选择 Wikidata 实体。")
            if qid.isascii() and qid.isdecimal() and len(qid) == 1:
                number = int(qid)
                if 1 <= number <= len(candidates):
                    qid = candidates[number - 1]["id"]
            if QID.fullmatch(qid):
                break
            print("请输入列表中的序号或有效的 QID。")

    item = api.entities([qid]).get(qid)
    if item is None:
        raise ValueError(f"Wikidata 未找到实体 {qid}。")
    labels = item.get("labels", {})
    label = next((labels[language]["value"] for language in LANGUAGES if language in labels), qid)
    return item["id"], label


def ask_depth():
    """询问实体关系扩展深度，回车采用默认值。"""
    while True:
        answer = input(f"请输入关系扩展深度（回车用 {DEFAULT_DEPTH}）：").strip()
        if not answer:
            return DEFAULT_DEPTH
        try:
            depth = int(answer)
        except ValueError:
            depth = -1
        if depth >= 0:
            return depth
        print("请输入大于或等于 0 的整数。")


def main():
    # 收集运行输入，定位实体，并写下后续步骤共同读取的参数和 QID。
    try:
        title = input("请输入课程知识点名称或 Wikidata QID：").strip()
        if not title:
            raise ValueError("课程知识点名称不能为空。")
        depth = ask_depth()
        seed, resolved_label = resolve(Wikidata(), title)
        settings = {"知识点": title, "深度": depth, **DEFAULT_LIMITS}
        write(DEFAULT_OUTPUT / LOCATION_FILE, {
            "run_id": uuid4().hex, "settings": settings, "seed": seed, "resolved_label": resolved_label,
            "located_at": datetime.now(timezone.utc).isoformat(),
        })
    except (requests.RequestException, ValueError, OSError, KeyError, EOFError) as error:
        print(f"定位失败：{error}", file=sys.stderr)
        return 1
    print(f"{title} → {resolved_label} ({seed})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
