from __future__ import annotations

import copy
import json
import random
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin

import requests

from .repository import extract_lora_names


class ComfyUIClientError(RuntimeError):
    """ComfyUI API 連携またはワークフロー変換時のエラー。"""


_OBJECT_INFO_CACHE: dict[tuple[str, str], dict[str, Any]] = {}

_POSITIVE_NODE_TYPES = (
    "Text (LoraManager)",
    "Prompt (LoraManager)",
    "CLIPTextEncode",
    "CLIPTextEncodeSDXL",
    "CLIPTextEncodeFlux",
    "ImpactWildcardEncode",
)

_TEXT_INPUT_KEYS = (
    "text",
    "prompt",
    "text_g",
    "text_l",
    "clip_l",
    "t5xxl",
    "positive",
    "string",
    "wildcard_text",
    "populated_text",
    "value",
)

_TRACE_LINK_KEYS = (
    "positive",
    "conditioning",
    "guider",
    "text",
    "string",
    "prompt",
    "text_g",
    "text_l",
    "clip_l",
    "t5xxl",
    "wildcard_text",
    "populated_text",
)

_DUAL_TEXT_PAIRS = (
    ("text_g", "text_l"),
    ("clip_l", "t5xxl"),
)

_FRONTEND_ONLY_NODE_TYPES = frozenset(
    {
        "Note",
        "MarkdownNote",
        "Reroute",
        "PrimitiveNode",
        "Label (rgthree)",
        "Bookmark (rgthree)",
        "Fast Groups Bypasser (rgthree)",
        "Fast Groups Muter (rgthree)",
        "Fast Bypasser (rgthree)",
        "Fast Muter (rgthree)",
        "Fast Actions Button (rgthree)",
        "Mute / Bypass Repeater (rgthree)",
        "Display Any (rgthree)",
        "SetNode",
        "GetNode",
    }
)

_LORA_SYNTAX_NODE_TYPES = frozenset(
    {
        "LoRA Text Loader (LoraManager)",
        "Lora Loader (LoraManager)",
        "ImpactWildcardEncode",
        "Efficient Loader",
        "Eff. Loader SDXL",
        "LoraTagLoader",
        "A1111Prompt",
    }
)


def clear_object_info_cache() -> None:
    """Clear the cached per-node ComfyUI /object_info responses."""
    _OBJECT_INFO_CACHE.clear()


def _normalize_base_url(base_url: str) -> str:
    url = (base_url or "").strip().rstrip("/")
    if not url:
        raise ComfyUIClientError("ComfyUI URL が設定されていません。")
    if not url.startswith(("http://", "https://")):
        url = "http://" + url
    return url


def _is_api_workflow(workflow: dict[str, Any]) -> bool:
    if isinstance(workflow.get("nodes"), list):
        return False
    if not isinstance(workflow, dict) or not workflow:
        return False
    return any(
        isinstance(val, dict) and "class_type" in val and isinstance(val.get("inputs"), dict)
        for val in workflow.values()
    )


def _is_link_ref(val: Any) -> bool:
    return (
        isinstance(val, list)
        and len(val) == 2
        and isinstance(val[0], (str, int))
        and isinstance(val[1], int)
        and not isinstance(val[1], bool)
    )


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


def _is_text_widget_spec(spec: Any) -> bool:
    if not isinstance(spec, (list, tuple)) or not spec:
        return False
    opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
    if opts.get("socketless", False) or opts.get("forceInput", False):
        return False
    s = str(spec[0])
    return s == "STRING" or "AUTOCOMPLETE_TEXT_" in s


def _supports_lora_tags(api_prompt: dict[str, Any]) -> bool:
    for entry in api_prompt.values():
        if not isinstance(entry, dict):
            continue
        ctype = str(entry.get("class_type", ""))
        if ctype in _LORA_SYNTAX_NODE_TYPES:
            return True
        low = ctype.lower()
        if any(tok in low for tok in ("loratext", "loratag", "lora_tag", "wildcardencode")):
            return True
    return False


def _title_matches_positive(title: str) -> bool:
    low = (title or "").lower()
    if "wildcard deck" in low:
        return True
    return "positive" in low and "negative" not in low


def _is_sampler_or_guider_type(ctype: str) -> bool:
    low = (ctype or "").lower()
    return any(tok in low for tok in ("ksampler", "sampler", "guider", "detailer"))


def _fetch_node_object_info(
    root: str, class_types: set[str], timeout_sec: int
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    to_fetch: list[str] = []
    for ctype in sorted(class_types):
        if not ctype or ctype in _FRONTEND_ONLY_NODE_TYPES:
            continue
        cached = _OBJECT_INFO_CACHE.get((root, ctype))
        if cached is not None:
            result[ctype] = cached
        else:
            to_fetch.append(ctype)

    if not to_fetch:
        return result

    with requests.Session() as session:
        for ctype in to_fetch:
            encoded = quote(ctype, safe="")
            url = f"{root}/object_info/{encoded}"
            try:
                resp = session.get(url, timeout=timeout_sec)
                resp.raise_for_status()
                payload = resp.json()
            except Exception as exc:
                raise ComfyUIClientError(
                    f"ComfyUI のノード情報取得に失敗しました ({root}, {ctype}): {exc}"
                ) from exc
            if isinstance(payload, dict) and ctype in payload and isinstance(payload[ctype], dict):
                _OBJECT_INFO_CACHE[(root, ctype)] = payload[ctype]
                result[ctype] = payload[ctype]
    return result


# ---------------------------------------------------------------------------
# API-format workflow handling (ComfyUI "Export (API)")
# ---------------------------------------------------------------------------

def _api_node_text_keys(node: dict[str, Any]) -> list[str]:
    inputs = node.get("inputs") or {}
    if not isinstance(inputs, dict):
        return []
    found: list[str] = []
    for key in _TEXT_INPUT_KEYS:
        if key in inputs and isinstance(inputs[key], str):
            found.append(key)
    return found


def _find_positive_api_node(workflow: dict[str, Any]) -> str:
    # 1. Explicit title match
    for nid, node in workflow.items():
        if not isinstance(node, dict) or "class_type" not in node:
            continue
        title = str((node.get("_meta") or {}).get("title", ""))
        if _title_matches_positive(title) and _api_node_text_keys(node):
            return str(nid)

    # 2. Trace backwards from sampler / guider nodes
    def trace_node(nid: str, seen: set[str]) -> str | None:
        if nid in seen:
            return None
        seen.add(nid)
        node = workflow.get(nid)
        if not isinstance(node, dict):
            return None
        inputs = node.get("inputs") or {}
        ctype = str(node.get("class_type", ""))
        title = str((node.get("_meta") or {}).get("title", "")).lower()
        if "negative" in title and "wildcard deck" not in title:
            return None

        # Follow upstream text/conditioning/guider links first
        for key in _TRACE_LINK_KEYS:
            val = inputs.get(key)
            if _is_link_ref(val):
                found = trace_node(str(val[0]), seen)
                if found is not None:
                    return found

        if not _is_sampler_or_guider_type(ctype) and _api_node_text_keys(node):
            return str(nid)
        return None

    starts: list[tuple[int, str, dict[str, Any]]] = []
    for nid, node in workflow.items():
        if not isinstance(node, dict) or "class_type" not in node:
            continue
        inputs = node.get("inputs") or {}
        if not isinstance(inputs, dict):
            continue
        has_cond_in = any(k in inputs for k in ("positive", "conditioning", "guider"))
        if not has_cond_in:
            continue
        prio = 0 if _is_sampler_or_guider_type(str(node.get("class_type", ""))) else 1
        starts.append((prio, str(nid), node))
    starts.sort(key=lambda item: item[0])

    for _, _, node in starts:
        inputs = node.get("inputs") or {}
        for key in ("positive", "guider", "conditioning"):
            val = inputs.get(key)
            if _is_link_ref(val):
                found = trace_node(str(val[0]), set())
                if found is not None:
                    return found

    raise ComfyUIClientError(
        "ワークフロー内に Positive プロンプト入力ノードが見つかりません。"
    )


def _inject_positive_api_prompt(node: dict[str, Any], positive_prompt: str) -> None:
    inputs = node.get("inputs")
    if not isinstance(inputs, dict):
        return
    for k1, k2 in _DUAL_TEXT_PAIRS:
        if (
            k1 in inputs
            and k2 in inputs
            and isinstance(inputs[k1], str)
            and isinstance(inputs[k2], str)
        ):
            inputs[k1] = positive_prompt
            inputs[k2] = positive_prompt
            return
    keys = _api_node_text_keys(node)
    if keys:
        inputs[keys[0]] = positive_prompt


def _prepare_api_workflow(
    workflow: dict[str, Any],
    positive_prompt: str,
    randomize_seed: bool | None,
) -> tuple[dict[str, Any], None, dict[str, Any]]:
    wf_copy = copy.deepcopy(workflow)
    pos_id = _find_positive_api_node(wf_copy)
    _inject_positive_api_prompt(wf_copy[pos_id], positive_prompt)

    used_seed: int | None = None
    for node in wf_copy.values():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        for key in ("seed", "noise_seed"):
            val = inputs.get(key)
            if isinstance(val, int) and not isinstance(val, bool):
                if randomize_seed is True:
                    val = random.randint(1, 2**32 - 1)
                    inputs[key] = val
                used_seed = val

    summary = {
        "positive_node_id": str(pos_id),
        "seed": used_seed,
        "lora_count": len(extract_lora_names(positive_prompt)),
        "workflow_format": "api",
        "supports_lora_tags": _supports_lora_tags(wf_copy),
    }
    return wf_copy, None, summary


# ---------------------------------------------------------------------------
# UI-format workflow handling (nodes / links)
# ---------------------------------------------------------------------------

def _resolve_link(
    link_id: Any,
    links_by_id: dict[Any, list[Any]],
    nodes_by_id: dict[Any, dict[str, Any]],
    visited: set[Any] | None = None,
) -> tuple[str, Any] | tuple[str, Any, Any] | None:
    if visited is None:
        visited = set()
    if link_id in visited:
        return None
    visited.add(link_id)

    link = links_by_id.get(link_id)
    if link is None:
        return None
    src_id = link[1]
    src_slot = link[2]
    link_type = link[5] if len(link) >= 6 else None

    src_node = nodes_by_id.get(src_id)
    if src_node is None:
        return None

    src_type = str(src_node.get("type", ""))
    src_mode = src_node.get("mode", 0)

    # Reroute node: transparently pass through input link
    if src_type == "Reroute":
        for inp in src_node.get("inputs") or []:
            if inp.get("link") is not None:
                return _resolve_link(inp["link"], links_by_id, nodes_by_id, visited)
        return None

    # PrimitiveNode: inline literal widget value
    if src_type == "PrimitiveNode":
        wv = src_node.get("widgets_values")
        if isinstance(wv, list) and wv:
            return ("value", wv[0])
        return None

    # Muted node
    if src_mode == 2:
        return None

    # Bypassed node: follow matching-type input link, or first linked input
    if src_mode == 4:
        fallback_link = None
        for inp in src_node.get("inputs") or []:
            ilid = inp.get("link")
            if ilid is None:
                continue
            if fallback_link is None:
                fallback_link = ilid
            if link_type and inp.get("type") == link_type:
                return _resolve_link(ilid, links_by_id, nodes_by_id, visited)
        if fallback_link is not None:
            return _resolve_link(fallback_link, links_by_id, nodes_by_id, visited)
        return None

    if src_type in _FRONTEND_ONLY_NODE_TYPES:
        return None

    return ("link", src_id, src_slot)


def _iter_ordered_widget_specs(
    node_info: dict[str, Any] | None,
) -> list[tuple[str, Any, dict[str, Any]]]:
    if not node_info:
        return []
    input_def = node_info.get("input") or {}
    input_order = node_info.get("input_order") or {}
    items: list[tuple[str, Any, dict[str, Any]]] = []
    for sec in ("required", "optional"):
        sec_def = input_def.get(sec) or {}
        ordered_keys = input_order.get(sec) or list(sec_def.keys())
        for key in ordered_keys:
            spec = sec_def.get(key)
            if not _is_widget_input(spec):
                continue
            opts = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
            items.append((key, spec, opts))
    return items


def _node_has_text_widget(
    node: dict[str, Any], node_info: dict[str, Any] | None
) -> bool:
    ctype = str(node.get("type", ""))
    if ctype in _FRONTEND_ONLY_NODE_TYPES or _is_sampler_or_guider_type(ctype):
        return False
    if ctype in _POSITIVE_NODE_TYPES:
        return True
    widget_ids = (node.get("properties") or {}).get("__lm_widget_ids")
    if isinstance(widget_ids, list) and "text" in widget_ids:
        return True
    wv = node.get("widgets_values")
    if isinstance(wv, dict):
        if any(k in wv and isinstance(wv[k], str) for k in _TEXT_INPUT_KEYS):
            return True
    for key, spec, _ in _iter_ordered_widget_specs(node_info):
        if key in _TEXT_INPUT_KEYS and _is_text_widget_spec(spec):
            return True
    return False


def _find_positive_node(
    workflow: dict[str, Any], object_info: dict[str, Any] | None = None
) -> dict[str, Any]:
    nodes = workflow.get("nodes") or []
    by_id = {n["id"]: n for n in nodes if isinstance(n, dict) and "id" in n}
    links = {
        link[0]: link
        for link in (workflow.get("links") or [])
        if isinstance(link, list) and len(link) >= 5
    }
    info_map = object_info or {}

    # 1. Explicit title match
    for node in nodes:
        if node.get("mode", 0) in (2, 4):
            continue
        ntype = str(node.get("type", ""))
        title = str(node.get("title", ""))
        if not _title_matches_positive(title):
            continue
        if _node_has_text_widget(node, info_map.get(ntype)):
            return node
        # Allow explicit title match even when object_info wasn't passed and node has a str widget
        wv = node.get("widgets_values")
        if (
            ntype not in _FRONTEND_ONLY_NODE_TYPES
            and not _is_sampler_or_guider_type(ntype)
            and isinstance(wv, list)
            and any(isinstance(v, str) for v in wv)
        ):
            return node

    # 2. Trace backwards from sampler / guider nodes
    def trace_text_node(node_id: Any, seen: set[Any]) -> dict[str, Any] | None:
        if node_id in seen:
            return None
        seen.add(node_id)
        node = by_id.get(node_id)
        if node is None or node.get("mode", 0) == 2:
            return None
        ntype = str(node.get("type", ""))
        title = str(node.get("title", "")).lower()
        if "negative" in title and "wildcard deck" not in title:
            return None

        # Follow upstream text/conditioning/guider links first
        for inp in node.get("inputs") or []:
            ilid = inp.get("link")
            if ilid is None:
                continue
            iname = str(inp.get("name", ""))
            if iname in _TRACE_LINK_KEYS or ntype == "Reroute" or node.get("mode", 0) == 4:
                resolved = _resolve_link(ilid, links, by_id)
                if resolved is not None and resolved[0] == "link":
                    found = trace_text_node(resolved[1], seen)
                    if found is not None:
                        return found

        if node.get("mode", 0) == 4:
            return None
        if _node_has_text_widget(node, info_map.get(ntype)):
            return node
        return None

    starts: list[tuple[int, dict[str, Any]]] = []
    for node in nodes:
        if node.get("mode", 0) in (2, 4):
            continue
        ntype = str(node.get("type", ""))
        if ntype in _FRONTEND_ONLY_NODE_TYPES:
            continue
        has_cond_in = any(
            inp.get("name") in ("positive", "guider") and inp.get("link") is not None
            for inp in (node.get("inputs") or [])
        )
        if has_cond_in:
            prio = 0 if _is_sampler_or_guider_type(ntype) else 1
            starts.append((prio, node))
    starts.sort(key=lambda item: item[0])

    for _, node in starts:
        for inp in node.get("inputs") or []:
            if inp.get("name") in ("positive", "guider") and inp.get("link") is not None:
                resolved = _resolve_link(inp["link"], links, by_id)
                if resolved is not None and resolved[0] == "link":
                    found = trace_text_node(resolved[1], set())
                    if found is not None:
                        return found

    raise ComfyUIClientError(
        "ワークフロー内に Positive プロンプト入力ノードが見つかりません。"
    )


def _inject_positive_prompt(
    node: dict[str, Any],
    positive_prompt: str,
    node_info: dict[str, Any] | None = None,
) -> None:
    raw_wv = node.get("widgets_values")

    # Dict-style widgets_values
    if isinstance(raw_wv, dict):
        for k1, k2 in _DUAL_TEXT_PAIRS:
            if k1 in raw_wv and k2 in raw_wv and isinstance(raw_wv[k1], str) and isinstance(raw_wv[k2], str):
                raw_wv[k1] = positive_prompt
                raw_wv[k2] = positive_prompt
                return
        for key in _TEXT_INPUT_KEYS:
            if key in raw_wv and isinstance(raw_wv[key], str):
                raw_wv[key] = positive_prompt
                return
        for key, spec, _ in _iter_ordered_widget_specs(node_info):
            if key in _TEXT_INPUT_KEYS and _is_text_widget_spec(spec):
                raw_wv[key] = positive_prompt
                return
        raw_wv["text"] = positive_prompt
        return

    wv = list(raw_wv or [])

    # LoraManager nodes with __lm_widget_ids
    widget_ids = (node.get("properties") or {}).get("__lm_widget_ids")
    if isinstance(widget_ids, list) and "text" in widget_ids:
        idx = widget_ids.index("text")
        while len(wv) <= idx:
            wv.append("")
        wv[idx] = positive_prompt
        node["widgets_values"] = wv
        return

    # LoraManager meta header dict at index 0
    if (
        len(wv) >= 2
        and isinstance(wv[0], dict)
        and wv[0].get("textWidgetName") == "text"
    ):
        wv[1] = positive_prompt
        node["widgets_values"] = wv
        return

    # Use /object_info widget ordering when available (handles dual-text nodes too)
    ordered_specs = _iter_ordered_widget_specs(node_info)
    if ordered_specs:
        key_to_idx: dict[str, int] = {}
        wi = 0
        for key, spec, opts in ordered_specs:
            if _is_text_widget_spec(spec):
                key_to_idx[key] = wi
            wi += 1
            if opts.get("control_after_generate"):
                wi += 1
        for k1, k2 in _DUAL_TEXT_PAIRS:
            if k1 in key_to_idx and k2 in key_to_idx:
                max_i = max(key_to_idx[k1], key_to_idx[k2])
                while len(wv) <= max_i:
                    wv.append("")
                wv[key_to_idx[k1]] = positive_prompt
                wv[key_to_idx[k2]] = positive_prompt
                node["widgets_values"] = wv
                return
        for key in _TEXT_INPUT_KEYS:
            if key in key_to_idx:
                idx = key_to_idx[key]
                while len(wv) <= idx:
                    wv.append("")
                wv[idx] = positive_prompt
                node["widgets_values"] = wv
                return

    if wv:
        wv[0] = positive_prompt
    else:
        wv = [positive_prompt]
    node["widgets_values"] = wv


def _build_node_inputs(
    node: dict[str, Any],
    node_info: dict[str, Any],
    links_by_id: dict[Any, list[Any]],
    nodes_by_id: dict[Any, dict[str, Any]],
    randomize_seed: bool | None,
) -> tuple[dict[str, Any], int | None]:
    inputs: dict[str, Any] = {}
    linked_names: set[str] = set()
    used_seed: int | None = None

    for inp in node.get("inputs") or []:
        lid = inp.get("link")
        if lid is None:
            continue
        name = inp.get("name")
        if not name:
            continue
        resolved = _resolve_link(lid, links_by_id, nodes_by_id)
        if resolved is None:
            continue
        if resolved[0] == "link":
            inputs[name] = [str(resolved[1]), resolved[2]]
            linked_names.add(name)
        elif resolved[0] == "value":
            val = resolved[1]
            if (
                name in ("seed", "noise_seed")
                and isinstance(val, int)
                and not isinstance(val, bool)
            ):
                if randomize_seed is True:
                    val = random.randint(1, 2**32 - 1)
                used_seed = val
            inputs[name] = val
            linked_names.add(name)

    ctype = str(node.get("type", ""))
    raw_wv = node.get("widgets_values")

    # Special case: Power Lora Loader (rgthree) dynamic lora_N dicts
    if ctype == "Power Lora Loader (rgthree)" and isinstance(raw_wv, list):
        idx = 1
        for val in raw_wv:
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
    if isinstance(widget_ids, list) and widget_ids and isinstance(raw_wv, list):
        for wid, val in zip(widget_ids, raw_wv):
            if not isinstance(wid, str) or wid.startswith("__lm_autocomplete_meta_"):
                continue
            if wid not in linked_names:
                inputs[wid] = val
        return inputs, used_seed

    # Dict-style widgets_values
    if isinstance(raw_wv, dict):
        for key, spec, _ in _iter_ordered_widget_specs(node_info):
            if key in linked_names or key not in raw_wv:
                continue
            val = raw_wv[key]
            if (
                key in ("seed", "noise_seed")
                and isinstance(val, (int, float))
                and not isinstance(val, bool)
            ):
                if randomize_seed is True:
                    val = random.randint(1, 2**32 - 1)
                else:
                    val = int(val)
                used_seed = val
            inputs[key] = val
        return inputs, used_seed

    # General LiteGraph list-style widget mapping using /object_info
    wv = list(raw_wv or [])
    wi = 0
    for key, _spec, opts in _iter_ordered_widget_specs(node_info):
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
        if (
            key in ("seed", "noise_seed")
            and isinstance(val, (int, float))
            and not isinstance(val, bool)
        ):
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
    object_info: dict[str, Any] | None = None,
    randomize_seed: bool | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None, dict[str, Any]]:
    if _is_api_workflow(workflow):
        return _prepare_api_workflow(workflow, positive_prompt, randomize_seed)

    wf_copy = copy.deepcopy(workflow)
    nodes = wf_copy.get("nodes") or []
    if not isinstance(nodes, list) or not nodes:
        raise ComfyUIClientError("ワークフローにノードが含まれていません。")

    info_map = object_info or {}
    pos_node = _find_positive_node(wf_copy, info_map)
    _inject_positive_prompt(
        pos_node, positive_prompt, info_map.get(str(pos_node.get("type", "")))
    )

    nodes_by_id = {n["id"]: n for n in nodes if isinstance(n, dict) and "id" in n}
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
        if ctype in _FRONTEND_ONLY_NODE_TYPES:
            continue
        node_info = info_map.get(ctype)
        if node_info is None:
            raise ComfyUIClientError(
                f"ComfyUI にノード '{ctype}' が見つかりません。"
            )
        inputs, node_seed = _build_node_inputs(
            node, node_info, links_by_id, nodes_by_id, randomize_seed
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
        "workflow_format": "ui",
        "supports_lora_tags": _supports_lora_tags(api_prompt),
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

    if _is_api_workflow(workflow):
        api_prompt, updated_wf, summary = workflow_to_api_prompt(
            workflow, positive_prompt, object_info=None, randomize_seed=randomize_seed
        )
    else:
        nodes = workflow.get("nodes") or []
        class_types = {
            str(n.get("type", ""))
            for n in nodes
            if isinstance(n, dict)
            and n.get("mode", 0) not in (2, 4)
            and str(n.get("type", "")) not in _FRONTEND_ONLY_NODE_TYPES
        }
        object_info = _fetch_node_object_info(root, class_types, timeout_sec)
        api_prompt, updated_wf, summary = workflow_to_api_prompt(
            workflow, positive_prompt, object_info, randomize_seed=randomize_seed
        )

    payload: dict[str, Any] = {
        "prompt": api_prompt,
        "client_id": "wildcard_deck",
    }
    if updated_wf is not None:
        payload["extra_data"] = {"extra_pnginfo": {"workflow": updated_wf}}

    try:
        resp = requests.post(f"{root}/prompt", json=payload, timeout=timeout_sec)
        body = resp.json()
    except Exception as exc:
        raise ComfyUIClientError(f"ComfyUI 送信に失敗しました: {exc}") from exc

    if resp.status_code >= 400 or body.get("error") or body.get("node_errors"):
        err = body.get("error") or body.get("node_errors") or f"HTTP {resp.status_code}"
        raise ComfyUIClientError(f"ComfyUI がジョブを拒否しました: {err}")

    return {"prompt_id": body.get("prompt_id", ""), **summary}
