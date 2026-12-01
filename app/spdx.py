"""受限 SPDX 许可证表达式的解析器。

业务约束：随包组件声明只允许

* 许可证 ID（如 ``MIT``、``Apache-2.0``、``GPL-2.0-only``）；
* 连接词 ``AND``、``OR``（大小写不敏感）；
* 圆括号分组。

不支持 SPDX 异常（``WITH``）、``+`` 后缀及其他语法，遇到即抛
:class:`SPDXError`，由 API 层转换为 ``400`` 响应。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Set, Tuple

_OPERATORS = {"AND", "OR"}


class SPDXError(ValueError):
    """表达式不符合受限语法时抛出。"""


@dataclass(frozen=True)
class License:
    """许可证 ID 叶子节点。"""

    spdx_id: str


@dataclass(frozen=True)
class And:
    """AND 节点：两个子树都必须满足。"""

    left: "Node"
    right: "Node"


@dataclass(frozen=True)
class Or:
    """OR 节点：任选一个子树满足即可。"""

    left: "Node"
    right: "Node"


Node = License | And | Or


def _tokenize(expression: str) -> List[str]:
    tokens: List[str] = []
    buffer = ""
    for ch in expression:
        if ch.isspace():
            if buffer:
                tokens.append(buffer)
                buffer = ""
        elif ch in "()":
            if buffer:
                tokens.append(buffer)
                buffer = ""
            tokens.append(ch)
        else:
            buffer += ch
    if buffer:
        tokens.append(buffer)
    return tokens


class _Parser:
    def __init__(self, tokens: List[str]) -> None:
        self._tokens = tokens
        self._pos = 0

    def _peek(self) -> str | None:
        if self._pos < len(self._tokens):
            return self._tokens[self._pos]
        return None

    def _next(self) -> str:
        token = self._peek()
        if token is None:  # pragma: no cover - 由 parse_or 先行拦截
            raise SPDXError("表达式意外结束")
        self._pos += 1
        return token

    def parse(self) -> Node:
        if not self._tokens:
            raise SPDXError("表达式为空")
        node = self._parse_or()
        if self._peek() is not None:
            raise SPDXError(f"表达式存在无法解析的多余内容: {self._peek()}")
        return node

    def _parse_or(self) -> Node:
        node = self._parse_and()
        while self._peek() is not None and self._peek().upper() == "OR":
            self._next()
            if self._peek() is None:
                raise SPDXError("OR 后缺少许可证或括号表达式")
            node = Or(node, self._parse_and())
        return node

    def _parse_and(self) -> Node:
        node = self._parse_factor()
        while self._peek() is not None and self._peek().upper() == "AND":
            self._next()
            if self._peek() is None:
                raise SPDXError("AND 后缺少许可证或括号表达式")
            node = And(node, self._parse_factor())
        return node

    def _parse_factor(self) -> Node:
        token = self._peek()
        if token is None:
            raise SPDXError("表达式意外结束，缺少许可证或括号表达式")
        if token == "(":
            self._next()
            node = self._parse_or()
            if self._peek() != ")":
                raise SPDXError("缺少右括号 ')'")
            self._next()
            return node
        if token == ")":
            raise SPDXError("存在多余的右括号 ')'")
        self._next()
        upper = token.upper()
        if upper in _OPERATORS:
            raise SPDXError(f"连接词 {upper} 出现在了需要许可证的位置")
        # 显式拒绝受限语法之外的 SPDX 特性。
        if upper == "WITH" or token.endswith("+"):
            raise SPDXError("仅支持许可证 ID、AND、OR 和括号，不支持 WITH 异常或 '+' 后缀")
        return License(token)


def parse(expression: str) -> Node:
    """把 SPDX 表达式字符串解析为 AST。"""

    if not isinstance(expression, str) or not expression.strip():
        raise SPDXError("表达式为空")
    return _Parser(_tokenize(expression)).parse()


def license_ids(node: Node) -> Set[str]:
    """收集 AST 中出现的全部许可证 ID（去重）。"""

    if isinstance(node, License):
        return {node.spdx_id}
    return license_ids(node.left) | license_ids(node.right)


def is_feasible(node: Node, allowed: Set[str]) -> bool:
    """判断在 ``allowed`` 许可集合下表达式是否可满足。

    AND 要求两侧均可满足；OR 任一侧可满足即可；叶子要求 ID 属于集合。
    """

    if isinstance(node, License):
        return node.spdx_id in allowed
    if isinstance(node, And):
        return is_feasible(node.left, allowed) and is_feasible(node.right, allowed)
    return is_feasible(node.left, allowed) or is_feasible(node.right, allowed)


def pick_licenses(node: Node, allowed: Set[str]) -> Tuple[str, ...]:
    """在可满足前提下，确定地选出满足表达式所需的许可证 ID。

    OR 固定优先选择左分支，保证同一输入下试算与签发快照的结果稳定可复现。
    调用方应先用 :func:`is_feasible` 确认可满足。
    """

    if isinstance(node, License):
        if node.spdx_id not in allowed:
            raise SPDXError(f"许可证 {node.spdx_id} 不在可用集合内")
        return (node.spdx_id,)
    if isinstance(node, And):
        return pick_licenses(node.left, allowed) + pick_licenses(node.right, allowed)
    if is_feasible(node.left, allowed):
        return pick_licenses(node.left, allowed)
    return pick_licenses(node.right, allowed)
