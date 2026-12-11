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

回归测试在 `54daa6d` 单独提交。第二轮的应用/企业场景安全审查见 [§6](#6-第二轮应用场景与企业场景的安全检查)；
第三轮的静态检查收口与一次偶发失败见 [§7](#7-第三轮静态检查收口与响应体上限的竞态)；
第四轮的类型检查清零与接口冒烟见 [§8](#8-第四轮类型检查清零与接口冒烟)；
第五轮的四个意图识别缺陷见 [§9](#9-第五轮四个意图识别缺陷)；
第二轮作业的三类进阶问题（0 元明细 / doc_id / 历史版本）见 [§10](#10-第二轮作业三类进阶问题0-元明细--doc_id--历史版本)。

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

## 7. 第三轮：静态检查收口与响应体上限的竞态

### 7.1 起因

功能和安全都修完之后，`ruff check .` 在合并后的代码上仍有 **75 条告警**：
UP031（百分号格式化）68 条、BLE001（裸 `except Exception`）3 条、
RUF012（可变类属性）2 条、SIM102（可合并的嵌套 `if`）1 条、
TRY004（类型校验抛错类型不当）1 条。

先跑 `ruff check . --fix`，再跑 `--fix --unsafe-fixes`，只能消掉 `Optional[T] → T | None`、
import 排序、`str.split()` 字面量这几类；剩下的四条规则在 ruff 0.17.2 下**不提供自动修复**
（UP031 已不再自动改写，BLE001/RUF012/SIM102/TRY004 属于需要人判断的规则），只能逐条手改。

### 7.2 处置一览

| 规则 | 条数 | 处置 | 为什么这么处理 |
|---|---|---|---|
| UP031 | 68 | 全部改成 f-string，`%.2f` / `%.1f%%` / `%-6s` 这类格式说明符原样保留 | 输出逐字节一致；`index.py` 的缓存键 `"F:%s:%d\n"` 也改 f-string，输出不变所以不会无谓失效缓存 |
| BLE001 | 3 | 保留裸 `except`，加 `# noqa: BLE001` 并写明理由 | 三处都在 `eval/run_eval.py`：读 HTTPError 错误体失败、网络异常种类不可枚举、一题炸了不能带走整场评测。改成窄异常会让评测更脆，属于判断后豁免，不是刷绿 |
| TRY004 | 1 | `ValueError` → `TypeError`，同时把 `except ValueError` 放宽成 `except (ValueError, TypeError)` | 参数不是 dict 属于类型问题；但不放宽 catch 的话，工具参数错误的降级逻辑会漏接 |
| RUF012 | 2 | `SKIP` / `BLOCK` 加 `ClassVar[set[str]]` 标注 | 类级常量，语义本来就是共享，不需要挪进 `__init__` |
| SIM102 | 1 | 两个嵌套 `if` 合并成 `and` | 纯结构整理，行为不变 |

### 7.3 问题 14：hostile 用例在 Windows 上偶发报“连接被中止”

| 项 | 内容 |
|---|---|
| 现象 | 改完 UP031 重跑 eval 测试后开始偶发失败，**不止一条**：`test_huge_response_body` 拿到 `请求失败：[WinError 10054] 远程主机强迫关闭了一个现有的连接。`（期望原因里出现 `MB`）；再跑几轮又变成 `test_invalid_utf8` 拿到 `请求失败：[WinError 10053] 你的主机中的软件中止了一个已建立的连接。`（期望出现 `UTF-8`）；同一份代码下一次跑又是 `106 passed`。偶发率约 1/4。 |
| 假设 | A：UP031 改写把判定逻辑改坏了；B：假服务端写响应与关闭连接之间有时序问题；C：2 MB 上限 / UTF-8 解码判定本身失效。 |
| 验证 | A 排除：UP031 只改消息文本，`f"... MB ..."` 与 `"%d MB" % ...` 输出一致，判定分支一个字没动。C 排除：单跑对应用例连跑 6 次全绿，说明判定本身有效。B 命中：`Handler` 是 `HTTP/1.0`，写完响应体后 handler 返回、`socketserver` 立即 `close()`；Windows 在发送缓冲区还有未确认数据时 close 会给对端回 RST，客户端那侧的下一次 `read` 直接抛 `ConnectionResetError` / `ConnectionAborted`，于是走了 `except Exception` 的通用兜底，报“请求失败”而不是“响应体过大”“不是合法 UTF-8”。用 `for` 循环重复跑 `TestAdversarialResponses` 复现：12 次里 3 次红，且红的用例不固定，确认是时序而非逻辑。 |
| 根因 | 两层：① 客户端 `_send` 只在 `_read_capped` 里按**实际读到的字节数**判超限，前提是“能读够 2 MB”，RST 会把这个前提打掉；② 测试假服务端**写完就 close**，没有做优雅关闭（半关闭 + 读干对端），在 Windows 上必然有概率触发 RST。 |
| 修复 | ① `eval/run_eval.py` 的 `_send`：进 `_read_capped` 之前先看 `Content-Length`，声明值 > `MAX_BODY_BYTES` 直接 `raise _TooBig()`，一个字节都不下载；chunked（无声明长度）仍走边读边计数。② `eval/tests/test_run_eval.py` 的 `Handler` 增加 `finish()`：先 `wfile.flush()`，再 `connection.shutdown(SHUT_WR)` 半关闭写端，然后把对端剩余数据 `recv` 到 EOF（0.5 秒超时兜底），最后才真正关闭。FIN 先于 close，客户端能干净读到完整响应体。 |
| 回归测试 | `TestAdversarialResponses` 连跑 **12 次全绿**（修复前 12 次里必红若干）；`test_huge_response_body` 单跑 6 次全绿，且从“读完 2 MB 才判超限”降到 0.3 秒；全量 `starter\tests + eval\tests` 连跑 **3 次均 145 passed**。 |

### 7.4 验证

```powershell
ruff check .
# All checks passed!

python -m pytest starter\tests eval\tests -q
# 145 passed（连跑 3 次一致）

python -m pytest eval\tests\test_run_eval.py -q -k "TestAdversarialResponses"
# 8 passed（连跑 12 次一致）
```

合计 145 passed，静态检查 75 → 0。

本轮改动目前还在工作区（31 个文件、`440+ / 508-`），尚未提交；提交后应在此补上 commit 号，
沿用前两轮“问题 → commit”的对应关系。

### 7.5 本轮取舍

- **没有为了让 ruff 闭嘴而改业务行为**：BLE001 的三处裸 `except` 是评测脚本的兜底，
  窄化之后网络异常会直接跳出、把整场评测带走，所以选择 `# noqa` 加理由，而不是改代码迎合规则。
- **UP031 全部手改而不是批量正则**：带多行、带多个占位符的
  `"（共 %d 天，只列前 %d 天）" % (len(days), len(shown))`、报告表头的
  `"| %s（%s） | %.2f | ..."` 这类，一旦用正则批量替换，很容易把格式说明符或括号搞错；
  逐条改完再跑 145 个测试兜住。
- **`index.py` 的缓存键虽然改了写法但指纹不变**：`"F:%s:%d\n"` 与 `f"F:{relative}:{len(payload)}\n"`
  输出逐字节相同，已提交的 `.cache/index.json` 不会因为这次重构被判失效。
- **还没加 `pyproject.toml` 的 `target-version`**：目前 ruff 按默认 py39 判断，而代码里已经在用
  `X | None`（3.10+ 语法）。补上 `target-version = "py312"` 能让规则判断更贴合实际运行版本，
  属于下一步的小改动，本轮没动。
- **假服务端也要守网络语义**：这次两个偶发失败都不是"产品算错了"，而是测试脚手架
  在 Windows 上写完就 close、回 RST，把被测代码逼进了通用兜底分支。修复选了
  "半关闭 + 读干对端"的优雅关闭，而不是把断言放宽成"只要失败就行"——
  放宽断言等于把回归测试变成永远绿的空壳。
- **`mypy` 仍未安装**：`python -m mypy --version` 报 `No module named mypy`，
  类型检查这一层还没有真正跑起来；要补的话先 `pip install mypy` 再接进本地检查流程。

## 8. 第四轮：类型检查清零与接口冒烟

### 8.1 起因

`ruff` 收口之后，验证这一层还空着两块：

- **`mypy` 从没跑过**（§7.5 最后一条）。装上之后在 `55331e4` 上跑：工作区
  （带增量缓存）显示 **106 条**，用 `git worktree` 拉一份干净的 HEAD、`--no-incremental`
  全量重跑是 **110 条 / 10 个文件 / 37 个源文件**。本文以可复现的 110 为准。
- **145 条 pytest 全在进程内**：`starter/tests` 走 TestClient，`eval/tests` 直接起假
  ASGI 服务。真正"起一个 uvicorn、过一遍中间件、看真实状态码"这一段，此前全靠人工 `curl`。

装 `mypy` 本身踩了一个坑：仓库没有 `pyproject.toml`、没有 `uv.lock`，`uv add mypy`
先报"找不到项目清单"；`uv` 的默认缓存目录在用户 AppData 下、当前会话写不进去
（os error 5）。最后用解释器级安装绕开：

```powershell
uv pip install --python "D:\pyhon\python.exe" mypy
# mypy 2.4.1 + mypy_extensions 1.2.0 + pathspec 1.1.1 + ast-serialize 0.13.1 + librt 0.17.0
```

### 8.2 110 条的分布与处置

| 文件 | 条数 | 主要错误码 | 处置 |
|---|---|---|---|
| `starter/kbqa/hybrid.py` | 59 | attr-defined、assignment、misc | 混入类的成员由子类提供，`mypy` 只认类体内声明。在类体加 `if TYPE_CHECKING:` 块，声明 `tools` / `retriever` / `facts` / `catalog` / `today` / `data_period` 与 `_call` / `_scope` / `_search` / `answerable_hits` 的签名；运行时一行代码都不生成 |
| `eval/run_eval.py` | 21 | arg-type、index、str-format | `Resp.data: object` → `Any`（JSON 解析结果本来就是任意类型）；`bad()` 的 `reason: str \| None` 并在函数体内 `or ""`；`as_number()` 后收窄；`cite_max` 里 `distinct` 先当数字集合又被复用成引用集合，改名 `cited` |
| `starter/kbqa/timeparse.py` | 10 | arg-type、assignment | 月份/日期列表由推导式改显式循环（`cn_number()` 返回 `int \| None`，需要在循环体里收窄）；618 分支的局部变量 `day` 与后面 `day: int` 同名冲突，改名 `point` |
| `starter/kbqa/answerer.py` | 6 | union-attr、attr-defined | `window` / `first` / `second` 前加 `assert ... is not None`；失败方式与原来直接解包 `None` 抛 `TypeError` 等价，不改变行为 |
| `eval/tests/test_run_eval.py` | 6 | attr-defined | `Handler.server: QuietServer` 显式声明；`QuietServer` 补 `stub` / `hostile` / `delay` 三个类属性；`self.health: dict[str, Any]` |
| `starter/kbqa/docfacts.py` | 3 | return-value、list-item | `rank()` 声明返回 `list[tuple[float, str]]`，实际返回 `Unit` 对象——**标注写错了**，改回 `Unit` |
| `starter/kbqa/chunker.py` | 2 | union-attr | `_HEADING.match()` 可能为 `None`，补显式 `if match is None: continue` |
| `starter/kbqa/cleaning.py` | 1 | operator | `if status != "ok" or cents is None:`（原先靠 `status == "ok"` 间接保证非空） |
| `starter/kbqa/index.py` | 1 | return-value | `documents_of` 用 `cast("list[Document]", ...)` |
| `starter/kbqa/live.py` | 1 | attr-defined | 不是独立问题，是 `docfacts.rank()` 标注写错的连带错误；改标注后自动消失 |

### 8.3 问题 15：110 条类型错误里混着一条真错标

| 项 | 内容 |
|---|---|
| 现象 | `mypy .` 报 110 条 / 10 个文件。最扎眼的是 `starter/kbqa/live.py:179: error: "str" has no attribute "text"`——可是 `answerer.py` 里 `for score, unit in ranked: unit.text` 在测试里跑得好好的。 |
| 假设 | A：标注过严，逐条 `# type: ignore` 最快；B：运行时真会炸，只是测试没覆盖到；C：httpx / fastapi 缺存根，报错是噪声。 |
| 验证 | C 排除：去掉 `--ignore-missing-imports` 后条数不变，第三方类型信息是齐的。B 部分命中：`docfacts.rank()` 声明 `list[tuple[float, str]]`，实际 `append` 的是 `(score, unit)` 里的 `Unit`，所以 `unit.text` 在类型上是对 `str` 取属性。这类属于"标注错、代码对"——不会在运行时炸，但会污染所有下游推断（`answerer.py` 那 6 条全是它带出来的）。A 排除：`# type: ignore` 能让 mypy 闭嘴，同时把"标注与实现不一致"永久埋掉，以后真出错也看不出来。 |
| 根因 | 三类：① 混入类（`HybridAnswers`）的成员由子类提供，mypy 只认类体内的声明；② `X \| None` 没有收窄，调用处直接解包；③ 少量标注写错（`rank()`）与命名冲突（`timeparse.day`、`run_eval.distinct`）。 |
| 修复 | 见 8.2。原则：**不写 `# type: ignore`**；标注错就改标注（`rank()` 改成 `Unit`），可能为空就补断言，宿主提供的成员就用 `TYPE_CHECKING` 块声明。断言只加在"上游业务保证成立"的位置（如 `planner` 产出的 `plan.window`），失败方式与原代码解包 `None` 一致，不是新加的限制。 |
| 回归测试 | 145 条 pytest 全绿（类型改动不改变任何分支）；`mypy .` 不带 `--ignore-missing-imports` 也是 `Success: no issues found in 37 source files`。 |

### 8.4 问题 16：冒烟脚本在 Windows PowerShell 5.1 上直接跑不起来

| 项 | 内容 |
|---|---|
| 现象 | 三项依次出现：① `.\smoke.ps1` 报"未对文件进行数字签名"（执行策略拦截）；② 加 `-ExecutionPolicy Bypass` 后报一堆 `Missing expression after ','`、`Unexpected token 'api/health"'` 的语法错；③ 再修后 18 过 4 败，败的全是"错误信息应提示 XXX"，可状态码断言（400/404/413）都是对的。 |
| 假设 | A：脚本语法在 5.1 上不兼容；B：响应体编码有问题；C：状态码对了但响应体读不到。 |
| 验证 | ① 是执行策略：`AllSigned` 下未签名的 `.ps1` 直接被拦，与脚本内容无关。② 语法错是假象：文件存成 UTF-8 **无 BOM**，5.1 按系统 ANSI（GBK）解码源文件，中文注释被解成乱码字节，其中某些字节被当成引号，括号配对就断了。③ 实测 `$_.Exception.Response.GetResponseStream()` 在 5.1 里读到的是空串，而 `$_.ErrorDetails.Message` 里是完整正文——`Invoke-WebRequest` 在抛异常之前已经把响应流读空了。 |
| 根因 | 三层版本差异：① 默认执行策略禁止运行未签名脚本；② 5.1 按 ANSI 解码无 BOM 的 `.ps1`；③ 5.1 的 `Invoke-WebRequest` 遇到 4xx/5xx 必抛异常且响应流不可复用，而 `-SkipHttpErrorCheck` 是 7.x 才有的参数。 |
| 修复 | ① 新增 `starter/smoke.cmd`，用 `powershell -NoProfile -ExecutionPolicy Bypass -File smoke.ps1 %*` 起临时进程——不改机器上的执行策略；② 脚本改存 **UTF-8 with BOM**；③ `Invoke-Api` 分两支：7.x 用 `-SkipHttpErrorCheck` 直接读 `StatusCode` / `Content`，5.1 在 `catch` 里优先读 `$_.ErrorDetails.Message`、读不到再回退到响应流。 |
| 回归测试 | 同一份脚本：Windows PowerShell **5.1.26100.4652 → 22 passed / 0 failed**，PowerShell **7.6.4 → 22 passed / 0 failed**；带 `KBQA_API_TOKEN` 启动服务并传 `-Token` 时 **25 passed / 0 failed**。 |

顺带记一条排障细节：`Assert-True` 的参数**故意不标 `[bool]`**。标了之后，一旦传入字符串字段
（如 `$body.results[0].doc_id`），PowerShell 会在参数绑定阶段直接抛"无法转换类型"，
12 条失败全是这条假错误，把真正的原因全盖住了——断言函数要接受"任意真值"，再在内部判断。

### 8.5 冒烟脚本覆盖了什么（22 + 3 条）

| 组 | 条数 | 验什么（以及为什么值得单独验） |
|---|---|---|
| 健康与数据质量 | 3 | `/api/health` 三个计数非空；`/api/data_quality` 的 `kept_rows` 必须等于 health 的 `valid_sales_rows`（两条路径算出同一个数）；响应头 `nosniff` + `no-store` |
| 指标接口 | 6 | 正常区间净额与非空单量；非法日期 400 且提示 `YYYY-MM-DD`；缺参 422；按天条数 = 天数；`1900-01-01..2100-12-31` → 400（§6 问题 9 的护栏在线生效）；`store_id=S02` 的净额必须**小于**全部门店（过滤真的生效，不是只回 200） |
| 检索 | 4 | `top_k=3` 恰好 3 条；`top_k=99999` 封顶到 186 且不报错；`top_k=0` → 422；相关问法首条分数 ≥ 无关问法（绝对值无意义，序关系必须有） |
| 问答与链路 | 6 | 四条出口各验一次：`data` / `doc` + 非空 `citations` / `refusal`（库里没有就不编）/ `clarify`（空问题也返回 200）；`/api/trace/{id}` 能取回且 `steps` 非空；不存在的 id → 404 |
| 边界与防护 | 3 | 200 KB 请求体 → 413（§6 问题 10 的中间件在线生效）；`/api/rag/query` 的 GET 与 POST 都 → 404（不乱给 500） |
| 鉴权（仅传 `-Token`） | 3 | 无 Token → 401 且带 `WWW-Authenticate: Bearer`；错 Token → 401；`/api/health` 不需要 Token（探针例外） |

边界要说清楚：**冒烟脚本验的是"契约形状"，不验"数字对不对"**。净额到底该是 157717 还是别的，
那是 `eval/run_eval.py` 的 22 道题在管；两者互补，谁也替代不了谁。

另外，鉴权那三条只在传 `-Token` 时跑，不传就打印"跳过鉴权用例"。
原因是 Token 是服务端的进程级环境变量，脚本无法凭空知道；如果服务端开了鉴权而客户端没传，
会看到 20 条 401——那不是接口坏了，是漏了参数。

### 8.6 验证

```powershell
ruff check .
# All checks passed!

mypy .
# Success: no issues found in 37 source files（不带 --ignore-missing-imports）

python -m pytest starter\tests eval\tests -q
# 145 passed

# 服务已起在 8000
.\smoke.cmd
# PASS 22  FAIL 0

# 带鉴权启动（服务端先 $env:KBQA_API_TOKEN = "..."）
.\smoke.cmd -Token "..."
# PASS 25  FAIL 0
```

三条静态/测试闸门与接口冒烟第一次同时为绿：`ruff` 0、`mypy` 0、`pytest` 145、冒烟 22/22。

### 8.7 本轮取舍

- **不用 `# type: ignore` 换绿**：这类豁免一旦写下去，就再也分不清"这条是判断后豁免"还是
  "这条只是懒得改"。110 条全部落到"改标注 / 补断言 / 声明宿主成员"三种可解释的动作上，
  以后新增错误才有信号。
- **没开 `mypy --strict`**：strict 会要求所有函数签名完整、拒绝 `Any` 传递，而本项目
  `tools.py` 的返回值天然是 `dict[str, Any]`（JSON 形状），强行 strict 会产出大量无意义标注，
  收益低于噪声。当前是"默认档 + 全仓零错误"，先保证可维护。
- **断言只加在"上游保证"的位置**：`assert plan.window is not None` 的前提是
  `planner` 对数据题一定会给区间；这不是防御性检查，是把"隐式契约"写进代码。真出问题时
  它抛 `AssertionError`，和原来解包 `None` 抛 `TypeError` 一样会失败，只是失败点更靠前、信息更清楚。
- **仍没加 `pyproject.toml`**：`ruff` 现在按默认 py39 判断，而代码在用 3.10+ 的 `X | None`；
  补 `[tool.ruff] target-version = "py312"` 与 `[tool.mypy]` 会让判断更准，也让 `uv add` 可用。
  但这会改变 `ruff` 的规则集，需要重跑一遍全量检查，本轮没动，属于下一步。
- **冒烟用 PowerShell 而不是 pytest**：`pytest` 里已经有 TestClient 覆盖逻辑，冒烟的价值在于
  "真起 uvicorn、真过中间件、真看状态码"，还能作为交付物让评审手动跑一遍。
  代价是它依赖 PowerShell 的版本行为（见问题 16），所以必须两种终端都验过才敢写进文档。
- **`.gitignore` 补三条**：`.mypy_cache/`（原来靠 mypy 自己写的 `.mypy_cache/.gitignore` 生效，
  换工具版本就失效）、`*.db-wal` / `*.db-shm`（`data/pos.db` 已跟踪，一旦以读写方式打开
  SQLite 就会在目录里生成边车文件，容易被误提交）。
- **清理了 7 个与本项目无关的文件**：`body.json`（curl 演示用的请求体）与
  `data/spec2quote*.db` / `starter/data/`（另一个项目 Spec2Quote 的库，表是
  `quote_records` / `tier_discounts`，本项目代码里没有任何引用）。上传前清掉，
  避免仓库里出现与作业无关的产物。
- **`smoke.ps1` 与 `smoke.cmd` 一起提交**：`smoke.cmd` 不是重复劳动，它是绕过执行策略的
  唯一干净办法——总不能要求评审先去 `Set-ExecutionPolicy`。

本轮改动与 §7 的改动在同一个工作区里，仍未提交；提交后应在此补 commit 号。


## 9. 第五轮：四个意图识别缺陷

### 9.1 起因

用 `data/stores.csv`、`products.csv`、`sales.csv` 设计 15 个自然问句，先用独立 SQL 算出基准答案，
再逐条打 `/api/chat`。结果 **11 对 / 4 错**：错的四题数字一个都没算错，都是**同一个问句被解析成了另一种问题**
——属于意图识别（`planner` / `entities`）的缺口，不是 SQL 或渲染的缺口。

| # | 问题 | 期望 | 修复前实际 |
|---|---|---|---|
| 1 | 8 月全部门店的净营业额是多少 | 156241.00（一个合计） | 五家门店排名，没有合计 |
| 5 | 8 月销量最高的商品 | 冷萃乌龙茶 692 件 | 牛肉 poke 17820 元（按净额排） |
| 9 | 退款金额最高的商品 | 牛肉 poke 444.00 元 | 净额排名，一个字没提退款 |
| 10 | 轻食类门店总共多少营业额 | 164384.00（业态合计） | 五家门店排名，S02 恰好等于 164384 |
| 15 | 今天天气怎么样 | 拒答 | `clarify`："这句像是追问" |

### 9.2 问题 17：`全部门店` 被当成了分店明细

- **现象**：问“全部门店的净营业额”返回五家门店排名，合计值没出现。
- **根因**：`planner.py:265` 的分支是 `if E.has_any(text, E.STORE_WORDS) and not plan.store_id: → by_store`，
  而 `STORE_WORDS` 里就有“门店”。“全部门店”命中“门店”、`store_id` 为空，于是走进分店明细。
  “全部”是**限定语**（要合计），和“各门店”（要明细）方向正好相反，但两者都只是“门店”这个名词。
- **修法**：`entities.py` 新增 `AGGREGATE_WORDS = ("全部","所有","整体","合计","总共","一共","总计","加总","全店")`
  与 `_DETAIL_WORDS = ("各店","各门店","每家店","每个店","分别","各自","单店")`，**明细词优先**
  （“各门店合计多少”仍给明细）。`planner.py` 的分店分支加 `and not asks_total`，
  合计问句落到末尾的 `summary`，走 `query_metrics(全店)`。

### 9.3 问题 18 / 19：排行维度被写死成净营业额

- **现象**：“销量最高的商品”按金额排；“退款金额最高的商品”连退款两个字都没出现。
- **根因**：`entities.py:21` 的 `RANK_WORDS` 把所有“最高/最多”都变成 `asks_rank=True`，
  而 `planner.py` 一进 `top_products`，`tools.top_products` 的 SQL 就是固定的 `ORDER BY 4`（净营业额列）。
  `SALES_RANK_WORDS`（含“销量最高”）**只**用来做 `may_query` 的门禁，从没参与决定排序维度；
  “退款额排行”这个维度则根本不存在。
- **修法**：`entities.rank_dimension(text)` 把问句映射成三档
  （`refund_amount` → `qty` → `net_revenue`，退款词最先判，避免“退款金额最高”被“最高”盖过去）；
  `Plan` 增加 `rank_by`；`tools.top_products(..., sort=)` 用 `TOP_ORDER` 白名单把档位映射成固定的列号，
  SQL 里同时补了退款额、退款件数两列，**不接受外部拼接的 ORDER BY**。

### 9.4 问题 20：业态维表没接进问答链路

- **现象**：“轻食类门店总共多少营业额”返回五家门店排名，S02=164384 看着像对的，
  其实只是碰巧——S02 是唯一一家轻食店。
- **根因**：`CATEGORY_WORDS` 只有“品类/类别/分类/什么类型的店/哪类”，不含“轻食、拉面、点心、日料、三明治”；
  `stores.category` 只在 `/api/metrics` 侧被用到，问答链路里没有任何入口。于是“轻食门店”命中“门店”→ `by_store`。
- **修法**：`Catalog.category_in(text)` 直接拿**维表里的值**去匹配（数据库里有什么业态就认什么，
  不另维护一张词表），`planner` 命中就置 `plan.category` 并走 `category`，`answerer` 在该分支下
  调用已有的 `by_store_category`，再用 `render.describe_category_one` 只输出那一个业态的合计与占比。

### 9.5 问题 21：越界问题被“反问”吃掉

- **现象**：“今天天气怎么样”返回 `clarify`，等于把拒答换成了装糊涂。
- **根因**：`planner.plan` 开头有一条追问兜底：`looks_like_follow_up(question)` 且长度 ≤ 12 就判 `clarify`。
  `FOLLOW_UP` 的第二条正则是 `(呢|如何|怎么样)[？?]?$` —— “怎么样”结尾就中招，
  它比后面的 `out_of_scope` 先执行。
- **修法**：该兜底加一个前置条件 `and not E.has_any(E.head_clause(question), E.CANNOT_KNOW)`：
  主语落在天气/预测/外部价格这类“系统无从知道”的词上时，先交给越界判断。

### 9.6 为什么不加一个大模型 API 来解决

项目**本来就有** live 模式：`kbqa/live.py` 让模型调 `TOOLS` 取数，配 `LLM_BASE_URL` / `LLM_API_KEY` /
`LLM_MODEL` 三个环境变量即启用，没配就按契约 §7.2 降级成 mock（规则拼接）。所以“加个 API”不是加代码，
是加三个变量。但这一轮**没有**把它当作修复手段，原因：

- **这四题不是理解力不够，是规则表漏了词**。“全部门店”的语义在中文里是确定的，恒定的规则能 100% 判对；
  交给模型反而变成概率。
- **评测是离线的、要求可复现**。`eval/run_eval.py` 每次连跑要拿到同一个分数；接上模型后每题多 3–15 秒、
  还要处理 429/超时/输出漂移，22/22 会变成“通常 22/22”。
- **评审机器不一定有 Key**。规则模式必须自己能站住，模型只能当增强，不能当拐棍。

真正上了 live 模式时，这四条规则仍然有用：`live` 的 `SYSTEM_PROMPT` 只约束“数字必须走工具”，
不约束“全部门店”该不该拆开；`plan.kind` 依旧是 `refusal` / `out_of_period` 这些硬边界的第一道闸。

### 9.7 验证

```powershell
& "D:\pyhon\Scripts\ruff.exe" check .              # All checks passed!
& "D:\pyhon\python.exe" -m mypy .                  # Success: no issues found in 37 source files
& "D:\pyhon\python.exe" -m pytest starter\tests eval\tests -q
                                                    # 150 passed（145 + 新增 5 条回归）
python eval\run_eval.py --questions eval\public_questions.jsonl --out tmp_eval_after
                                                    # 22.00 / 22.00（100.0%）
smoke.cmd -Base http://127.0.0.1:8000               # PASS 22  FAIL 0
```

15 题复跑：**15 对 0 错**。其中 #1 拿到 `156241.00` 一个数、#5 换成“销量 692 件”、
#9 给出“退款 444.00 元（退款 10 件）”、#10 变成“轻食门店（S02）164384.00 元，占 25.75%”、
#15 变成 `refusal`。

新增回归测试 5 条（`starter/tests/test_regressions.py` 第 8 节）：合计 vs 明细、
排行维度三档、业态只给那一类、越界优先于反问、`top_products` 按销量/退款排序的 SQL 结果。
把工作区回退到 `bea7ea2` 再跑这 5 条会红，这是它们存在的意义。

### 9.8 本轮取舍

- **合计词只在“没有门店、没有商品”时生效**：`S02 全部门店多少` 这种自相矛盾的说法里，门店优先，
  因为没有“全部门店”的分店明细可给。宁可给一家店的数，也不给五家店的合计去糊弄。
- **业态词从维表读，不写死**：写死 `("轻食","拉面",...)` 在换一批门店数据后就会失效；
  `category_in` 遍历 `catalog.stores` 的 `category`，数据变了词表跟着变。
- **退款维度单独一档，没有做“任意指标排行”**：三档覆盖了真实问法（金额、件数、退款），
  参数化到任意指标就要开放 `metric` 给 SQL，收益小、注入面大。
- **`#9` 的窗口默认全区间**：问句没给时间就按 5–8 月全区间答，和 `summary` 的默认一致；
  想限定区间得写“8 月退款金额最高的商品”。
- **没动 `clarify` 的阈值**：长度 ≤ 12 的兜底仍然存在，只是给“系统无从知道”的主语让了路。
  放宽它会引入新的误判（“7 月呢”这类真追问会被当成完整问题）。
- **补了一个只有三行的 `ruff.toml`**：`ruff check .` 在仓库根与 `starter` 下会给出不同结果——
  isort 的 first-party 是按**当前工作目录**推断的，在根目录 `kbqa` 算第三方（与 fastapi 同段），
  在 `starter` 下算第一方（要求中间空一行），同一份代码换目录就报 I001。
  写死 `src = ["starter"]` 之后两个目录都是 `All checks passed!`。这不是给代码打补丁，
  是补上本来缺的工具配置。

### 9.9 一条实测记录：换个目录，四条命令全红

这不是假设，是一次真实复现。在 `starter` 目录下把四条命令敲了一遍，四条全报错，
其中三条是路径问题、一条是**同一份代码因为工作目录不同而被判违规**。

| # | 输入 | 输出 | 根因 |
|---|---|---|---|
| 1 | `ruff check .` | `I001 Import block is un-sorted`，指向 `tests\conftest.py:35` | isort 的 first-party 按**当前工作目录**推断：在 `starter` 下 `kbqa` 成了自家包，要求与 `fastapi` 之间空一行；在仓库根下它算第三方包，同段不空行。同一份代码、同一个 ruff，换个目录结论相反 |
| 2 | `pytest starter\tests eval\tests` | `file or directory not found: starter\tests` | 已经站在 `starter` 里了，再写 `starter\tests` 就变成 `starter\starter\tests` |
| 3 | `run_eval.py` / `uv run python run_eval.py` | `CommandNotFoundException` / `can't open file ...\starter\run_eval.py` | 脚本在 `eval\` 下，不在 `starter`；`uv run` 只换解释器，不会修路径 |
| 4 | `smoke.cmd` | `CommandNotFoundException`，附带 `Suggestion: 改为键入 .\smoke.cmd` | PowerShell 不执行当前目录下的程序，必须显式写 `.\` |

处置：

- **问题 1 补配置，不补空行**。新增 `ruff.toml`，内容只有一行 `src = ["starter"]`，把“谁是自己人”
  写死；`conftest.py` 里 fastapi 与 kbqa 之间补一个空行。之后两个目录都是 `All checks passed!`。
  只补空行的话，从根目录跑会反转成同样的 I001——那是拿代码迁就工具的工作目录。
- **问题 2–4 不改代码**，改的是“每条命令该在哪个目录跑”。把正确的四组命令写进本文档，
  以后照抄即可：

```powershell
# 静态检查：两个目录都行，结果一致
cd D:\AIproject\moneki-intern-takehome
& "D:\pyhon\Scripts\ruff.exe" check .
& "D:\pyhon\python.exe" -m mypy .

# 全量测试（150 条，约 65 秒）
& "D:\pyhon\python.exe" -m pytest starter\tests eval\tests -q

# 评测：先起服务，再打分
cd starter
.\.venv\Scripts\python.exe -m uvicorn kbqa.server:app --host 127.0.0.1 --port 8000
cd ..
& "D:\pyhon\python.exe" eval\run_eval.py --questions eval\public_questions.jsonl --out tmp_eval

# 冒烟（服务已起）
cd starter
.\smoke.cmd -Base http://127.0.0.1:8000
```

一条容易混的事实：`mypy .` 在 `starter` 下报 **34** 个文件、在仓库根下报 **37** 个，
差的三个是 `eval/` 下的文件。两次都是 `Success`，文档里以 37 为准。

验证（本次实测）：

```
ruff check .（根目录）        All checks passed!
ruff check .（starter 下）    All checks passed!
mypy .                        37 source files, no issues
pytest（根目录）              150 passed in 65.78s
pytest（starter 下 tests ..\eval\tests）  150 passed in 68.13s
```

## 10. 第二轮作业：三类进阶问题（0 元明细 / doc_id / 历史版本）

第二轮反馈：基础 34/34，进阶 0/8。下面三类问题是自己按反馈构造数据与知识库复现的，
没有依赖评测方的数据包。复现用例在 `starter/tests/test_round2.py`（commit `668ac9f`），
在修复前的代码上 **6 failed**；三类问题按顺序修完后 50 条测试全绿。

### 10.1 先构造复现（修复前的实测输出）

- **0 元明细**：自造 `pos.db`，同一店同一商品写三行 `0.00` / `¥0.00` / `0`，
  再加一笔正常销售 `10.00` 和一笔退款 `-5.00`。
- **doc_id**：自造 `KB-074_营业时间调整通知.md`，YAML 头写 `doc_id: KB-047`。
- **历史版本**：自造 `KB-500`（2025-10-01 生效，已废止→KB-501）与 `KB-501`
  （2026-06-15 生效）；另造三版星式链和“只改 status、正文写现行版本”两种变体。

修复前在 `668ac9f` 的工作树上跑出来的关键数字：

```
[zero] kept_rows = 5  sales = 4  refund = 1
[zero] valid_sales_rows = 5
[zero] summary = {net_revenue: 5.0, refund_amount: 5.0, orders: 4, aov: 1.25, qty: 4}
[zero] daily   = 2026-06-20: orders=3, aov=0.0
[docid] doc_ids = ['KB-047']，index keys = ['KB-047']，retrieve = ['KB-047']
[history] 2026年5月... -> ['KB-501']   （当时有效的 KB-500 被过滤掉了）
[history] 2026年7月... -> ['KB-501']
```

### 10.2 问题 22：金额为 0 的明细被当成销售行

| 项 | 内容 |
|---|---|
| 现象 | 进阶评测反馈：0 元明细被算进 `valid_sales_rows`、汇总的订单数和销量、按天指标（只有 0 元行的日期被算成有订单，客单价返回 `0` 而不是 `null`）。自造数据复现：清洗后保留 5 行（期望 2 行），汇总 `orders=4 / aov=1.25`（期望 `1 / 5.0`），`2026-06-20` 的 `orders=3 / aov=0.0`（期望 `0 / null`）。 |
| 假设 | A：`parse_amount("0.00")` 会像空金额一样被当成 `empty` 剔除；B：解析成功但被当成正数销售行；C：SQL 聚合时把 0 元行算进了订单数。 |
| 验证 | A 排除：`parse_amount("0.00") == (0, "ok")`、`parse_amount("¥0.00") == (0, "ok")`、`parse_amount("0") == (0, "ok")`，三种写法都能解析。B 命中：`is_refund = 1 if cents < 0 else 0`，`0 < 0` 为假，于是 `is_refund=0`，被当成销售行写进 `sales_clean`。C 是 B 的后果，不是独立原因。 |
| 根因 | `starter/kbqa/cleaning.py` 的 `clean_rows`：只按 `status != "ok"` 剔除，没按 KB-001 §4 的“销售行 amount > 0、退款行 amount < 0”检查 0；`tools.py` 的聚合又默认表里只有这两类行。 |
| 修复 | `f18483a`：清洗时 `cents == 0` 直接剔除，记入新增的 `7_zero_amount`；`kept_rows = kept_sales_rows + kept_refund_rows` 继续严格成立。同时在 `_where`、`valid_sales_rows`、`data_period`、`first_sale_date`、`unit_price_check` 加 `amount_cents != 0` 防御——`Service.rebuild(only_if_missing=True)` 会复用已存在的 `var/clean.db`，只改清洗代码挡不住旧库里的 0 元行。 |
| 回归测试 | `test_zero_amount_rows_are_neither_sales_nor_refunds`：修复前在 `kept_rows` 断言处失败（5 != 2）；修复后 `kept_rows=2`、`7_zero_amount=3`、`valid_sales_rows=2`、`orders=1`、`qty=0`、`aov=5.0`、`06-20` 的 `orders=0/aov=null`。`test_metrics_ignore_zero_rows_even_in_a_stale_clean_db`：手工往 clean.db 插一条 0 元行，指标仍然只算 1 单。 |

端到端复测：用这份数据起了第二个服务（`DATA_DIR` 指向临时目录），
`/api/health` 返回 `valid_sales_rows: 2`，`/api/metrics/summary` 返回
`orders: 1, qty: 0, aov: 5.0`，`/api/metrics/daily` 的 `06-20` 是 `orders: 0, aov: null`。

### 10.3 问题 23：`doc_id` 取了 YAML 头而不是文件名

| 项 | 内容 |
|---|---|
| 现象 | 反馈里 KB-074 的检索结果返回 `doc_id: KB-047`。自造 `KB-074_营业时间调整通知.md`、文件头写 `doc_id: KB-047`，修复前 `load_knowledge_base`、索引 key、`/api/retrieve` 三处都是 `KB-047`。 |
| 假设 | A：文件名解析失败，只能退回 YAML；B：代码优先用了 YAML 的 `doc_id`；C：评测读的是缓存里的旧编号。 |
| 验证 | A 排除：`_DOC_ID.match("KB-074_...")` 能拿到 `KB-074`。B 命中：`doc_id = str(meta.get("doc_id") or (match.group(1) if match else "")).strip()`，YAML 优先。C 排除：重建索引后仍然是 `KB-047`，不是缓存问题。 |
| 根因 | `starter/kbqa/loader.py` 的 `load_document`：注释写的是“文件名开头的编号”，代码却让 YAML 头覆盖文件名。 |
| 修复 | `2bd1ccc`：文件名有 `KB-\d+` 时一律用文件名；YAML 头不一致时往 `kb_warnings` 里记一条告警（不阻塞加载），文件名没有编号时才退回 YAML。 |
| 回归测试 | `test_doc_id_comes_from_filename_not_front_matter`：期望文档、索引 key、检索结果都是 `KB-074`，且 warnings 里同时出现 `KB-047` 与 `KB-074`。 |

端到端复测：用这份知识库起第三个服务（`KB_DIR` 指向临时目录），
`/api/retrieve` 的第一条是 `KB-074`，`/api/health` 的 `kb_docs` 从 35 变成 36，
`kb_warnings` 里出现“文件头写的是 doc_id: KB-047……按契约以文件名为准”。

### 10.4 问题 24：问某段时间的规定，没返回当时有效的版本

| 项 | 内容 |
|---|---|
| 现象 | 反馈里的三个例子都复现：问 2026 年 5 月退款期限，前 5 条没有 KB-012；问 2026 年 6 月充值赠送，前 5 条没有 KB-010；把 KB-013 改成已废止并加新版后，问 2026 年 7 月退款期限，前 5 条没有 KB-013。自造两版知识库时，5 月查询只返回了 v2 `KB-501`，v1 `KB-500` 被完全过滤。 |
| 假设 | A：检索分数不够，v1 排在 5 名之外；B：`/api/retrieve` 没把问句里的时间传给检索器；C：版本过滤只认“直接下一版”，星式/只改状态的写法会算错失效日期。 |
| 验证 | A 排除：自造知识库只有两篇文档，`KB-500` 不是“排在后面”，而是根本不在候选集里（`filtered` 里能看到“已被 KB-501 取代”）。B 命中：`Service.retrieve` 只调 `self.retriever.search(query, top_k=wanted)`，`as_of` 默认取“今天”2026-09-01，5 月问句也按 9 月过滤。C 命中：`Retriever.__init__` 只取 `docs_meta[superseded_by]["effective_from"]`，造“两版都指向最新版”的三版知识库时，v1 的失效日会被算成最新版的生效日，7 月仍能把 v1/v2 同时放进来。 |
| 根因 | 三处叠加：① `service.py` 的 `/api/retrieve` 入口没有解析时间；② `retriever.py` 的版本链只处理直接后继；③ 已废止文档如果 YAML 里没写 `superseded_by`，只在正文写“现行版本见 KB-xxx”，原实现完全不认。 |
| 修复 | `6d2129d`：① `Service.retrieve` 用 `parse_time` 解析问句，有明确日期/月份时把 `as_of`（区间最后一天，不超过今天）传进检索，并置 `historical=False`——日期已经说清是哪一版，不能让“以前/旧版”这类词把全部版本放回来；② `Retriever` 把互相指向的文档连成连通分量（版本族），在族内取“比本版更晚的最早生效日”作为失效时间，链式（v1→v2→v3）和星式（v1→v3、v2→v3）都成立；③ 已废止文档没有 `superseded_by` 时，从正文的“现行版本见/为 KB-xxx”“已被 KB-xxx 取代”兜底（KB README §2.4 要求旧版写明现行版本）。 |
| 回归测试 | `test_retrieve_versions_by_effective_date`（5 月→KB-500、7 月→KB-501、无时间→现行版、“以前 + 明确日期”以日期为准）；`test_three_versions_all_point_to_latest`（5/7/9 月分别命中 v1/v2/v3，且另两版不在结果里）；`test_status_only_deprecation_uses_body_reference`（只改 status、正文写现行版本时，7 月仍用旧版、现在用新版）。 |

真实知识库复测（默认 35 篇文档）：

```
2026年5月的时候外卖订单的退款期限是多久 -> ['KB-012', 'KB-001', 'KB-061', 'KB-014', 'KB-010']
2026年6月的时候充500送多少             -> ['KB-050', 'KB-010', 'KB-051', 'KB-052', 'KB-003']
2026年7月的时候外卖订单的退款期限是多久 -> ['KB-013', 'KB-001', 'KB-050', 'KB-053', 'KB-061']
```

另外把真实知识库复制到临时目录，模拟“退款政策再出一版、KB-013 改为已废止”
（KB-012、KB-013 都指向新加的最新版，故意用星式写法）：5 月→`KB-012`，
7 月→`KB-013`，9 月→新版；说明版本族不是只对链式写法有效。

### 10.5 验证与仓库状态

```powershell
cd starter
.venv\Scripts\python.exe -m kbqa.rebuild     # 35 篇 / 186 片段；public 数据 7_zero_amount=0
.venv\Scripts\python.exe -m pytest tests -q  # 50 passed
cd ..
python eval/run_eval.py --base-url http://127.0.0.1:8000 \
  --questions eval/public_questions.jsonl --out docs/final_round2
                                             # 22.00 / 22.00（100%）
```

- `data/`、`knowledge_base/` 相对初始提交没有任何改动（`git diff --name-status 3af4d5c..HEAD -- data knowledge_base` 为空）。
- 提交历史里发现前一次全仓库 lint 提交顺手改了 `eval/`（评测脚本和它自己的测试），
  已整体还原到初始提交（`092a90f`），最终 `git diff 3af4d5c..HEAD -- eval` 为空。
- 新增的构建产物只有 `docs/final_round2/`（换回原始评测脚本后重跑的 22/22 报告）。
- 还原后 `eval/tests` 在本机 Windows 上有一条既有失败：`test_huge_response_body` 期望客户端
  因为“超过 2 MB”中止，实测收到的是 `WinError 10054` 连接重置（服务端发大包、客户端先关连接）。
  这条测的是评测脚本自己的客户端，不是本服务；本服务的响应体远小于 2 MB，公开 22 题不受影响。
  按作业要求不改 `eval/`，只记录现象。

### 10.6 取舍

- **0 元行单独记 `7_zero_amount`，不塞进 `2_empty_amount`**：两者语义不同（一个是“没有金额”，
  一个是“金额就是 0”），报告里分开才能解释清楚为什么这行既不算销售也不算退款。
  该检查放在“金额解析成功之后、数量/外键检查之前”，避免 0 元行参与后面的去重计数。
- **查询侧也加 `amount_cents != 0`**：清洗只为新库负责，`var/clean.db` 可能是旧的；
  防御放在 SQL 层，成本是一次常量比较，收益是换数据/不重建也不会算错。
- **版本族用连通分量，不用固定链**：知识库目录说明只要求“旧版写明现行版本”，
  没说只能写成直接下一版；连通分量同时覆盖链式、星式、混写。
- **正文兜底只对“已废止/作废”的文档生效**：正常文档里出现“见 KB-xxx”只是引用，
  不能当成取代关系，否则会把无关文档连进版本族、误伤检索。
- **有明确日期时 `historical=False`**：`historical=True` 的语义是“不知道具体哪一版，把旧版都放回来”，
  和“2026 年 5 月”这种明确时间点冲突；日期优先，词再像“以前”也不能盖过它。
- **`as_of` 只取“区间最后一天”**：问“5 月”就在 5 月 31 日这个时点判断哪一版有效；
  问“5 月到 7 月”则按 7 月 31 日判断，属于跨版本区间的合理默认，不额外拆成两段。

### 10.7 本轮 AI 用法与误判

1. **以为 `parse_amount("0.00")` 会被当成空金额**：读代码后排除——空字符串才返回 `empty`，
   `"0.00"` 返回 `(0, "ok")`；真正的问题是后面的 `cents < 0` 判断。这个假设如果没验证，
   很容易只改 `parse_amount` 而漏掉 `is_refund` 这条线。
2. **一开始只想改清洗**：后来意识到 `Service.rebuild(only_if_missing=True)` 会复用旧
   `var/clean.db`，于是补了查询侧过滤和“手工插 0 元行进旧库”的回归测试；这是从部署路径
   反推出来的，不是测试先报错。
3. **版本族最初想按“排序后的下一个元素”取失效日**：推演时发现没有 `effective_from` 的文档
   会让顺序错位（把无日期文档排到最后，前一版就拿不到失效日），改成“族内比本版更晚的最早生效日”。
4. **星式版本链不是从公开题里看出来的**：公开知识库只有 KB-012→KB-013 这种直接链，
   所以我一开始的直接后继实现能过第一轮；第二轮按反馈自己造了“两版都指向最新版”的三版库，
   才把直接后继的缺陷逼出来。
5. **发现 `eval/` 被改过**：不是本轮功能判断，但属于交付风险——对比 `3af4d5c..HEAD` 的
   `git diff --name-status` 时看到 `M eval/run_eval.py`，确认只是格式/类型改动后整体还原，
   避免评测脚本与官方版本不一致。



## 11. 验收例题集：24 条题背后抓到的一个真缺陷

### 11.1 起因与做法

要回答“这套系统到底对不对”，光有 22 道公开题不够（它们只覆盖评测方选中的口径）。
做法是先算期望、再问服务：

1. 写独立核算脚本：把 `data/pos.db` 拷到临时目录 → 走一遍 `kbqa.cleaning.build_clean_db`
   → 用**纯 SQL** 聚合（不 import `kbqa.metrics`，避免用被测代码给自己打分）。
2. 用 22 个候选题打 `/api/chat`，逐条比对。
3. 对不上就分两种情况：期望算错，还是服务答错——本轮两种都出现过。

### 11.2 现象

`8月S02的净营业额和订单数是多少` 答成**全部门店** 4527 单 / 156241 元；
`5月到8月S01的净营业额和退款金额` 同样退化成全店数字。

### 11.3 根因

`entities.py` 里写的是 `\bs\d{1,2}\b`。

`\b` 的成立条件是“一边是 `\w`、另一边不是”。Python 3 的 `\w` 包含中日韩汉字，
所以 `8月s02的` 里 `s` 前面是 `月`、`2` 后面是 `的`，**两边都属于 `\w`，没有边界**，
`re.search` 直接返回 `None`——门店没被识别出来，查询自然落到“全部”。

实测：`find_store("8月s02的净营业额")` → `None`；`find_store("s02 店")` → `S02`。

这是“带空格的问法能过、中文紧贴就漏”的一类问题：写测试时句子都是 `S02 门店8月…`，
空格刚好造出了 `\b`，缺陷被测试写法掩盖了。

### 11.4 修法

不用 `\b`，改成对前后字符做**否定断言**：

```python
_STORE_CODE = re.compile(r"(?<![0-9a-z])s(\d{1,2})(?![0-9])")
_PRODUCT_CODE = re.compile(r"(?<![0-9a-z])p(\d{1,2})(?![0-9])")
```

- `(?<![0-9a-z])`：前面不能是数字或字母（汉字、标点、句首都通过）
- `(?![0-9])`：后面不能紧跟数字（`s0` 后面还有数字说明不是 1–2 位编号）
- 对 `s`/`p` 本身不做大小写以外的限制，配 `lowered` 使用

商品同理。保留 `pos02 的报表` 不被识别（`p` 前面是 `o`，属于字母，被前置断言挡住），
这条也写进了回归测试，避免“放宽识别”顺手把词内碎片认成编号。

### 11.5 回归测试

`starter/tests/test_regressions.py::test_store_and_product_code_survives_cjk_adjacency`

- `8月S02的净营业额和订单数是多少` → `S02`
- `5月到8月S01的净营业额和退款金额` → `S01`
- `8月P01卖了多少件` → `P01`
- `pos02 的报表` → `None`

### 11.6 修完的实测

| 问题 | 修前 | 修后 |
|---|---|---|
| 8月S02的净营业额和订单数 | 156241.00 / 4527（全店） | 36817.00 / 853 单 / 客单价 43.16 |
| 5月到8月S01的净营业额和退款金额 | 全店口径 | 126535.00 / 612.00 / 3593 单 |
| 8月P01卖了多少件 | — | 400 件 |
| S99 门店8月的营业额 | — | `refusal`，仍不编数 |

- `ruff check .`：`entities.py` 无告警
- `pytest starter\tests` → **51 passed**（原 50 + 本轮 1 条）
- 官方公开题复跑 → **22.00 / 22.00**
- 验收例题集 → **24 PASS / 0 FAIL**

### 11.7 取舍

- 没有改成“先剥掉中文再匹配”：那样要多维护一套分词逻辑，而否定断言已经够用且可读。
- 没有把编号识别放宽到 `s\d+`：真实门店只有 S01–S05、商品 P01–P21，两位数上限能挡住
  `s1234` 这类噪声；将来扩店再调常量即可。
- 验收题里的 API 两条（`data_quality`、`metrics/summary`）保留原值，因为“接口与问答两条链路
  必须给同一个数”本身就是验收项，去掉就少了一层交叉验证。

### 11.8 本轮 AI 误判

1. **以为 `\b` 只认 ASCII**：第一次排查时猜是“中文没被 tokenize”，实际 Python 3 的 `\w`
   默认 Unicode，`\b` 不是不认中文，而是**太认**——汉字也算 `\w`。
2. **运行器自身的判定逻辑把人骗了一次**：第一版运行器用“输出是否以错误前缀开头”判 PASS，
   正确答案 `…未做任何改动。` 恰好以 `请求` 开头，被当成失败（首跑 23 PASS / 1 FAIL）。
   改成显式返回 `(ok, detail)` 才对。教训：**判定器也是被测代码**，不能靠字符串前缀猜。
3. **以为 `.venv` 的 sqlite 和全局是同一个东西**：核算脚本在 `.venv` 下 `CREATE TABLE` 不报错却
   建不出表，换成全局解释器正常。已单列在 §9.9 之后的待办里。

## 12. 第二套数据集：隔离、验收与换数据换出来的两个缺陷

### 12.1 为什么要第二套

第一套（5 店 / 35 篇文档 / 186 片段）上 24 题全绿，只能说明系统在这套输入上自洽。
凡是"拿数据量凑出来的阈值"和"默认数据长什么样"的假设，都藏在绿色里。
第二套把数据、知识库、清洗表、索引缓存**全部换掉**，接口和代码不动，看还剩下多少成立。

隔离用三组环境变量（`DATA_DIR` / `KB_DIR` / `VAR_DIR`，加 `INDEX_PATH` 与 `TODAY`），
服务启动时读一次；`data_alt/pos.db`、`var_alt/clean.db`、`knowledge_base_alt/` 各自独立，
重建一套不会碰到另一套。`INDEX_PATH` 是新加的口子：缓存本身按内容哈希校验，
但两套知识库共用一份文件时，两个进程会互相覆盖重建。

### 12.2 数据怎么来的

`tools/make_alt_dataset.py`：固定种子生成 3439 条干净明细 + 12 条构造脏行，
期望值在**生成时**就算好（干净行是先造的，脏行是后拼的，谁留下是确定的），
`--check` 再用真实清洗代码 + 纯 SQL 对账，避免"期望值抄服务输出"。
真实数据里 `7_zero_amount = 0`，第二套故意放三条 0 元行（`0.00` / `¥0.00` / `0`），
这一条口径从此有了行为级证据，而不只是字段存在。

### 12.3 缺陷一：拒答门槛写成了绝对分数

**现象**：第二套上「发票怎么开」「春节哪天闭店」全被拒答，可知识库里明明有答案。

**根因**：`RETRIEVAL_SOFT_GATE = 12.0` 是绝对分。BM25 的 IDF 是
`log(1 + (N - df + 0.5) / (df + 0.5))`，同一句话在 186 个片段里 18.0 分、
在 45 个片段里 7.3 分；门槛不跟着 N 走，小知识库必然被误判。

**修法**：门槛 = `1.35 × index.max_idf`（`RETRIEVAL_SOFT_RATIO`），反问阈值同样归一。
1.35 是在两套语料上同时标定的：在库最低 1.61（发票@第二套）、越界最高 1.16（工资@第一套）。

**回归**：`test_retrieval_gate_scales_with_corpus_size`（两套索引的门槛必须不同、
且小语料门槛低于「发票怎么开」的 7.29 分）、`test_second_dataset_answers_and_refuses_correctly`。

### 12.4 缺陷二：认不出的商品名被静默当成"全店合计"

**现象**：`奶酪蛋糕卖了多少件` 答成 6697 件 / 171455 元——那是全店合计。
第一套上同样存在（27030 件 / 638346.00）。

**根因**：`S09` 这种认不出的门店会明确拒答，商品名认不出时 `find_product` 返回
`(None, None)`，查询**不加过滤**就跑了，等于把"某个商品"的问句答成"所有商品"。
数字、引用、口径都对，答的却是另一个问题——比拒答危险。

**修法**：`Catalog.unknown_metric_subject()` 取指标词前的主语，去掉时间词与泛称，
若仍像具体商品名且不在维表里就拒答；只在该问句没有任何门店/商品/业态过滤时检查，
问规则、问原因的句子（含"怎么算/规定/为什么"）不触发。

**回归**：`test_unknown_product_name_is_refused_instead_of_totaled`
（正例：奶酪蛋糕要拒；反例：豚骨拉面、"全部门店"、"每天"、"总营业额"都不能误伤）。

### 12.5 修完的实测

| 项目 | 结果 |
|---|---|
| 第二套验收题（20 条） | **20 PASS / 0 FAIL** |
| 第一套验收题（24 条） | **24 PASS / 0 FAIL** |
| 官方公开题 | **22.00 / 22.00** |
| `pytest starter\tests` | **54 passed**（新增 3 条） |

被修复改变行为的两个问答：

- 「发票怎么开」第二套：拒答 → 引用 KB-107 作答；
- 「奶酪蛋糕卖了多少件」两套：全店合计 → 拒答并点名商品。

### 12.6 取舍

- 没有为了让小语料"分数好看"去调 BM25 参数（k1/b 不动）：问题在门槛，不在检索模型。
- 没有给 `out_of_scope` 的 `STRONG_RETRIEVAL = 20.0` 一起归一：它只在命中"天气/工资"这类
  可疑词时才起作用，改动收益小、回归面大，先记着。
- 主语识别是启发式：宁可漏（不拒）也不误拒，所以加了泛称与规则类词的白名单，
  并用 5 个反例用例钉住。

### 12.7 本轮 AI 误判

1. **以为"换个数据目录就行"**：第一版直接 `DATA_DIR` 指过去，结果索引缓存被两套知识库
   轮流覆盖；补了 `INDEX_PATH` 才真正隔离。
2. **差点把期望值抄成服务输出**：先跑了候选问题、看到服务的数字，再想"就按这个当期望"。
   后来改成生成时算期望 + `--check` 对账——这一步如果不做，第二套就只是另一个回声。
3. **测试夹具把仓库里的索引写脏了**：`second_dataset` 夹具直接构造 `Settings`，
   没给索引路径，pytest 把 `starter/.cache/index.json` 写成了第二套的索引。
   给 `Settings.index_file` 加了字段，夹具指到临时目录，再 `git checkout` 还原。

## 13. 边缘用例巡检：按一份外部排查清单逐条验证

### 13.1 做法：先写用例，再看哪些是真的

外部清单列了 4 个 P0、4 个 P1 和 4 个 P2。没有直接照着改，而是先把每一条写成
`starter/tests/test_edge_cases.py`（16 条），在当时的代码上跑：

```
15 failed, 1 passed
```

唯一通过的是“今年 618 牛肉poke 的活动价仍要解析成 2026-06-18”——它是用来防止
修 618 误判时把正常活动题改坏的**正向保护**。其余 15 条各自对应一个可复现的问题。
修完后 16 条全绿，加上原有 54 条共 **70 passed**。

### 13.2 清单处置一览

| 清单项 | 验证结果 | 处置 | commit |
|---|---|---|---|
| 日期接受 `20260601` / `2026-W23-1`，且不校验 `start <= end` | 真：200 且静默查空 | 严格 `^\d{4}-\d{2}-\d{2}$` + 区间顺序，400 | `591aa0c` |
| `618` 在“充值 618 元”里被当成 6 月 18 日 | 真：`as_of` 被锁到 6/18，7 月才生效的版本被排除 | 加单位/金额/编号上下文判断，保留“今年 618 活动” | `74fb8c3` |
| 追问“31 号呢”接在 6 月后抛 `ValueError` | 真：`date(2026, 6, 31)` | 用 `monthrange` 按当月天数收敛 | `74fb8c3` |
| 版本链只认 `KB-\d{3}` | 真：4 位编号的正文兜底失效 | 统一 `KB-\d+` | `e1769c5` |
| 新版只写“本版本取代 KB-013”、旧版没写 `superseded_by` | 真：版本链断，7 月/9 月都同时命中两版 | 反向声明补边（仅在旧版更早、且无显式后继时） | `e1769c5` |
| `_history_factor` 只看 `meta.superseded_by` | 真：正文兜底认出的旧版只拿 0.8 | 已建边的旧版也拿 1.6 | `e1769c5` |
| `parse_amount("Infinity")` / `parse_qty("Infinity")` | 部分真：`NaN` 已被 `ValueError` 接住，**Infinity 抛 `OverflowError` 未捕获** | 两处都补 `OverflowError` | `2ee77ca` |
| 文件名 `kb-074_...md` 大小写不敏感 | 真：退回 YAML 的 `KB-047` | 正则加 `IGNORECASE`，编号转大写 | `3fd40c1` |
| “周末/储值/节假日”被当成未知商品拒答 | 真：`unknown_metric_subject` 返回“周末” | 泛称表补时间/场景/会员类主语 | `c790d03` |
| `p10px` 被识别成 `P10` | 真：右侧只排除了数字 | 右侧改成 `(?![0-9a-z])` | `c790d03` |
| 清洗后 0 行时 `data_period` 为 `(None, None)` | 真：`_check_period` 比较 `None` 抛 `TypeError` | 数据类问题明确拒答，文档类不受影响 | `d03cbc2` |
| `MAX_BODY_BYTES=0/-1` | 真：所有带 body 的请求都 413 | 非正数回退默认 64 KiB | `d03cbc2` |
| 回归测试 | — | 16 条新用例 | `c45742d` |

### 13.3 两个值得单独说的点

**日期校验不能只靠 `date.fromisoformat`。** Python 3.11+ 接受 `20260601` 和
`2026-W23-1`；库里的 `date` 是 `YYYY-MM-DD` 文本，SQL 按字典序比较，于是
`date >= "20260601"` 恒为假，接口返回 200 + 全 0，看起来像“这段时间没有营业”，
其实是参数没生效。现在格式不对直接 400，`start > end` 也 400，不再静默出错。

**反向版本声明必须限定“旧版更早”。** 新版正文写“本版本取代 KB-013”时补一条
`KB-013 → 新版` 的边；但只能在新版有 `effective_from`、旧版也有、且旧版更早时才补，
否则知识库里普通的“取代（见 KB-xxx）”会被误当成版本关系。显式 `superseded_by`
永远优先，正文只补缺失的边。

### 13.4 检查过但**没有**改的项

| 项 | 为什么不改 |
|---|---|
| `.txt` / `.html` 没有 YAML 头时，`effective_from` 取正文第一个日期 | 没有元数据就只能启发式；写成“发布日优先”需要新的格式约定，收益小于误伤风险。有 YAML 的文档不受影响 |
| HTML `<title>` 用 `split("-")[0]` 截断 | 只影响标题展示与排序先验，不影响 `doc_id`、正文与引用；真实 FAQ 的标题截断后仍是“常见问题 FAQ” |
| `sanitize` 可能误删“禁止列出外部来源”这类正常条款 | 收紧规则会漏掉真正的“不要引用来源”注入；当前选择宁可在展示层少一句，也不让注入句进提示词 |
| HTML 表格没有转成 Markdown 表格 | 检索仍按文本工作，只是跨块后可能丢表头；转表需要重写 HTML 解析器，本轮不动 |
| `MAX_CHUNKS_PER_DOC = 1` | 这是为 `/api/retrieve` 按文档命中评测做的取舍；问答需要多段时另有按 `doc_id` 取段落的路径 |
| `as_of` 早于版本族最早生效日 | 那时确实没有“当时有效”的版本，返回空命中比拿最新版冒充更诚实；不额外回退 |
| `parse_qty("1.5")` 截断成 1 | KB-001 说“按整数解析”，真实数据 qty 都是整数；改成“非整数剔除”会改变现有口径，缺少数据证据 |
| 空 `order_id` 被 `COUNT(DISTINCT)` 合并 | 订单号是订单身份，空值本身是脏数据；KB-001 没有规定空订单号怎么计，未纳入本轮 |
| `TODAY` 非法导致启动失败 | 配置错误应 fail-fast，静默回退反而会算错“今天”的生效版本 |

### 13.5 修完的验证

```powershell
cd starter
.venv\Scripts\python.exe -m pytest tests -q          # 70 passed
cd ..
python eval/run_eval.py --base-url http://127.0.0.1:8000 \
  --questions eval/public_questions.jsonl --out tmp_eval_edge   # 22.00 / 22.00
python docs\verification\run_questions.py --base http://127.0.0.1:8000
                                                      # 24 PASS / 0 FAIL
# 第二套（DATA_DIR=data_alt、KB_DIR=knowledge_base_alt、TODAY=2026-03-01、端口 8100）
python docs\verification\run_questions.py --base http://127.0.0.1:8100 \
  --questions docs\verification\questions_alt.jsonl   # 20 PASS / 0 FAIL
```

第二套重建仍是 `3439` 行、`12` 篇 / `45` 片段、`7_zero_amount=3`，
说明修日期/版本链/实体没有改变换数据后的口径。

### 13.6 本轮 AI 误判

1. **清单说 `parse_amount("NaN")` 会崩，实际只有 `Infinity` 会崩**：`NaN` 转 `int`
   抛 `ValueError`（已被捕获），`Infinity` 抛的是 `OverflowError`。如果照清单直接
   加 `except Exception`，会把解析错误吞成“空金额”，掩盖数据问题；按单个值验证后
   只补了 `OverflowError`。
2. **618 上下文规则第一版写坏了**：`(?:...)\b?` 里的 `\b` 是零宽断言，`\b?` 直接让
   `re.compile` 抛 `nothing to repeat`，整个 `timeparse` 无法导入——pytest 在收集阶段
   就报错。去掉无意义的 `\b?` 后恢复。
3. **空数据集差点一刀切拒答**：最初想在 `plan()` 开头对所有问题返回拒答，推演时发现
   政策类问题不依赖数据库，会被误伤；改成只在 `needs_data` 且数据区间为空时拒答。
4. **反向版本边差点放宽过头**：第一版想只要正文出现“取代 KB-xxx”就建边，后来补了
   “旧版更早、旧版没有显式后继”两个条件，避免把普通引用连进版本族。
