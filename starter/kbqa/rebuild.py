"""重建命令：python -m kbqa.rebuild，或者 make rebuild。"""

from __future__ import annotations

import json
import sys
import time

from .cleaning import build_clean_db
from .config import load_settings
from .index import load_index


def main() -> int:
    settings = load_settings()
    started = time.perf_counter()
    print(f"数据目录：{settings.data_dir}")
    print(f"知识库目录：{settings.kb_dir}")
    report = build_clean_db(settings.source_db, settings.clean_db)
    print(f"清洗完成：{json.dumps(report.as_dict(), ensure_ascii=False)}")
    # 缓存还有效就不用重算，省几秒。
    index = load_index(settings.kb_dir, settings.index_path)
    print(f"索引完成：{len(index.docs_meta)} 篇文档，{len(index.chunks)} 个片段，"
          f"缓存键 {index.key[:12]}")
    for warning in index.warnings:
        print(f"告警：{warning}")
    print(f"产物：{settings.clean_db}、{settings.index_path}（{time.perf_counter() - started:.1f} 秒）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
