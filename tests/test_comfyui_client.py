from __future__ import annotations

import json
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

from wildcard_deck.comfyui_client import (
    ComfyUIClientError,
    clear_object_info_cache,
    send_prompt_to_comfyui,
    test_comfyui_connection,
    workflow_to_api_prompt,
)

COMFYUI_URL = "http://127.0.0.1:8171"
WORKFLOW_PATH = Path(
    r"D:\StabilityMatrix\Packages\ComfyUI\user\default\workflows\forge_neo_turbo_compare.json"
)


class _FakeResp:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> dict:
        return self._payload


class ComfyUIClientTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_object_info_cache()

    def test_connection_live_comfyui(self) -> None:
        stats = test_comfyui_connection(COMFYUI_URL)
        self.assertIsInstance(stats, dict)
        self.assertIn("system", stats)

    def test_workflow_to_api_prompt_live_per_node_schema_and_cache(self) -> None:
        with WORKFLOW_PATH.open("r", encoding="utf-8") as fh:
            wf = json.load(fh)
        benign = "<lora:Tomo-chan_Is_a_Girl_Ep4_Scene_anima_v3>, <lora:aizawa_tomo_anima_v4:1>, 1girl, blue sky"
        requested_urls: list[str] = []
        posted: dict = {}

        real_session_get = requests.Session.get

        def _spy_get(self_sess, url: str, *args, **kwargs):
            requested_urls.append(url)
            return real_session_get(self_sess, url, *args, **kwargs)

        def _fake_post(url: str, json: dict, timeout: int = 15):
            posted["url"] = url
            posted["json"] = json
            return _FakeResp(200, {"prompt_id": "test-prompt-123"})

        t0 = time.monotonic()
        with patch.object(requests.Session, "get", _spy_get), patch(
            "wildcard_deck.comfyui_client.requests.post", _fake_post
        ):
            res1 = send_prompt_to_comfyui(COMFYUI_URL, WORKFLOW_PATH, benign)
        cold_ms = (time.monotonic() - t0) * 1000

        # Never requested the giant full /object_info endpoint
        self.assertTrue(requested_urls)
        self.assertTrue(all("/object_info/" in u for u in requested_urls))
        self.assertFalse(any(u.endswith("/object_info") for u in requested_urls))

        api_prompt = posted["json"]["prompt"]
        self.assertEqual(res1["prompt_id"], "test-prompt-123")
        self.assertEqual(res1["positive_node_id"], "6")
        self.assertEqual(res1["lora_count"], 2)
        self.assertEqual(res1["workflow_format"], "ui")
        self.assertTrue(res1["supports_lora_tags"])

        # Positive node (6) gets the injected benign prompt
        self.assertEqual(api_prompt["6"]["class_type"], "Text (LoraManager)")
        self.assertEqual(api_prompt["6"]["inputs"]["text"], benign)
        self.assertNotIn("__lm_autocomplete_meta_text", api_prompt["6"]["inputs"])

        # Power Lora Loader (4) serializes lora_1..lora_4 properly
        self.assertEqual(api_prompt["4"]["class_type"], "Power Lora Loader (rgthree)")
        self.assertTrue(api_prompt["4"]["inputs"]["lora_1"]["on"])
        self.assertFalse(api_prompt["4"]["inputs"]["lora_2"]["on"])
        self.assertFalse(api_prompt["4"]["inputs"]["lora_3"]["on"])
        self.assertFalse(api_prompt["4"]["inputs"]["lora_4"]["on"])

        # RegexReplace nodes (11, 13) preserve link + regex patterns
        self.assertEqual(api_prompt["11"]["inputs"]["string"], ["6", 0])
        self.assertEqual(api_prompt["11"]["inputs"]["regex_pattern"], r"<lora:([^:>]+)>")
        self.assertEqual(api_prompt["11"]["inputs"]["replace"], r"<lora:\1:1>")
        self.assertEqual(api_prompt["13"]["inputs"]["string"], ["11", 0])

        # LoRA Text Loader (12) receives normalized text and model
        self.assertEqual(api_prompt["12"]["inputs"]["model"], ["4", 0])
        self.assertEqual(api_prompt["12"]["inputs"]["lora_syntax"], ["11", 0])

        # CLIPTextEncode (14) receives stripped text and feeds KSampler (8)
        self.assertEqual(api_prompt["14"]["inputs"]["text"], ["13", 0])
        self.assertEqual(api_prompt["8"]["inputs"]["model"], ["12", 0])
        self.assertEqual(api_prompt["8"]["inputs"]["positive"], ["14", 0])
        self.assertEqual(api_prompt["8"]["inputs"]["latent_image"], ["5", 4])

        # Updated workflow embedded copy also carries benign prompt
        node6_wf = next(
            n for n in posted["json"]["extra_data"]["extra_pnginfo"]["workflow"]["nodes"] if n["id"] == 6
        )
        self.assertEqual(node6_wf["widgets_values"][1], benign)

        # Second call hits cache (zero GET requests!)
        requested_urls.clear()
        t1 = time.monotonic()
        with patch.object(requests.Session, "get", _spy_get), patch(
            "wildcard_deck.comfyui_client.requests.post", _fake_post
        ):
            res2 = send_prompt_to_comfyui(
                COMFYUI_URL, WORKFLOW_PATH, benign, randomize_seed=True
            )
        warm_ms = (time.monotonic() - t1) * 1000
        self.assertEqual(requested_urls, [])
        self.assertNotEqual(res2["seed"], 2949558264)
        self.assertLess(warm_ms, 500.0)
        self.assertLess(cold_ms, 5000.0)

    def test_api_format_sdxl_and_flux_guider(self) -> None:
        sdxl_api = {
            "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "sdxl.safetensors"}},
            "2": {
                "class_type": "CLIPTextEncodeSDXL",
                "inputs": {"clip": ["1", 1], "text_g": "old g", "text_l": "old l"},
                "_meta": {"title": "Positive SDXL"},
            },
            "3": {
                "class_type": "CLIPTextEncode",
                "inputs": {"clip": ["1", 1], "text": "bad"},
                "_meta": {"title": "Negative"},
            },
            "4": {
                "class_type": "KSampler",
                "inputs": {
                    "model": ["1", 0],
                    "positive": ["2", 0],
                    "negative": ["3", 0],
                    "seed": 42,
                    "steps": 20,
                },
            },
        }
        api_out, updated_wf, summary = workflow_to_api_prompt(
            sdxl_api, "new sdxl prompt", object_info=None, randomize_seed=True
        )
        self.assertIsNone(updated_wf)
        self.assertEqual(summary["workflow_format"], "api")
        self.assertEqual(summary["positive_node_id"], "2")
        self.assertFalse(summary["supports_lora_tags"])
        self.assertEqual(api_out["2"]["inputs"]["text_g"], "new sdxl prompt")
        self.assertEqual(api_out["2"]["inputs"]["text_l"], "new sdxl prompt")
        self.assertEqual(api_out["3"]["inputs"]["text"], "bad")
        self.assertNotEqual(api_out["4"]["inputs"]["seed"], 42)
        self.assertEqual(summary["seed"], api_out["4"]["inputs"]["seed"])

        # Flux-style SamplerCustomAdvanced + BasicGuider + RandomNoise
        flux_api = {
            "10": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["1", 0], "text": "old"}},
            "11": {"class_type": "BasicGuider", "inputs": {"model": ["2", 0], "conditioning": ["10", 0]}},
            "12": {"class_type": "RandomNoise", "inputs": {"noise_seed": 100}},
            "13": {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": ["12", 0], "guider": ["11", 0]}},
        }
        flux_out, _, flux_summary = workflow_to_api_prompt(
            flux_api, "flux sky", object_info=None, randomize_seed=True
        )
        self.assertEqual(flux_summary["positive_node_id"], "10")
        self.assertEqual(flux_out["10"]["inputs"]["text"], "flux sky")
        self.assertNotEqual(flux_out["12"]["inputs"]["noise_seed"], 100)
        self.assertEqual(flux_summary["seed"], flux_out["12"]["inputs"]["noise_seed"])

    def test_ui_format_frontend_nodes_bypass_and_dict_widgets(self) -> None:
        wf = {
            "nodes": [
                {"id": 99, "type": "Note", "widgets_values": ["memo"]},
                {"id": 98, "type": "MarkdownNote", "widgets_values": ["# title"]},
                {"id": 1, "type": "CheckpointLoaderSimple", "widgets_values": ["m.safetensors"], "inputs": [], "outputs": [{"name": "MODEL", "links": [1]}, {"name": "CLIP", "links": [2]}]},
                {"id": 2, "type": "PrimitiveNode", "widgets_values": [777], "inputs": [], "outputs": [{"name": "INT", "links": [6]}]},
                {"id": 3, "type": "CLIPTextEncode", "widgets_values": {"text": "old pos"}, "inputs": [{"name": "clip", "link": 2}], "outputs": [{"name": "CONDITIONING", "links": [3]}]},
                {"id": 4, "type": "Reroute", "inputs": [{"name": "", "type": "CONDITIONING", "link": 3}], "outputs": [{"name": "", "type": "CONDITIONING", "links": [4]}]},
                {"id": 5, "type": "BypassedCond", "mode": 4, "inputs": [{"name": "conditioning", "type": "CONDITIONING", "link": 4}], "outputs": [{"name": "CONDITIONING", "type": "CONDITIONING", "links": [5]}]},
                {"id": 6, "type": "KSampler", "widgets_values": {"seed": 123, "steps": 10}, "inputs": [{"name": "model", "link": 1}, {"name": "positive", "link": 5}, {"name": "seed", "link": 6}], "outputs": []},
                {"id": 7, "type": "LoRA Text Loader (LoraManager)", "inputs": [], "outputs": []},
            ],
            "links": [
                [1, 1, 0, 6, 0, "MODEL"],
                [2, 1, 1, 3, 0, "CLIP"],
                [3, 3, 0, 4, 0, "CONDITIONING"],
                [4, 4, 0, 5, 0, "CONDITIONING"],
                [5, 5, 0, 6, 1, "CONDITIONING"],
                [6, 2, 0, 6, 2, "INT"],
            ],
        }
        obj_info = {
            "CheckpointLoaderSimple": {"input": {"required": {"ckpt_name": [["m.safetensors"]]}}, "input_order": {"required": ["ckpt_name"]}},
            "CLIPTextEncode": {"input": {"required": {"clip": ["CLIP"], "text": ["STRING", {"multiline": True}]}}, "input_order": {"required": ["clip", "text"]}},
            "KSampler": {"input": {"required": {"model": ["MODEL"], "positive": ["CONDITIONING"], "seed": ["INT", {"control_after_generate": True}], "steps": ["INT"]}}, "input_order": {"required": ["model", "positive", "seed", "steps"]}},
            "LoRA Text Loader (LoraManager)": {"input": {"required": {}}, "input_order": {"required": []}},
        }

        api_out, _, summary = workflow_to_api_prompt(
            wf, "<lora:abc:1>, sunset", obj_info, randomize_seed=True
        )
        # Frontend/bypassed nodes omitted from api_prompt
        for skipped in ("99", "98", "2", "4", "5"):
            self.assertNotIn(skipped, api_out)
        # Positive node traced cleanly through Reroute + bypassed node
        self.assertEqual(summary["positive_node_id"], "3")
        self.assertEqual(api_out["3"]["inputs"]["text"], "<lora:abc:1>, sunset")
        self.assertEqual(api_out["6"]["inputs"]["positive"], ["3", 0])
        # PrimitiveNode value inlined and randomized
        self.assertNotEqual(api_out["6"]["inputs"]["seed"], 777)
        self.assertEqual(summary["seed"], api_out["6"]["inputs"]["seed"])
        self.assertTrue(summary["supports_lora_tags"])

    def test_send_prompt_to_comfyui_missing_workflow(self) -> None:
        with self.assertRaises(ComfyUIClientError):
            send_prompt_to_comfyui(COMFYUI_URL, "", "1girl, blue sky")


if __name__ == "__main__":
    unittest.main()
