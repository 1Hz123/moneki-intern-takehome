# 本仓库在 Windows / PowerShell 下的运行步骤

作业说明里的命令是 Linux/macOS 写法，`Makefile` 里的解释器路径是 `.venv/bin/python`。
在 Windows 上按下面执行即可（本机 Python 3.12 + uv）：

```powershell
cd starter
uv venv --python 3.12
uv pip install --python .venv\Scripts\python.exe -r requirements.txt

# 重建：从 ..\data 和 ..\knowledge_base 生成清洗表与检索索引
.venv\Scripts\python.exe -m kbqa.rebuild

# 跑测试（17 个接口冒烟 + 10 个回归用例）
.venv\Scripts\python.exe -m pytest tests -q

# 起服务
.venv\Scripts\python.exe -m uvicorn kbqa.server:app --host 127.0.0.1 --port 8000
```

另开一个终端（仓库根目录）跑公开评测：

```powershell
python eval/run_eval.py --base-url http://127.0.0.1:8000 --questions eval/public_questions.jsonl
```

注意两点：

- 用 `127.0.0.1` 而不是 `localhost`：Windows 上 `localhost` 可能先走 IPv6，
  每题会多等约 2 秒。
- 不要用 `--only` 覆盖全量报告，基线要留完整的一份。

换一套数据或知识库时，把 `DATA_DIR` / `KB_DIR` 传给同一条重建命令即可，
例如：

```powershell
$env:DATA_DIR = 'D:\path\to\data'
$env:KB_DIR = 'D:\path\to\knowledge_base'
.venv\Scripts\python.exe -m kbqa.rebuild
```

索引缓存会按知识库文件内容自动失效，不需要手工删 `.cache/index.json`。

## 本仓库的交付物

| 文件 | 内容 |
|---|---|
| `DEBUG_LOG.md` | 第一轮：每个缺陷的现象、假设、验证、根因、修复与回归测试 |
| `docs/baseline/report.md` | 修复前的公开评测报告（7 / 22） |
| `docs/final/report.md` | 修复后的公开评测报告（22 / 22） |
| `starter/tests/test_regressions.py` | 每个缺陷对应的回归测试 |
