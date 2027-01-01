from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

from wildcard_deck.comfyui_client import (
    ComfyUIClientError,
    send_prompt_to_comfyui,
    test_comfyui_connection,
    workflow_to_api_prompt,
)

COMFYUI_URL = "http://127.0.0.1:8171"
WORKFLOW_PATH = Path(
    r"D:\StabilityMatrix\Packages\ComfyUI\user\default\workflows\forge_neo_turbo_compare.json"
)


class ComfyUIClientTests(unittest.TestCase):
    def _load_live_object_info(self) -> dict:
        resp = requests.get(f"{COMFYUI_URL}/object_info", timeout=15)
        resp.raise_for_status()
        return resp.json()

    def test_connection_live_comfyui(self) -> None:
        stats = test_comfyui_connection(COMFYUI_URL)
        self.assertIsInstance(stats, dict)
        self.assertIn("system", stats)

    def test_workflow_to_api_prompt_live_schema(self) -> None:
        with WORKFLOW_PATH.open("r", encoding="utf-8") as fh:
            wf = json.load(fh)
        object_info = self._load_live_object_info()
        benign = "<lora:Tomo-chan_Is_a_Girl_Ep4_Scene_anima_v3>, <lora:aizawa_tomo_anima_v4:1>, 1girl, blue sky"

        api_prompt, updated_wf, summary = workflow_to_api_prompt(
            wf, benign, object_info
        )

        # Positive node (6) gets the injected benign prompt
        self.assertEqual(summary["positive_node_id"], "6")
        self.assertEqual(summary["lora_count"], 2)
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
        node6_wf = next(n for n in updated_wf["nodes"] if n["id"] == 6)
        self.assertEqual(node6_wf["widgets_values"][1], benign)

        # Original workflow object was not mutated
        node6_orig = next(n for n in wf["nodes"] if n["id"] == 6)
        self.assertNotEqual(node6_orig["widgets_values"][1], benign)

    def test_send_prompt_to_comfyui_missing_workflow(self) -> None:
        with self.assertRaises(ComfyUIClientError):
            send_prompt_to_comfyui(COMFYUI_URL, "", "1girl, blue sky")

    def test_send_prompt_to_comfyui_posts_payload(self) -> None:
        object_info = self._load_live_object_info()
        posted = {}

        class _FakeResp:
            def __init__(self, status_code: int, payload: dict):
                self.status_code = status_code
                self._payload = payload

            def raise_for_status(self) -> None:
                if self.status_code >= 400:
                    raise RuntimeError(f"HTTP {self.status_code}")

            def json(self) -> dict:
                return self._payload

        def _fake_get(url: str, timeout: int = 15):
            return _FakeResp(200, object_info)

        def _fake_post(url: str, json: dict, timeout: int = 15):
            posted["url"] = url
            posted["json"] = json
            return _FakeResp(200, {"prompt_id": "test-prompt-123"})

        with patch("wildcard_deck.comfyui_client.requests.get", _fake_get), patch(
            "wildcard_deck.comfyui_client.requests.post", _fake_post
        ):
            res = send_prompt_to_comfyui(
                COMFYUI_URL,
                WORKFLOW_PATH,
                "<lora:anima-turbo-lora-v0.2:1>, 1girl, blue sky",
            )

        self.assertEqual(res["prompt_id"], "test-prompt-123")
        self.assertEqual(posted["url"], f"{COMFYUI_URL}/prompt")
        self.assertIn("prompt", posted["json"])
        self.assertIn("extra_data", posted["json"])
        self.assertEqual(
            posted["json"]["prompt"]["6"]["inputs"]["text"],
            "<lora:anima-turbo-lora-v0.2:1>, 1girl, blue sky",
        )


if __name__ == "__main__":
    unittest.main()
