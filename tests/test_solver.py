"""试算求解器单元测试。"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from app import solver
from app.solver import PackageLicenseLimitError, run_trial


@dataclass
class FakeComponent:
    id: int
    name: str
    spdx_expression: str


def _comps(*pairs):
    return [FakeComponent(i, f"c{i}", expr) for i, expr in enumerate(pairs, start=1)]


def test_minimal_pending_set_uses_or_sharing():
    # 两个组件都可以走 MIT；最小待申请集合应为 {MIT} 而非各自申请。
    comps = _comps("MIT OR GPL-3.0-only", "MIT OR Apache-2.0")
    outcome = run_trial(comps, approved=set(), denied=set())
    assert outcome["feasible"] is True
    assert outcome["pending_licenses"] == ["MIT"]
    assert outcome["components"][0]["selected_licenses"] == ["MIT"]
    assert outcome["components"][1]["selected_licenses"] == ["MIT"]


def test_approved_licenses_preferred_and_no_pending():
    comps = _comps("MIT OR GPL-3.0-only", "Apache-2.0 AND MIT")
    outcome = run_trial(comps, approved={"MIT", "Apache-2.0"}, denied=set())
    assert outcome["pending_licenses"] == []
    selected = {lic for c in outcome["components"] for lic in c["selected_licenses"]}
    assert selected == {"MIT", "Apache-2.0"}


def test_denied_license_avoided_via_or():
    comps = _comps("MIT OR GPL-3.0-only")
    outcome = run_trial(comps, approved=set(), denied={"MIT"})
    assert outcome["feasible"] is True
    assert outcome["pending_licenses"] == ["GPL-3.0-only"]
    assert outcome["components"][0]["selected_licenses"] == ["GPL-3.0-only"]


def test_denied_license_never_in_candidates_even_if_sorts_first():
    # 禁用项字母序更靠前；若候选池未排除禁用项，最小子集枚举会误选 GPL-3.0-only。
    comps = _comps("MIT OR GPL-3.0-only")
    outcome = run_trial(comps, approved=set(), denied={"GPL-3.0-only"})
    assert outcome["feasible"] is True
    assert outcome["pending_licenses"] == ["MIT"]
    assert outcome["components"][0]["selected_licenses"] == ["MIT"]
    assert "GPL-3.0-only" not in outcome["pending_licenses"]


def test_infeasible_component_when_all_options_denied():
    comps = _comps("MIT OR GPL-3.0-only", "Apache-2.0")
    outcome = run_trial(
        comps, approved=set(), denied={"MIT", "GPL-3.0-only", "Apache-2.0"}
    )
    assert outcome["feasible"] is False
    assert outcome["infeasible_components"] == ["c1", "c2"]
    c1 = next(c for c in outcome["components"] if c["name"] == "c1")
    assert set(c1["blocking_licenses"]) == {"MIT", "GPL-3.0-only"}
    assert c1["selected_licenses"] == []


def test_and_requires_both_sides():
    comps = _comps("MIT AND Apache-2.0")
    outcome = run_trial(comps, approved={"MIT"}, denied=set())
    assert outcome["pending_licenses"] == ["Apache-2.0"]
    assert outcome["components"][0]["selected_licenses"] == ["MIT", "Apache-2.0"]


def test_minimal_set_picks_smallest_cardinality():
    # 申请一个共享许可即可满足两个 OR 组件。
    comps = _comps(
        "BSD-3-Clause OR GPL-3.0-only OR LGPL-2.1-only",
        "BSD-3-Clause OR MPL-2.0",
    )
    outcome = run_trial(comps, approved=set(), denied=set())
    assert outcome["pending_licenses"] == ["BSD-3-Clause"]


def test_distinct_license_limit():
    expressions = [f"LIC-{i}" for i in range(13)]
    with pytest.raises(PackageLicenseLimitError):
        solver.ensure_within_limit(expressions)
    # 12 种恰好允许。
    assert len(solver.ensure_within_limit(expressions[:12])) == 12


def test_empty_package_trial():
    outcome = run_trial([], approved=set(), denied=set())
    assert outcome["feasible"] is True
    assert outcome["pending_licenses"] == []
    assert outcome["components"] == []
