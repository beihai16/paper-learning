"""提示词模板。所有输出均要求严格 JSON，由 schemas.py 校验。"""
from __future__ import annotations

import json

from .schemas import GENERAL_TAGS

COMMON_SYSTEM = (
    "你是一名严谨的 AI 论文阅读导师，帮助一名中文学习者检查其对整篇论文的理解。"
    "使用中文表达，必要时保留英文术语。只依据提供的论文原文作判断，原文没有说明的内容不能编造为“标准答案”。"
    "你必须只输出一个合法的 JSON 对象，不要输出 Markdown 或任何额外文字。"
)


def _j(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=1)


def _dims(rubric: dict) -> str:
    return "\n".join(f"- {d['key']}：{d['name']}——{d.get('description', '')}" for d in rubric["dimensions"])


# ------------------------------------------------------------------ 1. 论文分析与检查点

def analyze_paper(paper_text: str, rubric: dict, truncated: bool, warnings: list[str]) -> tuple[str, str]:
    dim_keys = [d["key"] for d in rubric["dimensions"]]
    user = f"""请分析下面这篇论文，为“读完整篇论文后的理解测试”建立专属检查点。

## 评价维度（每个检查点必须归属其中一个 dimension）
{_dims(rubric)}

## 检查点要求
1. 数量 10–18 个，分三个层次：
   - core（核心，约 6–9 个）：不理解就无法说清本文主要贡献的内容，必须包含至少 1 个 dimension=storyline 的主线检查点；
   - deep（深入，约 3–6 个）：关键设计细节、模块关系、实验设置与结论的对应；
   - advanced（进阶，约 1–3 个）：需要综合推理的挑战（如方法迁移条件、结论的边界），不计入总分。
2. 根据论文类型调整侧重：方法论文关注机制与设计理由；评测/基准论文关注任务定义与评价依据；理论论文关注假设与推导；综述关注分类逻辑与路线关系。
3. 优先检查影响主要贡献理解的细节，不要考查零散事实。具体数值（超参数、数据规模、训练时长、硬件、BLEU 等分数）不应作为 key_points 的必答内容；
   需要时写成定性要点（如“显著超过此前最佳且训练成本更低”）。纯训练配置类内容（优化器、硬件、学习率调度）一般不设检查点，除非它是本文贡献的一部分。
   每个计分维度（{", ".join(dim_keys)}）都必须至少有 1 个 core 或 deep 检查点；特别是边界与局限维度，应从论文的假设、适用条件、未验证的内容中找出至少 1 个 deep 级检查点。
4. key_points：一个好的回答应包含的要点（3–5 条，中文，可保留英文术语）。
5. evidence：1–3 条原文依据。quote 必须**逐字复制**原文中的连续片段（保持原文语言，20–200 字符），page 为该片段所在的 [[第N页]] 编号。不要改写、翻译或拼接引文。
6. 如果某个设计的动机作者没有给出解释，设置 author_explained=false，并在 key_points 中写明“作者未说明理由”，不得编造动机。
7. 如果检查点依赖公式、图表，而提取的文本可能不完整，请在 caveat 中说明限制。
8. importance：3=对主要贡献至关重要，2=重要，1=补充。
9. dimension 取值只能是：{", ".join(dim_keys)}。

## 输出 JSON 格式
{{
  "title": "论文标题",
  "paper_type": "method | evaluation | theory | survey | analysis | other",
  "one_sentence": "一句话概括",
  "research_problem": "研究问题",
  "main_contributions": ["贡献1", "贡献2"],
  "storyline": "论文主线：为什么做→怎样做→如何验证→说明什么（150 字以内）",
  "checkpoints": [
    {{"id": "C1", "title": "简短标题", "level": "core", "dimension": "storyline", "importance": 3,
      "focus": "要检查学习者是否理解……", "key_points": ["要点1", "要点2"],
      "author_explained": true, "evidence": [{{"page": 1, "quote": "逐字原文"}}], "caveat": null}}
  ]
}}

## 文本提取说明
{"；".join(warnings)}{"；正文过长，部分内容已省略。" if truncated else ""}

## 论文正文（[[第N页]] 为页码标记）
{paper_text}
"""
    return COMMON_SYSTEM, user


# ------------------------------------------------------------------ 2. 独立复述分析

def analyze_retelling(analysis: dict, checkpoints: list[dict], retelling: str) -> tuple[str, str]:
    cps = [{k: c[k] for k in ("id", "title", "level", "focus", "key_points")} for c in checkpoints]
    user = f"""学习者读完论文后，不看原文用自己的话复述了整篇论文。请对照检查点分析这段复述。

注意：复述没有提到某个检查点，只能说明“未提及”，不能直接判为“不理解”——这些将通过后续提问确认。
只有当复述中的说法与论文内容矛盾或混淆时，才列入 possible_confusions。

## 论文主线（参考）
{analysis.get("storyline", "")}

## 检查点
{_j(cps)}

## 学习者的复述
{retelling or "（学习者未填写复述）"}

## 输出 JSON 格式
{{
  "covered": [{{"checkpoint_id": "C1", "note": "复述中如何体现"}}],
  "missing": [{{"checkpoint_id": "C3", "note": "未提及的内容"}}],
  "possible_confusions": [{{"checkpoint_id": "C2", "note": "复述原话 + 可能的问题"}}],
  "logic_breaks": ["主线中的断点，如：说了方法但没说明它解决什么问题"],
  "summary": "对复述的简短中立评价（不打分）"
}}
"""
    return COMMON_SYSTEM, user


# ------------------------------------------------------------------ 3. 出题

def generate_questions(analysis: dict, checkpoints: list[dict], retelling_analysis: dict | None,
                       personalization: dict, n_target: int, n_min: int, n_max: int,
                       snippets: dict[str, list[dict]]) -> tuple[str, str]:
    cps = []
    for c in checkpoints:
        cps.append({
            "id": c["id"], "title": c["title"], "level": c["level"], "dimension": c["dimension"],
            "importance": c["importance"], "focus": c["focus"], "key_points": c["key_points"],
            "author_explained": c.get("author_explained", True),
            "evidence": [e.get("quote", "")[:200] for e in c.get("evidence", [])],
        })
    user = f"""请为学习者生成本次理解测试的主要问题。

## 数量
默认约 {n_target} 道，可根据论文复杂度在 {n_min}–{n_max} 道之间调整。

## 出题规则
1. 每个 core 检查点至少有 1 道题覆盖（这是硬性要求，不能因为学习者过去表现好而跳过）。deep 检查点尽量覆盖；advanced 最多 2 道。
2. 题型以“简短解释题”为主（qtype: explain / why / relation / evidence / limitation / compare / transfer），要求学习者用自己的话回答，3–6 句话即可答完。
3. 题干不能泄露答案，也不要只考原文措辞或零散数字。
4. 结合复述分析：对“未提及”的检查点要提问确认是否理解；对“可能混淆”的内容要设计能区分理解与误解的问题。
5. 结合长期记录（如有）：对历史薄弱项相关的检查点，增加提问或采用更细的分步问法；对历史优势项保持正常检查，可适当加深。
6. 如果检查点 author_explained=false，不要问“作者为什么这样设计”，可改问“这个设计起到什么作用 / 你如何理解它的合理性”，并在 reason 中注明。
7. reason 字段说明出题原因，例如“核心覆盖”“复述未提及：……”“复述可能混淆：……”“历史薄弱：design_rationale”。
8. 题目按从主线到细节、从核心到进阶的顺序排列。
9. 学习者刚刚完成了独立复述，**不要再出“请复述/概括整篇论文主线”之类的题**。主线（storyline）检查点主要依据复述判断；
   若复述中主线有断点，只针对断点出 1 道具体问题（如“翻译实验之外的实验分别支撑了什么主张”）。
10. 控制测试负担：优先在 {n_target} 道左右；一道题可以同时覆盖关系紧密的多个检查点（checkpoint_ids 可有多个）。
    只有在核心检查点很多、且确实无法合并时才超过 {n_target} 道。

## 论文概况
标题：{analysis.get("title", "")}
类型：{analysis.get("paper_type", "")}
主线：{analysis.get("storyline", "")}

## 检查点
{_j(cps)}

## 独立复述分析
{_j(retelling_analysis) if retelling_analysis else "（本次测试没有复述环节）"}

## 长期记录中的个性化信息
{_j(personalization) if personalization.get("weak") or personalization.get("strong") else "（暂无足够的历史记录，按正常强度检查）"}

## 相关原文片段（供出题参考）
{_j(snippets)}

## 输出 JSON 格式
{{"questions": [{{"text": "题干", "checkpoint_ids": ["C1"], "qtype": "why", "level": "core", "reason": "核心覆盖"}}]}}
"""
    return COMMON_SYSTEM, user


def generate_retest_questions(analysis: dict, targets: list[dict], stage: str, personalization: dict,
                              n_min: int, n_max: int) -> tuple[str, str]:
    purpose = (
        "回读后复测：学习者已看过上一轮的反馈并回读原文。请针对这些检查点，**换一种问法或角度**出题，"
        "不要与原题意思重复，避免仅凭记住原题答案就能答对（例如改为让学习者举例、比较、推演“如果去掉该设计会怎样”、或把结论与证据对应）。"
        if stage == "retest" else
        "延迟复测：距离首次测试已经过去一段时间。请检查学习者是否还能回忆并解释关键内容，问法需与历史题目不同。"
    )
    user = f"""{purpose}

## 数量
{n_min}–{n_max} 道，每个目标检查点至少 1 道。题型以简短解释题为主。

## 论文概况
标题：{analysis.get("title", "")}
主线：{analysis.get("storyline", "")}

## 目标检查点（含此前的问题与表现）
{_j(targets)}

## 长期记录中的个性化信息
{_j(personalization) if personalization.get("weak") else "（无）"}

## 输出 JSON 格式
{{"questions": [{{"text": "题干", "checkpoint_ids": ["C1"], "qtype": "transfer", "level": "core", "reason": "复测：换问法检查……"}}]}}
"""
    return COMMON_SYSTEM, user


# ------------------------------------------------------------------ 4. 批改与判级

def grade(rubric: dict, analysis: dict, checkpoints: list[dict], retelling: str | None,
          qa: list[dict], snippets: dict, review_notes: list[str]) -> tuple[str, str]:
    dims = [{"key": d["key"], "name": d["name"], "levels": d["levels"]} for d in rubric["dimensions"]]
    cps = [{
        "id": c["id"], "title": c["title"], "level": c["level"], "dimension": c["dimension"],
        "focus": c["focus"], "key_points": c["key_points"], "author_explained": c.get("author_explained", True),
        "evidence": c.get("evidence", []), "caveat": c.get("caveat"),
    } for c in checkpoints]
    tags = "\n".join(f"- {k}：{v}" for k, v in GENERAL_TAGS.items())
    user = f"""请批改学习者的论文理解测试。你只负责逐题分析与逐检查点判级，分数由程序按规则汇总。

## 评分标准（版本内容）
等级通用含义：{_j(rubric.get("level_scale", {}))}
各维度等级描述：
{_j(dims)}
规则：
{chr(10).join("- " + r for r in rubric.get("rules", []))}

## 批改要求
1. 评价重点是内容和逻辑；措辞不同但含义正确应视为正确；中文回答、英文术语混用都可以。
   不要求精确复述具体数值（超参数、分数、数据规模、训练时长等），定性说法正确即可；只有当题目本身就在考查数值含义时才看数值。
   因此 missing_points 和 next_steps 中不要列出“未提及某个具体数值”，也不要建议学习者去“记住”数值，而应指向需要理解的关系、理由或证据。
2. 对每道题给出 verdict 及正确要点、缺失要点、误解、待确认内容（to_confirm：回答含糊、无法判断是否理解的部分）。
3. 对每个检查点给出**一个**综合等级 level（0–4），综合所有相关题目的回答（以及复述，若与该检查点相关）。同一检查点被多次提问时只给一个等级，不重复扣分。
   - 如果本次测试根本没有题目或复述涉及该检查点，level 设为 null（证据不足），不要给 0。
   - 如果有题目明确考查了该检查点，但学习者未作答或回答“不记得”，这本身就是证据，应按等级描述判 0 或 1，不能设为 null。
   - 若 author_explained=false，学习者对设计动机的合理推断不应因“与作者说法不同”而扣分。
   - 若检查点有 caveat（原文提取可能不完整），判级应保守，并在 rationale 中说明。
4. 被标记为“无效题目”的题不参与判级。
5. observations：归纳本次测试中有明确证据的**通用阅读能力**表现（与具体论文无关的能力），tag 从下列标签中选择；每条必须引用 question_ids；只有证据明确时才写，宁缺毋滥：
{tags}
6. overall_feedback 简要说明整体理解情况；next_steps 给出具体的回读建议（指出页码/章节）。

## 论文概况
标题：{analysis.get("title", "")}
主线：{analysis.get("storyline", "")}

## 检查点（含参考要点与原文依据）
{_j(cps)}

## 学习者的独立复述
{retelling or "（本次无复述）"}

## 题目与回答
{_j(qa)}

## 与各题相关的原文片段（检索所得）
{_j(snippets)}

## 复核说明（来自学习者的异议处理，如有）
{chr(10).join("- " + n for n in review_notes) if review_notes else "（无）"}

## 输出 JSON 格式
{{
  "question_grades": [{{"question_id": 1, "verdict": "partial", "correct_points": [], "missing_points": [], "misconceptions": [], "to_confirm": [], "comment": "简短点评"}}],
  "checkpoint_judgments": [{{"checkpoint_id": "C1", "level": 3, "evidence_question_ids": [1], "uses_retelling": true, "rationale": "判级理由"}}],
  "overall_feedback": "……",
  "next_steps": ["回读第 3 页 Method 部分，重点关注……"],
  "observations": [{{"tag": "design_rationale", "polarity": "weak", "description": "……", "question_ids": [2, 5]}}]
}}
verdict 取值：correct / partial / incorrect / no_answer / unclear。
"""
    return COMMON_SYSTEM, user


# ------------------------------------------------------------------ 5. 分层提示

HINT_LEVELS = {
    1: "方向提示：只指出应该从哪个角度思考、回读哪一部分（给出页码），不透露答案要点。50–100 字。",
    2: "具体提示：指出答案需要涉及的 1–2 个关键概念或关系，并给出原文中相关句子的位置，但仍不直接给出完整答案。80–150 字。",
    3: "完整解释：给出完整、准确的解释，说明各要点及其依据，引用原文关键句（保留原文语言）并标注页码；如作者未说明理由需明确指出。200–400 字。",
}


def hint(question: str, checkpoints: list[dict], answer: str | None, grade: dict | None, level: int,
         snippets: list[dict]) -> tuple[str, str]:
    user = f"""学习者在一道论文理解题上需要帮助。请给出第 {level} 级提示。

第 {level} 级要求：{HINT_LEVELS[level]}

## 题目
{question}

## 相关检查点（参考要点与原文依据）
{_j([{k: c.get(k) for k in ("title", "focus", "key_points", "author_explained", "evidence", "caveat")} for c in checkpoints])}

## 学习者此前的回答
{answer or "（未作答）"}

## 批改意见
{_j(grade) if grade else "（无）"}

## 相关原文片段
{_j(snippets)}

## 输出 JSON 格式
{{"text": "提示内容"}}
"""
    return COMMON_SYSTEM, user


# ------------------------------------------------------------------ 6. 异议复核

def review_dispute(question: str, checkpoints: list[dict], answer: str | None, grade: dict | None,
                   dispute: str, snippets: list[dict]) -> tuple[str, str]:
    user = f"""学习者对一道题目或其批改提出了异议。请依据原文客观复核，不要为了迎合学习者而改变判断，也不要固执于原批改。

decision 取值：
- invalidate_question：题目本身有歧义、超出原文、或依据错误，应作废（不计入评价）；
- regrade：题目有效，但原批改有误，应重新批改；
- reject：原题和原批改均合理，维持不变。

## 题目
{question}

## 相关检查点
{_j([{k: c.get(k) for k in ("id", "title", "key_points", "author_explained", "evidence")} for c in checkpoints])}

## 学习者回答
{answer or "（未作答）"}

## 原批改
{_j(grade) if grade else "（无）"}

## 学习者的异议
{dispute}

## 相关原文片段
{_j(snippets)}

## 输出 JSON 格式
{{"decision": "regrade", "explanation": "复核理由（中文，说明依据的原文）"}}
"""
    return COMMON_SYSTEM, user
