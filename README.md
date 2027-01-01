# Wildcard Deck

🌐 **English** · [日本語](README.ja.md) · [简体中文](README.zh-CN.md) · [한국어](README.ko.md)

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![PySide6](https://img.shields.io/badge/UI-PySide6-41CD52)
![Platform](https://img.shields.io/badge/Platform-Windows-0078D6?logo=windows&logoColor=white)
![Languages](https://img.shields.io/badge/Languages-EN%20%7C%20JA%20%7C%20ZH%20%7C%20KO-6C757D)

**Category:** Wildcard Desktop Manager  
**Features:** Create, edit, organize, search, compose, and send wildcards to ComfyUI / sd-webui

A desktop app for managing Stable Diffusion wildcards in one place.

Wildcard Deck keeps a growing collection of `.txt` wildcard files organized, searchable, and visual — with multi-image thumbnails, custom tags, favorites, LoRA / base-model awareness, prompt modifiers, a character composer, one-click ComfyUI queueing, and thumbnail generation via sd-webui-compatible APIs, all in a single PySide6 GUI.

> Primarily developed and tested on Windows.

## Sample

![Wildcard Deck sample](docs/images/sample.svg)

*AI-generated mockup image for illustration purposes — not an actual screenshot. Thumbnails are replaced with sample artwork.*

## Features

### Library & Organization

- Load, edit, and save `.txt` wildcard files
- Folder tree with per-folder counts, plus create, rename, and move operations (drag & drop supported)
- Explorer-style multi-selection with Shift+click and drag rectangle
- Right-click rename with conflict-safe move policies (skip / rename / overwrite to Recycle Bin)
- Import (copy / move) from `sd-dynamic-prompts` and `wildcard-gallery` libraries
- Read-only integrity check report (card vs. DB differences, orphan thumbnails, missing sidecars, missing favorites)
- Unified Recycle Bin / Trash deletion across all delete operations (cards, folders, thumbnails, backups, and temporary files)

### Advanced Search & Filtering

- Query operators: AND (`&` / space), OR (`|`), exclude (`-` / `!`), exact phrases (`"..."`), and grouping (`(...)`)
- Field filters: `lora:`, `name:`, `tag:`, `folder:`, `body:`
- State filters: `has:thumb`, `has:lora`, `is:fav`, `is:natural`, `is:tags`
- Regular expression and whole-word match modes, cross-folder search, and saved search history
- Favorites filtering and base-model filtering
- LOST LoRA card detection, visibility toggle, LOST-only view, and batch LoRA name replacement (with dry-run confirmation)

### Prompt Editing, Modifiers & Character Composer

- Clickable prompt tag chips (click to copy; right-click to edit, copy, or search)
- Color-coded LoRA tags (`<lora:...>`, `<lyco:...>`)
- Copy prompts with or without LoRA tags
- Angle and expression modifier presets for natural-language prompts
- Pinned-pose character composer for combining poses and characters

### Thumbnails & Gallery

- Fast `.webp` thumbnail grid with adjustable zoom slider
- Multiple images per card (`.preview.webp`, `.g2.webp`, `.g3.webp`, …) with double-click flip animation and page pill indicator (`2/3`); Ctrl+double-click copies the full prompt
- Assign any existing image as a thumbnail without an API (resized cleanly to `.webp`)
- 1-step thumbnail rollback backup (`_thumb_backup/`) when overwriting thumbnails
- Background batch generation for missing thumbnails with generation presets, optional random wildcard combination, dry-run preview, and pause/resume within a session

### Creating Wildcards

- Character tab plus dynamic custom tabs (add your own with "+")
- Build and manage prompts per outfit / variation with in-dialog thumbnail previews
- Browse LoRAs that do not have a wildcard yet, filterable by base model

### ComfyUI Integration

- One-click **Send to ComfyUI** from the selected card or composed prompt
- Supports both standard **UI-format** workflow JSON and **`Export (API)`** workflow JSON across SD1.5, SDXL, Flux, and Anima graphs
- Handles `Note`, `MarkdownNote`, `Reroute`, `PrimitiveNode`, muted/bypassed nodes, and dict-style `widgets_values`
- Fast per-node `/object_info/{class_type}` lookup with in-memory caching
- Automatic seed randomization on every send and instant sending feedback (toast notification + button state)
- Target a specific prompt node explicitly by including `Positive` or `Wildcard Deck` in its node title
- Works with LoRA-text-loading workflows (e.g. `ComfyUI-Lora-Manager` `LoRA Text Loader`); displays a notice if a workflow does not auto-load `<lora:...>` tags
- For workflows with nested subgraphs or custom JS-driven widgets, using ComfyUI's **Export (API)** JSON format is recommended

#### Recommended ComfyUI Workflow

![Recommended ComfyUI workflow](docs/images/comfyui_recommended_workflow.jpg)

A ready-to-use template is included at [`docs/workflows/wildcard_deck_comfyui_recommended.json`](docs/workflows/wildcard_deck_comfyui_recommended.json).

- Auto-loads `<lora:...>` tags directly from prompts sent by Wildcard Deck (including weight-omitted `<lora:name>` syntax), strips LoRA tags before CLIP encoding, provides a visual resolution selector, and embeds A1111-compatible PNG metadata.
- Required custom nodes: `ComfyUI-Lora-Manager`, `rgthree-comfy`, `ComfyUI-Resolution-Master`.
- Replace the example Anima UNET / CLIP / VAE / Turbo LoRA filenames with your own models (or swap the loaders for SDXL / Flux).

### sd-webui API Integration

- Works with AUTOMATIC1111, Forge, and StabilityMatrix sd-webui-compatible APIs (`/sdapi/v1/txt2img`)
- Connection test with JSON response validation, checkpoint fetching, live API status indicator, and ADetailer support
- Optional auto-start and shutdown control for the local generation service (stops only processes started by Wildcard Deck)

### LoRA & Base Model Awareness

- Automatic base-model detection from `cm-info.json` and safetensors headers (cached across launches)
- Base-model badges on cards — `ill` (Illustrious), `ani` (Anima), `mix` — and filtering by base model

## Storage Layout

```text
library/
├── wildcards/                        # Wildcard files (.txt)
│   └── Position/
│       ├── character1.txt
│       └── character1.txt.wcm.json   # Custom tags & metadata sidecar
└── thumbnails/                       # Thumbnails (.webp)
    ├── Position/
    │   ├── character1.preview.webp   # 1st image
    │   └── character1.g2.webp        # 2nd and later images (.g3, .g4, …)
    └── _thumb_backup/                # 1-step rollback backups (.bak)

wildcard_deck.db      # SQLite index
config.json           # Settings
ui_state.json         # UI state (sort order, splitter positions, search history, …)
```

Custom tags are stored in a sidecar `.wcm.json` file next to each `.txt`, so your wildcard files themselves stay plain text and portable.

## Getting Started

### Requirements

- Windows (recommended / primarily tested)
- Python 3.10+
- PySide6, Pillow, requests — see `requirements.txt`

### Install

```bash
git clone https://github.com/rock000914/wildcard-deck.git
cd wildcard-deck
pip install -r requirements.txt
```

### Run

```bash
python app.py
```

On Windows, you can also double-click `run_wildcard_deck.bat` to launch without a console window.

### Languages

Choose **Settings → General → Language** to switch between 日本語, English, 한국어, and 中文（简体）. The choice is saved as `ui_language` in `config.json` and applies immediately without a restart. Translation catalogs live in `wildcard_deck/i18n/<code>.json` (keyed by the Japanese source text); untranslated strings fall back to Japanese.

## First-Time Setup

1. Open **Settings → General** and configure:
   - **Library root** — wildcard folder (default: `library/wildcards`)
   - **Thumbnail root** — thumbnail folder (default: `library/thumbnails`)
   - **LoRA folder** — local LoRA directory (used for base-model badges and LOST detection)
   - **API base URL** — sd-webui-compatible API endpoint (default: `http://127.0.0.1:7860`) and optional **Generation service start command**
   - **ComfyUI URL** — ComfyUI server address (default: `http://127.0.0.1:8171`)
   - **ComfyUI workflow** — path to your UI-format or API-format workflow JSON
   - **Import source paths** — existing `sd-dynamic-prompts` / `wildcard-gallery` folders, if any
2. Click **Reload** to scan your library.

Browsing, searching, editing, composing, and assigning existing images as thumbnails work without any generation backend running.

## Project Structure

| File | Role |
| --- | --- |
| `app.py` | Entry point |
| `wildcard_deck/main_window.py` | Main window |
| `wildcard_deck/api.py` | sd-webui-compatible API client |
| `wildcard_deck/comfyui_client.py` | ComfyUI workflow converter & queue client |
| `wildcard_deck/generation_service.py` | Optional local generation service lifecycle controller |
| `wildcard_deck/repository.py` | SQLite index, filesystem operations, Recycle Bin helper |
| `wildcard_deck/integrity.py` | Read-only library integrity & orphan-file checks |
| `wildcard_deck/models.py` | Data models (`AppSettings`, `WildcardEntry`) |
| `wildcard_deck/config.py` | `config.json` and `ui_state.json` persistence |
| `wildcard_deck/search_query.py` | Search query parser & filter compiler |
| `wildcard_deck/prompt_modifier.py` | Angle & expression prompt modifiers |
| `wildcard_deck/slot_composer.py` | Pinned-pose character composer logic |
| `wildcard_deck/thumbnail_presets.py` | Thumbnail generation preset profiles |
| `wildcard_deck/thumbnail_generation_dialog.py` | Batch thumbnail generation dialog |
| `wildcard_deck/random_generation_dialog.py` | Random generation dialog |
| `wildcard_deck/new_wildcard_dialog.py` | New-wildcard creation dialog |
| `wildcard_deck/settings_dialog.py` | Settings dialog |
| `wildcard_deck/tag_editor.py` | Prompt tag chip editor widget |
| `wildcard_deck/thumbnail_model.py` | Thumbnail list model and delegate |
| `wildcard_deck/thumbnail_workers.py` | Thumbnail loading workers |
| `wildcard_deck/single_thumbnail_worker.py` | Single-thumbnail generation worker |
| `wildcard_deck/workers.py` | Background scan and batch workers |
| `wildcard_deck/widgets.py` | Shared widgets |
| `wildcard_deck/theme.py` | Design system tokens and widget builders |
| `wildcard_deck/icons.py` | 2x line icons |
| `wildcard_deck/i18n.py` | UI language switching and catalog loader |
| `wildcard_deck/i18n/*.json` | English / Korean / Chinese translation catalogs |
| `wildcard_deck/ui_utils.py` | File-manager helpers and shared context menus |
| `wildcard_deck/logging_setup.py` | Rotating file logging setup |
| `docs/workflows/wildcard_deck_comfyui_recommended.json` | Recommended ComfyUI workflow template |
| `tests/` | Automated unit and offscreen GUI tests |

## Running Tests

```bash
python -m unittest discover -s tests
```

Note: tests in `tests/test_comfyui_client.py` include a live connection check against `http://127.0.0.1:8171` when run directly.

## Changelog

See [CHANGELOG.md](CHANGELOG.md) for release notes and recent changes.

## License

Not yet specified (TBD).
