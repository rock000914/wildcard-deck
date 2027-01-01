from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(slots=True)
class AppSettings:
    library_root: str
    thumbnail_root: str
    source_wildcard_root: str
    source_thumbnail_root: str
    # 表示言語: ja / en / ko / zh（wildcard_deck/i18n のカタログに対応）
    ui_language: str = "ja"
    api_base_url: str = "http://127.0.0.1:7860"
    api_timeout_sec: int = 120
    comfyui_base_url: str = "http://127.0.0.1:8171"
    comfyui_workflow_path: str = ""
    generation_start_command: str = ""
    generation_start_working_dir: str = ""
    generation_start_arguments: str = ""
    generation_start_timeout_sec: int = 180
    generation_stop_after_generation: bool = False
    generation_prompt_prefix: str = ""
    generation_negative_prompt: str = ""
    generation_width: int = 512
    generation_height: int = 768
    generation_steps: int = 20
    generation_cfg_scale: float = 7.0
    generation_sampler_name: str = "Euler a"
    generation_extra_payload_json: str = "{}"
    thumbnail_random_wildcard: bool = False
    thumbnail_random_wildcard_root: str = ""
    include_lora_on_copy: bool = True
    # B3: 保存先はフィールドの metadata={"store": "ui"} で宣言する（config.py がこれを参照）
    thumbnail_size: int = field(default=260, metadata={"store": "ui"})
    hide_lost_cards: bool = field(default=False, metadata={"store": "ui"})
    random_output_root: str = ""
    random_save_mode: str = "date_folder"
    random_concept_root: str = ""
    random_concept_include_subfolders: bool = True
    random_wildcard_per_generation: bool = False
    random_character_root: str = ""
    random_character_include_subfolders: bool = True
    random_prompt: str = ""
    random_negative_prompt: str = ""
    random_width: int = 512
    random_height: int = 768
    random_steps: int = 20
    random_batch_count: int = 1
    random_batch_size: int = 1
    random_cfg_scale: float = 7.0
    random_sampler_name: str = "Euler a"
    random_seed_mode: str = "random"
    random_seed: int = -1
    random_checkpoint_name: str = ""
    generation_adetailer_enabled: bool = False
    random_adetailer_enabled: bool = False
    window_width: int = field(default=1780, metadata={"store": "ui"})
    window_height: int = field(default=1040, metadata={"store": "ui"})
    window_maximized: bool = field(default=False, metadata={"store": "ui"})
    splitter_sizes: list[int] = field(default_factory=lambda: [260, 1020, 520], metadata={"store": "ui"})
    # ツリーとLoRAフィルタの縦配分は折半。従来(420:880≈3:7)はLoRA側ばかり広く、ツリーが常に不足気味だった
    left_split_sizes: list[int] = field(default_factory=lambda: [460, 460], metadata={"store": "ui"})
    last_folder: str = field(default="", metadata={"store": "ui"})
    sort_mode: str = field(default="name_asc", metadata={"store": "ui"})
    sort_key: str = field(default="name", metadata={"store": "ui"})
    sort_order: str = field(default="asc", metadata={"store": "ui"})
    lora_root: str = ""
    lora_sort_mode: str = field(default="added_desc", metadata={"store": "ui"})
    scroll_step: int = 30
    # 新規ワイルドカードダイアログで追加されたカスタムタブ（キャラクタータブ以外）の設定。
    # [{"name": "タブ名", "save_path": "/path/to/folder"}, ...]
    # アプリ再起動後もダイアログを開いたときに復元するため config.json に保存する。
    new_wildcard_custom_tabs: list[dict] = field(default_factory=list)
    # 検索履歴（直近10件、新規順）。UI状態として ui_state.json へ保存する（config.json には書かない）
    search_history: list[str] = field(default_factory=list, metadata={"store": "ui"})
    # サムネイル生成ダイアログの前回選択条件（ui_state.json に永続化）
    thumb_gen_options: dict = field(default_factory=dict, metadata={"store": "ui"})

    @classmethod
    def default(cls, app_dir: Path) -> "AppSettings":
        """デフォルト設定を構築する。

        H4 修正: 以前は ``H:\\StabilityMatrix\\...`` のように開発者個人の
        Windows 環境依存パスがデフォルトとして埋め込まれており、他ユーザー
        環境では必ず存在しないパスになっていた。配布時に問題になるため、
        空文字に変更し、初回起動後にユーザーが設定ダイアログで入力する想定。
        """
        library_root = app_dir / "library" / "wildcards"
        thumbnail_root = app_dir / "library" / "thumbnails"
        return cls(
            library_root=str(library_root),
            thumbnail_root=str(thumbnail_root),
            source_wildcard_root="",
            source_thumbnail_root="",
            random_output_root=str(app_dir / "generated"),
            random_concept_root=str(library_root / "Position"),
            random_character_root=str(library_root),
        )


@dataclass(slots=True)
class WildcardEntry:
    rel_path: str
    abs_path: str
    folder: str
    name: str
    stem: str
    content: str = ""
    first_line: str = ""
    line_count: int = 0
    custom_tags: list[str] = field(default_factory=list)
    lora_names: list[str] = field(default_factory=list)
    thumbnail_path: str | None = None
    has_thumbnail: bool = False
    is_favorite: bool = False
    search_text: str = ""

    @property
    def path_obj(self) -> Path:
        """未使用だが外部互換性のために残す（L1 修正候補だったが念のため残置）。

        呼び出し元が現状無いため将来的に削除可能。
        """
        return Path(self.abs_path)
