from __future__ import annotations

import copy
import json
import random
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests

from .repository import extract_lora_names


class ComfyUIClientError(RuntimeError):
    """ComfyUI API 連携またはワークフロー変換時のエラー。"""


_POSITIVE_NODE_TYPES = (
    "Text (LoraManager)",
    "Prompt (LoraManager)",
    "CLIPTextEncode",
)


def _normalize_base_url(base_url: str) -> str:
    url = (base_url or "").strip().rstrip("/")
    if not url:
        raise ComfyUIClientError("ComfyUI URL が設定されていません。")
    if not url.startswith(("http://", "https://")):
        url = "http://" + url
    return url


def _is_widget_input(spec: Any) -> bool:
    if not isinstance(spec, (list, tuple)) or not spec:
        return False
    stype = spec[0]
    opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
    if opts.get("socketless", False):
        return False
    if opts.get("forceInput", False):
        return False
    if isinstance(stype, list):
        return True
    s = str(stype)
    if s in ("INT", "FLOAT", "STRING", "BOOLEAN", "COMBO"):
        return True
    if "AUTOCOMPLETE_TEXT_" in s:
        return True
    return False


def _find_positive_node(workflow: dict[str, Any]) -> dict[str, Any]:
    nodes = workflow.get("nodes") or []
    by_id = {n["id"]: n for n in nodes if isinstance(n, dict) and "id" in n}
    links = {
        link[0]: link
        for link in (workflow.get("links") or [])
        if isinstance(link, list) and len(link) >= 5
    }

    # 1. Explicit title match on supported text/prompt nodes
    for node in nodes:
        if node.get("mode", 0) in (2, 4):
            continue
        ntype = str(node.get("type", ""))
        title = str(node.get("title", "")).lower()
        if ntype in _POSITIVE_NODE_TYPES and (
            "wildcard deck" in title or "positive" in title
        ):
            return node

    # 2. Trace backwards from KSampler.positive link
    def trace_text_node(node_id: Any, seen: set[Any]) -> dict[str, Any] | None:
        if node_id in seen:
            return None
        seen.add(node_id)
        node = by_id.get(node_id)
        if node is None:
            return None
        ntype = str(node.get("type", ""))
        if ntype in ("Text (LoraManager)", "Prompt (LoraManager)"):
            return node
        for inp in node.get("inputs") or []:
            if inp.get("link") is not None:
                link = links.get(inp["link"])
                if link is not None and inp.get("name") in ("text", "string"):
                    found = trace_text_node(link[1], seen)
                    if found is not None:
                        return found
        if ntype == "CLIPTextEncode":
            return node
        return None

    for node in nodes:
        if "ksampler" in str(node.get("type", "")).lower():
            for inp in node.get("inputs") or []:
                if inp.get("name") == "positive" and inp.get("link") is not None:
                    link = links.get(inp["link"])
                    if link is not None:
                        found = trace_text_node(link[1], set())
                        if found is not None:
                            return found

    raise ComfyUIClientError(
        "ワークフロー内に Positive プロンプト入力ノードが見つかりません。"
    )


def _inject_positive_prompt(node: dict[str, Any], positive_prompt: str) -> None:
    wv = list(node.get("widgets_values") or [])
    widget_ids = (node.get("properties") or {}).get("__lm_widget_ids")
    if isinstance(widget_ids, list) and "text" in widget_ids:
        idx = widget_ids.index("text")
        while len(wv) <= idx:
            wv.append("")
        wv[idx] = positive_prompt
    elif (
        len(wv) >= 2
        and isinstance(wv[0], dict)
        and wv[0].get("textWidgetName") == "text"
    ):
        wv[1] = positive_prompt
    elif wv:
        wv[0] = positive_prompt
    else:
        wv = [positive_prompt]
    node["widgets_values"] = wv


def _build_node_inputs(
    node: dict[str, Any],
    node_info: dict[str, Any],
    links_by_id: dict[Any, list[Any]],
    randomize_seed: bool | None,
) -> tuple[dict[str, Any], int | None]:
    inputs: dict[str, Any] = {}
    linked_names: set[str] = set()
    used_seed: int | None = None

    for inp in node.get("inputs") or []:
        lid = inp.get("link")
        if lid is None:
            continue
        link = links_by_id.get(lid)
        if link is None:
            continue
        name = inp.get("name")
        if name:
            inputs[name] = [str(link[1]), link[2]]
            linked_names.add(name)

    ctype = str(node.get("type", ""))
    wv = list(node.get("widgets_values") or [])

    # Special case: Power Lora Loader (rgthree) dynamic lora_N dicts
    if ctype == "Power Lora Loader (rgthree)":
        idx = 1
        for val in wv:
            if isinstance(val, dict) and "lora" in val:
                inputs[f"lora_{idx}"] = {
                    "on": bool(val.get("on", False)),
                    "lora": val.get("lora"),
                    "strength": float(val.get("strength", 1.0)),
                    "strengthTwo": val.get("strengthTwo"),
                }
                idx += 1
        return inputs, used_seed

    # Special case: LoraManager nodes carrying __lm_widget_ids
    widget_ids = (node.get("properties") or {}).get("__lm_widget_ids")
    if isinstance(widget_ids, list) and widget_ids:
        for wid, val in zip(widget_ids, wv):
            if not isinstance(wid, str) or wid.startswith("__lm_autocomplete_meta_"):
                continue
            if wid not in linked_names:
                inputs[wid] = val
        return inputs, used_seed

    # General LiteGraph widget mapping using live /object_info
    input_def = node_info.get("input") or {}
    input_order = node_info.get("input_order") or {}
    wi = 0
    for sec in ("required", "optional"):
        sec_def = input_def.get(sec) or {}
        ordered_keys = input_order.get(sec) or list(sec_def.keys())
        for key in ordered_keys:
            spec = sec_def.get(key)
            if not _is_widget_input(spec):
                continue
            opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
            if wi >= len(wv):
                continue
            val = wv[wi]
            wi += 1
            ctrl = None
            if opts.get("control_after_generate"):
                if wi < len(wv):
                    ctrl = wv[wi]
                    wi += 1
            if key in linked_names:
                continue
            if key in ("seed", "noise_seed") and isinstance(val, (int, float)):
                should_rand = randomize_seed is True or (
                    randomize_seed is None
                    and ctrl in ("randomize", "increment", "decrement")
                )
                if should_rand:
                    val = random.randint(1, 2**32 - 1)
                else:
                    val = int(val)
                used_seed = val
            inputs[key] = val

    return inputs, used_seed


def workflow_to_api_prompt(
    workflow: dict[str, Any],
    positive_prompt: str,
    object_info: dict[str, Any],
    randomize_seed: bool | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    wf_copy = copy.deepcopy(workflow)
    nodes = wf_copy.get("nodes") or []
    if not isinstance(nodes, list) or not nodes:
        raise ComfyUIClientError("ワークフローにノードが含まれていません。")

    pos_node = _find_positive_node(wf_copy)
    _inject_positive_prompt(pos_node, positive_prompt)

    links_by_id = {
        link[0]: link
        for link in (wf_copy.get("links") or [])
        if isinstance(link, list) and len(link) >= 5
    }

    api_prompt: dict[str, Any] = {}
    used_seed: int | None = None
    for node in nodes:
        if not isinstance(node, dict) or "id" not in node:
            continue
        if node.get("mode", 0) in (2, 4):
            continue
        ctype = str(node.get("type", ""))
        node_info = object_info.get(ctype)
        if node_info is None:
            raise ComfyUIClientError(
                f"ComfyUI にノード '{ctype}' が見つかりません。"
            )
        inputs, node_seed = _build_node_inputs(
            node, node_info, links_by_id, randomize_seed
        )
        if node_seed is not None:
            used_seed = node_seed
        entry: dict[str, Any] = {"class_type": ctype, "inputs": inputs}
        if node.get("title"):
            entry["_meta"] = {"title": node["title"]}
        api_prompt[str(node["id"])] = entry

    summary = {
        "positive_node_id": str(pos_node["id"]),
        "seed": used_seed,
        "lora_count": len(extract_lora_names(positive_prompt)),
    }
    return api_prompt, wf_copy, summary


def test_comfyui_connection(base_url: str, timeout_sec: int = 5) -> dict[str, Any]:
    url = urljoin(_normalize_base_url(base_url) + "/", "system_stats")
    try:
        resp = requests.get(url, timeout=timeout_sec)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        raise ComfyUIClientError(f"ComfyUI 接続エラー ({url}): {exc}") from exc
    if not isinstance(data, dict):
        raise ComfyUIClientError("ComfyUI から不正な応答が返されました。")
    return data


def send_prompt_to_comfyui(
    base_url: str,
    workflow_path: str | Path,
    positive_prompt: str,
    timeout_sec: int = 15,
    randomize_seed: bool | None = None,
) -> dict[str, Any]:
    root = _normalize_base_url(base_url)
    wf_file = Path(str(workflow_path or "").strip())
    if not str(workflow_path or "").strip():
        raise ComfyUIClientError(
            "ComfyUI ワークフローJSONが未設定です。設定 → 共通設定 → ComfyUIワークフロー を指定してください。"
        )
    if not wf_file.is_file():
        raise ComfyUIClientError(
            f"ComfyUI ワークフローファイルが見つかりません: {wf_file}"
        )

    try:
        with wf_file.open("r", encoding="utf-8") as fh:
            workflow = json.load(fh)
    except Exception as exc:
        raise ComfyUIClientError(
            f"ワークフローJSONの読み込みに失敗しました: {exc}"
        ) from exc

    try:
        info_resp = requests.get(f"{root}/object_info", timeout=timeout_sec)
        info_resp.raise_for_status()
        object_info = info_resp.json()
    except Exception as exc:
        raise ComfyUIClientError(
            f"ComfyUI のノード情報取得に失敗しました ({root}): {exc}"
        ) from exc

    api_prompt, updated_wf, summary = workflow_to_api_prompt(
        workflow, positive_prompt, object_info, randomize_seed=randomize_seed
    )

    payload = {
        "prompt": api_prompt,
        "client_id": "wildcard_deck",
        "extra_data": {"extra_pnginfo": {"workflow": updated_wf}},
    }
    try:
        resp = requests.post(f"{root}/prompt", json=payload, timeout=timeout_sec)
        body = resp.json()
    except Exception as exc:
        raise ComfyUIClientError(f"ComfyUI 送信に失敗しました: {exc}") from exc

    if resp.status_code >= 400 or body.get("error") or body.get("node_errors"):
        err = body.get("error") or body.get("node_errors") or f"HTTP {resp.status_code}"
        raise ComfyUIClientError(f"ComfyUI がジョブを拒否しました: {err}")

    return {"prompt_id": body.get("prompt_id", ""), **summary}
