from __future__ import annotations

import base64
import io
import json
import logging
import random
import os
import re
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

import requests

log = logging.getLogger(__name__)
from PIL import Image

from .models import AppSettings, WildcardEntry
from .repository import _safe_resolve_path, ensure_thumbnail_destination
from .repository import extract_lora_names
from .repository import backup_existing_thumbnail, move_to_trash, safe_replace, thumbnail_backup_destination
from .repository import read_text_file
from .thumbnail_model import lora_names_missing_weights


def friendly_api_error(exc: BaseException, settings: AppSettings | None = None) -> str:
    """接続系の例外を、原因と確認ポイントが分かる日本語メッセージに変換する。

    原因が特定できる例外（接続不可・タイムアウト・HTTPエラー・SSL）だけを
    定型文にし、それ以外は元のメッセージをそのまま返す（情報を消さない）。
    """
    base_url = ""
    if settings is not None:
        base_url = str(getattr(settings, "api_base_url", "") or "").rstrip("/")
    target = base_url or "設定されている API ベースURL"

    if isinstance(exc, requests.exceptions.SSLError):
        return (
            "画像生成 API と SSL で通信できませんでした。\n\n"
            f"接続先: {target}\n\n"
            "https ではなく http で接続する必要がある構成か、証明書の設定を確認してください。"
        )
    # ConnectTimeout は ConnectionError のサブクラスでもあるため、Timeout を先に判定する
    if isinstance(exc, requests.exceptions.Timeout):
        timeout = getattr(settings, "api_timeout_sec", None)
        timeout_text = f"（現在の設定: {timeout} 秒）" if timeout else ""
        return (
            "画像生成 API の応答がタイムアウトしました。\n\n"
            f"接続先: {target}{timeout_text}\n\n"
            "生成に時間がかかっているか、WebUI が停止している可能性があります。\n"
            "WebUI の状態を確認するか、設定のタイムアウト値を延ばしてください。"
        )
    if isinstance(exc, requests.exceptions.ConnectionError):
        return (
            "画像生成 API に接続できませんでした。\n\n"
            f"接続先: {target}\n\n"
            "確認してください:\n"
            "・画像生成 WebUI（Forge / A1111 / Neo）が起動しているか\n"
            "・設定の「API ベースURL」がその WebUI のアドレスになっているか\n"
            "・WebUI 側で API が有効になっているか\n\n"
            "（接続拒否は、そのポートで待ち受けているアプリが無い状態です）"
        )
    if isinstance(exc, requests.exceptions.HTTPError):
        resp = getattr(exc, "response", None)
        status = getattr(resp, "status_code", None)
        status_text = f"HTTP {status}" if status else "HTTP エラー"
        detail = ""
        if resp is not None:
            try:
                body = resp.json()
                if isinstance(body, dict):
                    raw_detail = body.get("detail") or body.get("error") or body.get("errors") or ""
                    if raw_detail:
                        detail = str(raw_detail)
            except Exception:
                pass
            if not detail:
                try:
                    raw_text = str(getattr(resp, "text", "") or "").strip()
                    if raw_text:
                        detail = raw_text[:300]
                except Exception:
                    pass
        detail_block = f"\n\nサーバー詳細:\n{detail}" if detail else ""
        return (
            f"画像生成 API がエラーを返しました（{status_text}）。\n\n"
            f"接続先: {target}{detail_block}\n\n"
            "API ベースURL が WebUI のものか、WebUI 側で API が有効かを確認してください。"
        )
    return str(exc)


class ThumbnailApiClient:
    _RANDOM_WILDCARD_CACHE_MAX = 16

    def __init__(self) -> None:
        self._random_wildcard_cache: OrderedDict[tuple, list[tuple[Path, str]]] = OrderedDict()
        self._random_wildcard_lock = threading.Lock()
        self._last_ensured_preset_id: str | None = None
        self._models_cache: list[dict[str, Any]] | None = None

    def test_connection(self, settings: AppSettings, *, timeout: float | None = None) -> None:
        """API が応答するか確認する。

        L12 修正: 以前は ``raise_for_status()`` だけだったため、プロキシの
        HTML 応答（200 OK だが中身は認証ページ等）でも成功扱いになっていた。
        Content-Type が JSON であることを追加検証する。
        """
        effective_timeout = settings.api_timeout_sec if timeout is None else timeout
        response = requests.get(
            f"{settings.api_base_url.rstrip('/')}/sdapi/v1/options",
            timeout=effective_timeout,
        )
        response.raise_for_status()
        content_type = response.headers.get("Content-Type", "")
        if "json" not in content_type.lower():
            raise ValueError(
                f"API 応答が JSON ではありません (Content-Type: {content_type or 'unknown'})。"
                " API ベースURL が sd-webui のものか確認してください。"
            )
        try:
            data = response.json()
        except Exception as exc:
            raise ValueError(f"API 応答を JSON としてパースできません: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("API 応答が JSON object ではありません。")

    def is_generation_api_available(self, settings: AppSettings) -> bool:
        """Forge/A1111 互換 API の /sdapi/v1/options が JSON object を返すかで起動状態を確認する。"""
        base = settings.api_base_url.rstrip("/")
        timeout = max(0.2, min(2.0, float(settings.api_timeout_sec)))
        try:
            response = requests.get(f"{base}/sdapi/v1/options", timeout=timeout)
            if not response.ok:
                return False
            data = response.json()
            return isinstance(data, dict)
        except (requests.RequestException, ValueError):
            return False

    def check_progress(self, settings: AppSettings) -> dict[str, Any]:
        response = requests.get(
            f"{settings.api_base_url.rstrip('/')}/sdapi/v1/progress",
            timeout=min(settings.api_timeout_sec, 5),
        )
        response.raise_for_status()
        data = response.json()
        return data if isinstance(data, dict) else {}

    def is_generating(self, settings: AppSettings) -> bool:
        try:
            data = self.check_progress(settings)
            state = data.get("state", {})
            return bool(state.get("job_count", 0) > 0)
        except Exception:
            log.debug("Failed to check generation state", exc_info=True)
            return False

    def list_checkpoints(self, settings: AppSettings) -> list[str]:
        response = requests.get(
            f"{settings.api_base_url.rstrip('/')}/sdapi/v1/sd-models",
            timeout=settings.api_timeout_sec,
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list):
            return []

        titles: list[str] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            title = item.get("title")
            model_name = item.get("model_name")
            hash_value = item.get("hash")
            if isinstance(title, str) and title.strip():
                titles.append(title.strip())
            elif isinstance(model_name, str) and model_name.strip():
                if isinstance(hash_value, str) and hash_value.strip():
                    titles.append(f"{model_name.strip()} [{hash_value.strip()}]")
                else:
                    titles.append(model_name.strip())
        return sorted(dict.fromkeys(titles))

    def request_txt2img(self, settings: AppSettings, payload: dict[str, Any]) -> dict[str, Any]:
        response = requests.post(
            f"{settings.api_base_url.rstrip('/')}/sdapi/v1/txt2img",
            json=payload,
            timeout=settings.api_timeout_sec,
        )
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("API response is not a JSON object.")
        return data

    def generate_thumbnail(self, settings: AppSettings, entry: WildcardEntry,
                           lora_weight_names: set[str] | None = None) -> Path:
        content = entry.content
        if not content.strip():
            content = read_text_file(Path(entry.abs_path))
        body = self._pick_prompt(content)
        if not body.strip():
            raise ValueError(f"サムネイル生成対象の本文が空です: {entry.abs_path}")

        if settings.thumbnail_random_wildcard and settings.thumbnail_random_wildcard_root:
            random_prompt = self._pick_random_wildcard(
                settings.thumbnail_random_wildcard_root, entry.abs_path, lora_weight_names
            )
            if random_prompt:
                body = f"{random_prompt}, {body}"

        prompt = self._compose_prompt(settings.generation_prompt_prefix, body)
        if not prompt:
            raise ValueError("サムネイル生成に使うプロンプトがありません。")

        payload: dict[str, Any] = {
            "prompt": prompt,
            "negative_prompt": settings.generation_negative_prompt,
            "steps": settings.generation_steps,
            "cfg_scale": settings.generation_cfg_scale,
            "width": settings.generation_width,
            "height": settings.generation_height,
            "sampler_name": settings.generation_sampler_name,
            "batch_size": 1,
            "n_iter": 1,
        }

        try:
            extra_payload = json.loads(settings.generation_extra_payload_json or "{}")
        except json.JSONDecodeError as exc:
            raise ValueError(f"追加 API payload の JSON が不正です: {exc}") from exc
        if not isinstance(extra_payload, dict):
            raise ValueError("追加 API payload は JSON object で入力してください。")
        payload.update(extra_payload)

        if settings.generation_adetailer_enabled:
            scripts = payload.get("alwayson_scripts")
            if scripts is None:
                scripts = {}
                payload["alwayson_scripts"] = scripts
            elif not isinstance(scripts, dict):
                raise ValueError("追加 API payload の alwayson_scripts は JSON object で指定してください。")
            # ユーザーが追加 payload で独自の ADetailer 設定を指定している場合は上書きしない
            scripts.setdefault("ADetailer", {
                "args": [{"ad_model": "face_yolov8n.pt"}]
            })

        data = self.request_txt2img(settings, payload)
        images = data.get("images") or []
        if not images:
            raise ValueError("API から画像が返りませんでした。")

        image_bytes = base64.b64decode(images[0].split(",", 1)[-1])
        image = Image.open(io.BytesIO(image_bytes)).convert("RGB")

        destination = ensure_thumbnail_destination(Path(settings.thumbnail_root), entry.rel_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=f".{destination.stem}.", suffix=".webp.tmp", dir=destination.parent)
        os.close(fd)
        try:
            image.save(temp_name, "WEBP", quality=82, method=6)
            # C4: 上書き前に前世代を退避する（新規カードのプレビュー用一時パスは対象外）
            if "_preview_thumbs" not in Path(entry.rel_path).parts:
                try:
                    backup_existing_thumbnail(
                        destination,
                        thumbnail_backup_destination(Path(settings.thumbnail_root), entry.rel_path),
                    )
                except Exception as exc:
                    raise RuntimeError(
                        f"前回のサムネイルを退避できなかったため上書きを中止しました: {exc}"
                    ) from exc
            safe_replace(temp_name, destination)
        except Exception:
            move_to_trash(temp_name)
            raise
        return destination

    @staticmethod
    def _normalize_model_title(title: str) -> str:
        return re.sub(r"\s*\[[0-9a-f]{8,}\]$", "", (title or "").strip(), flags=re.IGNORECASE).strip()

    @staticmethod
    def _module_search_roots(settings: AppSettings, extra_roots: list[Path] | None = None) -> list[Path]:
        roots: list[Path] = []
        if extra_roots:
            roots.extend(extra_roots)
        lora_root = (settings.lora_root or "").strip()
        if lora_root:
            lr = Path(lora_root)
            # 例: H:\StabilityMatrix\Models\Lora -> H:\StabilityMatrix\Models\{VAE,TextEncoders} と Packages\Neo\models
            models_dir = lr.parent
            if models_dir.is_dir():
                for sub in ("VAE", "TextEncoders", "text_encoder"):
                    cand = models_dir / sub
                    if cand.is_dir():
                        roots.append(cand)
                sm_root = models_dir.parent
                neo_models = sm_root / "Packages" / "Neo" / "models"
                if neo_models.is_dir():
                    roots.append(neo_models)
        for fallback in (
            Path(r"H:\StabilityMatrix\Packages\Neo\models"),
            Path(r"H:\StabilityMatrix\Models\VAE"),
            Path(r"H:\StabilityMatrix\Models\TextEncoders"),
        ):
            if fallback.is_dir() and fallback not in roots:
                roots.append(fallback)
        return roots

    def _find_module_path(self, module_name: str, search_roots: list[Path]) -> str:
        target = f"{module_name}.safetensors".casefold()
        for root in search_roots:
            try:
                for path in sorted(root.rglob("*.safetensors")):
                    if path.name.casefold() == target:
                        return str(path)
            except OSError:
                continue
        raise RuntimeError(f"必要なモジュールが見つかりません: {module_name}.safetensors")

    def _get_options(self, settings: AppSettings) -> dict[str, Any]:
        response = requests.get(
            f"{settings.api_base_url.rstrip('/')}/sdapi/v1/options",
            timeout=max(10, min(int(settings.api_timeout_sec), 60)),
        )
        response.raise_for_status()
        data = response.json()
        return data if isinstance(data, dict) else {}

    def _post_options(self, settings: AppSettings, payload: dict[str, Any]) -> None:
        response = requests.post(
            f"{settings.api_base_url.rstrip('/')}/sdapi/v1/options",
            json=payload,
            timeout=max(120, int(settings.api_timeout_sec)),
        )
        response.raise_for_status()

    def _get_sd_models(self, settings: AppSettings) -> list[dict[str, Any]]:
        if self._models_cache is None:
            response = requests.get(
                f"{settings.api_base_url.rstrip('/')}/sdapi/v1/sd-models",
                timeout=max(30, min(int(settings.api_timeout_sec), 300)),
            )
            response.raise_for_status()
            data = response.json()
            self._models_cache = [m for m in data if isinstance(m, dict)] if isinstance(data, list) else []
        return self._models_cache

    def _match_preset_checkpoint(self, models: list[dict[str, Any]], preset) -> dict[str, Any] | None:
        target_hash = (preset.model_hash or "").strip().lower()
        target_hint = (preset.model_name_hint or "").strip().lower()
        if target_hash:
            for m in models:
                mh = str(m.get("hash") or "").strip().lower()
                if mh and (mh == target_hash or mh.startswith(target_hash) or target_hash.startswith(mh)):
                    return m
                title = str(m.get("title") or "")
                hm = re.search(r"\[([0-9a-f]{8,})\]$", title, flags=re.IGNORECASE)
                if hm and (hm.group(1).lower().startswith(target_hash) or target_hash.startswith(hm.group(1).lower())):
                    return m
        if target_hint:
            for m in models:
                name = str(m.get("model_name") or "").strip().lower()
                title = self._normalize_model_title(str(m.get("title") or "")).lower()
                if name == target_hint or target_hint in name or target_hint in title:
                    return m
        return None

    def ensure_preset_model(
        self,
        settings: AppSettings,
        preset,
        *,
        module_search_roots: list[Path] | None = None,
    ) -> str:
        """プリセットのチェックポイントと forge_additional_modules を揃える。

        Anima 以外のプリセットへ切り替える際は forge_additional_modules を空配列へ戻し、
        qwen_image_vae / qwen_3_06b_base の残留による生成エラーを防ぐ。
        """
        if self._last_ensured_preset_id == preset.id:
            return preset.model_name_hint
        models = self._get_sd_models(settings)
        hit = self._match_preset_checkpoint(models, preset)
        if hit is None:
            raise RuntimeError(
                f"プリセット「{preset.label}」のモデルが見つかりません: "
                f"{preset.model_name_hint} (hash {preset.model_hash})"
            )
        target_title = str(hit.get("title") or "")
        opts = self._get_options(settings)
        current_title = str(opts.get("sd_model_checkpoint") or "")
        if self._normalize_model_title(current_title).casefold() != self._normalize_model_title(target_title).casefold():
            log.info("サムネイル生成チェックポイントを切替: %s -> %s", current_title, target_title)
            self._post_options(settings, {"sd_model_checkpoint": target_title})
            opts = self._get_options(settings)

        if "forge_additional_modules" in opts or preset.additional_modules:
            current_modules = opts.get("forge_additional_modules") or []
            current_stems = sorted(Path(str(x)).stem.casefold() for x in current_modules)
            target_stems = sorted(m.casefold() for m in preset.additional_modules)
            if current_stems != target_stems:
                if preset.additional_modules:
                    roots = self._module_search_roots(settings, module_search_roots)
                    resolved = [self._find_module_path(name, roots) for name in preset.additional_modules]
                    log.info("forge_additional_modules を設定: %s", resolved)
                    self._post_options(settings, {"forge_additional_modules": resolved})
                else:
                    log.info("forge_additional_modules をクリア（%s用）", preset.label)
                    self._post_options(settings, {"forge_additional_modules": []})

        self._last_ensured_preset_id = preset.id
        return target_title

    @staticmethod
    def _append_manifest(manifest_path: Path | None, record: dict[str, Any]) -> None:
        if manifest_path is None:
            return
        try:
            manifest_path.parent.mkdir(parents=True, exist_ok=True)
            with manifest_path.open("a", encoding="utf-8") as mf:
                mf.write(json.dumps(record, ensure_ascii=False) + "\n")
                mf.flush()
        except OSError:
            log.debug("サムネイル生成 manifest の書き込みに失敗: %s", manifest_path, exc_info=True)

    def generate_thumbnail_with_preset(
        self,
        settings: AppSettings,
        entry: WildcardEntry,
        preset,
        *,
        character_tag: str | None = None,
        character_source: str = "",
        manifest_path: Path | None = None,
    ) -> Path:
        """ベースモデル別プリセット＋指定キャラタグでサムネイルを生成・保存する。"""
        from .thumbnail_presets import compose_preset_prompt

        started = time.monotonic()
        content = entry.content
        if not content.strip():
            content = read_text_file(Path(entry.abs_path))
        body = " ".join(line.strip() for line in content.splitlines() if line.strip() and not line.strip().startswith("#"))
        if not body:
            body = self._pick_prompt(content)
        if not body.strip():
            raise ValueError(f"サムネイル生成対象の本文が空です: {entry.abs_path}")

        prompt = compose_preset_prompt(preset, body, character_tag)
        if not prompt:
            raise ValueError("サムネイル生成に使うプロンプトがありません。")

        payload: dict[str, Any] = {
            "prompt": prompt,
            "negative_prompt": preset.negative_prompt,
            "steps": int(preset.steps),
            "sampler_name": preset.sampler_name,
            "cfg_scale": float(preset.cfg_scale),
            "width": int(preset.width),
            "height": int(preset.height),
            "n_iter": 1,
            "batch_size": 1,
            "seed": int(preset.seed),
        }
        if preset.scheduler:
            payload["scheduler"] = preset.scheduler
        if preset.distilled_cfg_scale is not None:
            payload["distilled_cfg_scale"] = float(preset.distilled_cfg_scale)
        if preset.rng_type:
            payload["rng_type"] = preset.rng_type
        if preset.adetailer_enabled:
            payload["alwayson_scripts"] = {"ADetailer": {"args": [{"ad_model": "face_yolov8n.pt"}]}}

        try:
            model_title = self.ensure_preset_model(settings, preset)
            data = self.request_txt2img(settings, payload)
            images = data.get("images") or []
            if not images:
                raise ValueError("API から画像が返りませんでした。")
            image_bytes = base64.b64decode(images[0].split(",", 1)[-1])
            image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
            target_size = (int(preset.save_width), int(preset.save_height))
            if target_size[0] > 0 and target_size[1] > 0 and image.size != target_size:
                image = image.resize(target_size, Image.LANCZOS)

            destination = ensure_thumbnail_destination(Path(settings.thumbnail_root), entry.rel_path)
            destination.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(prefix=f".{destination.stem}.", suffix=".webp.tmp", dir=destination.parent)
            os.close(fd)
            try:
                image.save(temp_name, "WEBP", quality=int(preset.webp_quality))
                if "_preview_thumbs" not in Path(entry.rel_path).parts:
                    try:
                        backup_existing_thumbnail(
                            destination,
                            thumbnail_backup_destination(Path(settings.thumbnail_root), entry.rel_path),
                        )
                    except Exception as exc:
                        raise RuntimeError(
                            f"前回のサムネイルを退避できなかったため上書きを中止しました: {exc}"
                        ) from exc
                safe_replace(temp_name, destination)
            except Exception:
                move_to_trash(temp_name)
                raise

            actual_seed = int(preset.seed)
            raw_info = data.get("info")
            if isinstance(raw_info, str) and raw_info.strip():
                try:
                    info_obj = json.loads(raw_info)
                    if isinstance(info_obj, dict) and isinstance(info_obj.get("seed"), int):
                        actual_seed = info_obj["seed"]
                except Exception:
                    pass

            self._append_manifest(
                manifest_path,
                {
                    "rel": entry.rel_path,
                    "status": "ok",
                    "preset": preset.id,
                    "model": model_title,
                    "seed": actual_seed,
                    "seconds": round(time.monotonic() - started, 2),
                    "out": str(destination),
                    "character": character_tag,
                    "character_source": character_source,
                },
            )
            return destination
        except Exception as exc:
            self._append_manifest(
                manifest_path,
                {
                    "rel": entry.rel_path,
                    "status": "fail",
                    "preset": preset.id,
                    "error": str(exc)[:400],
                    "character": character_tag,
                    "character_source": character_source,
                },
            )
            raise

    @staticmethod
    def _compose_prompt(prefix: str, body: str) -> str:
        prefix = prefix.strip()
        body = body.strip()
        if prefix and body:
            return f"{prefix}, {body}"
        return prefix or body

    @staticmethod
    def _pick_prompt(content: str) -> str:
        for raw_line in content.splitlines():
            line = raw_line.strip()
            if line and not line.startswith("#"):
                return line
        return ""

    def _pick_random_wildcard(self, folder: str, exclude_path: str,
                              lora_weight_names: set[str] | None = None) -> str:
        """指定フォルダからランダムに wildcard を1つ選び、先頭プロンプト行を返す。"""
        root = Path(folder)
        if not root.is_dir():
            return ""
        exclude_resolved = _safe_resolve_path(Path(exclude_path))
        all_files = sorted(root.glob("*.txt"), key=lambda p: p.name.casefold())
        if not all_files:
            return ""

        file_sigs: list[tuple[str, int, int]] = []
        for path in all_files:
            try:
                st = path.stat()
                file_sigs.append((path.name, st.st_mtime_ns, st.st_size))
            except OSError:
                continue
        if not file_sigs:
            return ""

        weight_key = frozenset(lora_weight_names) if lora_weight_names is not None else None
        cache_key = (str(_safe_resolve_path(root)), tuple(file_sigs), weight_key)

        with self._random_wildcard_lock:
            eligible = self._random_wildcard_cache.get(cache_key)
            if eligible is not None:
                self._random_wildcard_cache.move_to_end(cache_key)

        if eligible is None:
            built: list[tuple[Path, str]] = []
            total = lost = 0
            for candidate in all_files:
                try:
                    text = read_text_file(candidate)
                except OSError:
                    continue
                prompt = self._pick_prompt(text)
                if not prompt:
                    continue
                total += 1
                if lora_weight_names is not None and lora_names_missing_weights(
                    extract_lora_names(text), lora_weight_names
                ):
                    lost += 1
                    continue
                built.append((_safe_resolve_path(candidate), prompt))
            with self._random_wildcard_lock:
                self._random_wildcard_cache[cache_key] = built
                self._random_wildcard_cache.move_to_end(cache_key)
                while len(self._random_wildcard_cache) > self._RANDOM_WILDCARD_CACHE_MAX:
                    self._random_wildcard_cache.popitem(last=False)
            eligible = built
            if not eligible and lora_weight_names is not None:
                log.info("ランダム合成候補がすべてLOST: total=%d lost=%d", total, lost)
                return ""

        filtered = [pair for pair in eligible if pair[0] != exclude_resolved]
        if not filtered:
            return ""
        return random.choice(filtered)[1]
