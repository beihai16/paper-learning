/* 论文理解测试助手 —— 前端（原生 JS，hash 路由） */
"use strict";

const $app = document.getElementById("app");
let pollTimer = null;
let autosaveTimer = null;

// ------------------------------------------------------------------ 工具函数
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const list = (items, cls = "pts") => items && items.length ? `<ul class="${cls}">${items.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : "";
const fmtTime = (s) => (s ? s.replace("T", " ").slice(0, 16) : "");

async function api(path, opts = {}) {
  const init = { method: opts.method || "GET", headers: {} };
  if (opts.body instanceof FormData) init.body = opts.body;
  else if (opts.body !== undefined) { init.body = JSON.stringify(opts.body); init.headers["Content-Type"] = "application/json"; }
  const r = await fetch(path, init);
  let data = null;
  try { data = await r.json(); } catch (_) { /* empty */ }
  if (!r.ok) throw new Error((data && (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail))) || `请求失败 (${r.status})`);
  return data;
}

function toast(msg, bad = false) {
  const t = document.getElementById("toast");
  t.textContent = msg; t.className = "toast" + (bad ? " bad" : "");
  clearTimeout(t._h); t._h = setTimeout(() => (t.className = "toast hidden"), bad ? 6000 : 2500);
}

function modal(html) {
  document.getElementById("modal-body").innerHTML = html;
  document.getElementById("modal").classList.remove("hidden");
}
function closeModal() { document.getElementById("modal").classList.add("hidden"); }
document.querySelector(".modal-close").onclick = closeModal;
document.getElementById("modal").onclick = (e) => { if (e.target.id === "modal") closeModal(); };

/** 轮询后台任务，结束后调用回调 */
function pollJob(jobId, onDone, onError) {
  clearInterval(pollTimer);
  pollTimer = setInterval(async () => {
    try {
      const j = await api(`/api/jobs/${jobId}`);
      if (j.status === "done") { clearInterval(pollTimer); onDone && onDone(j); }
      else if (j.status === "error") { clearInterval(pollTimer); toast(j.message || "任务失败", true); onError && onError(j); }
    } catch (e) { clearInterval(pollTimer); toast(e.message, true); }
  }, 2000);
}

const STAGE = { initial: "初测", retest: "回读复测", delayed: "延迟复测", sample: "未标明阶段" };
const STATUS = { retelling: "待复述", need_questions: "待生成题目", generating: "生成题目中", answering: "作答中", grading: "批改中", graded: "已评分" };
const LEVEL = { core: "核心", deep: "深入", advanced: "进阶" };
const VERDICT = { correct: ["正确", "ok"], partial: ["部分正确", "warn"], incorrect: ["错误", "bad"], no_answer: ["未作答", "bad"], unclear: ["待确认", "info"] };
const VERIFY = { verified: ["原文已核对", "ok"], page_corrected: ["已核对·页码已修正", "ok"], approximate: ["近似匹配", "warn"], unverified: ["未能在原文中找到", "bad"] };
const TAG_LABEL = { storyline: "主线组织", design_rationale: "设计理由", component_relations: "模块关系", evidence_conclusion: "证据与结论", experimental_setup: "实验设置", assumptions_limits: "假设与局限", fact_vs_speculation: "事实与推测", formalism: "公式与形式化", prior_work_positioning: "相关工作定位", detail_recall: "关键细节记忆" };
const TAG_STATUS = { active: ["反复出现·加强检查", "bad"], candidate: ["单次证据·待确认", "warn"], improving: ["持续改善·回归正常", "ok"], strength: ["稳定优势", "ok"], candidate_strength: ["单次表现良好", "info"] };

function scoreBadge(total, complete) {
  if (total === null || total === undefined) return `<span class="badge">无</span>`;
  const cls = total >= 80 ? "ok" : total >= 60 ? "warn" : "bad";
  return `<span class="badge ${cls}">${total}${complete ? "" : " · 不完整"}</span>`;
}

// ------------------------------------------------------------------ 路由
const routes = [
  [/^#\/rounds$/, viewRounds, "rounds"],
  [/^#?\/?$/, viewPapers, "papers"],
  [/^#\/paper\/(\d+)$/, viewPaper, "papers"],
  [/^#\/session\/(\d+)$/, viewSession, "papers"],
  [/^#\/profile$/, viewProfile, "profile"],
  [/^#\/stats$/, viewStats, "stats"],
  [/^#\/rubrics$/, viewRubrics, "rubrics"],
  [/^#\/settings$/, viewSettings, "settings"],
];

async function router() {
  clearInterval(pollTimer); clearInterval(autosaveTimer);
  const h = location.hash || "#/";
  for (const [re, fn, nav] of routes) {
    const m = h.match(re);
    if (m) {
      document.querySelectorAll("[data-nav]").forEach((a) => a.classList.toggle("active", a.dataset.nav === nav));
      $app.innerHTML = `<div class="loading"><span class="spinner"></span>加载中…</div>`;
      try { await fn(...m.slice(1)); } catch (e) { $app.innerHTML = `<div class="notice bad">${esc(e.message)}</div>`; }
      return;
    }
  }
  $app.innerHTML = `<div class="notice bad">页面不存在</div>`;
}
window.addEventListener("hashchange", router);
router();

// ================================================================== 论文列表
async function viewPapers() {
  const [papers, settings] = await Promise.all([api("/api/papers"), api("/api/settings")]);
  const extras = papers.some((p) => p.sample_id) ? (await api("/api/stats?stage=sample")).rows : [];
  const extraCounts = new Map();
  for (const r of extras) extraCounts.set(r.paper_id, (extraCounts.get(r.paper_id) || 0) + 1);
  $app.innerHTML = `
    ${settings.api_key_set ? "" : `<div class="notice">尚未配置大模型 API，请先到 <a href="#/settings">设置</a> 填写接口地址、密钥和模型名。</div>`}
    <div class="card">
      <h2>导入论文</h2>
      <p class="muted small">建议在<strong>整篇读完论文之后</strong>再导入并测试。系统会提取正文和页码，分析论文并生成带原文依据的专属检查点（约 1–3 分钟）。</p>
      <div class="drop" id="drop">拖拽 PDF 到此处，或 <label class="btn">选择文件<input type="file" id="file" accept="application/pdf" hidden></label></div>
      <div id="upload-status" class="small" style="margin-top:8px"></div>
    </div>
    <div class="card">
      <div class="row"><h2 style="flex:1">我的论文</h2>${extras.length ? '<a href="#/rounds">四轮对比 →</a>' : ""}</div>
      ${papers.length ? `<table><thead><tr><th>标题</th><th>页数</th><th>状态</th><th>初测得分</th><th>测试记录</th><th>导入时间</th></tr></thead><tbody>
        ${papers.map((p) => `<tr>
          <td><a href="#/paper/${p.id}">${esc(p.title)}</a><div class="muted small">${esc(p.filename)}</div></td>
          <td>${p.num_pages}</td>
          <td>${paperState(p)}</td>
          <td>${p.initial_score ? scoreBadge(p.initial_score.total, p.initial_score.complete) + ` <span class="muted small">标准 v${p.initial_score.rubric_version}</span>` : "—"}</td>
          <td><a class="record-count" href="#/paper/${p.id}">${p.n_sessions + (extraCounts.get(p.id) || 0)} 条</a></td>
          <td class="small">${fmtTime(p.created_at)}</td></tr>`).join("")}
      </tbody></table>` : `<p class="muted">还没有论文。</p>`}
    </div>`;
  const input = document.getElementById("file");
  const drop = document.getElementById("drop");
  input.onchange = () => input.files[0] && upload(input.files[0]);
  drop.ondragover = (e) => { e.preventDefault(); drop.classList.add("over"); };
  drop.ondragleave = () => drop.classList.remove("over");
  drop.ondrop = (e) => { e.preventDefault(); drop.classList.remove("over"); e.dataTransfer.files[0] && upload(e.dataTransfer.files[0]); };
  if (papers.some((p) => p.job && p.job.status === "running")) setTimeout(() => location.hash === "#/" || location.hash === "" ? router() : null, 4000);
}

function paperState(p) {
  if (p.job && p.job.status === "running") return `<span class="badge info"><span class="spinner"></span>分析中</span>`;
  if (p.analyzed) return `<span class="badge ok">已生成检查点</span>`;
  if (p.job && p.job.status === "error") return `<span class="badge bad" title="${esc(p.job.message)}">分析失败</span>`;
  return `<span class="badge">未分析</span>`;
}

async function upload(file) {
  const st = document.getElementById("upload-status");
  st.innerHTML = `<span class="spinner"></span>上传并解析中…`;
  const fd = new FormData(); fd.append("file", file);
  try {
    const r = await api("/api/papers", { method: "POST", body: fd });
    location.hash = `#/paper/${r.paper_id}`;
  } catch (e) { st.innerHTML = `<span style="color:var(--bad)">${esc(e.message)}</span>`; }
}

// ================================================================== 论文详情
// sample 表示数据来源。报告和筛选按实际测试阶段处理。
const roundInfo = (s) => s.simulation ?? s.personalization?.simulation;
function testStage(s) {
  return s.stage === "sample" ? (roundInfo(s)?.stage ?? "sample") : s.stage;
}

function stageTitle(s) {
  const stage = testStage(s);
  const round = roundInfo(s)?.round;
  if (stage === "retest" && Number.isInteger(round) && round > 0) return `回读复测（第 ${round} 轮）`;
  return STAGE[stage] || "未标明阶段";
}

async function loadRoundInfo(rows) {
  // 兼容仍在运行、只在会话详情里提供轮次的服务。
  await Promise.all(rows.filter((s) => s.stage === "sample" && s.simulation === undefined).map(async (s) => {
    const detail = await api(`/api/sessions/${s.session_id ?? s.id}`);
    s.simulation = detail.personalization?.simulation ?? null;
  }));
}

async function viewRounds() {
  const papers = await api("/api/papers");
  const details = await Promise.all(papers.filter((p) => p.sample_id).map((p) => api(`/api/papers/${p.id}`)));
  await loadRoundInfo(details.flatMap((p) => p.sessions));
  const rows = [];
  const cell = (s) => s ? `<td><a href="#/session/${s.id}"><strong>${s.total ?? "—"}</strong></a>
    <div class="small muted">${s.n_questions} 题 · v${s.rubric_version}${s.complete ? "" : " · 部分维度"}</div></td>` : "<td>—</td>";
  for (const p of details) {
    const pick = (n) => p.sessions.find((s) => s.stage === "sample" && s.simulation?.round === n);
    const first = pick(1), second = pick(2), delayed = pick(3);
    if (!first && !second && !delayed) continue;
    const initial = p.sessions.find((s) => s.id === first?.parent_session_id);
    rows.push(`<tr><td><a href="#/paper/${p.id}">${esc(p.title)}</a></td>
      ${[initial, first, second, delayed].map(cell).join("")}</tr>`);
  }
  $app.innerHTML = `<div class="card" style="overflow:auto"><h1>四轮对比</h1>
    <p>点击分数查看逐题反馈。后三轮为复测预览，不计入个人统计。</p>
    <table class="rounds"><thead><tr><th>论文</th><th>初测</th><th>回读复测（第 1 轮）</th><th>回读复测（第 2 轮）</th><th>延迟复测</th></tr></thead>
    <tbody>${rows.join("") || '<tr><td colspan="5">暂无复测记录</td></tr>'}</tbody></table>
    <p class="small muted">每次回读复测只考上一轮的薄弱点。各轮计分范围可能不同，建议对照相同检查点的等级和回答。</p></div>`;
}

async function viewPaper(id) {
  const p = await api(`/api/papers/${id}`);
  await loadRoundInfo(p.sessions);
  const cs = p.checkpoint_set;
  const running = p.job && p.job.status === "running";
  const a = cs ? cs.data : null;
  const graded = p.sessions.filter((s) => s.status === "graded" && s.stage !== "sample");
  $app.innerHTML = `
    <div class="card">
      <div class="row"><h1 style="flex:1">${esc(p.title)}</h1>
        <a class="btn" href="/api/papers/${p.id}/pdf" target="_blank">打开 PDF</a>
        <button class="danger" id="del">删除</button></div>
      <div class="muted small">${esc(p.filename)} · ${p.num_pages} 页 · 导入于 ${fmtTime(p.created_at)}
        ${cs ? ` · 检查点版本 v${cs.version}（${esc(cs.model.model || "")}）` : ""}</div>
      ${p.warnings.map((w) => `<div class="notice small" style="margin-top:8px">${esc(w)}</div>`).join("")}
    </div>

    ${running ? `<div class="card"><span class="spinner"></span>正在分析论文、生成专属检查点……（长论文可能需要几分钟，可离开本页）</div>` : ""}
    ${!running && p.job && p.job.status === "error" && !cs ? `<div class="notice bad">分析失败：${esc(p.job.message)} <button id="retry">重试</button></div>` : ""}

    ${cs ? `
    <div class="card">
      <div class="row"><h2 style="flex:1">理解测试</h2>
        <button class="primary" id="start">开始新的理解测试</button>
        ${graded.length ? `<button id="delayed" title="一段时间后主动进入，检查记忆和解释能力">延迟复测</button>` : ""}
      </div>
      <p class="muted small">流程：独立复述 → 约 12 道主要问题（含自信程度）→ 批改与评分 → 分层提示与回读 → 换问法复测。</p>
      ${p.sessions.length ? `<table><thead><tr><th>#</th><th>阶段</th><th>状态</th><th>题数</th><th>得分</th><th>开始时间</th></tr></thead><tbody>
        ${p.sessions.map((s) => `<tr><td><a href="#/session/${s.id}">#${s.id}</a></td>
          <td>${stageTitle(s)}${s.parent_session_id ? ` <span class="muted small">(基于 #${s.parent_session_id})</span>` : ""}</td>
          <td>${STATUS[s.status] || s.status}</td><td>${s.n_questions}</td>
          <td>${s.status === "graded" ? scoreBadge(s.total, s.complete) + ` <span class="muted small">v${s.rubric_version}</span>` : "—"}</td>
          <td class="small">${fmtTime(s.started_at)}</td></tr>`).join("")}</tbody></table>` : `<p class="muted">尚未测试。</p>`}
    </div>

    <div class="card">
      <div class="row"><h2 style="flex:1">论文专属检查点</h2>
        <button id="reanalyze" title="重新分析会生成新版本的检查点；已有测试仍关联旧版本">重新分析</button></div>
      <div class="notice info small">检查点包含参考要点，<strong>测试前查看会影响独立作答的有效性</strong>。默认折叠，测试完成后再展开对照。</div>
      <div class="small muted">论文类型：${esc(a.paper_type)} · 检查点 ${a.checkpoints.length} 个 ·
        原文依据核对：${Object.entries(a.evidence_stats || {}).map(([k, v]) => `${VERIFY[k] ? VERIFY[k][0] : k} ${v}`).join("，")}
        ${a.truncated ? " · <span style='color:var(--warn)'>正文过长，分析时有部分内容被省略</span>" : ""}</div>
      <details><summary>展开论文概况与检查点（会显示参考要点）</summary>
        <p><strong>一句话：</strong>${esc(a.one_sentence)}</p>
        <p><strong>研究问题：</strong>${esc(a.research_problem)}</p>
        <p><strong>主要贡献：</strong></p>${list(a.main_contributions)}
        <p><strong>主线：</strong>${esc(a.storyline)}</p>
        ${a.checkpoints.map((c) => cpCard(c, p.id, true)).join("")}
      </details>
    </div>` : ""}

    ${p.sections.length ? `<div class="card"><details><summary>章节结构（${p.sections.length}）</summary>
      ${p.sections.map((s) => `<div style="padding-left:${(s.level - 1) * 16}px" class="small">${esc(s.title)} <a href="#" data-page="${s.page}">p.${s.page}</a></div>`).join("")}
      </details></div>` : ""}`;

  bindPageLinks(p.id);
  document.getElementById("del").onclick = async () => {
    if (!confirm("删除论文及其全部测试记录？此操作不可恢复。")) return;
    await api(`/api/papers/${id}`, { method: "DELETE" }); location.hash = "#/";
  };
  const reanalyze = async () => {
    try { const r = await api(`/api/papers/${id}/analyze`, { method: "POST" }); toast("已开始分析"); router(); pollJob(r.job_id, router, router); }
    catch (e) { toast(e.message, true); }
  };
  document.getElementById("retry") && (document.getElementById("retry").onclick = reanalyze);
  document.getElementById("reanalyze") && (document.getElementById("reanalyze").onclick = () => confirm("重新分析将生成新版本检查点，确定吗？") && reanalyze());
  document.getElementById("start") && (document.getElementById("start").onclick = () => startSession(id, "initial"));
  document.getElementById("delayed") && (document.getElementById("delayed").onclick = () => startSession(id, "delayed"));
  if (running) pollJob(p.job.id, router, router);
}

async function startSession(paperId, stage, parent) {
  try {
    const r = await api(`/api/papers/${paperId}/sessions`, { method: "POST", body: { stage, parent_session_id: parent || null } });
    location.hash = `#/session/${r.session_id}`;
  } catch (e) { toast(e.message, true); }
}

function cpCard(c, paperId, showPoints) {
  return `<div class="cp">
    <div class="cp-head"><strong>${esc(c.id)} ${esc(c.title)}</strong>
      <span class="badge ${c.level === "core" ? "info" : ""}">${LEVEL[c.level] || c.level}</span>
      <span class="badge">${esc(c.dimension)}</span><span class="badge">重要性 ${c.importance}</span>
      ${c.author_explained === false ? `<span class="badge warn">作者未说明理由</span>` : ""}
      ${c.evidence_ok === false ? `<span class="badge bad">原文依据未核实</span>` : ""}</div>
    <div class="small">${esc(c.focus)}</div>
    ${showPoints ? `<div class="pts-title">参考要点</div>${list(c.key_points)}` : ""}
    ${(c.evidence || []).map((e) => evidenceHtml(e)).join("")}
    ${c.caveat ? `<div class="small" style="color:var(--warn)">⚠ ${esc(c.caveat)}</div>` : ""}
  </div>`;
}

function evidenceHtml(e) {
  const v = VERIFY[e.verify] || ["", ""];
  return `<div class="quote">“${esc(e.quote)}”
    <div class="small">${e.page ? `<a href="#" data-page="${e.page}" data-quote="${esc(e.quote)}">第 ${e.page} 页</a>` : ""}
    ${v[0] ? `<span class="badge ${v[1]}">${v[0]}</span>` : ""}
    ${e.claimed_page && e.claimed_page !== e.page ? `<span class="muted">（模型标注为第 ${e.claimed_page} 页）</span>` : ""}</div></div>`;
}

function bindPageLinks(paperId) {
  $app.querySelectorAll("[data-page]").forEach((a) => {
    a.onclick = (ev) => { ev.preventDefault(); showPage(paperId, +a.dataset.page, a.dataset.quote); };
  });
}

async function showPage(paperId, page, quote) {
  modal(`<h2>第 ${page} 页</h2>${quote ? `<div class="quote">${esc(quote)}</div>` : ""}
    <div class="row" style="margin:8px 0"><button id="pv-prev">上一页</button><button id="pv-next">下一页</button>
    <button id="pv-text">查看提取文本</button></div>
    <img class="page-img" src="/api/papers/${paperId}/pages/${page}.png" alt="第 ${page} 页">`);
  document.getElementById("pv-prev").onclick = () => page > 1 && showPage(paperId, page - 1, quote);
  document.getElementById("pv-next").onclick = () => showPage(paperId, page + 1, quote);
  document.getElementById("pv-text").onclick = async () => {
    const t = await api(`/api/papers/${paperId}/pages/${page}`);
    modal(`<h2>第 ${page} 页（提取文本）</h2><pre class="json" style="white-space:pre-wrap;max-height:75vh">${esc(t.text)}</pre>`);
  };
}

// ================================================================== 测试会话
async function viewSession(id) {
  const s = await api(`/api/sessions/${id}`);
  await loadRoundInfo(s.children);
  const steps = testStage(s) === "retest" ? ["need_questions", "answering", "graded"] : ["retelling", "need_questions", "answering", "graded"];
  const stepName = { retelling: "独立复述", need_questions: "生成题目", answering: "独立作答", graded: "反馈与评分" };
  const curMap = { generating: "need_questions", grading: "answering" };
  const cur = curMap[s.status] || s.status;
  const ci = steps.indexOf(cur);
  const header = `<div class="card">
      <div class="row"><h1 style="flex:1">${stageTitle(s)} #${s.id}</h1><a href="#/paper/${s.paper.id}">← 返回论文</a></div>
      <div class="muted small">《${esc(s.paper.title)}》 · 检查点 v${s.checkpoint_version} · 开始于 ${fmtTime(s.started_at)}
        ${s.stage === "sample" ? ' · <a href="#/rounds">四轮对比预览</a>' : ""}
        ${s.parent_session_id ? ` · 基于 <a href="#/session/${s.parent_session_id}">#${s.parent_session_id}</a>` : ""}</div>
      <div class="steps">${steps.map((st, i) => `<span class="${i < ci || s.status === "graded" ? "done" : i === ci ? "cur" : ""}">${i + 1}. ${stepName[st]}</span>`).join("")}</div>
    </div>`;
  const job = s.job;
  const jobErr = job && job.status === "error" ? `<div class="notice bad">上次任务失败：${esc(job.message)}</div>` : "";

  if (s.status === "retelling") return renderRetelling(s, header + jobErr);
  if (s.status === "need_questions") {
    $app.innerHTML = header + jobErr + `<div class="card"><p>${s.stage === "retest" ? "将针对上一轮的薄弱检查点，用不同问法生成复测题。" : "复述已保存，接下来生成测试题。"}</p>
      <button class="primary" id="gen">生成题目</button></div>`;
    document.getElementById("gen").onclick = async () => {
      try { await api(`/api/sessions/${id}/generate`, { method: "POST" }); router(); } catch (e) { toast(e.message, true); }
    };
    return;
  }
  if (s.status === "generating" || s.status === "grading") {
    const msg = s.status === "generating" ? "正在分析复述并生成个性化题目……" : "正在批改与评分……";
    $app.innerHTML = header + `<div class="card"><span class="spinner"></span>${msg}（通常需要 30 秒到 2 分钟）</div>`;
    if (job) pollJob(job.id, router, router);
    return;
  }
  if (s.status === "answering") return renderAnswering(s, header + jobErr);
  if (s.status === "graded") return renderReport(s, header + jobErr);
}

function renderRetelling(s, header) {
  const key = `retell_${s.id}`;
  $app.innerHTML = header + `<div class="card">
    <h2>第一步：独立复述整篇论文</h2>
    <p class="muted small">请<strong>不看原文</strong>，用自己的话讲清这篇论文：为什么做（问题与动机）、怎样做（核心方法与关键设计）、如何验证（实验/推导）、最终说明了什么（结论与局限）。
    可以用中文，必要时保留英文术语。复述不计入题目数量，也不会因为没提到某点就判为不理解——系统会据此提问确认。</p>
    <textarea class="big" id="retell" placeholder="这篇论文想解决……">${esc(localStorage.getItem(key) || "")}</textarea>
    <div class="row" style="margin-top:10px"><span class="muted small" id="wc"></span><span class="spacer"></span>
      <button class="primary" id="submit">提交复述并生成题目</button></div></div>`;
  const ta = document.getElementById("retell");
  const wc = () => (document.getElementById("wc").textContent = `${ta.value.trim().length} 字`);
  ta.oninput = () => { localStorage.setItem(key, ta.value); wc(); }; wc();
  document.getElementById("submit").onclick = async () => {
    if (ta.value.trim().length < 50 && !confirm("复述较短（少于 50 字），确定提交吗？")) return;
    try {
      await api(`/api/sessions/${s.id}/retelling`, { method: "POST", body: { text: ta.value } });
      localStorage.removeItem(key); router();
    } catch (e) { toast(e.message, true); }
  };
}

function renderAnswering(s, header) {
  const qs = s.questions;
  $app.innerHTML = header + `<div class="card">
    <h2>第二步：独立作答（${qs.length} 题）</h2>
    <p class="muted small">用自己的话简短解释即可（3–6 句）。每题请选择自信程度（1=完全没把握，5=非常确定），它<strong>不计入分数</strong>，只用于发现“自信但理解错误”。
    作答期间不提供提示；答案每 30 秒自动保存草稿，可随时离开后继续。</p>
    ${s.personalization && s.personalization.weak && s.personalization.weak.length ? `<div class="notice info small">本次出题参考了长期记录：${s.personalization.weak.map((w) => esc(w.label)).join("；")}</div>` : ""}
    <div id="qs">${qs.map((q, i) => `<div class="question" data-q="${q.id}">
      <div class="qhead"><span class="qnum">Q${i + 1}</span><div class="qtext">${esc(q.text)}</div>
        <span class="badge">${LEVEL[q.level] || ""}</span></div>
      <textarea placeholder="你的回答……">${esc(q.independent ? q.independent.text : "")}</textarea>
      <div class="conf">自信程度：${[1, 2, 3, 4, 5].map((v) => `<label><input type="radio" name="c${q.id}" value="${v}" ${q.independent && q.independent.confidence === v ? "checked" : ""}>${v}</label>`).join("")}</div>
    </div>`).join("")}</div>
    <div class="row" style="margin-top:12px"><span class="muted small" id="save-st"></span><span class="spacer"></span>
      <button id="save">保存草稿</button><button class="primary" id="submit">提交全部回答</button></div></div>`;

  const collect = () => [...document.querySelectorAll("[data-q]")].map((el) => {
    const c = el.querySelector("input[type=radio]:checked");
    return { question_id: +el.dataset.q, text: el.querySelector("textarea").value, confidence: c ? +c.value : null };
  });
  const save = async (silent) => {
    try { await api(`/api/sessions/${s.id}/answers`, { method: "POST", body: { answers: collect() } });
      document.getElementById("save-st").textContent = `草稿已保存 ${new Date().toLocaleTimeString()}`; if (!silent) toast("已保存"); }
    catch (e) { if (!silent) toast(e.message, true); }
  };
  document.getElementById("save").onclick = () => save(false);
  autosaveTimer = setInterval(() => save(true), 30000);
  document.getElementById("submit").onclick = async () => {
    const ans = collect();
    const empty = ans.filter((a) => !a.text.trim()).length;
    const noConf = ans.filter((a) => a.text.trim() && !a.confidence).length;
    if ((empty || noConf) && !confirm(`${empty ? `有 ${empty} 题未作答；` : ""}${noConf ? `有 ${noConf} 题未选择自信程度；` : ""}确定提交吗？提交后独立作答不可修改。`)) return;
    if (!empty && !noConf && !confirm("提交后独立作答不可修改，确定提交吗？")) return;
    try { clearInterval(autosaveTimer); await api(`/api/sessions/${s.id}/answers`, { method: "POST", body: { answers: ans, submit: true } }); router(); }
    catch (e) { toast(e.message, true); }
  };
}

// ------------------------------------------------------------------ 反馈报告
async function renderReport(s, header, gradingId) {
  const indep = s.gradings.filter((g) => g.answer_kind === "independent");
  const gid = gradingId || (indep[0] || s.gradings[0] || {}).id;
  if (!gid) { $app.innerHTML = header + `<div class="notice">暂无评分记录</div>`; return; }
  const g = await api(`/api/gradings/${gid}`);
  const sc = g.scores, res = g.result;
  const cpMap = Object.fromEntries(s.checkpoints.map((c) => [c.id, c]));
  const gradeMap = Object.fromEntries(res.question_grades.map((x) => [x.question_id, x]));
  const judgMap = Object.fromEntries(res.checkpoint_judgments.map((x) => [x.checkpoint_id, x]));
  const qIdx = Object.fromEntries(s.questions.map((q) => [q.id, q.idx]));
  const ra = s.retelling_analysis;

  $app.innerHTML = header + `
    <div class="card">
      <div class="row">
        <div><div class="muted small">总分（核心+深入检查点，按重要性与维度权重汇总）</div>
          <div class="score-big">${sc.total ?? "—"}<span class="muted" style="font-size:16px"> / 100</span></div>
          ${sc.complete ? "" : `<div class="badge warn">部分维度证据不足，总分仅基于有证据的维度</div>`}</div>
        <span class="spacer"></span>
        <div class="small muted" style="text-align:right">评分 #${g.id} · ${g.answer_kind === "hinted" ? "提示后作答" : "独立作答"} · ${esc(g.reason)}<br>
          评分标准 v${g.rubric_version} · 检查点 v${g.checkpoint_version} · 模型 ${esc(g.model.model || "")}<br>${fmtTime(g.created_at)}
          ${s.gradings.length > 1 ? `<br><select id="gsel">${s.gradings.map((x) => `<option value="${x.id}" ${x.id === g.id ? "selected" : ""}>#${x.id} ${x.answer_kind === "hinted" ? "提示后" : "独立"} · v${x.rubric_version} · ${esc(x.reason)} · ${x.total ?? "—"}</option>`).join("")}</select>` : ""}</div>
      </div>
      <h3>分项评价</h3>
      ${sc.dimensions.map((d) => `<div class="dimrow"><div>${esc(d.name)} <span class="muted small">${Math.round(d.weight * 100)}%</span></div>
        <div class="bar">${d.score !== null ? `<div style="width:${d.score}%"></div>` : ""}</div>
        <div>${d.score !== null ? d.score : `<span class="badge warn">证据不足</span>`}</div></div>`).join("")}
      <div class="grid2 small" style="margin-top:10px">
        <div><strong>核心检查覆盖：</strong>${sc.core_coverage.judged}/${sc.core_coverage.total}
          ${sc.core_coverage.missing.length ? `<span class="muted">（未能判断：${sc.core_coverage.missing.map((c) => esc(c + " " + (cpMap[c] || {}).title)).join("、")}）</span>` : ""}</div>
        <div><strong>进阶挑战（单独展示，不计入总分）：</strong>${sc.advanced.items.length ? sc.advanced.items.map((a) => `${esc(a.title)}：${a.level ?? "未测"}`).join("；") : "无"}</div>
        <div><strong>题目结果：</strong>${Object.entries(sc.verdict_counts).map(([k, v]) => `${(VERDICT[k] || [k])[0]} ${v}`).join("，")}</div>
        <div><strong>自信但错误：</strong>${sc.confident_wrong.length ? sc.confident_wrong.map((q) => `Q${qIdx[q]}`).join("、") : "无"}
          ${sc.unsure_right.length ? ` · <strong>不自信但正确：</strong>${sc.unsure_right.map((q) => `Q${qIdx[q]}`).join("、")}` : ""}</div>
      </div>
      <div class="muted small" style="margin-top:8px">分数只概括本次测试中有证据支持的理解表现，不代表“已完全掌握整篇论文”。</div>
    </div>

    <div class="card"><h2>总体反馈与回读建议</h2><p>${esc(res.overall_feedback)}</p>${list(res.next_steps)}
        ${res.observations && res.observations.length ? `<h3>${s.stage === "sample" ? "本轮阅读表现" : "本次归纳的通用阅读表现（写入长期记录）"}</h3>
        ${res.observations.map((o) => `<div class="small"><span class="badge ${o.polarity === "weak" ? "bad" : "ok"}">${o.polarity === "weak" ? "薄弱" : "良好"}</span> ${esc(TAG_LABEL[o.tag] || o.tag)}：${esc(o.description)} <span class="muted">（依据 ${o.question_ids.map((q) => "Q" + qIdx[q]).join("、")}）</span></div>`).join("")}` : ""}
      <div class="row" style="margin-top:12px">
        ${s.stage === "sample" ? '<a class="btn" href="#/rounds">查看四轮对比</a>' : '<button class="primary" id="retest">回读复测（换问法）</button>'}
        ${s.questions.some((q) => q.hinted) ? `<button id="grade-hinted">对“提示后回答”评分</button>` : ""}
        ${s.children.length ? `<span class="small muted">已有复测：${s.children.map((c) => `<a href="#/session/${c.id}">${stageTitle(c)} #${c.id}</a>`).join("、")}</span>` : ""}
      </div></div>

    ${ra ? `<div class="card"><h2>独立复述分析</h2>
      <details><summary>查看独立复述</summary><div class="answer-box">${esc(s.retelling)}</div></details>
      <p>${esc(ra.summary)}</p>
      ${ra.covered.length ? `<div class="pts-title ok">已提及</div>${list(ra.covered.map((x) => `${x.checkpoint_id} ${(cpMap[x.checkpoint_id] || {}).title || ""}：${x.note}`))}` : ""}
      ${ra.missing.length ? `<div class="pts-title warn">未提及（已通过提问确认）</div>${list(ra.missing.map((x) => `${x.checkpoint_id} ${(cpMap[x.checkpoint_id] || {}).title || ""}：${x.note}`))}` : ""}
      ${ra.possible_confusions.length ? `<div class="pts-title bad">可能混淆</div>${list(ra.possible_confusions.map((x) => `${x.checkpoint_id}：${x.note}`))}` : ""}
      ${ra.logic_breaks.length ? `<div class="pts-title bad">逻辑断点</div>${list(ra.logic_breaks)}` : ""}</div>` : ""}

    <div class="card"><h2>逐题反馈</h2>
      ${s.questions.map((q) => questionReport(q, gradeMap[q.id], cpMap, s)).join("")}</div>

    <div class="card"><h2>检查点判级</h2>
      <table><thead><tr><th>检查点</th><th>层次</th><th>维度</th><th>等级</th><th>依据</th></tr></thead><tbody>
      ${s.checkpoints.map((c) => { const j = judgMap[c.id] || {}; return `<tr><td>${esc(c.id)} ${esc(c.title)}</td><td>${LEVEL[c.level]}</td><td>${esc(c.dimension)}</td>
        <td>${j.level === null || j.level === undefined ? `<span class="badge">证据不足</span>` : `<span class="badge ${j.level >= 3 ? "ok" : j.level === 2 ? "warn" : "bad"}">${j.level}</span>`}</td>
        <td class="small">${esc(j.rationale || "")}${j.evidence_question_ids && j.evidence_question_ids.length ? ` <span class="muted">（${j.evidence_question_ids.map((x) => "Q" + qIdx[x]).join("、")}${j.uses_retelling ? "、复述" : ""}）</span>` : ""}</td></tr>`; }).join("")}
      </tbody></table></div>

    ${s.disputes.length ? `<div class="card"><h2>异议记录</h2>${s.disputes.map((d) => `<div class="small" style="margin:6px 0">
      Q${qIdx[d.question_id]} · ${fmtTime(d.created_at)} · 异议：${esc(d.text)}<br>
      复核：<span class="badge ${d.decision === "reject" ? "" : "warn"}">${{ invalidate_question: "题目作废", regrade: "重新批改", reject: "维持原判" }[d.decision] || "处理中"}</span> ${esc(d.explanation || "")}
      ${d.new_grading_id ? ` → 新评分 #${d.new_grading_id}` : ""}</div>`).join("")}</div>` : ""}`;

  bindPageLinks(s.paper.id);
  const gsel = document.getElementById("gsel");
  if (gsel) gsel.onchange = () => renderReport(s, header, +gsel.value);
  const retest = document.getElementById("retest");
  if (retest) retest.onclick = () => startSession(s.paper.id, "retest", s.id);
  const gh = document.getElementById("grade-hinted");
  if (gh) gh.onclick = async () => {
    try { const r = await api(`/api/sessions/${s.id}/regrade?answer_kind=hinted`, { method: "POST" }); toast("评分中……");
      pollJob(r.job_id, () => router()); } catch (e) { toast(e.message, true); }
  };
  bindQuestionActions(s);
}

function questionReport(q, gr, cpMap, s) {
  const v = gr ? VERDICT[gr.verdict] || [gr.verdict, ""] : null;
  const conf = q.independent && q.independent.confidence;
  const cw = gr && conf >= 4 && (gr.verdict === "incorrect" || (gr.verdict === "partial" && gr.misconceptions.length));
  return `<div class="question" id="q${q.id}">
    <div class="qhead"><span class="qnum">Q${q.idx}</span><div class="qtext">${esc(q.text)}</div>
      ${q.invalid ? `<span class="badge">已作废</span>` : v ? `<span class="badge ${v[1]}">${v[0]}</span>` : ""}
      ${cw ? `<span class="badge bad">自信但错误</span>` : ""}</div>
    <div class="small muted">出题原因：${esc(q.reason || "")} · 检查点：${q.checkpoint_ids.map((c) => esc(c + " " + ((cpMap[c] || {}).title || ""))).join("、")}</div>
    ${q.invalid ? `<div class="notice small">作废原因：${esc(q.invalid_reason)}</div>` : ""}
    <div class="pts-title">独立回答 ${conf ? `<span class="muted">（自信 ${conf}/5）</span>` : ""}</div>
    <div class="answer-box">${esc(q.independent ? q.independent.text || "（空）" : "（未作答）")}</div>
    ${gr ? `
      ${gr.correct_points.length ? `<div class="pts-title ok">✓ 正确内容</div>${list(gr.correct_points)}` : ""}
      ${gr.missing_points.length ? `<div class="pts-title warn">△ 缺失要点</div>${list(gr.missing_points)}` : ""}
      ${gr.misconceptions.length ? `<div class="pts-title bad">✗ 误解</div>${list(gr.misconceptions)}` : ""}
      ${gr.to_confirm.length ? `<div class="pts-title">? 待确认</div>${list(gr.to_confirm)}` : ""}
      ${gr.comment ? `<div class="small">${esc(gr.comment)}</div>` : ""}` : ""}
    <details><summary>原文依据与回读位置</summary>
      ${q.checkpoint_ids.map((c) => cpMap[c] ? cpCard(cpMap[c], s.paper.id, true) : "").join("")}</details>
    ${q.hints.map((h) => `<div class="hint"><strong>${["", "提示 1 · 方向", "提示 2 · 具体", "完整解释"][h.level]}</strong>\n${esc(h.text)}</div>`).join("")}
    ${q.answers.filter((a) => a.kind === "hinted").map((a) => `<div class="pts-title">提示后回答 <span class="muted">${fmtTime(a.created_at)}${a.confidence ? ` · 自信 ${a.confidence}/5` : ""}</span></div><div class="answer-box">${esc(a.text)}</div>`).join("")}
    ${q.invalid || s.stage === "sample" ? "" : `<div class="row small" style="margin-top:6px">
      ${q.hints.length < 3 ? `<button data-hint="${q.id}">${q.hints.length === 0 ? "获取提示" : q.hints.length === 1 ? "更具体的提示" : "查看完整解释"}</button>` : ""}
      <button data-reanswer="${q.id}">提示/回读后重新作答</button>
      <button data-dispute="${q.id}" class="link">对题目或批改有异议</button></div>
      <div id="act${q.id}"></div>`}
  </div>`;
}

function bindQuestionActions(s) {
  $app.querySelectorAll("[data-hint]").forEach((b) => (b.onclick = async () => {
    b.disabled = true; b.innerHTML = `<span class="spinner"></span>生成中`;
    try { await api(`/api/questions/${b.dataset.hint}/hint`, { method: "POST" }); await refreshKeepScroll(); }
    catch (e) { toast(e.message, true); b.disabled = false; b.textContent = "重试提示"; }
  }));
  $app.querySelectorAll("[data-reanswer]").forEach((b) => (b.onclick = () => {
    const qid = b.dataset.reanswer;
    document.getElementById(`act${qid}`).innerHTML = `<textarea id="ra${qid}" placeholder="结合提示或回读，再次作答（与首次独立回答分开记录）"></textarea>
      <div class="conf">自信程度：${[1, 2, 3, 4, 5].map((v) => `<label><input type="radio" name="rc${qid}" value="${v}">${v}</label>`).join("")}
      <span class="spacer"></span><button class="primary" id="ras${qid}">保存</button></div>`;
    document.getElementById(`ras${qid}`).onclick = async () => {
      const text = document.getElementById(`ra${qid}`).value.trim();
      if (!text) return toast("请填写回答", true);
      const c = document.querySelector(`input[name=rc${qid}]:checked`);
      try { await api(`/api/questions/${qid}/hinted_answer`, { method: "POST", body: { text, confidence: c ? +c.value : null } }); toast("已保存"); await refreshKeepScroll(); }
      catch (e) { toast(e.message, true); }
    };
  }));
  $app.querySelectorAll("[data-dispute]").forEach((b) => (b.onclick = () => {
    const qid = b.dataset.dispute;
    document.getElementById(`act${qid}`).innerHTML = `<textarea id="dp${qid}" placeholder="说明异议：题目有歧义/超出原文？批改遗漏了我回答中的正确内容？请尽量指出原文依据。"></textarea>
      <div class="row"><span class="spacer"></span><button class="primary" id="dps${qid}">提交异议（模型依据原文复核，修订后追加新评分）</button></div>`;
    document.getElementById(`dps${qid}`).onclick = async (ev) => {
      const text = document.getElementById(`dp${qid}`).value.trim();
      if (!text) return toast("请填写异议理由", true);
      ev.target.disabled = true; ev.target.innerHTML = `<span class="spinner"></span>复核中（可能需要重新批改）…`;
      try { const r = await api(`/api/questions/${qid}/dispute`, { method: "POST", body: { text } });
        pollJob(r.job_id, (j) => { toast(`复核结论：${{ invalidate_question: "题目作废", regrade: "重新批改", reject: "维持原判" }[j.result.decision]}`); router(); }, () => router()); }
      catch (e) { toast(e.message, true); ev.target.disabled = false; }
    };
  }));
}

async function refreshKeepScroll() {
  const y = window.scrollY; await router(); window.scrollTo(0, y);
}

// ================================================================== 长期表现
async function viewProfile() {
  const p = await api("/api/profile");
  $app.innerHTML = `<div class="card"><h1>长期表现（跨论文）</h1>
    <p class="muted small">从每次测试的最新独立作答评分中归纳通用阅读能力表现。只出现一次的薄弱表现标记为“待确认”，不形成固定标签；在 ≥2 次测试中出现才会在后续出题中加强检查；最近两次表现良好则回归正常检查强度。每条归纳都关联具体答题证据。</p></div>
    ${p.tags.length ? p.tags.map((t) => { const st = TAG_STATUS[t.status] || [t.status, ""]; return `<div class="card">
      <div class="row"><h2 style="flex:1">${esc(t.label)}</h2><span class="badge ${st[1]}">${st[0]}</span></div>
      <div class="small muted">薄弱 ${t.weak_sessions} 次测试 · 良好 ${t.strong_sessions} 次测试 · 涉及 ${t.papers} 篇论文</div>
      <table style="margin-top:8px"><tbody>${t.events.map((e) => `<tr><td class="small" style="width:140px">${fmtTime(e.created_at)}</td>
        <td><span class="badge ${e.polarity === "weak" ? "bad" : "ok"}">${e.polarity === "weak" ? "薄弱" : "良好"}</span></td>
        <td class="small"><a href="#/session/${e.session_id}">《${esc(e.paper_title.slice(0, 40))}》${stageTitle(e)} #${e.session_id}</a><br>${esc(e.description)}
        ${e.evidence.map((x) => `<div class="muted">· 回答摘录：${esc(x.answer_excerpt)}</div>`).join("")}</td></tr>`).join("")}</tbody></table>
    </div>`; }).join("") : `<div class="card muted">暂无记录。完成测试后，这里会出现跨论文的阅读能力归纳。</div>`}
    <div class="card"><h2>标签说明</h2>${Object.entries(p.tag_defs).map(([k, v]) => `<div class="small"><code>${k}</code> ${esc(v)}</div>`).join("")}</div>`;
}

// ================================================================== 对比统计
async function viewStats() {
  const rubrics = await api("/api/rubrics");
  const active = rubrics.find((r) => r.active) || rubrics[0];
  const rid = +(sessionStorage.getItem("stats_rid") || active.id);
  const stage = sessionStorage.getItem("stats_phase") || "";
  const [st, generated] = await Promise.all(["", "sample"].map((kind) =>
    api(`/api/stats?rubric_id=${rid}&stage=${kind}`)));
  await loadRoundInfo(generated.rows);
  const rows = [...st.rows, ...generated.rows]
    .filter((r) => !stage || testStage(r) === stage)
    .sort((a, b) => b.paper_id - a.paper_id || a.date.localeCompare(b.date) || a.session_id - b.session_id);
  const dims = st.rubric.dimensions;
  $app.innerHTML = `<div class="card"><h1>对比统计</h1>
    <p class="muted small">比较不同论文时使用同一评分标准版本、相同测试阶段。若某次测试尚未用所选标准评分，请到“评分标准”页进行历史重评。</p>
    <div class="row"><label>评分标准 <select id="rid">${rubrics.map((r) => `<option value="${r.id}" ${r.id === rid ? "selected" : ""}>v${r.version}${r.active ? "（当前）" : ""}</option>`).join("")}</select></label>
      <label>测试阶段 <select id="stage">${[["", "全部阶段"], ["initial", "初测"], ["retest", "回读复测"], ["delayed", "延迟复测"]].map(([k, v]) => `<option value="${k}" ${k === stage ? "selected" : ""}>${v}</option>`).join("")}</select></label>
    </div></div>
    <div class="card" style="overflow:auto"><table class="stage-stats"><thead><tr><th>论文</th><th>阶段</th><th>日期</th><th>用时(分)</th><th>总分</th>${dims.map((d) => `<th>${esc(d.name)}</th>`).join("")}<th>核心覆盖</th></tr></thead><tbody>
    ${rows.map((r) => `<tr><td><a href="#/session/${r.session_id}">${esc(r.title.slice(0, 50))}</a></td><td>${stageTitle(r)}</td><td class="small">${fmtTime(r.date)}</td><td>${r.minutes ?? "—"}</td>
      <td>${r.graded_with_this_rubric ? scoreBadge(r.total, r.complete) : `<span class="badge warn">未用此标准评分</span>`}</td>
      ${dims.map((d) => `<td>${r.dimensions[d.key] ?? (r.graded_with_this_rubric ? "证据不足" : "—")}</td>`).join("")}
      <td>${r.core_coverage ? `${r.core_coverage.judged}/${r.core_coverage.total}` : "—"}</td></tr>`).join("") || `<tr><td colspan="${6 + dims.length}" class="muted">暂无数据</td></tr>`}
    </tbody></table></div>`;
  document.getElementById("rid").onchange = (e) => { sessionStorage.setItem("stats_rid", e.target.value); router(); };
  document.getElementById("stage").onchange = (e) => { sessionStorage.setItem("stats_phase", e.target.value); router(); };
}

// ================================================================== 评分标准
async function viewRubrics() {
  const rubrics = await api("/api/rubrics");
  const active = rubrics.find((r) => r.active) || rubrics[0];
  $app.innerHTML = `<div class="card"><h1>评分标准版本</h1>
    <p class="muted small">流程：发现评分问题 → 编辑新版本并写明修改原因 → 用历史回答<strong>试评</strong> → 确认启用 → 对历史原始回答<strong>重评</strong>（新评分追加保存，不覆盖旧评分）。新标准需要旧记录没有的信息时，相关维度标记“证据不足”而不是零分。</p></div>
    ${rubrics.map((r) => `<div class="card">
      <div class="row"><h2 style="flex:1">v${r.version} ${r.active ? `<span class="badge ok">当前启用</span>` : ""}</h2>
        <span class="muted small">${fmtTime(r.created_at)} · 已产生 ${r.n_gradings} 条评分</span>
        ${r.active ? "" : `<button data-activate="${r.id}">启用</button>`}
        <button data-trial="${r.id}">试评（选最近 3 次测试）</button>
        <button data-regrade="${r.id}">用此标准重评全部历史</button></div>
      <div class="small"><strong>修改原因：</strong>${esc(r.change_reason)}</div>
      <table style="margin-top:8px"><thead><tr><th>维度</th><th>权重</th><th>说明</th></tr></thead><tbody>
      ${r.data.dimensions.map((d) => `<tr><td>${esc(d.name)} <code class="small">${esc(d.key)}</code></td><td>${Math.round(d.weight * 100)}%</td><td class="small">${esc(d.description || "")}
        <details><summary>等级描述</summary>${["4", "3", "2", "1", "0"].map((k) => `<div>${k}：${esc(d.levels[k])}</div>`).join("")}${d.example ? `<div class="muted">${esc(d.example)}</div>` : ""}</details></td></tr>`).join("")}
      </tbody></table>
      <details><summary>汇总规则</summary>${list(r.data.rules)}</details>
    </div>`).join("")}
    <div class="card"><h2>创建新版本</h2>
      <p class="muted small">以下为当前启用版本的 JSON，修改后保存为新版本（权重之和须为 1，每个维度需包含 0–4 级描述）。</p>
      <textarea class="code" id="rjson">${esc(JSON.stringify(active.data, null, 2))}</textarea>
      <label class="field"><span>修改原因（必填）</span><input type="text" id="rreason" placeholder="例如：实际使用中发现‘边界与局限’批改过严……"></label>
      <button class="primary" id="rsave">保存为新版本</button></div>
    <div id="rjob"></div>`;

  document.getElementById("rsave").onclick = async () => {
    let data;
    try { data = JSON.parse(document.getElementById("rjson").value); } catch (e) { return toast("JSON 格式错误：" + e.message, true); }
    try { const r = await api("/api/rubrics", { method: "POST", body: { data, change_reason: document.getElementById("rreason").value } });
      toast(`已创建 v${r.version}（未启用）`); router(); } catch (e) { toast(e.message, true); }
  };
  $app.querySelectorAll("[data-activate]").forEach((b) => (b.onclick = async () => {
    if (!confirm("启用后，新的测试将使用此标准评分。确定吗？")) return;
    await api(`/api/rubrics/${b.dataset.activate}/activate`, { method: "POST" }); router();
  }));
  const runRegrade = async (rid, sessionIds) => {
    try {
      const r = await api(`/api/rubrics/${rid}/regrade`, { method: "POST", body: { session_ids: sessionIds } });
      document.getElementById("rjob").innerHTML = `<div class="card"><span class="spinner"></span>重评进行中……（每次测试约需 30–90 秒）</div>`;
      pollJob(r.job_id, (j) => {
        const res = j.result;
        document.getElementById("rjob").innerHTML = `<div class="card"><h2>重评完成</h2><p>成功 ${res.done.length} 次，失败 ${res.failed.length} 次。</p>
          ${res.done.map((d) => `<div class="small"><a href="#/session/${d.session_id}">测试 #${d.session_id}</a> → 新评分 #${d.grading_id}</div>`).join("")}
          ${res.failed.map((d) => `<div class="small" style="color:var(--bad)">#${d.session_id}：${esc(d.error)}</div>`).join("")}</div>`;
      });
    } catch (e) { toast(e.message, true); }
  };
  $app.querySelectorAll("[data-regrade]").forEach((b) => (b.onclick = () => confirm("将用该标准对全部已评分测试的原始回答重新评分（追加新评分，不覆盖旧评分），会调用较多次模型。确定吗？") && runRegrade(+b.dataset.regrade, null)));
  $app.querySelectorAll("[data-trial]").forEach((b) => (b.onclick = async () => {
    const papers = await api("/api/papers");
    const ids = [];
    for (const p of papers) { const d = await api(`/api/papers/${p.id}`); d.sessions.filter((s) => s.status === "graded" && s.stage !== "sample").forEach((s) => ids.push(s.id)); }
    ids.sort((a, b) => b - a);
    if (!ids.length) return toast("还没有已评分的测试", true);
    runRegrade(+b.dataset.trial, ids.slice(0, 3));
  }));
}

// ================================================================== 设置
async function viewSettings() {
  const [c, calls] = await Promise.all([api("/api/settings"), api("/api/llm_calls?limit=30")]);
  $app.innerHTML = `<div class="card"><h1>大模型接口设置</h1>
    <p class="muted small">支持任意 OpenAI 兼容的 Chat Completions 接口（如 DeepSeek、通义千问 DashScope 兼容模式、Kimi、智谱、OpenAI 等）。论文 PDF 和学习记录保存在本机 <code>data/</code> 目录；论文内容会发送到所配置的模型服务进行分析。</p>
    <div class="grid2">
      <label class="field"><span>Base URL</span><input type="text" id="base_url" value="${esc(c.base_url)}"></label>
      <label class="field"><span>模型名</span><input type="text" id="model" value="${esc(c.model)}"></label>
      <label class="field"><span>API Key ${c.api_key_set ? `（已设置：${esc(c.api_key)}，留空表示不修改）` : "（未设置）"}</span><input type="password" id="api_key" placeholder="sk-..."></label>
      <label class="field"><span>Temperature</span><input type="number" step="0.1" min="0" max="2" id="temperature" value="${c.temperature}"></label>
      <label class="field"><span>最大输出 tokens</span><input type="number" id="max_tokens" value="${c.max_tokens}"></label>
      <label class="field"><span>请求超时（秒）</span><input type="number" id="timeout" value="${c.timeout}"></label>
      <label class="field"><span>发送给模型的论文正文最大字符数</span><input type="number" id="max_paper_chars" value="${c.max_paper_chars}"></label>
      <label class="field"><span>JSON 模式（response_format）</span><select id="json_mode"><option value="1" ${c.json_mode ? "selected" : ""}>开启</option><option value="0" ${c.json_mode ? "" : "selected"}>关闭（接口不支持时）</option></select></label>
    </div>
    <div class="row"><button class="primary" id="save">保存</button><button id="test">测试连接</button><span id="test-st" class="small"></span></div></div>
    <div class="card"><h2>最近的模型调用</h2><p class="muted small">用于追溯异常、统计耗时。</p>
      <table><thead><tr><th>时间</th><th>用途</th><th>模型</th><th>输入字符</th><th>耗时(s)</th><th>结果</th></tr></thead><tbody>
      ${calls.map((x) => `<tr><td class="small">${fmtTime(x.created_at)}</td><td>${esc(x.purpose)}</td><td class="small">${esc(x.model)}</td><td>${x.prompt_chars}</td><td>${x.duration_sec}</td>
        <td>${x.ok ? (x.error ? `<span class="badge warn" title="${esc(x.error)}">已重试</span>` : `<span class="badge ok">成功</span>`) : `<span class="badge bad" title="${esc(x.error)}">失败</span>`}</td></tr>`).join("") || `<tr><td colspan="6" class="muted">暂无</td></tr>`}
      </tbody></table></div>`;
  const val = (id) => document.getElementById(id).value;
  const save = () => api("/api/settings", { method: "POST", body: {
    base_url: val("base_url").trim(), model: val("model").trim(), api_key: val("api_key").trim() || null,
    temperature: +val("temperature"), max_tokens: +val("max_tokens"), timeout: +val("timeout"),
    max_paper_chars: +val("max_paper_chars"), json_mode: val("json_mode") === "1" } });
  document.getElementById("save").onclick = async () => { try { await save(); toast("已保存"); router(); } catch (e) { toast(e.message, true); } };
  document.getElementById("test").onclick = async () => {
    const st = document.getElementById("test-st"); st.innerHTML = `<span class="spinner"></span>测试中…`;
    try { await save(); const r = await api("/api/settings/test", { method: "POST" }); st.innerHTML = `<span style="color:var(--ok)">连接成功（${r.duration_sec}s）</span>`; }
    catch (e) { st.innerHTML = `<span style="color:var(--bad)">${esc(e.message)}</span>`; }
  };
}
