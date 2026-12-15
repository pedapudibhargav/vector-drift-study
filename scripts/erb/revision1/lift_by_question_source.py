#!/usr/bin/env python3
"""Question-bank reconciliation and oracle lift split by question source.

Answers two requests of the final review (Reviewer 1, item 2):
  * count reconciliation from the benchmark question files to the eligible
    pool and the primary bank, and the number of pinned gold anchors versus
    the gold documents of the primary bank;
  * exact-search oracle lift (meta_in minus raw Hit@10) at 5k and 100k,
    separately for the 39 supplemental metadata questions and the other 161
    primary questions, with percentile bootstrap intervals (B=10,000, seed 42).

Inputs are committed files only; no database or API access is needed.
Output: artifacts/published/revision1/lift_by_question_source_primary200.json
"""
from __future__ import annotations

import json
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ART = ROOT / "artifacts" / "published" / "revision1"
ERB = ROOT / "data" / "enterprise_rag_bench"
EXCLUDED_TYPES = {"high_level", "info_not_found"}
SIZES = (5000, 100000)
B = 10_000
SEED = 42


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def reconcile() -> dict:
    manifest = json.loads((ART / "scale_manifest_compact.json").read_text(encoding="utf-8"))
    pool = {row[0] for row in manifest["documents"]}
    anchors = {row[0] for row in manifest["documents"] if row[3] == 1}
    sources = {"questions.jsonl": load_jsonl(ERB / "questions.jsonl"),
               "extra_questions.jsonl": load_jsonl(ERB / "extra_questions.jsonl")}
    out: dict = {"files": {}}
    eligible_gold: set[str] = set()
    for name, qs in sources.items():
        kept = [q for q in qs if q["question_type"] not in EXCLUDED_TYPES and q.get("expected_doc_ids")]
        eligible = [q for q in kept if all(d in pool for d in q["expected_doc_ids"])]
        for q in eligible:
            eligible_gold.update(q["expected_doc_ids"])
        out["files"][name] = {
            "questions": len(qs),
            "excluded_type_or_no_gold": len(qs) - len(kept),
            "missing_gold_document": len(kept) - len(eligible),
            "eligible": len(eligible),
        }
    out["eligible_total"] = sum(f["eligible"] for f in out["files"].values())
    out["manifest_questions"] = len(manifest["questions"])
    out["pinned_gold_anchors"] = len(anchors)
    out["eligible_gold_union_equals_anchors"] = eligible_gold == anchors
    return out


def per_question_flags(path: Path) -> dict[tuple[str, int], dict[str, int]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    flags: dict[tuple[str, int], dict[str, int]] = {}
    for run in data["runs"]:
        if run["condition"] in ("raw", "meta_in") and run["scale"] in SIZES:
            flags[(run["condition"], run["scale"])] = {
                p["question_id"]: int(p["hit_at_10"]) for p in run["per_question"]
            }
    return flags


def group_stats(flags, ids: list[str]) -> dict[str, float]:
    n = len(ids)
    s = {}
    for size in SIZES:
        raw = sum(flags[("raw", size)][i] for i in ids) / n
        meta = sum(flags[("meta_in", size)][i] for i in ids) / n
        s[f"raw_hit10_{size}"] = raw
        s[f"meta_in_hit10_{size}"] = meta
        s[f"lift_{size}"] = meta - raw
    s["raw_drop_5k_100k"] = s["raw_hit10_5000"] - s["raw_hit10_100000"]
    return s


def bootstrap(flags, ids: list[str]) -> dict[str, list[float]]:
    rng = random.Random(SEED)
    draws = {f"lift_{size}": [] for size in SIZES}
    for _ in range(B):
        sample = [rng.choice(ids) for _ in ids]
        st = group_stats(flags, sample)
        for key in draws:
            draws[key].append(st[key])
    lo, hi = int(0.025 * B), int(0.975 * B) - 1
    return {k: [round(sorted(v)[lo], 4), round(sorted(v)[hi], 4)] for k, v in draws.items()}


def main() -> None:
    result = {"reconciliation": reconcile(), "lift_by_source": {}}
    primary_gold: set[str] = set()
    manifest = json.loads((ART / "scale_manifest_compact.json").read_text(encoding="utf-8"))
    gold_of = {q["eval_id"]: q["expected_doc_ids"] for q in manifest["questions"]}
    for embedder in ("openai", "titan"):
        flags = per_question_flags(ART / f"exact_ladder_{embedder}_primary200.json")
        ids = sorted(flags[("raw", 5000)])
        primary_gold.update(d for i in ids for d in gold_of[i])
        groups = {
            "metadata_supplement": [i for i in ids if i.endswith("::metadata")],
            "core": [i for i in ids if not i.endswith("::metadata")],
            "all": ids,
        }
        result["lift_by_source"][embedder] = {
            g: {"n": len(v),
                **{k: round(x, 4) for k, x in group_stats(flags, v).items()},
                "ci95": bootstrap(flags, v)}
            for g, v in groups.items()
        }
    result["reconciliation"]["primary_bank_gold_documents"] = len(primary_gold)
    out = ART / "lift_by_question_source_primary200.json"
    out.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
