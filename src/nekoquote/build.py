"""语录月表构建器：lua_base 严格解析 → 时间戳归月 → raw 推合流 → 月表 emit。

字段保真策略：每条目字段保存 (name, quote, raw_content) 原样三元组，重放保留
原始字段顺序、定界符与转义内文；新推文/新译文字段用双引号 + esc 转义。
解析失败抛 ValueError，不会当作空表静默丢弃。
"""

import json
import re
import shutil
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

from . import DATA, receipts
from .lua_table import esc, field_value, parse_table, unescape
from .state import stage_lock

JST = timezone(timedelta(hours=9))
EPOCH = 1288834974657
MIN_MONTH = "2010-01"


STATUS_RE = re.compile(r"(?:twitter|x)\.com/nezumiironyanko/status/(\d+)")
DATE_ISO = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
DATE_CN = re.compile(r"(\d{4})\.(\d{1,2})\.(\d{1,2})")


def snowflake_jst(tid):
    ms = (int(tid) >> 22) + EPOCH
    epoch_utc = datetime(1970, 1, 1, tzinfo=UTC)
    return (epoch_utc + timedelta(milliseconds=ms)).astimezone(JST)


def is_enumerable_month(month: str, now: datetime | None = None) -> bool:
    """主模块 data_names 与 bootstrap 共同枚举的合法月份（MIN_MONTH 至当前 JST 月）。"""
    if not isinstance(month, str) or not receipts.MONTH_RE.fullmatch(month):
        return False
    if now is None:
        now = datetime.now(JST)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=JST)
    else:
        now = now.astimezone(JST)
    current = now.strftime("%Y-%m")
    return MIN_MONTH <= month <= current


def is_valid_tweet_month(month: str, now: datetime | None = None) -> bool:
    """只拒绝早于收录起点或晚于当前月的异常 ID，允许自然跨年。"""
    return is_enumerable_month(month, now=now)


def fget(fields, name):
    for n, q, r in fields:
        if n == name:
            return r
    return None


def _date_from_status(fields, src):
    m = STATUS_RE.search(src)
    if not m:
        # 推链接可能在内容字段的 ref 里（罗兹瓦尔 FreeTalk 8 条）
        for n, q, r in fields:
            if n == "src":
                continue
            m = STATUS_RE.search(r if q.startswith("[") else unescape(r))
            if m:
                break
    if not m:
        return None
    dt = snowflake_jst(m.group(1))
    return dt.strftime("%Y-%m"), dt, ""


def _date_from_iso(src):
    m = DATE_ISO.search(src)
    if not m:
        return None
    try:
        dt = datetime(
            int(m.group(1)),
            int(m.group(2)),
            int(m.group(3)),
            tzinfo=JST,
        )
    except ValueError:
        return None
    return f"{m.group(1)}-{m.group(2)}", dt, ""


def _date_from_special_case(src):
    m = DATE_CN.search(src)
    if m and "～" not in src:
        return f"{m.group(1)}-{int(m.group(2)):02d}", None, ""
    if "爱蜜莉雅2017生日会" in src:
        return "2017-09", None, "生日会语义定月"
    if "早期ask" in src:
        return (
            "2014-09",
            None,
            "ask 孤儿/抄录→2014-09 兜底",
        )  # 抄录的精确继承在合并阶段做
    return None, None, "!!无日期"


def derive_date(fields, src_table):
    """返回 (yyyy-mm, sort_key, note)。note 非空 = 特殊处置说明。"""
    src = field_value(fields, "src")
    return (
        _date_from_status(fields, src)
        or _date_from_iso(src)
        or _date_from_special_case(src)
    )


def emit_entry(fields):
    """fields: [(name, quote, raw)] → lua 条目文本（四空格缩进风格）。"""
    lines = ["    {"]
    for n, q, r in fields:
        close = "]" + q[1:-1] + "]" if q.startswith("[") else q
        lines.append(f"      {n} = {q}{r}{close},")
    lines.append("    },")
    return "\n".join(lines)


def emit_table(entries):
    """月表 lua 全文。"""
    if not entries:
        return "local p = {}\n\np.list = {}\n\nreturn p\n"
    body = "\n".join(emit_entry(e["fields"]) for e in entries)
    return f"local p = {{}}\n\np.list = {{\n{body}\n}}\n\nreturn p\n"


MAIN = r"""local p = {}

local getArgs = require('Dev:Arguments').getArgs

-- 月表 2010-01 起至当前月（JST），程序化生成不手列；页面尚未建立的月份 pcall 跳过
local data_names = {}
do
    local now_jst = os.time() + 9 * 3600
    local y1 = tonumber(os.date('!%Y', now_jst))
    local m1 = tonumber(os.date('!%m', now_jst))
    for y = 2010, y1 do
        for m = 1, 12 do
            if y < y1 or m <= m1 then
                data_names[#data_names + 1] = ('%d-%02d'):format(y, m)
            end
        end
    end
end

local function iter_sources(table_filter)
    local names = data_names
    if table_filter then
        names = {}
        for _, name in ipairs(data_names) do
            if name == table_filter then
                names = { name }
                break
            end
        end
    end
    local i = 0
    return function()
        while true do
            i = i + 1
            local name = names[i]
            if not name then
                return
            end
            local ok, mod = pcall(require, 'Module:NekoQuote/' .. name)
            if ok then
                return mod
            end
        end
    end
end

local function any_in(targets, s)
    if not targets[1] then
        return true
    end
    for _, target in ipairs(targets) do
        if mw.ustring.find(s, target, 1, true) then
            return true
        end
    end
    return false
end

local function content_html(prefix, zh, ja)
    local first
    local rest = {}
    for _, content in ipairs { zh, ja } do
        if content ~= '' then
            if first then
                table.insert(rest, content)
            else
                first = content
            end
        end
    end
    if not first then
        return ''
    end
    if prefix then
        first = ("'''%s'''：%s"):format(prefix, first)
    end
    if not rest[1] then
        return '<br/>' .. first
    end
    return '<br/><div class="wds-dropdown ruby-tooltip"><div class="wds-dropdown__toggle">'
        .. first
        .. '</div><div class="wds-dropdown__content">'
        .. table.concat(rest, '<hr/>')
        .. '</div></div>'
end

---@param targets table
---@param frame table
function p._query(targets, frame, table_filter)
    local buf = {}
    local cnt = 0

    for source in iter_sources(table_filter) do
        for _, data in ipairs(source.list) do
            local src = data.src

            local t = data.t or ''
            local jt = data.jt or ''

            local q = data.q or ''
            local jq = data.jq or ''

            if any_in(targets, src
                    .. t .. jt
                    .. q .. jq) then
                cnt = cnt + 1
                buf[cnt] = '<li><small>' .. src .. '</small>'
                    .. content_html('Q', q, jq)
                    .. content_html(q ~= '' and 'A' or nil, t, jt)
                    .. '</li>'
            end
        end
    end

    if cnt == 0 then
        return '『[[模块:NekoQuote]] 查询结果为空』[[分类:模块:NekoQuote 查询结果为空]]'
    end
    return frame:preprocess('<ol>' .. table.concat(buf) .. '</ol>')
end

function p.query(frame)
    local args = getArgs(frame)
    local table_filter = args['table']
    args['table'] = nil
    return p._query(args, frame, table_filter)
end

return p
"""


def emit_main(months, data: Path | None = None):
    root = DATA if data is None else Path(data)
    root.mkdir(parents=True, exist_ok=True)
    (root / "main.lua").write_text(MAIN, encoding="utf-8")


def strip_tco(s):
    # Fandom 垃圾信息过滤器禁 t.co 短链（封禁ID #855849）——推文尾链/媒体链直接剥除；
    # youtu.be 同属短链黑名单，机械展开为完整 youtube URL（无需请求）
    s = re.sub(r"https?://youtu\.be/(\S+)", r"https://www.youtube.com/watch?v=\1", s)
    return re.sub(r"\s*https?://(?:t\.co|a\.co)/\S+", "", s).strip()


def raw_tweet_entry(tid, rec, q_text, ep_marks=None):
    dt = snowflake_jst(tid)
    url = f"https://twitter.com/nezumiironyanko/status/{tid}"
    mark = (ep_marks or {}).get(str(tid))
    src = f"{dt.strftime('%Y-%m-%d')}{' ' + mark if mark else ''} [{url} 原推]"
    fields = [("src", '"', esc(src))]
    if q_text:
        q_clean = re.sub(r"^(@\w+\s*)+", "", q_text).strip()
        q_clean = re.sub(r"\s*\r?\n\s*", "<br/>", q_clean)
        fields.append(("jq", '"', esc(strip_tco(q_clean))))
    ja = re.sub(r"\s*\r?\n\s*", "<br/>", strip_tco(rec.get("text", "").strip()))
    if ja:
        fields.append(("jt", '"', esc(ja)))
    return {"fields": fields, "key": dt, "from": "raw", "note": ""}


def _question_fields(rec, tw, zh_map):
    """提问推正文（若已抓到）及其中文（若已译），按条目内顺序返回。"""
    fields = []
    qid = rec.get("reply_to")
    if qid and qid in tw and tw[qid].get("author") != "nezumiironyanko":
        q_clean = re.sub(r"^(@\w+\s*)+", "", tw[qid].get("text", "")).strip()
        q_clean = re.sub(r"\s*\r?\n\s*", "<br/>", q_clean)
        if q_clean:
            fields.append(("jq", '"', esc(strip_tco(q_clean))))
        qzh = zh_map.get(qid, {}).get("qzh")
        if qzh:
            fields.insert(0, ("q", '"', esc(qzh)))
    return fields


def translation_credit(provider: str, model: str) -> str:
    name = "OpenAI" if provider == "openai" else provider.capitalize()
    return f"{name} {model}"


def _add_translation(entry, zh_record):
    zh = zh_record.get("zh")
    if not zh:
        return
    entry["fields"].append(("t", '"', esc(zh)))
    # 机翻署名按生成时记录；缺失元数据时中止，避免错误归因
    provider, model = zh_record["provider"], zh_record["model"]
    if not all(isinstance(x, str) and x.strip() for x in (provider, model)):
        raise ValueError("正文译文缺少真实 provider 或 model")
    translator = translation_credit(provider, model)
    entry["fields"][0] = (
        "src",
        '"',
        esc(entry["fields"][0][2] + f" · 译：{translator}"),
    )


def _prepare_raw_entry(tid, rec, tw, zh_map, ep_marks=None):
    entry = raw_tweet_entry(tid, rec, None, ep_marks=ep_marks)
    month = entry["key"].strftime("%Y-%m")
    if not is_valid_tweet_month(month):
        return None
    entry["fields"][1:1] = _question_fields(rec, tw, zh_map)
    _add_translation(entry, zh_map.get(tid, {}))
    return month, entry


def merge_raw(
    buckets,
    existing_ids,
    data: Path | None = None,
    problems: list[str] | None = None,
):
    """合流新推（id 级去重）。返回新增条数。中文译文从 zh.json 回填（t/q 字段）。"""
    root = DATA if data is None else Path(data)
    tw = json.loads((root / "tweets.json").read_text(encoding="utf-8"))
    zh_map = (
        json.loads((root / "zh.json").read_text(encoding="utf-8"))
        if (root / "zh.json").exists()
        else {}
    )
    ep_marks = (
        json.loads((root / "ep_marks.json").read_text(encoding="utf-8"))
        if (root / "ep_marks.json").exists()
        else {}
    )
    n = 0
    for tid, rec in sorted(tw.items()):
        if rec.get("author") != "nezumiironyanko" or tid in existing_ids:
            continue
        prepared = _prepare_raw_entry(tid, rec, tw, zh_map, ep_marks=ep_marks)
        if prepared is None:
            msg = f"越界月份（脏 id {tid}），跳过"
            print(f"  !! {msg}")
            if problems is not None:
                problems.append(msg)
            continue
        month, entry = prepared
        buckets.setdefault(month, []).append(entry)
        n += 1
    return n


def _base_month(fields, source_month, src, now: datetime | None = None):
    month, key, note = derive_date(fields, source_month)
    if month is None and "第12集" in src:
        # 由里乌斯表实况抄录：同一推文不同措辞（实况表对应条目 2016-06-26，人工核定）
        month, note = "2016-06", "实况抄录语义归月"
    if month is None:
        # lua_base 条目：文件名即正确月份（首建已验证放置），编者注等无日期条目直接继承
        month, note = source_month, "基线月继承"
    elif not is_enumerable_month(month, now=now):
        # 主模块与空目录 bootstrap 都枚举不到派生月；保留在原合法月并列出待核。
        month, note = (
            source_month,
            f"派生月 {month} 超出可枚举范围，保留原月待核",
        )
    return month, key, note


def _load_base_buckets(data: Path | None = None, now: datetime | None = None):
    buckets = {}
    existing_ids = set()
    total = 0
    root = DATA if data is None else Path(data)
    base_dir = root / "lua_base"
    for f in sorted(base_dir.glob("*.lua")):
        if not is_enumerable_month(f.stem, now=now):
            raise ValueError(
                f"基线源月 {f.stem} 不在主模块与基线重建可枚举范围内（{f.name}）"
            )
        text = f.read_text(encoding="utf-8")
        # parse_table 只在完整合法的 p.list 上返回列表；空表返回 []，
        # 损坏/截断月表直接抛 ValueError，绝不当作空月表。
        entries = parse_table(text)
        # 条目全部迁出也要显式更新原月；缺文件不表示清空线上月表。
        buckets.setdefault(f.stem, [])
        for fields, _block in entries:
            total += 1
            src = field_value(fields, "src")
            existing_ids.update(STATUS_RE.findall(src))
            month, key, note = _base_month(fields, f.stem, src, now=now)
            buckets.setdefault(month, []).append(
                {"fields": fields, "key": key, "from": f.stem, "note": note}
            )
    return buckets, existing_ids, total


def _sort_datetime(entry):
    key = entry["key"]
    if key is None:
        src = field_value(entry["fields"], "src")
        parsed = _date_from_iso(src)
        if parsed is not None:
            return parsed[1]
        return datetime(1, 1, 1, tzinfo=JST)
    if key.tzinfo is None:
        return key.replace(tzinfo=JST)
    return key.astimezone(JST)


def _entry_sort_key(entry):
    src = field_value(entry["fields"], "src")
    tids = STATUS_RE.findall(src)
    tid = int(tids[0]) if tids else 0
    return (
        _sort_datetime(entry),
        0 if tids else 1,
        tid,
        src,
        tuple(entry["fields"]),
    )


def base_status_ids(data: Path) -> set[str]:
    return status_ids(Path(data) / "lua_base")


def status_ids(directory: Path) -> set[str]:
    """仅按月表 src 字段提取推文 ID；jt 中引用的链接不能证明该推已发布。"""
    ids: set[str] = set()
    for f in sorted(directory.glob("*.lua")):
        for fields, _block in parse_table(f.read_text(encoding="utf-8")):
            ids.update(STATUS_RE.findall(field_value(fields, "src")))
    return ids


def render_tables(buckets) -> dict[str, str]:
    return {
        month: emit_table(sorted(entries, key=_entry_sort_key))
        for month, entries in sorted(buckets.items())
    }


def _write_buckets(buckets, data: Path | None = None):
    root = DATA if data is None else Path(data)
    # 先在内存完成排序与渲染，失败时不产生半写产物。
    rendered = render_tables(buckets)
    outdir = root / "lua"
    if outdir.exists():
        # 剔除旧产物，避免已迁移/删除月份残留掩盖重放缺口；清理失败直接抛错。
        if outdir.is_dir() and not outdir.is_symlink():
            shutil.rmtree(outdir)
        else:
            outdir.unlink()
    outdir.mkdir(parents=True, exist_ok=True)
    for month, text in rendered.items():
        (outdir / f"{month}.lua").write_text(text, encoding="utf-8")
    emit_main(buckets.keys(), data=root)
    return outdir


def main(data: Path | None = None) -> None:
    """构建月表到 ``data``（默认 ``build.DATA``）；允许空 lua_base 本地重放 raw。"""
    root = DATA if data is None else Path(data)
    # 数据源：本地基线 lua_base（旧主题表已在切流中删除，wiki 上的唯一副本就是月表）
    buckets, existing_ids, total = _load_base_buckets(root)
    problems = [
        f"{month} {e['note']}: {(fget(e['fields'], 'src') or '')[:40]}"
        for month, entries in sorted(buckets.items())
        for e in entries
        if e.get("note")
    ]
    n_raw = merge_raw(buckets, existing_ids, data=root, problems=problems)
    print(
        f"解析 {total} 条，入桶 {sum(len(v) for v in buckets.values())}，问题 {len(problems)}，既有推 id {len(existing_ids)}"
    )
    if problems:
        print(f"  问题示例：{'；'.join(problems[:3])}")
    print(f"合流新推 {n_raw} 条")

    outdir = _write_buckets(buckets, data=root)
    print(f"emit {len(buckets)} 张月表 → {outdir}，主模块 → {root / 'main.lua'}")


if __name__ == "__main__":
    import argparse

    argparse.ArgumentParser(description=__doc__).parse_args()
    with stage_lock(DATA):
        main()
