# Wildcard Deck

🌐 [English](README.md) · **日本語** · [简体中文](README.zh-CN.md) · [한국어](README.ko.md)

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![PySide6](https://img.shields.io/badge/UI-PySide6-41CD52)
![Platform](https://img.shields.io/badge/Platform-Windows-0078D6?logo=windows&logoColor=white)
![Languages](https://img.shields.io/badge/Languages-EN%20%7C%20JA%20%7C%20ZH%20%7C%20KO-6C757D)

**カテゴリー:** Wildcard Desktop Manager  
**機能:** ワイルドカードの作成・編集・整理・検索・合成・ComfyUI / sd-webui 連携

Stable Diffusion のワイルドカードを一元管理するデスクトップアプリです。

増え続ける `.txt` ワイルドカードの整理・検索・サムネイル管理・プロンプト合成・新規作成・ComfyUI へのワンクリック送信・sd-webui 互換 API によるサムネイル生成までを、単一の PySide6 GUI 上で完結させます。

> 主に Windows で開発・検証しています。

## サンプル画像

![Wildcard Deck サンプル](docs/images/sample.svg)

*実スクリーンショットではなく、説明用に加工したイメージ画像です。サムネイルはサンプル画像に差し替えています。*

## 主な機能

### ライブラリ管理
- `.txt` ワイルドカードの読み込み・編集・保存
- 件数表示付きのフォルダツリー、フォルダの作成・名前変更・移動（ドラッグ&ドロップ対応）
- Shift+クリック / ドラッグ矩形による複数選択（エクスプローラー風）
- 右クリックからのカード名変更、同名衝突時の移動ポリシー選択（スキップ／別名／上書き時は既存をゴミ箱へ）
- `sd-dynamic-prompts` / `wildcard-gallery` からのコピー・移動取り込み
- 読み取り専用の整合性チェックレポート（カードと DB の差分、孤児サムネイル、サイドカー欠落、存在しないお気に入り）
- すべての削除操作（カード・フォルダ・サムネイル・退避ファイル・一時ファイル）をゴミ箱移動に統一

### 高度な検索・絞り込み
- 検索演算子: AND（`&` / スペース）、OR（`|`）、除外（`-` / `!`）、フレーズ（`"..."`）、括弧（`(...)`）
- 項目指定: `lora:` `name:` `tag:` `folder:` `body:`
- 状態指定: `has:thumb` `has:lora` `is:fav` `is:natural` `is:tags`
- 正規表現・単語単位一致、全フォルダ横断検索、検索履歴の保存と補完
- お気に入り絞り込み、ベースモデル絞り込み
- 参照先 LoRA が失われた LOST カードの検出・表示切替・LOST のみ表示・LoRA 名の一括置換（ドライラン確認付き）

### プロンプト編集・修飾・合成コンポーザー
- プロンプトタグチップ操作（クリックでコピー、右クリックで編集／コピー／検索）
- `<lora:...>` / `<lyco:...>` タグの色分け表示、LoRA あり／なしでのコピー切替
- 自然文プロンプト向けのアングル・表情プリセット修飾
- ピン留めポーズ＋キャラクター合成コンポーザー

### サムネイル・ギャラリー
- ズームスライダー付きの `.webp` サムネイルグリッド
- 1カード複数画像（`.preview.webp`, `.g2.webp`, `.g3.webp`, …）、ダブルクリックでめくりアニメーション＋枚数ピル表示（`2/3`）。Ctrl+ダブルクリックで全文コピー
- 生成 API を使わずに既存画像をサムネイル登録（`.webp` へ自動リサイズ）
- 上書き時の 1世代退避バックアップ（`_thumb_backup/`）と復元機能
- 不足サムネイルのバックグラウンド一括生成（プリセット、ランダムワイルドカード合成、送信前ドライラン確認、セッション内の一時中断／再開）

### 新規ワイルドカード作成
- キャラクタータブ + 動的カスタムタブ（「+」ボタンで追加）
- 衣装・バリエーションごとのプロンプト管理とダイアログ内サムネイルプレビュー
- 未作成 LoRA 一覧（ベースモデル絞り込み対応）

### ComfyUI 連携
- 選択中のカードや合成プロンプトからワンクリックで **ComfyUI へ送信**（生成キューへ投入）
- SD1.5 / SDXL / Flux / Anima 系の **UI 形式 JSON** および **`Export (API)` 形式 JSON** の両方に対応
- `Note` / `MarkdownNote` / `Reroute` / `PrimitiveNode` / ミュート・バイパスノード、辞書形式の `widgets_values` に対応
- 使用ノードのみ `/object_info/{class_type}` で取得＋メモリキャッシュし高速送信
- 送信ごとのシード自動ランダム化、送信中ボタン表示とトースト通知
- ノードタイトルに `Positive` または `Wildcard Deck` を含めると注入先を明示指定可能
- `ComfyUI-Lora-Manager` の `LoRA Text Loader` 等のテキスト読込ノードがあれば `<lora:...>` タグを自動反映（非対応ワークフローの場合は送信通知に注意書きを表示）
- 入れ子サブグラフや独自 JS 制御ノードを含むワークフローでは、ComfyUI の **Export (API)** 形式 JSON の利用を推奨

#### 推奨 ComfyUI ワークフロー

![推奨 ComfyUI ワークフロー](docs/images/comfyui_recommended_workflow.jpg)

すぐに使えるテンプレートを [`docs/workflows/wildcard_deck_comfyui_recommended.json`](docs/workflows/wildcard_deck_comfyui_recommended.json) に同梱しています。

- Wildcard Deck から送信されたプロンプト内の `<lora:...>` タグ（強度省略の `<lora:name>` も含む）を自動読込し、CLIP エンコード前にタグを除去した上で、ビジュアル解像度選択と A1111 互換 PNG メタデータ保存を行います。
- 必要なカスタムノード: `ComfyUI-Lora-Manager`、`rgthree-comfy`、`ComfyUI-Resolution-Master`
- サンプルの Anima 系 UNET / CLIP / VAE / Turbo LoRA のファイル名は、ご自身の環境のモデルに置き換えてご使用ください（SDXL / Flux の場合はローダーを差し替え）。

### sd-webui API 連携
- AUTOMATIC1111 / Forge / StabilityMatrix 等の sd-webui 互換 API（`/sdapi/v1/txt2img`）に対応
- 接続テスト（JSON 応答検証）、チェックポイント一覧取得、API ステータス監視、ADetailer 対応
- 生成サービスの自動起動・終了制御（オプション。本アプリが起動したプロセスのみ終了対象）

### LoRA・ベースモデル判定
- `cm-info.json` と safetensors ヘッダーからベースモデルを自動判定（キャッシュ対応）
- `ill`（Illustrious）/ `ani`（Anima）/ `mix` バッジ表示と絞り込み

## 保存構造

```text
library/
├── wildcards/                        # ワイルドカード本体（.txt）
│   └── Position/
│       ├── character1.txt
│       └── character1.txt.wcm.json   # カスタムタグ等のサイドカー
└── thumbnails/                       # サムネイル（.webp）
    ├── Position/
    │   ├── character1.preview.webp   # 1枚目
    │   └── character1.g2.webp        # 2枚目以降（.g3, .g4, …）
    └── _thumb_backup/                # 1世代退避バックアップ（.bak）

wildcard_deck.db      # SQLite インデックス
config.json           # 設定
ui_state.json         # UI 状態（ソート順・分割位置・検索履歴等）
```

カスタムタグは各 `.txt` の隣の `.wcm.json` に保存されるため、ワイルドカード本体はプレーンテキストのまま移植できます。

## セットアップ

### 必要なもの
- Windows（推奨／主に検証済み）
- Python 3.10+
- PySide6, Pillow, requests（`requirements.txt` 参照）

### インストール

```bash
git clone https://github.com/rock000914/wildcard-deck.git
cd wildcard-deck
pip install -r requirements.txt
```

### 起動

```bash
python app.py
```

Windows では `run_wildcard_deck.bat` をダブルクリックするとコンソールウィンドウなしで起動できます。

### 表示言語

**設定 → 共通設定 → 表示言語** で `日本語` / `English` / `한국어` / `中文（简体）` を切り替えられます。設定は `config.json` の `ui_language` に保存され、再起動なしで即時反映されます。翻訳カタログは `wildcard_deck/i18n/<code>.json` にあり、未翻訳の文字列は日本語で表示されます。

## 初回設定

1. **設定 → 共通設定** で以下を確認・入力します:
   - **保存先ワイルドカード**: 既定 `library/wildcards`
   - **保存先サムネイル**: 既定 `library/thumbnails`
   - **LoRAフォルダ**: ベースモデル判定・LOST 検出に使用
   - **APIベースURL**: sd-webui 互換 API（既定 `http://127.0.0.1:7860`）、必要に応じて自動起動コマンドを設定
   - **ComfyUI URL**: 既定 `http://127.0.0.1:8171`
   - **ComfyUIワークフロー**: 使用する UI 形式または API 形式の JSON パス
   - **取込元パス**: 既存の `sd-dynamic-prompts` / `wildcard-gallery` フォルダ（任意）
2. **再読込** でライブラリをスキャンします。

閲覧・検索・編集・合成・既存画像のサムネイル登録は、生成サービスが起動していなくても利用できます。

## プロジェクト構成

| ファイル | 役割 |
| --- | --- |
| `app.py` | エントリーポイント |
| `wildcard_deck/main_window.py` | メインウィンドウ |
| `wildcard_deck/api.py` | sd-webui 互換 API クライアント |
| `wildcard_deck/comfyui_client.py` | ComfyUI ワークフロー変換・キュー送信クライアント |
| `wildcard_deck/generation_service.py` | 生成サービスの自動起動・終了制御 |
| `wildcard_deck/repository.py` | SQLite インデックス・ファイル操作・ゴミ箱移動ヘルパー |
| `wildcard_deck/integrity.py` | 読み取り専用の整合性・孤児ファイルチェック |
| `wildcard_deck/models.py` | データモデル（`AppSettings`, `WildcardEntry`） |
| `wildcard_deck/config.py` | `config.json` / `ui_state.json` 永続化 |
| `wildcard_deck/search_query.py` | 検索クエリ構文解析・フィルタ生成 |
| `wildcard_deck/prompt_modifier.py` | アングル・表情プロンプト修飾 |
| `wildcard_deck/slot_composer.py` | ピン留めポーズ合成コンポーザーのロジック |
| `wildcard_deck/thumbnail_presets.py` | サムネイル生成プリセット定義 |
| `wildcard_deck/thumbnail_generation_dialog.py` | 一括サムネイル生成ダイアログ |
| `wildcard_deck/random_generation_dialog.py` | ランダム生成ダイアログ |
| `wildcard_deck/new_wildcard_dialog.py` | 新規ワイルドカード作成ダイアログ |
| `wildcard_deck/settings_dialog.py` | 設定ダイアログ |
| `wildcard_deck/tag_editor.py` | タグチップ編集ウィジェット |
| `wildcard_deck/thumbnail_model.py` | サムネイル一覧モデル・デリゲート |
| `wildcard_deck/thumbnail_workers.py` | サムネイル読込ワーカー |
| `wildcard_deck/single_thumbnail_worker.py` | 単体サムネイル生成ワーカー |
| `wildcard_deck/workers.py` | バックグラウンド走査・一括処理ワーカー |
| `wildcard_deck/widgets.py` | 共通ウィジェット |
| `wildcard_deck/theme.py` | デザインシステムのトークン・ビルダー |
| `wildcard_deck/icons.py` | 2倍解像度の線画アイコン |
| `wildcard_deck/i18n.py` | 言語切替・カタログ読込 |
| `wildcard_deck/i18n/*.json` | 英語・韓国語・中国語の翻訳カタログ |
| `wildcard_deck/ui_utils.py` | ファイルマネージャー連携・共通コンテキストメニュー |
| `wildcard_deck/logging_setup.py` | ローテーションログ設定 |
| `docs/workflows/wildcard_deck_comfyui_recommended.json` | 推奨 ComfyUI ワークフローテンプレート |
| `tests/` | 自動テスト（単体・オフスクリーン GUI テスト） |

## テストの実行

```bash
python -m unittest discover -s tests
```

※ `tests/test_comfyui_client.py` には `http://127.0.0.1:8171` への実接続チェックが含まれます。

## 変更履歴

更新内容は [CHANGELOG.md](CHANGELOG.md) を参照してください。

## ライセンス

未定（TBD）。
