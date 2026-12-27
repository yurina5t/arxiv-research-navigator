"""Collect actual top-5 article lists without LLM calls; score explicit relevance labels.

python scripts/eval_retrieval.py recount   # Precision@5 from the published labels only
python scripts/eval_retrieval.py collect --run ordinary_v1
python scripts/eval_retrieval.py score --run ordinary_v1 --labels data/retrieval_eval/judgments_v1.json
Full abstracts stay in ignored data/raw/retrieval_eval/<run>/results.json.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
PROTOCOL = ROOT / "data/retrieval_eval/questions_v1.json"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def collect(folder, protocol):
    from backend.app.config import settings
    from backend.app.services.sources.test import TestSource
    from navigator.live import LiveArxivSource

    output = folder / "results.json"
    if output.exists():
        raise SystemExit("Run already exists; choose a different --run, never overwrite results")
    folder.mkdir(parents=True, exist_ok=True)
    source = TestSource(ROOT / "data/processed/papers.parquet", ROOT / "data/processed/chunks.jsonl")
    if not source.search_index.dense_available:
        raise SystemExit("Expected hybrid corpus search; dense index is unavailable")
    live = LiveArxivSource(embed_model=source.search_index.embed_model)
    manifest = {
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "protocol_sha256": sha(PROTOCOL), "top_k_chunks": settings.top_k_chunks,
        "max_papers": settings.max_papers, "corpus": "full", "embedding_model": settings.embedding_model,
        "files": {p: sha(ROOT / p) for p in ["data/processed/papers.parquet", "data/processed/chunks.jsonl",
                 "data/processed/chunks.faiss.json", "backend/app/services/search.py", "src/navigator/live.py"]},
        "llm_calls": 0,
    }
    (folder / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (folder / "protocol.json").write_bytes(PROTOCOL.read_bytes())
    rows = []
    for q in protocol["questions"]:
        for name, engine in [("corpus", source), ("arxiv", live)]:
            started = time.monotonic()
            row = {"question_id": q["id"], "source": name, "query": q["query"]}
            try:
                papers = engine.search(q["query"], protocol["period"], protocol["categories"],
                                       settings.max_papers, settings.top_k_chunks)
                row.update(status="ok", papers=papers[:protocol["k"]])
            except Exception as error:
                row.update(status="error", error=type(error).__name__, papers=[])
            row["seconds"] = round(time.monotonic() - started, 3)
            rows.append(row)
            output.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(q["id"], name, row["status"], len(row["papers"]), row["seconds"], flush=True)


def score(folder, protocol, labels_path):
    rows = json.loads((folder / "results.json").read_text(encoding="utf-8"))
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    if manifest["protocol_sha256"] != sha(PROTOCOL):
        raise SystemExit("Protocol changed since retrieval; use the original frozen protocol")
    expected = {(q["id"], s) for q in protocol["questions"] for s in ("corpus", "arxiv")}
    keys = [(r["question_id"], r["source"]) for r in rows]
    if set(keys) != expected or len(keys) != len(expected):
        raise SystemExit("Incomplete or duplicate retrieval rows")
    for r in rows:
        if r["status"] not in ("ok", "error") or len(r["papers"]) > protocol["k"]:
            raise SystemExit("Invalid retrieval row")
        ids = [p["arxiv_id"] for p in r["papers"]]
        if len(set(ids)) != len(ids):
            raise SystemExit("Duplicate papers in a retrieval list")
    labels = json.loads(labels_path.read_text(encoding="utf-8"))
    by_key = {}
    for j in labels:
        key = (j["question_id"], j["source"], j["rank"])
        if key in by_key or j["relevant"] not in (0, 1) or not j.get("reason"):
            raise SystemExit(f"Invalid or duplicate label: {key}")
        by_key[key] = j
    observed = set()
    for row in rows:
        if row["status"] != "ok":
            continue
        relevant = 0
        for rank, paper in enumerate(row["papers"], 1):
            key = (row["question_id"], row["source"], rank)
            j = by_key.get(key)
            if j is None or j["arxiv_id"] != paper["arxiv_id"]:
                raise SystemExit(f"Missing or misaligned label: {key}")
            observed.add(key)
            relevant += j["relevant"]
        row["relevant"] = relevant
        row["precision_at_5"] = relevant / protocol["k"]
    if observed != set(by_key):
        raise SystemExit("Labels contain articles absent from successful retrieval results")
    paired = [q["id"] for q in protocol["questions"] if all(
        any(r["question_id"] == q["id"] and r["source"] == source and r["status"] == "ok" for r in rows)
        for source in ("corpus", "arxiv"))]
    report = {"labels_sha256": sha(labels_path), "paired_questions": paired, "by_source": {}}
    for source in ("corpus", "arxiv"):
        selected = [r for r in rows if r["source"] == source]
        successful = [r for r in selected if r["status"] == "ok"]
        common = [r for r in successful if r["question_id"] in paired]
        report["by_source"][source] = {
            "successful": len(successful), "errors": len(selected) - len(successful),
            "returned": sum(len(r["papers"]) for r in successful),
            "relevant": sum(r["relevant"] for r in successful),
            "mean_precision_at_5_successful": sum(r["precision_at_5"] for r in successful) / len(successful) if successful else None,
            "mean_precision_at_5_paired": sum(r["precision_at_5"] for r in common) / len(common) if common else None,
            "queries": [{k: r.get(k) for k in ("question_id", "status", "relevant", "precision_at_5", "seconds")} for r in selected],
        }
    print(json.dumps(report, ensure_ascii=False, indent=2))


def recount(protocol, labels_path):
    """Precision@5 from saved labels alone: no abstracts, network or keys. Missing results count as 0."""
    labels = json.loads(labels_path.read_text(encoding="utf-8"))
    questions = [q["id"] for q in protocol["questions"]]
    keys = [(j["question_id"], j["source"], j["rank"]) for j in labels]
    if len(set(keys)) != len(keys) or any(
            q not in questions or s not in ("corpus", "arxiv") or not 1 <= r <= protocol["k"] for q, s, r in keys) or any(
            j["relevant"] not in (0, 1) for j in labels):
        raise SystemExit("Invalid or duplicate labels")
    report = {}
    for source in ("corpus", "arxiv"):
        mine = [j for j in labels if j["source"] == source]
        relevant = {q: sum(j["relevant"] for j in mine if j["question_id"] == q) for q in questions}
        report[source] = {
            "returned": len(mine), "relevant": sum(relevant.values()),
            "precision_at_5": sum(relevant.values()) / (protocol["k"] * len(questions)),
            "needs_human_review": sum(bool(j.get("needs_human_review")) for j in mine),
            "human_checked": sum(bool(j.get("human_checked")) for j in mine),
            "relevant_by_question": relevant,
        }
    print(json.dumps(report, ensure_ascii=False, indent=2))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["recount", "collect", "score"])
    ap.add_argument("--run")
    ap.add_argument("--labels", type=Path)
    args = ap.parse_args()
    protocol = json.loads(PROTOCOL.read_text(encoding="utf-8"))
    if args.action == "recount":
        return recount(protocol, args.labels or PROTOCOL.with_name("judgments_v1.json"))
    if not args.run or not args.run.replace("_", "").replace("-", "").isalnum():
        raise SystemExit("Use letters, numbers, underscores or hyphens in --run")
    folder = ROOT / "data/raw/retrieval_eval" / args.run
    if args.action == "collect":
        collect(folder, protocol)
    elif args.labels:
        score(folder, protocol, args.labels)
    else:
        ap.error("score requires --labels")


if __name__ == "__main__":
    main()
