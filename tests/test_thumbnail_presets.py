from __future__ import annotations

import base64
import io
import json
import os
import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PySide6.QtWidgets import QApplication

from wildcard_deck.api import ThumbnailApiClient
from wildcard_deck.models import AppSettings, WildcardEntry
from wildcard_deck.thumbnail_generation_dialog import ThumbnailGenerationDialog
from wildcard_deck.thumbnail_presets import (
    CHAR_MODE_BUILTIN_FIXED,
    CHAR_MODE_BUILTIN_MD5,
    CHAR_MODE_FOLDER_RANDOM,
    CHAR_MODE_NONE,
    PRESET_ANIMA_TURBO_ID,
    PRESET_ILLUSTRIOUS_WAI_V17_ID,
    PRESET_MODE_AUTO,
    THUMBNAIL_PRESETS,
    ThumbnailGenerationOptions,
    compose_preset_prompt,
    load_thumbnail_characters,
    plan_thumbnail_generation_jobs,
    resolve_preset_for_entry,
)


def _dummy_png_b64(size=(768, 1152)) -> str:
    buf = io.BytesIO()
    Image.new("RGB", size, (80, 140, 220)).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _entry(rel: str, content: str, loras: list[str] | None = None, root: Path | None = None) -> WildcardEntry:
    abs_path = str((root / rel) if root else Path(rel))
    return WildcardEntry(
        rel_path=rel,
        abs_path=abs_path,
        folder=Path(rel).parent.as_posix() if "/" in rel else "",
        name=Path(rel).name,
        stem=Path(rel).stem,
        content=content,
        lora_names=loras or [],
    )


class ThumbnailPresetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_builtin_characters_has_50_entries(self) -> None:
        chars = load_thumbnail_characters()
        self.assertEqual(len(chars), 50)
        self.assertTrue(all(c["label"] and c["tag"] for c in chars))

    def test_auto_preset_resolution_and_grouping(self) -> None:
        base_map = {
            "my_ani": "Anima",
            "my_ill": "Illustrious",
        }
        e_ill = _entry("Pos/a.txt", "1girl, standing", ["my_ill"])
        e_ani = _entry("Pos/b.txt", "1girl, sitting", ["my_ani"])
        e_plain = _entry("Pos/c.txt", "1boy, running", [])
        e_mix = _entry("Pos/d.txt", "1girl, mix", ["my_ani", "my_ill"])

        p_ill, m_ill = resolve_preset_for_entry(e_ill, base_map, preset_mode=PRESET_MODE_AUTO)
        self.assertEqual(p_ill.id, PRESET_ILLUSTRIOUS_WAI_V17_ID)
        self.assertFalse(m_ill)

        p_mix, m_mix = resolve_preset_for_entry(
            e_mix, base_map, preset_mode=PRESET_MODE_AUTO, default_preset_id=PRESET_ANIMA_TURBO_ID
        )
        self.assertEqual(p_mix.id, PRESET_ANIMA_TURBO_ID)
        self.assertTrue(m_mix)

        opts = ThumbnailGenerationOptions(
            preset_mode=PRESET_MODE_AUTO,
            default_preset_id=PRESET_ANIMA_TURBO_ID,
            character_mode=CHAR_MODE_BUILTIN_MD5,
            character_girl_only=True,
        )
        jobs = plan_thumbnail_generation_jobs([e_ill, e_ani, e_plain, e_mix], opts, base_map=base_map)
        # グルーピング: Anima系が連続し、最後に Illustrious
        self.assertEqual(
            [j.preset.id for j in jobs],
            [PRESET_ANIMA_TURBO_ID, PRESET_ANIMA_TURBO_ID, PRESET_ANIMA_TURBO_ID, PRESET_ILLUSTRIOUS_WAI_V17_ID],
        )
        by_rel = {j.entry.rel_path: j for j in jobs}
        self.assertIsNotNone(by_rel["Pos/a.txt"].character_tag)
        self.assertIsNone(by_rel["Pos/c.txt"].character_tag)  # girl を含まない
        self.assertTrue(by_rel["Pos/d.txt"].is_mixed_base)

    def test_folder_random_excludes_lost_and_incompatible_base_model(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            char_dir = root / "chars"
            char_dir.mkdir()
            (char_dir / "ani_char.txt").write_text("<lora:ani_ok:1>, silver hair", encoding="utf-8")
            (char_dir / "ill_char.txt").write_text("<lora:ill_ok:1>, blue hair", encoding="utf-8")
            (char_dir / "lost_char.txt").write_text("<lora:missing:1>, red hair", encoding="utf-8")

            base_map = {"ani_ok": "Anima", "ill_ok": "Illustrious"}
            weights = {"ani_ok", "ill_ok"}
            target_ani = _entry("Pos/p1.txt", "1girl, smile", ["ani_ok"], root)
            target_ill = _entry("Pos/p2.txt", "1girl, wave", ["ill_ok"], root)

            opts = ThumbnailGenerationOptions(
                preset_mode=PRESET_MODE_AUTO,
                character_mode=CHAR_MODE_FOLDER_RANDOM,
                character_folder=str(char_dir),
                character_girl_only=True,
            )
            jobs = plan_thumbnail_generation_jobs(
                [target_ani, target_ill],
                opts,
                base_map=base_map,
                lora_weight_names=weights,
                rng=random.Random(1),
            )
            by_rel = {j.entry.rel_path: j for j in jobs}
            self.assertIn("silver hair", by_rel["Pos/p1.txt"].character_tag or "")
            self.assertIn("blue hair", by_rel["Pos/p2.txt"].character_tag or "")

    def test_compose_preset_prompt_has_no_duplicate_commas(self) -> None:
        ani = THUMBNAIL_PRESETS[PRESET_ANIMA_TURBO_ID]
        prompt = compose_preset_prompt(ani, "1girl, standing", "frieren, sousou no frieren")
        self.assertTrue(prompt.startswith("<lora:anima-turbo-lora-v0.2:1>,<lora:anima-highres-aesthetic-boost:1>, frieren"))
        self.assertNotIn(",,", prompt)

    def test_ensure_preset_model_switches_and_clears_modules_for_illustrious(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod_dir = root / "modules"
            mod_dir.mkdir()
            (mod_dir / "qwen_image_vae.safetensors").write_bytes(b"v")
            (mod_dir / "qwen_3_06b_base.safetensors").write_bytes(b"t")

            settings = AppSettings.default(root)
            client = ThumbnailApiClient()
            posted_options: list[dict] = []
            state = {
                "sd_model_checkpoint": "other.safetensors [0000000000]",
                "forge_additional_modules": [],
            }
            models = [
                {"title": "waiANIMA_v10.safetensors [195ff3c7a5]", "model_name": "waiANIMA_v10", "hash": "195ff3c7a5"},
                {"title": "waiIllustriousSDXL_v170.safetensors [f116b0c78f]", "model_name": "waiIllustriousSDXL_v170", "hash": "f116b0c78f"},
            ]

            def fake_post(_settings, payload):
                posted_options.append(dict(payload))
                state.update(payload)

            with patch.object(client, "_get_sd_models", return_value=models), \
                 patch.object(client, "_get_options", side_effect=lambda _s: dict(state)), \
                 patch.object(client, "_post_options", side_effect=fake_post), \
                 patch.object(client, "_module_search_roots", return_value=[mod_dir]):
                client.ensure_preset_model(settings, THUMBNAIL_PRESETS[PRESET_ANIMA_TURBO_ID])
                self.assertEqual(len(state["forge_additional_modules"]), 2)

                # Illustrious へ切り替えるときは forge_additional_modules が必ず空 [] にクリアされる
                client.ensure_preset_model(settings, THUMBNAIL_PRESETS[PRESET_ILLUSTRIOUS_WAI_V17_ID])
                self.assertEqual(state["forge_additional_modules"], [])
                self.assertIn("waiIllustriousSDXL_v170", state["sd_model_checkpoint"])

    def test_generate_thumbnail_with_preset_resizes_and_writes_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib = root / "lib"
            thumbs = root / "thumbs"
            lib.mkdir()
            thumbs.mkdir()
            manifest = root / "logs" / "thumbnail_manifest.jsonl"
            settings = AppSettings.default(root)
            settings.library_root = str(lib)
            settings.thumbnail_root = str(thumbs)
            entry = _entry("Pos/test.txt", "1girl, smile", [], lib)

            captured_payloads: list[dict] = []
            client = ThumbnailApiClient()
            with patch.object(client, "ensure_preset_model", return_value="waiANIMA_v10.safetensors [195ff3c7a5]"), \
                 patch.object(
                     client,
                     "request_txt2img",
                     side_effect=lambda _s, p: (captured_payloads.append(p) or {"images": [_dummy_png_b64((768, 1152))], "info": json.dumps({"seed": 987654})}),
                 ):
                out = client.generate_thumbnail_with_preset(
                    settings,
                    entry,
                    THUMBNAIL_PRESETS[PRESET_ANIMA_TURBO_ID],
                    character_tag="frieren, sousou no frieren",
                    character_source="builtin_fixed",
                    manifest_path=manifest,
                )

            self.assertTrue(out.exists())
            with Image.open(out) as saved:
                self.assertEqual(saved.size, (512, 768))
            payload = captured_payloads[0]
            self.assertEqual(payload["steps"], 8)
            self.assertEqual(payload["sampler_name"], "ER SDE")
            self.assertEqual(payload["scheduler"], "Beta")
            self.assertEqual(payload["cfg_scale"], 1.0)
            self.assertEqual(payload["distilled_cfg_scale"], 3.0)
            self.assertEqual(payload["seed"], -1)
            self.assertEqual(payload["rng_type"], "CPU")
            self.assertEqual(payload["negative_prompt"], "")

            records = [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["status"], "ok")
            self.assertEqual(records[0]["preset"], PRESET_ANIMA_TURBO_ID)
            self.assertEqual(records[0]["seed"], 987654)
            self.assertEqual(records[0]["character_source"], "builtin_fixed")
            self.assertIn("Seed: ランダム", THUMBNAIL_PRESETS[PRESET_ANIMA_TURBO_ID].summary_text())
            self.assertIn("Seed: ランダム", THUMBNAIL_PRESETS[PRESET_ILLUSTRIOUS_WAI_V17_ID].summary_text())

    def test_dialog_builds_grouped_jobs_and_switches_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = AppSettings.default(root)
            entries = [
                _entry("Pos/ill.txt", "1girl, pose a", ["ill_lora"], root),
                _entry("Pos/ani.txt", "1girl, pose b", ["ani_lora"], root),
            ]
            dlg = ThumbnailGenerationDialog(
                entries,
                settings,
                base_map={"ill_lora": "Illustrious", "ani_lora": "Anima"},
            )
            self.addCleanup(dlg.close)
            self.assertEqual([j.preset.id for j in dlg.planned_jobs()], [PRESET_ANIMA_TURBO_ID, PRESET_ILLUSTRIOUS_WAI_V17_ID])

            idx = dlg.char_mode_combo.findData(CHAR_MODE_BUILTIN_FIXED)
            dlg.char_mode_combo.setCurrentIndex(idx)
            dlg.builtin_filter_edit.setText("frieren")
            # Frieren と Fern (sousou no frieren) の2件が一致
            self.assertEqual(dlg.builtin_combo.count(), 2)
            dlg.builtin_filter_edit.setText("hatsune miku")
            self.assertEqual(dlg.builtin_combo.count(), 1)
            self.assertIn("hatsune miku", dlg.planned_jobs()[0].character_tag or "")

            idx_none = dlg.char_mode_combo.findData(CHAR_MODE_NONE)
            dlg.char_mode_combo.setCurrentIndex(idx_none)
            self.assertIsNone(dlg.planned_jobs()[0].character_tag)

    def test_options_persist_in_ui_state_json(self) -> None:
        from wildcard_deck.config import UIStateStore
        from wildcard_deck.thumbnail_presets import CHAR_MODE_BUILTIN_RANDOM

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            opts = ThumbnailGenerationOptions(
                preset_mode=PRESET_MODE_AUTO,
                default_preset_id=PRESET_ILLUSTRIOUS_WAI_V17_ID,
                character_mode=CHAR_MODE_BUILTIN_RANDOM,
                character_folder=str(root / "Char1"),
                character_folder_include_subfolders=False,
                character_girl_only=False,
            )
            store = UIStateStore(root)
            s = AppSettings.default(root)
            s.thumb_gen_options = opts.to_dict()
            store.save(s)

            s2 = AppSettings.default(root)
            store.load_into(s2)
            restored = ThumbnailGenerationOptions.from_dict(s2.thumb_gen_options)
            self.assertEqual(restored.character_mode, CHAR_MODE_BUILTIN_RANDOM)
            self.assertEqual(restored.default_preset_id, PRESET_ILLUSTRIOUS_WAI_V17_ID)
            self.assertEqual(restored.character_folder, str(root / "Char1"))
            self.assertFalse(restored.character_folder_include_subfolders)
            self.assertFalse(restored.character_girl_only)

            # 不正値は安全に既定値へフォールバック
            bad = ThumbnailGenerationOptions.from_dict({
                "preset_mode": "unknown_preset",
                "default_preset_id": "bad",
                "character_mode": "invalid_mode",
            })
            self.assertEqual(bad.preset_mode, PRESET_MODE_AUTO)
            self.assertEqual(bad.default_preset_id, PRESET_ANIMA_TURBO_ID)
            self.assertEqual(bad.character_mode, CHAR_MODE_NONE)


if __name__ == "__main__":
    unittest.main()
