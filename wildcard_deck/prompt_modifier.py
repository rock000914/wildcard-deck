"""自然文プロンプト専用のアングル・表情変更モジュール。

元本文（``.txt`` ファイルやエディタ内容）は一切書き換えず、コピー出力時のみ
自然文行に対してアングルと表情のフレーズを調整する。Danbooru タグ形式の行や
カード、日本語テキスト、空行は一切変更せずそのまま通過させる。
"""

from __future__ import annotations

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class AnglePreset:
    key: str
    label: str
    phrase: str


@dataclass(frozen=True)
class ExpressionPreset:
    key: str
    label: str
    phrase: str
    eyes_only_phrase: str = ""
    uses_closed_mouth: bool = False
    oral_caution: bool = False


@dataclass(frozen=True)
class ModifyResult:
    text: str
    applied_lines: int
    total_nonempty_lines: int
    skipped_non_natural: int
    warnings: tuple[str, ...] = ()


ORAL_GUARD_WARNING = "口元を使う行為を含むため目元のみ調整"

ANGLE_PRESETS: tuple[AnglePreset, ...] = (
    AnglePreset("original", "元のまま", ""),
    AnglePreset("front", "正面・アイレベル", "Eye-level front view"),
    AnglePreset("low_angle", "ローアングル（見上げ）", "Low-angle view looking up"),
    AnglePreset("high_angle", "ハイアングル（見下ろし）", "High-angle view looking down"),
    AnglePreset("top_down", "真上俯瞰", "Top-down overhead view looking straight down"),
    AnglePreset("side", "側面・横から", "Side profile view from the side"),
    AnglePreset("three_quarter", "斜め・3/4", "Three-quarter angle view from the side-front"),
    AnglePreset("from_behind", "背後・後ろから", "Rear view from behind"),
    AnglePreset("pov", "一人称 POV", "First-person POV view"),
    AnglePreset("dutch_angle", "ダッチアングル", "Dynamic Dutch angle view with a tilted camera"),
)

ANGLE_PRESET_MAP: dict[str, AnglePreset] = {p.key: p for p in ANGLE_PRESETS}

EXPRESSION_PRESETS: tuple[ExpressionPreset, ...] = (
    ExpressionPreset("original", "元のまま", ""),
    ExpressionPreset(
        "gentle_smile",
        "微笑み・穏やか",
        "a gentle closed-mouth smile and soft eyes",
        eyes_only_phrase="soft gentle eyes and flushed cheeks",
        uses_closed_mouth=True,
    ),
    ExpressionPreset(
        "bright_smile",
        "笑顔・楽しそう",
        "a bright open-mouth smile and cheerful eyes",
        eyes_only_phrase="bright cheerful eyes and flushed cheeks",
        oral_caution=True,
    ),
    ExpressionPreset(
        "shy_blush",
        "照れ・赤面",
        "deeply flushed cheeks, shy averted eyes, and slightly parted lips",
        eyes_only_phrase="deeply flushed cheeks and shy averted eyes",
        oral_caution=True,
    ),
    ExpressionPreset(
        "troubled",
        "困り顔・我慢",
        "furrowed brows, glistening eyes, and a tense enduring expression",
        eyes_only_phrase="furrowed brows, glistening eyes, and a tense enduring gaze",
    ),
    ExpressionPreset(
        "dazed_ecstasy",
        "蕩け顔・うっとり",
        "heavy-lidded dazed eyes, heavily flushed cheeks, and a melted ecstatic expression",
        eyes_only_phrase="heavy-lidded dazed eyes and heavily flushed cheeks",
    ),
    ExpressionPreset(
        "ahegao",
        "アヘ顔・絶頂",
        "rolled-up tearful eyes, heavily flushed cheeks, an open gasping mouth, and drool at the corner of her lips",
        eyes_only_phrase="rolled-up tearful eyes and heavily flushed cheeks",
        oral_caution=True,
    ),
    ExpressionPreset(
        "teary",
        "涙目・泣き顔",
        "teary shimmering eyes, trembling brows, and a crying expression",
        eyes_only_phrase="teary shimmering eyes and trembling brows",
    ),
    ExpressionPreset(
        "surprised",
        "驚き・見開き",
        "wide surprised eyes, raised brows, and a startled parted mouth",
        eyes_only_phrase="wide surprised eyes and raised brows",
        oral_caution=True,
    ),
    ExpressionPreset(
        "angry",
        "怒り・睨み",
        "sharp glaring eyes, knitted brows, and an angry scowl",
        eyes_only_phrase="sharp glaring eyes and knitted brows",
        uses_closed_mouth=True,
    ),
    ExpressionPreset(
        "seductive",
        "誘惑・挑発",
        "half-lidded seductive eyes, a faint smirk, and a teasing gaze",
        eyes_only_phrase="half-lidded seductive eyes and a teasing gaze",
        uses_closed_mouth=True,
    ),
    ExpressionPreset(
        "expressionless",
        "無表情・クール",
        "blank emotionless eyes and a calm expressionless face",
        eyes_only_phrase="blank emotionless eyes",
        uses_closed_mouth=True,
    ),
)

EXPRESSION_PRESET_MAP: dict[str, ExpressionPreset] = {p.key: p for p in EXPRESSION_PRESETS}

# ---------------------------------------------------------------------------
# 自然文判定用パターン・機能語集合
# ---------------------------------------------------------------------------

_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]")
_LEADING_MODEL_TAG_RE = re.compile(
    r"^(?:\s*<(?:lora|lyco):[^>]+>\s*(?:,\s*)?)+",
    re.IGNORECASE,
)
_MODEL_TAG_RE = re.compile(r"<(?:lora|lyco):[^>]+>", re.IGNORECASE)
_WILDCARD_DUNDER_RE = re.compile(r"__[^\s_][^_]*__")
_WILDCARD_BRACE_RE = re.compile(r"\{[^{}]+\}")
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_VERSION_OR_DECIMAL_RE = re.compile(r"\bv?\d+\.\d+\b", re.IGNORECASE)
_WORD_RE = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")
_SENTENCE_BOUNDARY_RE = re.compile(r"[.?]\s+[A-Z]")
_DANBOORU_BREAK_RE = re.compile(r"\bBREAK\b")

_ARTICLES = frozenset({"a", "an", "the"})
_PRONOUNS = frozenset({"she", "he", "her", "his", "their", "they", "herself", "himself", "them", "its"})
_AUX_VERBS = frozenset({
    "is", "are", "was", "were", "has", "have", "had", "does", "do", "can", "will",
    "sits", "lies", "stands", "kneels", "leans", "presses", "grips", "holds", "looks",
    "faces", "fills", "sprawls", "drips", "slides", "squeezes", "pokes", "clings",
    "shows", "pulls", "works", "joins", "deepthroats", "sucks", "rests", "pushes",
    "turns", "raises", "spreads", "wraps", "reaches", "arches", "gazes", "stares",
    "tilts", "bends", "straddles", "rides", "opens", "closes", "keeps", "stays",
    "drops", "falls", "lifts", "grabs", "catches", "moves", "shakes", "trembles",
    "hangs", "runs", "rises", "curves", "twists", "stretches", "catches",
})
_CONJUNCTIONS = frozenset({
    "while", "as", "and", "where", "that", "which", "who", "because", "although",
    "so", "until", "without", "when", "before", "after",
})
_ALL_OTHER_FUNC = _PRONOUNS | _AUX_VERBS | _CONJUNCTIONS


def _strip_noise_for_detection(text: str) -> str:
    cleaned = _MODEL_TAG_RE.sub(" ", text)
    cleaned = _WILDCARD_DUNDER_RE.sub(" ", cleaned)
    cleaned = _WILDCARD_BRACE_RE.sub(" ", cleaned)
    cleaned = _URL_RE.sub(" ", cleaned)
    cleaned = _VERSION_OR_DECIMAL_RE.sub(" ", cleaned)
    return cleaned.strip()


def _split_leading_model_tags(line: str) -> tuple[str, str]:
    """行頭で連続する <lora:...> / <lyco:...>（直後のカンマ・空白含む）を分離する。"""
    match = _LEADING_MODEL_TAG_RE.match(line)
    if not match:
        return "", line
    return match.group(0), line[match.end():]


def is_natural_sentence_line(line: str) -> bool:
    """本文テキストのみから英語の自然文行かどうかを判定する。

    フォルダ名やパス名は一切参照しない。Danbooru タグ列（冠詞入り作品名や
    末尾ピリオド混入タグ列、`BREAK` 含む列、日本語テキスト等）は False を返す。
    """
    if not line or not line.strip():
        return False
    if _CJK_RE.search(line):
        return False

    cleaned = _strip_noise_for_detection(line)
    if not cleaned:
        return False

    words = _WORD_RE.findall(cleaned)
    word_count = len(words)
    if word_count < 10:
        return False

    segments = [seg.strip() for seg in cleaned.split(",") if seg.strip()]
    if not segments:
        return False
    avg_words_per_seg = word_count / len(segments)
    comma_ratio = cleaned.count(",") / word_count

    # BREAK 区切りの短いタグ列は除外する
    if _DANBOORU_BREAK_RE.search(cleaned) and avg_words_per_seg < 4.5:
        return False

    lower_words = [w.lower() for w in words]
    word_set = set(lower_words)
    has_article = bool(word_set & _ARTICLES)
    other_classes = (
        int(bool(word_set & _PRONOUNS))
        + int(bool(word_set & _AUX_VERBS))
        + int(bool(word_set & _CONJUNCTIONS))
    )
    other_func_count = sum(1 for w in lower_words if w in _ALL_OTHER_FUNC)

    # 文末判定: '!' 単独は 'bocchi the rock!' 等の作品名誤爆を防ぐため使わない
    stripped_end = cleaned.rstrip()
    has_sentence_punct = stripped_end.endswith((".", "?")) or bool(_SENTENCE_BOUNDARY_RE.search(cleaned))

    # 通常ルート: 10語以上 + 文末ピリオド/疑問符または複数文境界 + カンマ要素平均語数 >= 3.5 + 複数機能語
    if has_sentence_punct and avg_words_per_seg >= 3.5:
        if has_article and other_classes >= 2:
            return True
        if other_classes >= 1 and other_func_count >= 3 and avg_words_per_seg >= 4.5:
            return True

    # ピリオド省略1文ルート: 15語以上 + 低カンマ比率 + 高平均語数 + 冠詞・複数機能語
    if (
        word_count >= 15
        and comma_ratio <= 0.08
        and avg_words_per_seg >= 6.0
        and has_article
        and other_classes >= 2
    ):
        return True

    return False


# ---------------------------------------------------------------------------
# ワイルドカード記法 (__xxx__, {a|b}) の退避・復元
# ---------------------------------------------------------------------------

_PLACEHOLDER_TOKEN_RE = re.compile(r"__[^\s_][^_]*__|\{[^{}]+\}")


def _protect_wildcards(text: str) -> tuple[str, dict[str, str]]:
    tokens: dict[str, str] = {}

    def _repl(match: re.Match[str]) -> str:
        # 英字を含めないことで自然文判定や大文字小文字変換の影響を受けにくくする
        key = f"\u00a7{len(tokens)}\u00a7"
        tokens[key] = match.group(0)
        return key

    return _PLACEHOLDER_TOKEN_RE.sub(_repl, text), tokens


def _restore_wildcards(text: str, tokens: dict[str, str]) -> str:
    if not tokens:
        return text
    result = text
    for key, original in tokens.items():
        result = result.replace(key, original)
    return result


# ---------------------------------------------------------------------------
# アングル変換
# ---------------------------------------------------------------------------

_VIEW_PHRASE_BODY = (
    r"(?:from\s+(?:a\s+|an\s+|the\s+)?)?"
    r"(?:"
    r"high-angle|low-angle|top-down|overhead|bird's-eye|worm's-eye|eye-level|"
    r"front|frontal|side-profile|side|profile|rear|back|behind|"
    r"three-quarter|3/4|first-person\s+pov|pov|dutch(?:\s+angle)?|"
    r"close-up|medium|wide(?:-angle)?|full-body|over-the-shoulder|upskirt|under-angle"
    r")"
    r"(?:\s+(?:front|rear|side|overhead|angle|profile))*"
    r"\s+(?:view|shot|angle|perspective|pov|framing|camera(?:\s+angle)?)"
    r"(?:\s+(?:"
    r"looking\s+(?:straight\s+down|down\s+diagonally|up\s+diagonally|down|up|diagonally)"
    r"|from\s+(?:the\s+)?(?:side-front|side|front|behind|above|below|outside|inside|left|right|rear|overhead|an?\s+[\w-]+(?:\s+angle)?)"
    r"|at\s+(?:eye|sitting|standing|waist|chest|hip|knee|floor|ground|low|high)\s+(?:level|height)"
    r"|with\s+a\s+tilted\s+camera"
    r"))*"
)

_VIEWED_FROM_BODY = (
    r"(?:viewed|seen|shot|framed|captured)\s+from\s+"
    r"(?:(?:the\s+)?(?:front|side|behind|above|below|outside|inside|left|right|rear|overhead|"
    r"a\s+low\s+angle|a\s+high\s+angle|an?\s+[\w-]+\s+angle))"
    r"(?:\s+(?:"
    r"at\s+(?:eye|sitting|standing|waist|chest|hip|knee|floor|ground)\s+(?:level|height)"
    r"|looking\s+(?:straight\s+down|down\s+diagonally|up\s+diagonally|down|up|diagonally)"
    r"))*"
)

_FROM_POV_BODY = (
    r"from\s+(?:a\s+|an\s+)?first-person\s+pov"
    r"(?:\s+looking\s+(?:straight\s+down|down\s+diagonally|up\s+diagonally|down|up|diagonally))?"
)

_LEADING_ANGLE_RE = re.compile(
    rf"^(?P<angle>{_VIEWED_FROM_BODY}|{_FROM_POV_BODY}|{_VIEW_PHRASE_BODY})",
    re.IGNORECASE,
)

_FOLLOWING_PREP_RE = re.compile(
    r"^(?:at|of|through|in|into|on|toward|towards|across|showing|capturing|framing)\b",
    re.IGNORECASE,
)
_KEEP_UPPER_PREFIXES = ("POV", "I ", "I'", "I,", "I.")


def _lowercase_leading_char(text: str) -> str:
    if not text:
        return text
    for prefix in _KEEP_UPPER_PREFIXES:
        if text.startswith(prefix):
            return text
    if len(text) >= 2 and text[0].isupper() and text[1].islower():
        return text[0].lower() + text[1:]
    return text


def _apply_angle_to_body(body: str, preset: AnglePreset) -> str:
    if not preset.phrase:
        return body

    match = _LEADING_ANGLE_RE.match(body)
    if match:
        rest = body[match.end():]
        # 置換後の句末尾と後続の先頭前置詞の重複を避ける
        rest_l = rest.lstrip()
        if rest_l.startswith(","):
            return f"{preset.phrase}{rest}"
        if not rest_l:
            return preset.phrase
        lower_phrase = preset.phrase.lower()
        for dup in ("from behind", "from the side", "looking down", "looking up", "with a tilted camera"):
            if lower_phrase.endswith(dup) and rest_l.lower().startswith(dup):
                rest_l = rest_l[len(dup):].lstrip()
                if rest_l.startswith(","):
                    return f"{preset.phrase}{rest_l}"
        if not rest_l:
            return preset.phrase
        if _FOLLOWING_PREP_RE.match(rest_l):
            return f"{preset.phrase} {rest_l}"
        return f"{preset.phrase}, {rest_l}"

    return f"{preset.phrase}, {_lowercase_leading_char(body)}"


# ---------------------------------------------------------------------------
# 表情変換（女の子側優先・口腔行為ガード）
# ---------------------------------------------------------------------------

_ORAL_ACT_RE = re.compile(
    r"\b(fellatio|deepthroat\w*|blowjob|oral|suck(?:s|ing)|lick(?:s|ing)|kiss(?:es|ing)?|tongue out)\b",
    re.IGNORECASE,
)

_MALE_OR_MONSTER_RE = re.compile(
    r"\b(?:man|men|boy|boys|male|males|goblin|goblins|orc|orcs|monster|monsters|demon|demons|guy|guys|he|his|him)\b",
    re.IGNORECASE,
)
_FEMALE_RE = re.compile(
    r"\b(?:girl|girls|woman|women|female|she|her|herself)\b",
    re.IGNORECASE,
)

# 表情句と誤認したくない体位・物体語
_NON_EXPR_OBJECT_RE = re.compile(
    r"\b(?:shaft|penis|cock|dick|pussy|thigh|thighs|breast|breasts|nipple|nipples|"
    r"hand|hands|finger|fingers|arm|arms|leg|legs|pillow|glass|sheet|sheets|bed|"
    r"wall|floor|sweater|clothes|fabric|navel|cum|semen|vibrator|panties|skirt|shirt)\b",
    re.IGNORECASE,
)

_EXPR_CORE_WORDS_RE = re.compile(
    r"\b(?:eyes?|brows?|cheeks?|smile|smiling|smirk|smirking|grin|grinning|frown|frowning|"
    r"scowl|scowling|pout|pouting|glare|glaring|snarl|snarling|blush|blushing|flushed|"
    r"expression|expressionless|moan|moaning|gasp|gasping|cry|crying|teary|tears|"
    r"mouth|lips?|tongue|drool|drooling|gaze|ahegao|ecstatic|dazed|exhausted|defeated)\b",
    re.IGNORECASE,
)
_MOUTH_ONLY_RE = re.compile(r"\b(?:mouth|lips?|tongue|drool|drooling)\b", re.IGNORECASE)
_EYE_OR_FACE_RE = re.compile(r"\b(?:eyes?|brows?|cheeks?|expression|gaze|face)\b", re.IGNORECASE)

# 第2候補: 名詞句の表情記述（例: "a snarling expression", "a strained defeated expression", "a false smile"）
_NOUN_EXPR_RE = re.compile(
    r"\b(?:a|an|her)\s+(?:[a-z]+(?:-[a-z]+)?\s+){0,3}(?:expression|smile|smirk|grin|frown|scowl|pout|glare)\b",
    re.IGNORECASE,
)

# 第3候補: 分詞・形容詞単独の表情記述
_PARTICIPLE_EXPR_RE = re.compile(
    r"\b(?:smiling|frowning|grinning|smirking|scowling|pouting|glaring|blushing|crying|expressionless)"
    r"(?:\s+(?:softly|gently|brightly|shyly|nervously|weakly|widely|angrily|sadly|teasingly|seductively|warmly|happily|faintly))?\b",
    re.IGNORECASE,
)


def _sentence_start_before(text: str, pos: int) -> int:
    start = 0
    for match in re.finditer(r"[.?]\s+(?=[A-Z])", text[:pos]):
        start = match.end()
    return start


_PREP_OR_TRANS_BEFORE_OBJ_RE = re.compile(
    r"\b(?:behind|beside|near|around|against|facing|toward|towards|over|under|into|on|to|between|"
    r"beneath|with|from|at|before|after|of|for|gripping|holding|grabbing|pinning|pushing|pulling|"
    r"watching|touching|caressing|squeezing|hugging|lifting|carrying|penetrating|thrusting)\s+"
    r"(?:(?:a|an|the|her|his|their|naked|nude|completely|young|kneeling|seated|lying|standing)\s+)*$",
    re.IGNORECASE,
)


def _is_girl_context(text: str, start: int) -> bool:
    """同じ文内でマッチ位置より前の主語・人物が女性側かどうかを判定する。

    前置詞や他動詞の直後に来る目的語（例: ``a goblin stands behind a girl``）は
    主語ではないため、直前の男性/モンスター主語を上書きしないように除外する。
    """
    sent_start = _sentence_start_before(text, start)
    before = text[sent_start:start]

    last_male = -1
    for m in _MALE_OR_MONSTER_RE.finditer(before):
        last_male = m.start()

    last_female_subj = -1
    for m in _FEMALE_RE.finditer(before):
        prefix = before[:m.start()]
        if _PREP_OR_TRANS_BEFORE_OBJ_RE.search(prefix):
            continue
        last_female_subj = m.start()

    if last_male == -1:
        return True
    return last_female_subj > last_male


def _is_mouth_only_phrase(segment: str) -> bool:
    return bool(_MOUTH_ONLY_RE.search(segment)) and not bool(_EYE_OR_FACE_RE.search(segment))


def _trim_with_expression_match(body: str, start: int, after_with_pos: int) -> int:
    """`with ` の直後から表情句の終了位置（カンマ・接続詞の境界含む）を返す。"""
    tail = body[after_with_pos:]
    # まず最初のフレーズを最大でも次句読点/文末まで走査し、表情要素のみを貪欲に取り込む
    stop_match = re.search(r"[.;]", tail)
    limit = stop_match.start() if stop_match else len(tail)
    candidate = tail[:limit]

    # 先頭が表情・顔関連単語の並びか確認する
    first_chunk_end = len(candidate)
    # ", the girl ..." や " as ..." / " while ..." / " in the ..." など節境界で切る
    clause_boundary = re.search(
        r",\s+(?:the|a|an|her|his|she|he|while|as|her\s+(?:sweater|arms?|hands?|legs?|body|head|breasts?)|his\s+)\b"
        r"|\s+(?:while|as|where|because|before|after)\b",
        candidate,
        re.IGNORECASE,
    )
    if clause_boundary:
        first_chunk_end = clause_boundary.start()
    chunk = candidate[:first_chunk_end].strip()

    # chunk 内の ", " と " and " で区切られた要素を先頭から確認し、表情要素の間だけ含める
    parts = re.split(r"(,\s*(?:and\s+)?|\s+and\s+)", chunk, flags=re.IGNORECASE)
    if not parts:
        return after_with_pos

    end_offset = 0
    kept_any = False
    i = 0
    while i < len(parts):
        sep = parts[i - 1] if i > 0 else ""
        piece = parts[i]
        piece_clean = piece.strip()
        if not piece_clean:
            break
        if _NON_EXPR_OBJECT_RE.search(piece_clean):
            break
        if not _EXPR_CORE_WORDS_RE.search(piece_clean):
            break
        end_offset += len(sep) + len(piece)
        kept_any = True
        i += 2

    if not kept_any:
        return after_with_pos
    return after_with_pos + end_offset


def _replace_with_expression(body: str, effective_phrase: str, oral_guard: bool) -> str | None:
    for match in re.finditer(r"\bwith\s+", body, re.IGNORECASE):
        if not _is_girl_context(body, match.start()):
            continue
        end = _trim_with_expression_match(body, match.start(), match.end())
        if end <= match.end():
            continue
        span_text = body[match.start():end]
        if oral_guard and _is_mouth_only_phrase(span_text):
            continue
        return body[:match.start()] + f"with {effective_phrase}" + body[end:]
    return None


def _replace_noun_expression(body: str, effective_phrase: str, oral_guard: bool) -> str | None:
    for match in _NOUN_EXPR_RE.finditer(body):
        if not _is_girl_context(body, match.start()):
            continue
        span_text = match.group(0)
        if oral_guard and _is_mouth_only_phrase(span_text):
            continue
        # 直前が既に "with " なら重複させない
        return body[:match.start()] + effective_phrase + body[match.end():]
    return None


def _replace_participle_expression(body: str, effective_phrase: str, oral_guard: bool) -> str | None:
    for match in _PARTICIPLE_EXPR_RE.finditer(body):
        if not _is_girl_context(body, match.start()):
            continue
        if oral_guard and _is_mouth_only_phrase(match.group(0)):
            continue
        prefix_slice = body[max(0, match.start() - 6):match.start()].lower()
        repl = effective_phrase if prefix_slice.endswith("with ") else f"with {effective_phrase}"
        return body[:match.start()] + repl + body[match.end():]
    return None


def _insert_expression_sentence(body: str, effective_phrase: str) -> str:
    """既存表情が見つからない場合、女性描写のある最初の文末へ 1 回だけ挿入する。"""
    boundaries = list(re.finditer(r"(?<=[.?])\s+(?=[A-Z])", body))
    sentences: list[tuple[int, int]] = []
    start = 0
    for b in boundaries:
        sentences.append((start, b.start()))
        start = b.end()
    sentences.append((start, len(body)))

    target_idx = 0
    for idx, (s, e) in enumerate(sentences):
        if _FEMALE_RE.search(body[s:e]):
            target_idx = idx
            break

    s, e = sentences[target_idx]
    seg = body[s:e]
    rstripped = seg.rstrip()
    punct = ""
    core = rstripped
    if rstripped.endswith((".", "?")):
        punct = rstripped[-1]
        core = rstripped[:-1].rstrip()
    trailing_ws = seg[len(rstripped):]
    inserted = f"{core}, with {effective_phrase}{punct}{trailing_ws}"
    return body[:s] + inserted + body[e:]


def _apply_expression_to_body(body: str, preset: ExpressionPreset) -> tuple[str, list[str]]:
    if not preset.phrase:
        return body, []

    warnings: list[str] = []
    has_oral = bool(_ORAL_ACT_RE.search(body))
    oral_guard = has_oral and (preset.uses_closed_mouth or preset.oral_caution) and bool(preset.eyes_only_phrase)
    effective_phrase = preset.eyes_only_phrase if oral_guard else preset.phrase
    if oral_guard:
        warnings.append(ORAL_GUARD_WARNING)

    replaced = _replace_with_expression(body, effective_phrase, oral_guard)
    if replaced is not None:
        return replaced, warnings

    replaced = _replace_noun_expression(body, effective_phrase, oral_guard)
    if replaced is not None:
        return replaced, warnings

    replaced = _replace_participle_expression(body, effective_phrase, oral_guard)
    if replaced is not None:
        return replaced, warnings

    return _insert_expression_sentence(body, effective_phrase), warnings


# ---------------------------------------------------------------------------
# 単一エントリーポイント
# ---------------------------------------------------------------------------

def apply_modifiers(
    text: str,
    *,
    angle: str = "original",
    expression: str = "original",
    **kwargs,
) -> ModifyResult:
    """コピー出力時のみ自然文行へアングル・表情変更を適用する。

    元テキストは改変せず新しい文字列と適用統計を ``ModifyResult`` で返す。
    ``**kwargs`` は将来の「距離・画角」「照明」「ローカルLLMリライト」拡張用。
    """
    del kwargs  # 将来拡張用の受け口

    angle_preset = ANGLE_PRESET_MAP.get(angle) or ANGLE_PRESET_MAP["original"]
    expr_preset = EXPRESSION_PRESET_MAP.get(expression) or EXPRESSION_PRESET_MAP["original"]
    active = bool(angle_preset.phrase or expr_preset.phrase)

    if not text:
        return ModifyResult(text=text, applied_lines=0, total_nonempty_lines=0, skipped_non_natural=0)

    lines = text.splitlines(keepends=True)
    out_lines: list[str] = []
    applied_lines = 0
    total_nonempty = 0
    skipped_non_natural = 0
    warnings: list[str] = []
    seen_warnings: set[str] = set()

    for raw_line in lines:
        # 改行文字 (\r\n / \n / \r) をそのまま分離保持する
        if raw_line.endswith("\r\n"):
            content, newline = raw_line[:-2], "\r\n"
        elif raw_line.endswith(("\n", "\r")):
            content, newline = raw_line[:-1], raw_line[-1]
        else:
            content, newline = raw_line, ""

        if not content.strip():
            out_lines.append(raw_line)
            continue

        total_nonempty += 1
        prefix, body = _split_leading_model_tags(content)
        if not is_natural_sentence_line(body):
            skipped_non_natural += 1
            out_lines.append(raw_line)
            continue

        if not active:
            out_lines.append(raw_line)
            continue

        protected, tokens = _protect_wildcards(body)
        modified = protected
        if angle_preset.phrase:
            modified = _apply_angle_to_body(modified, angle_preset)
        if expr_preset.phrase:
            modified, line_warnings = _apply_expression_to_body(modified, expr_preset)
            for w in line_warnings:
                if w not in seen_warnings:
                    seen_warnings.add(w)
                    warnings.append(w)

        restored = _restore_wildcards(modified, tokens)
        out_lines.append(f"{prefix}{restored}{newline}")
        applied_lines += 1

    return ModifyResult(
        text="".join(out_lines),
        applied_lines=applied_lines,
        total_nonempty_lines=total_nonempty,
        skipped_non_natural=skipped_non_natural,
        warnings=tuple(warnings),
    )
