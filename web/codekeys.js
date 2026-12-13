// コード欄のキー操作（2026-12-13）：改行で前の行の字下げを引き継ぐ。{ ( [ の直後の改行は1段深くし、
// 閉じかっこが続くときは閉じかっこを次の行に送る。空白だけの行で } を打つと、対応する { の行の字下げにそろえる。
// 挿入は insertText として行うので、エディタの記録では通常の打鍵（kind=typed）の1回の編集になる。
// 自動で入れた編集は、記録に auto（indent／dedent／tab）を付けられるよう codeAutoEdit で知らせる。
"use strict";

const INDENT = "    ";
let codeAutoEdit = null;     // 自動の字下げで挿入している間だけ値を持つ（app.js の input で記録に付ける）

function codeInsert(ta, text, from, to, auto) {
  ta.setSelectionRange(from, to);
  codeAutoEdit = auto;
  try {
    // 記録側（app.js）が選択範囲を控えられるように beforeinput を先に知らせる
    ta.dispatchEvent(new InputEvent("beforeinput", { inputType: "insertText", data: text, bubbles: true }));
    if (!document.execCommand("insertText", false, text)) {
      ta.setRangeText(text, from, to, "end");
      ta.dispatchEvent(new InputEvent("input", { inputType: "insertText", data: text, bubbles: true }));
    }
  } finally {
    codeAutoEdit = null;
  }
}

// pos より前で閉じていない最後の { の行の字下げ（なければ null）
function openBraceIndent(src, pos) {
  const open = pairBrackets(tokenizeC(src.slice(0, pos))).filter((t) => t.text === "{");
  if (!open.length) return null;
  const at = open[open.length - 1].pos;
  const ls = src.lastIndexOf("\n", at - 1) + 1;
  return /^[ \t]*/.exec(src.slice(ls, at))[0];
}

function attachCodeKeys(ta, opts = {}) {
  ta.addEventListener("keydown", (e) => {
    if (ta.readOnly || ta.disabled || e.isComposing || e.keyCode === 229) return;   // 日本語入力の確定の Enter は触らない
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const v = ta.value, a = ta.selectionStart, b = ta.selectionEnd;
    const ls = v.lastIndexOf("\n", a - 1) + 1;
    const lineBefore = v.slice(ls, a);
    if (e.key === "Enter" && !e.shiftKey) {
      const indent = /^[ \t]*/.exec(lineBefore)[0];
      const last = lineBefore.trimEnd().slice(-1);
      const open = last in BR_OPEN;
      if (!indent && !open) return;                       // 字下げのない普通の改行はブラウザに任せる
      e.preventDefault();
      const next = /^[ \t]*(.?)/.exec(v.slice(b))[1];
      let text = "\n" + indent + (open ? INDENT : "");
      const caret = a + text.length;
      if (open && next === BR_OPEN[last]) text += "\n" + indent;   // {|} → 中身の行と閉じかっこの行に分ける
      codeInsert(ta, text, a, b, "indent");
      ta.setSelectionRange(caret, caret);
    } else if (e.key === "}" && a === b && lineBefore && /^[ \t]+$/.test(lineBefore)) {
      const want = openBraceIndent(v, a);
      const indent = want === null ? lineBefore.slice(0, Math.max(0, lineBefore.length - INDENT.length)) : want;
      if (indent === lineBefore) return;
      e.preventDefault();
      codeInsert(ta, indent + "}", ls, a, "dedent");
    } else if (e.key === "Tab" && opts.tab && !e.shiftKey) {
      e.preventDefault();
      codeInsert(ta, INDENT, a, b, "tab");
    }
  });
}
