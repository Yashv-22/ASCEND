import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from django.conf import settings
from django.db import connections


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


MAX_ARCHIVE_FILES = 1000
MAX_ARCHIVE_FILE_BYTES = 1024 * 1024 * 1024
MAX_ARCHIVE_TOTAL_BYTES = 2 * 1024 * 1024 * 1024


def build_backup(database_path=None):
    source = connections["default"]
    if database_path is None and source.vendor != "sqlite":
        raise RuntimeError("The local backup command currently supports SQLite only.")
    if database_path is None:
        source.ensure_connection()
    else:
        database_path = Path(database_path).resolve()
        if not database_path.is_file():
            raise RuntimeError("The database file to back up does not exist.")
    backup_dir = Path(settings.DATA_DIR) / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    archive_path = backup_dir / f"ascend-backup-{stamp}.zip"
    with tempfile.TemporaryDirectory(dir=backup_dir) as temp_name:
        db_copy = Path(temp_name) / "ascend.sqlite3"
        pending_archive = Path(temp_name) / "backup.zip"
        target = sqlite3.connect(str(db_copy))
        try:
            if database_path is None:
                source.connection.backup(target)
            else:
                file_source = sqlite3.connect(f"file:{quote(database_path.as_posix(), safe='/:')}?mode=ro", uri=True)
                try:
                    file_source.backup(target)
                finally:
                    file_source.close()
        finally:
            target.close()
        verify = sqlite3.connect(str(db_copy))
        try:
            check = verify.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            verify.close()
        if check != "ok":
            raise RuntimeError(f"SQLite integrity check failed: {check}")
        files = {"database/ascend.sqlite3": _sha256(db_copy)}
        manifest = {"format_version": 1, "created_at": datetime.now(timezone.utc).isoformat(), "database_sha256": files["database/ascend.sqlite3"], "reference_documents": []}
        reference_dir = Path(settings.BASE_DIR) / "reference_docs"
        if reference_dir.is_dir():
            for source_pdf in sorted(reference_dir.glob("*.pdf")):
                files[f"reference_docs/{source_pdf.name}"] = _sha256(source_pdf)
                manifest["reference_documents"].append({"filename": source_pdf.name, "sha256": files[f"reference_docs/{source_pdf.name}"]})
        manifest["files"] = files
        with zipfile.ZipFile(pending_archive, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.write(db_copy, "database/ascend.sqlite3")
            for source_pdf in sorted(reference_dir.glob("*.pdf")) if reference_dir.is_dir() else []:
                archive.write(source_pdf, f"reference_docs/{source_pdf.name}")
            archive.writestr("manifest.json", json.dumps(manifest, indent=2))
        with zipfile.ZipFile(pending_archive, "r") as archive:
            if archive.testzip() is not None:
                raise RuntimeError("Backup archive failed its ZIP integrity check.")
            verified_manifest = json.loads(archive.read("manifest.json"))
            archived_database = archive.read("database/ascend.sqlite3")
            if hashlib.sha256(archived_database).hexdigest() != verified_manifest["database_sha256"]:
                raise RuntimeError("Backup database checksum did not match its manifest.")
        os.replace(pending_archive, archive_path)
        return archive_path


def _safe_archive_name(name):
    if not isinstance(name, str) or not name or "\\" in name or "\x00" in name:
        return False
    path = PurePosixPath(name)
    return not path.is_absolute() and all(part not in {"", ".", ".."} for part in path.parts) and ":" not in path.parts[0]


def _validate_manifest(archive):
    try:
        infos = archive.infolist()
    except Exception as exc:
        raise RuntimeError("The backup archive directory is malformed.") from exc
    if not infos or len(infos) > MAX_ARCHIVE_FILES:
        raise RuntimeError("The backup archive has an invalid file count.")
    names = [info.filename for info in infos]
    if len(names) != len(set(names)):
        raise RuntimeError("The backup archive contains duplicate paths.")
    total = 0
    for info in infos:
        if not _safe_archive_name(info.filename) or info.is_dir():
            raise RuntimeError("The backup archive contains an unsafe path.")
        mode = (info.external_attr >> 16) & 0o170000
        if mode == 0o120000:
            raise RuntimeError("Symbolic links are not permitted in a backup archive.")
        if info.file_size < 0 or info.file_size > MAX_ARCHIVE_FILE_BYTES:
            raise RuntimeError("A backup archive member exceeds the size limit.")
        total += info.file_size
        if total > MAX_ARCHIVE_TOTAL_BYTES:
            raise RuntimeError("The backup archive exceeds the total size limit.")
    if names.count("manifest.json") != 1:
        raise RuntimeError("The backup archive must contain one manifest.json file.")
    try:
        if archive.getinfo("manifest.json").file_size > 1024 * 1024:
            raise RuntimeError("The backup manifest exceeds the size limit.")
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
    except (KeyError, UnicodeDecodeError, json.JSONDecodeError, zipfile.BadZipFile) as exc:
        raise RuntimeError("The backup manifest is missing or malformed.") from exc
    if not isinstance(manifest, dict) or manifest.get("format_version") != 1:
        raise RuntimeError("The backup archive format is not supported.")
    files = manifest.get("files")
    if not isinstance(files, dict) or "database/ascend.sqlite3" not in files:
        raise RuntimeError("The manifest does not declare the SQLite database.")
    expected = set(files) | {"manifest.json"}
    if set(names) != expected:
        raise RuntimeError("The manifest file list does not match the archive contents.")
    for name, digest in files.items():
        if not _safe_archive_name(name) or not isinstance(digest, str) or not re_full_sha256(digest):
            raise RuntimeError("The manifest contains an invalid file path or checksum.")
        allowed = name == "database/ascend.sqlite3" or (
            name.startswith("reference_docs/") and len(PurePosixPath(name).parts) == 2 and name.lower().endswith(".pdf")
        )
        if not allowed:
            raise RuntimeError("The manifest declares an unsupported archive path.")
        if _sha256_from_archive(archive, name) != digest:
            raise RuntimeError(f"Checksum validation failed for {name}.")
    if manifest.get("database_sha256") != files["database/ascend.sqlite3"]:
        raise RuntimeError("The database checksum does not match the manifest.")
    references = manifest.get("reference_documents", [])
    if not isinstance(references, list):
        raise RuntimeError("The manifest reference document list is invalid.")
    declared_refs = {name.removeprefix("reference_docs/"): digest for name, digest in files.items() if name.startswith("reference_docs/")}
    manifest_refs = {}
    for reference in references:
        if not isinstance(reference, dict) or not isinstance(reference.get("filename"), str):
            raise RuntimeError("The manifest contains an invalid reference document entry.")
        filename = reference["filename"]
        digest = reference.get("sha256")
        if PurePosixPath(filename).name != filename or not isinstance(digest, str) or not re_full_sha256(digest):
            raise RuntimeError("The manifest contains an unsafe reference document entry.")
        manifest_refs[filename] = digest
    if manifest_refs != declared_refs:
        raise RuntimeError("The reference document manifest does not match the declared file checksums.")
    return manifest


def re_full_sha256(value):
    return len(value) == 64 and all(char in "0123456789abcdefABCDEF" for char in value)


def _sha256_from_archive(archive, name):
    digest = hashlib.sha256()
    with archive.open(name, "r") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_sqlite(path):
    uri = f"file:{quote(Path(path).resolve().as_posix(), safe='/:')}?mode=ro"
    try:
        connection = sqlite3.connect(uri, uri=True)
        try:
            integrity = connection.execute("PRAGMA integrity_check").fetchone()
            if not integrity or integrity[0] != "ok":
                raise RuntimeError("The staged SQLite database failed its integrity check.")
            foreign_key_errors = connection.execute("PRAGMA foreign_key_check").fetchmany(10)
            if foreign_key_errors:
                raise RuntimeError("The staged SQLite database has foreign-key violations.")
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "django_migrations" not in tables:
                raise RuntimeError("The SQLite database does not contain a Django migration history.")
            applied = set(connection.execute("SELECT app, name FROM django_migrations").fetchall())
        finally:
            connection.close()
    except sqlite3.DatabaseError as exc:
        raise RuntimeError("The staged SQLite database is malformed or unreadable.") from exc

    from django.db.migrations.loader import MigrationLoader
    loader = MigrationLoader(None, ignore_no_migrations=True)
    required_apps = {"workspace", "auth", "contenttypes", "sessions"}
    leaves = [key for key in loader.graph.leaf_nodes() if key[0] in required_apps]
    required = set()
    for leaf in leaves:
        required.update(loader.graph.forwards_plan(leaf))
    required = {key for key in required if key[0] in required_apps}
    missing = sorted(required - applied)
    if missing:
        label = ", ".join(f"{app}.{name}" for app, name in missing[:5])
        raise RuntimeError(f"The backup schema is older than this application; missing migration(s): {label}.")


def validate_backup_archive(archive_path, staged_directory):
    """Validate manifest/checksums and extract only the SQLite member to staging."""
    archive_path = Path(archive_path).resolve()
    if not archive_path.is_file():
        raise RuntimeError("The selected backup archive does not exist.")
    staged_database = Path(staged_directory) / "staged.sqlite3"
    try:
        with zipfile.ZipFile(archive_path, "r") as archive:
            if archive.testzip() is not None:
                raise RuntimeError("The backup archive failed its ZIP CRC check.")
            manifest = _validate_manifest(archive)
            digest = hashlib.sha256()
            with archive.open("database/ascend.sqlite3", "r") as source, staged_database.open("wb") as target:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    target.write(chunk)
                    digest.update(chunk)
            if digest.hexdigest() != manifest["database_sha256"]:
                raise RuntimeError("The staged database checksum did not match the manifest.")
    except zipfile.BadZipFile as exc:
        raise RuntimeError("The selected file is not a valid backup ZIP archive.") from exc
    _validate_sqlite(staged_database)
    return staged_database


def restore_backup(archive_path, *, confirm=False, app_stopped=False, target_path=None):
    """Stage, validate, back up and safely replace one local SQLite database."""
    if not confirm or not app_stopped:
        raise RuntimeError("Restore requires explicit confirmation and confirmation that all ASCEND processes are stopped.")
    connection = connections["default"]
    if target_path is None:
        if connection.vendor != "sqlite":
            raise RuntimeError("The local restore command currently supports SQLite only.")
        target = Path(connection.settings_dict["NAME"]).resolve()
        active_connection = True
    else:
        target = Path(target_path).resolve()
        active_connection = target == Path(connection.settings_dict["NAME"]).resolve()
    if not target.is_file():
        raise RuntimeError("The target SQLite database does not exist; restore will not create or replace an unbacked target.")
    target.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    rollback = target.with_name(f"{target.name}.pre-restore-{stamp}")
    backup_path = None
    with tempfile.TemporaryDirectory(prefix=".ascend-restore-", dir=target.parent) as temp_name:
        staged = validate_backup_archive(archive_path, temp_name)
        backup_path = build_backup(database_path=target)

        if active_connection:
            try:
                connection.ensure_connection()
                with connection.cursor() as cursor:
                    result = cursor.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                if result and result[0] != 0:
                    raise RuntimeError("The active database could not be checkpointed. Stop the app and retry restore.")
            except sqlite3.DatabaseError as exc:
                raise RuntimeError("The active database could not be safely coordinated for restore.") from exc
            connections.close_all()

        sidecars = [Path(f"{target}-wal"), Path(f"{target}-shm"), Path(f"{target}-journal")]
        rollback_sidecars = []
        try:
            os.replace(target, rollback)
            for sidecar in sidecars:
                if sidecar.exists():
                    saved_sidecar = rollback.with_name(f"{rollback.name}{sidecar.suffix}")
                    os.replace(sidecar, saved_sidecar)
                    rollback_sidecars.append((saved_sidecar, sidecar))
            os.replace(staged, target)
            _validate_sqlite(target)
        except Exception as exc:
            if target.exists():
                failed = target.with_name(f"{target.name}.failed-restore-{stamp}")
                os.replace(target, failed)
            if rollback.exists():
                os.replace(rollback, target)
            for saved_sidecar, original_sidecar in rollback_sidecars:
                if saved_sidecar.exists():
                    os.replace(saved_sidecar, original_sidecar)
            raise RuntimeError(f"Restore was rolled back; the prior database is at {rollback}.") from exc
    return {"database": target, "pre_restore_backup": backup_path, "rollback_database": rollback}
