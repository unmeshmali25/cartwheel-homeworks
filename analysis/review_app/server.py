"""Backend HTTP server for the custom Cartwheel HW4 review interface.

Serves ``analysis/review_app/index.html`` and a file-backed JSON API over
``analysis/state/``, while synchronizing accepted binary judgments to live
Langfuse scores and append-only ``analysis/state/labels/<mode>.jsonl`` files.

Usage:
    python -m analysis.review_app.server --port 8020
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from dotenv import load_dotenv

from analysis.helpers import _state, langfuse_io
from analysis.review_app import loader

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
SPEC_PATH = REPO_ROOT / "SPEC.md"

MODE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")

API_FILES: dict[str, Path] = {
    "/api/samples": _state.state_path("samples.json"),
    "/api/manifest": _state.state_path("sample_manifest.json"),
    "/api/annotations": _state.state_path("annotations.json"),
    "/api/patterns": _state.state_path("patterns.json"),
    "/api/suggestions": _state.state_path("suggestions.json"),
    "/api/graph": _state.state_path("graph.json"),
}

API_DEFAULTS: dict[str, Any] = {
    "/api/samples": [],
    "/api/manifest": {"batches": [], "picks": []},
    "/api/annotations": [],
    "/api/patterns": {"modes": [], "revision_log": []},
    "/api/suggestions": [],
    "/api/graph": {"nodes": [], "clusters": []},
}


def _utcnow() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat()


def _read_json_safe(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return default


def _normalize_annotations(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, dict) and isinstance(data.get("annotations"), list):
        return [a for a in data["annotations"] if isinstance(a, dict)]
    if isinstance(data, list):
        return [a for a in data if isinstance(a, dict)]
    return []


def _normalize_modes(patterns: Any) -> list[dict[str, Any]]:
    if not isinstance(patterns, dict):
        return []
    if isinstance(patterns.get("modes"), list):
        return [m for m in patterns["modes"] if isinstance(m, dict) and m.get("name")]
    return [
        {"name": k, **(v if isinstance(v, dict) else {})}
        for k, v in patterns.items()
        if k not in {"revision_log", "human_signoff", "reconciliation"}
    ]


def _load_live_labels_for_mode(mode: str) -> dict[str, dict[str, Any]]:
    path = _state.state_path("labels", f"{mode}.jsonl")
    rows = _state.read_jsonl(path)
    live: dict[str, dict[str, Any]] = {}
    for row in rows:
        if row.get("superseded_by"):
            continue
        tid = row.get("trace_id")
        if tid:
            live[str(tid)] = row
    return live


def _append_label(
    trace_id: str,
    mode: str,
    label: int,
    evidence: str | None = None,
    source: str = "human",
    sync_langfuse: bool = True,
) -> dict[str, Any]:
    """Append a binary label (1=failure present, 0=absent) and sync to Langfuse."""
    if not MODE_NAME_RE.match(mode):
        raise ValueError(f"invalid snake_case mode name: {mode!r}")
    if label not in (0, 1):
        raise ValueError(f"label must be 0 or 1, got {label!r}")

    path = _state.state_path("labels", f"{mode}.jsonl")
    existing_rows = _state.read_jsonl(path)
    seq = sum(1 for r in existing_rows if r.get("trace_id") == trace_id)
    label_id = f"{trace_id}#{seq}"

    # Mark any prior live row for this trace_id as superseded (preserving full history).
    modified_prior = False
    for row in existing_rows:
        if row.get("trace_id") == trace_id and not row.get("superseded_by"):
            row["superseded_by"] = label_id
            modified_prior = True

    record: dict[str, Any] = {
        "trace_id": str(trace_id),
        "label": int(label),
        "source": source,
        "ts": _utcnow(),
        "label_id": label_id,
    }
    if evidence:
        record["evidence"] = evidence

    langfuse_synced = False
    langfuse_error: str | None = None
    if sync_langfuse and langfuse_io.is_configured():
        try:
            langfuse_io.write_label_score(
                trace_id=str(trace_id),
                mode=mode,
                label=int(label),
                comment=evidence,
            )
            langfuse_synced = True
        except Exception as exc:
            langfuse_error = str(exc)

    record["langfuse_synced"] = langfuse_synced
    if modified_prior:
        existing_rows.append(record)
        _state.write_jsonl(path, existing_rows)
    else:
        _state.append_jsonl(path, record)

    return {
        "record": record,
        "langfuse_synced": langfuse_synced,
        "langfuse_error": langfuse_error,
    }


def _build_labels_payload() -> dict[str, Any]:
    patterns = _read_json_safe(API_FILES["/api/patterns"], API_DEFAULTS["/api/patterns"])
    modes = [m["name"] for m in _normalize_modes(patterns)]
    samples = _read_json_safe(API_FILES["/api/samples"], [])
    sample_ids = [s["trace_id"] for s in samples if isinstance(s, dict) and s.get("trace_id")]

    by_mode: dict[str, dict[str, dict[str, Any]]] = {}
    summary: dict[str, dict[str, Any]] = {}

    for mode in modes:
        live = _load_live_labels_for_mode(mode)
        by_mode[mode] = live
        in_sample = [live[tid] for tid in sample_ids if tid in live]
        n_fail = sum(1 for r in in_sample if int(r.get("label", 0)) == 1)
        n_pass = sum(1 for r in in_sample if int(r.get("label", 0)) == 0)
        n_labeled = len(in_sample)
        summary[mode] = {
            "labeled": n_labeled,
            "unlabeled": max(0, len(sample_ids) - n_labeled),
            "fail_present": n_fail,
            "pass_absent": n_pass,
            "sample_fraction": round(n_fail / n_labeled, 4) if n_labeled else 0.0,
        }

    total_pairs = len(sample_ids) * len(modes)
    completed_pairs = sum(summary[m]["labeled"] for m in modes)
    return {
        "modes": modes,
        "labels": by_mode,
        "summary": summary,
        "total_pairs": total_pairs,
        "completed_pairs": completed_pairs,
        "incomplete_pairs": max(0, total_pairs - completed_pairs),
    }


def _build_status_payload() -> dict[str, Any]:
    samples = _read_json_safe(API_FILES["/api/samples"], [])
    annotations = _normalize_annotations(
        _read_json_safe(API_FILES["/api/annotations"], [])
    )
    suggestions = _read_json_safe(API_FILES["/api/suggestions"], [])
    manifest = _read_json_safe(API_FILES["/api/manifest"], API_DEFAULTS["/api/manifest"])
    pool = _read_json_safe(_state.state_path("review_pool.json"), {})
    labels_payload = _build_labels_payload()

    sample_ids = {s["trace_id"] for s in samples if isinstance(s, dict) and s.get("trace_id")}
    ann_by_trace: dict[str, list[dict[str, Any]]] = {}
    for a in annotations:
        tid = a.get("trace_id")
        if tid:
            ann_by_trace.setdefault(str(tid), []).append(a)

    reviewed_ids = {tid for tid in sample_ids if tid in ann_by_trace}
    clean_ids = {
        tid
        for tid in reviewed_ids
        if all(a.get("kind") == "no_failure" for a in ann_by_trace[tid])
    }
    failure_ids = reviewed_ids - clean_ids

    # Batch counts
    batches: dict[str, dict[str, int]] = {}
    for s in samples:
        if not isinstance(s, dict):
            continue
        b = str(s.get("batch") or "unassigned")
        entry = batches.setdefault(b, {"total": 0, "reviewed": 0, "failures": 0, "clean": 0})
        entry["total"] += 1
        tid = s.get("trace_id")
        if tid in reviewed_ids:
            entry["reviewed"] += 1
        if tid in failure_ids:
            entry["failures"] += 1
        elif tid in clean_ids:
            entry["clean"] += 1

    sugg_counts = {"pending": 0, "accepted": 0, "rejected": 0}
    for sg in suggestions if isinstance(suggestions, list) else []:
        st = sg.get("status", "pending")
        sugg_counts[st] = sugg_counts.get(st, 0) + 1

    return {
        "langfuse_configured": langfuse_io.is_configured(),
        "langfuse_host": os.environ.get("LANGFUSE_HOST"),
        "pool_source": pool.get("source"),
        "pool_count": pool.get("count", 0),
        "sample_count": len(sample_ids),
        "reviewed_count": len(reviewed_ids),
        "unreviewed_count": len(sample_ids) - len(reviewed_ids),
        "failure_trace_count": len(failure_ids),
        "clean_trace_count": len(clean_ids),
        "annotation_count": len(annotations),
        "batches": batches,
        "suggestions": sugg_counts,
        "labels": {
            "mode_count": len(labels_payload["modes"]),
            "completed_pairs": labels_payload["completed_pairs"],
            "incomplete_pairs": labels_payload["incomplete_pairs"],
            "total_pairs": labels_payload["total_pairs"],
        },
        "manifest_batches": manifest.get("batches", []),
    }


def _find_trace_by_id(trace_id: str) -> dict[str, Any] | None:
    samples = _read_json_safe(API_FILES["/api/samples"], [])
    for s in samples:
        if isinstance(s, dict) and s.get("trace_id") == trace_id:
            return s
    pool = _read_json_safe(_state.state_path("review_pool.json"), {})
    for s in pool.get("sessions") or []:
        if isinstance(s, dict) and s.get("trace_id") == trace_id:
            return s
    return None


class ReviewAppHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, body: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> Any:
        length = int(self.headers.get("Content-Length", 0))
        if length <= 0:
            return None
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send_json({}, status=204)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]

        if path in ("/", "/index.html"):
            html_path = HERE / "index.html"
            if not html_path.exists():
                self._send_json({"error": "index.html not found"}, status=404)
                return
            self._send_bytes(html_path.read_bytes(), "text/html; charset=utf-8")
            return

        if path == "/api/status":
            self._send_json(_build_status_payload())
            return

        if path == "/api/labels":
            self._send_json(_build_labels_payload())
            return

        if path == "/api/spec":
            text = SPEC_PATH.read_text(encoding="utf-8") if SPEC_PATH.exists() else ""
            self._send_json({"markdown": text})
            return

        if path.startswith("/api/trace/"):
            tid = unquote(path[len("/api/trace/") :])
            rec = _find_trace_by_id(tid)
            if rec is None:
                self._send_json({"error": f"trace not found: {tid}"}, status=404)
                return
            self._send_json(rec)
            return

        if path in API_FILES:
            data = _read_json_safe(API_FILES[path], API_DEFAULTS[path])
            if path == "/api/annotations":
                data = _normalize_annotations(data)
            self._send_json(data)
            return

        self._send_json({"error": f"unknown path: {path}"}, status=404)

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]

        if path == "/api/refresh-pool":
            body = self._read_body() or {}
            prefer_lf = bool(body.get("prefer_langfuse", True))
            pool = loader.refresh_trace_pool(prefer_langfuse=prefer_lf)
            self._send_json(
                {
                    "ok": True,
                    "source": pool["source"],
                    "fallback_reason": pool.get("fallback_reason"),
                    "count": pool["count"],
                }
            )
            return

        if path == "/api/labels":
            data = self._read_body()
            if not isinstance(data, dict):
                self._send_json({"error": "expected JSON object"}, status=400)
                return
            items = data.get("items") if isinstance(data.get("items"), list) else [data]
            written = 0
            synced = 0
            errors: list[str] = []
            for item in items:
                try:
                    res = _append_label(
                        trace_id=str(item["trace_id"]),
                        mode=str(item["mode"]),
                        label=int(item["label"]),
                        evidence=item.get("evidence"),
                        source=str(item.get("source") or "human"),
                        sync_langfuse=bool(item.get("sync_langfuse", True)),
                    )
                    written += 1
                    if res["langfuse_synced"]:
                        synced += 1
                    if res["langfuse_error"]:
                        errors.append(res["langfuse_error"])
                except Exception as exc:
                    errors.append(str(exc))
            status = 200 if written > 0 else 400
            self._send_json(
                {
                    "ok": written > 0,
                    "written": written,
                    "langfuse_scores_written": synced,
                    "errors": errors,
                },
                status=status,
            )
            return

        if path not in API_FILES:
            self._send_json({"error": f"cannot POST to {path}"}, status=404)
            return

        data = self._read_body()
        if data is None:
            self._send_json({"error": "expected JSON body"}, status=400)
            return

        _state.write_json(API_FILES[path], data)
        count = len(data) if isinstance(data, (list, dict)) else 0
        self._send_json({"ok": True, "count": count})


def main() -> None:
    load_dotenv(REPO_ROOT / ".env", override=False)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8020)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Refresh trace pool from live Langfuse on startup.",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Use traces/support_traces.json instead of live Langfuse on refresh.",
    )
    args = parser.parse_args()

    _state.state_root().mkdir(parents=True, exist_ok=True)
    if args.refresh or not _state.state_path("review_pool.json").exists():
        pool = loader.refresh_trace_pool(prefer_langfuse=not args.offline)
        print(
            f"[review_app] loaded {pool['count']} support sessions "
            f"(source={pool['source']})"
        )

    server = ThreadingHTTPServer((args.host, args.port), ReviewAppHandler)
    print(f"[review_app] running at http://{args.host}:{args.port}/")
    print(
        f"[review_app] state dir: {_state.state_root()} | "
        f"langfuse={'on' if langfuse_io.is_configured() else 'off'}"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[review_app] shutting down")
        server.shutdown()


if __name__ == "__main__":
    main()
