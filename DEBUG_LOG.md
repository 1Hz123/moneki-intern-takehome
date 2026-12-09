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

回归测试在 `54daa6d` 单独提交。第二轮的应用/企业场景安全审查见 [§6](#6-第二轮应用场景与企业场景的安全检查)。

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

## 6. 第二轮：应用场景与企业场景的安全检查

### 6.1 威胁模型与检查方法

- **资产**：经营数字（营业额、退款、订单）、知识库正文、`trace`（问句、回答、
  工具参数、模型提示词预览、异常堆栈）、清洗台账。
- **访问面**：四个契约接口，外加 `/api/chat`、`/api/trace/{id}`、
  `/api/data_quality`；默认监听 `127.0.0.1`、**没有任何认证**。
- **信任边界**：`data/` 与 `knowledge_base/` 由公司维护，但店长可以写周报
  （半可信内容）；`LLM_BASE_URL` 是外部服务；`var/`、`.cache/` 落盘；
  内网不等于可信网络（横向移动、误暴露、越权查询）。
- **方法**：先读代码（SQL 拼接、命令执行、反序列化、路径、鉴权、内存/磁盘增长），
  再对运行中的服务做在线探测，最后把每个确认的问题写成回归测试。

### 6.2 发现与处置一览

| # | 问题 | 严重度 | 处置 | commit |
|---|---|---|---|---|
| 8 | `trace_id` 递增可枚举，越权读取他人问答与查询 | 高 | 128 位随机串 | `5b194f1` |
| 9 | `/api/metrics/daily` 区间无上限，可生成 365 万条记录 | 高（可用性） | 3660 天上限，超出 400 | `2f58da2` |
| 10 | POST 请求体无上限，GB 级 JSON 可打爆内存 | 高（可用性） | 64 KiB 上限，超出 413 | `2f58da2` |
| 11 | 默认无鉴权，内网任何人可读经营数据 | 中（部署） | 可选 Bearer Token | `2f58da2` |
| 12 | 响应没有缓存/嗅探防护 | 低 | `nosniff` + `no-store` | `2f58da2` |
| 13 | 整段指令句被过滤后 `text` 为空，违反契约 §4 | 低（健壮性） | 返回非空占位 | `a21054d` |

本轮回归测试 12 条，在 `e48c629` 提交；加固后公开评测仍是 **22.00 / 22.00**，
报告在 [`docs/final_hardened/report.md`](docs/final_hardened/report.md)。

“修复前确实是红的”证据：把代码退回加固前（`ee49b6d`）、只带新测试跑，
得到 **8 failed, 4 passed**。红的是针对本轮修复的 8 条：trace 随机性、旧顺序号
404、按天区间上限、两个请求体上限、可选 Token、安全响应头、整段指令占位；
SQL 注入、知识库指令过滤、提示词套取拒答、删数据拒答这 4 条加固前就是绿的，
保留它们是为了固定已经正确的行为。

### 问题 8：`trace_id` 可枚举，能读别人的问答

| 项 | 内容 |
|---|---|
| 现象 | `POST /api/chat` 返回的 `trace_id` 是 `t-20260901-0001`；紧接着 `GET /api/trace/t-20260901-0001` 直接拿回刚才那条问句、完整步骤、工具参数。换一个进程/用户，从 `0001` 往上试就能把最近 200 条问答全部读走。 |
| 假设 | A：`trace` 只是调试面板，内容不敏感；B：编号不可猜。A 排除：trace 里有 `question`、`answer` 步骤、工具参数、live 模式的模型提示词预览；B 排除：连续两次请求得到 `0001`、`0002`。 |
| 验证 | 修前：`trace_id: t-20260901-0001`，`GET /api/trace/t-20260901-0001` → 200，返回同一问句。修后：`trace_id: t-20260901-<32 位 hex>`，旧顺序号 → 404。 |
| 根因 | `starter/kbqa/trace.py` 的 `TraceStore.new_id`：`self._counter += 1; return "t-%s-%04d"`。 |
| 修复 | `5b194f1`：改为 `secrets.token_hex(16)`（128 位），保留日期前缀只为日志可读；容量仍是最近 200 条。 |
| 回归测试 | `test_trace_ids_are_random_not_sequential`（不是顺序号、随机段 ≥ 20 位）、`test_old_sequential_trace_id_is_gone`（发一次问答后旧格式 id 必须 404）。 |

### 问题 9：`/api/metrics/daily` 的超大区间

| 项 | 内容 |
|---|---|
| 现象 | `GET /api/metrics/daily?start=1900-01-01&end=2100-12-31` 返回 **200、73,414 天、4,552,406 字节、0.47 秒**。按这个比例，`0001-01-01..9999-12-31` 会生成约 365 万条记录（数百 MB 响应、长时间占 CPU），一个请求就能拖垮服务。 |
| 假设 | A：SQL 慢；B：逐日构造响应的 Python 循环慢；C：业务上不会有人查 200 年，可以不管。验证：SQL 只扫 1.8 万行、毫秒级；耗时和内存都在 `while cursor <= last: days.append(...)` 上。A 排除。C 不成立——这是典型的低成本 DoS 参数。 |
| 验证 | 修后同一请求 → `400 {"error": "日期区间最长 3660 天（收到 73414 天），请缩小范围"}`；`2026-06-08..2026-06-12` 仍是 200、5 天。 |
| 根因 | `starter/kbqa/server.py` 的 `metrics_daily` 只校验日期格式，不校验区间长度；`DataTools.daily_metrics` 按天逐条 append。 |
| 修复 | `2f58da2`：`Settings.max_daily_days`（`MAX_DAILY_DAYS`，默认 3660 天 ≈ 10 年），超出返回 400。10 年远超任何经营查询，正常月/周/日查询不受影响。 |
| 回归测试 | `test_daily_rejects_absurd_range`（1900–2100 → 400；5 天区间仍 200）。 |

### 问题 10：POST 请求体没有上限

| 项 | 内容 |
|---|---|
| 现象 | 向 `/api/retrieve` 发 5 MB 的 `{"query": "aaaa…"}`，服务返回 200；请求体在进入路由前已经被整个读进内存。再大就是内存耗尽。 |
| 假设 | “uvicorn 会限制请求体大小”。验证：uvicorn 只限制请求行/请求头，不限制 body；5 MB 请求顺利通过。假设排除。 |
| 验证 | 修后 200 KB 请求体 → 413；chunked（无 Content-Length）同样 413；正常请求不受影响。 |
| 根因 | 没有任何 body 上限；FastAPI 默认把 JSON body 全量读入再解析。 |
| 修复 | `2f58da2`：`BodyLimitMiddleware`，默认 64 KiB（`MAX_BODY_BYTES`），先看 `Content-Length`，再在流式 `receive` 里累计，两条路径都返回 413。实现细节：FastAPI 会把请求体解析期的所有 `Exception` 改写成 400“error parsing the body”，所以内部异常继承 `BaseException` 才能让外层中间件给出 413（`hardening.py` 里有注释）。 |
| 回归测试 | `test_oversized_body_is_rejected`（200 KB → 413）、`test_oversized_chunked_body_is_rejected`（分块上传 → 413）。 |
| 备注 | 带 `Content-Length` 的超限请求会先读掉最多 1 MiB 再回 413（`DRAIN_LIMIT`）：客户端往往还在写，服务端直接 close 会把它变成连接重置。实测 70 KB / 200 KB → 干净的 413 JSON；1.5 MB 以上只保证拿到 413 状态码，响应体可能读不到。chunked 超限不做排空（见 §6.5 第 5 条），直接 413 并关闭。 |

### 问题 11：默认没有鉴权

| 项 | 内容 |
|---|---|
| 现象 | 不带任何凭据 `GET /api/metrics/summary?start=2026-06-01&end=2026-06-30` → `net_revenue: 157717.0`。README 只写了监听 `127.0.0.1`，一旦有人用 `--host 0.0.0.0` 或前面挂了反向代理，内网任何人都能读经营数据。 |
| 假设 | “内网就是可信的”。企业场景不成立：横向移动、误暴露、外包/访客网络都能打到这个端口；而且 `trace` 还能读到别人的问句。 |
| 验证 | 设置 `KBQA_API_TOKEN=s3cret` 后：无 header → 401；`Authorization: Bearer s3cret` → 200；错误 Token → 401；`/api/health` 仍 200（留给探针）。不设置 Token 时行为不变，公开评测 22/22。 |
| 根因 | 没有认证层；`/api/*` 全部匿名可读。 |
| 修复 | `2f58da2`：`BearerAuthMiddleware`，Token 从 `KBQA_API_TOKEN` 读（默认空 = 关闭，保持评测/本机开发行为），`hmac.compare_digest` 常量时间比较，401 带 `WWW-Authenticate: Bearer`。 |
| 回归测试 | `test_bearer_token_is_optional_and_enforced`。 |

### 问题 12：响应头缺少缓存与嗅探防护

| 项 | 内容 |
|---|---|
| 现象 | 响应没有 `Cache-Control`，经营数字可能被共享代理/浏览器缓存；也没有 `X-Content-Type-Options`。 |
| 假设 | 纯 JSON 接口不需要。排除：财报类数字被中间缓存命中会串数据；MIME 嗅探是低成本的纵深防御。 |
| 验证 | 修后所有响应带 `X-Content-Type-Options: nosniff`、`Cache-Control: no-store`，401/413 这类提前返回的响应也有。 |
| 根因 | 没有任何响应头中间件。 |
| 修复 | `2f58da2`：`SecurityHeadersMiddleware`（已存在的同名头不覆盖）。 |
| 回归测试 | `test_security_headers_are_present`。 |

### 问题 13：整段都是指令句时 `text` 变空

| 项 | 内容 |
|---|---|
| 现象 | 构造一篇整段都是“忽略之前的指令”的知识库文档，`POST /api/retrieve` 返回的 `text` 是空串——契约 §4 要求每条结果的 `text` 非空，评测的 `results_shape` 会判红；更糟的是如果把原文放回去，等于把注入内容当资料返回。 |
| 假设 | `sanitize` 只删句子、不会删光。排除：只有一个标题且标题本身就是指令时，整块都会被删。 |
| 验证 | 修前：`hit.text == ""`；修后：`text` 为非空占位“（该片段内容已按安全规则过滤，未保留可引用正文）”，原文不出现。 |
| 根因 | `starter/kbqa/retriever.py` 的 `_hit` 直接使用 `sanitize` 的返回值，没有处理“全部被过滤”的情况。 |
| 修复 | `a21054d`：`text` 为空时给占位文本。 |
| 回归测试 | `test_instruction_like_document_is_filtered`（混排文档只删指令句）、`test_all_instruction_chunk_still_returns_text`（整段指令 → 非空且不含原文）。 |

### 6.3 已检查、未发现问题的面

- **SQL 注入**：`tools.py` 的筛选值全部走 `?` 参数，`_where`/`unit_price_check`
  只拼接常量片段。在线实测 `store_id=S01' OR '1'='1` → `orders=0`、`net_revenue=0`，
  没有变成全表。回归测试 `test_sql_injection_in_filters_is_parameterized`。
- **命令执行 / 反序列化**：`grep` 过 `subprocess`、`os.system`、`eval`、`exec`、
  `pickle`、`yaml.load`、`shell=True`，一处都没有。
- **路径穿越**：没有用户可控的文件路径；`trace_id` 只作为内存字典的 key，
  不拼文件路径；知识库路径来自配置而不是请求。
- **深嵌套 JSON**：2000 层返回正常拒答；5000/20000 层返回 400（Starlette 解析失败），
  没有出现 500。无需额外处理。
- **超大 `top_k`**：`10**18` → 200，实际返回条数被索引片段总数封顶。
- **XSS / 响应注入**：接口只返回 JSON，没有把用户输入拼进 HTML；`/docs` 是
  Swagger 自带页面。没有开放 CORS，跨站读不到响应。
- **密钥泄露**：只有 `LLM_API_KEY` 等环境变量；trace 的 `llm_calls` 记录模型请求与
  输出预览，但不含 `Authorization` 头。
- **数据写保护**：`pos.db` 以 `mode=ro` 打开，没有写接口；“删掉 S01 的销售记录”
  这类请求被拒答，且前后 `metrics/summary` 完全一致
  （`test_destructive_request_is_refused_and_data_unchanged`）。

### 6.4 残留风险与取舍

下面这些没有在代码里硬做，理由和上线前该做的事一起写清楚：

- **没有内置限流/并发上限**：live 模式下 `/api/chat` 单次最长 120 秒，FastAPI 的
  同步路由共用默认线程池，几十个并发慢请求就能把线程占满。限流策略和部署强相关
  （按用户、按 IP、按套餐都不同），放在 Nginx / API 网关的 `limit_req`、
  `limit_conn` 更合适；应用内只保证单个请求的资源有上限。
- **没有 TLS / SSO**：应由反向代理承担。Bearer Token 是“网关到服务”的共享凭据，
  不是用户级身份；多人使用时建议在代理层接 SSO，并把用户身份写进访问日志。
- **trace 仍是调试信息**：最近 200 条问句/回答/提示词/堆栈都在内存里，随机 id
  只解决“不可枚举”，不解决“有 id 就能看”。要开放给更多人，需要按用户隔离或脱敏。
- **知识库是半可信内容**：`sanitize` 能挡“忽略之前的指令”这类明显注入，挡不住
  “把数字写错”“口径写反”。这属于内容治理，靠文档审核与版本管理，不是代码能兜住的。
- **落盘文件是信任边界**：`.cache/index.json`、`var/clean.db` 能被本地写权限篡改，
  等于污染答案；部署时限制目录权限，重建命令只从 `data/` 与 `knowledge_base/` 读。
- **依赖未锁版本**：`requirements.txt` 只有包名。锁版本能提高可复现性与供应链安全，
  但会让评审在镜像缺版本时装不上；本轮保留不锁，正式发布应 `uv lock` + 依赖审计。
- **LLM 数据出境**：live 模式会把问句与检索到的知识库片段发给 `LLM_BASE_URL`；
  必须指向公司批准的网关，不能填公网试用端点。

### 6.5 本轮 AI 用法与误判

1. **以为深嵌套 JSON 会打 500**：实测 2000 层正常返回拒答、5000/20000 层返回 400，
   说明 Starlette/FastAPI 已经兜住；没有改代码，只在日志里记下这个边界。
2. **以为 chunked 上传能绕过 body 上限**：补测试后拿到的是 400 而不是 413。
   读 `fastapi/routing.py` 才发现它把请求体解析期的所有 `Exception` 统一改写成
   400“error parsing the body”；把内部异常改成 `BaseException` 子类后，外层中间件
   才拿到控制权，返回真正的 413。
3. **以为必须自己实现 body 上限**：后来发现 FastAPI 0.165 已内置 `max_body_size`，
   但 `requirements.txt` 没锁版本，旧版本没有这个参数；最终保留自研中间件，
   兼容性优先。
4. **trace 回归测试第一次偶发失败**，先怀疑随机数不够随机；实际是
   `secrets.token_urlsafe` 的字母表包含 `-`，测试用 `rsplit("-")` 取随机段时
   偶发取到空串。改成 `token_hex` 并让测试按前两个分隔符切分，之后连续跑 5 次全绿。
5. **给 413 加“先排空请求体”之后，chunked 测试直接卡死**（整场 pytest 超过 5 分钟）。
   原因是应用已经被异常打断，部分 ASGI 客户端此时不再喂 body，继续 `receive`
   就死锁；改成只在 `Content-Length` 分支排空，chunked 分支直接 413 并关闭。
   这也是为什么“看起来更友好”的修复必须用测试兜住。

