# 调试日志（第一轮）

系统“今天”固定为 2026-09-01。下面所有命令都在 `D:\AIproject\moneki-intern-takehome`
下执行；Windows 没有 `make`，等价命令是 `python -m kbqa.rebuild`。

## 0. 结论速览

| # | 问题 | 位置（3af4d5c） | 修复 commit |
|---|---|---|---|
| 1 | 多行订单被当成重复行删掉 | `starter/kbqa/cleaning.py:143` | `3a044d0` |
| 2 | 指标口径：退款未计入、订单数按行数算 | `starter/kbqa/tools.py:87-114` | `2c7f5a0` |
| 3 | `kb_docs` 统计的是目录文件数 | `starter/kbqa/service.py:70` | `152f7ad` |
| 4 | 只加载 `.md`，`.txt` / `.html` 从未进索引 | `starter/kbqa/loader.py:13` | `f3686ce` |
| 5 | 每篇文档的片段互相覆盖，只剩最后一块 | `starter/kbqa/index.py:161` | `5cea302` |
| 6 | 索引缓存键不感知知识库内容 | `starter/kbqa/index.py:23-27` | `5cea302` |
| 7 | 中文不分词，BM25 永远零命中 | `starter/kbqa/tokenizer.py:20-22` | `34ca261` |

回归测试在 `54daa6d` 单独提交。

## 1. 复现与初始基线

用作业包原始代码（`3af4d5c`）重建、起服务、跑公开题库：

```powershell
cd starter
.venv\Scripts\python.exe -m kbqa.rebuild
.venv\Scripts\python.exe -m uvicorn kbqa.server:app --host 127.0.0.1 --port 8001
# 另开终端，仓库根目录
python eval/run_eval.py --base-url http://127.0.0.1:8001 --questions eval/public_questions.jsonl
```

结果 **7.00 / 22.00（31.8%）**：metrics 2/6、retrieval 5/15、health 0/1。
完整报告存在 [`docs/baseline/report.md`](docs/baseline/report.md)。

`/api/health` 快照：

```json
{"kb_docs": 36, "kb_chunks": 25, "valid_sales_rows": 17839,
 "cleaning_report": {"raw_rows": 18506, "removed": {"6_duplicate_row": 429},
                     "kept_rows": 17839, "kept_sales_rows": 17802, "kept_refund_rows": 37}}
```

### 交接文档里站不住的说法

`HANDOVER.md` 有三条“目前的状态”，对照基线都不成立，这也是我一开始把注意力放到
检索与清洗上的原因：

- “检索命中率 95%” → 公开题库检索只有 5/15，且 7 道题返回的是同一串兜底文档。
- “测试全部通过” → 测试确实绿，但 `tests/conftest.py` 把 `Retriever.search`
  整个替换成固定返回，检索和指标口径根本没被测试覆盖。
- “md、txt、html 三种格式都支持” → 索引只有 25 篇，`.txt`/`.html` 一个都没进来。

## 2. 分数是分几步涨上去的

题面说问题会互相遮挡，我按 commit 逐个版本重建并跑全量题库来确认（不是只看最终分）：

| 代码版本 | 总分 | metrics | retrieval | health | 说明 |
|---|---|---|---|---|---|
| `3af4d5c` 原始 | 7.00 / 22 | 2/6 | 5/15 | 0/1 | 基线 |
| `3a044d0` 只修清洗 | 9.00 / 22 | 4/6 | 5/15 | 0/1 | 清洗对了，指标口径仍错，检索纹丝不动 |
| `5cea302` 修到索引 | 16.00 / 22 | 6/6 | 9/15 | 1/1 | 指标与文档加载都对了，中文题仍全错 |
| `34ca261` 最终 | **22.00 / 22** | 6/6 | 15/15 | 1/1 | 分词修好后检索补齐 |

也就是说：只修清洗时 M03/M04/M05/M06 变绿、M01/M02 仍红（退款与多行订单）；
只修到索引时 6 道纯中文检索题（R01/R04/R05/R11/R13/R15）仍然红。
如果只看最后一跳，会误以为“改分词就全好了”。

## 问题 1：多行订单被当成重复行删掉

| 项 | 内容 |
|---|---|
| 现象 | 基线 N01 的 `valid_sales_rows` 是 17839，契约示例/期望是 18168；M01/M02 的 `net_revenue`、`orders`、`qty` 全部偏低；`cleaning_report.removed["6_duplicate_row"]` 高达 429。 |
| 假设 | A：源数据真有 429 条完全重复行；B：判重键用错；C：`DD-MM-YYYY` 日期解析方向反了，把合法行当脏数据。 |
| 验证 | C 排除：`1_unparseable_date` 只有 8 条，方向若反了会远大于此。A 存疑：429 条占 2.3%，且 `kept_rows` 与期望正好差 329 条。读 `clean_rows`：第 142 行算出了七字段 `key`，第 143 行却写 `if order_id in seen`。按 KB-001 §3.6 用七字段重算源数据：`kept_rows 18168`（销售 18086 + 退款 82），且 M01–M06 的期望值全部对上。 |
| 根因 | `starter/kbqa/cleaning.py:143`（3af4d5c）：`if order_id in seen:` / `seen.add(order_id)`，按订单号而不是七字段判重。同一订单点两个商品时，第二条起被删。 |
| 修复 | `3a044d0`，改为 `if key in seen:` / `seen.add(key)`。 |
| 回归测试 | `test_cleaning_keeps_multiline_order_and_drops_exact_duplicates`。在 3af4d5c 上运行：FAILED（只保留 1 行，期望 2 行）。 |

## 问题 2：指标口径不符合 KB-001 §4

| 项 | 内容 |
|---|---|
| 现象 | M01 的 `refund_amount` 恒为 `0.0`（期望 711.0），`net_revenue` 156082（期望 157717），`orders` 4279（期望 4286）；M02 同样。而 `cleaning_report` 里明明有 `kept_refund_rows`。 |
| 假设 | A：SQL 把退款行过滤掉了；B：订单数用了明细行数而不是不同订单号；C：M03 的 96 元差额是退款造成的。 |
| 验证 | 读 `query_metrics`：SQL 是 `WHERE ... AND is_refund = 0`，`refund_amount` 那列直接写死 `0`，订单数是 `COUNT(*)`。A、B 命中。C 排除：M03 期望 `refund_amount` 为 0，差额来自被误删的多行订单（问题 1），不是退款。按 KB-001 重算：净营业额 = 销售 + 退款（退款为负），订单数 = 销售行 `COUNT(DISTINCT order_id)`，销量 = 销售 qty − 退款 qty；得到 157717 / 711 / 4286 / 6572，与 M01 完全一致。 |
| 根因 | `starter/kbqa/tools.py:87-114`（3af4d5c）：`WHERE ... AND is_refund = 0`、`COUNT(*)`、`refund_cents` 恒 0。 |
| 修复 | `2c7f5a0`：一次扫描同时算净额、退款额、去重订单数、净销量；`refund_amount` 取退款行金额之和的绝对值。 |
| 回归测试 | `test_metrics_summary_matches_kb001`（修复前 FAILED）、`test_metrics_empty_range_returns_zero_and_null_aov`（空区间契约，修复前后都应为绿）。 |

## 问题 3：`/api/health` 的 `kb_docs` 统计的是文件数

| 项 | 内容 |
|---|---|
| 现象 | N01 期望 `kb_docs = 35`，实际 36；同一份 health 里 `kb_warnings` 已经写明“跳过没有 KB 编号的文件：README.md”。 |
| 假设 | 统计口径把 `knowledge_base/README.md` 也算成了文档。 |
| 验证 | `knowledge_base/` 下共 36 个文件，`KB-\d+` 开头的是 35 个；索引本身 `len(index.docs_meta) == 35`。契约 §1 明确“不是目录里的文件数”。 |
| 根因 | `starter/kbqa/service.py:70`（3af4d5c）：`sum(1 for path in kb_dir.rglob("*") if path.is_file())`。 |
| 修复 | `152f7ad`：改为 `len(self.index.docs_meta)`，即实际进入索引的文档数。 |
| 回归测试 | `test_health_counts_indexed_documents_not_files`（3 个文件里 1 个 README，期望 2）。 |

## 问题 4：`.txt` / `.html` 文档从未进入索引

| 项 | 内容 |
|---|---|
| 现象 | R03（KB-062）、R04（KB-022）、R05（KB-061）全为 0，返回的 top-5 里没有这三个编号；重建日志只有 25 篇文档，而目录里有 35 份 KB 文档。 |
| 假设 | A：后缀白名单把 txt/html 挡掉了；B：HTML 解析器坏了、txt 编码解不开。 |
| 验证 | 读 `loader.py:13`：`SUPPORTED_SUFFIXES = {".md", ".markdown"}`；但 `load_document` 里已经有 `.txt` / `.html` 的解析分支（含 GB18030 兜底）。说明文件根本没被读，不是解析失败。B 排除。 |
| 根因 | `starter/kbqa/loader.py:13`（3af4d5c），`load_knowledge_base` 在 `loader.py:288` 按这个集合过滤。 |
| 修复 | `f3686ce`：白名单补 `.txt`、`.html`、`.htm`。 |
| 回归测试 | `test_loader_reads_txt_and_html_documents`：临时目录放 md/txt(GB18030)/html 各一份 + README，期望 3 篇；修复前只有 1 篇。 |

## 问题 5：每篇文档的片段互相覆盖，只剩最后一块

| 项 | 内容 |
|---|---|
| 现象 | 重建日志“25 篇文档，25 个片段”，一篇文档平均一个片段；`/api/retrieve` 手测返回 `KB-001#10`——既然编号到了 #10，说明切块器切出了 10 块，但索引里只剩最后一块。R06/R07 偶尔能过，是因为标题里恰好带查询词。 |
| 假设 | A：切块参数太大，每篇本来就只有一块；B：建索引时按 `doc_id` 去重把片段覆盖了。 |
| 验证 | A 排除：直接调 `chunk_documents`，KB-001 有 10 块。B 命中：`build_index` 用 `{chunk.doc_id: chunk}` 建字典，同 key 后者覆盖前者。 |
| 根因 | `starter/kbqa/index.py:161`（3af4d5c）：`chunks = list({chunk.doc_id: chunk for chunk in chunk_documents(documents)}.values())`。 |
| 修复 | `5cea302`：改为 `chunks = chunk_documents(documents)`；索引变成 35 篇 / 186 片段。 |
| 回归测试 | `test_index_keeps_every_chunk_of_a_document`：一篇长文档期望 `len(chunks) > 1` 且 chunk_id 不重复；修复前只有 1 块。 |

## 问题 6：索引缓存键感知不到知识库变化

| 项 | 内容 |
|---|---|
| 现象 | 契约 §5 要求“索引必须能感知知识库的变化”。基线 `index_key` 恒为 `8651fac326e2`，只由三个版本号决定。 |
| 假设 | “重建会覆盖缓存，所以没关系”——排除：评审只替换 `data/` 与 `knowledge_base/` 目录，`.cache/index.json` 还在；`load_index(rebuild=False)` 会直接命中旧缓存。 |
| 验证 | 两个内容不同的临时知识库目录，`content_key` 返回同一个值；改文件内容后仍不变。修复后同样的实验返回不同值，且 `load_index` 会重建并读到新正文。 |
| 根因 | `starter/kbqa/index.py:23-27`（3af4d5c）：只哈希 `INDEX_VERSION / CHUNKER_VERSION / TOKENIZER_VERSION`。 |
| 修复 | `5cea302`：按相对路径排序，把每个文件的路径、长度和内容哈希一起算进去。 |
| 回归测试 | `test_index_cache_key_changes_when_knowledge_base_changes`、`test_load_index_rebuilds_when_document_changes`（后者改文件后重新 `load_index`，断言新正文进了索引）。 |

## 问题 7：中文不分词，BM25 零命中后退化成按顺序补齐

| 项 | 内容 |
|---|---|
| 现象 | 手测 `POST /api/retrieve` 返回的片段 `score = 0.0`；R01/R04/R05/R08/R11/R13/R15 都返回同一串 `["KB-001","KB-003","KB-020","KB-021","KB-023"]`——这是 `retriever.py` 里“凑满 top_k”的兜底顺序，不是检索结果。 |
| 假设 | A：索引片段太少；B：元数据过滤把正确文档排除了；C：分词只按空白切，中文整句成了一个 token。 |
| 验证 | A 排除：修到 186 个片段后 retrieval 仍只有 9/15，且中文题 score 仍为 0。B 排除：这几道题命中的文档没有 `effective_from` / `superseded_by` 冲突，`filtered` 为空。C 命中：`tokenize("外卖订单多久内可以退款")` 返回一个整串，语料里不可能有同款整串。改成二元组后同一查询切出 `外卖/卖订/订单/…/退款`，KB-013 得分立刻大于 0。 |
| 根因 | `starter/kbqa/tokenizer.py:20-22`（3af4d5c）：`return normalise(text).split()`。 |
| 修复 | `34ca261`：英文/数字按词切，中文按相邻两字切二元组（只依赖标准库），并提升 `TOKENIZER_VERSION` 让缓存失效。 |
| 回归测试 | `test_tokenize_chinese_as_bigrams`、`test_retrieval_matches_chinese_query`（临时知识库两篇文档，断言中文查询的第一条命中且 `score > 0`）。 |

## 3. 修复后的验证

```powershell
cd starter
.venv\Scripts\python.exe -m kbqa.rebuild
.venv\Scripts\python.exe -m pytest tests -q
# 27 passed
```

重建输出：`kept_rows: 18168`（销售 18086 + 退款 82），`35 篇文档，186 个片段`。
`/api/health`：`kb_docs 35`、`kb_chunks 186`、`valid_sales_rows 18168`。

最终公开评测 **22.00 / 22.00（100%）**，报告见
[`docs/final/report.md`](docs/final/report.md)。

回归测试的“修复前确实是红的”证据：把 `starter/kbqa` 的修复 stash 掉、只留新测试，在
原始代码上跑：

```
FAILED tests/test_regressions.py::test_cleaning_keeps_multiline_order_and_drops_exact_duplicates
FAILED tests/test_regressions.py::test_metrics_summary_matches_kb001
FAILED tests/test_regressions.py::test_health_counts_indexed_documents_not_files
FAILED tests/test_regressions.py::test_loader_reads_txt_and_html_documents
FAILED tests/test_regressions.py::test_index_keeps_every_chunk_of_a_document
FAILED tests/test_regressions.py::test_tokenize_chinese_as_bigrams
FAILED tests/test_regressions.py::test_retrieval_matches_chinese_query
FAILED tests/test_regressions.py::test_index_cache_key_changes_when_knowledge_base_changes
FAILED tests/test_regressions.py::test_load_index_rebuilds_when_document_changes
9 failed, 1 passed
```

唯一通过的是空区间的契约测试，它本来就不是回归用例。

## 4. 自己拍板的几个取舍

- **中文用二元组而不是引第三方分词库**：作业只要求标准库可跑（`requirements.txt`
  只有 fastapi/uvicorn/httpx/pytest），二元组不需要词典，换知识库也不会退化。
  代价是索引词量变多，但几十篇文档完全够快（重建 0.3 秒）。
- **`aov` 的分母用有效订单数，不是明细行数**：以 KB-001 v3 §4 为准；v2（KB-002）
  用行数，且 v2 已被 v3 取代，不采用。
- **退款按退款行自己的日期归属**：KB-001 §4 最后一条，`daily` 不回溯原单日期。
- **`/api/retrieve` 的 `top_k` 用兜底片段补满**：契约 §4 要求恰好 `top_k` 条，
  只有索引片段不足时才允许更少。补上的片段 `score` 为 0，问答链路不拿它们作答。
  这条逻辑原本就有，我没有改。
- **索引缓存仍提交进仓库**：保持交接文档里“clone 下来直接起服务”的行为，
  但缓存键现在由文件内容决定，换知识库会自动重建。

## 5. AI 用法

用了 DeepSeek Harness 的编程助手（本会话）：读代码/搜索用 read / grep / glob，
执行用 PowerShell 跑 `pytest`、`uvicorn`、`eval/run_eval.py`，用 `git worktree`
把原始提交和中间提交各跑一遍评测，用 `git` 按问题分步提交。下面这些是 AI 给过、
但后来被证明不对或不够的诊断：

1. **“`/api/metrics/daily` 也把退款排掉了”**——这是修 M06 时 AI 的第一版猜测。
   读 `tools.py` 的 SQL 后发现 `daily_metrics` 本来就是全量 `SUM(amount_cents)`、
   按 `order_id` 去重计单，M06 的差额完全来自清洗表。于是没有改 `daily`，
   避免了一次“看起来合理”的误改。
2. **补真实检索回归测试后首跑失败，AI 判断“二元组没生效”**——实际返回的是
   `KB-013`，而测试用的临时知识库里根本没有这篇文档。继续看 `conftest.py` 才发现
   session 级 fixture 把 `Retriever.search` 永久替换成了固定返回，测试拿到的是假数据。
   AI 的第二个判断（测试夹具污染）才对；修法是把替换改成用例级 `monkeypatch`。
3. **AI 写的第一版空区间测试少传了 `payment` 一列**，`sqlite3` 直接报
   `Incorrect number of bindings`。这是测试自己的错，不是产品缺陷，改测试而不是改产品。
4. **“每题固定 2 秒是服务慢”**——实际是 `localhost` 在 Windows 上先走 IPv6 回退。
   评测统一改用 `http://127.0.0.1:8000` 后单题降到 0.0 秒，服务本身没有性能问题。

另外记录一个环境问题（与代码无关）：本会话开始时 PowerShell 工具因工作区文件权限
（`grantWrite` 失败）无法启动，修复权限后才继续；这不影响上面任何结论。
