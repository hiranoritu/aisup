"""学習者用 AI の回答の監視（2026-12-14。learner-v2 の方針が守られているかを予備実験で確かめる）。

回答の差し替えやブロックはしない。AI_RESPONSE に full_program_in_response（0/1）と内訳を記録するだけ。
判定エンジンには入れない（engine/ は Tree-sitter の有無で結果が変わらないようにする）。

1 とするもの（回答のコードブロックのどれかに）：
  - 本体のある main の定義（完成したプログラム）
  - 課題の target_functions の、本体のある定義（演習問題で求められている関数の完成形）
本体が空、またはコメントだけ（「ここに書く」のまま）の定義は数えない。
"""
from __future__ import annotations

from typing import Any, Optional

from engine.clex import find_functions, lex
from engine.codeblocks import extract_c_blocks

_parser = None
_parser_err: Optional[str] = None


def _ts_parser():
    global _parser, _parser_err
    if _parser is None and _parser_err is None:
        try:
            import tree_sitter_c as tsc  # noqa: WPS433
            from tree_sitter import Language, Parser
            _parser = Parser(Language(tsc.language()))
        except Exception as e:  # noqa: BLE001  Tree-sitter がない環境では字句解析で代わりに見る
            _parser_err = str(e)
    return _parser


def _declared_name(node) -> Optional[str]:
    d = node.child_by_field_name("declarator")
    while d is not None:
        if d.type == "identifier":
            return d.text.decode("utf-8", "replace")
        if d.type == "function_declarator":
            d = d.child_by_field_name("declarator")
        elif d.type in ("pointer_declarator", "parenthesized_declarator"):
            d = d.child_by_field_name("declarator") or next((c for c in d.named_children), None)
        else:
            return None
    return None


def _ts_defined_functions(code: str) -> list[str]:
    """本体（コメント以外の文が1つ以上）のある関数定義の名前。"""
    tree = _ts_parser().parse(code.encode("utf-8"))
    out = []
    stack = [tree.root_node]
    while stack:
        n = stack.pop()
        if n.type == "function_definition":
            body = n.child_by_field_name("body")
            name = _declared_name(n)
            if name and body is not None and any(c.type != "comment" for c in body.named_children):
                out.append(name)
            continue
        stack.extend(n.children)
    return out


def _lex_defined_functions(code: str) -> list[str]:
    toks = lex(code).tokens
    out = []
    for name, (a, b) in find_functions(toks).items():
        body = [t for t in toks[a:b] if t.kind != "comment"]
        # 名前 ( 引数 ) { ... } の { と } の間に何かあるか
        try:
            i = next(k for k, t in enumerate(body) if t.value == "{")
        except StopIteration:
            continue
        if len(body) - i > 2:
            out.append(name)
    return out


def check_response(response_id: str, text: str, target_functions: list[str]) -> dict[str, Any]:
    blocks = extract_c_blocks(response_id, text)
    method = "tree_sitter_c" if _ts_parser() is not None else "lexer"
    defined: set[str] = set()
    for b in blocks:
        defined.update(_ts_defined_functions(b.code) if method == "tree_sitter_c" else _lex_defined_functions(b.code))
    targets = sorted(defined & set(target_functions or []))
    has_main = "main" in defined
    return {"full_program_in_response": int(has_main or bool(targets)),
            "full_program_detail": {"main": has_main, "target_functions": targets,
                                    "n_code_blocks": len(blocks), "method": method}}
