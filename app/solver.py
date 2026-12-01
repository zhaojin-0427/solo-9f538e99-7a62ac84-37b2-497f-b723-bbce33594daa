"""合规试算核心逻辑。

输入当前全部组件声明与两份名单，输出：

* 每个组件在满足声明、避开禁用许可前提下选用的许可证；
* 全包还需申请（当前未批准）的许可证种类，种类数做到最少且去重；
* 无合规选项的组件及卡住它们的禁用许可证。
"""

from __future__ import annotations

from itertools import combinations
from typing import Iterable, List, Sequence, Set, Tuple

from app import spdx

# 业务约束：整个软件包最多涉及 12 种许可证。
MAX_DISTINCT_LICENSES = 12


class PackageLicenseLimitError(ValueError):
    """全包涉及的许可证种类超过 12 种。"""


def collect_distinct_licenses(expressions: Iterable[str]) -> Set[str]:
    ids: Set[str] = set()
    for expression in expressions:
        ids |= spdx.license_ids(spdx.parse(expression))
    return ids


def ensure_within_limit(expressions: Sequence[str]) -> Set[str]:
    ids = collect_distinct_licenses(expressions)
    if len(ids) > MAX_DISTINCT_LICENSES:
        raise PackageLicenseLimitError(
            f"全包涉及 {len(ids)} 种许可证，超过上限 {MAX_DISTINCT_LICENSES} 种: "
            f"{sorted(ids)}"
        )
    return ids


def _blocking_licenses(ast: spdx.Node, denied: Set[str]) -> List[str]:
    return sorted(spdx.license_ids(ast) & denied)


def run_trial(components: Sequence, approved: Set[str], denied: Set[str]) -> dict:
    """执行一次试算。

    ``components`` 为含 ``id``、``name``、``spdx_expression`` 的对象序列，
    按 id 升序传入以保证输出确定。
    """

    parsed = [(c, spdx.parse(c.spdx_expression)) for c in components]

    # 1. 识别完全没有合规选项的组件。
    #    未批准的许可可以补申请，不构成阻断；唯一无法绕过的是禁用许可。
    #    因此当表达式在“全部非禁用叶子”构成的集合下都不可满足时，该组件无解。
    all_licenses: Set[str] = set()
    for _, ast in parsed:
        all_licenses |= spdx.license_ids(ast)
    universe_allowed = all_licenses - denied

    infeasible: List[dict] = []
    workable: List[Tuple] = []
    for component, ast in parsed:
        if not spdx.is_feasible(ast, allowed=universe_allowed):
            infeasible.append(
                {
                    "component_id": component.id,
                    "name": component.name,
                    "spdx_expression": component.spdx_expression,
                    "selected_licenses": [],
                    "blocking_licenses": _blocking_licenses(ast, denied),
                }
            )
        else:
            workable.append((component, ast))

    # 2. 已批准且未禁用的许可立即可用；其余“非禁用”出现过的许可作为申请候选。
    #    禁用许可绝不进入候选池，保证枚举与最终选许可都不会落到禁用项上。
    base_allowed = approved - denied
    candidate_pool: Set[str] = set()
    for _, ast in workable:
        candidate_pool |= spdx.license_ids(ast)
    candidates = sorted((candidate_pool - base_allowed) - denied)

    chosen_extra: Set[str] = set()
    if workable:
        found = False
        # 按申请种类数从少到多枚举；候选最多 12 个，子集枚举成本可接受。
        for size in range(len(candidates) + 1):
            for subset in combinations(candidates, size):
                allowed = base_allowed | set(subset)
                if all(spdx.is_feasible(ast, allowed) for _, ast in workable):
                    chosen_extra = set(subset)
                    found = True
                    break
            if found:
                break
        # workable 非空时，取全集必然可行（禁用项已在第 1 步排除）。
        if not found:  # pragma: no cover - 理论不可达
            raise RuntimeError("试算求解失败")

    allowed = base_allowed | chosen_extra

    # 3. 用确定的 OR 左优先策略为各组件选定具体许可证。
    component_results: List[dict] = []
    selected_all: Set[str] = set()
    for component, ast in workable:
        selected = list(spdx.pick_licenses(ast, allowed))
        selected_all.update(selected)
        component_results.append(
            {
                "component_id": component.id,
                "name": component.name,
                "spdx_expression": component.spdx_expression,
                "selected_licenses": selected,
                "blocking_licenses": [],
            }
        )

    # 待申请 = 实际选用到、且当前尚未批准（或在禁用名单中，需走解禁+审批）的许可。
    pending = sorted(selected_all - approved)

    return {
        "feasible": not infeasible,
        "pending_licenses": pending,
        "components": component_results + infeasible,
        "infeasible_components": [item["name"] for item in infeasible],
        "snapshot": {
            "approved": sorted(approved),
            "denied": sorted(denied),
            "components": [
                {
                    "component_id": c.id,
                    "name": c.name,
                    "spdx_expression": c.spdx_expression,
                }
                for c, _ in parsed
            ],
        },
    }
