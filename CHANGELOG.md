# Changelog

All notable changes to Wildcard Deck are documented in this file.

## Unreleased

### Added

- **ComfyUI queue integration** (`wildcard_deck/comfyui_client.py`):
  - One-click **Send to ComfyUI** buttons for the selected card and composed prompt.
  - Supports both UI-format workflow JSON and `Export (API)` workflow JSON across SD1.5, SDXL, Flux, and Anima graphs.
  - Handles `Note`, `MarkdownNote`, `Reroute`, `PrimitiveNode`, muted/bypassed nodes, and dict-style `widgets_values`.
  - Per-node `/object_info/{class_type}` lookup with in-memory caching for fast queue submission.
  - Automatic seed randomization on each send, instant toast feedback, and busy button state.
  - Explicit prompt-node targeting via node titles containing `Positive` or `Wildcard Deck`.
  - Detects workflows that support `<lora:...>` tag loading and warns when a workflow does not.
  - Added `ComfyUI URL` and `ComfyUI workflow` settings in **Settings → General**, plus EN / KO / ZH translations.
- **Advanced search query & options** (`wildcard_deck/search_query.py`):
  - Supports AND (`&` / space), OR (`|`), exclude (`-` / `!`), phrases (`"..."`), grouping (`(...)`), field filters (`lora:`, `name:`, `tag:`, `folder:`, `body:`), and state filters (`has:thumb`, `has:lora`, `is:fav`, `is:natural`, `is:tags`).
  - Added search options menu (search scope, match mode including regex & whole-word, cross-folder search, favorites, thumbnail filter, prompt format) and saved search history (up to 10 entries in `ui_state.json`).
- **Pinned-pose character composer** (`wildcard_deck/slot_composer.py`) for combining a pinned pose with multiple character slots.
- **Prompt modifiers** (`wildcard_deck/prompt_modifier.py`) with angle and expression presets for natural-language prompts.
- **Thumbnail generation presets & dialog** (`wildcard_deck/thumbnail_presets.py`, `wildcard_deck/thumbnail_generation_dialog.py`) with dry-run previews and session pause/resume for batch jobs.
- **1-step thumbnail rollback backup**: existing thumbnails are backed up to `_thumb_backup/` before overwriting and can be restored from the menu or right-click menu.
- **Generation service auto-start & lifecycle control** (`wildcard_deck/generation_service.py`) to optionally launch and monitor a local sd-webui-compatible API before generation (stops only processes started by Wildcard Deck).
- **LOST LoRA card tools**: LOST-only view filter and batch LoRA name replacement with dry-run confirmation.
- **Read-only integrity check report** (`wildcard_deck/integrity.py`) listing card/DB differences, orphan thumbnails, missing sidecars, and invalid favorites.
- **Conflict policies for moving cards**: choose skip, rename, or overwrite (existing file sent to Recycle Bin) when a filename collision occurs.
- **Expanded automated test suite** in `tests/` covering unit and offscreen GUI workflows.

### Changed

- Unified all file and folder deletions across `wildcard_deck/` onto Recycle Bin / Trash removal (`repository.move_to_trash`).
- Extracted `RandomGenerationDialog` into `wildcard_deck/random_generation_dialog.py`.
- Consolidated `AppSettings` storage classification via field metadata (`metadata={"store": "ui"}`) and `dataclasses.replace`-based settings updates.
- Switched automatic file-watcher rescans to non-blocking status bar progress updates.
- Unified text file decoding via `repository.read_text_file` (`utf-8-sig` → `utf-8` → `cp932`) and numeric parsing helpers in `ui_utils.py`.
- Removed per-generation random-wildcard confirmation popup in favor of the `thumbnail_random_wildcard` setting checkbox.
- Improved startup speed by deferring full safetensors header scanning with on-disk caching.
- Renamed package and SQLite index cleanly to `wildcard_deck/` and `wildcard_deck.db`, and expanded EN / KO / ZH translation catalogs.

### Fixed

- Fixed NewWildcardDialog bugs and LoRA filtering / detail panel edge cases.
- Prevented false-positive LOST detection when a LoRA directory is empty or unreadable.
- Kept favorite paths and backup files synchronized on card/folder move, rename, and delete.
- Cleaned up duplicate progress/completion phrasing in import status messages.

## v2.5 — 2026-11-03

- Redesigned the UI with a unified dark navy design system (`theme.py`), 8px spacing grid, 36px controls, and 2x line icons (`icons.py`).
- Moved LoRA base-model scanning off the main thread to eliminate startup UI freezes.
- Added clickable prompt tag chips (click to copy; right-click to edit, copy, or search) with animated toast notifications.
- Added assigning existing images as thumbnails (`.preview.webp`, max 1024px) without an API.
- Added multi-image thumbnails per card (`.g2`, `.g3`, …), double-click flip animation, page indicator pill (`2/3`), and per-page Recycle Bin deletion.
- Adjusted card face aspect ratio to `1:1.35` with top-weighted cover cropping so portraits are not stretched.
- Fixed case-insensitive Windows thumbnail path comparison that caused single thumbnails to be counted twice.

## v2.4 — 2026-10-14

- Added favorites with thumbnail star toggle, folder tree filter, and persistence across DB, `favorites.json`, and sidecar JSON.
- Added automatic LoRA base-model detection from `cm-info.json` and safetensors headers with `ill` / `ani` / `mix` badges.
- Added base-model filtering in the uncreated-LoRA list.
- Added folder create, rename, and move operations (dialog and drag & drop) in the folder tree.
- Persisted `lora_sort_mode` in `ui_state.json`.

## v2.3 — 2026-07-11

- Unified the move dialog folder tree with the main view and fixed button ordering.
- Fixed Explorer launching for paths containing Japanese characters or spaces.
- Split `main_window.py` into `workers.py`, `widgets.py`, and `settings_dialog.py`.
- Added rotating file logging (`logging_setup.py`) and replaced silent exception blocks with debug logs.
- Pinned dependency version ranges in `requirements.txt`.

## v2.2 — 2026-07-07

- Added Explorer-style Shift+click rectangular range selection.
- Added right-click card renaming synchronized with DB entries.
- Added color-coded `<lora:...>` / `<lyco:...>` tags and clearer tag delete mode styling.
- Fixed range-selection scroll offset, selection anchor reset on model switch, and `.preview` suffix preservation on rename.

## v2.1 — 2026-06-26

- Fixed Windows `WinError 6` crashes with safe `Path.resolve()` wrappers and fixed handle leaks in the file-manager launcher.
- Added immediate thumbnail refresh after generation with token-based stale-task protection.
- Switched cache keys to relative POSIX paths with short-lived cache protection after writes.
- Improved LoRA matching precision and added "show all LoRAs" in the uncreated-LoRA grid.

## v2.0 — 2026-06-24

- Fixed context-menu deletion bug, invalid numeric parsing crashes, HTML 200 OK API false positives, overwrite data-loss risk, and path traversal vulnerabilities.
- Added O(1) thumbnail checks, single-pass library scanning, SQLite WAL tuning, background batch thumbnail generation, LRU content cache, and SQL-side sorting.
- Modularized `main_window.py` into `thumbnail_model.py`, `thumbnail_workers.py`, `tag_editor.py`, `new_wildcard_dialog.py`, and `ui_utils.py`.
- Added random wildcard combination during generation, ADetailer support, checkpoint listing, live API status indicator, and dynamic tabs in the creation dialog.
- Removed hardcoded personal paths from defaults.

## v1.x

- Initial release with wildcard loading/editing/saving, folder tree filtering, full-text/tag/LoRA search, thumbnail generation, library import (`sd-dynamic-prompts` / `wildcard-gallery`), and sidecar `.wcm.json` custom tags.
