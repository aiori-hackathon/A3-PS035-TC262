"""Authenticated Flask Blueprint for NETSCOPE Resolve incident & advisory workflows."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from flask import Blueprint, g, jsonify, request

from app.api.live import build_live_response, read_json
from app.api.security import values as env_uid_values
from app.resolve.adapter import (
    SUPPORTED_DEMO_SCENARIOS,
    load_demo_scenario_context,
    normalize_snapshot_to_context,
)
from app.resolve.schemas import InvestigationContext
from app.resolve.service_impact import run_resolve_pipeline
from app.resolve.store import (
    ConcurrentUpdateError,
    RepositoryError,
    RunNotFoundError,
    StorageLimitError,
    get_resolve_repository,
)
from app.resolve.verification import verify_recovery
from app.resolve.verification_fixtures import (
    SIMULATED_FIXTURE_IDS,
    SIMULATED_VERIFICATION_FIXTURES,
    load_simulated_recovery_context,
)
from app.resolve.workflow import (
    AuditEvent,
    EngineerDecisionRecord,
    IncidentMemoryEntry,
    IncidentState,
    InvalidStateTransitionError,
    OperatorWorkOrder,
    ResolveRunRecord,
    assert_valid_transition,
    new_server_id,
    utc_now_iso,
)

resolve_bp = Blueprint("resolve_bp", __name__)
MAX_REQUEST_BYTES = 64_000
_IDEMPOTENCY_GUARD = threading.Lock()
_INFLIGHT_KEYS: dict[tuple[str, str], threading.Lock] = {}


def _inflight_lock(uid: str, key: str) -> threading.Lock:
    with _IDEMPOTENCY_GUARD:
        lock = _INFLIGHT_KEYS.get((uid, key))
        if lock is None:
            lock = threading.Lock()
            _INFLIGHT_KEYS[(uid, key)] = lock
        return lock


def _parse_json_body() -> dict[str, Any]:
    raw = request.stream.read(MAX_REQUEST_BYTES + 1)
    if len(raw) > MAX_REQUEST_BYTES:
        raise ValueError("Request body exceeds size limit.")
    if not raw.strip():
        return {}
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Request body must be a JSON object.")
    return data


def _authorized_operator_uids() -> set[str]:
    explicit = env_uid_values("NETSCOPE_OPERATOR_UIDS")
    return explicit if explicit else env_uid_values("NETSCOPE_LIVE_UIDS")


def _summarize_live_link_observations(raw_snapshot: dict[str, Any], live_resp: dict[str, Any]) -> dict[str, Any]:
    """Attach summarized per-link interface/BGP health from trusted raw telemetry without exposing raw stdout."""
    from app.topology import load_topology

    topo = raw_snapshot.get("topology") or load_topology()
    routers_by_id = {
        str(r.get("router", "")).lower(): r
        for r in (raw_snapshot.get("routers") or [])
        if isinstance(r, dict)
    }

    if_states: dict[tuple[str, str], str] = {}
    bgp_peers: dict[tuple[str, str], int | None] = {}
    for rid, rdata in routers_by_id.items():
        if_out = (rdata.get("interface_state") or {})
        if if_out.get("success") and isinstance(if_out.get("output"), str):
            for line in if_out["output"].splitlines():
                fields = line.split()
                if len(fields) >= 2:
                    if_states[(rid, fields[0].split("@", 1)[0])] = fields[1].upper()
        bgp_out = (rdata.get("bgp") or {})
        if bgp_out.get("success") and isinstance(bgp_out.get("output"), str):
            for line in bgp_out["output"].splitlines():
                cols = line.split()
                if len(cols) >= 10 and cols[1].isdigit() and cols[2].isdigit():
                    bgp_peers[(rid, cols[0])] = int(cols[9]) if cols[9].isdigit() else None

    link_cfg_by_id = {l["id"]: l for l in topo.get("links", [])}
    enriched_links = []
    for link in (live_resp.get("topology") or {}).get("links", []):
        cfg = link_cfg_by_id.get(link.get("id"))
        if not cfg:
            enriched_links.append(link)
            continue
        a_if = if_states.get((cfg["a"], cfg["a_endpoint"]["interface"]))
        b_if = if_states.get((cfg["b"], cfg["b_endpoint"]["interface"]))
        a_pfx = bgp_peers.get((cfg["a"], cfg["b_endpoint"]["address"]))
        b_pfx = bgp_peers.get((cfg["b"], cfg["a_endpoint"]["address"]))

        extra: dict[str, Any] = {}
        if a_if == "UP" and b_if == "UP":
            extra["interface_ok"] = True
            extra["interface_state"] = "up"
        if a_pfx is not None and b_pfx is not None:
            extra["bgp_established"] = True
            extra["bgp_status"] = "established"
            extra["prefixes_received"] = min(a_pfx, b_pfx)
        enriched_links.append({**link, **extra})

    return {**live_resp, "topology": {**(live_resp.get("topology") or {}), "links": enriched_links}}


def _load_live_context():
    from app.api.main import build_diagnosis

    if os.environ.get("NETSCOPE_TELEMETRY_STORAGE") == "firestore":
        from app.api.telemetry_store import load_live_state

        data, incidents, history = load_live_state()
        if data is None:
            raise FileNotFoundError("No live telemetry snapshot has been collected.")
        live_resp = build_live_response(data, build_diagnosis(data), incidents, history=history)
        return normalize_snapshot_to_context(_summarize_live_link_observations(data, live_resp))

    directory = os.environ.get("NETSCOPE_TELEMETRY_DIR")
    if not directory:
        raise RuntimeError("Live telemetry storage is not configured.")
    paths = sorted(Path(directory).glob("telemetry_*.json"))
    if not paths:
        raise FileNotFoundError("No live telemetry snapshot has been collected.")
    data = read_json(paths[-1])
    incident_path = Path(directory) / "incident_history.json"
    incidents = read_json(incident_path) if incident_path.exists() else []
    live_resp = build_live_response(data, build_diagnosis(data), incidents)
    return normalize_snapshot_to_context(_summarize_live_link_observations(data, live_resp))


def _initial_state_from_pipeline(pipeline_result: dict[str, Any]) -> IncidentState:
    investigation = pipeline_result["investigation"]
    proposal = pipeline_result.get("proposal")
    abstention_status = pipeline_result.get("abstention_status")
    if abstention_status == "abstained_no_fault":
        return IncidentState.NO_FAULT_DETECTED
    if investigation.abstained or proposal is None:
        return IncidentState.NEEDS_EVIDENCE
    return IncidentState.PROPOSAL_READY


def _serialize_model(obj: Any) -> Any:
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    return obj


def _serialize_service_impact(impact: dict[str, Any]) -> dict[str, Any]:
    return {
        **impact,
        "service_dependencies": [_serialize_model(d) for d in impact.get("service_dependencies", [])],
        "service_impacts": [_serialize_model(s) for s in impact.get("service_impacts", [])],
    }


def _serialize_telemetry(telemetry_map: dict[str, Any]) -> dict[str, Any]:
    return {
        "investigation": _serialize_model(telemetry_map.get("investigation")),
        "remediation": _serialize_model(telemetry_map.get("remediation")),
        "budget": telemetry_map.get("budget", {}),
    }


@resolve_bp.get("/api/resolve/fixtures")
def list_fixtures():
    return jsonify({
        "fixtures": [
            {"id": scenario_id, "source": "demo", "simulated": True}
            for scenario_id in SUPPORTED_DEMO_SCENARIOS
        ]
    })


@resolve_bp.get("/api/resolve/verification-fixtures")
def list_verification_fixtures():
    return jsonify({"fixtures": list(SIMULATED_VERIFICATION_FIXTURES)})


@resolve_bp.get("/api/resolve/memory")
def list_incident_memory():
    uid = getattr(g, "netscope_uid", None)
    if not uid:
        return jsonify(error="Authentication is required."), 401
    include_replay = request.args.get("include_recorded_replay") == "true"
    include_synthetic = request.args.get("include_synthetic") == "true"
    try:
        repo = get_resolve_repository()
        entries = repo.list_trusted_memory(
            uid,
            include_recorded_replay=include_replay,
            include_synthetic=include_synthetic,
        )
        return jsonify({"memory": [e.model_dump() for e in entries]})
    except RepositoryError:
        return jsonify(error="Resolve storage is unavailable."), 503


@resolve_bp.post("/api/resolve/runs")
def create_resolve_run():
    uid = getattr(g, "netscope_uid", None)
    if not uid:
        return jsonify(error="Authentication is required."), 401

    try:
        body = _parse_json_body()
    except (ValueError, UnicodeDecodeError) as exc:
        return jsonify(error=str(exc)), 400

    source = body.get("source")
    scenario_id = body.get("scenario_id")
    idempotency_key = body.get("idempotency_key")
    expected_observation_timestamp = body.get("expected_observation_timestamp")
    if idempotency_key is not None and (not isinstance(idempotency_key, str) or len(idempotency_key) > 128):
        return jsonify(error="Invalid idempotency_key."), 400

    try:
        repo = get_resolve_repository()
    except RepositoryError:
        return jsonify(error="Resolve storage is unavailable."), 503

    def _create_or_reuse():
        if idempotency_key:
            existing = repo.find_by_idempotency_key(uid, idempotency_key)
            if existing is not None:
                return existing, 200

        if source == "demo":
            if not isinstance(scenario_id, str) or scenario_id not in SUPPORTED_DEMO_SCENARIOS:
                return {"error": "Choose a valid recorded scenario_id."}, 400
            context = load_demo_scenario_context(scenario_id)
        elif source == "live":
            context = _load_live_context()
            if (
                isinstance(expected_observation_timestamp, str)
                and expected_observation_timestamp.strip()
                and context.observation_timestamp != expected_observation_timestamp.strip()
            ):
                return {
                    "error": "The captured live snapshot is no longer current. Refresh the investigation before running AI analysis.",
                    "code": "SNAPSHOT_MISMATCH",
                    "expected_observation_timestamp": expected_observation_timestamp.strip(),
                    "actual_observation_timestamp": context.observation_timestamp,
                }, 409
        else:
            return {"error": "Unsupported source; expected 'demo' or 'live'."}, 400

        pipeline = run_resolve_pipeline(context=context)
        target_state = _initial_state_from_pipeline(pipeline)
        now = utc_now_iso()
        run_id = new_server_id("RES")

        record = ResolveRunRecord(
            run_id=run_id,
            owner_uid=uid,
            state=target_state,
            snapshot_id=context.snapshot_id,
            observation_timestamp=context.observation_timestamp,
            topology_version=context.topology_version,
            source_mode=context.source_mode,
            scenario_id=context.scenario_id,
            proposal_revision=1,
            idempotency_key=idempotency_key,
            context_snapshot=context.model_dump(),
            deterministic_baseline=pipeline.get("deterministic_baseline", {}),
            investigation=_serialize_model(pipeline["investigation"]),
            proposal=_serialize_model(pipeline.get("proposal")),
            service_impact=_serialize_service_impact(pipeline["service_impact"]),
            what_if_assessment=_serialize_model(pipeline["what_if_assessment"]),
            provider_telemetry=_serialize_telemetry(pipeline.get("provider_telemetry", {})),
            decisions=[],
            work_order=None,
            audit_trail=[
                AuditEvent(
                    event_id=new_server_id("AUD"),
                    timestamp=now,
                    actor_uid=uid,
                    action="investigation_created",
                    from_state=IncidentState.INVESTIGATING,
                    to_state=target_state,
                    details=f"Created Resolve run from {context.source_mode} ({context.snapshot_id}).",
                )
            ],
            created_at=now,
            updated_at=now,
            version=1,
        )
        stored = repo.create_run(record)
        return stored, 201

    try:
        if idempotency_key:
            with _inflight_lock(uid, idempotency_key):
                result, status_code = _create_or_reuse()
        else:
            result, status_code = _create_or_reuse()
        if isinstance(result, dict):
            return jsonify(result), status_code
        return jsonify(result.model_dump()), status_code
    except FileNotFoundError:
        return jsonify(error="No live telemetry snapshot is available."), 404
    except StorageLimitError:
        return jsonify(error="Resolve record exceeds storage limit."), 413
    except RepositoryError:
        return jsonify(error="Resolve storage is unavailable."), 503
    except Exception:
        return jsonify(error="Telemetry context could not be loaded."), 503


@resolve_bp.get("/api/resolve/runs")
def list_resolve_runs():
    uid = getattr(g, "netscope_uid", None)
    if not uid:
        return jsonify(error="Authentication is required."), 401
    role_filter = request.args.get("role")
    try:
        repo = get_resolve_repository()
        runs = repo.list_runs_for_owner(uid)
        serialized = []
        for r in runs:
            assigned_uid = r.work_order.assigned_operator_uid if r.work_order else None
            user_role = "owner" if r.owner_uid == uid else "assigned_operator"
            if role_filter == "assigned" and assigned_uid != uid:
                continue
            serialized.append({**r.model_dump(), "role_for_user": user_role})
        return jsonify({"runs": serialized})
    except RepositoryError:
        return jsonify(error="Resolve storage is unavailable."), 503


@resolve_bp.get("/api/resolve/runs/<run_id>")
def get_resolve_run(run_id: str):
    uid = getattr(g, "netscope_uid", None)
    if not uid:
        return jsonify(error="Authentication is required."), 401
    try:
        repo = get_resolve_repository()
        record = repo.get_run(run_id)
    except RunNotFoundError:
        return jsonify(error="Resolve run not found."), 404
    except RepositoryError:
        return jsonify(error="Resolve storage is unavailable."), 503

    assigned_uid = record.work_order.assigned_operator_uid if record.work_order else None
    if record.owner_uid != uid and assigned_uid != uid:
        return jsonify(error="You are not authorized to access this Resolve run."), 403
    return jsonify(record.model_dump())


@resolve_bp.post("/api/resolve/runs/<run_id>/decision")
def decide_resolve_run(run_id: str):
    uid = getattr(g, "netscope_uid", None)
    if not uid:
        return jsonify(error="Authentication is required."), 401

    try:
        body = _parse_json_body()
    except (ValueError, UnicodeDecodeError) as exc:
        return jsonify(error=str(exc)), 400

    decision = body.get("decision")
    proposal_revision = body.get("proposal_revision")
    notes = str(body.get("notes") or "")[:1000]
    if decision not in {"approved", "rejected", "request_investigation"}:
        return jsonify(error="Invalid decision; expected approved, rejected, or request_investigation."), 400
    if not isinstance(proposal_revision, int) or proposal_revision < 1:
        return jsonify(error="Valid integer proposal_revision is required."), 400

    try:
        repo = get_resolve_repository()
        record = repo.get_run(run_id)
    except RunNotFoundError:
        return jsonify(error="Resolve run not found."), 404
    except RepositoryError:
        return jsonify(error="Resolve storage is unavailable."), 503

    if record.owner_uid != uid:
        return jsonify(error="Only the incident owner can submit an engineer decision."), 403
    if record.proposal is None:
        return jsonify(error="No remediation proposal exists for this run."), 409
    if proposal_revision != record.proposal_revision:
        return jsonify(error="Stale proposal_revision; reload the latest proposal before deciding."), 409

    target_map = {
        "approved": IncidentState.APPROVED,
        "rejected": IncidentState.REJECTED,
        "request_investigation": IncidentState.INVESTIGATING,
    }
    target_state = target_map[decision]
    try:
        assert_valid_transition(record.state, target_state)
    except InvalidStateTransitionError as exc:
        return jsonify(error=str(exc)), 409

    now = utc_now_iso()
    decision_record = EngineerDecisionRecord(
        decision_id=new_server_id("DEC"),
        decision=decision,
        actor_uid=uid,
        proposal_revision=record.proposal_revision,
        snapshot_id=record.snapshot_id,
        decided_at=now,
        notes=notes,
    )
    next_revision = record.proposal_revision + 1 if decision == "request_investigation" else record.proposal_revision
    update_fields: dict[str, Any] = {
        "state": target_state,
        "proposal_revision": next_revision,
        "decisions": [*record.decisions, decision_record],
        "audit_trail": [
            *record.audit_trail,
            AuditEvent(
                event_id=new_server_id("AUD"),
                timestamp=now,
                actor_uid=uid,
                action=f"engineer_{decision}",
                from_state=record.state,
                to_state=target_state,
                details=f"Bound to revision {record.proposal_revision}, snapshot {record.snapshot_id}.",
            ),
        ],
        "updated_at": now,
    }
    if decision == "request_investigation":
        if record.context_snapshot:
            ctx = InvestigationContext.model_validate(record.context_snapshot)
        elif record.source_mode == "recorded_demo" and record.scenario_id in SUPPORTED_DEMO_SCENARIOS:
            ctx = load_demo_scenario_context(record.scenario_id)
        else:
            return jsonify(error="Persisted context snapshot unavailable for reinvestigation."), 409
        new_pipeline = run_resolve_pipeline(context=ctx)
        final_state = _initial_state_from_pipeline(new_pipeline)
        done_now = utc_now_iso()
        update_fields.update({
            "state": final_state,
            "deterministic_baseline": new_pipeline.get("deterministic_baseline", {}),
            "investigation": _serialize_model(new_pipeline["investigation"]),
            "proposal": _serialize_model(new_pipeline.get("proposal")),
            "service_impact": _serialize_service_impact(new_pipeline["service_impact"]),
            "what_if_assessment": _serialize_model(new_pipeline["what_if_assessment"]),
            "provider_telemetry": _serialize_telemetry(new_pipeline.get("provider_telemetry", {})),
            "audit_trail": [
                *update_fields["audit_trail"],
                AuditEvent(
                    event_id=new_server_id("AUD"),
                    timestamp=done_now,
                    actor_uid=uid,
                    action="reinvestigation_completed",
                    from_state=IncidentState.INVESTIGATING,
                    to_state=final_state,
                    details=f"Generated proposal revision {next_revision}.",
                ),
            ],
            "updated_at": done_now,
        })

    updated = record.model_copy(update=update_fields)
    try:
        saved = repo.update_run(updated, expected_version=record.version)
        return jsonify(saved.model_dump())
    except ConcurrentUpdateError:
        return jsonify(error="Concurrent update detected; retry with latest state."), 409
    except RepositoryError:
        return jsonify(error="Resolve storage is unavailable."), 503


@resolve_bp.post("/api/resolve/runs/<run_id>/assign")
def assign_operator_task(run_id: str):
    uid = getattr(g, "netscope_uid", None)
    if not uid:
        return jsonify(error="Authentication is required."), 401

    try:
        body = _parse_json_body()
    except (ValueError, UnicodeDecodeError) as exc:
        return jsonify(error=str(exc)), 400

    operator_uid = body.get("operator_uid")
    if not isinstance(operator_uid, str) or not operator_uid.strip():
        return jsonify(error="operator_uid is required."), 400
    operator_uid = operator_uid.strip()
    if operator_uid not in _authorized_operator_uids():
        return jsonify(error="Assigned operator_uid is not an authorized operator."), 403

    try:
        repo = get_resolve_repository()
        record = repo.get_run(run_id)
    except RunNotFoundError:
        return jsonify(error="Resolve run not found."), 404
    except RepositoryError:
        return jsonify(error="Resolve storage is unavailable."), 503

    if record.owner_uid != uid:
        return jsonify(error="Only the incident owner can assign an operator."), 403

    proposal_obj = record.proposal or {}
    if proposal_obj.get("status") == "proposed" and record.state != IncidentState.APPROVED:
        return jsonify(
            error="Engineer approval is required before assigning a corrective intervention task."
        ), 409

    try:
        assert_valid_transition(record.state, IncidentState.AWAITING_OPERATOR)
    except InvalidStateTransitionError as exc:
        return jsonify(error=str(exc)), 409

    affected_target = str(
        proposal_obj.get("target_interface_or_peer")
        or record.investigation.get("primary_hypothesis_link")
        or "unspecified_target"
    )
    evidence_ids = list(proposal_obj.get("cited_evidence_ids") or record.investigation.get("cited_evidence_ids") or [])
    impacts = [
        f"{item.get('service_id')}: {item.get('state')}"
        for item in (record.service_impact.get("service_impacts") or [])
    ]
    inspection_reqs = list(proposal_obj.get("recommended_steps") or ["Inspect target link and verify status."])
    now = utc_now_iso()

    work_order = OperatorWorkOrder(
        task_id=new_server_id("TSK"),
        run_id=record.run_id,
        affected_target=affected_target,
        supporting_evidence_ids=evidence_ids,
        potential_service_impact=impacts,
        inspection_requirements=inspection_reqs,
        assigned_operator_uid=operator_uid,
        assigned_by_uid=uid,
        status="OPEN",
        created_at=now,
        updated_at=now,
        completion_notes="",
    )
    updated = record.model_copy(
        update={
            "state": IncidentState.AWAITING_OPERATOR,
            "work_order": work_order,
            "audit_trail": [
                *record.audit_trail,
                AuditEvent(
                    event_id=new_server_id("AUD"),
                    timestamp=now,
                    actor_uid=uid,
                    action="operator_assigned",
                    from_state=record.state,
                    to_state=IncidentState.AWAITING_OPERATOR,
                    details=f"Assigned work order {work_order.task_id} to {operator_uid}.",
                ),
            ],
            "updated_at": now,
        }
    )
    try:
        saved = repo.update_run(updated, expected_version=record.version)
        return jsonify(saved.model_dump())
    except ConcurrentUpdateError:
        return jsonify(error="Concurrent update detected; retry with latest state."), 409
    except RepositoryError:
        return jsonify(error="Resolve storage is unavailable."), 503


@resolve_bp.post("/api/resolve/runs/<run_id>/intervention")
def record_operator_intervention(run_id: str):
    uid = getattr(g, "netscope_uid", None)
    if not uid:
        return jsonify(error="Authentication is required."), 401

    try:
        body = _parse_json_body()
    except (ValueError, UnicodeDecodeError) as exc:
        return jsonify(error=str(exc)), 400

    completion_notes = str(body.get("completion_notes") or "").strip()[:1500]
    if not completion_notes:
        return jsonify(error="completion_notes are required when recording manual intervention."), 400

    try:
        repo = get_resolve_repository()
        record = repo.get_run(run_id)
    except RunNotFoundError:
        return jsonify(error="Resolve run not found."), 404
    except RepositoryError:
        return jsonify(error="Resolve storage is unavailable."), 503

    if record.work_order is None:
        return jsonify(error="No operator work order exists for this run."), 409
    if uid not in {record.work_order.assigned_operator_uid, record.owner_uid}:
        return jsonify(error="Only the assigned operator or owner can record intervention."), 403

    try:
        assert_valid_transition(record.state, IncidentState.AWAITING_VERIFICATION)
    except InvalidStateTransitionError as exc:
        return jsonify(error=str(exc)), 409

    now = utc_now_iso()
    completed_order = record.work_order.model_copy(
        update={
            "status": "COMPLETED",
            "completion_notes": completion_notes,
            "updated_at": now,
        }
    )
    updated = record.model_copy(
        update={
            "state": IncidentState.AWAITING_VERIFICATION,
            "work_order": completed_order,
            "audit_trail": [
                *record.audit_trail,
                AuditEvent(
                    event_id=new_server_id("AUD"),
                    timestamp=now,
                    actor_uid=uid,
                    action="operator_intervention_recorded",
                    from_state=record.state,
                    to_state=IncidentState.AWAITING_VERIFICATION,
                    details=f"Work order {completed_order.task_id} completed; awaiting fresh recovery verification.",
                ),
            ],
            "updated_at": now,
        }
    )
    try:
        saved = repo.update_run(updated, expected_version=record.version)
        return jsonify(saved.model_dump())
    except ConcurrentUpdateError:
        return jsonify(error="Concurrent update detected; retry with latest state."), 409
    except RepositoryError:
        return jsonify(error="Resolve storage is unavailable."), 503


@resolve_bp.post("/api/resolve/runs/<run_id>/verify")
def verify_resolve_run(run_id: str):
    uid = getattr(g, "netscope_uid", None)
    if not uid:
        return jsonify(error="Authentication is required."), 401

    try:
        body = _parse_json_body()
    except (ValueError, UnicodeDecodeError) as exc:
        return jsonify(error=str(exc)), 400

    mode = body.get("mode")
    fixture_id = body.get("fixture_id")
    proposal_revision = body.get("proposal_revision")

    try:
        repo = get_resolve_repository()
        record = repo.get_run(run_id)
    except RunNotFoundError:
        return jsonify(error="Resolve run not found."), 404
    except RepositoryError:
        return jsonify(error="Resolve storage is unavailable."), 503

    assigned_uid = record.work_order.assigned_operator_uid if record.work_order else None
    if uid not in {record.owner_uid, assigned_uid}:
        return jsonify(error="You are not authorized to verify this Resolve run."), 403

    if record.state != IncidentState.AWAITING_VERIFICATION:
        return jsonify(
            error=f"Verification is only permitted in AWAITING_VERIFICATION state (current: {record.state.value})."
        ), 409

    if proposal_revision is not None and proposal_revision != record.proposal_revision:
        return jsonify(error="Stale proposal_revision; reload the latest run before verifying."), 409

    if record.source_mode == "live_snapshot":
        if mode != "live" or fixture_id:
            return jsonify(
                error="Live incidents require fresh live telemetry verification; simulated fixtures are rejected."
            ), 400
        try:
            post_context = _load_live_context()
        except FileNotFoundError:
            return jsonify(error="No live telemetry snapshot is available for verification."), 404
        except Exception:
            return jsonify(error="Live telemetry could not be loaded for verification."), 503
        verification_mode = "LIVE_VERIFICATION"
        provenance = "live_verified"
    else:
        if mode == "live":
            return jsonify(error="Recorded demo runs cannot use live verification mode."), 400
        if not isinstance(fixture_id, str) or fixture_id not in SIMULATED_FIXTURE_IDS:
            return jsonify(error="Choose a valid simulated recovery fixture_id."), 400
        intervention_ts = record.work_order.updated_at if record.work_order else record.updated_at
        target_link = (record.proposal or {}).get("target_interface_or_peer") or (record.investigation or {}).get("primary_hypothesis_link")
        post_context = load_simulated_recovery_context(
            fixture_id,
            intervention_timestamp=intervention_ts,
            target_link=target_link,
        )
        verification_mode = "SIMULATED_VERIFICATION"
        provenance = "synthetic_demo"

    verification = verify_recovery(
        record,
        post_context,
        verification_mode=verification_mode,
    )
    target_state = verification.recommended_state
    if target_state != record.state:
        try:
            assert_valid_transition(record.state, target_state)
        except InvalidStateTransitionError as exc:
            return jsonify(error=str(exc)), 409

    now = utc_now_iso()
    updated = record.model_copy(
        update={
            "state": target_state,
            "verification_result": verification.model_dump(),
            "advisory_rollback_guidance": verification.advisory_rollback_guidance,
            "audit_trail": [
                *record.audit_trail,
                AuditEvent(
                    event_id=new_server_id("AUD"),
                    timestamp=now,
                    actor_uid=uid,
                    action=f"verification_{verification.outcome.lower()}",
                    from_state=record.state,
                    to_state=target_state,
                    details=f"{verification.explicit_label}: {verification.summary}",
                ),
            ],
            "updated_at": now,
        }
    )

    try:
        saved = repo.update_run(updated, expected_version=record.version)
        proposal_obj = record.proposal or {}
        memory_entry = IncidentMemoryEntry(
            memory_id=new_server_id("MEM"),
            run_id=record.run_id,
            owner_uid=record.owner_uid,
            scenario_id=record.scenario_id,
            fault_category=str(proposal_obj.get("fault_category") or "unknown"),
            target_link=proposal_obj.get("target_interface_or_peer"),
            outcome=verification.outcome,
            verification_mode=verification.verification_mode,
            provenance=provenance,
            verified_recommendation=(
                "; ".join(proposal_obj.get("recommended_steps") or [])[:1000]
                if verification.outcome == "RECOVERY_CONFIRMED"
                else None
            ),
            operator_feedback=(record.work_order.completion_notes if record.work_order else ""),
            created_at=now,
        )
        repo.save_memory_entry(memory_entry)
        return jsonify(saved.model_dump())
    except ConcurrentUpdateError:
        return jsonify(error="Duplicate or concurrent verification detected; reload latest state."), 409
    except RepositoryError:
        return jsonify(error="Resolve storage is unavailable."), 503
