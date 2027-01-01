"""FastAPI 入口：REST 接口 + 静态网页。

启动：python -m uvicorn app.main:app --port 8000   （或运行 run.bat）
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, db, llm, pdf_utils, services
from .rubric import get_rubric, validate_rubric
from .schemas import GENERAL_TAGS
from .services import UserError

STATIC_DIR = config.ROOT_DIR / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    services.recover_interrupted()
    yield


app = FastAPI(title="论文理解测试助手", lifespan=lifespan)


@app.exception_handler(UserError)
async def _user_error(_req: Request, exc: UserError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(LookupError)
async def _not_found(_req: Request, exc: LookupError):
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(llm.LLMError)
async def _llm_error(_req: Request, exc: llm.LLMError):
    return JSONResponse(status_code=502, content={"detail": str(exc)})


# ------------------------------------------------------------------ 设置

class SettingsIn(BaseModel):
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    model: Optional[str] = None
    temperature: Optional[float] = None
    json_mode: Optional[bool] = None
    timeout: Optional[int] = None
    max_tokens: Optional[int] = None
    max_paper_chars: Optional[int] = None


@app.get("/api/settings")
def get_settings():
    return config.public_config()


@app.post("/api/settings")
def post_settings(body: SettingsIn):
    config.save_config({k: v for k, v in body.model_dump().items() if v is not None})
    return config.public_config()


@app.post("/api/settings/test")
def test_settings():
    try:
        return llm.test_connection()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"连接失败：{e}") from e


# ------------------------------------------------------------------ 任务

@app.get("/api/jobs/{job_id}")
def job_status(job_id: int):
    j = db.q1("SELECT * FROM jobs WHERE id=?", (job_id,))
    if not j:
        raise HTTPException(404, "任务不存在")
    j["result"] = db.jload(j.pop("result_json"))
    return j


# ------------------------------------------------------------------ 论文

@app.get("/api/papers")
def list_papers():
    papers = db.q("SELECT id, title, filename, num_pages, created_at FROM papers ORDER BY id DESC")
    for p in papers:
        cs = services.latest_checkpoint_set(p["id"])
        p["analyzed"] = bool(cs)
        p["job"] = services.latest_job("paper", p["id"])
        sessions = db.q("SELECT * FROM sessions WHERE paper_id=? ORDER BY id", (p["id"],))
        p["n_sessions"] = sum(s["stage"] != "sample" for s in sessions)
        p["sample_id"] = next((s["id"] for s in sessions if s["stage"] == "sample"), None)
        last = None
        for s in sessions:
            if s["stage"] == "initial" and s["status"] == "graded":
                g = services.latest_grading(s["id"])
                if g:
                    last = {"total": g["scores"]["total"], "complete": g["scores"]["complete"],
                            "rubric_version": g["rubric_version"]}
        p["initial_score"] = last
    return papers


@app.post("/api/papers")
async def upload_paper(file: UploadFile = File(...)):
    data = await file.read()
    pid = services.import_paper(data, file.filename or "paper.pdf")
    job_id = services.start_job("analyze_paper", "paper", pid, lambda: {"checkpoint_set_id": services.analyze_paper(pid)})
    return {"paper_id": pid, "job_id": job_id}


@app.post("/api/papers/{paper_id}/analyze")
def reanalyze(paper_id: int):
    services.get_paper(paper_id)
    job_id = services.start_job("analyze_paper", "paper", paper_id,
                                lambda: {"checkpoint_set_id": services.analyze_paper(paper_id)})
    return {"job_id": job_id}


@app.get("/api/papers/{paper_id}")
def paper_detail(paper_id: int):
    p = services.get_paper(paper_id)
    p["checkpoint_set"] = services.latest_checkpoint_set(paper_id)
    p["checkpoint_versions"] = db.q("SELECT id, version, created_at, note FROM checkpoint_sets WHERE paper_id=? "
                                    "ORDER BY version DESC", (paper_id,))
    p["job"] = services.latest_job("paper", paper_id)
    p["sessions"] = [services.session_summary(s) for s in
                     db.q("SELECT * FROM sessions WHERE paper_id=? ORDER BY id DESC", (paper_id,))]
    return p


@app.delete("/api/papers/{paper_id}")
def delete_paper(paper_id: int):
    services.delete_paper(paper_id)
    return {"ok": True}


@app.get("/api/papers/{paper_id}/pages/{page_no}.png")
def page_image(paper_id: int, page_no: int):
    p = services.get_paper(paper_id)
    if not 1 <= page_no <= p["num_pages"]:
        raise HTTPException(404, "页码超出范围")
    png = pdf_utils.render_page_png(services.paper_path(p), page_no)
    return Response(content=png, media_type="image/png", headers={"Cache-Control": "max-age=86400"})


@app.get("/api/papers/{paper_id}/pages/{page_no}")
def page_text(paper_id: int, page_no: int):
    row = db.q1("SELECT text FROM pages WHERE paper_id=? AND page_no=?", (paper_id, page_no))
    if not row:
        raise HTTPException(404, "页面不存在")
    return {"page": page_no, "text": row["text"]}


@app.get("/api/papers/{paper_id}/pdf")
def paper_pdf(paper_id: int):
    p = services.get_paper(paper_id)
    return FileResponse(services.paper_path(p), media_type="application/pdf")


@app.get("/api/papers/{paper_id}/search")
def search(paper_id: int, q: str):
    return pdf_utils.PaperIndex(services.get_pages(paper_id)).search(q, 5)


# ------------------------------------------------------------------ 测试会话

class StartSessionIn(BaseModel):
    stage: str = "initial"
    parent_session_id: Optional[int] = None


@app.post("/api/papers/{paper_id}/sessions")
def start_session(paper_id: int, body: StartSessionIn):
    sid = services.start_session(paper_id, body.stage, body.parent_session_id)
    job_id = None
    if body.stage == "retest":
        job_id = services.start_job("generate_questions", "session", sid,
                                    lambda: {"n": services.generate_session_questions(sid)})
    return {"session_id": sid, "job_id": job_id}


@app.get("/api/sessions/{session_id}")
def session_detail(session_id: int):
    s = services.get_session_row(session_id)
    s["retelling_analysis"] = db.jload(s.pop("retelling_analysis_json"))
    s["personalization"] = db.jload(s.pop("personalization_json"))
    paper = services.get_paper(s["paper_id"])
    s["paper"] = {"id": paper["id"], "title": paper["title"], "num_pages": paper["num_pages"]}
    cs = services.get_checkpoint_set(s["checkpoint_set_id"])
    s["checkpoints"] = cs["data"]["checkpoints"]
    s["checkpoint_version"] = cs["version"]
    graded = s["status"] == "graded"
    qs = services._session_questions(session_id)
    if not graded:  # 作答阶段不下发提示与已有批改
        for q in qs:
            q["hints"] = []
    s["questions"] = qs
    s["job"] = services.latest_job("session", session_id)
    gradings = db.q("SELECT id, answer_kind, rubric_version_id, reason, created_at, scores_json FROM gradings "
                    "WHERE session_id=? ORDER BY id DESC", (session_id,))
    for g in gradings:
        sc = db.jload(g.pop("scores_json"), {})
        g["total"], g["complete"] = sc.get("total"), sc.get("complete")
        rv = db.q1("SELECT version FROM rubric_versions WHERE id=?", (g["rubric_version_id"],))
        g["rubric_version"] = rv["version"] if rv else None
    s["gradings"] = gradings
    s["disputes"] = db.q("SELECT d.* FROM disputes d JOIN questions q ON q.id=d.question_id WHERE q.session_id=? "
                         "ORDER BY d.id", (session_id,))
    s["children"] = db.q("SELECT id, stage, status, started_at, personalization_json "
                         "FROM sessions WHERE parent_session_id=?", (session_id,))
    for child in s["children"]:
        child["simulation"] = services.simulation_info(child)
        child.pop("personalization_json")
    return s


class RetellingIn(BaseModel):
    text: str = ""


@app.post("/api/sessions/{session_id}/retelling")
def post_retelling(session_id: int, body: RetellingIn):
    services.submit_retelling(session_id, body.text)
    job_id = services.start_job("generate_questions", "session", session_id,
                                lambda: {"n": services.generate_session_questions(session_id)})
    return {"job_id": job_id}


@app.post("/api/sessions/{session_id}/generate")
def regenerate(session_id: int):
    job_id = services.start_job("generate_questions", "session", session_id,
                                lambda: {"n": services.generate_session_questions(session_id)})
    return {"job_id": job_id}


class AnswerIn(BaseModel):
    question_id: int
    text: str = ""
    confidence: Optional[int] = None


class AnswersIn(BaseModel):
    answers: list[AnswerIn]
    submit: bool = False


@app.post("/api/sessions/{session_id}/answers")
def post_answers(session_id: int, body: AnswersIn):
    services.save_answers(session_id, [a.model_dump() for a in body.answers])
    if not body.submit:
        return {"saved": True}
    services.submit_session(session_id)
    job_id = services.start_job("grade", "session", session_id,
                                lambda: {"grading_id": services.run_first_grading(session_id)})
    return {"saved": True, "job_id": job_id}


@app.post("/api/sessions/{session_id}/regrade")
def regrade_session(session_id: int, answer_kind: str = "independent", rubric_id: Optional[int] = None):
    s = services.personal_session(session_id)
    if s["status"] != "graded":
        raise UserError("会话尚未完成首次评分")
    if answer_kind not in ("independent", "hinted"):
        raise UserError("answer_kind 无效")
    reason = "提示后作答评分" if answer_kind == "hinted" else "手动重评"
    job_id = services.start_job("grade", "session", session_id,
                                lambda: {"grading_id": services.grade_session(session_id, answer_kind, rubric_id, reason)})
    return {"job_id": job_id}


@app.get("/api/gradings/{grading_id}")
def grading_detail(grading_id: int):
    return services.get_grading(grading_id)


# ------------------------------------------------------------------ 提示 / 提示后作答 / 异议

@app.post("/api/questions/{question_id}/hint")
def post_hint(question_id: int):
    return services.request_hint(question_id)


class HintedAnswerIn(BaseModel):
    text: str
    confidence: Optional[int] = None


@app.post("/api/questions/{question_id}/hinted_answer")
def post_hinted_answer(question_id: int, body: HintedAnswerIn):
    return {"answer_id": services.submit_hinted_answer(question_id, body.text, body.confidence)}


class DisputeIn(BaseModel):
    text: str


@app.post("/api/questions/{question_id}/dispute")
def post_dispute(question_id: int, body: DisputeIn):
    q = db.q1("SELECT session_id FROM questions WHERE id=?", (question_id,))
    if not q:
        raise HTTPException(404, "题目不存在")
    if not body.text.strip():
        raise UserError("请填写异议理由")
    services.personal_session(q["session_id"])
    job_id = services.start_job("dispute", "session", q["session_id"],
                                lambda: services.handle_dispute(question_id, body.text.strip()))
    return {"job_id": job_id}


# ------------------------------------------------------------------ 长期记录 / 统计 / 导出

@app.get("/api/profile")
def profile():
    return {**services.compute_profile(), "tag_defs": GENERAL_TAGS}


@app.get("/api/stats")
def get_stats(rubric_id: Optional[int] = None, stage: Optional[str] = "initial"):
    return services.stats(rubric_id, stage or None)


@app.get("/api/export")
def export():
    data = services.export_all()
    return JSONResponse(data, headers={"Content-Disposition": f'attachment; filename="paper_coach_export_{db.now()[:10]}.json"'})


@app.get("/api/llm_calls")
def llm_calls(limit: int = 50):
    return db.q("SELECT id, purpose, model, prompt_chars, duration_sec, ok, error, created_at FROM llm_calls "
                "ORDER BY id DESC LIMIT ?", (limit,))


# ------------------------------------------------------------------ 评分标准版本

@app.get("/api/rubrics")
def rubrics():
    rows = db.q("SELECT * FROM rubric_versions ORDER BY version DESC")
    for r in rows:
        r["data"] = db.jload(r.pop("data_json"))
        r["n_gradings"] = db.q1("SELECT COUNT(*) n FROM gradings g JOIN sessions s ON s.id=g.session_id "
                                "WHERE s.stage <> 'sample' AND g.rubric_version_id=?", (r["id"],))["n"]
    return rows


class RubricIn(BaseModel):
    data: dict
    change_reason: str


@app.post("/api/rubrics")
def create_rubric(body: RubricIn):
    if not body.change_reason.strip():
        raise UserError("请填写修改原因")
    try:
        data = validate_rubric(body.data)
    except ValueError as e:
        raise UserError(f"评分标准格式错误：{e}") from e
    ver = db.q1("SELECT MAX(version) v FROM rubric_versions")["v"] or 0
    rid = db.insert("rubric_versions", {"version": ver + 1, "data_json": db.jdump(data),
                                        "change_reason": body.change_reason.strip(), "active": 0,
                                        "created_at": db.now()})
    return {"id": rid, "version": ver + 1}


@app.post("/api/rubrics/{rubric_id}/activate")
def activate_rubric(rubric_id: int):
    get_rubric(rubric_id)
    with db.tx() as conn:
        conn.execute("UPDATE rubric_versions SET active=0")
        conn.execute("UPDATE rubric_versions SET active=1 WHERE id=?", (rubric_id,))
    return {"ok": True}


class RegradeAllIn(BaseModel):
    reason: str = ""
    session_ids: Optional[list[int]] = None


@app.post("/api/rubrics/{rubric_id}/regrade")
def regrade_with_rubric(rubric_id: int, body: RegradeAllIn):
    rub = get_rubric(rubric_id)
    reason = body.reason.strip() or (f"标准 v{rub['version']} 试评" if body.session_ids else f"标准 v{rub['version']} 历史重评")
    job_id = services.start_job("regrade_all", "rubric", rubric_id,
                                lambda: services.regrade_all(rubric_id, reason, body.session_ids))
    return {"job_id": job_id}


# ------------------------------------------------------------------ 静态页面

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")
