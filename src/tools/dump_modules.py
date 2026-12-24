"""拉取 zh 站全部 Module 源码到 logs/modules/（只读 wiki，写本地文件）。

- 经共享 src.wiki_read.read_namespace 完整读取正文；抓取/对账失败抛错，不改动旧快照。
- 排除 /doc 文档子页（记入清单 excluded_doc），其余模块写入 Windows 合法且互不冲突的 .lua 文件名。
- logs/modules/manifest.json 记录模块短名到落盘文件名的映射及排除清单；文件名规则见 snapshot_filenames。
- 变更内容另存，不覆盖旧清单引用的文件。原子提交清单后才清理过期顶层 .lua；
  logs/modules/new/ 等子目录始终保留。
"""

import hashlib
import os
import sys
import tempfile
from pathlib import Path

if __package__ in (None, ""):
    _root = str(Path(__file__).resolve().parents[2])
    if _root not in sys.path:
        sys.path.insert(0, _root)

import pywikibot

OUT_DIR = "logs/modules"
MANIFEST_NAME = "manifest.json"
NAMESPACE = 828

_WIN_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_WIN_FORBIDDEN = set('<>:"\\|?*') | {chr(c) for c in range(32)}


def _filename_suffix(name: str) -> str:
    """保持已有快照的文件名；短摘要只用于区分重名，不作完整性校验。"""
    return hashlib.sha1(name.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]


def _safe_stem(short: str) -> str:
    s = short.replace("/", "__")
    s = "".join("_" if c in _WIN_FORBIDDEN else c for c in s).strip(". ")
    if not s:
        s = "module"
    if s.split(".")[0].upper() in _WIN_RESERVED:
        s = "_" + s
    if len(s) > 120:
        s = s[:100] + "-" + _filename_suffix(s)
    return s


def snapshot_filenames(short_titles) -> dict[str, str]:
    """模块短名 → Windows 安全且大小写不敏感互不冲突的 .lua 文件名（确定性）。"""
    raw = {t: _safe_stem(t) + ".lua" for t in sorted(set(short_titles))}
    groups: dict[str, list[str]] = {}
    for t, f in raw.items():
        groups.setdefault(f.casefold(), []).append(t)

    out: dict[str, str] = {}
    used: set[str] = set()
    for t in sorted(raw):
        stem = raw[t][:-4]
        candidate = raw[t]
        if len(groups[candidate.casefold()]) > 1:
            candidate = f"{stem}-{_filename_suffix(t)}.lua"
        n = 2
        while candidate.casefold() in used:
            candidate = f"{stem}-{n}.lua"
            n += 1
        out[t] = candidate
        used.add(candidate.casefold())
    return out


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _write_module_files(
    target_dir: Path, modules: dict[str, str], old: dict[str, Path], created: list[Path]
) -> dict[str, str]:
    """复用相同内容，另存变更版；逐个登记新文件供清单提交失败时回滚。"""
    filenames = snapshot_filenames(modules)
    old_keys = {name.casefold() for name in old}
    reserved = {name.casefold() for name in filenames.values()}
    used = old_keys | reserved
    for short, name in filenames.items():
        text = modules[short]
        # 不在原位覆盖：清单切换前即使进程消失，读者拿到的仍是完整旧批次。
        # 变更版已有且内容相同则复用，避免相同输入反复换名。
        stem = name[:-4]
        version = f"{stem}-{_filename_suffix(text)}.lua"
        if name in old and old[name].read_text(encoding="utf-8") == text:
            continue
        if (
            version in old
            and version.casefold() not in reserved
            and old[version].read_text(encoding="utf-8") == text
        ):
            filenames[short] = version
            reserved.add(version.casefold())
            continue
        if name.casefold() in old_keys:
            suffix = 2
            while version.casefold() in used:
                version = f"{stem}-{suffix}.lua"
                suffix += 1
            name = filenames[short] = version
            used.add(name.casefold())
        path = target_dir / name
        created.append(path)
        _write_text_atomic(path, text)
    return filenames


def _read_modules(site) -> tuple[dict[str, str], list[str]]:
    from src.wiki_read import page_text, read_namespace

    pages = read_namespace(site, NAMESPACE)
    modules: dict[str, str] = {}
    excluded_doc: list[str] = []
    for key, page in sorted(pages.items()):
        full_title = str(page.get("title") or key)
        short = full_title.split(":", 1)[1] if ":" in full_title else full_title
        text = page_text(page)
        if short.endswith("/doc"):
            excluded_doc.append(short)
            continue
        modules[short] = text
    return modules, excluded_doc


def main(outdir: str | Path | None = None, *, site=None) -> dict:
    from src.atomic_json import write_json

    target_dir = Path(OUT_DIR if outdir is None else outdir)
    if site is None:
        site = pywikibot.Site("zh", "re0")
    modules, excluded_doc = _read_modules(site)

    target_dir.mkdir(parents=True, exist_ok=True)
    old = {p.name: p for p in target_dir.glob("*.lua") if p.is_file()}
    manifest_path = target_dir / MANIFEST_NAME
    previous = manifest_path.read_bytes() if manifest_path.exists() else None
    created = []
    try:
        filenames = _write_module_files(target_dir, modules, old, created)
        manifest = {
            "count": len(filenames),
            "modules": dict(sorted(filenames.items())),
            "excluded_doc": sorted(excluded_doc),
        }
        write_json(manifest_path, manifest, indent=1)
    except BaseException:
        # write_json 可能已完成原子替换才被中断，不能删除新清单的文件。
        current = manifest_path.read_bytes() if manifest_path.exists() else None
        if current == previous:
            for path in created:
                path.unlink(missing_ok=True)
        raise

    for stale in old.keys() - set(filenames.values()):
        try:
            old[stale].unlink(missing_ok=True)
        except OSError as exc:
            print(
                f"快照已提交，旧文件 {stale} 清理失败，重跑可重试：{exc}",
                file=sys.stderr,
            )

    for short in sorted(filenames):
        print(f"{short:<40} {len(modules[short]):>6} chars")
    print(
        f"\n共 {len(filenames)} 个模块（排除 /doc {len(excluded_doc)} 个；"
        f"清单 {target_dir / MANIFEST_NAME}，保留 new/ 目录）"
    )
    return manifest


if __name__ == "__main__":
    import argparse

    argparse.ArgumentParser(description=__doc__).parse_args()
    main()
