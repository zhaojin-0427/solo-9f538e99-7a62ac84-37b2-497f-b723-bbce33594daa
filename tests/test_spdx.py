"""SPDX 受限解析器单元测试。"""

from __future__ import annotations

import pytest

from app import spdx
from app.spdx import And, License, Or, SPDXError


def test_parse_simple_id():
    node = spdx.parse("MIT")
    assert node == License("MIT")
    assert spdx.license_ids(node) == {"MIT"}


def test_parse_and_or_precedence():
    node = spdx.parse("MIT OR Apache-2.0 AND BSD-3-Clause")
    assert node == Or(License("MIT"), And(License("Apache-2.0"), License("BSD-3-Clause")))


def test_parse_parentheses_change_grouping():
    node = spdx.parse("(MIT OR Apache-2.0) AND BSD-3-Clause")
    assert node == And(Or(License("MIT"), License("Apache-2.0")), License("BSD-3-Clause"))
    assert spdx.license_ids(node) == {"MIT", "Apache-2.0", "BSD-3-Clause"}


def test_lowercase_operators_accepted():
    node = spdx.parse("mit or apache-2.0")
    assert node == Or(License("mit"), License("apache-2.0"))


@pytest.mark.parametrize(
    "expression",
    [
        "",
        "   ",
        "MIT AND",
        "OR MIT",
        "MIT OR (Apache-2.0",
        "(MIT))",
        "MIT Apache-2.0",
        "MIT WITH Classpath-exception-2.0",
        "GPL-2.0+",
        "AND",
        "()",
    ],
)
def test_invalid_expressions_rejected(expression):
    with pytest.raises(SPDXError):
        spdx.parse(expression)


def test_feasible_and_pick_deterministic():
    node = spdx.parse("(MIT OR GPL-3.0-only) AND Apache-2.0")
    allowed = {"MIT", "Apache-2.0"}
    assert spdx.is_feasible(node, allowed)
    assert spdx.pick_licenses(node, allowed) == ("MIT", "Apache-2.0")

    # OR 左优先：左侧可用时固定选左。
    node_or = spdx.parse("MIT OR GPL-3.0-only")
    assert spdx.pick_licenses(node_or, {"MIT", "GPL-3.0-only"}) == ("MIT",)
    assert spdx.pick_licenses(node_or, {"GPL-3.0-only"}) == ("GPL-3.0-only",)


def test_pick_raises_when_infeasible():
    node = spdx.parse("MIT AND GPL-3.0-only")
    with pytest.raises(SPDXError):
        spdx.pick_licenses(node, {"MIT"})
