"""サムネイル生成プリセット・キャラ選択・バッチ計画ロジック。"""
from __future__ import annotations

import hashlib
import json
import logging
import random
import re
from dataclasses import dataclass, field
from pathlib import Path

from .models import WildcardEntry
from .repository import extract_lora_names, read_text_file
from .thumbnail_model import lora_name_key, lora_names_missing_weights

log = logging.getLogger(__name__)

_CHARACTERS_ASSET = Path(__file__).resolve().parent / "assets" / "thumbnail_characters.json"

PRESET_ANIMA_TURBO_ID = "anima_turbo"
PRESET_ILLUSTRIOUS_WAI_V17_ID = "illustrious_wai_v17"
PRESET_MODE_AUTO = "auto"

CHAR_MODE_NONE = "none"
CHAR_MODE_BUILTIN_FIXED = "builtin_fixed"
CHAR_MODE_BUILTIN_MD5 = "builtin_md5"
CHAR_MODE_BUILTIN_RANDOM = "builtin_random"
CHAR_MODE_FOLDER_FIXED = "folder_fixed"
CHAR_MODE_FOLDER_RANDOM = "folder_random"


@dataclass(frozen=True, slots=True)
class ThumbnailPreset:
    id: str
    label: str
    base_kind: str  # "anima" | "illustrious"
    model_hash: str
    model_name_hint: str
    additional_modules: tuple[str, ...] = ()
    lora_prefix: str = ""
    prompt_prefix: str = ""
    negative_prompt: str = ""
    steps: int = 8
    sampler_name: str = "ER SDE"
    scheduler: str = ""
    cfg_scale: float = 1.0
    distilled_cfg_scale: float | None = None
    width: int = 768
    height: int = 1152
    seed: int = 42
    rng_type: str = ""
    save_width: int = 512
    save_height: int = 768
    webp_quality: int = 90
    adetailer_enabled: bool = False

    def summary_text(self) -> str:
        lines = [
            f"モデル: {self.model_name_hint} (hash {self.model_hash[:10]})",
            f"モジュール: {', '.join(self.additional_modules) if self.additional_modules else 'なし（内蔵VAE）'}",
        ]
        if self.lora_prefix:
            lines.append(f"LoRA前置: {self.lora_prefix.rstrip(', ')}")
        if self.prompt_prefix:
            lines.append(f"品質タグ前置: {self.prompt_prefix.rstrip(', ')}")
        lines.append(f"ネガティブ: {self.negative_prompt or 'なし（空文字）'}")
        sched = f" / {self.scheduler}" if self.scheduler else ""
        distill = f" / Shift {self.distilled_cfg_scale:g}" if self.distilled_cfg_scale is not None else ""
        lines.append(f"Steps / Sampler: {self.steps} steps / {self.sampler_name}{sched}{distill}")
        seed_label = "ランダム" if self.seed == -1 else str(self.seed)
        lines.append(f"CFG: {self.cfg_scale:g} / Seed: {seed_label}" + (f" / RNG: {self.rng_type}" if self.rng_type else ""))
        lines.append(f"解像度: {self.width}×{self.height} → 保存 {self.save_width}×{self.save_height} WebP (q{self.webp_quality})")
        return "\n".join(lines)


THUMBNAIL_PRESETS: dict[str, ThumbnailPreset] = {
    PRESET_ANIMA_TURBO_ID: ThumbnailPreset(
        id=PRESET_ANIMA_TURBO_ID,
        label="Anima (Turbo固定)",
        base_kind="anima",
        model_hash="195ff3c7a5",
        model_name_hint="waiANIMA_v10",
        additional_modules=("qwen_image_vae", "qwen_3_06b_base"),
        lora_prefix="<lora:anima-turbo-lora-v0.2:1>,<lora:anima-highres-aesthetic-boost:1>,",
        prompt_prefix="",
        negative_prompt="",
        steps=8,
        sampler_name="ER SDE",
        scheduler="Beta",
        cfg_scale=1.0,
        distilled_cfg_scale=3.0,
        width=768,
        height=1152,
        seed=-1,
        rng_type="CPU",
        save_width=512,
        save_height=768,
        webp_quality=90,
        adetailer_enabled=False,
    ),
    PRESET_ILLUSTRIOUS_WAI_V17_ID: ThumbnailPreset(
        id=PRESET_ILLUSTRIOUS_WAI_V17_ID,
        label="Illustrious (WAI v17)",
        base_kind="illustrious",
        # waiIllustriousSDXL_v170.cm-info.json の SHA256 先頭10桁（タイトル一致も併用）
        model_hash="f116b0c78f",
        model_name_hint="waiIllustriousSDXL_v170",
        additional_modules=(),
        lora_prefix="",
        prompt_prefix="masterpiece, best quality, amazing quality,",
        negative_prompt="bad quality, worst quality, worst detail, sketch, censor,",
        steps=20,
        sampler_name="Euler a",
        scheduler="",
        cfg_scale=5.5,
        distilled_cfg_scale=None,
        width=832,
        height=1216,
        seed=-1,
        rng_type="",
        save_width=512,
        save_height=768,
        webp_quality=90,
        adetailer_enabled=False,
    ),
}

PRESET_ORDER: tuple[str, ...] = (PRESET_ANIMA_TURBO_ID, PRESET_ILLUSTRIOUS_WAI_V17_ID)


def get_preset(preset_id: str) -> ThumbnailPreset:
    return THUMBNAIL_PRESETS.get(preset_id, THUMBNAIL_PRESETS[PRESET_ANIMA_TURBO_ID])


def load_thumbnail_characters() -> list[dict[str, str]]:
    """内蔵の版権キャラ一覧（JSON）を読み込む。"""
    try:
        raw = json.loads(_CHARACTERS_ASSET.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            result: list[dict[str, str]] = []
            for item in raw:
                if isinstance(item, dict) and item.get("tag"):
                    tag = str(item["tag"]).strip()
                    label = str(item.get("label") or tag).strip()
                    result.append({"label": label, "tag": tag})
                elif isinstance(item, str) and item.strip():
                    t = item.strip()
                    result.append({"label": t, "tag": t})
            return result
    except Exception:
        log.warning("内蔵キャラリストの読み込みに失敗しました: %s", _CHARACTERS_ASSET, exc_info=True)
    return []


def normalize_base_kind(base_model: str) -> str | None:
    bm = (base_model or "").strip().lower()
    if not bm or bm in ("unknown", "none", "other"):
        return None
    if "anima" in bm:
        return "anima"
    if "illustrious" in bm or "noobai" in bm:
        return "illustrious"
    return None


def entry_base_kinds(entry: WildcardEntry, base_map: dict[str, str] | None) -> set[str]:
    if not entry.lora_names or not base_map:
        return set()
    kinds: set[str] = set()
    for name in entry.lora_names:
        kind = normalize_base_kind(base_map.get(lora_name_key(name)) or "")
        if kind:
            kinds.add(kind)
    return kinds


def resolve_preset_for_entry(
    entry: WildcardEntry,
    base_map: dict[str, str] | None,
    *,
    preset_mode: str = PRESET_MODE_AUTO,
    default_preset_id: str = PRESET_ANIMA_TURBO_ID,
) -> tuple[ThumbnailPreset, bool]:
    """(使用プリセット, 異種ベース混在か) を返す。"""
    if preset_mode != PRESET_MODE_AUTO and preset_mode in THUMBNAIL_PRESETS:
        return THUMBNAIL_PRESETS[preset_mode], False
    kinds = entry_base_kinds(entry, base_map)
    default_preset = get_preset(default_preset_id)
    if kinds == {"anima"}:
        return THUMBNAIL_PRESETS[PRESET_ANIMA_TURBO_ID], False
    if kinds == {"illustrious"}:
        return THUMBNAIL_PRESETS[PRESET_ILLUSTRIOUS_WAI_V17_ID], False
    if len(kinds) > 1:
        return default_preset, True
    return default_preset, False


def _pick_first_prompt_line(text: str) -> str:
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line and not line.startswith("#"):
            return line
    return ""


def collect_character_folder_cards(
    folder: str,
    *,
    include_subfolders: bool = True,
    lora_weight_names: set[str] | None = None,
    base_map: dict[str, str] | None = None,
    compatible_base_kind: str | None = None,
) -> list[dict[str, str]]:
    """キャラフォルダ配下の有効なカード（LOST除外・必要ならBaseModel互換フィルタ）を列挙する。"""
    root = Path(folder)
    if not folder or not root.is_dir():
        return []
    files = sorted(
        (p for p in (root.rglob("*.txt") if include_subfolders else root.glob("*.txt")) if p.is_file()),
        key=lambda p: p.as_posix().lower(),
    )
    items: list[dict[str, str]] = []
    for path in files:
        try:
            text = read_text_file(path)
        except OSError:
            continue
        prompt = " ".join(line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#"))
        if not prompt:
            prompt = _pick_first_prompt_line(text)
        if not prompt:
            continue
        loras = extract_lora_names(text)
        if lora_weight_names is not None and lora_names_missing_weights(loras, lora_weight_names):
            continue
        if compatible_base_kind and base_map and loras:
            kinds = {k for k in (normalize_base_kind(base_map.get(lora_name_key(n)) or "") for n in loras) if k}
            if kinds and compatible_base_kind not in kinds:
                continue
            if len(kinds) > 1:
                continue
        rel = path.relative_to(root).as_posix()
        items.append({"label": rel, "tag": prompt, "path": str(path)})
    return items


@dataclass(slots=True)
class ThumbnailGenerationOptions:
    preset_mode: str = PRESET_MODE_AUTO
    default_preset_id: str = PRESET_ANIMA_TURBO_ID
    character_mode: str = CHAR_MODE_NONE
    builtin_character_tag: str = ""
    character_folder: str = ""
    character_folder_include_subfolders: bool = True
    character_folder_card_path: str = ""
    character_folder_card_tag: str = ""
    character_girl_only: bool = True

    def to_dict(self) -> dict[str, object]:
        return {
            "preset_mode": self.preset_mode,
            "default_preset_id": self.default_preset_id,
            "character_mode": self.character_mode,
            "builtin_character_tag": self.builtin_character_tag,
            "character_folder": self.character_folder,
            "character_folder_include_subfolders": bool(self.character_folder_include_subfolders),
            "character_folder_card_path": self.character_folder_card_path,
            "character_folder_card_tag": self.character_folder_card_tag,
            "character_girl_only": bool(self.character_girl_only),
        }

    @classmethod
    def from_dict(
        cls,
        data: dict | None,
        *,
        fallback_folder: str = "",
        fallback_include_subfolders: bool = True,
    ) -> "ThumbnailGenerationOptions":
        if not isinstance(data, dict):
            data = {}
        valid_preset_modes = {PRESET_MODE_AUTO, *THUMBNAIL_PRESETS.keys()}
        valid_char_modes = {
            CHAR_MODE_NONE,
            CHAR_MODE_BUILTIN_FIXED,
            CHAR_MODE_BUILTIN_MD5,
            CHAR_MODE_BUILTIN_RANDOM,
            CHAR_MODE_FOLDER_FIXED,
            CHAR_MODE_FOLDER_RANDOM,
        }
        preset_mode = str(data.get("preset_mode") or PRESET_MODE_AUTO)
        if preset_mode not in valid_preset_modes:
            preset_mode = PRESET_MODE_AUTO
        default_preset_id = str(data.get("default_preset_id") or PRESET_ANIMA_TURBO_ID)
        if default_preset_id not in THUMBNAIL_PRESETS:
            default_preset_id = PRESET_ANIMA_TURBO_ID
        character_mode = str(data.get("character_mode") or CHAR_MODE_NONE)
        if character_mode not in valid_char_modes:
            character_mode = CHAR_MODE_NONE
        folder = str(data.get("character_folder") or fallback_folder or "")
        inc_sub = data.get("character_folder_include_subfolders", fallback_include_subfolders)
        girl_only = data.get("character_girl_only", True)
        return cls(
            preset_mode=preset_mode,
            default_preset_id=default_preset_id,
            character_mode=character_mode,
            builtin_character_tag=str(data.get("builtin_character_tag") or ""),
            character_folder=folder,
            character_folder_include_subfolders=bool(inc_sub) if isinstance(inc_sub, bool) else bool(fallback_include_subfolders),
            character_folder_card_path=str(data.get("character_folder_card_path") or ""),
            character_folder_card_tag=str(data.get("character_folder_card_tag") or ""),
            character_girl_only=bool(girl_only) if isinstance(girl_only, bool) else True,
        )


@dataclass(slots=True)
class ThumbnailGenerationJob:
    entry: WildcardEntry
    preset: ThumbnailPreset
    character_tag: str | None = None
    character_source: str = ""
    is_mixed_base: bool = False
    warnings: list[str] = field(default_factory=list)


def has_girl_tag(body: str) -> bool:
    return bool(re.search(r"(?:^|[^a-z])girls?(?:$|[^a-z])", (body or "").lower()))


def compose_preset_prompt(preset: ThumbnailPreset, body: str, character_tag: str | None = None) -> str:
    """プリセット前置・キャラタグ・本文を余分なカンマ無しで結合する。"""
    parts: list[str] = []
    for raw in (preset.lora_prefix, preset.prompt_prefix, character_tag or "", body):
        cleaned = raw.strip().strip(",").strip()
        if cleaned:
            parts.append(cleaned)
    return ", ".join(parts)


def plan_thumbnail_generation_jobs(
    entries: list[WildcardEntry],
    options: ThumbnailGenerationOptions,
    *,
    base_map: dict[str, str] | None = None,
    characters: list[dict[str, str]] | None = None,
    lora_weight_names: set[str] | None = None,
    rng: random.Random | None = None,
) -> list[ThumbnailGenerationJob]:
    """対象カード群から、プリセット別グルーピング済みの生成ジョブ列を作成する。"""
    rng = rng or random.Random()
    builtins = characters if characters is not None else load_thumbnail_characters()
    folder_cache: dict[str, list[dict[str, str]]] = {}

    def _folder_pool(base_kind: str) -> list[dict[str, str]]:
        if base_kind not in folder_cache:
            folder_cache[base_kind] = collect_character_folder_cards(
                options.character_folder,
                include_subfolders=options.character_folder_include_subfolders,
                lora_weight_names=lora_weight_names,
                base_map=base_map,
                compatible_base_kind=base_kind,
            )
        return folder_cache[base_kind]

    jobs: list[ThumbnailGenerationJob] = []
    for entry in entries:
        preset, is_mixed = resolve_preset_for_entry(
            entry,
            base_map,
            preset_mode=options.preset_mode,
            default_preset_id=options.default_preset_id,
        )
        warnings: list[str] = []
        if is_mixed:
            warnings.append("複数ベースモデル混在")

        try:
            body = entry.content if entry.content.strip() else read_text_file(Path(entry.abs_path))
        except OSError:
            body = entry.content or ""

        char_tag: str | None = None
        char_source = ""
        apply_char = options.character_mode != CHAR_MODE_NONE and (
            not options.character_girl_only or has_girl_tag(body)
        )

        if apply_char:
            if options.character_mode == CHAR_MODE_BUILTIN_FIXED:
                if options.builtin_character_tag:
                    char_tag = options.builtin_character_tag
                    char_source = "builtin_fixed"
            elif options.character_mode == CHAR_MODE_BUILTIN_MD5 and builtins:
                digest = hashlib.md5(entry.rel_path.replace("\\", "/").encode("utf-8")).hexdigest()
                picked = builtins[int(digest, 16) % len(builtins)]
                char_tag = picked["tag"]
                char_source = f"builtin_md5:{picked['label']}"
            elif options.character_mode == CHAR_MODE_BUILTIN_RANDOM and builtins:
                picked = rng.choice(builtins)
                char_tag = picked["tag"]
                char_source = f"builtin_random:{picked['label']}"
            elif options.character_mode == CHAR_MODE_FOLDER_FIXED:
                if options.character_folder_card_tag:
                    char_tag = options.character_folder_card_tag
                    name = Path(options.character_folder_card_path).name if options.character_folder_card_path else "folder"
                    char_source = f"folder_fixed:{name}"
            elif options.character_mode == CHAR_MODE_FOLDER_RANDOM:
                pool = _folder_pool(preset.base_kind)
                if pool:
                    picked = rng.choice(pool)
                    char_tag = picked["tag"]
                    char_source = f"folder_random:{picked['label']}"
                else:
                    warnings.append("互換キャラ候補なし（本文のみ）")

        jobs.append(
            ThumbnailGenerationJob(
                entry=entry,
                preset=preset,
                character_tag=char_tag,
                character_source=char_source,
                is_mixed_base=is_mixed,
                warnings=warnings,
            )
        )

    # プリセット単位で連続実行されるよう安定ソート（モデルロード回数を最小化）
    order_index = {pid: idx for idx, pid in enumerate(PRESET_ORDER)}
    jobs.sort(key=lambda j: order_index.get(j.preset.id, 999))
    return jobs
