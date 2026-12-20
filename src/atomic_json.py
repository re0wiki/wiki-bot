"""跨运行状态的原子写入；巡查脚本也会在项目环境外调用，只用标准库。"""

import json
import os
import tempfile
from pathlib import Path


def write_json(path: Path, data, *, indent: int | None = None) -> None:
    """同目录临时文件 + 原子替换；失败不破坏既有 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=indent)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    finally:
        Path(tmp_name).unlink(missing_ok=True)
