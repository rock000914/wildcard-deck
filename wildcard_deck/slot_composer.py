"""ポーズ固定＋文頭追加による非破壊キャラ合成ロジック（GUI非依存）。

ポーズ本文には一切手を加えず（`<lora:...>` の先頭吸い上げのみ行い）、
その直前へ `<英語主語> is <整形済みキャラ本文>.` を連結して出力する。
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Sequence

from .repository import LORA_PATTERN, strip_lora_tags
from .thumbnail_model import lora_name_key


@dataclass(frozen=True, slots=True)
class RolePreset:
    key: str
    label: str
    subject: str
    gender: str  # "girl" | "man"


ROLE_PRESETS: tuple[RolePreset, ...] = (
    RolePreset("girl", "女性", "The girl", "girl"),
    RolePreset("left_girl", "左の女性", "The left girl", "girl"),
    RolePreset("right_girl", "右の女性", "The right girl", "girl"),
    RolePreset("center_girl", "中央の女性", "The center girl", "girl"),
    RolePreset("front_girl", "手前の女性", "The foreground girl", "girl"),
    RolePreset("back_girl", "奥の女性", "The background girl", "girl"),
    RolePreset("girl_1", "女性1", "The first girl", "girl"),
    RolePreset("girl_2", "女性2", "The second girl", "girl"),
    RolePreset("man", "男性", "The man", "man"),
    RolePreset("left_man", "左の男性", "The left man", "man"),
    RolePreset("right_man", "右の男性", "The right man", "man"),
    RolePreset("center_man", "中央の男性", "The center man", "man"),
    RolePreset("front_man", "手前の男性", "The foreground man", "man"),
    RolePreset("back_man", "奥の男性", "The background man", "man"),
    RolePreset("man_1", "男性1", "The first man", "man"),
    RolePreset("man_2", "男性2", "The second man", "man"),
)

ROLE_PRESET_MAP: dict[str, RolePreset] = {preset.key: preset for preset in ROLE_PRESETS}

_ORDINALS_EN = {
    1: "first",
    2: "second",
    3: "third",
    4: "fourth",
    5: "fifth",
    6: "sixth",
}

_NUMBER_WORDS = {
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
}

# 所有格（girl's, girls', woman's, man's, men's, boy's, boys'）を除外するための負の先読み
_NO_POSSESSIVE = r"(?!['’]s\b|['’]\b)"

_GIRL_NOUN = rf"(?:girls?|women|woman|females?){_NO_POSSESSIVE}"
_MAN_NOUN = rf"(?:men|man|boys?|males?){_NO_POSSESSIVE}"

# 位置指定パターン（出現順で拾う）
_POSITIONAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "left_girl",
        re.compile(
            rf"\bleft(?:\s+side)?\s+(?:[a-z-]+\s+){{0,2}}{_GIRL_NOUN}\b"
            rf"|\b{_GIRL_NOUN}\s+(?:on|at|to)\s+the\s+left\b",
            re.IGNORECASE,
        ),
    ),
    (
        "right_girl",
        re.compile(
            rf"\bright(?:\s+side)?\s+(?:[a-z-]+\s+){{0,2}}{_GIRL_NOUN}\b"
            rf"|\b{_GIRL_NOUN}\s+(?:on|at|to)\s+the\s+right\b",
            re.IGNORECASE,
        ),
    ),
    (
        "center_girl",
        re.compile(
            rf"\b(?:center|middle|central)\s+(?:[a-z-]+\s+){{0,2}}{_GIRL_NOUN}\b"
            rf"|\b{_GIRL_NOUN}\s+(?:in|at)\s+the\s+(?:center|middle)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "front_girl",
        re.compile(
            rf"\b(?:foreground|front)\s+(?:[a-z-]+\s+){{0,2}}{_GIRL_NOUN}\b"
            rf"|\b{_GIRL_NOUN}\s+(?:in|at)\s+the\s+(?:foreground|front)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "back_girl",
        re.compile(
            rf"\b(?:background|back|rear)\s+(?:[a-z-]+\s+){{0,2}}{_GIRL_NOUN}\b"
            rf"|\b{_GIRL_NOUN}\s+(?:in|at)\s+the\s+(?:background|back)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "left_man",
        re.compile(
            rf"\bleft(?:\s+side)?\s+(?:[a-z-]+\s+){{0,2}}{_MAN_NOUN}\b"
            rf"|\b{_MAN_NOUN}\s+(?:on|at|to)\s+the\s+left\b",
            re.IGNORECASE,
        ),
    ),
    (
        "right_man",
        re.compile(
            rf"\bright(?:\s+side)?\s+(?:[a-z-]+\s+){{0,2}}{_MAN_NOUN}\b"
            rf"|\b{_MAN_NOUN}\s+(?:on|at|to)\s+the\s+right\b",
            re.IGNORECASE,
        ),
    ),
    (
        "center_man",
        re.compile(
            rf"\b(?:center|middle|central)\s+(?:[a-z-]+\s+){{0,2}}{_MAN_NOUN}\b"
            rf"|\b{_MAN_NOUN}\s+(?:in|at)\s+the\s+(?:center|middle)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "front_man",
        re.compile(
            rf"\b(?:foreground|front)\s+(?:[a-z-]+\s+){{0,2}}{_MAN_NOUN}\b"
            rf"|\b{_MAN_NOUN}\s+(?:in|at)\s+the\s+(?:foreground|front)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "back_man",
        re.compile(
            rf"\b(?:background|back|rear)\s+(?:[a-z-]+\s+){{0,2}}{_MAN_NOUN}\b"
            rf"|\b{_MAN_NOUN}\s+(?:in|at)\s+the\s+(?:background|back)\b",
            re.IGNORECASE,
        ),
    ),
)

_PLURAL_GIRL_RE = re.compile(
    r"\b(?P<num>[2-6]|two|three|four|five|six)\s*(?:girls|women|females)\b"
    r"|\b(?P<tag>[2-6])girls\b",
    re.IGNORECASE,
)
_PLURAL_MAN_RE = re.compile(
    r"\b(?P<num>[2-6]|two|three|four|five|six)\s*(?:men|boys|males)\b"
    r"|\b(?P<tag>[2-6])(?:boys|men)\b",
    re.IGNORECASE,
)
_ORDINAL_GIRL_RE = re.compile(
    rf"\b(?:first|second|third|fourth|1st|2nd|3rd|4th)\s+(?:[a-z-]+\s+){{0,2}}(?:girl|woman|female){_NO_POSSESSIVE}\b",
    re.IGNORECASE,
)
_ORDINAL_MAN_RE = re.compile(
    rf"\b(?:first|second|third|fourth|1st|2nd|3rd|4th)\s+(?:[a-z-]+\s+){{0,2}}(?:man|boy|male){_NO_POSSESSIVE}\b",
    re.IGNORECASE,
)

# 所有格を除く単数言及（単語境界付き）
_SINGULAR_GIRL_RE = re.compile(
    rf"\b(?:1girl|(?:girls?|women|woman|females?){_NO_POSSESSIVE})\b",
    re.IGNORECASE,
)
_SINGULAR_MAN_RE = re.compile(
    rf"\b(?:1boy|1man|(?:men|man|boys?|males?){_NO_POSSESSIVE})\b",
    re.IGNORECASE,
)

# appearance_only=True 時にキャラ本文から除去する衣装節
_GARMENT_NOUNS = (
    r"(?:t-shirt|tee|shirt|blouse|top|tank top|camisole|sweater|pullover|cardigan|"
    r"hoodie|jacket|coat|blazer|vest|uniform|outfit|costume|attire|clothes|clothing|"
    r"dress|sundress|skirt|miniskirt|trousers|pants|slacks|jeans|shorts|swimsuit|"
    r"bikini|one-piece|kimono|yukata|robe|pajamas|nightgown|apron|suit|tracksuit|"
    r"overall|overalls|jumpsuit|scarf|tie|necktie|hat|cap|glasses|shoes|sneakers|"
    r"boots|sandals|socks|stockings|tights|bandana|gloves|belt|armor)"
)
_MID_OUTFIT_PHRASE_RE = re.compile(
    r"\s+\bin\s+(?:a|an|the|her|his|their)\s+[^,.;]+?\b"
    r"(?:outfit|costume|uniform|attire|clothes|clothing|suit|dress|swimsuit)\b"
    r"(?=\s+(?:with|and|having|who|,|$))",
    re.IGNORECASE,
)
_TRAILING_WEARING_CLAUSE_RE = re.compile(
    r"(?:,\s*|\s+)\b(?:wearing|dressed\s+in|clad\s+in|outfitted\s+in)\b[^;]*$",
    re.IGNORECASE,
)
_TRAILING_IN_OUTFIT_CLAUSE_RE = re.compile(
    rf"(?:,\s*|\s+)\bin\s+(?:a|an|the|her|his|their)\s+[^,;]*?\b{_GARMENT_NOUNS}\b[^,;]*$",
    re.IGNORECASE,
)


@dataclass(slots=True)
class PoseSlot:
    role: str
    gender: str
    label: str
    subject: str
    char_abs_path: str = ""
    char_label: str = ""
    char_text: str = ""
    char_thumb_path: str = ""
    appearance_only: bool = False


@dataclass(frozen=True, slots=True)
class ComposeResult:
    text: str
    text_without_lora: str
    merged_loras: tuple[str, ...]
    assigned_count: int
    total_slots: int


def make_pose_slot(
    role: str,
    *,
    char_abs_path: str = "",
    char_label: str = "",
    char_text: str = "",
    char_thumb_path: str = "",
    appearance_only: bool = False,
) -> PoseSlot:
    """役割キーから ``PoseSlot`` を生成する。"""
    key = (role or "girl").strip().lower()
    preset = ROLE_PRESET_MAP.get(key)
    if preset is not None:
        return PoseSlot(
            role=preset.key,
            gender=preset.gender,
            label=preset.label,
            subject=preset.subject,
            char_abs_path=char_abs_path,
            char_label=char_label,
            char_text=char_text,
            char_thumb_path=char_thumb_path,
            appearance_only=appearance_only,
        )
    # girl_3 / man_3 など3人目以降のフォールバック
    num_match = re.fullmatch(r"(girl|man)_(\d+)", key)
    if num_match:
        gender = num_match.group(1)
        num = int(num_match.group(2))
        gender_ja = "女性" if gender == "girl" else "男性"
        ordinal = _ORDINALS_EN.get(num, f"#{num}")
        return PoseSlot(
            role=key,
            gender=gender,
            label=f"{gender_ja}{num}",
            subject=f"The {ordinal} {gender}",
            char_abs_path=char_abs_path,
            char_label=char_label,
            char_text=char_text,
            char_thumb_path=char_thumb_path,
            appearance_only=appearance_only,
        )
    fallback = ROLE_PRESET_MAP["girl"]
    return PoseSlot(
        role=fallback.key,
        gender=fallback.gender,
        label=fallback.label,
        subject=fallback.subject,
        char_abs_path=char_abs_path,
        char_label=char_label,
        char_text=char_text,
        char_thumb_path=char_thumb_path,
        appearance_only=appearance_only,
    )


def apply_role_to_slot(slot: PoseSlot, role: str) -> PoseSlot:
    """割当キャラを保持したままスロットの役割だけを切り替える。"""
    return make_pose_slot(
        role,
        char_abs_path=slot.char_abs_path,
        char_label=slot.char_label,
        char_text=slot.char_text,
        char_thumb_path=slot.char_thumb_path,
        appearance_only=slot.appearance_only,
    )


def next_role_for_gender(existing_slots: Sequence[PoseSlot], gender: str) -> str:
    """`+ 女性枠` / `+ 男性枠` で追加するときに自然な未使用役割を返す。"""
    target = "man" if gender == "man" else "girl"
    used = {slot.role for slot in existing_slots}
    preferred = (
        ("girl_1", "girl_2", "left_girl", "right_girl", "center_girl", "front_girl", "back_girl", "girl")
        if target == "girl"
        else ("man_1", "man_2", "left_man", "right_man", "center_man", "front_man", "back_man", "man")
    )
    for role in preferred:
        if role not in used:
            return role
    idx = 3
    while f"{target}_{idx}" in used:
        idx += 1
    return f"{target}_{idx}"


def _parse_plural_count(pattern: re.Pattern[str], text: str) -> int:
    max_count = 0
    for match in pattern.finditer(text):
        raw = (match.group("num") or match.group("tag") or "").lower()
        if raw.isdigit():
            max_count = max(max_count, int(raw))
        elif raw in _NUMBER_WORDS:
            max_count = max(max_count, _NUMBER_WORDS[raw])
    return max_count


def _strip_possessives_for_check(text: str) -> str:
    # girl's / man's 等を除去したテキストを人数判定のベースに使う
    return re.sub(
        r"\b(?:girls?|women|woman|females?|men|man|boys?|males?)['’]s\b",
        " ",
        text,
        flags=re.IGNORECASE,
    )


def detect_initial_slots(text: str) -> list[PoseSlot]:
    """ポーズ本文から初期表示するスロット枠を自動推測する。

    挿入位置の計算は行わず、役割と人数構成のみを返す。
    """
    cleaned = strip_lora_tags(text or "")
    cleaned = _strip_possessives_for_check(cleaned)
    if not cleaned.strip():
        return [make_pose_slot("girl")]

    # 1) 位置指定枠を出現順に収集
    pos_hits: list[tuple[int, str]] = []
    seen_roles: set[str] = set()
    for role_key, pattern in _POSITIONAL_PATTERNS:
        match = pattern.search(cleaned)
        if match and role_key not in seen_roles:
            pos_hits.append((match.start(), role_key))
            seen_roles.add(role_key)
    pos_hits.sort(key=lambda item: item[0])

    slots: list[PoseSlot] = [make_pose_slot(role_key) for _, role_key in pos_hits]
    pos_girl_count = sum(1 for s in slots if s.gender == "girl")
    pos_man_count = sum(1 for s in slots if s.gender == "man")

    # 2) 複数指定（two girls / 2girls / first & second girl 等）を確認
    plural_girl = max(
        _parse_plural_count(_PLURAL_GIRL_RE, cleaned),
        len(_ORDINAL_GIRL_RE.findall(cleaned)),
    )
    plural_man = max(
        _parse_plural_count(_PLURAL_MAN_RE, cleaned),
        len(_ORDINAL_MAN_RE.findall(cleaned)),
    )

    if plural_girl > pos_girl_count:
        needed = plural_girl - pos_girl_count
        next_num = 1
        while needed > 0:
            role_key = f"girl_{next_num}"
            next_num += 1
            if role_key not in seen_roles:
                slots.append(make_pose_slot(role_key))
                seen_roles.add(role_key)
                needed -= 1

    if plural_man > pos_man_count:
        needed = plural_man - pos_man_count
        next_num = 1
        while needed > 0:
            role_key = f"man_{next_num}"
            next_num += 1
            if role_key not in seen_roles:
                slots.append(make_pose_slot(role_key))
                seen_roles.add(role_key)
                needed -= 1

    # 3) 位置枠も複数枠も無い性別は、単数言及があれば1枠追加（出現順）
    has_girl_slot = any(s.gender == "girl" for s in slots)
    has_man_slot = any(s.gender == "man" for s in slots)
    singular_adds: list[tuple[int, str]] = []
    if not has_girl_slot:
        m = _SINGULAR_GIRL_RE.search(cleaned)
        if m:
            singular_adds.append((m.start(), "girl"))
    if not has_man_slot:
        m = _SINGULAR_MAN_RE.search(cleaned)
        if m:
            singular_adds.append((m.start(), "man"))
    singular_adds.sort(key=lambda item: item[0])
    for _, role_key in singular_adds:
        slots.append(make_pose_slot(role_key))

    # 4) 1件も検出できなければ女性1枠をフォールバックで返す
    if not slots:
        return [make_pose_slot("girl")]
    return slots


def extract_first_prompt_line(text: str) -> str:
    """コメント行（``#`` 始まり）と空行を除いた先頭行を返す。"""
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if line and not line.startswith("#"):
            return line
    return ""


def extract_lora_tags(text: str) -> list[str]:
    """テキスト中の ``<lora:...>`` タグ文字列を出現順に抽出する。"""
    if not text:
        return []
    return [match.group(0) for match in LORA_PATTERN.finditer(text)]


def _merge_lora_tags(tag_groups: Sequence[Sequence[str]]) -> tuple[str, ...]:
    """LoRA 名（大文字小文字無視）ごとに重複排除して出現順を保ち統合する。"""
    merged: list[str] = []
    seen_keys: set[str] = set()
    for group in tag_groups:
        for tag in group:
            match = LORA_PATTERN.fullmatch(tag.strip())
            if not match:
                continue
            key = lora_name_key(match.group(1))
            if not key or key in seen_keys:
                continue
            seen_keys.add(key)
            merged.append(match.group(0))
    return tuple(merged)


def _clean_snippet_edges(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", text).strip()
    cleaned = cleaned.strip(",; \t")
    cleaned = re.sub(r"\s*,\s*,\s*", ", ", cleaned)
    cleaned = re.sub(r"\s+([,.;:!?])", r"\1", cleaned)
    cleaned = cleaned.rstrip(".").strip().strip(",").strip()
    return cleaned


def strip_outfit_clauses(text: str) -> str:
    """キャラ本文から衣装記述を除去し、トリガー語や外見記述だけを残す。"""
    original = _clean_snippet_edges(text)
    if not original:
        return ""
    cleaned = _MID_OUTFIT_PHRASE_RE.sub("", original)
    cleaned = _TRAILING_WEARING_CLAUSE_RE.sub("", cleaned)
    cleaned = _TRAILING_IN_OUTFIT_CLAUSE_RE.sub("", cleaned)
    cleaned = _clean_snippet_edges(cleaned)
    return cleaned if cleaned else original


def prepare_character_text(
    raw_text: str,
    *,
    appearance_only: bool = False,
) -> tuple[str, list[str]]:
    """キャラカード先頭行を整形し、``(純テキスト, LoRAタグ一覧)`` を返す。"""
    line = extract_first_prompt_line(raw_text)
    if not line:
        return "", []
    loras = extract_lora_tags(line)
    cleaned = strip_lora_tags(line)
    cleaned = _clean_snippet_edges(cleaned)
    if not cleaned:
        return "", loras
    if appearance_only:
        cleaned = strip_outfit_clauses(cleaned)
    return cleaned, loras


def _strip_pose_loras(pose_text: str) -> str:
    """ポーズ本文の `<lora:...>` タグだけを抜き、他の本文は一字一句保持する。"""
    if not pose_text:
        return ""
    if not LORA_PATTERN.search(pose_text):
        return pose_text.strip()
    out_lines: list[str] = []
    for raw_line in pose_text.splitlines(keepends=True):
        if raw_line.endswith("\r\n"):
            body, nl = raw_line[:-2], "\r\n"
        elif raw_line.endswith(("\n", "\r")):
            body, nl = raw_line[:-1], raw_line[-1]
        else:
            body, nl = raw_line, ""
        if LORA_PATTERN.search(body):
            body = re.sub(r"[ \t]*<lora:[^>]+>[ \t]*(?:,[ \t]*)?", "", body, flags=re.IGNORECASE)
            body = re.sub(r"^[ \t]*,[ \t]*", "", body)
            body = body.strip()
        out_lines.append(body + nl)
    return "".join(out_lines).strip()


def compose_prefix_prompt(
    pose_text: str,
    slots: Sequence[PoseSlot],
) -> ComposeResult:
    """ポーズ本文は改変せず、統合 LoRA と文頭キャラ定義を前へ連結する。"""
    lora_groups: list[list[str]] = [extract_lora_tags(pose_text)]
    sentences: list[str] = []
    assigned_count = 0

    for slot in slots:
        if not (slot.char_text or "").strip():
            continue
        cleaned_char, slot_loras = prepare_character_text(
            slot.char_text,
            appearance_only=slot.appearance_only,
        )
        if not cleaned_char and not slot_loras:
            continue
        assigned_count += 1
        if slot_loras:
            lora_groups.append(slot_loras)
        if cleaned_char:
            preset = ROLE_PRESET_MAP.get(slot.role)
            subject = preset.subject if preset is not None else slot.subject
            sentences.append(f"{subject} is {cleaned_char}.")

    merged_loras = _merge_lora_tags(lora_groups)
    clean_pose = _strip_pose_loras(pose_text)
    char_block = " ".join(sentences)

    if char_block and clean_pose:
        body = f"{char_block} {clean_pose}"
    else:
        body = char_block or clean_pose

    if merged_loras and body:
        full_text = f"{', '.join(merged_loras)}, {body}"
    elif merged_loras:
        full_text = ", ".join(merged_loras)
    else:
        full_text = body

    return ComposeResult(
        text=full_text,
        text_without_lora=body,
        merged_loras=merged_loras,
        assigned_count=assigned_count,
        total_slots=len(slots),
    )
