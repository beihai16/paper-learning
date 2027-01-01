"""分数汇总（纯程序逻辑，不调用模型）。

规则（方案第四节 5）：
- 按检查点及重要性汇总，不按题目数量平均；每个检查点只有一个综合等级，不会因多次追问重复扣分；
- 进阶检查点单独展示，不计入总分；
- 某维度无证据 → 标记“证据不足”，不记零分；总分在有证据的维度上按权重归一，并标记不完整；
- 在同一标准、证据维度相同的条件下，总分是各维度分数的正权重加权平均，满足单调性：
  各维度均不更差且至少一个更好时，总分不会更低。
"""
from __future__ import annotations

from typing import Any

SCORED_LEVELS = ("core", "deep")


def compute_scores(rubric: dict, checkpoints: list[dict], judgments: list[dict],
                   question_grades: list[dict], questions: list[dict]) -> dict[str, Any]:
    dims = rubric["dimensions"]
    dim_keys = {d["key"] for d in dims}
    jmap = {j["checkpoint_id"]: j for j in judgments}
    cp_by_id = {c["id"]: c for c in checkpoints}

    dim_results = []
    for d in dims:
        num = den = 0.0
        used, missing = [], []
        for c in checkpoints:
            if c["dimension"] != d["key"] or c["level"] not in SCORED_LEVELS:
                continue
            lv = jmap.get(c["id"], {}).get("level")
            if lv is None:
                missing.append(c["id"])
                continue
            w = float(c.get("importance", 1))
            num += w * lv / 4.0
            den += w
            used.append({"id": c["id"], "level": lv, "importance": c.get("importance", 1)})
        dim_results.append({
            "key": d["key"], "name": d["name"], "weight": d["weight"],
            "score": round(100 * num / den, 1) if den else None,
            "status": "ok" if den else "insufficient",
            "checkpoints": used, "no_evidence": missing,
        })

    ev = [r for r in dim_results if r["score"] is not None and r["weight"] > 0]
    wsum = sum(r["weight"] for r in ev)
    total = round(sum(r["weight"] * r["score"] for r in ev) / wsum, 1) if wsum else None
    complete = all(r["status"] == "ok" for r in dim_results if r["weight"] > 0)

    core = [c for c in checkpoints if c["level"] == "core"]
    core_judged = [c["id"] for c in core if jmap.get(c["id"], {}).get("level") is not None]
    core_missing = [c["id"] for c in core if c["id"] not in core_judged]

    adv = []
    for c in checkpoints:
        if c["level"] == "advanced":
            lv = jmap.get(c["id"], {}).get("level")
            adv.append({"id": c["id"], "title": c["title"], "level": lv})
    adv_scored = [a["level"] for a in adv if a["level"] is not None]

    unmapped = [c["id"] for c in checkpoints if c["dimension"] not in dim_keys]

    # 自信程度：不计分，仅用于识别“自信但错误”“不自信但正确”
    qmap = {q["id"]: q for q in questions}
    confident_wrong, unsure_right = [], []
    verdict_counts: dict[str, int] = {}
    for g in question_grades:
        verdict_counts[g["verdict"]] = verdict_counts.get(g["verdict"], 0) + 1
        qd = qmap.get(g["question_id"]) or {}
        conf = qd.get("confidence")
        if conf is None:
            continue
        if conf >= 4 and g["verdict"] in ("incorrect",):
            confident_wrong.append(g["question_id"])
        elif conf >= 4 and g["verdict"] == "partial" and g.get("misconceptions"):
            confident_wrong.append(g["question_id"])
        elif conf <= 2 and g["verdict"] == "correct":
            unsure_right.append(g["question_id"])

    levels = {c["id"]: jmap.get(c["id"], {}).get("level") for c in checkpoints}
    weak = [cid for cid, lv in levels.items() if lv is not None and lv <= 2 and cp_by_id[cid]["level"] in SCORED_LEVELS]

    return {
        "total": total,
        "complete": complete,
        "dimensions": dim_results,
        "core_coverage": {"judged": len(core_judged), "total": len(core), "missing": core_missing},
        "advanced": {"items": adv, "avg_level": round(sum(adv_scored) / len(adv_scored), 2) if adv_scored else None},
        "checkpoint_levels": levels,
        "weak_checkpoints": weak,
        "confident_wrong": confident_wrong,
        "unsure_right": unsure_right,
        "verdict_counts": verdict_counts,
        "unmapped_checkpoints": unmapped,
    }
