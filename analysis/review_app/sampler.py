"""Deterministic, non-overlapping batch sampler for Homework 4 (Part B).

Ensures no trace is ever counted toward more than one batch and records every
selection decision in ``analysis/state/sample_manifest.json`` alongside the
reviewable trace list in ``analysis/state/samples.json``.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import math
import random
from collections import defaultdict
from pathlib import Path
from typing import Any

from analysis.helpers import _state, selection

REPO_ROOT = Path(__file__).resolve().parents[2]
SCENARIOS_PATH = REPO_ROOT / "scenarios" / "support_scenarios.jsonl"


def _utcnow() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat()


def _load_pool() -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    pool = _state.read_json(_state.state_path("review_pool.json"), default=None)
    if not pool or not pool.get("sessions"):
        raise FileNotFoundError(
            "analysis/state/review_pool.json missing; run loader.refresh_trace_pool() first"
        )
    graph = _state.read_json(_state.state_path("graph.json"), default={"nodes": [], "clusters": []})
    return pool, pool["sessions"], graph


def _feature_matrix(sessions: list[dict[str, Any]]) -> list[list[float]]:
    raw_vecs = []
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
    return selection._standardize(raw_vecs)


def _save_batch(
    pool_source: str,
    pool_count: int,
    new_samples: list[dict[str, Any]],
    new_picks: list[dict[str, Any]],
    batch_summary: dict[str, Any],
    reset: bool = False,
) -> dict[str, Any]:
    samples_path = _state.state_path("samples.json")
    manifest_path = _state.state_path("sample_manifest.json")

    if reset:
        existing_samples: list[dict[str, Any]] = []
        manifest: dict[str, Any] = {
            "source": pool_source,
            "pool_size": pool_count,
            "created_at": _utcnow(),
            "batches": [],
            "picks": [],
        }
    else:
        existing_samples = _state.read_json(samples_path, default=[]) or []
        manifest = _state.read_json(
            manifest_path,
            default={
                "source": pool_source,
                "pool_size": pool_count,
                "created_at": _utcnow(),
                "batches": [],
                "picks": [],
            },
        )

    existing_ids = {s["trace_id"] for s in existing_samples}
    for s in new_samples:
        if s["trace_id"] in existing_ids:
            raise ValueError(f"duplicate trace across batches: {s['trace_id']}")
        existing_ids.add(s["trace_id"])

    combined_samples = existing_samples + new_samples
    manifest["updated_at"] = _utcnow()
    manifest["total_distinct_traces"] = len(combined_samples)
    manifest.setdefault("batches", []).append(batch_summary)
    manifest.setdefault("picks", []).extend(new_picks)

    _state.write_json(samples_path, combined_samples)
    _state.write_json(manifest_path, manifest)
    return manifest


def sample_batch_1(n_uniform: int = 15, n_cluster: int = 15, seed: int = 42) -> dict[str, Any]:
    """Select Batch 1: 15 uniform random + 15 cluster centroid representatives."""
    pool, sessions, graph = _load_pool()
    node_by_tid = {n["trace_id"]: n for n in graph.get("nodes", [])}
    std_vecs = _feature_matrix(sessions)
    vec_by_tid = {s["trace_id"]: v for s, v in zip(sessions, std_vecs)}

    # 1) 15 uniformly sampled traces
    rng = random.Random(seed)
    uniform_chosen = rng.sample(sessions, n_uniform)
    chosen_ids = {s["trace_id"] for s in uniform_chosen}

    new_samples: list[dict[str, Any]] = []
    new_picks: list[dict[str, Any]] = []

    for s in uniform_chosen:
        tid = s["trace_id"]
        cid = node_by_tid.get(tid, {}).get("cluster")
        reason = f"uniform random sample (seed={seed})"
        new_samples.append({**s, "batch": "batch-1-uniform", "reason": reason})
        new_picks.append(
            {
                "trace_id": tid,
                "scenario_id": s["meta"].get("scenario_id"),
                "session_id": s["session_id"],
                "role": s["meta"].get("role"),
                "cluster": cid,
                "batch": "batch-1-uniform",
                "reason": reason,
            }
        )

    # 2) 15 cluster representatives (closest to each cluster centroid, round-robin)
    by_cluster: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for s in sessions:
        cid = int(node_by_tid.get(s["trace_id"], {}).get("cluster", 0))
        by_cluster[cid].append(s)

    # Compute cluster centroids in standardized feature space
    ranked_by_cluster: dict[int, list[dict[str, Any]]] = {}
    for cid, members in sorted(by_cluster.items()):
        dim = len(vec_by_tid[members[0]["trace_id"]])
        centroid = [
            sum(vec_by_tid[m["trace_id"]][d] for m in members) / len(members)
            for d in range(dim)
        ]
        avail = [m for m in members if m["trace_id"] not in chosen_ids]
        avail.sort(
            key=lambda m: sum(
                (vec_by_tid[m["trace_id"]][d] - centroid[d]) ** 2 for d in range(dim)
            )
        )
        ranked_by_cluster[cid] = avail

    cluster_ids = sorted(ranked_by_cluster)
    cluster_chosen: list[tuple[int, dict[str, Any]]] = []
    ci = 0
    while len(cluster_chosen) < n_cluster and cluster_ids:
        cid = cluster_ids[ci % len(cluster_ids)]
        bucket = ranked_by_cluster[cid]
        if bucket:
            s = bucket.pop(0)
            chosen_ids.add(s["trace_id"])
            cluster_chosen.append((cid, s))
            ci += 1
        else:
            cluster_ids.remove(cid)

    for cid, s in cluster_chosen:
        tid = s["trace_id"]
        reason = f"cluster C{cid} centroid representative"
        new_samples.append({**s, "batch": "batch-1-cluster", "reason": reason})
        new_picks.append(
            {
                "trace_id": tid,
                "scenario_id": s["meta"].get("scenario_id"),
                "session_id": s["session_id"],
                "role": s["meta"].get("role"),
                "cluster": cid,
                "batch": "batch-1-cluster",
                "reason": reason,
            }
        )

    batch_summary = {
        "batch": "batch-1",
        "description": f"{n_uniform} uniformly sampled + {n_cluster} cluster centroid representatives",
        "method": "uniform_plus_cluster_representatives",
        "seed": seed,
        "count": len(new_samples),
        "sub_batches": {"batch-1-uniform": n_uniform, "batch-1-cluster": len(cluster_chosen)},
        "selected_at": _utcnow(),
    }
    return _save_batch(
        pool_source=pool["source"],
        pool_count=pool["count"],
        new_samples=new_samples,
        new_picks=new_picks,
        batch_summary=batch_summary,
        reset=True,
    )


def _load_scenarios_by_id() -> dict[str, dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    if not SCENARIOS_PATH.exists():
        raise FileNotFoundError(f"missing scenarios file: {SCENARIOS_PATH}")
    with SCENARIOS_PATH.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                row = json.loads(line)
                by_id[str(row["id"])] = row
    return by_id


def sample_batch_2(dimension: str = "intent", n: int = 30, seed: int = 43) -> dict[str, Any]:
    """Select Batch 2: n non-overlapping traces stratified across one product dimension."""
    pool, sessions, graph = _load_pool()
    node_by_tid = {n_["trace_id"]: n_ for n_ in graph.get("nodes", [])}
    existing_samples = _state.read_json(_state.state_path("samples.json"), default=[]) or []
    used_ids = {s["trace_id"] for s in existing_samples}
    scenarios = _load_scenarios_by_id()

    by_stratum: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for s in sessions:
        if s["trace_id"] in used_ids:
            continue
        sid = str(s["meta"].get("scenario_id") or "")
        scen = scenarios.get(sid, {})
        tup = scen.get("tuple", {})
        if dimension in tup:
            val = str(tup[dimension])
        elif dimension in scen:
            val = str(scen[dimension])
        elif dimension in s["meta"]:
            val = str(s["meta"][dimension])
        else:
            val = "unknown"
        by_stratum[val].append(s)

    if not by_stratum:
        raise ValueError("no unsampled traces available for Batch 2")

    # Sort strata deterministically: largest pool first, then name, so extra +1 quotas
    # go to the largest strata when n is not evenly divisible by the number of strata.
    strata_order = sorted(by_stratum.keys(), key=lambda k: (-len(by_stratum[k]), k))
    quotas: dict[str, int] = {k: 0 for k in strata_order}
    remaining_budget = n
    while remaining_budget > 0:
        progressed = False
        for k in strata_order:
            if remaining_budget == 0:
                break
            if quotas[k] < len(by_stratum[k]):
                quotas[k] += 1
                remaining_budget -= 1
                progressed = True
        if not progressed:
            break

    rng = random.Random(seed)
    batch_name = f"batch-2-{dimension}"
    new_samples: list[dict[str, Any]] = []
    new_picks: list[dict[str, Any]] = []

    # Sample uniformly within each stratum (sorted by trace_id for determinism),
    # then interleave across strata so review order mixes all dimension values.
    chosen_per_stratum: dict[str, list[dict[str, Any]]] = {}
    for k in sorted(strata_order):
        candidates = sorted(by_stratum[k], key=lambda s: s["trace_id"])
        chosen_per_stratum[k] = rng.sample(candidates, quotas[k])

    interleaved: list[tuple[str, dict[str, Any]]] = []
    max_q = max(quotas.values(), default=0)
    for idx in range(max_q):
        for k in sorted(strata_order):
            if idx < len(chosen_per_stratum[k]):
                interleaved.append((k, chosen_per_stratum[k][idx]))

    for stratum_val, s in interleaved:
        tid = s["trace_id"]
        cid = node_by_tid.get(tid, {}).get("cluster")
        reason = f"stratified by {dimension}={stratum_val} (seed={seed})"
        new_samples.append({**s, "batch": batch_name, "reason": reason})
        new_picks.append(
            {
                "trace_id": tid,
                "scenario_id": s["meta"].get("scenario_id"),
                "session_id": s["session_id"],
                "role": s["meta"].get("role"),
                "cluster": cid,
                "batch": batch_name,
                "dimension": dimension,
                "stratum": stratum_val,
                "reason": reason,
            }
        )

    batch_summary = {
        "batch": "batch-2",
        "description": f"{len(new_samples)} non-overlapping traces stratified by product dimension '{dimension}'",
        "method": f"stratified_{dimension}",
        "dimension": dimension,
        "seed": seed,
        "count": len(new_samples),
        "strata_counts": {k: quotas[k] for k in sorted(strata_order)},
        "selected_at": _utcnow(),
    }
    return _save_batch(
        pool_source=pool["source"],
        pool_count=pool["count"],
        new_samples=new_samples,
        new_picks=new_picks,
        batch_summary=batch_summary,
        reset=False,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", type=int, choices=[1, 2], default=1)
    parser.add_argument("--dimension", default="intent")
    parser.add_argument("--n", type=int, default=30)
    parser.add_argument("--seed", type=int, default=None)
    args = parser.parse_args()

    if args.batch == 1:
        manifest = sample_batch_1(seed=42 if args.seed is None else args.seed)
    else:
        manifest = sample_batch_2(
            dimension=args.dimension,
            n=args.n,
            seed=43 if args.seed is None else args.seed,
        )
    print("Total sampled:", manifest["total_distinct_traces"])
    for b in manifest["batches"]:
        print(" ", b)
