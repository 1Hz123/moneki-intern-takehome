"""配置：路径、今天、大模型三件套，全部从环境变量读。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

#: 契约规定：系统的“今天”固定为 2026-09-01。
#: 允许用环境变量覆盖，只为测试留一个口子，默认值就是契约值。
DEFAULT_TODAY = "2026-09-01"

#: `/api/metrics/daily` 一次最多返回多少天（约 10 年）。
#: 契约要求区间内每天一条，但 0001-01-01 到 9999-12-31 会生成 365 万条记录
#: （实测 1900-2100 已经是 4.5 MB / 73414 天），这是资源耗尽，不是业务查询。
DEFAULT_MAX_DAILY_DAYS = 3660

PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = PACKAGE_DIR.parent


def _default_workspace() -> Path:
    """data/ 与 knowledge_base/ 在本项目的上一层。"""
    return PROJECT_DIR.parent


def _path_from_env(name: str, fallback: Path) -> Path:
    raw = os.environ.get(name)
    return Path(raw).expanduser().resolve() if raw else fallback.resolve()


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    kb_dir: Path
    var_dir: Path
    today: date
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    llm_timeout: float
    chat_budget: float
    max_daily_days: int
    #: 显式指定索引缓存文件；不填就按 INDEX_PATH 或默认路径算。
    #: 测试里直接构造 Settings 时要填，否则会把仓库里那份缓存写脏。
    index_file: Path | None = None

    @property
    def source_db(self) -> Path:
        return self.data_dir / "pos.db"

    @property
    def clean_db(self) -> Path:
        return self.var_dir / "clean.db"

    @property
    def index_path(self) -> Path:
        # 索引缓存跟着仓库走，clone 下来就能直接起服务，不用等建索引。
        # 换一套知识库时用 INDEX_PATH 指到别的文件：缓存本身按内容哈希校验，
        # 但两套数据各自留一份，重启时不用互相覆盖重建（也就不会两个进程抢写同一文件）。
        if self.index_file is not None:
            return self.index_file
        return _path_from_env("INDEX_PATH", PROJECT_DIR / ".cache" / "index.json")

    @property
    def live(self) -> bool:
        """契约 §7.2：没有 Key 就进入 mock 降级模式，服务照常启动。"""
        return bool(self.llm_api_key and self.llm_base_url and self.llm_model)

    @property
    def llm_mode(self) -> str:
        return "live" if self.live else "mock"


def load_settings() -> Settings:
    workspace = _default_workspace()
    return Settings(
        data_dir=_path_from_env("DATA_DIR", workspace / "data"),
        kb_dir=_path_from_env("KB_DIR", workspace / "knowledge_base"),
        var_dir=_path_from_env("VAR_DIR", PROJECT_DIR / "var"),
        today=date.fromisoformat(os.environ.get("TODAY", DEFAULT_TODAY)),
        # 地址原样使用：不补 /v1，不截路径（契约 §7.2）。
        llm_base_url=os.environ.get("LLM_BASE_URL", "").strip().rstrip("/"),
        llm_api_key=os.environ.get("LLM_API_KEY", "").strip(),
        llm_model=os.environ.get("LLM_MODEL", "").strip(),
        # 契约 §7.3：单次模型调用超时不小于 120 秒。
        llm_timeout=float(os.environ.get("LLM_TIMEOUT", "120")),
        # 契约 §7.3：/api/chat 整体在 180 秒内返回，这里留出余量。
        chat_budget=float(os.environ.get("CHAT_BUDGET", "150")),
        # 按天接口的区间上限，见 DEFAULT_MAX_DAILY_DAYS 的注释。
        max_daily_days=max(1, int(os.environ.get("MAX_DAILY_DAYS", DEFAULT_MAX_DAILY_DAYS))),
    )
