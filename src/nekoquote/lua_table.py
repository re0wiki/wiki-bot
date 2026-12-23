"""NekoQuote 月表 Lua 子集的严格解析与字符串转义（纯词法解析，不执行代码）。

只接受完整结构 ``local p = {} p.list = { ... } return p``（允许任意空白、Lua 注释、
可选分号、任意字段顺序、未知标识符字段、单/双引号短字符串与 ``[=*[...]=*]`` 长字符串）。
重复字段、非字符串字段值、非表列表项、未闭合字符串/注释或多余语句一律抛 ValueError，
不会把解析失败当成空表。字段三元组 ``(name, quote, raw)`` 保留原始内文与定界符，
``emit_entry`` 按 ``quote`` 还原闭定界符即可无损重放。
"""

import re

Field = tuple[str, str, str]
Entry = tuple[list[Field], str]

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_LONG_OPEN_RE = re.compile(r"\[=*\[")
_HEX = frozenset("0123456789abcdefABCDEF")
_WS = " \t\r\n\f\v"
_KEYWORDS = frozenset(
    {
        "and",
        "break",
        "do",
        "else",
        "elseif",
        "end",
        "false",
        "for",
        "function",
        "goto",
        "if",
        "in",
        "local",
        "nil",
        "not",
        "or",
        "repeat",
        "return",
        "then",
        "true",
        "until",
        "while",
    }
)

_UNESCAPE_MAP = {
    "a": "\x07",
    "b": "\x08",
    "f": "\x0c",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\x0b",
    "\\": "\\",
    '"': '"',
    "'": "'",
}

_ESC_MAP: dict[int, str] = {
    ord("\\"): "\\\\",
    ord('"'): '\\"',
    ord("\n"): "\\n",
    ord("\r"): "\\r",
    ord("\t"): "\\t",
}
for _code in range(32):
    # Scribunto 的 Lua 5.1 使用十进制转义；固定三位，避免吞掉后续数字。
    _ESC_MAP.setdefault(_code, f"\\{_code:03d}")
_ESC_MAP[127] = "\\127"


def esc(value: str) -> str:
    """编码双引号 Lua 字符串内文；换行与控制字符转为转义，不写裸换行。"""
    return value.translate(_ESC_MAP)


def unescape(value: str) -> str:
    """解码不带引号的短字符串内文；未知 ``\\c`` 原样保留反斜杠以免丢字符。"""
    out: list[str] = []
    i = 0
    n = len(value)
    while i < n:
        ch = value[i]
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        if i + 1 >= n:
            out.append("\\")
            i += 1
            continue
        nxt = value[i + 1]
        if nxt in _UNESCAPE_MAP:
            out.append(_UNESCAPE_MAP[nxt])
            i += 2
        elif nxt == "\n":
            out.append("\n")
            i += 2
        elif nxt == "\r":
            out.append("\n")
            i += 3 if i + 2 < n and value[i + 2] == "\n" else 2
        elif nxt == "z":
            i += 2
            while i < n and value[i] in _WS:
                i += 1
        elif nxt == "x":
            digits = value[i + 2 : i + 4]
            if len(digits) != 2 or any(d not in _HEX for d in digits):
                raise ValueError(f"invalid hex escape at offset {i}")
            out.append(chr(int(digits, 16)))
            i += 4
        elif nxt.isascii() and nxt.isdigit():
            end = i + 2
            while end < n and end < i + 4 and value[end] in "0123456789":
                end += 1
            code = int(value[i + 1 : end])
            if code > 255:
                raise ValueError(f"decimal escape out of range at offset {i}")
            out.append(chr(code))
            i = end
        else:
            out.append("\\")
            out.append(nxt)
            i += 2
    return "".join(out)


def field_value(fields, name):
    """保留词法原文供重放；只在读字段值时解码短串。"""
    for key, quote, raw in fields:
        if key == name:
            return raw if quote.startswith("[") else unescape(raw)
    return ""


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.n = len(text)
        self.pos = 0

    def error(self, message: str) -> ValueError:
        return ValueError(f"{message} at offset {self.pos}")

    def skip_trivia(self) -> None:
        while True:
            while self.pos < self.n and self.text[self.pos] in _WS:
                self.pos += 1
            if not self.text.startswith("--", self.pos):
                return
            self.pos += 2
            m = _LONG_OPEN_RE.match(self.text, self.pos)
            if m is None:
                while self.pos < self.n and self.text[self.pos] not in "\r\n":
                    self.pos += 1
                continue
            close = "]" + m.group(0)[1:-1] + "]"
            end = self.text.find(close, m.end())
            if end < 0:
                raise self.error("unclosed long comment")
            self.pos = end + len(close)

    def peek(self) -> str:
        self.skip_trivia()
        return self.text[self.pos] if self.pos < self.n else ""

    def expect_char(self, ch: str) -> None:
        if self.peek() != ch:
            raise self.error(f"expected {ch!r}")
        self.pos += 1

    def skip_semicolon(self) -> None:
        if self.peek() == ";":
            self.pos += 1

    def read_ident(self) -> str:
        self.skip_trivia()
        m = _IDENT_RE.match(self.text, self.pos)
        if m is None:
            raise self.error("expected identifier")
        self.pos = m.end()
        return m.group(0)

    def expect_ident(self, expected: str) -> None:
        if self.read_ident() != expected:
            raise self.error(f"expected identifier {expected!r}")

    def string_token(self) -> tuple[str, str]:
        self.skip_trivia()
        if self.pos >= self.n:
            raise self.error("expected string literal")
        ch = self.text[self.pos]
        if ch in ('"', "'"):
            quote = ch
            self.pos += 1
            start = self.pos
            while self.pos < self.n:
                c = self.text[self.pos]
                if c == quote:
                    raw = self.text[start : self.pos]
                    self.pos += 1
                    return quote, raw
                if c == "\\":
                    if self.pos + 1 >= self.n:
                        raise self.error("unclosed escape")
                    if (
                        self.text[self.pos + 1] == "\r"
                        and self.pos + 2 < self.n
                        and self.text[self.pos + 2] == "\n"
                    ):
                        self.pos += 3
                    else:
                        self.pos += 2
                    continue
                if c in "\r\n":
                    raise self.error("unescaped newline in short string")
                self.pos += 1
            raise self.error("unclosed short string")
        if ch == "[":
            m = _LONG_OPEN_RE.match(self.text, self.pos)
            if m is None:
                raise self.error("unsupported string literal")
            quote = m.group(0)
            close = "]" + quote[1:-1] + "]"
            start = m.end()
            end = self.text.find(close, start)
            if end < 0:
                raise self.error("unclosed long string")
            self.pos = end + len(close)
            return quote, self.text[start:end]
        raise self.error("expected string literal")

    def entry(self) -> Entry:
        self.skip_trivia()
        start = self.pos
        self.expect_char("{")
        fields: list[Field] = []
        seen: set[str] = set()
        while True:
            if self.peek() == "}":
                self.pos += 1
                break
            name = self.read_ident()
            if name in _KEYWORDS:
                raise self.error(f"keyword cannot be bare field name: {name}")
            if name in seen:
                raise self.error(f"duplicate field {name!r}")
            seen.add(name)
            self.expect_char("=")
            quote, raw = self.string_token()
            fields.append((name, quote, raw))
            sep = self.peek()
            if sep in (",", ";"):
                self.pos += 1
                continue
            if sep == "}":
                self.pos += 1
                break
            raise self.error("expected field separator or '}'")
        if not field_value(fields, "src").strip():
            raise self.error("missing or empty src")
        return fields, self.text[start : self.pos]

    def table_body(self) -> list[Entry]:
        self.expect_char("{")
        entries: list[Entry] = []
        while True:
            if self.peek() == "}":
                self.pos += 1
                return entries
            if self.peek() != "{":
                raise self.error("list item must be a table constructor")
            entries.append(self.entry())
            sep = self.peek()
            if sep in (",", ";"):
                self.pos += 1
                continue
            if sep == "}":
                self.pos += 1
                return entries
            raise self.error("expected entry separator or '}'")


def parse_table(lua: str) -> list[Entry]:
    """完整解析 ``local p = {} p.list = {...} return p``，不支持或不完整抛 ValueError。"""
    if not isinstance(lua, str):
        raise TypeError("lua table source must be str")
    parser = _Parser(lua)
    parser.expect_ident("local")
    name = parser.read_ident()
    if name in _KEYWORDS:
        raise parser.error(f"invalid local name {name!r}")
    parser.expect_char("=")
    parser.expect_char("{")
    parser.expect_char("}")
    parser.skip_semicolon()
    parser.expect_ident(name)
    parser.expect_char(".")
    parser.expect_ident("list")
    parser.expect_char("=")
    entries = parser.table_body()
    parser.skip_semicolon()
    parser.expect_ident("return")
    parser.expect_ident(name)
    parser.skip_semicolon()
    parser.skip_trivia()
    if parser.pos != parser.n:
        raise parser.error("unexpected trailing content after return")
    return entries
