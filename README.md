# Wikidata 课程知识图谱复现说明

以指定课程知识点（如数学概念/定理）为起点，从 Wikidata 抽取关联实体、关系及公式/符号，构建知识图谱并导入 Neo4j 展示。

## 1. 环境准备

- **Python**：3.8+，安装依赖：
  ```bash
  python -m pip install requests==2.34.2 neo4j==5.28.8
  ```
- **Neo4j**：需 **5.26 及以上版本**（第 4 步使用动态关系类型语法，低版本会报错）。
- **网络**：第 1、2 步需可访问 `wikidata.org` 与 `query.wikidata.org`（如需代理可设置 `HTTP_PROXY`/`HTTPS_PROXY`）。

## 2. 复现步骤

在项目根目录依次运行以下 4 个脚本（Windows 建议带 `-X utf8`），所有产物自动输出到同级目录 `../Wikidata课程知识图谱_数据/`：

1. **定位起点知识点**
   ```bash
   python -X utf8 步骤01_定位知识点.py
   ```
   按提示输入知识点名称或 QID（如 `圆` / `Q17278`）及扩展深度（回车默认 `2`）；若有歧义按序号确认。输出 `01_实体定位.json`。

2. **提取 Wikidata 原始数据**
   ```bash
   python -X utf8 步骤02_提取维基数据.py
   ```
   自动读取上一步配置，逐层抓取关联实体与公式/符号陈述。输出 `02_Wikidata原始陈述.json`（本地临时目录 `wikidata-course-graph-v1` 缓存 12 小时）。

3. **离线构建知识图谱**
   ```bash
   python -X utf8 步骤03_构建知识图谱.py
   ```
   无需联网，生成分类后的节点（概念/定理/推论/公式/符号）、中文关系及溯源证据。输出 `03_知识图谱.json`。

4. **导入 Neo4j 并核验**
   ```bash
   python -X utf8 步骤04_导入Neo4j.py
   ```
   按提示输入 Neo4j 地址（默认 `bolt://127.0.0.1:7687`）、库名（默认 `neo4j`）及账号密码（无认证直接回车）。仅替换本流程标记的图谱，不影响库中其他数据。输出 `04_入库报告.json` 和 `Neo4j图谱样式.grass`。

## 3. 查看图谱（Neo4j Browser）

1. 在 Neo4j Browser 中输入 `:style`，点击 **Upload** 载入 `../Wikidata课程知识图谱_数据/Neo4j图谱样式.grass`。
2. 执行查询：
   ```cypher
   MATCH (n:课程知识点 {生成器:'Wikidata课程知识图谱'})
   OPTIONAL MATCH (n)-[r {生成器:'Wikidata课程知识图谱'}]->(m:课程知识点 {生成器:'Wikidata课程知识图谱'})
   RETURN n, r, m;
   ```

