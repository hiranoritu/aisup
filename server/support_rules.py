"""支援問題をルールで組み立てる（sp-2、2026-12-15）。LLM で問題を作らない。

  - 誤解の変換規則（Tree-sitter）：プログラムを、ある誤解のとおりに考えたときの形に書き換える。
    書き換えたプログラムを実行した出力を、動作予測の誤りの選択肢にする。
  - 自己説明で説明させる行の選び方（Tree-sitter）。
  - 関数だけのコードを、課題の枠のプログラム（predict_harness）に組み込む。

Tree-sitter がない環境では変換も行の選択もできない（None を返し、呼び出し側が予備問題に回す）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterator, Optional

from .support_bank import HARNESS_PLACEHOLDER

_parser = None
_parser_err: Optional[str] = None

# 標準ライブラリの関数（ユーザ定義の関数の呼び出しと区別する）
LIB_FUNCS = {"printf", "scanf", "puts", "putchar", "getchar", "fgets", "fprintf", "sprintf", "snprintf", "sscanf",
             "malloc", "calloc", "free", "realloc", "strlen", "strcpy", "strcmp", "memcpy", "memset", "abs", "exit"}
IO_FUNCS = {"printf", "scanf", "puts", "putchar", "fprintf"}


def ts_parser():
    global _parser, _parser_err
    if _parser is None and _parser_err is None:
        try:
            import tree_sitter_c as tsc  # noqa: WPS433
            from tree_sitter import Language, Parser
            _parser = Parser(Language(tsc.language()))
        except Exception as e:  # noqa: BLE001
            _parser_err = str(e)
    return _parser


def _walk(n) -> Iterator[Any]:
    stack = [n]
    while stack:
        x = stack.pop()
        yield x
        stack.extend(reversed(x.children))


def _txt(n) -> str:
    return n.text.decode("utf-8", "replace")


def _parse(src: str):
    p = ts_parser()
    if p is None:
        return None
    tree = p.parse(src.encode("utf-8"))
    return tree.root_node


def _replace(src: str, edits: list[tuple[int, int, str]]) -> str:
    """バイト位置の置き換え（後ろから適用）。"""
    b = src.encode("utf-8")
    for s, e, t in sorted(edits, key=lambda x: -x[0]):
        b = b[:s] + t.encode("utf-8") + b[e:]
    return b.decode("utf-8")


def _callee(call) -> Optional[str]:
    f = call.child_by_field_name("function")
    return _txt(f) if f is not None and f.type == "identifier" else None


def _defined_functions(root) -> dict[str, Any]:
    out = {}
    for n in _walk(root):
        if n.type == "function_definition":
            d = n.child_by_field_name("declarator")
            while d is not None and d.type != "function_declarator":
                d = d.child_by_field_name("declarator")
            if d is not None:
                name = d.child_by_field_name("declarator")
                if name is not None and name.type == "identifier":
                    out[_txt(name)] = n
    return out


def _enclosing_function(n):
    while n is not None and n.type != "function_definition":
        n = n.parent
    return n


def _declared_kinds(fn) -> dict[str, str]:
    """関数の中（引数を含む）で宣言された名前 → "array" / "pointer" / "value"。"""
    out: dict[str, str] = {}
    for n in _walk(fn):
        if n.type in ("declaration", "parameter_declaration"):
            for d in n.named_children:
                if d.type == "init_declarator":
                    d = d.child_by_field_name("declarator")
                kind = "value"
                while d is not None and d.type in ("pointer_declarator", "array_declarator"):
                    kind = "pointer" if d.type == "pointer_declarator" else "array"
                    d = d.child_by_field_name("declarator")
                if d is not None and d.type == "identifier":
                    out[_txt(d)] = kind
    return out


# ---------------------------------------------------------------------- 誤解の変換規則
def _written_before(fn, pos: int, name: str, array: bool) -> bool:
    """関数の中で pos より前に、name（配列なら要素）に値を入れているか（初期化していない変数の値を出さないため）。"""
    for n in _walk(fn):
        if n.end_byte > pos:
            continue
        if n.type == "init_declarator":
            d = n.child_by_field_name("declarator")
            while d is not None and d.type in ("pointer_declarator", "array_declarator"):
                d = d.child_by_field_name("declarator")
            if d is not None and _txt(d) == name and n.child_by_field_name("value") is not None:
                return True
        if n.type == "assignment_expression":
            left = n.child_by_field_name("left")
            if left is not None:
                if not array and left.type == "identifier" and _txt(left) == name:
                    return True
                if array and left.type == "subscript_expression":
                    a = left.child_by_field_name("argument")
                    if a is not None and _txt(a) == name:
                        return True
        if n.type == "call_expression" and _callee(n) in ("scanf", "sscanf"):
            for a in n.child_by_field_name("arguments").named_children:
                if a.type == "pointer_expression":
                    arg = a.child_by_field_name("argument")
                    if arg is None:
                        continue
                    if not array and arg.type == "identifier" and _txt(arg) == name:
                        return True
                    if array and arg.type == "subscript_expression":
                        b = arg.child_by_field_name("argument")
                        if b is not None and _txt(b) == name:
                            return True
    return False


def _writes_through_params(fn) -> bool:
    """関数の中で、*p = … や a[i] = … のように、ポインタ・配列を通して値を書き込んでいるか
    （書き込まない関数の呼び出し、例：配列を表示するだけの関数は取り除かない）。"""
    for n in _walk(fn):
        if n.type == "assignment_expression":
            left = n.child_by_field_name("left")
            if left is not None and left.type in ("pointer_expression", "subscript_expression"):
                return True
        if n.type == "update_expression":
            arg = n.child_by_field_name("argument")
            if arg is not None and arg.type in ("pointer_expression", "subscript_expression"):
                return True
    return False


def _call_statements(root, kind: str) -> list[Any]:
    """引数に & を付けた変数（kind="pointer"）または配列（kind="array"）を渡す、ユーザ定義の関数の呼び出し文。
    渡す変数に呼び出しの前で値が入っていないものは除く。"""
    funcs = _defined_functions(root)
    out = []
    for n in _walk(root):
        if n.type != "expression_statement" or not n.named_children or n.named_children[0].type != "call_expression":
            continue
        call = n.named_children[0]
        name = _callee(call)
        if name is None or name not in funcs or name == "main" or not _writes_through_params(funcs[name]):
            continue
        fn = _enclosing_function(n)
        if fn is None:
            continue
        decl = _declared_kinds(fn)
        args = call.child_by_field_name("arguments").named_children
        amp = [a.child_by_field_name("argument") for a in args
               if a.type == "pointer_expression" and _txt(a).lstrip().startswith("&")]
        arrs = [a for a in args if a.type == "identifier" and decl.get(_txt(a)) == "array"]
        if kind == "pointer" and amp:
            if all(x is not None and x.type == "identifier" and _written_before(fn, n.start_byte, _txt(x), False)
                   for x in amp) and all(_written_before(fn, n.start_byte, _txt(a), True) for a in arrs):
                out.append(n)
        elif kind == "array" and arrs and not amp:
            if all(_written_before(fn, n.start_byte, _txt(a), True) for a in arrs):
                out.append(n)
    return out


def _remove_statements(src: str, stmts: list[Any]) -> Optional[str]:
    if not stmts:
        return None
    return _replace(src, [(s.start_byte, s.end_byte, ";") for s in stmts])


def _norm(s: str) -> str:
    return "".join(s.split())


def _swap_without_temp(src: str, root, target_functions: list[str]) -> Optional[str]:
    """一時変数を使った交換（t = X; X = Y; Y = t;）を、一時変数なしの上書き（X = Y; Y = X;）にする。
    課題の関数（main 以外）がプログラムにあれば、その中だけを書き換える。"""
    edits = []
    funcs = _defined_functions(root)
    scopes = [funcs[f] for f in target_functions if f != "main" and f in funcs] or [root]
    for blk in (b for sc in scopes for b in _walk(sc)):
        if blk.type != "compound_statement":
            continue
        st = blk.named_children
        for i in range(len(st) - 2):
            a, b, c = st[i], st[i + 1], st[i + 2]
            tmp = val = None
            if a.type == "declaration":
                ds = [d for d in a.named_children if d.type == "init_declarator"]
                if len(ds) == 1 and ds[0].child_by_field_name("declarator").type == "identifier":
                    tmp, val = _txt(ds[0].child_by_field_name("declarator")), ds[0].child_by_field_name("value")
            elif a.type == "expression_statement" and a.named_children and \
                    a.named_children[0].type == "assignment_expression":
                e = a.named_children[0]
                if _txt(e.child_by_field_name("operator") or e.children[1]) == "=" and \
                        e.child_by_field_name("left").type == "identifier":
                    tmp, val = _txt(e.child_by_field_name("left")), e.child_by_field_name("right")
            if tmp is None or val is None:
                continue

            def assign(s):
                if s.type != "expression_statement" or not s.named_children:
                    return None
                e = s.named_children[0]
                if e.type != "assignment_expression" or _txt(e.children[1]) != "=":
                    return None
                return e.child_by_field_name("left"), e.child_by_field_name("right")
            ab, ac = assign(b), assign(c)
            if not ab or not ac:
                continue
            x = _txt(val)
            if _norm(_txt(ab[0])) == _norm(x) and _norm(_txt(ac[1])) == tmp and \
                    _norm(_txt(ac[0])) == _norm(_txt(ab[1])):
                y = _txt(ab[1])
                indent = src.encode("utf-8")[:a.start_byte].decode("utf-8").rsplit("\n", 1)[-1]
                indent = indent if not indent.strip() else ""
                edits.append((a.start_byte, c.end_byte, f"{x} = {y};\n{indent}{y} = {x};"))
    return _replace(src, edits) if edits else None


def _loops(root, target_functions: list[str]) -> list[Any]:
    """変換の対象にする for 文：scanf を含まないもの。課題の関数（main 以外）の中にあればそれだけ。"""
    funcs = _defined_functions(root)
    targets = [funcs[f] for f in target_functions if f != "main" and f in funcs]
    scopes = targets or [root]
    out = []
    for sc in scopes:
        for n in _walk(sc):
            if n.type == "for_statement" and not any(
                    x.type == "call_expression" and _callee(x) in ("scanf", "sscanf") for x in _walk(n)):
                out.append(n)
    return out


def _loop_var_cond(f) -> tuple[Optional[str], Any]:
    cond = f.child_by_field_name("condition")
    if cond is None or cond.type != "binary_expression":
        return None, None
    op = _txt(cond.child_by_field_name("operator"))
    left = cond.child_by_field_name("left")
    if op not in ("<", "<=") or left is None or left.type != "identifier":
        return None, None
    return _txt(left), cond


def _loop_skip_first(src: str, root, target_functions: list[str]) -> Optional[str]:
    """for (i = c; …) の c を c + 1 にする（最初の要素を飛ばす）。"""
    edits = []
    for f in _loops(root, target_functions):
        var, _ = _loop_var_cond(f)
        init = f.child_by_field_name("initializer")
        if var is None or init is None:
            continue
        num = None
        if init.type == "declaration":
            for d in init.named_children:
                if d.type == "init_declarator" and _txt(d.child_by_field_name("declarator")) == var:
                    num = d.child_by_field_name("value")
        elif init.type == "assignment_expression" and _txt(init.child_by_field_name("left")) == var:
            num = init.child_by_field_name("right")
        if num is not None and num.type == "number_literal" and _txt(num).isdigit():
            edits.append((num.start_byte, num.end_byte, str(int(_txt(num)) + 1)))
    return _replace(src, edits) if edits else None


def _loop_skip_last(src: str, root, target_functions: list[str]) -> Optional[str]:
    """for (…; i < E; …) を i < (E) - 1 にする（最後の要素を飛ばす）。"""
    edits = []
    for f in _loops(root, target_functions):
        var, cond = _loop_var_cond(f)
        if var is None:
            continue
        right = cond.child_by_field_name("right")
        edits.append((right.start_byte, right.end_byte, f"({_txt(right)}) - 1"))
    return _replace(src, edits) if edits else None


def apply_transform(name: str, src: str, target_functions: list[str]) -> Optional[str]:
    """変換規則を当てはめたプログラム。当てはまらない・変わらないときは None。"""
    root = _parse(src)
    if root is None or root.has_error:
        return None
    if name == "remove_pointer_calls":
        out = _remove_statements(src, _call_statements(root, "pointer"))
    elif name == "remove_array_calls":
        out = _remove_statements(src, _call_statements(root, "array"))
    elif name == "swap_without_temp":
        out = _swap_without_temp(src, root, target_functions)
    elif name == "loop_skip_first":
        out = _loop_skip_first(src, root, target_functions)
    elif name == "loop_skip_last":
        out = _loop_skip_last(src, root, target_functions)
    else:
        raise ValueError(name)
    return out if out is not None and out != src else None


# ---------------------------------------------------------------------- 枠のプログラム
def has_main(src: str) -> Optional[bool]:
    root = _parse(src)
    if root is None:
        return None
    return "main" in _defined_functions(root)


def functions_only(src: str) -> bool:
    """関数の定義だけ（とプリプロセッサ指令・宣言・コメント）からなるコードか。"""
    root = _parse(src)
    if root is None or root.has_error:
        return False
    kids = root.named_children
    defs = [k for k in kids if k.type == "function_definition"]
    others = [k for k in kids if k.type not in ("function_definition", "comment", "preproc_include", "declaration",
                                                "preproc_def")]
    return bool(defs) and not others and "main" not in _defined_functions(root)


def embed_in_harness(harness: str, code: str) -> str:
    body = "\n".join(line for line in code.splitlines() if not line.lstrip().startswith("#include"))
    return harness.replace(HARNESS_PLACEHOLDER, body.strip("\n"))


# ---------------------------------------------------------------------- 自己説明の行の選び方
CATEGORY_ORDER = ("deref_assign", "ptr_param_def", "ptr_call", "loop_index")


@dataclass
class LinePick:
    category: str
    lines: list[int]          # 1 始まり


def _line_of(n) -> int:
    return n.start_point[0] + 1


def classify_lines(src: str, target_functions: list[str]) -> Optional[dict[int, str]]:
    """行番号 → 最も優先度の高い種類（どれにも当たらない行は含めない）。Tree-sitter がなければ None。"""
    root = _parse(src)
    if root is None:
        return None
    funcs = set(_defined_functions(root)) | set(target_functions)
    funcs.discard("main")
    cats: dict[int, set[str]] = {}

    def add(line: int, c: str) -> None:
        cats.setdefault(line, set()).add(c)
    for n in _walk(root):
        # 1. 参照外し・アドレス演算子を含む代入（初期化つきの宣言を含む）
        if n.type in ("assignment_expression", "init_declarator"):
            part = n.child_by_field_name("right") if n.type == "assignment_expression" else n.child_by_field_name("value")
            left = n.child_by_field_name("left") if n.type == "assignment_expression" else None
            nodes = [x for x in (left, part) if x is not None]
            if any(y.type == "pointer_expression" for x in nodes for y in _walk(x)):
                add(_line_of(n), "deref_assign")
        # 2. ポインタや配列を引数に取る関数の定義の行
        if n.type == "function_definition":
            d = n.child_by_field_name("declarator")
            while d is not None and d.type != "function_declarator":
                d = d.child_by_field_name("declarator")
            if d is not None:
                params = d.child_by_field_name("parameters")
                if params is not None and any(y.type in ("pointer_declarator", "array_declarator")
                                              for y in _walk(params)):
                    add(_line_of(d), "ptr_param_def")
        # 3. ポインタや配列を渡す関数の呼び出し（ユーザ定義・課題の関数）
        if n.type == "call_expression" and _callee(n) in funcs:
            fn = _enclosing_function(n)
            decl = _declared_kinds(fn) if fn is not None else {}
            args = n.child_by_field_name("arguments").named_children
            if any((a.type == "pointer_expression" and _txt(a).lstrip().startswith("&"))
                   or (a.type == "identifier" and decl.get(_txt(a)) in ("array", "pointer")) for a in args):
                add(_line_of(n), "ptr_call")
        # 4. ループの中での配列の添字の操作（入出力だけの文は除く）
        if n.type == "subscript_expression":
            p, in_loop, io_only = n.parent, False, False
            while p is not None and p.type != "function_definition":
                if p.type == "expression_statement" and p.named_children and \
                        p.named_children[0].type == "call_expression" and _callee(p.named_children[0]) in IO_FUNCS:
                    io_only = True
                if p.type in ("for_statement", "while_statement", "do_statement"):
                    in_loop = True
                    break
                p = p.parent
            if in_loop and not io_only:
                add(_line_of(n), "loop_index")
    return {ln: min(cs, key=CATEGORY_ORDER.index) for ln, cs in cats.items()}


def pick_lines(src: str, target_functions: list[str], max_lines: int,
               allowed: Optional[set[int]] = None) -> Optional[LinePick]:
    """優先順の最も高い種類の行を、上から max_lines 行まで。allowed があればその行だけから選ぶ。"""
    cls = classify_lines(src, target_functions)
    if not cls:
        return None
    if allowed is not None:
        cls = {k: v for k, v in cls.items() if k in allowed}
    for cat in CATEGORY_ORDER:
        lines = sorted(k for k, v in cls.items() if v == cat)
        if lines:
            return LinePick(cat, lines[:max_lines])
    return None
