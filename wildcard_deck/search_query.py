"""カード検索・LoRA絞り込み用のクエリ解析と照合（GUI 非依存）。

サポート構文:
- AND: ``&`` / ``＆`` / ``&&`` / 半角・全角スペース（ANDモード時）/ 大文字 ``AND``
- OR:  ``|`` / ``｜`` / ``||`` / 大文字 ``OR``
- 除外: 先頭 ``-`` または ``!``（語中のハイフン ``t-shirt`` 等は通常文字）
- フレーズ: ``"..."``
- 括弧: ``(...)``
- 項目指定: ``lora:`` / ``name:`` (``file:``) / ``tag:`` / ``folder:`` (``dir:``) / ``body:`` (``text:``)
- 状態指定: ``has:thumb`` / ``has:lora`` / ``is:fav`` / ``is:natural`` / ``is:tags``（先頭 ``-`` で否定可）
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Callable

from .models import WildcardEntry

_SCOPE_VALUES = ("all", "name", "body", "tag", "lora")
_MODE_VALUES = ("and", "or", "regex")
_THUMB_FILTER_VALUES = ("all", "with", "without")
_FORMAT_FILTER_VALUES = ("all", "natural", "tags")

_FIELD_PREFIXES = {
    "lora": "lora",
    "name": "name",
    "file": "name",
    "tag": "tag",
    "folder": "folder",
    "dir": "folder",
    "body": "body",
    "text": "body",
}

_STATE_PREFIXES = {
    "has:thumb": ("has_thumb", True),
    "has:thumbnail": ("has_thumb", True),
    "has:lora": ("has_lora", True),
    "is:fav": ("is_fav", True),
    "is:favorite": ("is_fav", True),
    "is:natural": ("is_natural", True),
    "is:tags": ("is_natural", False),
    "is:tag": ("is_natural", False),
}

_ASCII_WORD_CHAR_RE = re.compile(r"[A-Za-z0-9_]")


@dataclass(slots=True)
class SearchOptions:
    """検索バー横の「検索オプション」メニューで切り替える検索条件。"""

    scope: str = "all"          # all / name / body / tag / lora
    mode: str = "and"           # and / or / regex
    whole_word: bool = False
    thumbnail_filter: str = "all"  # all / with / without
    favorites_only: bool = False
    format_filter: str = "all"  # all / natural / tags
    search_all_folders: bool = False

    def active_count(self) -> int:
        count = 0
        if self.scope != "all":
            count += 1
        if self.mode != "and":
            count += 1
        if self.whole_word:
            count += 1
        if self.thumbnail_filter != "all":
            count += 1
        if self.favorites_only:
            count += 1
        if self.format_filter != "all":
            count += 1
        if self.search_all_folders:
            count += 1
        return count

    def is_default(self) -> bool:
        return self.active_count() == 0

    def reset(self) -> None:
        self.scope = "all"
        self.mode = "and"
        self.whole_word = False
        self.thumbnail_filter = "all"
        self.favorites_only = False
        self.format_filter = "all"
        self.search_all_folders = False


def extract_body_search_text(entry: WildcardEntry, search_text: str) -> str:
    """エントリの本文領域のみを小文字テキストで返す。

    サマリー読込時（``entry.content == ""``）は ``search_text``
    （``rel_path + " " + content + " " + custom_tags + " " + lora_names``）
    から先頭 ``rel_path`` と末尾のタグ／LoRA 列を剥がして本文だけを抽出する。
    """
    if entry.content:
        return entry.content.lower()
    raw = (search_text or "").lower()
    if not raw:
        return ""
    rel_prefix = (entry.rel_path or "").lower()
    if rel_prefix:
        if raw == rel_prefix:
            return ""
        if raw.startswith(rel_prefix + " "):
            raw = raw[len(rel_prefix) + 1:]
        elif raw.startswith(rel_prefix):
            raw = raw[len(rel_prefix):].lstrip()
    lora_suffix = " ".join(entry.lora_names).lower()
    tag_suffix = " ".join(entry.custom_tags).lower()
    if lora_suffix:
        if raw == lora_suffix:
            return ""
        if raw.endswith(" " + lora_suffix):
            raw = raw[: -(len(lora_suffix) + 1)]
    elif raw.endswith(" "):
        raw = raw[:-1]
    if tag_suffix:
        if raw == tag_suffix:
            return ""
        if raw.endswith(" " + tag_suffix):
            raw = raw[: -(len(tag_suffix) + 1)]
    elif raw.endswith(" "):
        raw = raw[:-1]
    return raw.strip()


def _make_text_matcher(term: str, *, whole_word: bool) -> Callable[[str], bool]:
    lowered = term.lower()
    if not lowered:
        return lambda _text: True
    if not whole_word:
        return lambda text, needle=lowered: needle in text
    left = r"(?<![A-Za-z0-9_])" if _ASCII_WORD_CHAR_RE.match(lowered[0]) else ""
    right = r"(?![A-Za-z0-9_])" if _ASCII_WORD_CHAR_RE.match(lowered[-1]) else ""
    if not left and not right:
        return lambda text, needle=lowered: needle in text
    pattern = re.compile(f"{left}{re.escape(lowered)}{right}", re.IGNORECASE)
    return lambda text, pat=pattern: pat.search(text) is not None


def _entry_scope_text(
    entry: WildcardEntry,
    search_text: str,
    scope: str,
    cache: dict[str, str],
) -> str:
    cached = cache.get(scope)
    if cached is not None:
        return cached
    if scope == "name":
        val = f"{entry.name} {entry.stem}".lower()
    elif scope == "tag":
        val = " ".join(entry.custom_tags).lower()
    elif scope == "lora":
        val = " ".join(entry.lora_names).lower()
    elif scope == "folder":
        val = (entry.folder or "").lower()
    elif scope == "body":
        val = extract_body_search_text(entry, search_text)
    else:
        val = search_text if search_text else entry.search_text
        if val and not val.islower():
            val = val.lower()
    cache[scope] = val
    return val


@dataclass(frozen=True, slots=True)
class _Token:
    kind: str   # AND | OR | LPAREN | RPAREN | TERM
    value: str = ""
    negated: bool = False
    quoted: bool = False


def _tokenize(raw: str) -> list[_Token]:
    tokens: list[_Token] = []
    n = len(raw)
    i = 0
    while i < n:
        ch = raw[i]
        # 半角・全角スペース
        if ch.isspace() or ch == "\u3000":
            i += 1
            continue
        # AND 演算子: &, ＆, &&
        if ch in ("&", "＆"):
            if i + 1 < n and raw[i + 1] in ("&", "＆"):
                i += 2
            else:
                i += 1
            tokens.append(_Token("AND", "&"))
            continue
        # OR 演算子: |, ｜, ||
        if ch in ("|", "｜"):
            if i + 1 < n and raw[i + 1] in ("|", "｜"):
                i += 2
            else:
                i += 1
            tokens.append(_Token("OR", "|"))
            continue
        if ch == "(":
            tokens.append(_Token("LPAREN", "("))
            i += 1
            continue
        if ch == ")":
            tokens.append(_Token("RPAREN", ")"))
            i += 1
            continue

        # 否定接頭辞（直後が非空白かつ演算子・括弧でないときのみ否定として扱う）
        negated = False
        if ch in ("-", "!"):
            if i + 1 < n and not (raw[i + 1].isspace() or raw[i + 1] in "\u3000&＆|｜()"):
                negated = True
                i += 1
                ch = raw[i]
            else:
                tokens.append(_Token("TERM", ch, negated=False, quoted=False))
                i += 1
                continue

        # ダブルクォートフレーズ
        if ch == '"':
            i += 1
            buf: list[str] = []
            while i < n:
                c = raw[i]
                if c == "\\" and i + 1 < n and raw[i + 1] in ('"', "\\"):
                    buf.append(raw[i + 1])
                    i += 2
                    continue
                if c == '"':
                    i += 1
                    break
                buf.append(c)
                i += 1
            phrase = "".join(buf)
            if phrase:
                tokens.append(_Token("TERM", phrase, negated=negated, quoted=True))
            elif negated:
                tokens.append(_Token("TERM", "-", negated=False, quoted=False))
            continue

        # 通常トークン（語中のハイフンはそのまま保持。prefix:"phrase" にも対応）
        buf = []
        quoted_any = False
        while i < n:
            c = raw[i]
            if c.isspace() or c in "\u3000&＆|｜()":
                break
            if c == '"':
                quoted_any = True
                i += 1
                while i < n:
                    qc = raw[i]
                    if qc == "\\" and i + 1 < n and raw[i + 1] in ('"', "\\"):
                        buf.append(raw[i + 1])
                        i += 2
                        continue
                    if qc == '"':
                        i += 1
                        break
                    buf.append(qc)
                    i += 1
                continue
            buf.append(c)
            i += 1
        word = "".join(buf)
        if not word:
            continue
        if not negated and not quoted_any and word == "AND":
            tokens.append(_Token("AND", "AND"))
        elif not negated and not quoted_any and word == "OR":
            tokens.append(_Token("OR", "OR"))
        else:
            tokens.append(_Token("TERM", word, negated=negated, quoted=quoted_any))
    return tokens


_Predicate = Callable[[WildcardEntry, str, bool, Callable[[], bool] | None, dict[str, str]], bool]


def _make_term_predicate(
    token: _Token,
    *,
    default_scope: str,
    whole_word: bool,
) -> _Predicate:
    value = token.value
    negated = token.negated

    # 状態指定（has:thumb / is:fav 等）はクォート無しのときだけ解釈する
    if not token.quoted:
        lower_val = value.lower()
        state_spec = _STATE_PREFIXES.get(lower_val)
        if state_spec is not None:
            kind, expected = state_spec

            def _state_pred(
                entry: WildcardEntry,
                _st: str,
                is_favorite: bool,
                is_natural_fn: Callable[[], bool] | None,
                _cache: dict[str, str],
                *,
                _kind: str = kind,
                _expected: bool = expected,
                _neg: bool = negated,
            ) -> bool:
                if _kind == "has_thumb":
                    matched = bool(entry.has_thumbnail)
                elif _kind == "has_lora":
                    matched = bool(entry.lora_names)
                elif _kind == "is_fav":
                    matched = bool(is_favorite)
                else:
                    matched = bool(is_natural_fn()) if is_natural_fn is not None else False
                result = matched == _expected
                return (not result) if _neg else result

            return _state_pred

    # 項目指定プレフィックス（lora: / name: / tag: / folder: / body:）
    target_scope = default_scope
    needle = value
    if not token.quoted and ":" in value:
        prefix, rest = value.split(":", 1)
        mapped = _FIELD_PREFIXES.get(prefix.lower())
        if mapped is not None and rest:
            target_scope = mapped
            needle = rest

    matcher = _make_text_matcher(needle, whole_word=whole_word)

    def _text_pred(
        entry: WildcardEntry,
        search_text: str,
        _is_fav: bool,
        _is_nat: Callable[[], bool] | None,
        cache: dict[str, str],
        *,
        _scope: str = target_scope,
        _matcher: Callable[[str], bool] = matcher,
        _neg: bool = negated,
    ) -> bool:
        hay = _entry_scope_text(entry, search_text, _scope, cache)
        matched = _matcher(hay)
        return (not matched) if _neg else matched

    return _text_pred


def _combine_and(preds: list[_Predicate]) -> _Predicate:
    if len(preds) == 1:
        return preds[0]

    def _and_pred(entry, search_text, is_fav, is_nat, cache) -> bool:
        for pred in preds:
            if not pred(entry, search_text, is_fav, is_nat, cache):
                return False
        return True

    return _and_pred


def _combine_or(preds: list[_Predicate]) -> _Predicate:
    if len(preds) == 1:
        return preds[0]

    def _or_pred(entry, search_text, is_fav, is_nat, cache) -> bool:
        for pred in preds:
            if pred(entry, search_text, is_fav, is_nat, cache):
                return True
        return False

    return _or_pred


def _negate_pred(pred: _Predicate) -> _Predicate:
    def _not_pred(entry, search_text, is_fav, is_nat, cache) -> bool:
        return not pred(entry, search_text, is_fav, is_nat, cache)

    return _not_pred


class _ExprParser:
    def __init__(self, tokens: list[_Token], *, mode: str, make_pred: Callable[[_Token], object]):
        self.tokens = tokens
        self.pos = 0
        self.mode = mode
        self.make_pred = make_pred

    def _peek(self) -> _Token | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _advance(self) -> _Token:
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def parse(self):
        parts: list[tuple[object, bool]] = []
        while self.pos < len(self.tokens):
            expr = self._parse_or()
            if expr is not None:
                parts.append(expr)
            elif self.pos < len(self.tokens):
                # 余剰の閉じ括弧や演算子を読み飛ばす
                self._advance()
        if not parts:
            return None
        return self._join_sequence(parts)

    def _parse_or(self):
        if self.mode == "or":
            return self._parse_or_mode_group()
        branches: list[object] = []
        first = self._parse_and()
        if first is not None:
            branches.append(first)
        while True:
            tok = self._peek()
            if tok is None or tok.kind == "RPAREN":
                break
            if tok.kind == "OR":
                self._advance()
                nxt = self._parse_and()
                if nxt is not None:
                    branches.append(nxt)
                continue
            break
        if not branches:
            return None
        return ("or", branches) if len(branches) > 1 else branches[0]

    def _parse_and(self):
        items: list[object] = []
        while True:
            tok = self._peek()
            if tok is None or tok.kind in ("OR", "RPAREN"):
                break
            if tok.kind == "AND":
                self._advance()
                continue
            item = self._parse_primary()
            if item is not None:
                items.append(item)
        if not items:
            return None
        return ("and", items) if len(items) > 1 else items[0]

    def _parse_or_mode_group(self):
        """OR モード: 暗黙結合は OR、明示 AND は密結合、裸の `-語` は全体への AND 除外制約。"""
        or_branches: list[object] = []
        and_constraints: list[object] = []

        while True:
            tok = self._peek()
            if tok is None or tok.kind == "RPAREN":
                break
            explicit_or = False
            while tok is not None and tok.kind in ("OR", "AND"):
                if tok.kind == "OR":
                    explicit_or = True
                self._advance()
                tok = self._peek()
            if tok is None or tok.kind == "RPAREN":
                break

            is_bare_neg = (tok.kind == "TERM" and tok.negated)
            item = self._parse_primary()
            if item is None:
                continue

            # 明示 AND が続く場合は 1 つの AND 節としてまとめる
            chain = [item]
            while True:
                nxt = self._peek()
                if nxt is not None and nxt.kind == "AND":
                    self._advance()
                    rhs = self._parse_primary()
                    if rhs is not None:
                        chain.append(rhs)
                    continue
                break

            if len(chain) > 1:
                or_branches.append(("and", chain))
            elif is_bare_neg and not explicit_or:
                and_constraints.append(item)
            else:
                or_branches.append(item)

        if not or_branches and not and_constraints:
            return None
        result: object | None = None
        if or_branches:
            result = ("or", or_branches) if len(or_branches) > 1 else or_branches[0]
        if and_constraints:
            if result is not None:
                return ("and", [result, *and_constraints])
            return ("and", and_constraints) if len(and_constraints) > 1 else and_constraints[0]
        return result

    def _parse_primary(self):
        tok = self._peek()
        if tok is None:
            return None
        if tok.kind == "LPAREN":
            self._advance()
            inner = self._parse_or()
            if self._peek() is not None and self._peek().kind == "RPAREN":
                self._advance()
            return inner
        if tok.kind == "TERM":
            self._advance()
            return ("leaf", self.make_pred(tok))
        self._advance()
        return None

    def _join_sequence(self, parts: list[object]):
        if len(parts) == 1:
            return parts[0]
        return ("or" if self.mode == "or" else "and", parts)


def _compile_ast_entry(node) -> _Predicate | None:
    if node is None:
        return None
    kind, payload = node
    if kind == "leaf":
        return payload
    compiled = [p for p in (_compile_ast_entry(child) for child in payload) if p is not None]
    if not compiled:
        return None
    if kind == "and":
        return _combine_and(compiled)
    return _combine_or(compiled)


def _compile_ast_simple(node) -> Callable[[str], bool] | None:
    if node is None:
        return None
    kind, payload = node
    if kind == "leaf":
        return payload
    compiled = [p for p in (_compile_ast_simple(child) for child in payload) if p is not None]
    if not compiled:
        return None
    if kind == "and":
        if len(compiled) == 1:
            return compiled[0]
        return lambda text, ps=compiled: all(p(text) for p in ps)
    if len(compiled) == 1:
        return compiled[0]
    return lambda text, ps=compiled: any(p(text) for p in ps)


@dataclass(frozen=True, slots=True)
class CompiledSearchQuery:
    """事前コンパイル済みのカード検索クエリ。"""

    is_empty: bool = True
    error: str = ""
    _predicate: _Predicate | None = None

    def matches(
        self,
        entry: WildcardEntry,
        search_text: str,
        *,
        is_favorite: bool = False,
        is_natural_fn: Callable[[], bool] | None = None,
    ) -> bool:
        if self.is_empty:
            return True
        if self._predicate is None:
            return False
        cache: dict[str, str] = {}
        return self._predicate(entry, search_text, is_favorite, is_natural_fn, cache)


@dataclass(frozen=True, slots=True)
class CompiledSimpleQuery:
    """単一文字列リスト（LoRA名フィルタ等）向けの事前コンパイル済みクエリ。"""

    is_empty: bool = True
    _matcher: Callable[[str], bool] | None = None

    def matches(self, text: str) -> bool:
        if self.is_empty or self._matcher is None:
            return True
        return self._matcher((text or "").lower())


def compile_search_query(
    raw_query: str,
    options: SearchOptions | None = None,
) -> CompiledSearchQuery:
    """検索欄の文字列と ``SearchOptions`` を事前コンパイルする。"""
    opts = options if options is not None else SearchOptions()
    raw = (raw_query or "").strip()
    if not raw:
        return CompiledSearchQuery(is_empty=True)

    scope = opts.scope if opts.scope in _SCOPE_VALUES else "all"
    mode = opts.mode if opts.mode in _MODE_VALUES else "and"

    if mode == "regex":
        try:
            pattern = re.compile(raw, re.IGNORECASE)
        except re.error as exc:
            return CompiledSearchQuery(is_empty=False, error=str(exc), _predicate=None)

        def _regex_pred(
            entry: WildcardEntry,
            search_text: str,
            _is_fav: bool,
            _is_nat: Callable[[], bool] | None,
            cache: dict[str, str],
            *,
            _scope: str = scope,
            _pat: re.Pattern[str] = pattern,
        ) -> bool:
            hay = _entry_scope_text(entry, search_text, _scope, cache)
            return _pat.search(hay) is not None

        return CompiledSearchQuery(is_empty=False, _predicate=_regex_pred)

    tokens = _tokenize(raw)
    if not tokens:
        return CompiledSearchQuery(is_empty=True)

    parser = _ExprParser(
        tokens,
        mode=mode,
        make_pred=lambda tok: _make_term_predicate(
            tok,
            default_scope=scope,
            whole_word=bool(opts.whole_word),
        ),
    )
    ast_node = parser.parse()
    pred = _compile_ast_entry(ast_node)
    if pred is None:
        return CompiledSearchQuery(is_empty=True)
    return CompiledSearchQuery(is_empty=False, _predicate=pred)


def compile_simple_text_query(raw_query: str) -> CompiledSimpleQuery:
    """単一文字列リスト向けの ``&`` / スペース AND / ``|`` / ``-除外`` クエリをコンパイルする。"""
    raw = (raw_query or "").strip()
    if not raw:
        return CompiledSimpleQuery(is_empty=True)
    tokens = _tokenize(raw)
    if not tokens:
        return CompiledSimpleQuery(is_empty=True)

    def _make_simple(tok: _Token) -> Callable[[str], bool]:
        needle = tok.value.lower()
        if tok.negated:
            return lambda text, n=needle: n not in text
        return lambda text, n=needle: n in text

    parser = _ExprParser(tokens, mode="and", make_pred=_make_simple)
    matcher = _compile_ast_simple(parser.parse())
    if matcher is None:
        return CompiledSimpleQuery(is_empty=True)
    return CompiledSimpleQuery(is_empty=False, _matcher=matcher)
