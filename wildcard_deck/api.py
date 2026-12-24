from __future__ import annotations

import base64
import io
import json
import logging
import random
import os
import tempfile
import time
from pathlib import Path
from typing import Any

import requests

log = logging.getLogger(__name__)
from PIL import Image

from .models import AppSettings, WildcardEntry
from .repository import ensure_thumbnail_destination
from .repository import extract_lora_names
from .repository import backup_existing_thumbnail, thumbnail_backup_destination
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
    if isinstance(exc, requests.exceptions.Timeout):
        timeout = getattr(settings, "api_timeout_sec", None)
        timeout_text = f"（現在の設定: {timeout} 秒）" if timeout else ""
        return (
            "画像生成 API の応答がタイムアウトしました。\n\n"
            f"接続先: {target}{timeout_text}\n\n"
            "生成に時間がかかっているか、WebUI が停止している可能性があります。\n"
            "WebUI の状態を確認するか、設定のタイムアウト値を延ばしてください。"
        )
    if isinstance(exc, requests.exceptions.HTTPError):
        status = getattr(getattr(exc, "response", None), "status_code", None)
        status_text = f"HTTP {status}" if status else "HTTP エラー"
        return (
            f"画像生成 API がエラーを返しました（{status_text}）。\n\n"
            f"接続先: {target}\n\n"
            "API ベースURL が WebUI のものか、WebUI 側で API が有効かを確認してください。"
        )
    return str(exc)


class ThumbnailApiClient:
    def __init__(self) -> None:
        self._random_wildcard_cache: dict[tuple[str, int, float, frozenset[str] | None], list[tuple[Path, str]]] = {}

    def test_connection(self, settings: AppSettings) -> None:
        """API が応答するか確認する。

        L12 修正: 以前は ``raise_for_status()`` だけだったため、プロキシの
        HTML 応答（200 OK だが中身は認証ページ等）でも成功扱いになっていた。
        Content-Type が JSON であることを追加検証する。
        """
        response = requests.get(
            f"{settings.api_base_url.rstrip('/')}/sdapi/v1/options",
            timeout=settings.api_timeout_sec,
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
        """Forge/A1111互換APIまたはComfyUIのread-only endpointで起動状態を確認する。"""
        base = settings.api_base_url.rstrip("/")
        deadline = time.monotonic() + max(0.2, min(2.0, float(settings.api_timeout_sec)))
        for endpoint in ("/sdapi/v1/options", "/system_stats", "/queue"):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                response = requests.get(f"{base}{endpoint}", timeout=remaining)
                if response.ok:
                    return True
            except requests.RequestException:
                continue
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

        extra_payload = json.loads(settings.generation_extra_payload_json or "{}")
        if not isinstance(extra_payload, dict):
            raise ValueError("追加 API payload は JSON object で入力してください。")
        payload.update(extra_payload)

        if settings.generation_adetailer_enabled:
            payload.setdefault("alwayson_scripts", {})
            payload["alwayson_scripts"]["ADetailer"] = {
                "args": [{"ad_model": "face_yolov8n.pt"}]
            }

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
            os.replace(temp_name, destination)
        except Exception:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
        return destination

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
        """指定フォルダからランダムに wildcard を1つ選び、先頭プロンプト行を返す。

        M6 修正: 以前は ``encoding="utf-8"`` 固定で cp932 ファイルで落ちた。
        Repository 側のフォールバックリーダと同じ挙動にするため、
        3エンコーディングを順に試す。
        M7 修正: 除外パスの比較を resolve() 済みで行う。
        【WinError 6 対策】resolve() は OSError を投げうるので try/except で保護。
        """
        root = Path(folder)
        if not root.is_dir():
            return ""
        try:
            try:
                exclude_resolved = Path(exclude_path).resolve(strict=False)
            except (OSError, ValueError):
                exclude_resolved = Path(exclude_path).absolute()
        except Exception:
            log.debug("Failed to resolve exclude path: %s", exclude_path, exc_info=True)
            exclude_resolved = Path(exclude_path)
        candidates: list[Path] = []
        for p in root.glob("*.txt"):
            try:
                try:
                    p_resolved = p.resolve(strict=False)
                except (OSError, ValueError):
                    p_resolved = p.absolute()
                if p_resolved != exclude_resolved:
                    candidates.append(p)
            except Exception:
                log.debug("Failed to resolve path: %s", p, exc_info=True)
                if str(p) != exclude_path:
                    candidates.append(p)
        if not candidates:
            return ""
        if lora_weight_names is not None:
            cache_files = list(root.glob("*.txt"))
            max_mtime = max((path.stat().st_mtime_ns for path in cache_files), default=0)
            cache_key = (str(root.resolve()), len(cache_files), max_mtime, frozenset(lora_weight_names))
            eligible = self._random_wildcard_cache.get(cache_key)
            if eligible is None:
                eligible = []
                total = lost = 0
                for candidate in root.glob("*.txt"):
                    text = read_text_file(candidate)
                    prompt = self._pick_prompt(text)
                    if not prompt:
                        continue
                    total += 1
                    if lora_names_missing_weights(extract_lora_names(text), lora_weight_names):
                        lost += 1
                        continue
                    eligible.append((candidate, prompt))
                self._random_wildcard_cache[cache_key] = eligible
                if not eligible:
                    log.info("ランダム合成候補がすべてLOST: total=%d lost=%d", total, lost)
                    return ""
            excluded = Path(exclude_path)
            eligible = [pair for pair in eligible if pair[0].resolve() != exclude_resolved]
            if not eligible:
                return ""
            return random.choice(eligible)[1]
        chosen = random.choice(candidates)
        # M6/B1: repository.read_text_file へ一本化
        content = read_text_file(chosen)
        for line in content.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                return line
        return ""
