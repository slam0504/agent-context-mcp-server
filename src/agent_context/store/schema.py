"""SQLite schema, connections and FTS5 trigram external-content wiring (spec 4.3, 5.2).

Only this module opens a raw sqlite3.Connection to the index database. Writers get a
read-write connection with WAL enabled (open_writer); every other caller (reader CLI, MCP,
query library) gets a strictly read-only connection (open_reader) that fails loudly on a
schema_version mismatch instead of migrating.

Every DDL statement below (create_schema/drop_all/drop_fts_triggers/create_fts_triggers)
goes through conn.execute() one statement at a time -- never conn.executescript(). Python's
sqlite3 executescript() implicitly COMMITs any pending transaction before running and
leaves none open afterward, so under a caller's own BEGIN IMMEDIATE transaction (e.g.
rebuild_locked's older-schema recovery path), a mid-script failure would leave whatever had
already run permanently committed with no transaction left for rollback() to undo.
conn.execute() never does that implicit commit, so the whole drop+recreate sequence stays
inside ONE transaction the caller controls.
"""
from __future__ import annotations

import datetime
import os
import sqlite3
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

SCHEMA_VERSION = 1

# Must stay identical to IngestError.error_kind's Literal values (adapters/base.py) --
# verified by a dedicated test rather than only by convention.
ERROR_KINDS: tuple[str, ...] = ("utf8_decode", "too_large", "parse_exception", "read_error", "path_changed")


class SchemaMismatchError(RuntimeError):
    def __init__(self, found: int | None, expected: int) -> None:
        self.found = found
        self.expected = expected
        super().__init__(f"index schema_version mismatch: found {found!r}, expected {expected}")


class JournalModeError(RuntimeError):
    """The database carries our schema_version but is not in WAL journal mode, so it was
    not left in the state our writer always leaves it in."""


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _read_schema_version(conn: sqlite3.Connection) -> int | None:
    try:
        row = conn.execute("SELECT schema_version FROM meta").fetchone()
    except sqlite3.DatabaseError:
        # No "meta" table (OperationalError), or not an SQLite database at all ("file is
        # not a database", a malformed image): not one of our databases.
        return None
    if row is None:
        return None
    version = row[0]
    # SQLite is dynamically typed, so a foreign or damaged meta table can hold text or a
    # real here; anything that is not a plain integer is "unreadable", never coerced.
    if isinstance(version, bool) or not isinstance(version, int):
        return None
    return version


def _open_existing_rw(db_path: Path) -> sqlite3.Connection:
    """Open an existing database file read-write via a correctly-encoded SQLite URI --
    never a separate exists()-then-connect: that leaves a TOCTOU window where a plain
    sqlite3.connect(str(path)) would silently CREATE a fresh, empty database if the file
    vanished between the check and the connect, and a naive f"file:{db_path}?mode=rw"
    string mis-parses any "?", "#" or "%" already in the filename as URI syntax.
    Path.resolve().as_uri() percent-encodes those characters, and mode=rw opens ONLY an
    existing file, raising if it is missing -- SQLite itself is the single source of
    truth, not a separate Path.exists() call.
    """
    uri = f"{db_path.resolve().as_uri()}?mode=rw"
    try:
        return sqlite3.connect(uri, uri=True, isolation_level=None)
    except sqlite3.OperationalError as exc:
        raise FileNotFoundError(f"no index database at {db_path}") from exc


@dataclass(frozen=True)
class TempDatabase:
    """A private, not-yet-published database created by create_temp_database() for spec
    5.5's first-build step. `identity` is the (st_dev, st_ino) recorded at creation time --
    the only thing discard_temp_database() trusts to decide whether `path` is still the
    file this value was created for."""

    conn: sqlite3.Connection
    path: Path
    identity: tuple[int, int]


def create_temp_database(target: Path) -> TempDatabase:
    """Create a brand new, private temp database next to `target` for spec 5.5's
    first-build step. Never touches `target` itself -- `target` existing or not existing
    makes no difference, since this function neither reads nor depends on it. The temp
    file is claimed via tempfile.mkstemp() (its own O_CREAT|O_EXCL guarantee, mode 0600)
    so no path collision is possible, then opened through SQLite by its own resolved
    file: URI and switched to WAL.

    Cooperative race boundary (spec 5.5): this defends only against other agent-context
    processes, all of which take the writer lock (6.3) before calling this. A process
    under the SAME user identity that deliberately replaces this private temp file
    afterward is not defended against -- such a process could modify the real index.db
    directly anyway, so stat-validating the open here would not add any real protection.
    """
    fd, temp_path_str = tempfile.mkstemp(prefix=f".{target.name}.build-", dir=str(target.parent))
    temp_path = Path(temp_path_str)
    try:
        identity = os.fstat(fd)
    finally:
        os.close(fd)
    owned = (identity.st_dev, identity.st_ino)
    uri = f"{temp_path.resolve().as_uri()}?mode=rw"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(uri, uri=True, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
    except BaseException as original:
        # Cleanup must never replace the original failure: if conn.close() or
        # _remove_owned_temp_files() itself raises, record it as a note on `original`
        # and keep going, so a failing cleanup step never hides another one and the
        # caller always sees the real initialization error.
        if conn is not None:
            try:
                conn.close()
            except Exception as cleanup_exc:
                original.add_note(f"cleanup failed: {cleanup_exc!r}")
        try:
            _remove_owned_temp_files(temp_path, owned)
        except Exception as cleanup_exc:
            original.add_note(f"cleanup failed: {cleanup_exc!r}")
        raise
    return TempDatabase(conn=conn, path=temp_path, identity=owned)


def _remove_owned_temp_files(path: Path, identity: tuple[int, int]) -> bool:
    # Only delete what this process created: a path match alone is not proof of ownership.
    try:
        current = os.stat(path)
    except FileNotFoundError:
        return False
    if (current.st_dev, current.st_ino) != identity:
        return False
    path.unlink()
    for suffix in ("-wal", "-shm"):
        path.with_name(path.name + suffix).unlink(missing_ok=True)
    return True


def discard_temp_database(temp: TempDatabase) -> bool:
    """Clean up a TempDatabase that will never be published (an aborted first build).
    Closes the connection, then deletes the temp file and its -wal/-shm siblings ONLY if
    `temp.path` still names the exact inode recorded at creation time (spec 5.5's cleanup
    rule): a path match alone is not enough, since by this module's own cooperative race
    boundary something else may have replaced it. Returns False, deleting nothing, if the
    identity no longer matches or the file is already gone."""
    temp.conn.close()
    return _remove_owned_temp_files(temp.path, temp.identity)


def publish_temp_database(temp: TempDatabase, target: Path) -> None:
    """Publish a completed TempDatabase as the new `target` (spec 5.5's link-then-remove
    step). The caller is expected to have already checkpointed and closed `temp.conn`;
    this also closes it defensively in case that was missed. Refuses to publish
    (RuntimeError) if a -wal file still sits next to the temp path -- a clean WAL
    connection close removes it, so its presence means the checkpoint never actually
    completed, and linking now would leave `target` without matching WAL state.

    Publishing never overwrites: os.link() raises FileExistsError, leaving `target`
    completely untouched, if it already exists -- the temp file is left in place (still
    named with its temp name) for the caller to discard_temp_database(). Only a
    successful link removes the temp name, so `target` and the temp name are never both
    missing at the same time."""
    temp.conn.close()
    wal_path = temp.path.with_name(temp.path.name + "-wal")
    if wal_path.exists():
        raise RuntimeError(f"temp database {temp.path} still has a WAL file; checkpoint before publishing")
    os.link(temp.path, target)
    temp.path.unlink()


def open_writer(db_path: Path, *, allow_older_for_rebuild: bool = False) -> sqlite3.Connection:
    """Open a read-write connection to an EXISTING database. Raises FileNotFoundError if
    db_path does not exist (first-build uses create_temp_database()/publish_temp_database()
    instead -- never this function for a database that doesn't exist yet). Raises SchemaMismatchError if the
    on-disk schema_version is newer than SCHEMA_VERSION (never silently downgraded), or
    older and allow_older_for_rebuild is False. An older schema with
    allow_older_for_rebuild=True returns the connection as-is; the caller (rebuild_locked)
    is responsible for drop_all() + create_schema() inside its own transaction.

    schema_version is read via a plain, side-effect-free SELECT BEFORE any PRAGMA is
    issued, and journal_mode=WAL/foreign_keys=ON are only set AFTER the version is
    accepted, so a database that gets REJECTED here (e.g. a newer schema) is never
    converted from its original journal mode to WAL on disk.
    """
    conn = _open_existing_rw(db_path)
    found = _read_schema_version(conn)
    if found == SCHEMA_VERSION or (found is not None and found < SCHEMA_VERSION and allow_older_for_rebuild):
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn
    conn.close()
    raise SchemaMismatchError(found, SCHEMA_VERSION)


def _has_wal_sidecars(db_path: Path) -> bool:
    return (
        db_path.with_name(db_path.name + "-wal").exists()
        or db_path.with_name(db_path.name + "-shm").exists()
    )


def _stat_signature(db_path: Path) -> tuple[int, int, int] | None:
    try:
        st = os.stat(db_path)
    except OSError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns)


def open_reader(db_path: Path) -> sqlite3.Connection:
    """Open a strictly read-only connection: mode=ro URI plus PRAGMA query_only=ON as a
    second, independent guard against any write even if mode=ro were ever bypassed.
    Verifies that schema_version matches exactly -- any mismatch, older, newer or unreadable
    (including a file that is not an SQLite database), is SchemaMismatchError; this module
    never migrates a reader's view of the schema. Only then does it verify the on-disk
    journal is WAL (writer's responsibility to have created), else JournalModeError.

    Opens in two phases when no -wal/-shm sidecars are present. The first, on an immutable
    connection, decides whether an at-rest database image is one of ours without creating
    sidecars next to a foreign file. When -wal/-shm sidecars are already active (or appear
    during the probe), the WAL-aware mode=ro connection decides, because an immutable
    connection ignores the WAL and can see a mid-checkpoint or uncheckpointed main image as
    malformed.

    Uses the same Path.resolve().as_uri() encoding as open_writer(): db_path is never
    interpolated into the URI string raw.
    """
    base_uri = db_path.resolve().as_uri()
    # A mode=ro connection to a WAL-mode file creates -shm and -wal beside it whenever the
    # directory is writable, even if it only reads, and a rejected foreign file must be left
    # exactly as found. An immutable connection never creates or consults sidecars, so it
    # protects at-rest foreign files; however, when a writer has active WAL sidecars or is
    # checkpointing, reading the main file with immutable=1 bypasses locking and the WAL
    # (which can fail with DatabaseError or miss an uncheckpointed meta table).
    for attempt in range(2):
        if _has_wal_sidecars(db_path):
            break
        before_sig = _stat_signature(db_path)
        identity_probe = sqlite3.connect(f"{base_uri}?mode=ro&immutable=1", uri=True, isolation_level=None)
        try:
            carries_our_meta = _read_schema_version(identity_probe) is not None
        finally:
            identity_probe.close()
        if carries_our_meta or _has_wal_sidecars(db_path):
            break
        after_sig = _stat_signature(db_path)
        if attempt == 0 and before_sig != after_sig:
            continue
        raise SchemaMismatchError(None, SCHEMA_VERSION)

    conn = sqlite3.connect(f"{base_uri}?mode=ro", uri=True, isolation_level=None)
    try:
        conn.execute("PRAGMA query_only=ON")
        # The version comes first: a file that is not ours must be reported as such, not as a
        # journal problem. Neither step writes to the file.
        found = _read_schema_version(conn)
        if found != SCHEMA_VERSION:
            raise SchemaMismatchError(found, SCHEMA_VERSION)
        row = conn.execute("PRAGMA journal_mode").fetchone()
        journal_mode = row[0] if row is not None else None
        if str(journal_mode).lower() != "wal":
            raise JournalModeError(f"index database is not in WAL journal mode (found {journal_mode!r})")
    except BaseException:
        conn.close()
        raise
    return conn


_TABLE_DDL: tuple[str, ...] = (
    """
    CREATE TABLE meta (
        schema_version INTEGER NOT NULL,
        index_generation INTEGER NOT NULL,
        last_clean_generation INTEGER,
        created_at TEXT NOT NULL,
        last_reconcile_started_at TEXT,
        last_reconcile_completed_at TEXT,
        last_reconcile_status TEXT
    )
    """,
    """
    CREATE TABLE source_roots (
        source_root_id TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        last_enum_status TEXT,
        last_enum_at TEXT
    )
    """,
    """
    CREATE TABLE repos (
        repo_identity TEXT PRIMARY KEY,
        common_dir TEXT NOT NULL,
        scan_root_id TEXT NOT NULL,
        main_checkout_relative TEXT,
        status TEXT NOT NULL,
        first_seen TEXT NOT NULL,
        last_seen TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE documents (
        source_root_id TEXT NOT NULL,
        relative_path TEXT NOT NULL,
        canonical_path TEXT,
        source_kind TEXT NOT NULL,
        size INTEGER NOT NULL,
        mtime_ns INTEGER NOT NULL,
        content_hash TEXT NOT NULL,
        ingest_fingerprint TEXT NOT NULL,
        content_group_id TEXT NOT NULL,
        project_id TEXT,
        ownership_status TEXT,
        ownership_evidence TEXT,
        authority TEXT NOT NULL,
        lifecycle TEXT NOT NULL,
        scope TEXT NOT NULL,
        configured_retrieval_policy TEXT NOT NULL,
        effective_retrieval_policy TEXT NOT NULL,
        metadata_basis TEXT NOT NULL,
        memory_type TEXT,
        doc_timestamp TEXT,
        doc_timestamp_source TEXT,
        title TEXT,
        summary TEXT,
        indexed_at TEXT NOT NULL,
        PRIMARY KEY (source_root_id, relative_path)
    )
    """,
    """
    CREATE TABLE policy_adjustments (
        source_root_id TEXT NOT NULL,
        relative_path TEXT NOT NULL,
        rule_id TEXT NOT NULL,
        reason TEXT NOT NULL,
        evidence TEXT NOT NULL,
        before TEXT NOT NULL,
        after TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE derived_signals (
        source_root_id TEXT NOT NULL,
        relative_path TEXT NOT NULL,
        signal TEXT NOT NULL,
        value TEXT NOT NULL,
        rule_version TEXT NOT NULL,
        evidence TEXT,
        effect TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE chunks (
        chunk_pk INTEGER PRIMARY KEY,
        source_root_id TEXT NOT NULL,
        relative_path TEXT NOT NULL,
        ordinal INTEGER NOT NULL,
        heading_path TEXT NOT NULL,
        text TEXT NOT NULL,
        start_line INTEGER NOT NULL,
        end_line INTEGER NOT NULL,
        UNIQUE (source_root_id, relative_path, ordinal)
    )
    """,
    """
    CREATE VIRTUAL TABLE chunks_fts USING fts5(
        text,
        content='chunks',
        content_rowid='chunk_pk',
        tokenize='trigram'
    )
    """,
    """
    CREATE TABLE ingest_errors (
        source_root_id TEXT NOT NULL,
        relative_path TEXT NOT NULL,
        canonical_path TEXT,
        error_kind TEXT NOT NULL CHECK (error_kind IN ({error_kinds})),
        message TEXT NOT NULL,
        ingest_fingerprint TEXT NOT NULL,
        first_seen TEXT NOT NULL,
        last_seen TEXT NOT NULL,
        PRIMARY KEY (source_root_id, relative_path)
    )
    """.format(error_kinds=", ".join(f"'{k}'" for k in ERROR_KINDS)),
)


_DROP_TABLE_STATEMENTS: tuple[str, ...] = (
    "DROP TABLE IF EXISTS chunks_fts",
    "DROP TABLE IF EXISTS chunks",
    "DROP TABLE IF EXISTS ingest_errors",
    "DROP TABLE IF EXISTS derived_signals",
    "DROP TABLE IF EXISTS policy_adjustments",
    "DROP TABLE IF EXISTS documents",
    "DROP TABLE IF EXISTS repos",
    "DROP TABLE IF EXISTS source_roots",
    "DROP TABLE IF EXISTS meta",
)

_DROP_TRIGGER_STATEMENTS: tuple[str, ...] = (
    "DROP TRIGGER IF EXISTS chunks_ai",
    "DROP TRIGGER IF EXISTS chunks_ad",
    "DROP TRIGGER IF EXISTS chunks_au",
)

_CREATE_TRIGGER_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TRIGGER chunks_ai AFTER INSERT ON chunks BEGIN
        INSERT INTO chunks_fts(rowid, text) VALUES (new.chunk_pk, new.text);
    END
    """,
    """
    CREATE TRIGGER chunks_ad AFTER DELETE ON chunks BEGIN
        INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.chunk_pk, old.text);
    END
    """,
    """
    CREATE TRIGGER chunks_au AFTER UPDATE ON chunks BEGIN
        INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.chunk_pk, old.text);
        INSERT INTO chunks_fts(rowid, text) VALUES (new.chunk_pk, new.text);
    END
    """,
)


def create_schema(conn: sqlite3.Connection) -> None:
    """Create every spec 5.2 table, the chunks_fts external-content trigram index and its
    sync triggers, and the single meta row (index_generation=0, last_clean_generation NULL
    -- no clean run has happened yet). Caller is responsible for the transaction.

    Every statement goes through conn.execute() individually (never executescript()) --
    see this module's docstring for why."""
    for stmt in _TABLE_DDL:
        conn.execute(stmt)
    create_fts_triggers(conn)
    conn.execute(
        "INSERT INTO meta (schema_version, index_generation, last_clean_generation, created_at) VALUES (?, 0, NULL, ?)",
        (SCHEMA_VERSION, _now_iso()),
    )


def drop_all(conn: sqlite3.Connection) -> None:
    """Drop every object create_schema() creates, for rebuild() to call immediately before
    create_schema() inside the SAME transaction (older-schema recovery, spec 5.5)."""
    drop_fts_triggers(conn)
    for stmt in _DROP_TABLE_STATEMENTS:
        conn.execute(stmt)


def drop_fts_triggers(conn: sqlite3.Connection) -> None:
    for stmt in _DROP_TRIGGER_STATEMENTS:
        conn.execute(stmt)


def create_fts_triggers(conn: sqlite3.Connection) -> None:
    """spec 5.2's external-content sync contract: chunks never written without these
    triggers active (except during rebuild's drop -> bulk write -> 'rebuild' -> recreate
    window, where writer.py does the FTS 'rebuild' command instead)."""
    for stmt in _CREATE_TRIGGER_STATEMENTS:
        conn.execute(stmt)


def fts_integrity_check(conn: sqlite3.Connection) -> None:
    """Raises (sqlite3.DatabaseError) if chunks_fts has drifted from chunks; does nothing
    on success."""
    conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('integrity-check')")


def read_meta(conn: sqlite3.Connection) -> Mapping[str, str]:
    row = conn.execute(
        "SELECT schema_version, index_generation, last_clean_generation, created_at, "
        "last_reconcile_started_at, last_reconcile_completed_at, last_reconcile_status FROM meta"
    ).fetchone()
    columns = (
        "schema_version", "index_generation", "last_clean_generation", "created_at",
        "last_reconcile_started_at", "last_reconcile_completed_at", "last_reconcile_status",
    )
    return {column: value for column, value in zip(columns, row)}
