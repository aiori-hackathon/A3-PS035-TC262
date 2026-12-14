"""Durable repository adapters (SQLite for local dev, Firestore for hosted) for Resolve runs."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Protocol

from app.resolve.workflow import IncidentMemoryEntry, ResolveRunRecord

MAX_RECORD_BYTES = 500_000


class RepositoryError(RuntimeError):
    """Base persistence error."""


class RunNotFoundError(RepositoryError):
    """Raised when a Resolve run does not exist."""


class ConcurrentUpdateError(RepositoryError):
    """Raised when optimistic concurrency version check fails."""


class StorageLimitError(RepositoryError):
    """Raised when serialized Resolve run exceeds MAX_RECORD_BYTES."""


class ResolveRepository(Protocol):
    """Common persistence interface for SQLite and Firestore adapters."""

    def create_run(self, record: ResolveRunRecord) -> ResolveRunRecord:
        ...

    def get_run(self, run_id: str) -> ResolveRunRecord:
        ...

    def find_by_idempotency_key(self, owner_uid: str, idempotency_key: str) -> ResolveRunRecord | None:
        ...

    def list_runs_for_owner(self, owner_uid: str, *, limit: int = 50) -> list[ResolveRunRecord]:
        ...

    def update_run(self, record: ResolveRunRecord, *, expected_version: int) -> ResolveRunRecord:
        ...

    def save_memory_entry(self, entry: IncidentMemoryEntry) -> IncidentMemoryEntry:
        ...

    def list_trusted_memory(
        self,
        owner_uid: str,
        *,
        include_recorded_replay: bool = False,
        include_synthetic: bool = False,
        limit: int = 25,
    ) -> list[IncidentMemoryEntry]:
        ...


def _serialize_record(record: ResolveRunRecord) -> str:
    payload = record.model_dump_json()
    if len(payload.encode("utf-8")) > MAX_RECORD_BYTES:
        raise StorageLimitError(f"Resolve record exceeds {MAX_RECORD_BYTES} byte limit.")
    return payload


class SQLiteResolveRepository:
    """Durable local SQLite repository requiring no Firebase credentials."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS resolve_runs (
                    run_id TEXT PRIMARY KEY,
                    owner_uid TEXT NOT NULL,
                    assigned_operator_uid TEXT,
                    idempotency_key TEXT,
                    state TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_resolve_owner_idem
                ON resolve_runs (owner_uid, idempotency_key)
                WHERE idempotency_key IS NOT NULL
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS incident_memory (
                    memory_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    owner_uid TEXT NOT NULL,
                    provenance TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )

    def create_run(self, record: ResolveRunRecord) -> ResolveRunRecord:
        payload = _serialize_record(record)
        assigned = record.work_order.assigned_operator_uid if record.work_order else None
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if record.idempotency_key:
                    existing = conn.execute(
                        "SELECT payload_json FROM resolve_runs WHERE owner_uid = ? AND idempotency_key = ?",
                        (record.owner_uid, record.idempotency_key),
                    ).fetchone()
                    if existing is not None:
                        conn.execute("COMMIT")
                        return ResolveRunRecord.model_validate_json(existing["payload_json"])
                conn.execute(
                    """
                    INSERT INTO resolve_runs (
                        run_id, owner_uid, assigned_operator_uid, idempotency_key,
                        state, version, created_at, updated_at, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.run_id,
                        record.owner_uid,
                        assigned,
                        record.idempotency_key,
                        record.state.value,
                        record.version,
                        record.created_at,
                        record.updated_at,
                        payload,
                    ),
                )
                conn.execute("COMMIT")
                return record
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def save_memory_entry(self, entry: IncidentMemoryEntry) -> IncidentMemoryEntry:
        payload = entry.model_dump_json()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO incident_memory (
                    memory_id, run_id, owner_uid, provenance, outcome, created_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.memory_id,
                    entry.run_id,
                    entry.owner_uid,
                    entry.provenance,
                    entry.outcome,
                    entry.created_at,
                    payload,
                ),
            )
        return entry

    def list_trusted_memory(
        self,
        owner_uid: str,
        *,
        include_recorded_replay: bool = False,
        include_synthetic: bool = False,
        confirmed_only: bool = True,
        limit: int = 25,
    ) -> list[IncidentMemoryEntry]:
        allowed = ["live_verified"]
        if include_recorded_replay:
            allowed.append("recorded_replay")
        if include_synthetic:
            allowed.append("synthetic_demo")
        placeholders = ", ".join("?" for _ in allowed)
        outcome_clause = "AND outcome = 'RECOVERY_CONFIRMED'" if confirmed_only else ""
        bounded = max(1, min(100, int(limit)))
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT payload_json FROM incident_memory
                WHERE owner_uid = ? AND provenance IN ({placeholders}) {outcome_clause}
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (owner_uid, *allowed, bounded),
            ).fetchall()
        return [IncidentMemoryEntry.model_validate_json(row["payload_json"]) for row in rows]

    def get_run(self, run_id: str) -> ResolveRunRecord:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM resolve_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        if row is None:
            raise RunNotFoundError(f"Resolve run {run_id!r} was not found.")
        return ResolveRunRecord.model_validate_json(row["payload_json"])

    def find_by_idempotency_key(self, owner_uid: str, idempotency_key: str) -> ResolveRunRecord | None:
        if not idempotency_key:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload_json FROM resolve_runs WHERE owner_uid = ? AND idempotency_key = ?",
                (owner_uid, idempotency_key),
            ).fetchone()
        return ResolveRunRecord.model_validate_json(row["payload_json"]) if row else None

    def list_runs_for_owner(self, owner_uid: str, *, limit: int = 50) -> list[ResolveRunRecord]:
        bounded = max(1, min(100, int(limit)))
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT payload_json FROM resolve_runs
                WHERE owner_uid = ? OR assigned_operator_uid = ?
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (owner_uid, owner_uid, bounded),
            ).fetchall()
        return [ResolveRunRecord.model_validate_json(row["payload_json"]) for row in rows]

    def update_run(self, record: ResolveRunRecord, *, expected_version: int) -> ResolveRunRecord:
        updated = record.model_copy(update={"version": expected_version + 1})
        payload = _serialize_record(updated)
        assigned = updated.work_order.assigned_operator_uid if updated.work_order else None
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cur = conn.execute(
                    """
                    UPDATE resolve_runs
                    SET state = ?, version = ?, updated_at = ?, assigned_operator_uid = ?, payload_json = ?
                    WHERE run_id = ? AND version = ?
                    """,
                    (
                        updated.state.value,
                        updated.version,
                        updated.updated_at,
                        assigned,
                        payload,
                        updated.run_id,
                        expected_version,
                    ),
                )
                if cur.rowcount == 0:
                    exists = conn.execute(
                        "SELECT 1 FROM resolve_runs WHERE run_id = ?", (updated.run_id,)
                    ).fetchone()
                    conn.execute("ROLLBACK")
                    if exists is None:
                        raise RunNotFoundError(f"Resolve run {updated.run_id!r} was not found.")
                    raise ConcurrentUpdateError(
                        f"Concurrent update conflict on {updated.run_id!r} (expected version {expected_version})."
                    )
                conn.execute("COMMIT")
                return updated
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def save_memory_entry(self, entry: IncidentMemoryEntry) -> IncidentMemoryEntry:
        payload = entry.model_dump_json()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO incident_memory (
                    memory_id, run_id, owner_uid, provenance, outcome, created_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.memory_id,
                    entry.run_id,
                    entry.owner_uid,
                    entry.provenance,
                    entry.outcome,
                    entry.created_at,
                    payload,
                ),
            )
        return entry

    def list_trusted_memory(
        self,
        owner_uid: str,
        *,
        include_recorded_replay: bool = False,
        include_synthetic: bool = False,
        confirmed_only: bool = True,
        limit: int = 25,
    ) -> list[IncidentMemoryEntry]:
        allowed = ["live_verified"]
        if include_recorded_replay:
            allowed.append("recorded_replay")
        if include_synthetic:
            allowed.append("synthetic_demo")
        placeholders = ", ".join("?" for _ in allowed)
        outcome_clause = "AND outcome = 'RECOVERY_CONFIRMED'" if confirmed_only else ""
        bounded = max(1, min(100, int(limit)))
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT payload_json FROM incident_memory
                WHERE owner_uid = ? AND provenance IN ({placeholders}) {outcome_clause}
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (owner_uid, *allowed, bounded),
            ).fetchall()
        return [IncidentMemoryEntry.model_validate_json(row["payload_json"]) for row in rows]


class FirestoreResolveRepository:
    """Hosted Firestore repository using transactional optimistic concurrency."""

    def _client(self):
        from firebase_admin import firestore
        from app.api.security import firebase_app

        return firestore.client(app=firebase_app())

    def _collection(self):
        return self._client().collection("_netscope_private").document("resolve_runs").collection("items")

    def create_run(self, record: ResolveRunRecord) -> ResolveRunRecord:
        payload = _serialize_record(record)
        if record.idempotency_key:
            existing = self.find_by_idempotency_key(record.owner_uid, record.idempotency_key)
            if existing is not None:
                return existing
        doc_ref = self._collection().document(record.run_id)
        doc_ref.set({
            "run_id": record.run_id,
            "owner_uid": record.owner_uid,
            "assigned_operator_uid": record.work_order.assigned_operator_uid if record.work_order else None,
            "idempotency_key": record.idempotency_key,
            "state": record.state.value,
            "version": record.version,
            "created_at": record.created_at,
            "updated_at": record.updated_at,
            "payload_json": payload,
        }, timeout=8)
        return record

    def get_run(self, run_id: str) -> ResolveRunRecord:
        snap = self._collection().document(run_id).get(timeout=8)
        if not snap.exists:
            raise RunNotFoundError(f"Resolve run {run_id!r} was not found.")
        return ResolveRunRecord.model_validate_json(snap.to_dict()["payload_json"])

    def find_by_idempotency_key(self, owner_uid: str, idempotency_key: str) -> ResolveRunRecord | None:
        if not idempotency_key:
            return None
        snaps = (
            self._collection()
            .where("owner_uid", "==", owner_uid)
            .where("idempotency_key", "==", idempotency_key)
            .limit(1)
            .get(timeout=8)
        )
        for snap in snaps:
            return ResolveRunRecord.model_validate_json(snap.to_dict()["payload_json"])
        return None

    def list_runs_for_owner(self, owner_uid: str, *, limit: int = 50) -> list[ResolveRunRecord]:
        bounded = max(1, min(100, int(limit)))
        owner_snaps = (
            self._collection()
            .where("owner_uid", "==", owner_uid)
            .limit(bounded)
            .get(timeout=8)
        )
        op_snaps = (
            self._collection()
            .where("assigned_operator_uid", "==", owner_uid)
            .limit(bounded)
            .get(timeout=8)
        )
        by_id: dict[str, ResolveRunRecord] = {}
        for snap in [*owner_snaps, *op_snaps]:
            rec = ResolveRunRecord.model_validate_json(snap.to_dict()["payload_json"])
            by_id[rec.run_id] = rec
        records = list(by_id.values())
        records.sort(key=lambda r: r.updated_at, reverse=True)
        return records[:bounded]

    def update_run(self, record: ResolveRunRecord, *, expected_version: int) -> ResolveRunRecord:
        from firebase_admin import firestore

        updated = record.model_copy(update={"version": expected_version + 1})
        payload = _serialize_record(updated)
        doc_ref = self._collection().document(updated.run_id)
        transaction = self._client().transaction()

        @firestore.transactional
        def _txn(txn):
            snap = doc_ref.get(transaction=txn, timeout=8)
            if not snap.exists:
                raise RunNotFoundError(f"Resolve run {updated.run_id!r} was not found.")
            current_version = snap.to_dict().get("version")
            if current_version != expected_version:
                raise ConcurrentUpdateError(
                    f"Concurrent update conflict on {updated.run_id!r} (expected version {expected_version})."
                )
            txn.update(doc_ref, {
                "state": updated.state.value,
                "version": updated.version,
                "updated_at": updated.updated_at,
                "assigned_operator_uid": updated.work_order.assigned_operator_uid if updated.work_order else None,
                "payload_json": payload,
            })

        _txn(transaction)
        return updated

    def _memory_collection(self):
        return self._client().collection("_netscope_private").document("resolve_memory").collection("items")

    def save_memory_entry(self, entry: IncidentMemoryEntry) -> IncidentMemoryEntry:
        self._memory_collection().document(entry.memory_id).set(
            {
                "memory_id": entry.memory_id,
                "run_id": entry.run_id,
                "owner_uid": entry.owner_uid,
                "provenance": entry.provenance,
                "outcome": entry.outcome,
                "created_at": entry.created_at,
                "payload_json": entry.model_dump_json(),
            },
            timeout=8,
        )
        return entry

    def list_trusted_memory(
        self,
        owner_uid: str,
        *,
        include_recorded_replay: bool = False,
        include_synthetic: bool = False,
        confirmed_only: bool = True,
        limit: int = 25,
    ) -> list[IncidentMemoryEntry]:
        allowed = {"live_verified"}
        if include_recorded_replay:
            allowed.add("recorded_replay")
        if include_synthetic:
            allowed.add("synthetic_demo")
        bounded = max(1, min(100, int(limit)))
        snaps = self._memory_collection().where("owner_uid", "==", owner_uid).limit(bounded * 2).get(timeout=8)
        entries = []
        for snap in snaps:
            item = IncidentMemoryEntry.model_validate_json(snap.to_dict()["payload_json"])
            if item.provenance in allowed and (not confirmed_only or item.outcome == "RECOVERY_CONFIRMED"):
                entries.append(item)
        entries.sort(key=lambda e: e.created_at, reverse=True)
        return entries[:bounded]


def get_resolve_repository() -> ResolveRepository:
    """Return Firestore repository in firestore mode, otherwise local SQLite."""
    if os.environ.get("NETSCOPE_TELEMETRY_STORAGE") == "firestore":
        return FirestoreResolveRepository()
    explicit_db = os.environ.get("NETSCOPE_RESOLVE_DB_PATH")
    if explicit_db:
        return SQLiteResolveRepository(explicit_db)
    telemetry_dir = os.environ.get("NETSCOPE_TELEMETRY_DIR")
    if telemetry_dir:
        return SQLiteResolveRepository(Path(telemetry_dir) / "resolve_runs.db")
    raise RepositoryError("Resolve storage is not configured (set NETSCOPE_RESOLVE_DB_PATH or NETSCOPE_TELEMETRY_DIR).")
