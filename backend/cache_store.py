"""Global SQLite WAL cache pool and zero-copy source reader."""

import hashlib
import io
import json
import os
import shutil
import sqlite3
import threading
import time
import zipfile
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

_BACKEND_DIR = str(Path(__file__).resolve().parent)
import sys as _sys

if _BACKEND_DIR not in _sys.path:
    _sys.path.insert(0, _BACKEND_DIR)

from archive_pages import ARCHIVES, IMAGES, archive_entries
from color_detection import VERSION as COLOR_VERSION
from color_detection import classify
from control import check
from core.imaging import natural, validate_member
from core.platform_win import is_remote_path


def fast_page_metadata(data: bytes):
    """Decode an image once and return dimensions, format, mode, and color classification."""
    from PIL import Image

    with Image.open(io.BytesIO(data)) as im:
        w, h = im.size
        if getattr(im, "n_frames", 1) != 1:
            raise ValueError("animated_image")
        color = classify(im)
        return {
            "width": w,
            "height": h,
            "mode": im.mode,
            "format": im.format,
            **color,
        }


def book_id_for(source, sig=None):
    """Stable content-aware fingerprint across different parent scan folders."""
    try:
        resolved = str(Path(source).resolve())
    except OSError:
        resolved = os.path.abspath(str(source))
    norm = os.path.normcase(resolved)
    if sig is None:
        s = Path(source).stat()
        sig = {"size": s.st_size, "mtime_ns": s.st_mtime_ns}
    raw = f"v6|{norm}|{sig['size']}|{sig['mtime_ns']}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def fast_sample(path, count=5):
    """Read image headers of first N pages and return max long-edge scale (2752 / long_edge)."""
    from PIL import ImageFile

    sizes = []
    suffix = Path(path).suffix.lower()
    if Path(path).is_dir():
        files = sorted(
            (p for p in Path(path).iterdir() if p.is_file() and p.suffix.lower() in IMAGES),
            key=lambda p: natural(p.name),
        )[:count]
        if not files:
            raise ValueError("archive_has_no_pages")
        for p in files:
            check()
            parser = ImageFile.Parser()
            with p.open("rb") as f:
                for _ in range(256):
                    data = f.read(4096)
                    if not data:
                        break
                    parser.feed(data)
                    if parser.image:
                        break
            if not parser.image:
                raise ValueError("header_limit_exceeded")
            sizes.append(parser.image.size)
    else:
        with zipfile.ZipFile(path) as z:
            entries = [
                i
                for i in archive_entries(z, suffix == ".epub")
                if Path(i.filename).suffix.lower() in IMAGES
            ][:count]
            if not entries:
                raise ValueError("archive_has_no_pages")
            for entry in entries:
                check()
                parser = ImageFile.Parser()
                with z.open(entry) as f:
                    for _ in range(256):
                        data = f.read(4096)
                        if not data:
                            break
                        parser.feed(data)
                        if parser.image:
                            break
                if not parser.image:
                    raise ValueError("header_limit_exceeded")
                sizes.append(parser.image.size)
    max_scale = max(2752 / max(w, h) for w, h in sizes)
    min_long_edge = min(max(w, h) for w, h in sizes)
    return {
        "sample_count": len(sizes),
        "max_display_scale": round(max_scale, 6),
        "min_long_edge": min_long_edge,
    }


class CacheStore:
    """Thread-safe SQLite WAL metadata store + content-addressed page/snapshot directory."""

    SCHEMA = """
    CREATE TABLE IF NOT EXISTS books (
        book_id TEXT PRIMARY KEY,
        source_path TEXT NOT NULL,
        size INTEGER NOT NULL,
        mtime_ns INTEGER NOT NULL,
        kind TEXT NOT NULL DEFAULT 'archive',
        sample_count INTEGER,
        max_scale REAL,
        min_long_edge INTEGER,
        page_count INTEGER,
        color_version INTEGER,
        members_json TEXT,
        pages_json TEXT,
        preferred_mode TEXT,
        skip_flag INTEGER NOT NULL DEFAULT 0,
        trial_json TEXT,
        output_path TEXT,
        output_sha256 TEXT,
        completed_mode TEXT,
        completed_height INTEGER,
        updated_epoch REAL NOT NULL
    );
    CREATE TABLE IF NOT EXISTS page_cache (
        book_id TEXT NOT NULL,
        page_order INTEGER NOT NULL,
        variant_key TEXT NOT NULL,
        rel_path TEXT NOT NULL,
        width INTEGER NOT NULL,
        height INTEGER NOT NULL,
        bytes INTEGER NOT NULL,
        updated_epoch REAL NOT NULL,
        PRIMARY KEY (book_id, page_order, variant_key)
    );
    CREATE INDEX IF NOT EXISTS idx_page_cache_book_epoch ON page_cache(book_id, updated_epoch DESC);
    CREATE TABLE IF NOT EXISTS kv_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "cache_index.sqlite3"
        self.books_dir = self.root / "books"
        self.books_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.db_path), timeout=30.0, check_same_thread=False, isolation_level=None
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA temp_store=MEMORY;")
            self._conn.execute("PRAGMA busy_timeout=30000;")
            self._conn.execute("PRAGMA cache_size=-16000;")
            self._conn.executescript(self.SCHEMA)

    def close(self):
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def get_meta(self, key, default=None):
        with self._lock:
            row = self._conn.execute("SELECT value FROM kv_meta WHERE key = ?", (key,)).fetchone()
            return json.loads(row["value"]) if row else default

    def set_meta(self, key, value):
        with self._lock:
            self._conn.execute(
                "INSERT INTO kv_meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value, ensure_ascii=False)),
            )

    def get_book(self, book_id):
        with self._lock:
            row = self._conn.execute("SELECT * FROM books WHERE book_id = ?", (book_id,)).fetchone()
            return dict(row) if row else None

    def upsert_sample(self, book_id, source_path, sig, kind, sample_info):
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO books (
                    book_id, source_path, size, mtime_ns, kind,
                    sample_count, max_scale, min_long_edge, updated_epoch
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(book_id) DO UPDATE SET
                    source_path = excluded.source_path,
                    sample_count = excluded.sample_count,
                    max_scale = excluded.max_scale,
                    min_long_edge = excluded.min_long_edge,
                    updated_epoch = excluded.updated_epoch
                """,
                (
                    book_id,
                    str(source_path),
                    sig["size"],
                    sig["mtime_ns"],
                    kind,
                    sample_info["sample_count"],
                    sample_info["max_display_scale"],
                    sample_info["min_long_edge"],
                    now,
                ),
            )

    def save_analysis(self, book_id, members, pages):
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                UPDATE books SET
                    page_count = ?,
                    color_version = ?,
                    members_json = ?,
                    pages_json = ?,
                    updated_epoch = ?
                WHERE book_id = ?
                """,
                (
                    len(pages),
                    COLOR_VERSION,
                    json.dumps(members, ensure_ascii=False),
                    json.dumps(pages, ensure_ascii=False),
                    now,
                    book_id,
                ),
            )

    def set_preference(self, book_id, mode=None, skip=None, trial=None):
        now = time.time()
        with self._lock:
            row = self.get_book(book_id)
            if not row:
                return
            new_mode = row["preferred_mode"] if mode is None else (mode or None)
            new_skip = row["skip_flag"] if skip is None else int(bool(skip))
            new_trial = (
                row["trial_json"]
                if trial is None
                else (json.dumps(trial, ensure_ascii=False) if trial else None)
            )
            self._conn.execute(
                """
                UPDATE books SET
                    preferred_mode = ?,
                    skip_flag = ?,
                    trial_json = ?,
                    updated_epoch = ?
                WHERE book_id = ?
                """,
                (new_mode, new_skip, new_trial, now, book_id),
            )

    def mark_completed(self, book_id, output_path, output_sha256, mode, page_height):
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                UPDATE books SET
                    output_path = ?,
                    output_sha256 = ?,
                    completed_mode = ?,
                    completed_height = ?,
                    updated_epoch = ?
                WHERE book_id = ?
                """,
                (str(output_path), output_sha256, mode, page_height, now, book_id),
            )

    @contextmanager
    def transaction(self):
        """Execute multiple SQLite statements inside a single IMMEDIATE transaction."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise

    def record_page(self, book_id, order, variant_key, rel_path, width, height, byte_len):
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO page_cache(book_id, page_order, variant_key, rel_path, width, height, bytes, updated_epoch)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(book_id, page_order, variant_key) DO UPDATE SET
                    rel_path = excluded.rel_path,
                    width = excluded.width,
                    height = excluded.height,
                    bytes = excluded.bytes,
                    updated_epoch = excluded.updated_epoch
                """,
                (book_id, order, variant_key, str(rel_path), width, height, byte_len, now),
            )

    def record_pages(self, rows):
        """Batch-record multiple page cache entries in a single transaction."""
        if not rows:
            return
        now = time.time()
        payload = [
            (
                r["book_id"],
                r["order"],
                r["variant_key"],
                str(r["rel_path"]),
                r["width"],
                r["height"],
                r["byte_len"],
                now,
            )
            for r in rows
        ]
        with self.transaction() as conn:
            conn.executemany(
                """
                INSERT INTO page_cache(book_id, page_order, variant_key, rel_path, width, height, bytes, updated_epoch)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(book_id, page_order, variant_key) DO UPDATE SET
                    rel_path = excluded.rel_path,
                    width = excluded.width,
                    height = excluded.height,
                    bytes = excluded.bytes,
                    updated_epoch = excluded.updated_epoch
                """,
                payload,
            )

    def get_cached_pages(self, book_id, variant_key=None):
        with self._lock:
            if variant_key is not None:
                rows = self._conn.execute(
                    "SELECT * FROM page_cache WHERE book_id = ? AND variant_key = ? ORDER BY page_order",
                    (book_id, variant_key),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM page_cache WHERE book_id = ? ORDER BY updated_epoch DESC",
                    (book_id,),
                ).fetchall()
            return [dict(r) for r in rows]

    def clear_book_pages(self, book_id, orders=None):
        book_folder = self.books_dir / book_id / "pages"
        with self._lock:
            if orders is None:
                self._conn.execute("DELETE FROM page_cache WHERE book_id = ?", (book_id,))
                if book_folder.exists():
                    shutil.rmtree(book_folder, ignore_errors=True)
            else:
                rows = self._conn.execute(
                    "SELECT page_order, rel_path FROM page_cache WHERE book_id = ?", (book_id,)
                ).fetchall()
                target_orders = set(orders)
                for row in rows:
                    if row["page_order"] in target_orders:
                        (self.books_dir / book_id / row["rel_path"]).unlink(missing_ok=True)
                self._conn.executemany(
                    "DELETE FROM page_cache WHERE book_id = ? AND page_order = ?",
                    [(book_id, o) for o in target_orders],
                )

    def cleanup_book_artifacts(self, book_id, remove_pages=True, remove_snapshot=True):
        """Reclaim temporary snapshot and per-page files after CBZ verification."""
        book_root = self.books_dir / book_id
        with self._lock:
            if remove_pages:
                self._conn.execute("DELETE FROM page_cache WHERE book_id = ?", (book_id,))
                shutil.rmtree(book_root / "pages", ignore_errors=True)
            if remove_snapshot:
                shutil.rmtree(book_root / "snapshot", ignore_errors=True)
            if book_root.exists() and not any(book_root.iterdir()):
                shutil.rmtree(book_root, ignore_errors=True)

    def fast_disk_usage_bytes(self):
        """Fast indexed size of SQLite DB (+WAL/SHM), tracked page cache, and snapshots."""
        total = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(self.db_path) + suffix)
            try:
                if p.is_file():
                    total += p.stat().st_size
            except OSError:
                pass
        with self._lock:
            if self._conn is not None:
                row = self._conn.execute(
                    "SELECT COALESCE(SUM(bytes), 0) AS total_bytes FROM page_cache"
                ).fetchone()
                total += int(row["total_bytes"]) if row else 0
        if self.books_dir.exists():
            try:
                with os.scandir(self.books_dir) as book_entries:
                    for b_entry in book_entries:
                        if not b_entry.is_dir(follow_symlinks=False):
                            continue
                        snap_dir = os.path.join(b_entry.path, "snapshot")
                        if not os.path.isdir(snap_dir):
                            continue
                        try:
                            with os.scandir(snap_dir) as snap_entries:
                                for s_entry in snap_entries:
                                    try:
                                        if s_entry.is_file(follow_symlinks=False):
                                            total += s_entry.stat(follow_symlinks=False).st_size
                                    except OSError:
                                        pass
                        except OSError:
                            pass
            except OSError:
                pass
        return total

    def disk_usage_bytes(self):
        """Fast indexed size of cached temporary files."""
        return self.fast_disk_usage_bytes()

    def purge_all_temp_files(self):
        """Remove all temporary page images and snapshots while keeping lightweight metadata."""
        with self._lock:
            self._conn.execute("DELETE FROM page_cache")
            if self.books_dir.exists():
                shutil.rmtree(self.books_dir, ignore_errors=True)
            self.books_dir.mkdir(parents=True, exist_ok=True)

    def book_dir(self, book_id):
        d = self.books_dir / book_id
        d.mkdir(parents=True, exist_ok=True)
        return d


class BookSourceReader:
    """Zero-copy reader for local archives/folders; automatic resumable local snapshot for remote UNC."""

    def __init__(self, store: CacheStore, book_id: str, source_path: Path, sig: dict, emit=None):
        self.store = store
        self.book_id = book_id
        self.source_path = Path(source_path)
        self.sig = sig
        self.emit = emit or (lambda **kw: None)
        self._zip = None
        self._read_lock = threading.Lock()
        self.local_archive_path = None

    def open(self):
        if self.source_path.is_dir():
            return self
        if is_remote_path(self.source_path):
            self.local_archive_path = self._ensure_remote_snapshot()
        else:
            self.local_archive_path = self.source_path
        self._zip = zipfile.ZipFile(self.local_archive_path, "r")
        return self

    def close(self):
        if self._zip is not None:
            self._zip.close()
            self._zip = None

    def __enter__(self):
        return self.open()

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def _ensure_remote_snapshot(self):
        snap_dir = self.store.book_dir(self.book_id) / "snapshot"
        snap_dir.mkdir(parents=True, exist_ok=True)
        dest = snap_dir / ("source" + self.source_path.suffix.lower())
        partial = snap_dir / "source.partial"
        if dest.is_file() and dest.stat().st_size == self.sig["size"]:
            return dest
        offset = partial.stat().st_size if partial.is_file() else 0
        if offset > self.sig["size"]:
            partial.unlink(missing_ok=True)
            offset = 0
        if shutil.disk_usage(snap_dir).free < self.sig["size"] - offset + 64 * 1024**2:
            raise ValueError("insufficient_disk_space")
        for attempt in range(4):
            try:
                check()
                with self.source_path.open("rb") as src:
                    if offset:
                        src.seek(offset)
                    with partial.open("ab" if offset else "wb") as dst:
                        copied = offset
                        while True:
                            check()
                            chunk = src.read(4 * 1024**2)
                            if not chunk:
                                break
                            dst.write(chunk)
                            copied += len(chunk)
                            self.emit(
                                state="copying",
                                book=self.book_id,
                                bytes=copied,
                                total_bytes=self.sig["size"],
                            )
                        dst.flush()
                if partial.stat().st_size != self.sig["size"]:
                    raise ValueError("source_changed_during_copy")
                partial.replace(dest)
                return dest
            except OSError:
                if attempt == 3:
                    raise
                self.emit(state="retrying_source", book=self.book_id, attempt=attempt + 1)
                time.sleep(2**attempt)
        return dest

    def analyse(self):
        """Return (members, pages), reusing SQLite analysis if already up-to-date."""
        saved = self.store.get_book(self.book_id)
        if (
            saved
            and saved.get("color_version") == COLOR_VERSION
            and saved.get("members_json")
            and saved.get("pages_json")
        ):
            return json.loads(saved["members_json"]), json.loads(saved["pages_json"])

        members = []
        pages = []
        max_workers = min(4, os.cpu_count() or 2)
        max_in_flight = 16
        in_flight = deque()
        completed_orders = 0
        last_emitted = 0

        def emit_progress(total, force=False):
            nonlocal last_emitted
            if (force or completed_orders == total or (completed_orders - last_emitted) >= 8) and (
                completed_orders != last_emitted or force
            ):
                last_emitted = completed_orders
                self.emit(
                    state="analysing-pages",
                    book=self.book_id,
                    completed=completed_orders,
                    total=total,
                )

        def drain_one(total):
            nonlocal completed_orders
            meta, fut = in_flight.popleft()
            info = fut.result()
            pages.append({**meta, **info})
            completed_orders += 1
            emit_progress(total)

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            try:
                if self.source_path.is_dir():
                    files = sorted(
                        (
                            p
                            for p in self.source_path.iterdir()
                            if p.is_file() and not p.is_symlink()
                        ),
                        key=lambda p: natural(p.name),
                    )
                    total = len(files)
                    for order, fpath in enumerate(files, 1):
                        check()
                        is_img = fpath.suffix.lower() in IMAGES
                        token = validate_member(fpath.name)
                        members.append(
                            {"id": token, "original": token, "image": is_img, "order": order}
                        )
                        if is_img:
                            data = fpath.read_bytes()
                            in_flight.append(
                                (
                                    {"id": token, "order": order},
                                    pool.submit(fast_page_metadata, data),
                                )
                            )
                            if len(in_flight) >= max_in_flight:
                                drain_one(total)
                        else:
                            completed_orders += 1
                            emit_progress(total)
                    while in_flight:
                        check()
                        drain_one(total)
                    if total > 0 and last_emitted != total:
                        emit_progress(total, force=True)
                else:
                    epub = self.source_path.suffix.lower() == ".epub"
                    entries = archive_entries(self._zip, epub)
                    total = len(entries)
                    for order, entry in enumerate(entries, 1):
                        check()
                        validate_member(entry.filename)
                        original = (
                            f"{order:06d}{Path(entry.filename).suffix.lower()}"
                            if epub
                            else entry.filename
                        )
                        validate_member(original)
                        is_img = Path(entry.filename).suffix.lower() in IMAGES
                        # For EPUB, entry.filename inside zip may differ from output order name,
                        # and spine may reference same image twice; keep zip member in `zip_member`.
                        member_id = f"{order:06d}:{entry.filename}" if epub else entry.filename
                        members.append(
                            {
                                "id": member_id,
                                "zip_member": entry.filename,
                                "original": original,
                                "image": is_img,
                                "order": order,
                            }
                        )
                        if is_img:
                            with self._read_lock:
                                data = self._zip.read(entry)
                            in_flight.append(
                                (
                                    {
                                        "id": member_id,
                                        "zip_member": entry.filename,
                                        "order": order,
                                    },
                                    pool.submit(fast_page_metadata, data),
                                )
                            )
                            if len(in_flight) >= max_in_flight:
                                drain_one(total)
                        else:
                            completed_orders += 1
                            emit_progress(total)
                    while in_flight:
                        check()
                        drain_one(total)
                    if total > 0 and last_emitted != total:
                        emit_progress(total, force=True)
            except BaseException:
                for _, fut in in_flight:
                    fut.cancel()
                raise
        if not pages:
            raise ValueError("archive_has_no_pages")
        self.store.save_analysis(self.book_id, members, pages)
        return members, pages

    def read_member(self, member):
        if self.source_path.is_dir():
            name = member["original"] if isinstance(member, dict) else member
            return (self.source_path / name).read_bytes()
        zip_name = member.get("zip_member") or member["id"] if isinstance(member, dict) else member
        with self._read_lock:
            return self._zip.read(zip_name)


def discover_books(inputs):
    """Discover archives or image folders from one or more input paths."""
    if isinstance(inputs, (str, Path)):
        inputs = [inputs]
    discovered = []
    seen = set()
    for raw in inputs:
        src = Path(raw).resolve()
        if not src.exists():
            raise ValueError("input_unavailable")
        if src.is_file():
            if src.suffix.lower() not in ARCHIVES:
                raise ValueError("no_supported_pages_or_archives")
            key = os.path.normcase(str(src))
            if key not in seen:
                seen.add(key)
                discovered.append(("archive", src, src.parent))
            continue

        def walk_err(err):
            raise err

        folder_images = {}
        archives = []
        for directory, dirs, files in os.walk(src, followlinks=False, onerror=walk_err):
            dirs[:] = sorted(
                [
                    d
                    for d in dirs
                    if not (Path(directory) / d).is_symlink()
                    and not getattr((Path(directory) / d).lstat(), "st_file_attributes", 0) & 1024
                ],
                key=natural,
            )
            for name in sorted(files, key=natural):
                check()
                p = Path(directory) / name
                if p.is_symlink():
                    continue
                suf = p.suffix.lower()
                if suf in ARCHIVES and not p.stem.endswith("-JaNai4X"):
                    archives.append(p)
                elif suf in IMAGES and src == Path(directory):
                    folder_images.setdefault(Path(directory), []).append(p)

        for p in archives:
            key = os.path.normcase(str(p))
            if key not in seen:
                seen.add(key)
                discovered.append(("archive", p, src))

        if not archives and folder_images:
            for folder in folder_images:
                key = os.path.normcase(str(folder))
                if key not in seen:
                    seen.add(key)
                    discovered.append(("folder", folder, src.parent))

    return discovered
