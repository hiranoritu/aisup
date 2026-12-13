// C コードの色分け（表示専用）。エディタの入力・イベント記録には関与しない。
// textarea の文字を透明にし、同じ位置に色付きの <pre> を重ねる方式。
// 2026-12-13：かっこ ( ) [ ] { } を入れ子の深さで色分けし、エディタではカーソル位置のかっこと対になるかっこを強調する。
// 対のない閉じかっこには波線を付ける。
"use strict";

const C_KEYWORDS = new Set(("if else for while do switch case default return break continue goto sizeof " +
  "typedef struct union enum static extern const volatile register inline restrict").split(" "));
const C_TYPES = new Set(("int char float double void long short unsigned signed bool size_t FILE " +
  "int8_t int16_t int32_t int64_t uint8_t uint16_t uint32_t uint64_t").split(" "));

// 先頭から順に照合する（sticky）。どれにも当たらない文字は1文字ずつ素通し。
const C_RULES = [
  ["comment", /\/\*[\s\S]*?(?:\*\/|$)/y],
  ["comment", /\/\/[^\n]*/y],
  ["preproc", /#[ \t]*[a-zA-Z_]+/y],
  ["string", /"(?:\\[\s\S]|[^"\\\n])*"?/y],
  ["string", /'(?:\\[\s\S]|[^'\\\n])*'?/y],
  ["number", /(?:0[xX][0-9a-fA-F]+|\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+)[uUlLfF]*/y],
  ["ident", /[A-Za-z_]\w*/y],
  ["ptr", /->|&&|\*|&/y],   // && は論理演算なので ptr にしない（下で戻す）
  ["bracket", /[()[\]{}]/y],
  ["space", /\s+/y],
];

function lastSignificant(toks) {
  for (let k = toks.length - 1; k >= 0; k--) {
    if (toks[k].cls !== "comment" && toks[k].text.trim()) return toks[k];
  }
  return null;
}

function tokenizeC(src) {
  const out = [];
  let i = 0;
  let lineStart = true;    // 行頭（空白を除く）なら # は前処理指令
  while (i < src.length) {
    let hit = null;
    for (const [cls, re] of C_RULES) {
      if (cls === "preproc" && !lineStart) continue;
      re.lastIndex = i;
      const m = re.exec(src);
      if (m && m[0].length) { hit = [cls, m[0]]; break; }
    }
    if (!hit) hit = ["plain", src[i]];
    let [cls, text] = hit;
    if (cls === "ident") {
      if (C_KEYWORDS.has(text)) cls = "kw";
      else if (C_TYPES.has(text)) cls = "type";
      else {
        const rest = src.slice(i + text.length).match(/^\s*\(/);
        cls = rest ? "fn" : "plain";
      }
    } else if (cls === "ptr" && text !== "->") {
      // 直前が値（変数・数値・文字列・閉じ括弧）なら掛け算／ビット積なので色を付けない
      const prev = lastSignificant(out);
      const binary = prev && (prev.operand || prev.text === ")" || prev.text === "]");
      if (text === "&&" || binary) cls = "plain";
    } else if (cls === "space") cls = "plain";
    const operand = hit[0] === "number" || hit[0] === "string" || (hit[0] === "ident" && cls === "plain");
    out.push({ text, cls, operand, pos: i });
    i += text.length;
    if (text.includes("\n")) lineStart = /\n[ \t]*$/.test(text) || text.endsWith("\n");
    else if (cls !== "plain" || text.trim()) lineStart = false;
  }
  // #include の後ろの <stdio.h> を前処理指令の色に含める
  for (let k = 0; k < out.length; k++) {
    if (out[k].cls === "preproc") {
      let j = k + 1;
      while (j < out.length && !out[j].text.includes("\n")) { if (out[j].cls !== "comment") out[j].cls = "preproc"; j++; }
    }
  }
  pairBrackets(out);
  return out;
}

// かっこの対応を付ける（文字列・コメントの中は数えない）。t.depth（入れ子の深さ）、t.match（対の字句）、
// t.bad（対のない閉じかっこ）。戻り値は閉じていない開きかっこ（外側から順）。
const BR_OPEN = { "(": ")", "[": "]", "{": "}" };
function pairBrackets(toks) {
  const stack = [];
  for (const t of toks) {
    if (t.cls !== "bracket") continue;
    if (BR_OPEN[t.text]) { t.depth = stack.length; stack.push(t); continue; }
    const top = stack[stack.length - 1];
    if (top && BR_OPEN[top.text] === t.text) {
      stack.pop();
      t.depth = stack.length;
      t.match = top;
      top.match = t;
    } else t.bad = true;
  }
  return stack;
}

function tokenSpan(t) {
  if (t.cls === "plain") return document.createTextNode(t.text);
  const s = document.createElement("span");
  s.className = t.cls === "bracket" ? (t.bad ? "tk-br-bad" : "tk-br" + (t.depth % 3)) : "tk-" + t.cls;
  s.textContent = t.text;
  if (t.cls === "bracket") t.el = s;
  return s;
}

// コード全体を色付きの要素列にする。字句の列を返す（かっこは t.el に要素を持つ）
function highlightInto(el, src) {
  el.textContent = "";
  const toks = tokenizeC(src);
  for (const t of toks) el.append(tokenSpan(t));
  return toks;
}

// 行ごとに分けた要素列（行番号付き表示用）。複数行のコメントも正しく色付けする。
function highlightLines(src) {
  const lines = [[]];
  for (const t of tokenizeC(src)) {
    const parts = t.text.split("\n");
    parts.forEach((p, idx) => {
      if (idx > 0) lines.push([]);
      if (p) lines[lines.length - 1].push(tokenSpan({ ...t, text: p }));
    });
  }
  return lines;
}

// textarea に色付き表示を重ねる。戻り値の refresh() を値を書き換えたら呼ぶ。
function attachHighlight(ta) {
  const wrap = document.createElement("div");
  wrap.className = "hl-wrap";
  const pre = document.createElement("pre");
  pre.className = "hl-layer";
  pre.setAttribute("aria-hidden", "true");
  ta.parentNode.insertBefore(wrap, ta);
  wrap.append(pre, ta);
  ta.classList.add("hl-input");
  let pending = false;
  let brackets = new Map();     // 位置 → かっこの字句
  let marked = [];
  const sync = () => { pre.scrollTop = ta.scrollTop; pre.scrollLeft = ta.scrollLeft; };
  // カーソルの直前か直後のかっこと、その対を強調する
  const updateMatch = () => {
    marked.forEach((e) => e.classList.remove("tk-match"));
    marked = [];
    if (document.activeElement !== ta || ta.selectionStart !== ta.selectionEnd) return;
    const c = ta.selectionStart;
    const t = brackets.get(c - 1) || brackets.get(c);
    if (!t || !t.match) return;
    marked = [t.el, t.match.el];
    marked.forEach((e) => e.classList.add("tk-match"));
  };
  const refresh = () => {
    pending = false;
    const toks = highlightInto(pre, ta.value + "\n");   // 末尾の改行でも高さを合わせる
    brackets = new Map(toks.filter((t) => t.cls === "bracket").map((t) => [t.pos, t]));
    marked = [];
    updateMatch();
    sync();
  };
  const schedule = () => { if (!pending) { pending = true; requestAnimationFrame(refresh); } };
  ta.addEventListener("input", schedule);
  ta.addEventListener("scroll", sync);
  for (const ev of ["keyup", "mouseup", "focus", "blur", "select"]) ta.addEventListener(ev, updateMatch);
  document.addEventListener("selectionchange", () => { if (document.activeElement === ta || marked.length) updateMatch(); });
  refresh();
  return { refresh, wrap };
}
