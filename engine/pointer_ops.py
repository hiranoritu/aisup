"""コード中のポインタ演算の有無（分析用の記録。判定規則には使わない）。

主課題3（配列をポインタで走査する）で、課題文の指示どおりポインタで走査したかを分析で確かめるため、
提出コードと課題終了時のコードについて Tree-sitter C の構文木から数える（2026-12-01 決定）。

数えるもの（型の解析はしないので、宣言から「ポインタ・配列の名前」を集めて判断する）:
- ptr_increment     : ポインタ名に対する ++ / -- （p++、--q など）
- ptr_compound      : ポインタ名に対する += / -=
- ptr_plus          : ポインタ名・配列名と整数の + / - （p + i、arr + n - 1 など）
- deref_of_sum      : 和の間接参照 *(p + i)
- deref             : 間接参照 *x の総数
- subscript         : 添字 a[i] の総数
uses_pointer_arith は ptr_increment・ptr_compound・ptr_plus・deref_of_sum のどれかが 1 以上。
関数ごとの内訳を by_function に残す。構文エラーがあれば ok=false（数えない）。
"""
from __future__ import annotations

from typing import Any, Optional

KEYS = ("ptr_increment", "ptr_compound", "ptr_plus", "deref_of_sum", "deref", "subscript")
ARITH_KEYS = ("ptr_increment", "ptr_compound", "ptr_plus", "deref_of_sum")

_parser = None


def _get_parser():
    global _parser
    if _parser is None:
        import tree_sitter_c as tsc  # noqa: WPS433
        from tree_sitter import Language, Parser
        _parser = Parser(Language(tsc.language()))
    return _parser


def _text(node) -> str:
    return node.text.decode("utf-8", "replace") if node is not None and node.text is not None else ""


def _declared_names(root) -> set[str]:
    """ポインタまたは配列として宣言された名前（引数を含む。スコープは区別しない）。"""
    names: set[str] = set()
    stack = [root]
    while stack:
        n = stack.pop()
        if n.type in ("pointer_declarator", "array_declarator"):
            d = n
            while d is not None and d.type in ("pointer_declarator", "array_declarator", "init_declarator",
                                               "parenthesized_declarator"):
                d = d.child_by_field_name("declarator")
            if d is not None and d.type == "identifier":
                names.add(_text(d))
        stack.extend(n.children)
    return names


def _strip_parens(n):
    while n is not None and n.type == "parenthesized_expression" and n.named_child_count == 1:
        n = n.named_children[0]
    return n


def _count(node, ptrs: set[str]) -> dict[str, int]:
    c = dict.fromkeys(KEYS, 0)
    stack = [node]
    while stack:
        n = stack.pop()
        t = n.type
        if t == "update_expression":
            arg = _strip_parens(n.child_by_field_name("argument"))
            if arg is not None and arg.type == "identifier" and _text(arg) in ptrs:
                c["ptr_increment"] += 1
        elif t == "assignment_expression":
            op = n.child_by_field_name("operator")
            left = _strip_parens(n.child_by_field_name("left"))
            if op is not None and op.type in ("+=", "-=") and left is not None \
                    and left.type == "identifier" and _text(left) in ptrs:
                c["ptr_compound"] += 1
        elif t == "binary_expression":
            op = n.child_by_field_name("operator")
            if op is not None and op.type in ("+", "-"):
                for side in ("left", "right"):
                    s = _strip_parens(n.child_by_field_name(side))
                    if s is not None and s.type == "identifier" and _text(s) in ptrs:
                        c["ptr_plus"] += 1
                        break
        elif t == "pointer_expression":
            op = n.child_by_field_name("operator")
            if op is not None and op.type == "*":
                c["deref"] += 1
                arg = _strip_parens(n.child_by_field_name("argument"))
                if arg is not None and arg.type == "binary_expression":
                    aop = arg.child_by_field_name("operator")
                    if aop is not None and aop.type in ("+", "-"):
                        c["deref_of_sum"] += 1
        elif t == "subscript_expression":
            c["subscript"] += 1
        stack.extend(n.children)
    return c


def _fn_name(fn) -> str:
    d = fn.child_by_field_name("declarator")
    while d is not None and d.type != "function_declarator":
        d = d.child_by_field_name("declarator")
    if d is None:
        return ""
    return _text(d.child_by_field_name("declarator"))


def analyze(src: Optional[str]) -> dict[str, Any]:
    """{ok, uses_pointer_arith, <KEYS>, by_function: {名前: {<KEYS>, uses_pointer_arith}}}。失敗時は ok=false と error。"""
    if not isinstance(src, str):
        return {"ok": False, "error": "no_code"}
    try:
        parser = _get_parser()
    except ImportError:
        return {"ok": False, "error": "no_tree_sitter"}
    root = parser.parse(src.encode("utf-8")).root_node
    if root.has_error:
        return {"ok": False, "error": "syntax_error"}
    ptrs = _declared_names(root)
    total = _count(root, ptrs)
    by_fn = {}
    for n in root.named_children:
        if n.type == "function_definition":
            c = _count(n, ptrs)
            c["uses_pointer_arith"] = any(c[k] for k in ARITH_KEYS)
            by_fn[_fn_name(n)] = c
    return {"ok": True, "uses_pointer_arith": any(total[k] for k in ARITH_KEYS), **total, "by_function": by_fn}
