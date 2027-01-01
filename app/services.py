"""业务流程编排：导入 → 检查点 → 复述 → 出题 → 作答 → 批改/评分 → 提示/复测 → 长期记录。"""
from __future__ import annotations

import threading
import traceback
import uuid
from pathlib import Path
from typing import Any, Callable

from . import config, db, llm, pdf_utils, prompts, scoring
from .rubric import get_rubric
from .schemas import (GENERAL_TAGS, DisputeReview, GradingResult, Hint, PaperAnalysis, QuestionSet,
                      RetellingAnalysis)

N_TARGET, N_MIN, N_MAX = 12, 10, 15


class UserError(ValueError):
    """可直接展示给用户的错误。"""


# ====================================================================== 后台任务

def start_job(kind: str, ref_type: str, ref_id: int, fn: Callable[[], Any]) -> int:
    running = db.q1("SELECT id FROM jobs WHERE ref_type=? AND ref_id=? AND status IN ('pending','running')",
                    (ref_type, ref_id))
    if running:
        raise UserError("该对象已有任务正在进行，请稍候。")
    job_id = db.insert("jobs", {"kind": kind, "ref_type": ref_type, "ref_id": ref_id, "status": "running",
                                "created_at": db.now()})

    def runner():
        try:
            result = fn()
            db.update("jobs", job_id, {"status": "done", "result_json": db.jdump(result), "finished_at": db.now()})
        except Exception as e:  # noqa: BLE001
            msg = str(e) if isinstance(e, (UserError, llm.LLMError)) else f"{type(e).__name__}: {e}"
            traceback.print_exc()
            db.update("jobs", job_id, {"status": "error", "message": msg, "finished_at": db.now()})

    if SYNC_JOBS:
        runner()
    else:
        threading.Thread(target=runner, daemon=True).start()
    return job_id


SYNC_JOBS = False  # 测试时设为 True，任务同步执行


def latest_job(ref_type: str, ref_id: int) -> dict | None:
    return db.q1("SELECT id, kind, status, message, created_at, finished_at FROM jobs "
                 "WHERE ref_type=? AND ref_id=? ORDER BY id DESC LIMIT 1", (ref_type, ref_id))


def recover_interrupted() -> None:
    """启动时恢复被中断的任务：标记失败，并把会话状态退回可重试的状态（已保存的回答不受影响）。"""
    db.get_conn().execute("UPDATE jobs SET status='error', message='服务重启，任务中断，请重试' "
                          "WHERE status IN ('pending','running')")
    db.get_conn().execute("UPDATE sessions SET status='need_questions' WHERE status='generating'")
    db.get_conn().execute("UPDATE sessions SET status='answering' WHERE status='grading'")
    db.get_conn().commit()


# ====================================================================== 论文导入与分析

def import_paper(data: bytes, filename: str) -> int:
    if not data[:5] == b"%PDF-":
        raise UserError("请上传 PDF 文件")
    config.ensure_dirs()
    stored = config.PAPER_DIR / f"{uuid.uuid4().hex}.pdf"
    stored.write_bytes(data)
    try:
        ext = pdf_utils.extract_pdf(stored)
    except Exception as e:
        stored.unlink(missing_ok=True)
        raise UserError(f"PDF 解析失败：{e}") from e
    paper_id = db.insert("papers", {
        "title": ext["title"][:300], "filename": filename, "stored_path": str(stored.name),
        "num_pages": len(ext["pages"]), "sections_json": db.jdump(ext["sections"]),
        "warnings_json": db.jdump(ext["warnings"]), "created_at": db.now(),
    })
    with db.tx() as conn:
        conn.executemany("INSERT INTO pages (paper_id, page_no, text) VALUES (?,?,?)",
                         [(paper_id, p, t) for p, t in ext["pages"]])
    return paper_id


def paper_path(paper: dict) -> Path:
    return config.PAPER_DIR / paper["stored_path"]


def get_pages(paper_id: int) -> list[tuple[int, str]]:
    return [(r["page_no"], r["text"]) for r in
            db.q("SELECT page_no, text FROM pages WHERE paper_id=? ORDER BY page_no", (paper_id,))]


def get_paper(paper_id: int) -> dict:
    p = db.q1("SELECT * FROM papers WHERE id=?", (paper_id,))
    if not p:
        raise LookupError("论文不存在")
    p["sections"] = db.jload(p.pop("sections_json"), [])
    p["warnings"] = db.jload(p.pop("warnings_json"), [])
    return p


def latest_checkpoint_set(paper_id: int) -> dict | None:
    row = db.q1("SELECT * FROM checkpoint_sets WHERE paper_id=? ORDER BY version DESC LIMIT 1", (paper_id,))
    if row:
        row["data"] = db.jload(row.pop("data_json"), {})
        row["model"] = db.jload(row.pop("model_json"), {})
    return row


def get_checkpoint_set(cs_id: int) -> dict:
    row = db.q1("SELECT * FROM checkpoint_sets WHERE id=?", (cs_id,))
    if not row:
        raise LookupError("检查点版本不存在")
    row["data"] = db.jload(row.pop("data_json"), {})
    row["model"] = db.jload(row.pop("model_json"), {})
    return row


def analyze_paper(paper_id: int) -> int:
    paper = get_paper(paper_id)
    pages = get_pages(paper_id)
    cfg = config.load_config()
    rubric = get_rubric()["data"]
    dim_keys = {d["key"] for d in rubric["dimensions"]}
    text, truncated = pdf_utils.build_paper_text(pages, int(cfg["max_paper_chars"]))
    system, user = prompts.analyze_paper(text, rubric, truncated, paper["warnings"])

    def check(a: PaperAnalysis) -> list[str]:
        probs = []
        bad = [c.id for c in a.checkpoints if c.dimension not in dim_keys]
        if bad:
            probs.append(f"检查点 {bad} 的 dimension 不在 {sorted(dim_keys)} 中")
        if not any(c.level == "core" and c.dimension == "storyline" for c in a.checkpoints) and "storyline" in dim_keys:
            probs.append("缺少 dimension=storyline 的 core 主线检查点")
        if sum(1 for c in a.checkpoints if c.level == "core") < 3:
            probs.append("core 检查点过少（至少 3 个）")
        # 每个计分维度都要有 core/deep 检查点，否则该维度在总分中永远“证据不足”
        empty = [d["key"] for d in rubric["dimensions"] if d["weight"] > 0 and not any(
            c.dimension == d["key"] and c.level in ("core", "deep") for c in a.checkpoints)]
        if empty:
            probs.append(f"维度 {empty} 没有任何 core 或 deep 检查点（advanced 不计分），"
                         "请为这些维度补充或调整至少 1 个 core/deep 检查点")
        return probs

    analysis = llm.call_json(system, user, PaperAnalysis, "analyze_paper", extra_check=check)
    page_map = dict(pages)
    data = analysis.model_dump()
    stats = {"verified": 0, "page_corrected": 0, "approximate": 0, "unverified": 0}
    for c in data["checkpoints"]:
        for ev in c["evidence"]:
            v = pdf_utils.verify_quote(ev.get("quote", ""), ev.get("page"), page_map)
            ev["verify"] = v["status"]
            ev["verify_score"] = v["score"]
            if v["status"] in ("page_corrected", "approximate") and v["page"]:
                ev["claimed_page"] = ev.get("page")
                ev["page"] = v["page"]
            stats[v["status"]] += 1
        c["evidence_ok"] = any(e["verify"] != "unverified" for e in c["evidence"])
    data["evidence_stats"] = stats
    data["truncated"] = truncated
    ver = (db.q1("SELECT MAX(version) v FROM checkpoint_sets WHERE paper_id=?", (paper_id,)) or {}).get("v") or 0
    cs_id = db.insert("checkpoint_sets", {
        "paper_id": paper_id, "version": ver + 1, "data_json": db.jdump(data),
        "model_json": db.jdump(config.model_signature(cfg)), "created_at": db.now(),
        "note": "自动生成",
    })
    # PDF 元数据/最大字号猜测的标题常不可靠（如 arXiv 页边水印），优先使用模型识别的标题
    if analysis.title and len(analysis.title.strip()) >= 4:
        db.update("papers", paper_id, {"title": analysis.title.strip()[:300]})
    return cs_id


# ====================================================================== 长期记录与个性化

def compute_profile() -> dict:
    """从“每个会话最新一次独立作答评分”的观察中归纳跨论文表现。

    - 只有一次证据 → candidate（待确认，不形成固定标签）
    - 在 ≥2 个会话中出现薄弱 → active（后续测试加强检查）
    - active 后最近两次相关观察均为 strong → improving（加强力度回归正常）
    """
    rows = db.q("""
        SELECT o.*, p.title AS paper_title, s.stage
        FROM observations o
        JOIN gradings g ON g.id = o.grading_id
        JOIN sessions s ON s.id = o.session_id
        JOIN papers p ON p.id = o.paper_id
        WHERE s.stage <> 'sample' AND g.id = (SELECT MAX(g2.id) FROM gradings g2
                      WHERE g2.session_id = o.session_id AND g2.answer_kind = 'independent')
        ORDER BY o.id
    """)
    tags: dict[str, dict] = {}
    for r in rows:
        t = tags.setdefault(r["tag"], {"tag": r["tag"], "label": GENERAL_TAGS.get(r["tag"], r["tag"]),
                                       "events": [], "weak_sessions": set(), "strong_sessions": set(),
                                       "papers": set()})
        t["events"].append({
            "polarity": r["polarity"], "description": r["description"], "session_id": r["session_id"],
            "paper_id": r["paper_id"], "paper_title": r["paper_title"], "stage": r["stage"],
            "evidence": db.jload(r["evidence_json"], []), "created_at": r["created_at"],
        })
        (t["weak_sessions"] if r["polarity"] == "weak" else t["strong_sessions"]).add(r["session_id"])
        t["papers"].add(r["paper_id"])
    out = []
    for t in tags.values():
        nw, ns = len(t["weak_sessions"]), len(t["strong_sessions"])
        # 按会话取最后一次极性
        per_session: dict[int, str] = {}
        for e in t["events"]:
            per_session[e["session_id"]] = e["polarity"]
        seq = list(per_session.values())
        if nw >= 2:
            status = "improving" if len(seq) >= 2 and seq[-1] == "strong" and seq[-2] == "strong" else "active"
        elif nw == 1:
            status = "improving" if seq and seq[-1] == "strong" and len(seq) >= 2 else "candidate"
        else:
            status = "strength" if ns >= 2 else "candidate_strength"
        out.append({"tag": t["tag"], "label": t["label"], "status": status, "weak_sessions": nw,
                    "strong_sessions": ns, "papers": len(t["papers"]), "events": t["events"][-8:]})
    order = {"active": 0, "candidate": 1, "improving": 2, "strength": 3, "candidate_strength": 4}
    out.sort(key=lambda x: (order[x["status"]], -x["weak_sessions"]))
    return {"tags": out}


def personalization_for_generation() -> dict:
    prof = compute_profile()["tags"]
    weak, strong = [], []
    for t in prof:
        ev = [f"《{e['paper_title'][:40]}》：{e['description']}" for e in t["events"] if e["polarity"] == "weak"][-3:]
        if t["status"] == "active":
            weak.append({"tag": t["tag"], "label": t["label"], "intensity": "加强检查（多次出现）", "evidence": ev})
        elif t["status"] == "candidate":
            weak.append({"tag": t["tag"], "label": t["label"], "intensity": "留意（仅一次证据，不作为固定标签）",
                         "evidence": ev})
        elif t["status"] == "strength":
            strong.append({"tag": t["tag"], "label": t["label"], "intensity": "正常检查，可适当加深"})
    return {"weak": weak, "strong": strong}


# ====================================================================== 测试会话

def start_session(paper_id: int, stage: str, parent_session_id: int | None = None) -> int:
    if stage not in ("initial", "retest", "delayed"):
        raise UserError("未知的测试阶段")
    if stage != "retest" and parent_session_id is not None:
        raise UserError("只有回读后复测可以关联上一次测试")
    cs = latest_checkpoint_set(paper_id)
    if not cs:
        raise UserError("请先完成论文分析，生成检查点。")
    if stage == "retest":
        if not parent_session_id:
            raise UserError("复测需要指定基于哪一次测试")
        parent = personal_session(parent_session_id)
        if parent["paper_id"] != paper_id:
            raise UserError("复测必须使用同一篇论文")
        if parent["status"] != "graded":
            raise UserError("上一轮测试尚未完成评分")
        cs_id = parent["checkpoint_set_id"]
    else:
        cs_id = cs["id"]
    sid = db.insert("sessions", {
        "paper_id": paper_id, "checkpoint_set_id": cs_id, "stage": stage,
        "parent_session_id": parent_session_id,
        "status": "need_questions" if stage == "retest" else "retelling",
        "started_at": db.now(),
    })
    return sid


def get_session_row(session_id: int) -> dict:
    s = db.q1("SELECT * FROM sessions WHERE id=?", (session_id,))
    if not s:
        raise LookupError("测试会话不存在")
    return s


def personal_session(session_id: int) -> dict:
    s = get_session_row(session_id)
    if s["stage"] == "sample":
        raise UserError("此报告仅供查看，请从论文页开始自己的测试。")
    return s


def submit_retelling(session_id: int, retelling: str) -> None:
    s = get_session_row(session_id)
    if s["status"] != "retelling":
        raise UserError("当前阶段不能修改复述")
    db.update("sessions", session_id, {"retelling": retelling.strip(), "status": "need_questions"})


def _snip(results: list[dict], n: int = 500) -> list[dict]:
    return [{"page": r["page"], "text": r["text"][:n]} for r in results]


def generate_session_questions(session_id: int) -> int:
    s = get_session_row(session_id)
    if s["status"] not in ("need_questions",):
        raise UserError("当前阶段不能生成题目")
    db.update("sessions", session_id, {"status": "generating"})
    try:
        n = _generate(s)
    except Exception:
        db.update("sessions", session_id, {"status": "need_questions"})
        raise
    db.update("sessions", session_id, {"status": "answering"})
    return n


def _generate(s: dict) -> int:
    cs = get_checkpoint_set(s["checkpoint_set_id"])
    analysis = cs["data"]
    cps = analysis["checkpoints"]
    cp_ids = {c["id"] for c in cps}
    core_ids = {c["id"] for c in cps if c["level"] == "core"}
    personalization = personalization_for_generation()
    index = pdf_utils.PaperIndex(get_pages(s["paper_id"]))

    if s["stage"] in ("initial", "delayed") and s.get("retelling"):
        sys_, user = prompts.analyze_retelling(analysis, cps, s["retelling"])
        ra = llm.call_json(sys_, user, RetellingAnalysis, "analyze_retelling").model_dump()
    else:
        ra = None

    if s["stage"] == "initial":
        n_min, n_max = N_MIN, N_MAX
        snippets = {c["id"]: _snip(index.search(c["title"] + " " + c["focus"], 1)) for c in cps}
        sys_, user = prompts.generate_questions(analysis, cps, ra, personalization, N_TARGET, n_min, n_max, snippets)
        must_cover = set(core_ids)
        if ra:  # 有复述时，主线检查点主要由复述判断，不强制单独出题
            must_cover -= {c["id"] for c in cps if c["dimension"] == "storyline"}
    else:
        targets, must_cover = _retest_targets(s, cps)
        n_min = min(10, max(3, len(targets)))
        n_max = min(N_MAX, n_min + 3)
        sys_, user = prompts.generate_retest_questions(analysis, targets, s["stage"], personalization, n_min, n_max)

    def check(qs: QuestionSet) -> list[str]:
        probs = []
        unknown = {i for q in qs.questions for i in q.checkpoint_ids} - cp_ids
        if unknown:
            probs.append(f"引用了不存在的检查点 {sorted(unknown)}")
        covered = {i for q in qs.questions for i in q.checkpoint_ids}
        miss = must_cover - covered
        if miss:
            probs.append(f"以下必须覆盖的检查点没有题目：{sorted(miss)}")
        if not (n_min <= len(qs.questions) <= n_max):
            probs.append(f"题目数量为 {len(qs.questions)}，应在 {n_min}–{n_max} 之间")
        return probs

    qs = llm.call_json(sys_, user, QuestionSet, f"questions_{s['stage']}", extra_check=check)
    questions = [q for q in qs.questions if set(q.checkpoint_ids) & cp_ids][:N_MAX]
    covered = {i for q in questions for i in q.checkpoint_ids}
    with db.tx() as conn:
        conn.execute("DELETE FROM questions WHERE session_id=?", (s["id"],))
        for i, q in enumerate(questions, 1):
            conn.execute(
                "INSERT INTO questions (session_id, idx, text, checkpoint_ids_json, qtype, level, reason) "
                "VALUES (?,?,?,?,?,?,?)",
                (s["id"], i, q.text, db.jdump([c for c in q.checkpoint_ids if c in cp_ids]), q.qtype, q.level, q.reason))
    db.update("sessions", s["id"], {
        "retelling_analysis_json": db.jdump(ra) if ra else None,
        "personalization_json": db.jdump({**personalization, "uncovered_required": sorted(must_cover - covered)}),
    })
    return len(questions)


def _retest_targets(s: dict, cps: list[dict]) -> tuple[list[dict], set[str]]:
    cp_by_id = {c["id"]: c for c in cps}
    if s["stage"] == "retest":
        parent_g = latest_grading(s["parent_session_id"], "independent")
        if not parent_g:
            raise UserError("上一轮测试没有评分记录")
        levels = parent_g["scores"]["checkpoint_levels"]
        unclear_q = {g["question_id"] for g in parent_g["result"]["question_grades"] if g["verdict"] == "unclear"}
        ids = [cid for cid, lv in levels.items() if lv is not None and lv <= 2 and cid in cp_by_id]
        for q in db.q("SELECT * FROM questions WHERE session_id=?", (s["parent_session_id"],)):
            if q["id"] in unclear_q:
                ids += [c for c in db.jload(q["checkpoint_ids_json"], []) if c not in ids]
        if not ids:
            ids = [cid for cid, lv in levels.items() if lv is not None and lv <= 3 and cid in cp_by_id]
        if not ids:
            raise UserError("上一轮所有已检查的检查点都达到 4 级，暂不需要回读复测；可以稍后进行延迟复测。")
        hist_sessions = [s["parent_session_id"]]
    else:
        # 延迟复测：所有核心检查点 + 本论文历史上薄弱过的检查点
        ids = [c["id"] for c in cps if c["level"] == "core"]
        for g in db.q("SELECT g.scores_json FROM gradings g JOIN sessions s ON s.id=g.session_id "
                      "WHERE s.paper_id=? AND s.stage <> 'sample' AND g.answer_kind='independent'", (s["paper_id"],)):
            for cid, lv in db.jload(g["scores_json"], {}).get("checkpoint_levels", {}).items():
                if lv is not None and lv <= 2 and cid in cp_by_id and cid not in ids:
                    ids.append(cid)
        hist_sessions = [r["id"] for r in db.q("SELECT id FROM sessions WHERE paper_id=? AND stage <> 'sample' AND id<>?",
                                                 (s["paper_id"], s["id"]))]
    prev_q: dict[str, list[str]] = {}
    if hist_sessions:
        marks = ",".join("?" * len(hist_sessions))
        for q in db.q(f"SELECT text, checkpoint_ids_json FROM questions WHERE session_id IN ({marks})", hist_sessions):
            for c in db.jload(q["checkpoint_ids_json"], []):
                prev_q.setdefault(c, []).append(q["text"])
    targets = []
    for cid in ids:
        c = cp_by_id[cid]
        targets.append({"id": cid, "title": c["title"], "level": c["level"], "focus": c["focus"],
                        "key_points": c["key_points"], "author_explained": c.get("author_explained", True),
                        "previous_questions": prev_q.get(cid, [])[-3:]})
    return targets, set(ids)


def save_answers(session_id: int, answers: list[dict]) -> None:
    """保存独立作答（提交前可反复保存草稿）。"""
    s = get_session_row(session_id)
    if s["status"] != "answering":
        raise UserError("当前阶段不能修改独立作答")
    qids = {q["id"] for q in db.q("SELECT id FROM questions WHERE session_id=?", (session_id,))}
    with db.tx() as conn:
        for a in answers:
            qid = int(a["question_id"])
            if qid not in qids:
                continue
            conf = a.get("confidence")
            conf = int(conf) if conf not in (None, "") else None
            if conf is not None and not 1 <= conf <= 5:
                raise UserError("自信程度应在 1–5 之间")
            conn.execute("DELETE FROM answers WHERE question_id=? AND kind='independent'", (qid,))
            conn.execute("INSERT INTO answers (question_id, kind, text, confidence, created_at) VALUES (?,?,?,?,?)",
                         (qid, "independent", (a.get("text") or "").strip(), conf, db.now()))


def submit_session(session_id: int) -> None:
    s = get_session_row(session_id)
    if s["status"] != "answering":
        raise UserError("当前阶段不能提交")
    db.update("sessions", session_id, {"status": "grading", "submitted_at": s["submitted_at"] or db.now()})


def run_first_grading(session_id: int) -> int:
    try:
        gid = grade_session(session_id, "independent", reason="首次评分")
    except Exception:
        db.update("sessions", session_id, {"status": "answering"})
        raise
    db.update("sessions", session_id, {"status": "graded", "finished_at": db.now()})
    return gid


# ====================================================================== 批改与评分

def _session_questions(session_id: int) -> list[dict]:
    qs = db.q("SELECT * FROM questions WHERE session_id=? ORDER BY idx", (session_id,))
    for q in qs:
        q["checkpoint_ids"] = db.jload(q.pop("checkpoint_ids_json"), [])
        q["answers"] = db.q("SELECT * FROM answers WHERE question_id=? ORDER BY id", (q["id"],))
        q["hints"] = db.q("SELECT * FROM hints WHERE question_id=? ORDER BY level", (q["id"],))
        ind = [a for a in q["answers"] if a["kind"] == "independent"]
        q["independent"] = ind[-1] if ind else None
        hin = [a for a in q["answers"] if a["kind"] == "hinted"]
        q["hinted"] = hin[-1] if hin else None
    return qs


def _review_notes(session_id: int) -> list[str]:
    rows = db.q("SELECT d.*, q.idx FROM disputes d JOIN questions q ON q.id=d.question_id "
                "WHERE q.session_id=? AND d.decision IN ('regrade','invalidate_question')", (session_id,))
    return [f"第 {r['idx']} 题（question_id={r['question_id']}）学习者异议：{r['text']}；复核结论：{r['decision']}，{r['explanation']}"
            for r in rows]


def grade_session(session_id: int, answer_kind: str = "independent", rubric_id: int | None = None,
                  reason: str = "首次评分") -> int:
    s = personal_session(session_id)
    rub = get_rubric(rubric_id)
    rubric = rub["data"]
    cs = get_checkpoint_set(s["checkpoint_set_id"])
    analysis = cs["data"]
    cps = analysis["checkpoints"]
    cp_by_id = {c["id"]: c for c in cps}
    questions = [q for q in _session_questions(session_id) if not q["invalid"]]
    index = pdf_utils.PaperIndex(get_pages(s["paper_id"]))

    qa, snippets, q_for_score = [], {}, []
    for q in questions:
        ans = q["independent"]
        source = "independent"
        if answer_kind == "hinted" and q["hinted"]:
            ans, source = q["hinted"], "hinted"
        qa.append({"question_id": q["id"], "question": q["text"], "checkpoint_ids": q["checkpoint_ids"],
                   "answer": (ans or {}).get("text") or "（未作答）",
                   "answer_source": source if answer_kind == "hinted" else None})
        kp = " ".join(" ".join(cp_by_id[c]["key_points"]) for c in q["checkpoint_ids"] if c in cp_by_id)
        snippets[str(q["id"])] = _snip(index.search(q["text"] + " " + kp, 2), 600)
        q_for_score.append({"id": q["id"], "confidence": (q["independent"] or {}).get("confidence")})
    if not qa:
        raise UserError("没有有效题目可以批改")

    valid_qids = {q["id"] for q in questions}
    probed = {c for q in questions for c in q["checkpoint_ids"]}

    def check(r: GradingResult) -> list[str]:
        missing = valid_qids - {g.question_id for g in r.question_grades}
        return [f"以下题目缺少批改：{sorted(missing)}"] if missing else []

    sys_, user = prompts.grade(rubric, analysis, cps, s.get("retelling"), qa, snippets, _review_notes(session_id))
    res = llm.call_json(sys_, user, GradingResult, "grade", extra_check=check).model_dump()

    # ---- 程序侧清洗：只保留有效题目与有证据的判级
    res["question_grades"] = [g for g in res["question_grades"] if g["question_id"] in valid_qids]
    judgments = []
    for j in res["checkpoint_judgments"]:
        if j["checkpoint_id"] not in cp_by_id:
            continue
        j["evidence_question_ids"] = [i for i in j["evidence_question_ids"] if i in valid_qids]
        has_evidence = j["checkpoint_id"] in probed or j["evidence_question_ids"] or (
            j["uses_retelling"] and s.get("retelling"))
        if not has_evidence and j["level"] is not None:
            j["rationale"] = f"[程序标记] 本次测试未涉及该检查点，原判级 {j['level']} 不予采用。" + j["rationale"]
            j["level"] = None
        judgments.append(j)
    # 题目明确考查了该检查点、但所有相关题目都未作答 → 0 级，而不是“证据不足”（否则跳题反而不扣分）
    answered: dict[str, list[bool]] = {}
    for item in qa:
        filled = item["answer"] != "（未作答）" and bool(item["answer"].strip())
        for c in item["checkpoint_ids"]:
            answered.setdefault(c, []).append(filled)
    jmap = {j["checkpoint_id"]: j for j in judgments}
    for cid, flags in answered.items():
        if cid not in cp_by_id or any(flags):
            continue
        j = jmap.get(cid)
        if j is None:
            j = {"checkpoint_id": cid, "level": None, "evidence_question_ids": [], "uses_retelling": False, "rationale": ""}
            judgments.append(j)
        if j["level"] is None and not (j["uses_retelling"] and s.get("retelling")):
            j["level"] = 0
            j["evidence_question_ids"] = [item["question_id"] for item in qa if cid in item["checkpoint_ids"]]
            j["rationale"] = "[程序标记] 相关题目均未作答，记为 0 级。" + j["rationale"]
    res["checkpoint_judgments"] = judgments
    obs = []
    for o in res.pop("observations", []):
        qids = [i for i in o["question_ids"] if i in valid_qids]
        if o["tag"] in GENERAL_TAGS and qids:
            o["question_ids"] = qids
            obs.append(o)
    res["observations"] = obs

    scores = scoring.compute_scores(rubric, cps, judgments, res["question_grades"], q_for_score)
    gid = db.insert("gradings", {
        "session_id": session_id, "answer_kind": answer_kind, "rubric_version_id": rub["id"],
        "checkpoint_set_id": cs["id"], "model_json": db.jdump(config.model_signature()),
        "reason": reason, "result_json": db.jdump(res), "scores_json": db.jdump(scores), "created_at": db.now(),
    })
    if answer_kind == "independent":
        ans_by_q = {q["id"]: (q["independent"] or {}).get("text", "") for q in questions}
        for o in obs:
            db.insert("observations", {
                "paper_id": s["paper_id"], "session_id": session_id, "grading_id": gid, "tag": o["tag"],
                "polarity": o["polarity"], "description": o["description"],
                "evidence_json": db.jdump([{"question_id": i, "answer_excerpt": (ans_by_q.get(i) or "")[:200]}
                                           for i in o["question_ids"]]),
                "created_at": db.now(),
            })
    return gid


def latest_grading(session_id: int, answer_kind: str = "independent", rubric_id: int | None = None) -> dict | None:
    sql = "SELECT * FROM gradings WHERE session_id=? AND answer_kind=?"
    params: list = [session_id, answer_kind]
    if rubric_id:
        sql += " AND rubric_version_id=?"
        params.append(rubric_id)
    row = db.q1(sql + " ORDER BY id DESC LIMIT 1", params)
    return _grading_full(row) if row else None


def _grading_full(row: dict) -> dict:
    row["result"] = db.jload(row.pop("result_json"), {})
    row["scores"] = db.jload(row.pop("scores_json"), {})
    row["model"] = db.jload(row.pop("model_json"), {})
    rv = db.q1("SELECT version FROM rubric_versions WHERE id=?", (row["rubric_version_id"],))
    row["rubric_version"] = rv["version"] if rv else None
    cv = db.q1("SELECT version FROM checkpoint_sets WHERE id=?", (row["checkpoint_set_id"],))
    row["checkpoint_version"] = cv["version"] if cv else None
    return row


def get_grading(gid: int) -> dict:
    row = db.q1("SELECT * FROM gradings WHERE id=?", (gid,))
    if not row:
        raise LookupError("评分记录不存在")
    return _grading_full(row)


# ====================================================================== 提示与提示后作答

def request_hint(question_id: int) -> dict:
    q = db.q1("SELECT * FROM questions WHERE id=?", (question_id,))
    if not q:
        raise LookupError("题目不存在")
    s = personal_session(q["session_id"])
    if s["status"] != "graded":
        raise UserError("请先完成本轮独立作答并查看批改，再进入辅导提示（保证首次独立回答不受提示影响）。")
    existing = db.q("SELECT level FROM hints WHERE question_id=?", (question_id,))
    level = len(existing) + 1
    if level > 3:
        raise UserError("已给出完整解释")
    cs = get_checkpoint_set(s["checkpoint_set_id"])
    cp_ids = db.jload(q["checkpoint_ids_json"], [])
    cps = [c for c in cs["data"]["checkpoints"] if c["id"] in cp_ids]
    ans = db.q1("SELECT text FROM answers WHERE question_id=? ORDER BY id DESC LIMIT 1", (question_id,))
    g = latest_grading(s["id"])
    qg = next((x for x in (g or {}).get("result", {}).get("question_grades", []) if x["question_id"] == question_id), None)
    index = pdf_utils.PaperIndex(get_pages(s["paper_id"]))
    sys_, user = prompts.hint(q["text"], cps, (ans or {}).get("text"), qg, level, _snip(index.search(q["text"], 3), 600))
    h = llm.call_json(sys_, user, Hint, f"hint_{level}")
    hid = db.insert("hints", {"question_id": question_id, "level": level, "text": h.text, "created_at": db.now()})
    return {"id": hid, "level": level, "text": h.text}


def submit_hinted_answer(question_id: int, text: str, confidence: int | None) -> int:
    q = db.q1("SELECT session_id FROM questions WHERE id=?", (question_id,))
    if not q:
        raise LookupError("题目不存在")
    if personal_session(q["session_id"])["status"] != "graded":
        raise UserError("请先完成独立作答")
    return db.insert("answers", {"question_id": question_id, "kind": "hinted", "text": text.strip(),
                                 "confidence": confidence, "created_at": db.now()})


# ====================================================================== 异议

def handle_dispute(question_id: int, text: str) -> dict:
    q = db.q1("SELECT * FROM questions WHERE id=?", (question_id,))
    if not q:
        raise LookupError("题目不存在")
    s = personal_session(q["session_id"])
    g = latest_grading(s["id"])
    qg = next((x for x in (g or {}).get("result", {}).get("question_grades", []) if x["question_id"] == question_id), None)
    cs = get_checkpoint_set(s["checkpoint_set_id"])
    cp_ids = db.jload(q["checkpoint_ids_json"], [])
    cps = [c for c in cs["data"]["checkpoints"] if c["id"] in cp_ids]
    ans = db.q1("SELECT text FROM answers WHERE question_id=? AND kind='independent' ORDER BY id DESC LIMIT 1",
                (question_id,))
    index = pdf_utils.PaperIndex(get_pages(s["paper_id"]))
    did = db.insert("disputes", {"question_id": question_id, "grading_id": g["id"] if g else None, "text": text,
                                 "created_at": db.now()})
    sys_, user = prompts.review_dispute(q["text"], cps, (ans or {}).get("text"), qg, text,
                                        _snip(index.search(q["text"] + " " + text, 3), 600))
    rv = llm.call_json(sys_, user, DisputeReview, "dispute")
    db.update("disputes", did, {"decision": rv.decision, "explanation": rv.explanation})
    new_gid = None
    if rv.decision == "invalidate_question":
        db.update("questions", question_id, {"invalid": 1, "invalid_reason": f"异议 #{did}：{rv.explanation}"})
    if rv.decision in ("invalidate_question", "regrade") and s["status"] == "graded":
        new_gid = grade_session(s["id"], "independent", g["rubric_version_id"] if g else None,
                                reason=f"异议 #{did} 修订（{rv.decision}）")
        db.update("disputes", did, {"new_grading_id": new_gid})
    return {"dispute_id": did, "decision": rv.decision, "explanation": rv.explanation, "new_grading_id": new_gid}


# ====================================================================== 评分标准与历史重评

def regrade_all(rubric_id: int, reason: str, only_session_ids: list[int] | None = None) -> dict:
    sessions = db.q("SELECT id FROM sessions WHERE status='graded' AND stage <> 'sample' ORDER BY id")
    ids = [s["id"] for s in sessions if not only_session_ids or s["id"] in only_session_ids]
    done, failed = [], []
    for sid in ids:
        try:
            done.append({"session_id": sid, "grading_id": grade_session(sid, "independent", rubric_id, reason)})
        except Exception as e:  # noqa: BLE001
            failed.append({"session_id": sid, "error": str(e)})
    return {"done": done, "failed": failed}


# ====================================================================== 汇总视图

def session_summary(s: dict) -> dict:
    g = latest_grading(s["id"])
    return {
        "simulation": simulation_info(s),
        **{k: s[k] for k in ("id", "paper_id", "stage", "status", "parent_session_id", "started_at",
                             "submitted_at", "finished_at", "checkpoint_set_id")},
        "total": g["scores"]["total"] if g else None,
        "complete": g["scores"]["complete"] if g else None,
        "rubric_version": g["rubric_version"] if g else None,
        "n_questions": (db.q1("SELECT COUNT(*) n FROM questions WHERE session_id=?", (s["id"],)) or {}).get("n", 0),
    }


def simulation_info(s: dict) -> dict | None:
    if s["stage"] == "sample":
        return db.jload(s.get("personalization_json"), {}).get("simulation")
    return None


def stats(rubric_id: int | None, stage: str | None) -> dict:
    """按统一的评分标准版本与测试阶段比较各论文表现。"""
    rub = get_rubric(rubric_id)
    rows = []
    sql = "SELECT s.*, p.title FROM sessions s JOIN papers p ON p.id=s.paper_id WHERE s.status='graded'"
    if stage != "sample":
        sql += " AND s.stage <> 'sample'"
    params: list = []
    if stage:
        sql += " AND s.stage=?"
        params.append(stage)
    for s in db.q(sql + " ORDER BY s.id", params):
        g = latest_grading(s["id"], "independent", rub["id"])
        dur = None
        if s["stage"] != "sample" and s["submitted_at"] and s["started_at"]:
            from datetime import datetime
            dur = round((datetime.fromisoformat(s["submitted_at"]) - datetime.fromisoformat(s["started_at"])).total_seconds() / 60, 1)
        rows.append({
            "simulation": simulation_info(s),
            "session_id": s["id"], "paper_id": s["paper_id"], "title": s["title"], "stage": s["stage"],
            "date": s["started_at"], "minutes": dur,
            "graded_with_this_rubric": bool(g),
            "total": g["scores"]["total"] if g else None,
            "complete": g["scores"]["complete"] if g else None,
            "dimensions": {d["key"]: d["score"] for d in g["scores"]["dimensions"]} if g else {},
            "core_coverage": g["scores"]["core_coverage"] if g else None,
        })
    return {"rubric": {"id": rub["id"], "version": rub["version"],
                       "dimensions": [{"key": d["key"], "name": d["name"], "weight": d["weight"]}
                                      for d in rub["data"]["dimensions"]]},
            "rows": rows}


def export_all() -> dict:
    tables = ["papers", "checkpoint_sets", "rubric_versions", "sessions", "questions", "answers", "hints",
              "gradings", "disputes", "observations"]
    out: dict[str, Any] = {"exported_at": db.now(), "includes_sample_sessions": False}
    personal = "SELECT id FROM sessions WHERE stage <> 'sample'"
    questions = f"SELECT id FROM questions WHERE session_id IN ({personal})"
    filters = {
        "sessions": "stage <> 'sample'",
        **{t: f"session_id IN ({personal})" for t in ("questions", "gradings", "observations")},
        **{t: f"question_id IN ({questions})" for t in ("answers", "hints", "disputes")},
    }
    for t in tables:
        rows = db.q(f"SELECT * FROM {t} WHERE {filters.get(t, '1')}")
        for r in rows:
            for k in list(r):
                if k.endswith("_json"):
                    r[k[:-5]] = db.jload(r.pop(k))
        out[t] = rows
    out["llm_calls"] = db.q("SELECT id, purpose, model, prompt_chars, duration_sec, ok, error, created_at FROM llm_calls")
    out["profile"] = compute_profile()
    return out


def delete_paper(paper_id: int) -> None:
    p = get_paper(paper_id)
    sids = [r["id"] for r in db.q("SELECT id FROM sessions WHERE paper_id=?", (paper_id,))]
    with db.tx() as conn:
        for sid in sids:
            qids = [r[0] for r in conn.execute("SELECT id FROM questions WHERE session_id=?", (sid,)).fetchall()]
            for qid in qids:
                conn.execute("DELETE FROM answers WHERE question_id=?", (qid,))
                conn.execute("DELETE FROM hints WHERE question_id=?", (qid,))
                conn.execute("DELETE FROM disputes WHERE question_id=?", (qid,))
            conn.execute("DELETE FROM questions WHERE session_id=?", (sid,))
            conn.execute("DELETE FROM gradings WHERE session_id=?", (sid,))
        conn.execute("DELETE FROM observations WHERE paper_id=?", (paper_id,))
        conn.execute("DELETE FROM sessions WHERE paper_id=?", (paper_id,))
        conn.execute("DELETE FROM checkpoint_sets WHERE paper_id=?", (paper_id,))
        conn.execute("DELETE FROM pages WHERE paper_id=?", (paper_id,))
        conn.execute("DELETE FROM papers WHERE id=?", (paper_id,))
    paper_path(p).unlink(missing_ok=True)


