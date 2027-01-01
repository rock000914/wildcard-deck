from __future__ import annotations

import json
import logging
import re
import shutil
import os
import sqlite3
import tempfile
import uuid
from pathlib import Path
import time
from datetime import datetime
from PIL import Image
from PySide6.QtCore import QFile

log = logging.getLogger(__name__)

from .models import AppSettings, WildcardEntry

LORA_PATTERN = re.compile(r"<lora:([^:>]+)(?::[^>]+)?>", re.IGNORECASE)
THUMBNAIL_EXTENSIONS = (".webp", ".png", ".jpg", ".jpeg")
TEXT_ENCODINGS = ("utf-8-sig", "utf-8", "cp932")
_NATURAL_SPLIT = re.compile(r"(\d+)")


def read_text_file(path: Path) -> str:
    """テキストファイル読み込みの共通実装（B1）。

    utf-8-sig → utf-8 → cp932 の順に試し、最後は置換文字で読み切る。
    BOM は utf-8-sig 側で剥がれる。api.py 側の重複ループはこれへ一本化する。
    """
    for encoding in TEXT_ENCODINGS:
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
    return path.read_text(encoding="utf-8", errors="replace")


def move_to_trash(path: Path | str) -> bool:
    """ファイルまたはフォルダをゴミ箱へ移動する（完全消去の代替）。"""
    target = Path(path)
    try:
        if not target.exists():
            return False
        if hasattr(QFile, "moveToTrash"):
            return bool(QFile.moveToTrash(str(target)))
        return False
    except Exception:
        log.debug("Failed to move path to trash: %s", target, exc_info=True)
        return False


class _ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def _safe_resolve(path: Path) -> str:
    """Windows 環境で Path.resolve() が OSError [WinError 6] を投げる問題へ対処する。

    strict=False で呼んでも Windows ではレースコンディションやハンドル問題で
    例外が上がるケースがある。その場合は absolute() にフォールバックし、
    それでも失敗する場合は str(path) を返す。

    これにより scan_library / move_entry / delete_folder / _transfer_file /
    _build_entry / _portable_abs_path など resolve() を呼ぶ全箇所で安全に
    絶対パス文字列を取得できる。

    【方針A】パス正規化を一元化する目的で用意した共通関数。
    """
    try:
        return str(path.resolve(strict=False))
    except (OSError, ValueError):
        try:
            return str(path.absolute())
        except Exception:
            log.debug("Failed to resolve path: %s", path, exc_info=True)
            return str(path)


def _safe_resolve_path(path: Path) -> Path:
    """Path 型で欲しい場合の _safe_resolve 版。

    move_entry / delete_folder では resolve() 済みの Path が必要なため用意した。
    """
    try:
        return path.resolve(strict=False)
    except (OSError, ValueError):
        try:
            return path.absolute()
        except Exception:
            log.debug("Failed to resolve path: %s", path, exc_info=True)
            return path


def natural_sort_key(text: str) -> tuple[object, ...]:
    parts = _NATURAL_SPLIT.split(text.lower())
    key: list[object] = []
    for part in parts:
        if not part:
            continue
        if part.isdigit():
            key.append((0, int(part)))
        else:
            key.append((1, part))
    return tuple(key)


def sidecar_metadata_path(txt_path: Path) -> Path:
    return txt_path.with_suffix(txt_path.suffix + ".wcm.json")


_SAFE_REPLACE_DELAYS = (0.05, 0.1, 0.15, 0.2, 0.3, 0.4, 0.5, 0.5)


def safe_replace(src: Path | str, dst: Path | str, *, retries: int = 8) -> None:
    """Windows のクラウド同期（Google Drive 等）やウイルス対策の瞬間ロック（WinError 32 / 5）を
    短いバックオフ付きリトライで回避しつつ os.replace を実行する。"""
    attempts = max(1, retries)
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            winerr = getattr(exc, "winerror", None)
            is_lock = isinstance(exc, PermissionError) or winerr in (5, 32)
            if not is_lock or attempt == attempts - 1:
                raise
            delay = _SAFE_REPLACE_DELAYS[min(attempt, len(_SAFE_REPLACE_DELAYS) - 1)]
            time.sleep(delay)


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            safe_replace(temp_name, path)
            return
        except OSError as exc:
            winerr = getattr(exc, "winerror", None)
            if not (isinstance(exc, PermissionError) or winerr in (5, 32)):
                raise
            # Google Drive 等がリネーム置換を拒否する場合（FILE_SHARE_WRITE のみ許可）は
            # 直接上書きへフォールバックし、一時ファイルはベストエフォートでゴミ箱へ移す
            log.warning("atomic_write_text replace locked (%s); falling back to direct write: %s", exc, path)
            with path.open("w", encoding="utf-8", newline="") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            if Path(temp_name).exists():
                try:
                    move_to_trash(temp_name)
                except Exception:
                    log.debug("一時ファイルをゴミ箱へ移動できませんでした: %s", temp_name, exc_info=True)
    except Exception:
        if Path(temp_name).exists():
            try:
                move_to_trash(temp_name)
            except Exception:
                pass
        raise


def strip_lora_tags(text: str) -> str:
    """LoRA タグを除去し、空白の正規化を行う。

    以前の ``.replace("  ", " ")`` は3連続スペースを1回で潰せない問題があった
    ため ``re.sub(r"\\s+", " ", ...)`` に切り替えた（M13 修正）。
    """
    cleaned = re.sub(r"\s*<lora:[^>]+>\s*", " ", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def parse_prompt_tags(text: str) -> list[str]:
    """プロンプト文字列をタグ列へ分割する。LoRAタグは先頭に配置する。

    以前は ``reversed`` して ``insert(0, ...)`` する二重逆転ロジックだったが、
    素直にリスト結合に書き直した（M4 修正）。結果は同一。

    M15 修正: 以前は extract_lora_names でLoRA名だけ取り出し f"<lora:{name}:1>" と
    強度を :1 に決め打ちしていたため、:0.6 など任意の強度で保存しても
    読み込み時に常に :1 に戻るバグがあった。
    LORA_PATTERN の group(0) でタグ全体をそのまま保持するよう修正。
    """
    seen: set[str] = set()
    lora_formatted: list[str] = []
    for match in LORA_PATTERN.finditer(text):
        tag = match.group(0)  # <lora:name:weight> をそのまま使う
        if tag not in seen:
            seen.add(tag)
            lora_formatted.append(tag)
    body_tags: list[str] = []
    clean_text = strip_lora_tags(text)
    for chunk in clean_text.replace("\n", ",").split(","):
        clean = chunk.strip()
        if not clean or clean in seen:
            continue
        seen.add(clean)
        body_tags.append(clean)
    return lora_formatted + body_tags


def extract_lora_names(text: str) -> list[str]:
    """テキスト中の LoRA 名を実出現順かつ重複なしで抽出する。

    以前は ``set`` + ``sorted`` で元の出現順序を失っていた。プロンプト内の
    LoRA 順序は意味を持つ場合があるため ``dict.fromkeys`` で順序を保存する
    （M12 修正）。
    """
    names = list(dict.fromkeys(
        match.group(1).strip() for match in LORA_PATTERN.finditer(text)
    ))
    return [name for name in names if name]


# C3: LoRA名一括置換用パターン。group1=接頭辞、group2=名前、group3=`:weight>`（そのまま保持）
_LORA_REPLACE_PATTERN = re.compile(r"(<lora:)([^:>]+?)((?::[^>]+)?>)", re.IGNORECASE)
_LORA_NAME_NOISE_RE = re.compile("[\ufeff\u200b\u200c\u200d\u2060\u200e\u200f]")


def _lora_replace_key(raw: object) -> str:
    """置換照合用の名前キー（thumbnail_model.lora_name_key と同じ正規化。循環import回避のため複写）。"""
    return _LORA_NAME_NOISE_RE.sub("", str(raw or "")).strip().lower()


def validate_lora_replacement_name(name: str) -> str:
    """置換後のLoRA名を検証して返す。重み表記と区別できなくなる文字を含むものは拒否する。"""
    cleaned = str(name or "").strip()
    if not cleaned:
        raise ValueError("置換後のLoRA名が空です。")
    if any(char in cleaned for char in ":<>\n\r"):
        raise ValueError("LoRA名には ':' '<' '>' 改行を含められません。")
    return cleaned


def replace_lora_name(text: str, old_name: str, new_name: str) -> tuple[str, int]:
    """`<lora:old_name>`（重み付き含む）の名前だけを置換し、置換件数を返す。

    照合は正規化キーでの完全一致のみ（末尾名一致は `sub/old` と `other/old` を
    誤爆するため使わない）。`<lyco:...>` は対象外。
    """
    cleaned_new = validate_lora_replacement_name(new_name)
    old_key = _lora_replace_key(old_name)
    if not old_key:
        raise ValueError("置換対象のLoRA名が空です。")
    count = 0

    def _repl(match: re.Match) -> str:
        nonlocal count
        if _lora_replace_key(match.group(2)) != old_key:
            return match.group(0)
        count += 1
        return f"{match.group(1)}{cleaned_new}{match.group(3)}"

    return _LORA_REPLACE_PATTERN.sub(_repl, text), count


def ensure_thumbnail_destination(thumbnail_root: Path, rel_path: str) -> Path:
    """サムネイル生成時の保存先パスを返す。

    常に ``{stem}.preview.webp`` に書き込む。``_thumbnail_candidates`` も
    ``.preview.webp`` を最初に候補へ追加するため、生成済みファイルが
    最優先で表示される（M14 検証結果：優先度は実は整合していた）。
    """
    rel = Path(rel_path)
    return thumbnail_root / rel.parent / f"{rel.stem}.preview.webp"


# C4: サムネイル再生成前の退避（1世代のみ）。ギャラリー索引・孤児走査の外に置くため
# 専用サブフォルダ＋`.bak` 拡張子にし、`.gN` スロットには混ぜない。
THUMB_BACKUP_SUBDIR = "_thumb_backup"
PREVIEW_THUMB_SUBDIR_NAME = "_preview_thumbs"


def thumbnail_backup_destination(thumbnail_root: Path, rel_path: str) -> Path:
    """カードの1枚目サムネイルの退避先を返す。"""
    rel = Path(rel_path)
    return thumbnail_root / THUMB_BACKUP_SUBDIR / rel.parent / f"{rel.stem}.preview.webp.bak"


def backup_existing_thumbnail(destination: Path, backup_destination: Path) -> Path | None:
    """既存サムネイルを退避先へコピーしてから原子的に置換する。存在しなければ None。

    コピー中に落ちても前世代の退避が残るよう、退避先は一時ファイル経由で書く。
    失敗時は例外を送出する（呼び出し側は上書きを中止して旧画像を守る）。
    """
    if not destination.exists():
        return None
    backup_destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{backup_destination.stem}.", suffix=".bak.tmp", dir=backup_destination.parent
    )
    os.close(fd)
    try:
        shutil.copy2(destination, temp_name)
        safe_replace(temp_name, backup_destination)
    except Exception:
        move_to_trash(temp_name)
        raise
    return backup_destination


# 2枚目以降のサムネイル（カードをダブルクリックでめくる機能）のファイル名は
# ``{stem}.g2.webp`` 形式。区切りを ``.`` にしているのは、このライブラリの
# ワイルドカード名が ``_`` 区切り（例: mari_hyper_v2）で非常に多く、
# ``{stem}_2`` だと別カード（``foo_2.txt``）の1枚目と実パス衝突する為。
GALLERY_MARKER = ".g"
GALLERY_MIN_INDEX = 2


def thumbnail_folder_listing(thumbnail_root: Path, rel_path: str | Path) -> list[str]:
    """このカードのサムネイルが入っているフォルダのファイル名一覧。"""
    folder = thumbnail_root / Path(rel_path).parent
    try:
        with os.scandir(folder) as entries:
            return [de.name for de in entries if de.is_file()]
    except OSError:
        return []


_EXT_ALT = "|".join(re.escape(ext[1:]) for ext in THUMBNAIL_EXTENSIONS)
_PREVIEW_NAME_RE = re.compile(rf"^(?P<stem>.+)\.preview\.(?P<ext>{_EXT_ALT})$", re.IGNORECASE)
_PLAIN_NAME_RE = re.compile(rf"^(?P<stem>.+)\.(?P<ext>{_EXT_ALT})$", re.IGNORECASE)
_GALLERY_NAME_RE = re.compile(rf"^(?P<stem>.+){re.escape(GALLERY_MARKER)}(?P<index>\d+)\.(?P<ext>{_EXT_ALT})$", re.IGNORECASE)


def build_thumbnail_gallery_index(names: list[str]) -> dict[str, list[str]]:
    """フォルダのファイル名一覧から ``カードstem -> 画像名列`` の索引を作る。

    列の順は 1枚目（``{stem}.preview.*`` → ``{stem}.*``）→ 2枚目以降（``{stem}.g2.*`` …）。
    フォルダ単位で1回だけ作って全カードで使い回す（可視カード分の走査だと
    1フォルダ数千ファイル × 36枚で Path 生成が効いて初描画が重くなる）。

    ``foo.g2.webp`` は ``foo`` の2枚目であると同時に ``foo.g2.txt`` の1枚目でも
    あれるが、1枚目解決（DB側の `_thumbnail_candidates`）は従来通り優先するので
    両方に載せても表示は壊れない。
    """
    ranked: dict[str, list[tuple[int, int, str]]] = {}
    for order, name in enumerate(names):
        preview = _PREVIEW_NAME_RE.match(name)
        if preview:
            ranked.setdefault(preview.group("stem"), []).append((0, order, name))
            continue
        gallery = _GALLERY_NAME_RE.match(name)
        if gallery and int(gallery.group("index")) >= GALLERY_MIN_INDEX:
            ranked.setdefault(gallery.group("stem"), []).append(
                (1000 + int(gallery.group("index")), order, name))
            continue
        plain = _PLAIN_NAME_RE.match(name)
        if plain:
            ranked.setdefault(plain.group("stem"), []).append((1, order, name))
    return {
        stem: [name for _rank, _order, name in sorted(items)]
        for stem, items in ranked.items()
    }


def lookup_thumbnail_gallery(index: dict[str, list[str]], stem: str) -> list[str]:
    """大文字小文字差を吸収してギャラリー画像名列を取得する（Windows 対策）。"""
    exact = index.get(stem)
    stem_cf = stem.casefold()
    merged: list[str] = []
    seen: set[str] = set()
    if exact:
        for name in exact:
            key = name.casefold()
            if key not in seen:
                seen.add(key)
                merged.append(name)
    for key_stem, names in index.items():
        if key_stem == stem or key_stem.casefold() != stem_cf:
            continue
        for name in names:
            key = name.casefold()
            if key not in seen:
                seen.add(key)
                merged.append(name)
    return merged


def next_gallery_slot(thumbnail_root: Path, rel_path: str | Path) -> Path:
    """2枚目以降の次の空きスロット（``{stem}.g{N}.webp``）を返す。"""
    rel = Path(rel_path)
    folder = thumbnail_root / rel.parent
    index = GALLERY_MIN_INDEX
    while True:
        candidate = folder / f"{rel.stem}{GALLERY_MARKER}{index}.webp"
        if not candidate.exists():
            return candidate
        index += 1


CONFLICT_POLICIES = {
    "overwrite": "常に上書き",
    "keep_existing": "既存を残す",
    "keep_newer": "新しい日付を残す",
    "keep_larger": "大きい方を残す",
}


class OperationCancelledError(Exception):
    pass


class WildcardRepository:
    # scan_profile.log のサイズ上限（バイト）。超過時は先頭から切り詰める（L6 修正）。
    PROFILE_LOG_MAX_BYTES = 1 * 1024 * 1024  # 1 MiB

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # journal_mode=WAL は DB ファイル自体に永続化されるため、一度設定すれば
        # 次回以降は再設定不要。初期化時に 1 回だけ実行する（H2 修正）。
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        """DB 接続を開く。

        以前は毎回 ``PRAGMA journal_mode=WAL`` 等を発行していたが、
        journal_mode は永続設定なので初回のみで済む。その他の PRAGMA は
        接続スコープなので毎回設定する（H2 修正）。
        """
        connection = sqlite3.connect(self.db_path, timeout=30.0, factory=_ClosingConnection)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA busy_timeout = 30000")
            connection.execute("PRAGMA synchronous = NORMAL")
            connection.execute("PRAGMA temp_store = MEMORY")
            connection.execute("PRAGMA cache_size = -2000")
        except Exception:
            log.debug("Failed to set PRAGMA settings", exc_info=True)
        return connection

    def _append_profile(self, message: str) -> None:
        try:
            log_path = self.db_path.parent / "scan_profile.log"
            # ログが膨張しすぎないよう、上限超過時は古いエントリを切り詰める。
            try:
                if log_path.exists() and log_path.stat().st_size > self.PROFILE_LOG_MAX_BYTES:
                    keep = log_path.read_text(encoding="utf-8", errors="replace")
                    keep = keep[-self.PROFILE_LOG_MAX_BYTES // 2:]
                    log_path.write_text(keep, encoding="utf-8")
            except Exception:
                log.debug("Failed to truncate profile log", exc_info=True)
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(f"{datetime.now().isoformat()} {message}\n")
        except Exception:
            log.debug("Failed to write profile log", exc_info=True)

    def _init_db(self) -> None:
        with self._connect() as con:
            # journal_mode=WAL はDBファイル自体に永続化される。
            # 初回起動時のみ発行すればよい（H2 修正）。
            try:
                con.execute("PRAGMA journal_mode=WAL")
            except Exception:
                log.debug("Failed to set WAL journal_mode", exc_info=True)
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS entries (
                    abs_path TEXT PRIMARY KEY,
                    rel_path TEXT NOT NULL,
                    folder TEXT NOT NULL,
                    name TEXT NOT NULL,
                    stem TEXT NOT NULL,
                    content TEXT NOT NULL,
                    search_text TEXT NOT NULL DEFAULT '',
                    first_line TEXT NOT NULL,
                    line_count INTEGER NOT NULL,
                    custom_tags_json TEXT NOT NULL,
                    lora_names_json TEXT NOT NULL,
                    thumbnail_path TEXT,
                    has_thumbnail INTEGER NOT NULL,
                    file_mtime REAL NOT NULL,
                    sidecar_mtime REAL NOT NULL,
                    thumb_mtime REAL NOT NULL
                )
                """
            )
            columns = {row[1] for row in con.execute("PRAGMA table_info(entries)")}
            if "search_text" not in columns:
                con.execute("ALTER TABLE entries ADD COLUMN search_text TEXT NOT NULL DEFAULT ''")
            if "is_favorite" not in columns:
                con.execute("ALTER TABLE entries ADD COLUMN is_favorite INTEGER NOT NULL DEFAULT 0")
            con.execute("CREATE INDEX IF NOT EXISTS idx_entries_rel_path ON entries(rel_path)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_entries_folder ON entries(folder)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_entries_name ON entries(name)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_entries_search_text ON entries(search_text)")
            # rel_path の一意制約を導入（H3 修正）。
            # 旧DBには重複行が存在し得るため、移行時に新しい UNIQUE INDEX 作成に失敗する
            # 可能性がある。その場合は重複行を削除してから再作成する。
            try:
                con.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_entries_rel_path ON entries(rel_path)"
                )
            except sqlite3.IntegrityError:
                # 重複行を残している古い rel_path のうち、rowid が大きい（新しい）方を残す
                con.execute(
                    """
                    DELETE FROM entries WHERE rowid NOT IN (
                        SELECT MAX(rowid) FROM entries GROUP BY rel_path
                    )
                    """
                )
                con.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_entries_rel_path ON entries(rel_path)"
                )

    def _build_thumbnail_mtime_index(self, thumbnail_root: Path) -> dict[str, float]:
        """サムネイルフォルダ内の全ファイルと mtime を os.scandir で一括取得する。

        Google Drive 等の仮想ドライブでは 1 ファイルごとの stat() / exists() が非常に遅いため、
        再帰走査と同時に mtime まで保持して O(1) 参照できるようにする。
        """
        index: dict[str, float] = {}
        if not thumbnail_root.exists():
            return index
        stack = [str(thumbnail_root)]
        while stack:
            current_dir = stack.pop()
            try:
                with os.scandir(current_dir) as it:
                    for dir_entry in it:
                        try:
                            if dir_entry.is_dir(follow_symlinks=False):
                                stack.append(dir_entry.path)
                            else:
                                st = dir_entry.stat(follow_symlinks=False)
                                key = os.path.normcase(os.path.normpath(dir_entry.path))
                                index[key] = st.st_mtime
                        except OSError:
                            continue
            except OSError:
                log.debug("Failed to scandir thumbnail directory: %s", current_dir, exc_info=True)
        return index

    def _build_thumbnail_index(self, thumbnail_root: Path) -> set[str]:
        """後方互換ラッパー（mtime 付き索引のキー集合を返す）。"""
        return set(self._build_thumbnail_mtime_index(thumbnail_root))

    def _resolve_thumbnail_with_mtime(
        self,
        thumb_dir: str,
        stem: str,
        thumb_mtime_index: dict[str, float],
    ) -> tuple[Path | None, float]:
        """事前構築済み mtime 索引からサムネイル候補パスと mtime を O(1) で返す。"""
        for extension in THUMBNAIL_EXTENSIONS:
            for name in (f"{stem}.preview{extension}", f"{stem}{extension}"):
                candidate = os.path.join(thumb_dir, name)
                mtime = thumb_mtime_index.get(os.path.normcase(os.path.normpath(candidate)))
                if mtime is not None:
                    return Path(candidate), mtime
        return None, 0.0

    def resolve_thumbnail_path_fast(self, thumbnail_root: Path, rel_path: Path, thumb_index: set[str]) -> Path | None:
        """thumb_index（事前構築済みセット）を使って存在確認をO(1)で行う。"""
        for candidate in self._thumbnail_candidates(thumbnail_root, rel_path):
            if os.path.normcase(str(candidate)) in thumb_index:
                return candidate
        return None

    def scan_library(self, settings: AppSettings, progress=None, *, max_files_per_dir: int | None = None, skip_dirs: list[str] | None = None) -> dict[str, int]:
        library_root = Path(settings.library_root)
        thumbnail_root = Path(settings.thumbnail_root)
        library_root.mkdir(parents=True, exist_ok=True)
        thumbnail_root.mkdir(parents=True, exist_ok=True)
        profile_start = time.perf_counter()
        self._append_profile("scan_library: start")

        known_paths: set[str] = set()
        failed_dirs: list[Path] = []
        cancelled = False
        scanned = 0
        updated = 0
        index = 0

        thumb_index_start = time.perf_counter()
        thumb_mtime_index = self._build_thumbnail_mtime_index(thumbnail_root)
        self._append_profile(
            f"scan_library: thumb_index built count={len(thumb_mtime_index)} "
            f"elapsed={time.perf_counter()-thumb_index_start:.3f}s"
        )

        with self._connect() as con:
            current_rows = {
                row["abs_path"]: row
                for row in con.execute(
                    "SELECT abs_path, file_mtime, sidecar_mtime, thumb_mtime FROM entries"
                )
            }

            def _mark_subtree_known(dir_abs: str) -> None:
                norm_dir = os.path.normcase(dir_abs.rstrip("\\/"))
                norm_prefix = norm_dir + os.sep
                for old_path in current_rows:
                    old_norm = os.path.normcase(old_path)
                    if old_norm == norm_dir or old_norm.startswith(norm_prefix):
                        known_paths.add(old_path)

            skip_resolved_norm: list[str] = [
                os.path.normcase(_safe_resolve(Path(s)).rstrip("\\/"))
                for s in (skip_dirs or [])
            ]

            library_root_res = _safe_resolve(library_root)
            thumb_root_str = str(thumbnail_root)
            walk_start = time.perf_counter()
            visited_dirs: set[str] = set()
            stack: list[tuple[str, str]] = [(library_root_res, "")]

            while stack and not cancelled:
                cur_dir, rel_folder = stack.pop()
                cur_norm = os.path.normcase(cur_dir.rstrip("\\/"))
                if cur_norm in visited_dirs:
                    continue
                visited_dirs.add(cur_norm)

                if skip_resolved_norm and any(
                    cur_norm == s_norm or cur_norm.startswith(s_norm + os.sep)
                    for s_norm in skip_resolved_norm
                ):
                    self._append_profile(f"scan_library: skipping_dir_by_list={cur_dir}")
                    _mark_subtree_known(cur_dir)
                    continue

                subdirs: list[tuple[str, str]] = []
                txt_entries: list[tuple[str, float, bool]] = []
                sidecar_mtimes: dict[str, float] = {}
                try:
                    with os.scandir(cur_dir) as it:
                        for dir_entry in it:
                            try:
                                if dir_entry.is_dir(follow_symlinks=True):
                                    sub_abs = (
                                        _safe_resolve(Path(dir_entry.path))
                                        if dir_entry.is_symlink()
                                        else os.path.join(cur_dir, dir_entry.name)
                                    )
                                    sub_rel = os.path.join(rel_folder, dir_entry.name) if rel_folder else dir_entry.name
                                    subdirs.append((sub_abs, sub_rel))
                                    continue
                                lower_name = dir_entry.name.lower()
                                if lower_name.endswith(".txt"):
                                    is_sym = dir_entry.is_symlink()
                                    st_mtime = dir_entry.stat(follow_symlinks=True).st_mtime
                                    txt_entries.append((dir_entry.name, st_mtime, is_sym))
                                elif lower_name.endswith(".wcm.json"):
                                    sidecar_mtimes[lower_name] = dir_entry.stat(follow_symlinks=True).st_mtime
                            except OSError:
                                log.debug("Failed to inspect directory entry: %s", dir_entry.path, exc_info=True)
                                continue
                except OSError as error:
                    failed_dirs.append(Path(error.filename) if error.filename else Path(cur_dir))
                    log.warning("Library scan skipped inaccessible path: %s", error.filename or cur_dir)
                    continue

                if max_files_per_dir is not None and len(txt_entries) > max_files_per_dir:
                    self._append_profile(f"scan_library: skipping_dir_by_size={cur_dir} files={len(txt_entries)}")
                    _mark_subtree_known(cur_dir)
                    continue

                # 既存の os.walk に近い順序で探索する
                for sub_abs, sub_rel in reversed(subdirs):
                    stack.append((sub_abs, sub_rel))

                thumb_dir = os.path.join(thumb_root_str, rel_folder) if rel_folder else thumb_root_str
                for fname, file_mtime, is_sym in txt_entries:
                    if cancelled:
                        break
                    index += 1
                    abs_path = (
                        _safe_resolve(Path(cur_dir) / fname)
                        if is_sym
                        else os.path.join(cur_dir, fname)
                    )
                    known_paths.add(abs_path)
                    row = current_rows.get(abs_path)
                    sidecar_mtime = sidecar_mtimes.get(f"{fname.lower()}.wcm.json", 0.0)
                    stem = fname[:-4]
                    thumb_path, thumb_mtime = self._resolve_thumbnail_with_mtime(
                        thumb_dir, stem, thumb_mtime_index
                    )

                    unchanged = (
                        row
                        and row["file_mtime"] == file_mtime
                        and row["sidecar_mtime"] == sidecar_mtime
                        and row["thumb_mtime"] == thumb_mtime
                    )
                    if unchanged:
                        scanned += 1
                        if progress:
                            if progress(index, 0, fname) is False:
                                cancelled = True
                                break
                        continue

                    txt_path = Path(abs_path)
                    file_start = time.perf_counter()
                    try:
                        entry = self._build_entry(settings, txt_path, thumb_path)
                    except OSError as exc:
                        log.warning("Library scan skipped unreadable file %s: %s", txt_path, exc)
                        continue
                    self._upsert(con, entry, file_mtime, sidecar_mtime, thumb_mtime)
                    file_elapsed = time.perf_counter() - file_start
                    scanned += 1
                    updated += 1
                    if file_elapsed > 0.05:
                        self._append_profile(f"slow_file: {txt_path} build_upsert_time={file_elapsed:.3f}s")
                    if progress:
                        if progress(index, 0, fname) is False:
                            cancelled = True
                            break

            walk_elapsed = time.perf_counter() - walk_start
            self._append_profile(f"scan_library: walk_elapsed={walk_elapsed:.3f}s files_indexed={index}")

            if cancelled:
                raise OperationCancelledError()

            for failed_dir in failed_dirs:
                _mark_subtree_known(_safe_resolve(failed_dir))

            stale_paths = set(current_rows) - known_paths
            if stale_paths:
                con.executemany("DELETE FROM entries WHERE abs_path = ?", [(path,) for path in stale_paths])

        total_elapsed = time.perf_counter() - profile_start
        self._append_profile(f"scan_library: finished scanned={scanned} updated={updated} deleted={len(set(current_rows) - known_paths)} total_elapsed={total_elapsed:.3f}s")
        return {"scanned": scanned, "updated": updated, "deleted": len(set(current_rows) - known_paths)}

    def load_entries(self, settings: AppSettings | None = None) -> list[WildcardEntry]:
        start = time.perf_counter()
        with self._connect() as con:
            rows = con.execute(
                "SELECT * FROM entries WHERE rowid IN (SELECT MAX(rowid) FROM entries GROUP BY rel_path) ORDER BY rel_path COLLATE NOCASE"
            ).fetchall()
        resolved_lib_root = _safe_resolve(Path(settings.library_root)) if settings is not None else None
        thumb_root_str = str(Path(settings.thumbnail_root)) if settings is not None else None
        entries = [
            self._row_to_entry(row, settings, resolved_lib_root=resolved_lib_root, thumb_root_str=thumb_root_str)
            for row in rows
        ]
        elapsed = time.perf_counter() - start
        try:
            self._append_profile(f"load_entries: count={len(entries)} elapsed={elapsed:.3f}s")
        except Exception:
            log.debug("Failed to append profile", exc_info=True)
        return entries

    def load_entries_summary(self, settings: AppSettings | None = None) -> list[WildcardEntry]:
        start = time.perf_counter()
        with self._connect() as con:
            rows = con.execute(
                """
                SELECT abs_path, rel_path, folder, name, stem, first_line, line_count,
                       custom_tags_json, lora_names_json, thumbnail_path, has_thumbnail, is_favorite, search_text
                FROM entries
                WHERE rowid IN (
                    SELECT MAX(rowid) FROM entries GROUP BY rel_path
                )
                ORDER BY rel_path COLLATE NOCASE
                """
            ).fetchall()
        resolved_lib_root = _safe_resolve(Path(settings.library_root)) if settings is not None else None
        thumb_root_str = str(Path(settings.thumbnail_root)) if settings is not None else None
        entries = [
            self._row_to_entry_summary(row, settings, resolved_lib_root=resolved_lib_root, thumb_root_str=thumb_root_str)
            for row in rows
        ]
        elapsed = time.perf_counter() - start
        try:
            self._append_profile(f"load_entries_summary: count={len(entries)} elapsed={elapsed:.3f}s")
        except Exception:
            log.debug("Failed to append profile", exc_info=True)
        return entries

    def load_entry_content(self, path: Path) -> str:
        return self._read_text_file(path)

    def save_entry(self, settings: AppSettings, entry: WildcardEntry, content: str, custom_tags: list[str]) -> WildcardEntry:
        txt_path = Path(entry.abs_path)
        txt_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(txt_path, content)

        sidecar_path = sidecar_metadata_path(txt_path)
        sidecar_data = {}
        if sidecar_path.exists():
            try:
                sidecar_data = json.loads(sidecar_path.read_text(encoding="utf-8"))
                if not isinstance(sidecar_data, dict):
                    raise ValueError("サイドカーの形式が不正です")
            except Exception:
                backup = sidecar_path.with_name(sidecar_path.name + ".bak")
                suffix = 1
                while backup.exists():
                    backup = sidecar_path.with_name(f"{sidecar_path.name}.bak.{suffix}")
                    suffix += 1
                os.replace(sidecar_path, backup)
                sidecar_data = {}
        sidecar_data["custom_tags"] = sorted({tag.strip() for tag in custom_tags if tag.strip()})
        sidecar_data["is_favorite"] = entry.is_favorite
        atomic_write_text(sidecar_path, json.dumps(sidecar_data, ensure_ascii=False, indent=2))
        return self.refresh_entry(settings, txt_path)

    def refresh_entry(self, settings: AppSettings, txt_path: Path) -> WildcardEntry:
        file_mtime = txt_path.stat().st_mtime
        sidecar_path = sidecar_metadata_path(txt_path)
        sidecar_mtime = sidecar_path.stat().st_mtime if sidecar_path.exists() else 0.0
        thumb_path = self.resolve_thumbnail_path(settings, txt_path)
        thumb_mtime = thumb_path.stat().st_mtime if thumb_path else 0.0
        entry = self._build_entry(settings, txt_path, thumb_path)
        with self._connect() as con:
            self._upsert(con, entry, file_mtime, sidecar_mtime, thumb_mtime)
        return entry

    def delete_entry(self, abs_path: str) -> None:
        with self._connect() as con:
            con.execute("DELETE FROM entries WHERE abs_path = ?", (abs_path,))

    def _resolve_move_dirs(self, settings: AppSettings, dest_folder: str) -> tuple[str, Path, Path]:
        library_root = _safe_resolve_path(Path(settings.library_root))
        thumbnail_root = _safe_resolve_path(Path(settings.thumbnail_root))
        clean_folder = dest_folder.strip().replace("\\", "/").strip("/")
        if clean_folder:
            parts = [p for p in clean_folder.split("/") if p not in ("", ".")]
            dest_dir = _safe_resolve_path(library_root / Path(*parts)) if parts else library_root
            thumb_dest_dir = _safe_resolve_path(thumbnail_root / Path(*parts)) if parts else thumbnail_root
        else:
            dest_dir = library_root
            thumb_dest_dir = thumbnail_root
        if dest_dir != library_root and library_root not in dest_dir.parents:
            raise ValueError("移動先がライブラリ外です。")
        if thumb_dest_dir != thumbnail_root and thumbnail_root not in thumb_dest_dir.parents:
            raise ValueError("サムネイル移動先がルート外です。")
        return clean_folder, dest_dir, thumb_dest_dir

    def _entry_move_conflicts(
        self,
        settings: AppSettings,
        entry: WildcardEntry,
        dest_dir: Path,
        thumb_dest_dir: Path,
        target_stem: str,
    ) -> tuple[Path, Path, list[tuple[Path, Path]], list[Path]]:
        thumbnail_root = _safe_resolve_path(Path(settings.thumbnail_root))
        src_txt = Path(entry.abs_path)
        src_sidecar = sidecar_metadata_path(src_txt)
        src_thumb = Path(entry.thumbnail_path) if entry.thumbnail_path else None

        dest_txt = dest_dir / f"{target_stem}{src_txt.suffix}"
        dest_sidecar = sidecar_metadata_path(dest_txt)

        image_moves: list[tuple[Path, Path]] = []
        if src_thumb and Path(src_thumb).exists():
            gallery_names = lookup_thumbnail_gallery(
                build_thumbnail_gallery_index(
                    thumbnail_folder_listing(thumbnail_root, entry.rel_path)
                ),
                src_txt.stem,
            )
            for name in (gallery_names or [Path(src_thumb).name]):
                suffix = name[len(src_txt.stem):] if name.lower().startswith(src_txt.stem.lower()) else Path(name).suffix
                image_moves.append((Path(src_thumb).parent / name, thumb_dest_dir / f"{target_stem}{suffix}"))

        conflicts: list[Path] = []
        if dest_txt.exists() and _safe_resolve_path(dest_txt) != _safe_resolve_path(src_txt):
            conflicts.append(dest_txt)
        if dest_sidecar.exists() and _safe_resolve_path(dest_sidecar) != _safe_resolve_path(src_sidecar):
            conflicts.append(dest_sidecar)
        for source, dest in image_moves:
            if source.exists() and dest.exists() and _safe_resolve_path(source) != _safe_resolve_path(dest):
                conflicts.append(dest)
        src_backup = thumbnail_backup_destination(thumbnail_root, entry.rel_path)
        if src_backup.exists():
            try:
                rel_folder = thumb_dest_dir.relative_to(thumbnail_root).as_posix()
                rel_folder = "" if rel_folder == "." else rel_folder
            except ValueError:
                rel_folder = ""
            dest_rel_cand = f"{rel_folder}/{dest_txt.name}" if rel_folder else dest_txt.name
            dest_backup = thumbnail_backup_destination(thumbnail_root, dest_rel_cand)
            if dest_backup.exists() and _safe_resolve_path(dest_backup) != _safe_resolve_path(src_backup):
                conflicts.append(dest_backup)
        return dest_txt, dest_sidecar, image_moves, conflicts

    def find_move_conflicts(
        self,
        settings: AppSettings,
        entries: list[WildcardEntry],
        dest_folder: str,
    ) -> list[WildcardEntry]:
        """C2: 移動先に同名ファイルが存在するエントリを事前に列挙する。"""
        _clean_folder, dest_dir, thumb_dest_dir = self._resolve_move_dirs(settings, dest_folder)
        conflicting: list[WildcardEntry] = []
        for entry in entries:
            _dest_txt, _dest_sidecar, _moves, conflicts = self._entry_move_conflicts(
                settings, entry, dest_dir, thumb_dest_dir, Path(entry.abs_path).stem
            )
            if conflicts:
                conflicting.append(entry)
        return conflicting

    def move_entry(
        self,
        settings: AppSettings,
        entry: WildcardEntry,
        dest_folder: str,
        *,
        conflict_policy: str = "error",
    ) -> WildcardEntry | None:
        """エントリを別フォルダへ移動する。

        H6 修正: ライブラリルート外への脱出を検証する。
        C2 拡張: conflict_policy で同名衝突時の挙動を選べる
        （"error" / "skip" / "rename" / "overwrite"）。
        "overwrite" でも既存ファイルは完全消去せずゴミ箱へ移動する。
        """
        if conflict_policy not in ("error", "skip", "rename", "overwrite"):
            raise ValueError(f"不正な conflict_policy です: {conflict_policy}")

        thumbnail_root = _safe_resolve_path(Path(settings.thumbnail_root))
        clean_folder, dest_dir, thumb_dest_dir = self._resolve_move_dirs(settings, dest_folder)

        src_txt = Path(entry.abs_path)
        src_sidecar = sidecar_metadata_path(src_txt)
        target_stem = src_txt.stem
        dest_txt, dest_sidecar, image_moves, conflicts = self._entry_move_conflicts(
            settings, entry, dest_dir, thumb_dest_dir, target_stem
        )

        # 同一フォルダ・同一パスへの移動は no-op として安全に返す
        if conflict_policy != "rename" and _safe_resolve_path(dest_txt) == _safe_resolve_path(src_txt):
            return entry

        if conflicts:
            if conflict_policy == "error":
                first = conflicts[0]
                if first == dest_txt:
                    raise FileExistsError(f"移動先に同名カードがあります: {dest_txt}")
                if first == dest_sidecar:
                    raise FileExistsError(f"移動先に同名カードのメタデータがあります: {dest_sidecar}")
                raise FileExistsError(f"移動先に同名サムネイルがあります: {first}")
            if conflict_policy == "skip":
                return None
            if conflict_policy == "rename":
                suffix_index = 2
                while True:
                    candidate_stem = f"{src_txt.stem}_{suffix_index}"
                    dest_txt, dest_sidecar, image_moves, cand_conflicts = self._entry_move_conflicts(
                        settings, entry, dest_dir, thumb_dest_dir, candidate_stem
                    )
                    cand_rel = f"{clean_folder}/{dest_txt.name}" if clean_folder else dest_txt.name
                    cand_backup = thumbnail_backup_destination(thumbnail_root, cand_rel)
                    if not cand_conflicts and not cand_backup.exists():
                        target_stem = candidate_stem
                        break
                    suffix_index += 1
            elif conflict_policy == "overwrite":
                dest_rel = f"{clean_folder}/{dest_txt.name}" if clean_folder else dest_txt.name
                existing_gallery = lookup_thumbnail_gallery(
                    build_thumbnail_gallery_index(
                        thumbnail_folder_listing(thumbnail_root, dest_rel)
                    ),
                    target_stem,
                )
                trash_targets: list[Path] = [
                    dest_txt,
                    dest_sidecar,
                    *(thumb_dest_dir / name for name in existing_gallery),
                    thumbnail_backup_destination(thumbnail_root, dest_rel),
                ]
                seen_keys: set[str] = set()
                for target in trash_targets:
                    key = os.path.normcase(str(target))
                    if key in seen_keys or not target.exists():
                        continue
                    seen_keys.add(key)
                    if not move_to_trash(target):
                        raise OSError(f"既存ファイルをゴミ箱へ移動できませんでした: {target}")
                self.delete_entry(_safe_resolve(dest_txt))

        dest_dir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src_txt), str(dest_txt))

        if src_sidecar.exists():
            shutil.move(str(src_sidecar), str(dest_sidecar))

        if image_moves:
            thumb_dest_dir.mkdir(parents=True, exist_ok=True)
            for source_image, destination_image in image_moves:
                if source_image.exists():
                    if (
                        destination_image.exists()
                        and _safe_resolve_path(source_image) != _safe_resolve_path(destination_image)
                    ):
                        if not move_to_trash(destination_image):
                            raise OSError(f"既存サムネイルをゴミ箱へ移動できませんでした: {destination_image}")
                    shutil.move(str(source_image), str(destination_image))

        # C4: サムネイル退避も移動先へ追随させる（取り残すと同名カード再作成時に誤って復元される）
        src_backup = thumbnail_backup_destination(thumbnail_root, entry.rel_path)
        if src_backup.exists():
            new_rel = f"{clean_folder}/{dest_txt.name}" if clean_folder else dest_txt.name
            dest_backup = thumbnail_backup_destination(thumbnail_root, new_rel)
            if dest_backup.exists() and _safe_resolve_path(dest_backup) != _safe_resolve_path(src_backup):
                if not move_to_trash(dest_backup):
                    raise OSError(f"既存の退避サムネイルをゴミ箱へ移動できませんでした: {dest_backup}")
            dest_backup.parent.mkdir(parents=True, exist_ok=True)
            safe_replace(src_backup, dest_backup)

        self.delete_entry(entry.abs_path)
        return self.refresh_entry(settings, dest_txt)

    def delete_folder(self, settings: AppSettings, folder_rel_path: str) -> dict[str, int]:
        folder_rel_path = folder_rel_path.strip().replace("\\", "/").strip("/")
        if not folder_rel_path:
            raise ValueError("ルートフォルダ全体は削除できません。")

        # 【WinError 6 対策】_safe_resolve_path でラップ
        library_root = _safe_resolve_path(Path(settings.library_root))
        thumbnail_root = _safe_resolve_path(Path(settings.thumbnail_root))
        target_folder = _safe_resolve_path(library_root / Path(folder_rel_path))
        target_thumbnails = _safe_resolve_path(thumbnail_root / Path(folder_rel_path))
        target_backups = _safe_resolve_path(thumbnail_root / THUMB_BACKUP_SUBDIR / Path(folder_rel_path))

        if library_root not in target_folder.parents:
            raise ValueError("削除対象がライブラリ外です。")
        if not target_folder.exists():
            raise FileNotFoundError(f"フォルダが見つかりません: {target_folder}")

        wildcard_count = sum(1 for _ in target_folder.rglob("*.txt"))
        thumbnail_count = sum(1 for _ in target_thumbnails.rglob("*")) if target_thumbnails.exists() else 0

        if not move_to_trash(target_folder):
            raise OSError(f"フォルダをゴミ箱へ移動できませんでした: {target_folder}")
        if target_thumbnails.exists() and not move_to_trash(target_thumbnails):
            raise OSError(f"サムネイルフォルダをゴミ箱へ移動できませんでした: {target_thumbnails}")
        if (
            target_backups.exists()
            and thumbnail_root in target_backups.parents
            and not move_to_trash(target_backups)
        ):
            raise OSError(f"サムネイル退避フォルダをゴミ箱へ移動できませんでした: {target_backups}")

        # DB からも配下エントリを即時削除し、再スキャン省略・キャンセル時の幽霊行残留を防ぐ
        with self._connect() as con:
            con.execute(
                "DELETE FROM entries WHERE folder = ? OR folder LIKE ?",
                (folder_rel_path, folder_rel_path + "/%"),
            )

        return {"wildcards": wildcard_count, "thumbnails": thumbnail_count}

    @staticmethod
    def _validate_folder_name(name: str) -> str:
        cleaned = name.strip().replace("\\", "/").strip("/")
        if not cleaned or "/" in cleaned or cleaned in (".", ".."):
            raise ValueError("フォルダ名が不正です。")
        if any(c in cleaned for c in '<>:"|?*'):
            raise ValueError("フォルダ名に使用できない文字が含まれています。")
        return cleaned

    def _resolve_library_subpath(self, settings: AppSettings, key: str) -> Path:
        root = _safe_resolve_path(Path(settings.library_root))
        key = key.strip().replace("\\", "/").strip("/")
        if not key:
            return root
        parts = [p for p in key.split("/") if p not in ("", ".")]
        target = _safe_resolve_path(root / Path(*parts)) if parts else root
        if target != root and root not in target.parents:
            raise ValueError("ライブラリ外のパスです。")
        return target

    def create_folder(self, settings: AppSettings, parent_key: str, name: str) -> str:
        clean_name = self._validate_folder_name(name)
        parent = self._resolve_library_subpath(settings, parent_key)
        new_dir = _safe_resolve_path(parent / clean_name)
        if new_dir.exists():
            raise FileExistsError(f"同名のフォルダが既に存在します: {clean_name}")
        new_dir.mkdir(parents=True)
        parent_key = parent_key.strip().replace("\\", "/").strip("/")
        return f"{parent_key}/{clean_name}" if parent_key else clean_name

    @staticmethod
    def _is_dir_empty(path: Path) -> bool:
        try:
            with os.scandir(path) as it:
                return next(it, None) is None
        except OSError:
            return False

    @classmethod
    def _rename_dir_path(cls, src: Path, dst: Path, *, allow_case_only: bool = False) -> None:
        """ディレクトリを安全に改名・移動する（Windows の大文字小文字のみ変更や空残骸に対応）。"""
        case_only = allow_case_only and os.path.normcase(str(src)) == os.path.normcase(str(dst))
        if case_only:
            tmp = src.with_name(f".__rename_tmp_{uuid.uuid4().hex}")
            src.rename(tmp)
            try:
                tmp.rename(dst)
            except Exception:
                try:
                    tmp.rename(src)
                except Exception:
                    pass
                raise
            return
        if dst.exists():
            if dst.is_dir() and cls._is_dir_empty(dst):
                if not move_to_trash(dst):
                    raise OSError(f"移動先の空フォルダをゴミ箱へ移動できませんでした: {dst}")
            else:
                raise FileExistsError(f"移動先に同名のフォルダが既に存在します: {dst}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.rename(dst)

    def _move_auxiliary_folder_tree(
        self,
        root: Path,
        old_rel_parts: list[str],
        new_rel_parts: list[str],
        *,
        allow_case_only: bool = False,
        label: str = "補助フォルダ",
        dry_check_only: bool = False,
    ) -> None:
        old_dir = _safe_resolve_path(root / Path(*old_rel_parts))
        new_dir = _safe_resolve_path(root / Path(*new_rel_parts))
        if not old_dir.exists() or root not in old_dir.parents:
            return
        case_only = allow_case_only and os.path.normcase(str(old_dir)) == os.path.normcase(str(new_dir))
        if new_dir.exists() and not case_only:
            if not (new_dir.is_dir() and self._is_dir_empty(new_dir)):
                raise FileExistsError(f"移動先に同名の{label}が存在します: {new_dir}")
        if dry_check_only:
            return
        self._rename_dir_path(old_dir, new_dir, allow_case_only=allow_case_only)

    def rename_folder(self, settings: AppSettings, folder_key: str, new_name: str) -> str:
        folder_key = folder_key.strip().replace("\\", "/").strip("/")
        if not folder_key:
            raise ValueError("ルートフォルダは名前を変更できません。")
        clean_name = self._validate_folder_name(new_name)
        parent_key = "/".join(folder_key.split("/")[:-1])
        new_key = f"{parent_key}/{clean_name}" if parent_key else clean_name
        if new_key == folder_key:
            return new_key
        old_dir = self._resolve_library_subpath(settings, folder_key)
        new_dir = self._resolve_library_subpath(settings, new_key)
        if not old_dir.exists():
            raise FileNotFoundError(f"フォルダが見つかりません: {folder_key}")
        case_only = os.path.normcase(str(old_dir)) == os.path.normcase(str(new_dir))
        if new_dir.exists() and not case_only:
            raise FileExistsError(f"同名のフォルダが既に存在します: {clean_name}")
        thumb_root = _safe_resolve_path(Path(settings.thumbnail_root))
        old_parts = folder_key.split("/")
        new_parts = new_key.split("/")
        # 事前にサムネイル・退避側の衝突を検証してから本体を移動する
        self._move_auxiliary_folder_tree(
            thumb_root, old_parts, new_parts,
            allow_case_only=True, label="サムネイルフォルダ", dry_check_only=True,
        )
        self._move_auxiliary_folder_tree(
            thumb_root, [THUMB_BACKUP_SUBDIR, *old_parts], [THUMB_BACKUP_SUBDIR, *new_parts],
            allow_case_only=True, label="サムネイル退避フォルダ", dry_check_only=True,
        )
        self._rename_dir_path(old_dir, new_dir, allow_case_only=True)
        self._move_auxiliary_folder_tree(
            thumb_root, old_parts, new_parts,
            allow_case_only=True, label="サムネイルフォルダ",
        )
        self._move_auxiliary_folder_tree(
            thumb_root, [THUMB_BACKUP_SUBDIR, *old_parts], [THUMB_BACKUP_SUBDIR, *new_parts],
            allow_case_only=True, label="サムネイル退避フォルダ",
        )
        with self._connect() as con:
            self._rewrite_folder_entries(con, settings, folder_key, new_key)
        return new_key

    def move_folder(self, settings: AppSettings, src_key: str, dest_parent_key: str) -> str:
        src_key = src_key.strip().replace("\\", "/").strip("/")
        dest_parent_key = dest_parent_key.strip().replace("\\", "/").strip("/")
        if not src_key:
            raise ValueError("ルートフォルダは移動できません。")
        name = src_key.split("/")[-1]
        new_key = f"{dest_parent_key}/{name}" if dest_parent_key else name
        if new_key == src_key:
            return new_key
        if dest_parent_key == src_key or dest_parent_key.startswith(src_key + "/"):
            raise ValueError("自分自身または子フォルダへは移動できません。")
        src_dir = self._resolve_library_subpath(settings, src_key)
        dest_parent_dir = self._resolve_library_subpath(settings, dest_parent_key)
        if not src_dir.exists():
            raise FileNotFoundError(f"フォルダが見つかりません: {src_key}")
        new_dir = _safe_resolve_path(dest_parent_dir / name)
        if new_dir.exists():
            raise FileExistsError(f"移動先に同名のフォルダが存在します: {name}")
        thumb_root = _safe_resolve_path(Path(settings.thumbnail_root))
        old_parts = src_key.split("/")
        new_parts = new_key.split("/")
        self._move_auxiliary_folder_tree(
            thumb_root, old_parts, new_parts,
            allow_case_only=False, label="サムネイルフォルダ", dry_check_only=True,
        )
        self._move_auxiliary_folder_tree(
            thumb_root, [THUMB_BACKUP_SUBDIR, *old_parts], [THUMB_BACKUP_SUBDIR, *new_parts],
            allow_case_only=False, label="サムネイル退避フォルダ", dry_check_only=True,
        )
        dest_parent_dir.mkdir(parents=True, exist_ok=True)
        src_dir.rename(new_dir)
        self._move_auxiliary_folder_tree(
            thumb_root, old_parts, new_parts,
            allow_case_only=False, label="サムネイルフォルダ",
        )
        self._move_auxiliary_folder_tree(
            thumb_root, [THUMB_BACKUP_SUBDIR, *old_parts], [THUMB_BACKUP_SUBDIR, *new_parts],
            allow_case_only=False, label="サムネイル退避フォルダ",
        )
        with self._connect() as con:
            self._rewrite_folder_entries(con, settings, src_key, new_key)
        return new_key

    def _rewrite_folder_entries(self, con: sqlite3.Connection, settings: AppSettings, old_key: str, new_key: str) -> None:
        """フォルダの rename/move 後に DB 内のパス列を書き換える（入れ子サブフォルダ階層を維持）。"""
        library_root = _safe_resolve_path(Path(settings.library_root))
        thumbnail_root = _safe_resolve_path(Path(settings.thumbnail_root))

        def _abs(root: Path, key: str) -> str:
            if not key:
                return str(root)
            return str(_safe_resolve_path(root / Path(*key.split("/"))))

        new_abs = _abs(library_root, new_key)
        old_rel_prefix = old_key + "/" if old_key else ""

        rows = con.execute("SELECT abs_path, rel_path, thumbnail_path, search_text FROM entries").fetchall()
        for row in rows:
            rel_path = row["rel_path"]
            if rel_path != old_key and not (old_rel_prefix and rel_path.startswith(old_rel_prefix)):
                continue
            rest = rel_path[len(old_rel_prefix):] if old_rel_prefix else rel_path
            new_rel = f"{new_key}/{rest}" if new_key else rest
            new_abs_path = str(_safe_resolve_path(Path(new_abs) / Path(*rest.split("/"))))
            rel_parent = Path(new_rel).parent
            posix_parent = rel_parent.as_posix()
            new_folder = "" if posix_parent == "." else posix_parent
            thumb = row["thumbnail_path"]
            new_thumb = None
            if thumb:
                thumb_dir = thumbnail_root if posix_parent == "." else (thumbnail_root / rel_parent)
                new_thumb = str(_safe_resolve_path(thumb_dir / Path(thumb).name))
            new_search = str(row["search_text"] or "").replace(rel_path.lower(), new_rel.lower(), 1)
            con.execute(
                "UPDATE entries SET abs_path=?, rel_path=?, folder=?, thumbnail_path=?, search_text=? WHERE abs_path=?",
                (new_abs_path, new_rel, new_folder, new_thumb, new_search, row["abs_path"]),
            )

    def import_from_sources(self, settings: AppSettings, mode: str = "copy", conflict_policy: str = "overwrite", progress=None) -> dict[str, int]:
        source_root = Path(settings.source_wildcard_root)
        library_root = Path(settings.library_root)
        thumbnail_root = Path(settings.thumbnail_root)
        library_root.mkdir(parents=True, exist_ok=True)
        thumbnail_root.mkdir(parents=True, exist_ok=True)

        if not source_root.exists():
            raise FileNotFoundError(f"source wildcard root が見つかりません: {source_root}")

        txt_files = sorted(source_root.rglob("*.txt"))
        imported = 0
        thumbs = 0
        skipped = 0
        inspection = self.inspect_source_thumbnail_roots(settings)
        thumbnail_roots = inspection["existing_roots"]
        for index, txt_path in enumerate(txt_files, start=1):
            rel_path = txt_path.relative_to(source_root)
            item_stats = self.import_single_from_sources(
                settings,
                rel_path,
                mode=mode,
                conflict_policy=conflict_policy,
                thumbnail_roots=thumbnail_roots,
            )
            imported += item_stats["imported"]
            thumbs += item_stats["thumbnails"]
            skipped += item_stats["skipped"]

            if progress:
                if progress(index, len(txt_files), rel_path.as_posix()) is False:
                    raise OperationCancelledError()

        return {
            "imported": imported,
            "thumbnails": thumbs,
            "skipped": skipped,
            "thumbnail_source_roots": len(thumbnail_roots),
            "thumbnail_source_display": " / ".join(str(path) for path in thumbnail_roots[:3]),
        }

    def import_single_from_sources(
        self,
        settings: AppSettings,
        rel_path: Path,
        mode: str = "copy",
        conflict_policy: str = "overwrite",
        thumbnail_roots: list[Path] | None = None,
    ) -> dict[str, int]:
        source_root = Path(settings.source_wildcard_root)
        library_root = Path(settings.library_root)
        thumbnail_root = Path(settings.thumbnail_root)
        txt_path = source_root / rel_path
        if not txt_path.exists():
            raise FileNotFoundError(f"元 wildcard が見つかりません: {txt_path}")

        if thumbnail_roots is None:
            thumbnail_roots = self.inspect_source_thumbnail_roots(settings)["existing_roots"]

        destination = library_root / rel_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        imported = 1 if self._transfer_file(txt_path, destination, mode, conflict_policy) else 0
        skipped = 0 if imported else 1
        thumbs = 0

        thumb_src = self.resolve_thumbnail_from_roots(thumbnail_roots, rel_path)
        if thumb_src:
            thumb_dst = ensure_thumbnail_destination(thumbnail_root, rel_path.as_posix())
            thumb_dst.parent.mkdir(parents=True, exist_ok=True)
            thumbs = 1 if self._transfer_thumbnail_file(thumb_src, thumb_dst, mode, conflict_policy) else 0

        return {"imported": imported, "thumbnails": thumbs, "skipped": skipped}

    def _transfer_thumbnail_file(self, source: Path, destination: Path, mode: str, conflict_policy: str = "overwrite") -> bool:
        """サムネイルを取り込む。保存先が .webp で取込元が別形式（PNG/JPG等）なら WEBP 変換して書き込む。"""
        if source.suffix.lower() == destination.suffix.lower() or destination.suffix.lower() != ".webp":
            return self._transfer_file(source, destination, mode, conflict_policy)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if _safe_resolve(source) == _safe_resolve(destination):
            return False
        if destination.exists() and not self._should_replace(source, destination, conflict_policy):
            return False
        fd, temp_name = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent)
        os.close(fd)
        temp_path = Path(temp_name)
        try:
            with Image.open(source) as img:
                img.convert("RGB").save(temp_path, format="WEBP", quality=82, method=4)
            if destination.exists():
                if not move_to_trash(destination):
                    raise OSError(f"既存サムネイルをゴミ箱へ移動できませんでした: {destination}")
            safe_replace(temp_path, destination)
        except Exception:
            if temp_path.exists():
                move_to_trash(temp_path)
            raise
        if mode == "move":
            if not move_to_trash(source):
                raise OSError(f"取り込み元サムネイルをゴミ箱へ移動できませんでした: {source}")
        return True

    def _transfer_file(self, source: Path, destination: Path, mode: str, conflict_policy: str = "overwrite") -> bool:
        """ファイルを copy/move する。既存ファイルを置換する場合はゴミ箱へ退避してから配置する。"""
        destination.parent.mkdir(parents=True, exist_ok=True)
        # 【WinError 6 対策】_safe_resolve でラップ
        if _safe_resolve(source) == _safe_resolve(destination):
            return False
        if destination.exists() and not self._should_replace(source, destination, conflict_policy):
            return False
        if destination.exists():
            if not move_to_trash(destination):
                raise OSError(f"既存ファイルをゴミ箱へ移動できませんでした: {destination}")
        if mode == "move":
            shutil.move(str(source), str(destination))
        else:
            shutil.copy2(str(source), str(destination))
        return True

    def _should_replace(self, source: Path, destination: Path, conflict_policy: str) -> bool:
        if conflict_policy == "overwrite":
            return True
        if conflict_policy == "keep_existing":
            return False
        if conflict_policy == "keep_newer":
            return source.stat().st_mtime >= destination.stat().st_mtime
        if conflict_policy == "keep_larger":
            # M5 修正: 同サイズのときは既存を残す（>= から > へ変更）。
            # 同サイズでの置換は mtime 更新→意図しない再スキャンを誘発するため。
            return source.stat().st_size > destination.stat().st_size
        return True

    def resolve_thumbnail_path(self, settings: AppSettings, txt_path: Path) -> Path | None:
        library_root = _safe_resolve_path(Path(settings.library_root))
        rel_path = _safe_resolve_path(txt_path).relative_to(library_root)
        thumb_root = _safe_resolve_path(Path(settings.thumbnail_root))
        for candidate in self._thumbnail_candidates(thumb_root, rel_path):
            if candidate.exists():
                return candidate
        return None

    def resolve_thumbnail_from_roots(self, thumbnail_roots: list[Path], rel_path: Path) -> Path | None:
        for thumbnail_root in thumbnail_roots:
            for candidate in self._thumbnail_candidates(thumbnail_root, rel_path):
                if candidate.exists():
                    return candidate
        return None

    def _source_thumbnail_roots(self, settings: AppSettings) -> list[Path]:
        raw_str = (settings.source_thumbnail_root or "").strip()
        src_str = (settings.source_wildcard_root or "").strip()
        candidates: list[Path] = []
        if raw_str:
            raw_root = Path(raw_str)
            candidates.append(raw_root)
            if "extensions\\extensions\\" in raw_str:
                candidates.append(Path(raw_str.replace("extensions\\extensions\\", "extensions\\")))

        if src_str:
            source_root = Path(src_str)
            if source_root.parts:
                try:
                    candidates.append(source_root.parents[1] / "wildcard-gallery" / "cards")
                except IndexError:
                    pass
                try:
                    candidates.append(source_root.parents[1] / "extensions" / "wildcard-gallery" / "cards")
                except IndexError:
                    pass

        unique: list[Path] = []
        seen: set[str] = set()
        for candidate in candidates:
            key = str(candidate).lower()
            if key in seen:
                continue
            seen.add(key)
            unique.append(candidate)
        return unique

    def inspect_source_thumbnail_roots(self, settings: AppSettings) -> dict[str, object]:
        raw_str = (settings.source_thumbnail_root or "").strip()
        candidates = self._source_thumbnail_roots(settings)
        existing = [path for path in candidates if path.exists()]
        return {
            "configured_root": Path(raw_str) if raw_str else Path(""),
            "configured_empty": not bool(raw_str),
            "candidate_roots": candidates,
            "existing_roots": existing,
            "configured_exists": bool(raw_str) and Path(raw_str).exists(),
        }

    def _thumbnail_candidates(self, thumbnail_root: Path, rel_path: Path) -> list[Path]:
        candidates = []
        for extension in THUMBNAIL_EXTENSIONS:
            candidates.append(thumbnail_root / rel_path.parent / f"{rel_path.stem}.preview{extension}")
            candidates.append(thumbnail_root / rel_path.parent / f"{rel_path.stem}{extension}")
        return candidates

    def _build_entry(self, settings: AppSettings, txt_path: Path, resolved_thumb: Path | None = None) -> WildcardEntry:
        content = self._read_text_file(txt_path)
        library_root = _safe_resolve_path(Path(settings.library_root))
        resolved_txt = _safe_resolve_path(txt_path)
        rel_path = resolved_txt.relative_to(library_root).as_posix()
        folder = Path(rel_path).parent.as_posix()
        folder = "" if folder == "." else folder
        custom_tags, is_favorite = self._load_sidecar_metadata(sidecar_metadata_path(txt_path))
        lora_names = extract_lora_names(content)
        thumb_path = resolved_thumb if resolved_thumb is not None else self.resolve_thumbnail_path(settings, txt_path)
        lines = [line for line in content.splitlines() if line.strip()]
        # 【方針A・WinError 6 対策】モジュールレベルの _safe_resolve を使用。
        # _build_entry と _portable_abs_path で同じ正規化ロジックを使うことで
        # abs_path の表記ゆれを防ぐ。ただし方針B（rel_path をキーに使用）により、
        # 仮に表記ゆれが残ってもキャッシュミスは起きない。
        return WildcardEntry(
            rel_path=rel_path,
            abs_path=_safe_resolve(txt_path),
            folder=folder,
            name=txt_path.name,
            stem=txt_path.stem,
            content=content,
            first_line=lines[0] if lines else "",
            line_count=len(lines),
            custom_tags=custom_tags,
            lora_names=lora_names,
            thumbnail_path=_safe_resolve(thumb_path) if thumb_path else None,
            has_thumbnail=bool(thumb_path),
            is_favorite=is_favorite,
            search_text=" ".join(
                [
                    rel_path.lower(),
                    content.lower(),
                    " ".join(custom_tags).lower(),
                    " ".join(lora_names).lower(),
                ]
            ),
        )

    def _upsert(self, con: sqlite3.Connection, entry: WildcardEntry, file_mtime: float, sidecar_mtime: float, thumb_mtime: float) -> None:
        """エントリを upsert する。

        H3 修正: ``rel_path`` に UNIQUE 制約を導入したため、両軸の conflict
        を扱う必要がある。``abs_path`` で conflict した場合は通常更新。
        ``rel_path`` で conflict した場合は（移動元の古い abs_path 行が残っている
        状況）、古い行を削除してから新しく挿入し直す。
        """
        try:
            con.execute(
                """
                INSERT INTO entries (
                    abs_path, rel_path, folder, name, stem, content, search_text, first_line, line_count,
                    custom_tags_json, lora_names_json, thumbnail_path, has_thumbnail, is_favorite,
                    file_mtime, sidecar_mtime, thumb_mtime
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(abs_path) DO UPDATE SET
                    rel_path=excluded.rel_path,
                    folder=excluded.folder,
                    name=excluded.name,
                    stem=excluded.stem,
                    content=excluded.content,
                    search_text=excluded.search_text,
                    first_line=excluded.first_line,
                    line_count=excluded.line_count,
                    custom_tags_json=excluded.custom_tags_json,
                    lora_names_json=excluded.lora_names_json,
                    thumbnail_path=excluded.thumbnail_path,
                    has_thumbnail=excluded.has_thumbnail,
                    is_favorite=excluded.is_favorite,
                    file_mtime=excluded.file_mtime,
                    sidecar_mtime=excluded.sidecar_mtime,
                    thumb_mtime=excluded.thumb_mtime
                """,
                (
                    entry.abs_path,
                    entry.rel_path,
                    entry.folder,
                    entry.name,
                    entry.stem,
                    entry.content,
                    entry.search_text,
                    entry.first_line,
                    entry.line_count,
                    json.dumps(entry.custom_tags, ensure_ascii=False),
                    json.dumps(entry.lora_names, ensure_ascii=False),
                    entry.thumbnail_path,
                    1 if entry.has_thumbnail else 0,
                    1 if entry.is_favorite else 0,
                    file_mtime,
                    sidecar_mtime,
                    thumb_mtime,
                ),
            )
        except sqlite3.IntegrityError:
            # rel_path 側または abs_path 側の古い行が別々に衝突している場合も両方解消して再挿入する。
            con.execute(
                "DELETE FROM entries WHERE rel_path = ? OR abs_path = ?",
                (entry.rel_path, entry.abs_path),
            )
            con.execute(
                """
                INSERT INTO entries (
                    abs_path, rel_path, folder, name, stem, content, search_text, first_line, line_count,
                    custom_tags_json, lora_names_json, thumbnail_path, has_thumbnail, is_favorite,
                    file_mtime, sidecar_mtime, thumb_mtime
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.abs_path,
                    entry.rel_path,
                    entry.folder,
                    entry.name,
                    entry.stem,
                    entry.content,
                    entry.search_text,
                    entry.first_line,
                    entry.line_count,
                    json.dumps(entry.custom_tags, ensure_ascii=False),
                    json.dumps(entry.lora_names, ensure_ascii=False),
                    entry.thumbnail_path,
                    1 if entry.has_thumbnail else 0,
                    1 if entry.is_favorite else 0,
                    file_mtime,
                    sidecar_mtime,
                    thumb_mtime,
                ),
            )

    def _portable_abs_path(self, settings: AppSettings, rel_path: str, fallback: str) -> str:
        candidate = Path(settings.library_root) / Path(rel_path)
        # 【方針A・WinError 6 対策】モジュールレベルの _safe_resolve を使用して
        # _build_entry と同じ正規化ロジックで abs_path を生成する。
        # これにより両者の表記ゆれを解消。仮にゆれが残っても方針B（rel_path を
        # キーに使用）によりキャッシュミスは起きない。
        return _safe_resolve(candidate)

    def _portable_thumbnail_path(self, settings: AppSettings, rel_path: str, stored_path: str | None) -> str | None:
        if not stored_path:
            return None
        rel = Path(rel_path)
        return str(Path(settings.thumbnail_root) / rel.parent / Path(stored_path).name)

    def _row_to_entry(
        self,
        row: sqlite3.Row,
        settings: AppSettings | None = None,
        *,
        resolved_lib_root: str | None = None,
        thumb_root_str: str | None = None,
    ) -> WildcardEntry:
        abs_path = row["abs_path"]
        thumbnail_path = row["thumbnail_path"]
        rel_path = row["rel_path"]
        if settings is not None:
            if resolved_lib_root is not None:
                abs_path = os.path.normpath(os.path.join(resolved_lib_root, rel_path))
            else:
                abs_path = self._portable_abs_path(settings, rel_path, abs_path)
            if thumbnail_path:
                if thumb_root_str is not None:
                    rel_dir = os.path.dirname(rel_path)
                    thumb_name = os.path.basename(thumbnail_path)
                    thumbnail_path = (
                        os.path.normpath(os.path.join(thumb_root_str, rel_dir, thumb_name))
                        if rel_dir
                        else os.path.normpath(os.path.join(thumb_root_str, thumb_name))
                    )
                else:
                    thumbnail_path = self._portable_thumbnail_path(settings, rel_path, thumbnail_path)
        keys = row.keys()
        is_fav = bool(row["is_favorite"]) if "is_favorite" in keys else False
        return WildcardEntry(
            rel_path=rel_path,
            abs_path=abs_path,
            folder=row["folder"],
            name=row["name"],
            stem=row["stem"],
            content=row["content"],
            first_line=row["first_line"],
            line_count=row["line_count"],
            custom_tags=json.loads(row["custom_tags_json"] or "[]"),
            lora_names=json.loads(row["lora_names_json"] or "[]"),
            thumbnail_path=thumbnail_path,
            has_thumbnail=bool(thumbnail_path),
            is_favorite=is_fav,
            search_text=row["search_text"] or "",
        )

    def _row_to_entry_summary(
        self,
        row: sqlite3.Row,
        settings: AppSettings | None = None,
        *,
        resolved_lib_root: str | None = None,
        thumb_root_str: str | None = None,
    ) -> WildcardEntry:
        abs_path = row["abs_path"]
        thumbnail_path = row["thumbnail_path"]
        rel_path = row["rel_path"]
        if settings is not None:
            if resolved_lib_root is not None:
                abs_path = os.path.normpath(os.path.join(resolved_lib_root, rel_path))
            else:
                abs_path = self._portable_abs_path(settings, rel_path, abs_path)
            if thumbnail_path:
                if thumb_root_str is not None:
                    rel_dir = os.path.dirname(rel_path)
                    thumb_name = os.path.basename(thumbnail_path)
                    thumbnail_path = (
                        os.path.normpath(os.path.join(thumb_root_str, rel_dir, thumb_name))
                        if rel_dir
                        else os.path.normpath(os.path.join(thumb_root_str, thumb_name))
                    )
                else:
                    thumbnail_path = self._portable_thumbnail_path(settings, rel_path, thumbnail_path)
        keys = row.keys()
        is_fav = bool(row["is_favorite"]) if "is_favorite" in keys else False
        return WildcardEntry(
            rel_path=row["rel_path"],
            abs_path=abs_path,
            folder=row["folder"],
            name=row["name"],
            stem=row["stem"],
            first_line=row["first_line"],
            line_count=row["line_count"],
            custom_tags=json.loads(row["custom_tags_json"] or "[]"),
            lora_names=json.loads(row["lora_names_json"] or "[]"),
            thumbnail_path=thumbnail_path,
            has_thumbnail=bool(thumbnail_path),
            is_favorite=is_fav,
            search_text=row["search_text"] or "",
        )

    def _read_text_file(self, path: Path) -> str:
        return read_text_file(path)

    def _load_sidecar_metadata(self, path: Path) -> tuple[list[str], bool]:
        if not path.exists():
            return [], False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return [], False
            tags = data.get("custom_tags", [])
            custom_tags = sorted({str(tag).strip() for tag in tags if str(tag).strip()})
            is_favorite = bool(data.get("is_favorite", False))
            return custom_tags, is_favorite
        except Exception:
            log.debug("Failed to load sidecar metadata from %s", path, exc_info=True)
            return [], False

    def _load_custom_tags(self, path: Path) -> list[str]:
        tags, _ = self._load_sidecar_metadata(path)
        return tags

    def db_entry_count(self) -> int:
        with self._connect() as con:
            return con.execute("SELECT COUNT(*) FROM entries").fetchone()[0]

    def count_txt_files_on_disk(self, settings: AppSettings) -> int:
        library_root = Path(settings.library_root)
        if not library_root.exists():
            return 0
        return sum(1 for _, _, files in os.walk(library_root)
                   for f in files if f.lower().endswith(".txt"))
