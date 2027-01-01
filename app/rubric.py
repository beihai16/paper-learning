"""通用评分标准（带版本）。

对应方案第四节 5：四个维度及暂定权重，每个维度有等级描述。
模型只负责按等级描述逐检查点判级（0–4 或“证据不足”），分数由程序汇总。
"""
from __future__ import annotations

from typing import Any

from . import db

LEVEL_SCALE = {
    "4": "完整准确：能用自己的话讲清要点及其理由/依据，无实质错误",
    "3": "基本正确：主要要点正确，个别细节缺失或表述不够精确",
    "2": "部分理解：抓住部分要点，但缺少关键理由、关系或证据，或有轻微误解",
    "1": "理解薄弱：仅有零散印象，或存在影响理解的误解",
    "0": "未理解/错误：回答与原文矛盾、空白或完全偏题",
}

DEFAULT_RUBRIC: dict[str, Any] = {
    "level_scale": LEVEL_SCALE,
    "dimensions": [
        {
            "key": "storyline",
            "name": "论文主线重建",
            "weight": 0.30,
            "description": "能否串起问题、思路、论证与结论：为什么做、怎样做、如何验证、最终说明什么。",
            "levels": {
                "4": "能完整、有逻辑地串起研究问题→核心思路→验证方式→结论，各环节衔接清楚。",
                "3": "主线基本完整，个别环节（如验证方式与结论的对应）较模糊。",
                "2": "能说出若干环节，但环节间缺少因果衔接，或遗漏关键环节。",
                "1": "只有零散片段（如只记得方法名），无法形成主线。",
                "0": "无法描述或描述与论文不符。",
            },
            "example": "4 级示例：'论文针对 X 在 Y 场景下的 Z 问题，提出用 A 替代 B，因为 B 存在 C 缺陷；在 D 数据集上通过消融证明 A 的作用，结论是……'",
        },
        {
            "key": "core",
            "name": "核心内容理解",
            "weight": 0.30,
            "description": "能否解释关键贡献、机制和设计理由，以及模块之间的关系。",
            "levels": {
                "4": "准确解释机制如何工作、为什么这样设计（作者给出的理由），以及与其他模块的关系。",
                "3": "机制解释正确，设计理由或模块关系略有欠缺。",
                "2": "能描述做了什么，但说不清为什么这样设计或如何起作用。",
                "1": "对机制的描述含有明显误解。",
                "0": "无法描述或完全错误。",
            },
            "example": "2 级示例：能说出'用了多头注意力'，但说不清多头相对单头解决了什么问题。",
        },
        {
            "key": "evidence",
            "name": "论证与证据理解",
            "weight": 0.25,
            "description": "能否说明结论的依据（哪些实验/推导支持哪个结论），区分事实、证据和推测。",
            "levels": {
                "4": "能准确指出支持结论的实验或推导，并说明其能证明什么、不能证明什么。",
                "3": "能对应主要证据与结论，个别对应关系不精确。",
                "2": "知道有哪些实验，但不清楚它们分别支持哪个结论。",
                "1": "把推测当作已证明的结论，或证据对应明显错误。",
                "0": "无法说明任何依据。",
            },
            "example": "4 级示例：'消融表说明去掉模块 A 后下降 3 点，支持 A 有用；但没有验证在更大模型上是否成立。'",
        },
        {
            "key": "limits",
            "name": "边界与局限理解",
            "weight": 0.15,
            "description": "能否识别假设、适用范围、未验证内容和局限。",
            "levels": {
                "4": "能指出关键假设、适用范围及其对结论的影响，并区分作者承认的局限与自己的推断。",
                "3": "能指出主要假设或局限，影响分析较浅。",
                "2": "只能泛泛而谈（如'数据不够多'），与本文具体内容关联弱。",
                "1": "对适用范围有误解，如把局部结论推广到全部场景。",
                "0": "无法说明。",
            },
            "example": "",
        },
    ],
    "rules": [
        "评分按检查点及其重要性汇总，不按题目数量平均；同一检查点被多次追问只取一个综合等级，不重复扣分。",
        "进阶（advanced）检查点单独展示，不计入总分。",
        "某维度没有可判断的证据时标记为“证据不足”，不记零分；总分只在有证据的维度上按权重归一，并标记为不完整。",
        "自信程度不计入理解分数，仅用于识别“自信但错误”。",
        "措辞与原文不同但含义正确应视为正确；评价重点是内容和逻辑，而不是是否复现原文措辞。",
    ],
}


def ensure_default_rubric() -> None:
    if db.q1("SELECT id FROM rubric_versions LIMIT 1"):
        return
    db.insert("rubric_versions", {
        "version": 1,
        "data_json": db.jdump(DEFAULT_RUBRIC),
        "change_reason": "初始版本（依据项目方案暂定维度与权重）",
        "active": 1,
        "created_at": db.now(),
    })


def validate_rubric(data: dict) -> dict:
    dims = data.get("dimensions")
    if not isinstance(dims, list) or not dims:
        raise ValueError("dimensions 必须是非空列表")
    keys = set()
    total = 0.0
    for d in dims:
        for f in ("key", "name", "weight", "levels"):
            if f not in d:
                raise ValueError(f"维度缺少字段 {f}")
        if d["key"] in keys:
            raise ValueError(f"维度 key 重复：{d['key']}")
        keys.add(d["key"])
        w = float(d["weight"])
        if w < 0:
            raise ValueError("权重不能为负")
        total += w
        missing = [lv for lv in ("0", "1", "2", "3", "4") if lv not in {str(k) for k in d["levels"]}]
        if missing:
            raise ValueError(f"维度 {d['key']} 缺少等级描述 {missing}")
    if abs(total - 1.0) > 1e-6:
        raise ValueError(f"权重之和应为 1，当前为 {total:.3f}")
    data.setdefault("level_scale", LEVEL_SCALE)
    data.setdefault("rules", DEFAULT_RUBRIC["rules"])
    return data


def get_rubric(rubric_id: int | None = None) -> dict:
    if rubric_id is None:
        row = db.q1("SELECT * FROM rubric_versions WHERE active = 1 ORDER BY version DESC LIMIT 1")
    else:
        row = db.q1("SELECT * FROM rubric_versions WHERE id = ?", (rubric_id,))
    if not row:
        raise LookupError("评分标准不存在")
    row["data"] = db.jload(row.pop("data_json"), {})
    return row


def dimension_keys(rubric_data: dict) -> list[str]:
    return [d["key"] for d in rubric_data["dimensions"]]
