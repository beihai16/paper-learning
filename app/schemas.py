"""大模型输出的结构校验（Pydantic）。字段名与提示词中的 JSON 约定一致。"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

Level = Literal["core", "deep", "advanced"]

GENERAL_TAGS = {
    "storyline": "主线组织：难以串起问题-方法-验证-结论",
    "design_rationale": "设计理由：能说出做了什么，说不清为什么这样设计",
    "component_relations": "模块关系：说不清各组成部分之间如何配合",
    "evidence_conclusion": "证据与结论：不清楚哪些实验/推导支持哪个结论",
    "experimental_setup": "实验设置：任务定义、数据集、指标、基线理解不清",
    "assumptions_limits": "假设与局限：难以识别前提假设、适用范围",
    "fact_vs_speculation": "事实与推测：把作者推测或自己推断当作已证明结论",
    "formalism": "公式与形式化：难以把公式/符号与直观含义对应",
    "prior_work_positioning": "相关工作定位：不清楚与已有方法的区别和联系",
    "detail_recall": "关键细节记忆：重要数值/设置/定义遗忘",
}


class Evidence(BaseModel):
    page: Optional[int] = None
    quote: str = ""


class Checkpoint(BaseModel):
    id: str
    title: str
    level: Level
    dimension: str
    importance: int = Field(ge=1, le=3)
    focus: str = Field(description="要检查的理解点")
    key_points: list[str] = Field(default_factory=list)
    author_explained: bool = True
    evidence: list[Evidence] = Field(default_factory=list)
    caveat: Optional[str] = None


class PaperAnalysis(BaseModel):
    title: str = ""
    paper_type: str = "method"
    one_sentence: str = ""
    research_problem: str = ""
    main_contributions: list[str] = Field(default_factory=list)
    storyline: str = ""
    checkpoints: list[Checkpoint]

    @field_validator("checkpoints")
    @classmethod
    def _non_empty(cls, v):
        if len(v) < 4:
            raise ValueError("检查点过少（至少 4 个）")
        ids = [c.id for c in v]
        if len(set(ids)) != len(ids):
            raise ValueError("检查点 id 重复")
        return v


class RetellingItem(BaseModel):
    checkpoint_id: str
    note: str = ""


class RetellingAnalysis(BaseModel):
    covered: list[RetellingItem] = Field(default_factory=list)
    missing: list[RetellingItem] = Field(default_factory=list)
    possible_confusions: list[RetellingItem] = Field(default_factory=list)
    logic_breaks: list[str] = Field(default_factory=list)
    summary: str = ""


class GeneratedQuestion(BaseModel):
    text: str
    checkpoint_ids: list[str] = Field(min_length=1)
    qtype: str = "explain"
    level: Level = "core"
    reason: str = ""


class QuestionSet(BaseModel):
    questions: list[GeneratedQuestion] = Field(min_length=1)


class QuestionGrade(BaseModel):
    question_id: int
    verdict: Literal["correct", "partial", "incorrect", "no_answer", "unclear"]
    correct_points: list[str] = Field(default_factory=list)
    missing_points: list[str] = Field(default_factory=list)
    misconceptions: list[str] = Field(default_factory=list)
    to_confirm: list[str] = Field(default_factory=list)
    comment: str = ""


class CheckpointJudgment(BaseModel):
    checkpoint_id: str
    level: Optional[int] = Field(default=None, ge=0, le=4, description="null 表示证据不足")
    evidence_question_ids: list[int] = Field(default_factory=list)
    uses_retelling: bool = False
    rationale: str = ""


class Observation(BaseModel):
    tag: str
    polarity: Literal["weak", "strong"]
    description: str = ""
    question_ids: list[int] = Field(default_factory=list)


class GradingResult(BaseModel):
    question_grades: list[QuestionGrade]
    checkpoint_judgments: list[CheckpointJudgment]
    overall_feedback: str = ""
    next_steps: list[str] = Field(default_factory=list)
    observations: list[Observation] = Field(default_factory=list)


class Hint(BaseModel):
    text: str


class DisputeReview(BaseModel):
    decision: Literal["invalidate_question", "regrade", "reject"]
    explanation: str
