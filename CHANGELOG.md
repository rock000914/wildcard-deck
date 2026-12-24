# Changelog

**Language:** English | [日本語 (full detailed history)](README.ja.md)

All notable changes to Wildcard Deck are summarized here.
The full development notes — including implementation details and verification results — are preserved in Japanese in [README.ja.md](README.ja.md).

## Unreleased — 削除処理のゴミ箱統一と仕上げ整理（C2 / B2 / B4 / A6）

- アプリ本体（`wildcard_deck/`）のすべてのファイル・フォルダ削除を共通ヘルパー `repository.move_to_trash`（`QFile.moveToTrash`）へ統一し、`shutil.rmtree` / `unlink` による完全消去をゼロにした（終了時・作成後の一時プレビュー、サムネイル生成／退避／復元の失敗時一時ファイルを含む）。
- フォルダ削除時にサムネイル退避フォルダ（`_thumb_backup/<folder>`）もゴミ箱へ移動し、カード・フォルダ削除時にお気に入り（`favorites.json`）からも対象パスを自動整理するようにした。
- C2: カード移動時に移動先で同名衝突がある場合、事前に検出して「スキップ（既定）／別名で移動／上書き（既存をゴミ箱へ）」を選べるようにした。
- B2: `RandomGenerationDialog` を `wildcard_deck/random_generation_dialog.py` へ分離（`main_window.py` からの re-export で既存互換を維持）。
- B4 / A6: 未使用の `MainWindow._delete_card` と `WildcardRepository.set_favorite` を整理し、取り込み進行中・完了メッセージの重複表現（「取り込み 取り込み中...」等）を修正した。

## Unreleased — 生成サービス起動と整合性確認

- サムネイル生成前にAPIの応答を確認し、未起動時は設定したコマンド・作業フォルダ・引数で起動して待機する機能を追加。待機中のキャンセル、時間制限、起動失敗表示に対応。起動したプロセスは既定で終了せず、終了設定を有効にした場合も本アプリが起動したプロセスだけを対象にする。
- 複数選択・不足分一括・新規カードのプレビュー生成では、バッチ開始時に接続確認を一度だけ行う。
- 複数カード削除の既定ボタンを「いいえ」に統一。LOST非表示件数をステータスバーに表示し、起動時に設定JSON・カード件数・お気に入りの整合性を確認する。
- 読み取り専用の孤児ファイル・整合性レポートを追加。カードとDBの差、孤児サムネイル、sidecar欠落、存在しないお気に入りを一覧表示する。
- 確認: 全unittest 42件、起動系チェック、LoRAコピー確認9件、お気に入り確認1件が成功。実サービス接続と実データでの画面確認は未実施。
- 制限: 標準ComfyUIのAPI生成には未対応。現行の画像生成要求はStable Diffusion WebUI互換の `/sdapi/v1/txt2img` を使用する。

## Unreleased — 第2回改善（A2 / A4 / A5 / B1 / B7 / C6 / C8）

- A2: 状態表示の言語と用語を統一（「サムネ生成」→「サムネイル生成」、「リネームエラー」→「名前変更エラー」、「Generating thumbnail...」→「サムネイルを生成中...」、「Copied」→「コピーしました」、再読込・取り込み完了のステータスを日本語表記に）。新規キーを en / ko / zh カタログへ追加。
- A4: 生成ごとの「ランダムワイルドカードを使用しますか？」確認を廃止。合成可否は設定 `thumbnail_random_wildcard` のみで決め、設定ダイアログにON/OFFチェックボックスを追加して二重管理を解消。
- A5: ファイル監視による自動再スキャンの進捗をモーダルダイアログからステータスバー表示へ変更（手動再読込は従来のダイアログのまま）。
- B1: テキスト読み込みを `repository.read_text_file`（utf-8-sig → utf-8 → cp932）へ一本化し、`api.py` の重複ループ3箇所を置換。
- B7: 引数解析 `_pi` / `_pf` を `ui_utils.parse_int` / `parse_float` へ共通化（`main_window.py` 2箇所・`settings_dialog.py` 1箇所）。
- C6: 検索履歴を直近10件で保存（新規順・重複は先頭へ移動、空欄は記録しない）。保存先は `ui_state.json` のみとし、検索欄の補完候補として表示。記録タイミングは検索確定時（Enter・フォーカス外れ）とタグ検索時。
- C8: 一括サムネイル生成（不足分一括・複数選択）にドライランを追加。送信予定プロンプトの先頭20件（生成プロンプト接頭辞を含む。ランダム合成分は含まない）を表示し、既定ボタン「いいえ」で確認してから実行する。
- 確認: 全unittest 55件（新規 `tests/test_round2_improvements.py` 13件を含む）が成功。GUI確認は `QT_QPA_PLATFORM=offscreen`＋一時データで実施し、実カード・サムネイル・DB・設定は変更していない。実サービス接続での画面確認は未実施。

## Unreleased — 第3回改善（C3 / C4 / C7 / B3）

- B3: `AppSettings` の保存先分類をフィールドメタデータ（`metadata={"store": "ui"}`）へ統一。`SettingsStore` の除外リストと `UIStateStore` のキー一覧をメタデータから導出。設定ダイアログの手書き再構築（`build_settings` / `_candidate_settings`）を `dataclasses.replace` ベースの共通構築へ置換し、未編集項目は保持されるようにした。二重書きされていた `sort_key` / `sort_order` / `lora_sort_mode` は ui_state のみへ寄せる（読み込み互換は維持）。
- C3前提（F-09残存修正）: LoRAフォルダが存在するが重み0件、または走査に失敗した場合は判定不能としてLOST空にする（コピー検査・抽選候補集合・非同期スナップショット・走査失敗の全経路）。
- C3: 「LOSTカードだけを表示」（Ctrl+5、セッション内のみ・非表示トグルと排他）を表示メニューへ追加。フォルダ件数・ステータス表示も連動。
- C3: 「LOST参照LoRA名を置換…」を追加。旧名を選択し新名を入力すると、対象カードと置換件数・先頭20件のドライラン（既定「いいえ」）を表示してから実行する。置換は `<lora:旧名:重み>` の重みと表記を保持し完全一致のみ（`<lyco:…>` は対象外）。カード毎に再読込して件数が変わっていたらスキップし、成功／失敗／スキップを報告する。全体ロールバックはしない。
- C4: サムネイルの上書き前に前世代を1世代だけ退避する（`{thumbnail_root}/_thumb_backup/` 配下の `.bak`。ギャラリーには混ざらない）。退避に失敗した場合は上書きを中止する。カードの移動・名前変更・削除時は退避も追随／ゴミ箱へ移す。「前回のサムネイルに戻す…」（ツールメニュー・右クリック）で確認のうえ1段階だけ復元し、退避はゴミ箱へ移す。
- C7: 生成バッチの中断時に残キューを保持し、「サムネイル生成を再開」から続きを実行できるようにした（不足分一括・複数選択の両方。複数選択には中断アクションも追加）。不足分ワーカーはキャンセル時に未着手分を通知する。再開時はドライラン確認と生成サービス確認を再実行する。保持はセッション内のみ（アプリ終了を跨がない）。
- 確認: 全unittest 71件（新規 `tests/test_round3_improvements.py` 16件を含む）が成功。GUI確認は `QT_QPA_PLATFORM=offscreen`＋一時データで実施し、実カード・サムネイル・DB・設定は変更していない。実サービス接続での画面確認は未実施。

## Unreleased — Standalone Wildcard Deck body

- Added a LOST-card visibility toggle and excluded LOST cards from random generation and thumbnail composition candidates.
- The `wildcard_deck/` folder is now the standalone app body and the source of truth for GitHub (push origin switched to it). The Python package and the SQLite index were renamed from `wildcard_manager/` / `wildcard_manager.db` to `wildcard_deck/` / `wildcard_deck.db`; imports, the i18n catalog path, the logger name, tests, README and docs were updated accordingly (verified: 360 catalog entries load per language; py_compile/import pass offscreen).
- The original `H:\wildcard manager\wildcard_manager` package keeps its name untouched — the opencode session history depends on that exact path; separation was done by copy, never by renaming/moving it.
- Non-code working files (LoRA training experiments, backups, logs, editor debris) were moved back to the `H:\wildcard manager` side or sent to the Recycle Bin; none were erased.
- The `AppUserModelID` (`CompassLab.WildcardManager`) and the icon asset file name (`wildcard_manager_icon.ico`) remain unchanged.

## Unreleased — Renamed to Wildcard Deck

- Renamed the product from "Wildcard Manager" to **Wildcard Deck** (window title, application name, About dialog, and documentation).
- The launcher was renamed to `run_wildcard_deck.bat` / `.vbs` (kept). The Python package directory and the SQLite index were first renamed to `wildcard_deck/` / `wildcard_deck.db`, but that folder also contained many non-code working files, so the package and DB were reverted to their original names (`wildcard_manager/` and `wildcard_manager.db`), and the non-code files were separated into a new top-level `wildcard_deck/` folder that is **not** part of the Python package and is never imported. The `AppUserModelID` (`CompassLab.WildcardManager`) and the icon asset file name (`wildcard_manager_icon.ico`) remain unchanged.
- Officially set the **category** to *Wildcard Desktop Manager* and the **feature set** to ワイルドカードの作成・編集・整理・検索 (create / edit / organize / search wildcards).

## Unreleased — Localization

- UI language selector (Japanese / English / Korean / Simplified Chinese) in Settings > General; stored as `ui_language` in `config.json` and applied immediately without a restart
- Translation catalogs in `wildcard_manager/i18n/en.json`, `ko.json`, and `zh.json` (keyed by the Japanese source text); untranslated strings fall back to Japanese
- Settings: the LoRA folder now appears at the top of the General tab
- API errors are translated into readable, cause-specific messages (connection refused / timeout / HTTP / SSL)
- Removed the unused `app.pyw` entry point

## v2.5 — 2026-11-03 — UI Redesign

A visual redesign only, modeled on professional asset browsers. Existing workflows were not changed, except for the new prompt-tag actions below.

- New design system in `theme.py`: dark navy palette, 8px spacing grid, unified 36px controls, and shared widget builders as the single source for appearance
- New `icons.py`: emoji icons replaced with 16px line icons drawn at 2x resolution
- Hardcoded colors removed across dialogs and widgets; remaining colors are data colors (base-model badges, palettes), not theme colors
- LoRA base-model scan moved off the main thread — fixes a Windows "Not Responding" freeze on startup (main-thread wait 1.41s → 0.00s, list display 3.95s → 2.10s in measurement)
- Header, folder tree (two-column with right-aligned counts), cards (8px radius, 1:1.35 face, base-model pills), detail panel, and status bar restyled
- Prompt tags: click a tag chip to copy it; right-click for Edit / Copy / Search (search filters the card list); copy feedback is now an animated toast (4s)
- Assign an existing image as a thumbnail (right-click / Tools menu), resized to max 1024px, saved in the same `.preview.webp` format as generated thumbnails
- Multiple thumbnails per card (`.g2`, `.g3`, …), double-click flip animation, page pill (`2/3`), and delete-thumbnail-only actions by page via the Recycle Bin
- Wider cards: aspect ratio 2:3 → 1:1.35, implemented as cover-crop (top-weighted) rather than stretching, so faces are not distorted
- Fixed: case-insensitive Windows path comparison for thumbnails — a single thumbnail was being counted as two on all 7,575 cards with thumbnails

## v2.4 — 2026-10-14 — Favorites, Base-Model Badges, Folder Operations

- Favorites: star toggle on thumbnails, favorites node in the folder tree, persisted in `favorites.json`, the DB, and sidecar JSON
- LoRA base-model detection from `cm-info.json` and safetensors headers, with `ill` / `ani` / `mix` badges
- Base-model filter for the not-yet-created LoRA list, with colored base-model badges
- Folder create / rename / move from the folder tree (dialog + drag & drop), with name validation and entry-path rewriting
- LoRA sort mode persisted in `ui_state.json`

## v2.3 — 2026-07-11 — Move Dialog, Explorer Fix, Refactoring

- Move dialog folder tree unified with the main view; button order fixed
- Fixed Explorer launch for paths containing Japanese characters or spaces
- `main_window.py` split from 4,428 to 3,216 lines (`workers.py`, `widgets.py`, `settings_dialog.py` extracted)
- Logging introduced (`logging_setup.py`, rotating file handler); silent `except: pass` blocks replaced with debug logging
- Dependency version ranges pinned in `requirements.txt`

## v2.2 — 2026-07-07 — Selection & UI

- Shift+click rectangular range selection, Explorer-style
- Rename a card from the right-click menu (file name and DB entry stay in sync)
- Color-coded LoRA tags (`<lora:…>`, `<lyco:…>`)
- Tag delete mode with clearer visual state
- Bug fixes: scroll offset in range selection, selection anchor reset on model change, `.preview` suffix handling on rename

## v2.1 — 2026-06-26 — Windows Stability & Instant Thumbnail Refresh

- Fixed WinError 6 crashes with safe `Path.resolve()` wrappers
- Fixed handle leak in the file-manager launcher
- Thumbnails now refresh instantly after generation; race conditions and stale-cache overwrites fixed
- Cache keys changed to relative POSIX paths; generated-thumbnail cache protection (3s)
- LoRA matching by name set; "show all LoRAs" option in the uncreated-LoRA grid

## v2.0 — 2026-06-24 — Major Overhaul

Bug fixes, performance work, and architecture changes based on an external review.

- Fixed a critical context-menu bug that deleted the input field itself, numeric-parse crashes, API false positives on HTML responses, data loss on file overwrite, and path traversal outside the library
- Performance: O(1) thumbnail existence checks, single-pass library scan, SQLite WAL/PRAGMA tuning, background batch thumbnail generation, LRU content cache, SQL-side sorting
- Architecture: `main_window.py` split into `thumbnail_model.py`, `thumbnail_workers.py`, `tag_editor.py`, `new_wildcard_dialog.py`, and `ui_utils.py`; unique constraint on relative paths
- Features: random wildcard combination for thumbnail generation, ADetailer support, checkpoint list, live API generation status, dynamic tabs in the creation dialog
- Security: path validation after `resolve()`, safe overwrite via `shutil.move` / `copy2`
- Removed hardcoded personal paths from defaults

## v1.x — Initial Release

- Load, edit, and save wildcards; folder-tree filtering
- Search by file name, contents, custom tags, and LoRA name
- Thumbnail display and generation
- Copy / move import from `sd-dynamic-prompts` and `wildcard-gallery`
- Custom tags in sidecar `.wcm.json` files

Known issues in v1.x (all fixed in v2.0) included the context-menu deletion bug, crashes on invalid numeric input, API false positives, overwrite data-loss risk, path traversal, and slow thumbnail checks on large libraries.
