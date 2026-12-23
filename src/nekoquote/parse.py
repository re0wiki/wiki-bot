"""Discord 转发消息解析：从消息里抽长月本人推文 {tid: text}。

解析要点（2026-08-15 实证）：
- 正文位置三路全扫：content（旧式，尾部 [Link](url) 行剥除）/ embeds /
  组件树（FBK bot：type 17 容器嵌套 type 10 文本组件，递归 walk）
- 组件内正文双布局：独立组件 或 与头部同组件链接之后
- 组件消息附 "**Post Translation**" 机翻段，切除；"\\#" 转义需还原
- RT 不收：旧式 content 以 "RT @" 开头；组件式头部动词含 "reposted"
"""

import re

STATUS_PAT = re.compile(r"(?:twitter|x)\.com/(\w+)/status/(\d{5,22})")
POST_TRANSLATION = "**Post Translation**"
AUTHOR = "nezumiironyanko"


def walk(comps):
    texts = []
    for c in comps or []:
        if not isinstance(c, dict):
            continue
        if c.get("type") == 10 and isinstance(c.get("content"), str) and c["content"]:
            texts.append(c["content"])
        texts.extend(walk(c.get("components")))
    return texts


def _tappei_ids(text: str) -> list[str]:
    return [tid for handle, tid in STATUS_PAT.findall(text) if handle.lower() == AUTHOR]


def _clean_body(raw: str) -> str:
    body = raw.split(POST_TRANSLATION, 1)[0]
    body = re.sub(r"(?:\s*\[Link\]\([^)]*\))+\s*$", "", body).strip()
    if re.fullmatch(r"(?:https?://)?(?:www\.)?(?:twitter|x)\.com/\w+/status/\d+", body):
        return ""
    return body.replace("\\#", "#").strip()


def _component_candidate(texts: list[str]) -> tuple[str | None, str]:
    for idx, text in enumerate(texts):
        for m in STATUS_PAT.finditer(text):
            if m.group(1).lower() == AUTHOR:
                rest = text[m.end() :].lstrip()
                if rest[:1] in (")", ">"):
                    rest = rest[1:]
                pieces = ([rest.strip()] if rest.strip() else []) + [
                    t for t in texts[idx + 1 :] if t.strip()
                ]
                return m.group(2), _clean_body("\n".join(pieces))
    if not texts:
        return None, ""
    # 链接不在文本组件里（例如只在 embed/附件），全部文本组件作为正文候选。
    return None, _clean_body("\n".join(texts))


def _component_header(texts: list[str]) -> str:
    if not texts:
        return ""
    first = texts[0]
    m = re.search(r"(?:https?://|(?:twitter|x)\.com/)", first)
    return first[: m.start()] if m else first.splitlines()[0]


def _embed_candidates(embeds) -> list[tuple[str | None, str]]:
    out = []
    for e in embeds or []:
        if not isinstance(e, dict):
            continue
        desc = e.get("description") if isinstance(e.get("description"), str) else ""
        fields = e.get("fields") if isinstance(e.get("fields"), list) else []
        field_text = "\n".join(
            f["value"]
            for f in fields
            if isinstance(f, dict) and isinstance(f.get("value"), str)
        )
        raw_body = desc if desc.strip() else field_text
        author = e.get("author") if isinstance(e.get("author"), dict) else {}
        header = " ".join(
            str(x)
            for x in (e.get("title"), author.get("name"))
            if isinstance(x, str) and x
        )
        meta = "\n".join(
            str(x)
            for x in (e.get("url"), author.get("url"), e.get("title"), raw_body)
            if isinstance(x, str) and x
        )
        tids = _tappei_ids(meta)
        body = _clean_body(raw_body)
        if not body or body.startswith("RT @") or "reposted" in header.lower():
            continue
        out.append((tids[0] if tids else None, body))
    return out


def extract(msgs):
    out = {}
    for m in msgs:
        if not isinstance(m, dict):
            continue
        texts = walk(m.get("components"))
        raw_content = m.get("content") if isinstance(m.get("content"), str) else ""
        if (
            raw_content.lstrip().startswith("RT @")
            or "reposted" in _component_header(texts).lower()
        ):
            continue

        tids_content = _tappei_ids(raw_content)
        body_content = _clean_body(raw_content) if raw_content.strip() else ""
        tid_comp, body_comp = _component_candidate(texts)
        embeds_cand = _embed_candidates(m.get("embeds"))
        embed_tids = [etid for etid, _ in embeds_cand if etid]

        tid, body = None, ""
        if body_content and tids_content:
            tid, body = tids_content[0], body_content
        elif body_comp and tid_comp:
            tid, body = tid_comp, body_comp
        elif body_comp and embed_tids:
            tid, body = embed_tids[0], body_comp
        else:
            for etid, ebody in embeds_cand:
                if etid:
                    tid, body = etid, ebody
                    break
        if tid and body and not body.startswith("RT @"):
            out[tid] = body
    return out
