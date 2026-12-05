"""Load, normalize, session-group, and project Cartwheel traces for HW4 review.

Canonical source is live Langfuse (filtered to ``support-*`` traces from HW3).
An explicit offline fallback reads ``traces/support_traces.json`` only when
requested or when Langfuse is temporarily unavailable, preserving the exact
32-character Langfuse trace identifiers so scores can always be synced later.
"""

from __future__ import annotations

import json
import math
import os
import random
from collections import defaultdict
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from analysis.helpers import _state, langfuse_io, normalization, selection

REPO_ROOT = Path(__file__).resolve().parents[2]
SCENARIOS_PATH = REPO_ROOT / "scenarios" / "support_scenarios.jsonl"
OFFLINE_EXPORT_PATH = REPO_ROOT / "traces" / "support_traces.json"
RETRIEVAL_TOOLS = {"search_help_center", "get_policy"}


def _ensure_env() -> None:
    load_dotenv(REPO_ROOT / ".env", override=False)


def load_scenario_index(path: Path = SCENARIOS_PATH) -> dict[str, dict[str, Any]]:
    """Index HW3 support scenarios by scenario_id for optional reference context."""
    if not path.exists():
        return {}
    index: dict[str, dict[str, Any]] = {}
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            sid = row.get("scenario_id")
            if sid:
                index[sid] = row
    return index


def _extract_turn_messages(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """Build structured messages for one single-turn Langfuse trace.

    Distinguishes intermediate pre-tool-call narration from the final
    user-facing reply and flags policy retrieval tool results so the UI can
    render them with dedicated visual channels.
    """
    messages: list[dict[str, Any]] = []
    if raw.get("input") is not None:
        messages.append({"role": "user", "text": normalization._text(raw.get("input"))})

    final_output_text = (
        normalization._text(raw.get("output")) if raw.get("output") is not None else ""
    )

    sorted_obs = sorted(
        raw.get("observations") or [],
        key=lambda o: (
            normalization._data(o).get("startTime")
            or normalization._data(o).get("start_time")
            or ""
            if isinstance(normalization._data(o), dict)
            else ""
        ),
    )

    # Walk observations in chronological order. Any GENERATION text produced
    # before the end (and different from the final trace output, or followed by
    # a tool call) is labeled ``narration`` rather than final ``assistant``.
    raw_steps: list[dict[str, Any]] = []
    for observation in sorted_obs:
        obs = normalization._data(observation)
        if not isinstance(obs, dict):
            continue
        obs_type = obs.get("type")
        if obs_type in {"AGENT", "SPAN"}:
            continue
        if obs_type == "GENERATION":
            out = obs.get("output")
            if isinstance(out, list):
                for item in out:
                    if not isinstance(item, dict):
                        continue
                    for part in item.get("parts") or []:
                        if (
                            isinstance(part, dict)
                            and part.get("type") == "text"
                            and str(part.get("content", "")).strip()
                        ):
                            raw_steps.append(
                                {"role": "gen_text", "text": str(part["content"])}
                            )
            continue

        name = str(obs.get("name") or obs.get("type") or "step")
        inp = obs.get("input")
        out = obs.get("output")
        if "tool" in name.lower() or obs_type in {"TOOL", "tool"}:
            is_ret = name in RETRIEVAL_TOOLS
            if inp is not None:
                raw_steps.append(
                    {
                        "role": "tool_call",
                        "name": name,
                        "arguments": normalization._data(inp),
                        "is_retrieval": is_ret,
                    }
                )
            if out is not None:
                raw_steps.append(
                    {
                        "role": "retrieval" if is_ret else "tool_result",
                        "name": name,
                        "content": normalization._data(out),
                        "is_retrieval": is_ret,
                    }
                )
        elif out is not None:
            raw_steps.append(
                {
                    "role": "observation",
                    "label": name,
                    "text": normalization._text(out),
                }
            )

    # Classify each gen_text step: if any tool_call follows it, it's intermediate
    # narration; if it's the final text (or matches final_output_text), it's the
    # user-facing assistant reply.
    has_final = False
    for i, step in enumerate(raw_steps):
        if step["role"] != "gen_text":
            messages.append(step)
            continue
        tool_after = any(s["role"] == "tool_call" for s in raw_steps[i + 1 :])
        if tool_after:
            messages.append(
                {
                    "role": "narration",
                    "label": "agent planning",
                    "text": step["text"],
                }
            )
        else:
            messages.append(
                {
                    "role": "assistant",
                    "label": "final reply",
                    "text": step["text"],
                }
            )
            if step["text"].strip() == final_output_text.strip():
                has_final = True

    if final_output_text and not has_final:
        existing_final = {
            m.get("text", "").strip()
            for m in messages
            if m.get("role") == "assistant"
        }
        if final_output_text.strip() not in existing_final:
            messages.append(
                {
                    "role": "assistant",
                    "label": "final reply",
                    "text": final_output_text,
                }
            )
    return messages


def _extract_turn_record(raw_obj: Any, langfuse_host: str | None) -> dict[str, Any]:
    raw = normalization._data(raw_obj)
    metadata = normalization._metadata(raw)
    trace_id = str(raw.get("id") or raw.get("trace_id"))
    scenario_id = (
        raw.get("cartwheel_scenario_id")
        or metadata.get("cartwheel.scenario_id")
        or metadata.get("scenario_id")
    )
    session_id = (
        metadata.get("cartwheel.session_id")
        or metadata.get("session_id")
        or raw.get("sessionId")
        or raw.get("session_id")
    )
    user_role = metadata.get("cartwheel.user_role") or metadata.get("role")
    user_id = metadata.get("cartwheel.user_id") or metadata.get("user_id")
    prompt_version = (
        metadata.get("cartwheel.prompt_version") or metadata.get("prompt_version")
    )
    timestamp = normalization._timestamp(raw.get("timestamp"))
    messages = _extract_turn_messages(raw)

    observations = [
        rec
        for obs in (raw.get("observations") or [])
        if (rec := normalization._observation_record(obs)) is not None
    ]
    models = list(
        dict.fromkeys(
            str(obs["model"]) for obs in observations if obs.get("model")
        )
    )

    # Token usage sum across generation observations if available
    token_total = 0
    for obs in observations:
        ud = obs.get("usage_details")
        if isinstance(ud, dict):
            token_total += int(
                ud.get("total")
                or ud.get("total_tokens")
                or (int(ud.get("input") or 0) + int(ud.get("output") or 0))
            )

    permalink = raw.get("permalink") or raw.get("url")
    if not permalink and langfuse_host:
        permalink = f"{langfuse_host.rstrip('/')}/trace/{trace_id}"

    return {
        "trace_id": trace_id,
        "timestamp": timestamp,
        "scenario_id": scenario_id,
        "session_id": session_id,
        "user_role": user_role,
        "user_id": user_id,
        "prompt_version": prompt_version,
        "models": models,
        "tokens": token_total,
        "permalink": permalink,
        "messages": messages,
    }


def _has_tool_error(messages: list[dict[str, Any]]) -> bool:
    for m in messages:
        if m.get("role") in {"tool_result", "retrieval"}:
            c = m.get("content")
            if isinstance(c, dict) and c.get("ok") is False:
                return True
    return False


def _group_turns_into_sessions(
    turn_records: list[dict[str, Any]],
    scenario_index: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Group per-turn Langfuse traces by cartwheel.session_id in chronological order."""
    by_session: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in turn_records:
        key = rec.get("session_id") or rec.get("scenario_id") or rec["trace_id"]
        by_session[str(key)].append(rec)

    sessions: list[dict[str, Any]] = []
    for session_key, group in by_session.items():
        group.sort(key=lambda r: (r.get("timestamp") or "", r["trace_id"]))
        first = group[0]
        scenario_id = first.get("scenario_id")

        combined_messages: list[dict[str, Any]] = []
        turns_out: list[dict[str, Any]] = []
        all_models: list[str] = []
        total_tokens = 0

        for turn_num, rec in enumerate(group, start=1):
            turn_msgs = []
            for m in rec["messages"]:
                enriched = {**m, "turn": turn_num, "turn_trace_id": rec["trace_id"]}
                combined_messages.append(enriched)
                turn_msgs.append(enriched)
            turns_out.append(
                {
                    "turn": turn_num,
                    "trace_id": rec["trace_id"],
                    "timestamp": rec["timestamp"],
                    "permalink": rec["permalink"],
                    "messages": turn_msgs,
                }
            )
            all_models.extend(rec["models"])
            total_tokens += rec["tokens"]

        tool_calls = [m for m in combined_messages if m.get("role") == "tool_call"]
        tools_used = list(
            dict.fromkeys(str(m.get("name")) for m in tool_calls if m.get("name"))
        )
        has_retrieval = int(
            any(m.get("is_retrieval") or m.get("role") == "retrieval" for m in combined_messages)
        )
        has_error = int(_has_tool_error(combined_messages))
        text_flat = normalization._flatten(combined_messages)
        est_tokens = total_tokens or len(text_flat.split())

        scenario = scenario_index.get(str(scenario_id), {}) if scenario_id else {}
        expected = scenario.get("expected") if isinstance(scenario, dict) else None

        meta = {
            "role": first.get("user_role") or scenario.get("user_role"),
            "user_id": first.get("user_id") or scenario.get("user_id"),
            "scenario_id": scenario_id,
            "session_id": first.get("session_id") or session_key,
            "prompt_version": first.get("prompt_version"),
            "scenario_group": scenario.get("scenario_group"),
            "intent": scenario.get("intent"),
            "data_quality_case_id": scenario.get("data_quality_case_id"),
            "tools_used": tools_used,
            "turn_count": len(group),
            "models": list(dict.fromkeys(all_models)),
        }
        features = {
            "user_turns": len(group),
            "turn_count": sum(
                m.get("role") in {"user", "assistant"} for m in combined_messages
            ),
            "tool_call_count": len(tool_calls),
            "distinct_tools": len(tools_used),
            "has_retrieval": has_retrieval,
            "has_tool_error": has_error,
            "tokens": int(est_tokens),
        }

        sessions.append(
            {
                "id": first["trace_id"],
                "trace_id": first["trace_id"],
                "session_id": meta["session_id"],
                "turn_trace_ids": [r["trace_id"] for r in group],
                "turn_permalinks": [r["permalink"] for r in group if r.get("permalink")],
                "permalink": first.get("permalink"),
                "timestamp": first.get("timestamp"),
                "meta": {k: v for k, v in meta.items() if v is not None},
                "features": features,
                "expected": expected,
                "turns": turns_out,
                "trace": combined_messages,
                "text": text_flat,
                "flags": [],
            }
        )

    sessions.sort(key=lambda s: (s["meta"].get("scenario_id") or "", s["trace_id"]))
    _attach_outlier_flags(sessions)
    return sessions


def _attach_outlier_flags(sessions: list[dict[str, Any]]) -> None:
    """Attach compact header-only outlier flags (top/bottom 10% on key structural dims)."""
    if len(sessions) < 10:
        return
    token_vals = sorted(s["features"]["tokens"] for s in sessions)
    tool_vals = sorted(s["features"]["tool_call_count"] for s in sessions)
    p90_tokens = token_vals[int(0.90 * (len(token_vals) - 1))]
    p10_tokens = token_vals[int(0.10 * (len(token_vals) - 1))]
    p90_tools = tool_vals[int(0.90 * (len(tool_vals) - 1))]

    for s in sessions:
        flags: list[str] = []
        f = s["features"]
        if f["user_turns"] >= 2:
            flags.append(f"{f['user_turns']} turns")
        if f["tool_call_count"] >= max(3, p90_tools):
            flags.append(f"{f['tool_call_count']} tool calls (top 10%)")
        if f["has_tool_error"]:
            flags.append("tool error")
        if f["tokens"] >= p90_tokens:
            flags.append("long trace (top 10%)")
        elif f["tokens"] <= p10_tokens:
            flags.append("short trace (bottom 10%)")
        s["flags"] = flags


def fetch_support_sessions_from_langfuse(
    scenario_prefix: str = "support-",
) -> list[dict[str, Any]]:
    """Fetch all support-* traces from live Langfuse and group by session_id."""
    _ensure_env()
    lf = langfuse_io._client()
    host = os.environ.get("LANGFUSE_HOST", "http://localhost:3000")

    collected: list[Any] = []
    page = 1
    while True:
        resp = lf.api.trace.list(page=page, limit=100)
        batch = list(resp.data or [])
        collected.extend(batch)
        if len(batch) < 100:
            break
        page += 1

    # Filter summaries by scenario prefix before fetching full observations.
    target_ids: list[str] = []
    seen_ids: set[str] = set()
    for summary in collected:
        sid_id = str(summary.id)
        if sid_id in seen_ids:
            continue
        md = normalization._metadata({"metadata": summary.metadata})
        sc_id = md.get("cartwheel.scenario_id") or md.get("scenario_id")
        if sc_id and str(sc_id).startswith(scenario_prefix):
            seen_ids.add(sid_id)
            target_ids.append(sid_id)

    turn_records: list[dict[str, Any]] = []
    for tid in target_ids:
        full = lf.api.trace.get(tid)
        turn_records.append(_extract_turn_record(full, host))

    scenario_index = load_scenario_index()
    return _group_turns_into_sessions(turn_records, scenario_index)


def load_support_sessions_offline(
    export_path: Path = OFFLINE_EXPORT_PATH,
    scenario_prefix: str = "support-",
) -> list[dict[str, Any]]:
    """Load and session-group support-* traces from the HW3 offline export."""
    _ensure_env()
    host = os.environ.get("LANGFUSE_HOST", "http://localhost:3000")
    raw_data = json.loads(export_path.read_text(encoding="utf-8"))
    records = raw_data.get("traces", raw_data) if isinstance(raw_data, dict) else raw_data
    turn_records: list[dict[str, Any]] = []
    for rec in records:
        parsed = _extract_turn_record(rec, host)
        sc_id = parsed.get("scenario_id")
        if sc_id and str(sc_id).startswith(scenario_prefix):
            turn_records.append(parsed)
    scenario_index = load_scenario_index()
    return _group_turns_into_sessions(turn_records, scenario_index)


def compute_graph_and_clusters(
    sessions: list[dict[str, Any]], k: int = 8, seed: int = 7
) -> dict[str, Any]:
    """Compute a deterministic 2D PCA projection + k-means clustering for the Map view."""
    if not sessions:
        return {"nodes": [], "clusters": []}

    raw_vecs: list[list[float]] = []
    for s in sessions:
        f = s["features"]
        role = s["meta"].get("role", "")
        raw_vecs.append(
            [
                float(f.get("user_turns", 1)),
                float(f.get("tool_call_count", 0)),
                float(f.get("distinct_tools", 0)),
                float(f.get("has_retrieval", 0)),
                float(f.get("has_tool_error", 0)),
                math.log1p(float(f.get("tokens", 0))),
                1.0 if role == "shopper" else 0.0,
                1.0 if role == "merchant" else 0.0,
            ]
        )

    std_vecs = selection._standardize(raw_vecs)
    clusters = selection._kmeans(std_vecs, k=min(k, len(sessions)), seed=seed)

    # Power-iteration top-2 principal components (dependency-free).
    coords = _pca_2d(std_vecs)

    # Describe each cluster by its dominant tool/role signature.
    by_cluster: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for s, c in zip(sessions, clusters):
        by_cluster[c].append(s)

    cluster_meta = []
    for cid in sorted(by_cluster):
        members = by_cluster[cid]
        avg_tools = sum(m["features"]["tool_call_count"] for m in members) / len(members)
        avg_turns = sum(m["features"]["user_turns"] for m in members) / len(members)
        ret_frac = sum(m["features"]["has_retrieval"] for m in members) / len(members)
        err_frac = sum(m["features"]["has_tool_error"] for m in members) / len(members)
        label_parts = [f"C{cid} (n={len(members)})"]
        if ret_frac >= 0.5:
            label_parts.append("policy/retrieval")
        if err_frac >= 0.5:
            label_parts.append("tool errors")
        if avg_turns >= 1.5:
            label_parts.append("multi-turn")
        if avg_tools < 0.5:
            label_parts.append("no tools")
        cluster_meta.append(
            {
                "id": cid,
                "size": len(members),
                "label": " · ".join(label_parts),
                "avg_tools": round(avg_tools, 2),
                "avg_turns": round(avg_turns, 2),
            }
        )

    nodes = []
    for s, c, (x, y) in zip(sessions, clusters, coords):
        nodes.append(
            {
                "trace_id": s["trace_id"],
                "scenario_id": s["meta"].get("scenario_id"),
                "role": s["meta"].get("role"),
                "intent": s["meta"].get("intent"),
                "user_turns": s["features"]["user_turns"],
                "tool_call_count": s["features"]["tool_call_count"],
                "cluster": c,
                "x": round(x, 4),
                "y": round(y, 4),
            }
        )
    return {"nodes": nodes, "clusters": cluster_meta}


def _pca_2d(vectors: list[list[float]]) -> list[tuple[float, float]]:
    """Dependency-free 2D PCA via covariance power iteration."""
    n = len(vectors)
    d = len(vectors[0])
    # Covariance matrix C = (X^T X) / n
    cov = [
        [sum(vectors[i][a] * vectors[i][b] for i in range(n)) / n for b in range(d)]
        for a in range(d)
    ]

    def _top_eigenvector(mat: list[list[float]], rng_seed: int) -> tuple[list[float], float]:
        rng = random.Random(rng_seed)
        v = [rng.uniform(-1.0, 1.0) for _ in range(d)]
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        v = [x / norm for x in v]
        eigenval = 0.0
        for _ in range(60):
            w = [sum(mat[r][c] * v[c] for c in range(d)) for r in range(d)]
            eigenval = math.sqrt(sum(x * x for x in w)) or 1.0
            v = [x / eigenval for x in w]
        return v, eigenval

    pc1, val1 = _top_eigenvector(cov, 11)
    # Deflate covariance matrix along pc1
    cov2 = [
        [cov[r][c] - val1 * pc1[r] * pc1[c] for c in range(d)]
        for r in range(d)
    ]
    pc2, _ = _top_eigenvector(cov2, 23)

    return [
        (
            sum(vec[j] * pc1[j] for j in range(d)),
            sum(vec[j] * pc2[j] for j in range(d)),
        )
        for vec in vectors
    ]


def refresh_trace_pool(prefer_langfuse: bool = True) -> dict[str, Any]:
    """Load the 250 support-* sessions, build graph.json, and cache the pool."""
    source_used = "langfuse"
    fallback_reason: str | None = None
    sessions: list[dict[str, Any]] = []

    if prefer_langfuse:
        try:
            sessions = fetch_support_sessions_from_langfuse()
            if not sessions:
                raise ValueError("Langfuse returned 0 support-* traces")
        except Exception as exc:
            source_used = "offline_export"
            fallback_reason = str(exc)
            sessions = load_support_sessions_offline()
    else:
        source_used = "offline_export"
        fallback_reason = "offline mode requested"
        sessions = load_support_sessions_offline()

    graph = compute_graph_and_clusters(sessions)
    pool_doc = {
        "source": source_used,
        "fallback_reason": fallback_reason,
        "count": len(sessions),
        "sessions": sessions,
    }
    _state.write_json(_state.state_path("review_pool.json"), pool_doc)
    _state.write_json(_state.state_path("graph.json"), graph)
    return pool_doc
