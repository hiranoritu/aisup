// 学習者画面の本体（課題フェーズ：エディタ・AIチャット・実行・支援）。通信は net.js、他のフェーズは phases.js。
// 編集・コピー・貼り付けをイベントとして送る（仕様 §2）。由来はサーバが直前のコピーと照合して決める。
"use strict";

let S = null;               // サーバの状態
let version = -1;
let prevText = "";          // 直前に送った編集後のエディタ内容
let pendingSel = null;      // beforeinput 時点の選択範囲
let pendingPaste = null;    // paste イベントのクリップボード文字列
let timerHandle = null;
const drafts = {};          // 支援の記述式の書きかけ（スキップの理由の画面から戻ったときに消さない）
let pendingReview = null;   // スキップ・時間切れの後に見せる解説（2026-12-17）：{ sp, review }

// ------------------------------------------------------------------ 状態の反映
async function load() {
  if (pageBlocked) return;
  try {
    S = await api("/api/state");
  } catch (e) {
    if (e.status === 403) {
      if (!URL_TOKEN) { toLogin(); return; }
      $("end-msg").textContent = "URL が正しくありません。" + NO_TOKEN_MSG;
    }
    return;
  }
  render();
}

onServerVersion = (v, status) => { if (S && (v !== S.version || status !== S.status)) load(); };

function render() {
  if (pageBlocked || !S) return;
  renderHeader(S);
  const kind = S.status === "active" && S.phase ? S.phase.kind : null;
  if (typeof Materials !== "undefined") Materials.render(kind === "tasks" && S.task ? S.materials : []);
  if (kind === null) return renderEnd(S);
  if (kind === "consent") return renderConsent(S);
  if (kind === "envcheck") return renderEnvcheck(S);
  if (kind === "test" || kind === "questionnaire") return renderForm(S);
  renderTasks();
}

function renderTasks() {
  showView("workspace");
  if (!S.task) return;
  $("progress").textContent = `${S.phase.title}　課題 ${S.task_pos + 1} / ${S.task_count}`;
  if (S.version !== version) {
    // 課題が切り替わった（または初回）：エディタをサーバの内容に合わせる
    renderDescription(S.task.description);
    codeEl.value = S.code;
    prevText = S.code;
    $("output").textContent = "";
    $("stdin").value = "";                    // 課題が変わったら標準入力も空にする（2026-12-16）
    version = S.version;
    codeHL.refresh();
  } else if (codeEl.value !== S.code && !Q.items.length && !flushing && S.next_seq - 1 >= Q.seq) {
    // サーバが画面の記録をすべて適用した後の状態のときだけ合わせる（2026-12-14）。状態の取得中に打った文字が
    // 送られて確認済みになっていると、古い状態でエディタを巻き戻し、記録（prevText）とサーバの内容がずれていた
    codeEl.value = S.code;
    prevText = S.code;
    codeHL.refresh();
  }
  updateGutter();
  renderChat();
  renderSubmit();
  renderSupport();
  setBusy(S.busy, "AI が回答を作成しています…");
  $("ai-blocked").hidden = !S.ai_blocked;
  $("ai-blocked").textContent = S.ai_blocked_message || "";
  if (S.ai_blocked) { $("prompt").disabled = true; $("send").disabled = true; $("prompt").placeholder = "AI の利用上限に達しました"; }
}

function renderSubmit() {
  const r = S.last_submit;
  const box = $("submit-result");
  box.textContent = "";
  if (r) {
    if (r.passed) box.append(el("span", { class: "pass", text: "合格です。" }), "次の課題に進めます。");
    else if (r.compile && !r.compile.ok) box.append(el("span", { class: "fail", text: "コンパイルできませんでした。" }), "実行結果の欄を確認してください。");
    // 2026-12-22：出力は合っているが、課題が求める書き方（ポインタでたどる など）を使っていない
    else if (r.requirement && r.requirement.ok === false) box.append(el("span", { class: "fail", text: "まだ合格ではありません。" }), r.requirement.message || "課題の指示どおりの書き方で書いてください。");
    else {
      const ng = r.results.filter((x) => !x.pass).length;
      box.append(el("span", { class: "fail", text: `まだ合格ではありません（${r.results.length} 件中 ${ng} 件が不一致）。` }));
      const pub = r.results.find((x) => x.public && !x.pass);
      if (pub) box.append(` 入力例の結果が違います。`);
    }
  }
  const last = S.task_pos + 1 >= S.task_count;
  $("next-task").hidden = !S.task_passed;
  $("next-task").textContent = last ? "このフェーズを終えて次へ" : "次の課題へ";
}

function renderDescription(md) {
  const box = $("task-desc");
  box.textContent = "";
  const parts = md.split(/```[^\n]*\n([\s\S]*?)```/);
  parts.forEach((p, i) => {
    if (i % 2) { const pre = el("pre", { class: "src" }); highlightInto(pre, p); box.append(pre); }
    else box.append(inlineText(p));
  });
}

function inlineText(s) {
  const frag = document.createDocumentFragment();
  s.split(/(`[^`\n]+`)/).forEach((p) => {
    if (p.startsWith("`") && p.endsWith("`") && p.length > 2) frag.append(el("code", { text: p.slice(1, -1) }));
    else frag.append(p);
  });
  return frag;
}

function locked() { return !!(S && (S.support || S.busy)); }

function setBusy(on, msg) {
  $("busy").hidden = !on;
  if (msg) $("busy-msg").textContent = msg;
  const lock = locked() || on;
  $("send").disabled = lock;
  $("prompt").disabled = lock;
  $("run").disabled = lock;
  $("code").readOnly = lock;
  codeHL.wrap.classList.toggle("locked", lock);
  $("editor-lock").hidden = !(S && S.support);
  $("chat").classList.toggle("readonly", !!(S && S.support && S.settings.block_copy_during_support));
}

// ------------------------------------------------------------------ エディタ
// エディタ・AI 回答に結びつく記録には、表示している課題の ID を付ける。課題が切り替わった直後に前の課題の
// 記録が届いても、サーバは新しい課題のエディタに反映しない（2026-12-13）
function enqueueTask(type, payload) {
  enqueue(type, S && S.task ? { ...payload, task_id: S.task.task_id } : payload);
}
const KIND = (t) => {
  if (!t) return "other";
  if (t === "insertFromPaste" || t === "insertFromPasteAsQuotation") return "paste";
  if (t === "historyUndo") return "undo";
  if (t === "historyRedo") return "redo";
  if (t.startsWith("insert") && t !== "insertFromDrop") return "typed";
  if (t.startsWith("delete") && t !== "deleteByCut" && t !== "deleteByDrag") return "typed";
  return "other";
};

function diffEdit(a, b) {
  let p = 0;
  const n = Math.min(a.length, b.length);
  while (p < n && a[p] === b[p]) p++;
  let s = 0;
  while (s < n - p && a[a.length - 1 - s] === b[b.length - 1 - s]) s++;
  return { offset: p, delete_len: a.length - p - s, insert_text: b.slice(p, b.length - s) };
}

function applyEdit(text, e) {
  return text.slice(0, e.offset) + e.insert_text + text.slice(e.offset + e.delete_len);
}

const codeEl = $("code");
guardPaste(codeEl, "editor");            // 外部からの貼り付けを遮断（§15.2）。paste の他のリスナより先に動く
guardPaste($("prompt"), "chat");         // チャット欄も同じ（2026-11-24 決定）。このページ内でコピーした文字列は貼れる
const codeHL = attachHighlight(codeEl);
function editorCopy(cut) {
  const a = codeEl.selectionStart, b = codeEl.selectionEnd;
  if (b > a) enqueueTask("COPY_IN_EDITOR", { offset: a, length: b - a, cut });
}
codeEl.addEventListener("copy", () => editorCopy(false));
codeEl.addEventListener("cut", () => editorCopy(true));
codeEl.addEventListener("beforeinput", () => {
  pendingSel = { start: codeEl.selectionStart, end: codeEl.selectionEnd };
});
codeEl.addEventListener("paste", (e) => {
  const t = (e.clipboardData && e.clipboardData.getData("text/plain")) || "";
  pendingPaste = { text: t.replace(/\r\n?/g, "\n"), start: codeEl.selectionStart, end: codeEl.selectionEnd };
});
codeEl.addEventListener("input", (e) => {
  const cur = codeEl.value;
  let kind = KIND(e.inputType);
  // 2026-12-24（記録の版 rec-2）：1 回の insertText で空白を除いて 20 文字以上入ったら「まとめた入力」（bulk）。
  // 日本語入力の変換中・確定（insertCompositionText など）、自動の字下げ、取り消し・やり直しは除く。遮断はしない
  const bulkMin = (S && S.settings && S.settings.bulk_min_chars) || 20;
  const bulkLen = e.inputType === "insertText" && !e.isComposing && !codeAutoEdit && typeof e.data === "string"
    && e.data.replace(/\s/g, "").length >= bulkMin ? e.data.length : 0;
  if (bulkLen) kind = "bulk";
  let edit = null;
  // 選択範囲とデータから正確な編集を作り、内容が一致しなければ差分で代用する
  if (kind === "paste" && pendingPaste) {
    const c = { offset: pendingPaste.start, delete_len: pendingPaste.end - pendingPaste.start, insert_text: pendingPaste.text };
    if (applyEdit(prevText, c) === cur) edit = c;
  } else if (pendingSel && e.inputType === "insertText" && e.data != null) {
    const c = { offset: pendingSel.start, delete_len: pendingSel.end - pendingSel.start, insert_text: e.data };
    if (applyEdit(prevText, c) === cur) edit = c;
  } else if (pendingSel && e.inputType === "insertLineBreak") {
    const c = { offset: pendingSel.start, delete_len: pendingSel.end - pendingSel.start, insert_text: "\n" };
    if (applyEdit(prevText, c) === cur) edit = c;
  }
  if (!edit) edit = diffEdit(prevText, cur);
  pendingSel = null;
  pendingPaste = null;
  if (edit.delete_len === 0 && edit.insert_text === "") return;
  const auto = codeAutoEdit ? { auto: codeAutoEdit } : {};     // 自動の字下げ（codekeys.js）
  enqueueTask("CODE_EDIT", { ...edit, kind, input_type: e.inputType || "", ...auto, ...(bulkLen ? { bulk_len: bulkLen } : {}) });
  prevText = cur;
  updateGutter();
});
attachCodeKeys(codeEl, { tab: true });   // 改行の字下げ・} の字下げ・Tab（input イベント insertText として記録される）
codeEl.addEventListener("scroll", () => { $("gutter").scrollTop = codeEl.scrollTop; });

function updateGutter() {
  const n = codeEl.value.split("\n").length;
  const g = $("gutter");
  if (g.childElementCount !== n || g.textContent === "") {
    g.textContent = Array.from({ length: n }, (_, i) => i + 1).join("\n");
  }
  g.scrollTop = codeEl.scrollTop;
}

// 定期スナップショット（CODE_EDIT 欠損に備えた冗長記録）
setInterval(() => {
  if (S && S.task && S.phase && S.phase.kind === "tasks" && !locked()) enqueueTask("CODE_SNAPSHOT", { text: codeEl.value, reason: "interval" });
}, 10000);
window.addEventListener("pagehide", () => {
  // 未送信のイベントは端末に保存済み（次に開いたとき送る）。ここでは届けば早く届くように送るだけ
  if (Q.items.length && !pageBlocked) {
    fetch("/api/events", { method: "POST", keepalive: true, headers: { "X-Token": TOKEN, "Content-Type": "application/json" },
      body: JSON.stringify({ page_id: PAGE_ID, events: Q.items.slice(0, 100) }) }).catch(() => {});
  }
});

// ------------------------------------------------------------------ 実行
$("run").addEventListener("click", async () => {
  if (locked()) return;
  $("run").disabled = true;
  const out = $("output");
  out.textContent = "";
  out.append(el("span", { class: "meta", text: "コンパイル・実行中…\n" }));
  try {
    const r = await action("/api/run", { code: codeEl.value, stdin: $("stdin").value });
    showRun(out, r);
  } catch (e) {
    out.textContent = "実行できませんでした: " + e.message;
  } finally {
    $("run").disabled = locked();
  }
});

function showRun(out, r) {
  out.textContent = "";
  if (!r.ok) { out.append(el("span", { class: "err", text: r.error })); return; }
  const diag = (r.compile.diagnostics || "").trim();
  if (!r.compile.ok) {
    out.append(el("span", { class: "meta", text: "コンパイルエラー\n" }), el("span", { class: "err", text: diag }));
    return;
  }
  if (diag) out.append(el("span", { class: "warn", text: diag + "\n" }), el("span", { class: "meta", text: "――――\n" }));
  const run = r.run;
  out.append(run.stdout || "");
  if (run.stderr) out.append(el("span", { class: "err", text: run.stderr }));
  const notes = [];
  if (run.limit === "cpu" || run.limit === "wall") notes.push("時間制限を超えたため停止しました");
  else if (run.limit === "killed") notes.push("時間またはメモリの制限を超えたため停止しました");
  else if (run.limit === "output") notes.push("出力が多すぎるため停止しました");
  if (run.sanitizer) notes.push("実行時エラー（メモリやポインタの誤り）が検出されました");
  if (run.truncated && run.limit !== "output") notes.push("出力の一部を省略しました");
  out.append(el("span", { class: "meta", text: `\n[終了コード ${run.exit_code ?? "-"}]` + (notes.length ? " " + notes.join("／") : "") }));
}

// ------------------------------------------------------------------ チャット
function renderChat() {
  const box = $("chat");
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  box.textContent = "";
  if (!S.chat.length) box.append(el("div", { class: "empty", text: "AI に質問できます。回答のコードは「コピー」ボタンや選択してコピーできます。" }));
  for (const m of S.chat) {
    const who = m.role === "user" ? "あなた" : m.role === "assistant" ? "AI" : "エラー";
    const bubble = el("div", { class: "bubble" });
    if (m.role === "assistant") {
      for (const seg of m.segments) {
        if (seg.type === "text") bubble.append(inlineText(seg.text));
        else bubble.append(codeBlock(m.response_id, seg));
      }
    } else bubble.textContent = m.content;
    box.append(el("div", { class: "msg " + m.role, "data-response-id": m.response_id || null },
      el("div", { class: "who", text: who }), bubble));
  }
  if (atBottom || box.dataset.n !== String(S.chat.length)) box.scrollTop = box.scrollHeight;
  box.dataset.n = String(S.chat.length);
}

function codeBlock(responseId, seg) {
  const pre = el("pre", { "data-block-id": seg.block_id, "data-response-id": responseId });
  if (["c", "h", ""].includes(seg.lang)) highlightInto(pre, seg.code); else pre.textContent = seg.code;
  const btn = el("button", { class: "copy", type: "button", text: "コピー", onclick: () => copyBlock(responseId, seg) });
  return el("div", { class: "codeblock" }, pre, btn);
}

function copyBlocked() { return !!(S && S.support && S.settings.block_copy_during_support); }

async function copyBlock(responseId, seg) {
  if (copyBlocked()) {
    enqueueTask("COPY_FROM_AI", { response_id: responseId, block_id: seg.block_id, text: seg.code, method: "button" });
    toast("支援が終わるまでコピーできません");
    return;
  }
  const ok = await writeClipboard(seg.code);
  if (!ok) { toast("コピーできませんでした。コードを選択してコピーしてください。"); return; }
  // 2026-12-23：ボタンのコピーは copy イベントを通らないので、このページでコピーした文字列として覚える
  // （覚えないと、エディタに貼るときに外部からの貼り付けとして遮断されていた）
  rememberClip(seg.code);
  enqueueTask("COPY_FROM_AI", { response_id: responseId, block_id: seg.block_id, text: seg.code, method: "button" });
  toast("コピーしました");
}

async function writeClipboard(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); return true; }
  } catch (_) { /* 下の方法を試す */ }
  const ta = el("textarea", { style: "position:fixed;left:-9999px;top:0" });
  ta.value = text;
  document.body.append(ta);
  ta.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch (_) { ok = false; }
  ta.remove();
  return ok;
}

// 選択してのコピー（Ctrl+C / 右クリック）
$("chat").addEventListener("copy", (e) => {
  const sel = document.getSelection();
  const text = sel ? sel.toString() : "";
  if (!text) return;
  const node = (n) => (n && n.nodeType === 3 ? n.parentElement : n);
  const a = node(sel.anchorNode), f = node(sel.focusNode);
  const preA = a && a.closest("pre[data-block-id]"), preF = f && f.closest("pre[data-block-id]");
  const msg = a && a.closest("[data-response-id]");
  const payload = { response_id: msg ? msg.getAttribute("data-response-id") : null,
    block_id: preA && preA === preF ? preA.getAttribute("data-block-id") : null, text, method: "selection" };
  if (copyBlocked()) {
    e.preventDefault();
    enqueueTask("COPY_FROM_AI", payload);
    toast("支援が終わるまでコピーできません");
    return;
  }
  if (payload.response_id) enqueueTask("COPY_FROM_AI", payload);
});

$("ask").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = $("prompt").value.trim();
  if (!text || locked()) return;
  setBusy(true, "送信しています…");
  try {
    const r = await action("/api/prompt", { text });
    // 2026-12-24：前のやり取りの確認の問題を先に出したとき（held_for_support）は、書いた質問を入力欄に残す
    if (r.stage !== "held_for_support") $("prompt").value = "";
    S = r.state;
    render();
    if (r.stage === "ai_error") toast("AI の応答を取得できませんでした。もう一度送ってください。");
  } catch (err) {
    toast(err.status === 409 ? "前の質問を処理中です" : "送信できませんでした: " + err.message);
    await load();
  }
});
$("prompt").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); $("ask").requestSubmit(); }
});

// ------------------------------------------------------------------ 支援オーバーレイ
// 2026-12-24（v3-same-cycle）：サイクルが終わるときに出す確認の問題。きっかけごとの説明
const CYCLE_END_SUB = {
  submission: "採点の前に、いまのやり取りについての確認の問題が 1 問出ました。この問題も学習の一部です。"
    + "解き終えると課題の画面に戻ります。もう一度「提出して採点」を押すと採点します（コードを直さずにそのまま提出してもかまいません）。",
  new_question: "質問を送る前に、さっきのやり取りについての確認の問題が 1 問出ました。この問題も学習の一部です。"
    + "解き終えると課題の画面に戻ります。書いた質問は入力欄に残っているので、そのまま送れます。",
  task_end: "次の課題に進む前に、いまのやり取りについての確認の問題が 1 問出ました。この問題も学習の一部です。"
    + "解き終えたら、もう一度「次の課題へ」を押してください。",
};

const TITLES = {
  clarify_question: "送る前に：質問を具体的にしましょう",
  decompose: "考えてみよう：課題の手順",
  self_explain: "考えてみよう：コードの役割を説明する",
  predict_verify: "考えてみよう：実行結果を予測する",
  trace_predict: "考えてみよう：実行結果を予測する",
  apply_variation: "やってみよう：少し変えた問題",
};

function renderSupport() {
  const ov = $("overlay");
  const sp = S.support;
  clearInterval(timerHandle);
  if (!sp && pendingReview) return renderPendingReview();
  if (!sp) { ov.hidden = true; ov.dataset.key = ""; return; }
  pendingReview = null;
  ov.hidden = false;
  startTimer(sp);
  if (ov.dataset.key === "skip:" + sp.opportunity_id) return;   // スキップの理由を選んでいる途中
  // 同じ状態なら作り直さない（入力途中の文字を消さない）
  const key = `${sp.opportunity_id}:${sp.attempts}:${sp.hint_used}:${sp.done}`;
  if (ov.dataset.key === key) return;
  ov.dataset.key = key;
  $("ov-title").textContent = sp.public.kind === "reflect" ? "質問の具体化（振り返り）" : (TITLES[sp.support_type] || "考えてみよう");
  // 2026-12-15：何が起きたか分かるよう、課題とは別の確認の問題であることと、終わった後に戻る先を書く
  // 2026-12-16：支援の画面はコード欄と AI チャットを隠すので、解き終えたら課題に戻れることを書く
  $("ov-sub").textContent = sp.timing === "pre_send"
    ? "AI に質問を送る前に、質問の内容を確かめます。送ったあとは課題の画面に戻ります。"
    : sp.timing === "cycle_end" ? CYCLE_END_SUB[sp.trigger] || CYCLE_END_SUB.submission
    : "課題の途中で、確認の問題が 1 問出ました。この問題も学習の一部です。できるだけ取り組んでください。"
      + "解き終えると、課題の画面に戻れます（あなたのコードと AI の回答はそのまま残っています）。";
  // 2026-12-17：解いている間も教材を開けることを示し、ここから開けるようにする
  if (sp.timing !== "pre_send" && (S.materials || []).length) $("ov-sub").append(materialButtons());
  const body = $("ov-body"), act = $("ov-actions");
  body.textContent = "";
  act.textContent = "";
  const p = sp.public;
  if (p.kind === "clarify") return renderClarify(sp, body, act);
  body.append(el("div", { class: "q", text: p.question }));
  if (p.code) body.append(srcView(p.code, p.highlight_lines || []));
  // sp-3：支援の画面はコード欄を覆うので、自分の今のコードを見られるようにする。
  // 問題にコードがないとき（問題の分解）は開いた状態、あるときは閉じた状態で出す
  if (p.context_code) {
    const det = el("details", { class: "context-code" },
      el("summary", { text: "あなたの今のコード（エディタの内容）" }), srcView(p.context_code, []));
    det.open = !p.code && p.kind !== "code";
    body.append(det);
  }
  if (p.stdin) body.append(el("div", { class: "note", text: "標準入力:" }), el("pre", { class: "src", text: p.stdin }));
  const last = sp.results.length ? sp.results[sp.results.length - 1] : null;
  if (p.kind === "choice") renderChoice(sp, body, act, last);
  else if (p.kind === "text") renderText(sp, body, act, last);
  else if (p.kind === "code") renderCode(sp, body, act, last);
  else if (p.kind === "reflect") renderReflect(sp, body, act, last);
  if (sp.hint) body.append(el("div", { class: "hint", text: "ヒント: " + sp.hint }));
  if (!sp.done) {
    if (sp.attempts >= 1 && !sp.hint_used) act.prepend(el("button", { type: "button", text: "ヒントを見る", onclick: () => hint(sp) }));
    if (S.settings.allow_skip) {
      // 2026-12-15：スキップのボタンは、表示から skip_min_seconds たつまで出さない（残り秒数も出さない）
      const wait = sp.skip_after_t != null ? Math.ceil(sp.skip_after_t - sp.now_t) : 0;
      act.prepend(el("button", { id: "ov-skip", type: "button", hidden: wait > 0, text: "スキップ",
        onclick: () => renderSkipReasons(sp) }));
    }
  } else if (!(last && last.self_assess)) {
    const rating = S.settings.necessity_rating;
    if (rating) act.append(el("button", { class: "primary", type: "button", text: "次へ", onclick: () => renderRating(sp, rating) }));
    else act.append(el("button", { class: "primary", type: "button", text: "閉じてコードに戻る", onclick: () => endSupport(sp, "completed") }));
  }
}

// ------------------------------------------------------------------ 解説と教材（2026-12-17）
function materialButtons() {
  const ms = [...(S.materials || [])].sort((a, b) => Number(!!b.highlight) - Number(!!a.highlight));
  return el("div", { class: "ov-mat" }, el("span", { text: "わからないときは、解いている途中でも教材を開けます:" }),
    ...ms.map((m) => el("button", { type: "button", class: m.highlight ? "featured" : "", text: (m.highlight ? "📘 " : "") + m.title,
      onclick: () => Materials.open(m.id) })));
}

function matLinks(refs, label) {
  if (!refs || !refs.length) return null;
  return el("div", { class: "mat-links" }, el("span", { text: label }),
    ...refs.map((r) => el("button", { type: "button", text: `${r.title}「${r.section}」を開く`,
      onclick: () => Materials.openAt(r.id, r.section) })));
}

function reviewBox(rv, omit = []) {
  const box = el("div", { class: "review" }, el("h3", { text: "解説" }));
  const add = (label, node) => box.append(el("div", { class: "r-label", text: label }), node);
  if (rv.correct_choice != null) add("正しい答え", el("pre", { text: rv.correct_choice }));
  if (rv.actual_output != null) add("実際の実行結果", el("pre", { text: rv.actual_output }));
  if (rv.your_mistake) box.append(el("div", { class: "r-mistake", text: "あなたが選んだ答えについて：" + rv.your_mistake }));
  if (rv.explanation) add("考え方", el("div", { text: rv.explanation }));
  if (rv.reference_solution) add("解答例", srcView(rv.reference_solution, []));
  if (rv.rubric && rv.rubric.length && !omit.includes("rubric")) add("説明に含めたい点", el("ul", {}, ...rv.rubric.map((t) => el("li", { text: t }))));
  if (rv.model_answer && !omit.includes("model_answer")) add("解答例", el("div", { text: rv.model_answer }));
  const links = matLinks(rv.materials, "教材の対応する箇所:");
  if (links) box.append(links);
  return box;
}

// スキップ・時間切れの後の解説。読んだら「閉じてコードに戻る」（支援はもう終わっているので編集の記録には影響しない）
function renderPendingReview() {
  const ov = $("overlay");
  const { sp, review } = pendingReview;
  ov.hidden = false;
  const key = "review:" + sp.opportunity_id;
  if (ov.dataset.key === key) return;
  ov.dataset.key = key;
  $("ov-title").textContent = "解説：" + (TITLES[sp.support_type] || "確認の問題");
  $("ov-timer").textContent = "";
  $("ov-sub").textContent = (review.ended === "timeout" ? "時間切れになった問題の解説です。" : "スキップした問題の解説です。")
    + "読み終えたら「閉じてコードに戻る」を押してください。";
  const body = $("ov-body"), act = $("ov-actions");
  body.textContent = "";
  act.textContent = "";
  const p = sp.public;
  body.append(el("div", { class: "q", text: p.question }));
  if (p.code) body.append(srcView(p.code, p.highlight_lines || []));
  if (p.stdin) body.append(el("div", { class: "note", text: "標準入力:" }), el("pre", { class: "src", text: p.stdin }));
  if (p.kind === "choice") {
    const box = el("div", { class: "choices" });
    p.choices.forEach((c, i) => box.append(el("label", { class: "choice" + (i === review.correct_index ? " correct" : "") }, el("pre", { text: c }))));
    body.append(box);
  }
  body.append(reviewBox(review));
  act.append(el("button", { class: "primary", type: "button", text: "閉じてコードに戻る", onclick: () => {
    pendingReview = null;
    ov.dataset.key = "";
    render();
  } }));
}

// 支援ごとの必要性の評価（2026-12-01）：フィードバックの後に 1 問だけ・必須。回答にかかった時間を rating_ms で送る
// （支援の所要時間の集計から除くため）
function renderRating(sp, rating) {
  const shownT = performance.now();
  const body = $("ov-body"), act = $("ov-actions");
  body.textContent = "";
  act.textContent = "";
  body.append(el("div", { class: "q", text: rating.prompt }));
  const name = "nr-" + sp.opportunity_id;
  const box = el("div", { class: "choices", role: "radiogroup" });
  rating.choices.forEach((c, i) => {
    box.append(el("label", { class: "choice" }, el("input", { type: "radio", name, value: String(i) }), el("span", { text: c })));
  });
  body.append(box);
  act.append(el("button", { class: "primary", type: "button", text: "閉じてコードに戻る", onclick: () => {
    const v = box.querySelector("input:checked");
    if (!v) return toast("どれか 1 つを選んでください");
    endSupport(sp, "completed", { necessity: Number(v.value), rating_ms: Math.round(performance.now() - shownT) });
  } }));
}

// sp-2（2026-12-15）：スキップは理由を 1 つ選んでから。「戻る」で支援に戻れる（どちらの操作も記録する）
function renderSkipReasons(sp) {
  action("/api/support/skip_dialog", { opportunity_id: sp.opportunity_id, action: "open" }).catch(() => {});
  const body = $("ov-body"), act = $("ov-actions");
  $("overlay").dataset.key = "skip:" + sp.opportunity_id;   // 状態の更新で支援の画面に戻さない
  body.textContent = "";
  act.textContent = "";
  body.append(el("div", { class: "q", text: "スキップする理由を 1 つ選んでください。" }));
  const name = "sk-" + sp.opportunity_id;
  const box = el("div", { class: "choices", role: "radiogroup" });
  (S.settings.skip_reasons || []).forEach((c, i) => {
    box.append(el("label", { class: "choice" }, el("input", { type: "radio", name, value: String(i) }), el("span", { text: c })));
  });
  body.append(box);
  act.append(el("button", { type: "button", text: "戻る", onclick: () => {
    action("/api/support/skip_dialog", { opportunity_id: sp.opportunity_id, action: "back" }).catch(() => {});
    $("overlay").dataset.key = "";
    renderSupport();
  } }));
  act.append(el("button", { class: "primary", type: "button", text: "スキップする", onclick: async () => {
    const v = box.querySelector("input:checked");
    if (!v) return toast("理由を 1 つ選んでください");
    clearInterval(timerHandle);
    try {
      const r = await action("/api/support/end", { opportunity_id: sp.opportunity_id, reason: "skipped", skip_reason: Number(v.value) });
      S = r.state;
      if (r.review) pendingReview = { sp, review: r.review };   // 2026-12-17：スキップしても解説を見せる
    } catch (e) {
      if (String(e.message).includes("skip_rejected_early")) toast("まだスキップできません。もう少し問題を読んでください。");
    }
    $("overlay").dataset.key = "";
    await load();
  } }));
}

function startTimer(sp) {
  const offset = Date.now() / 1000 - sp.now_t;   // サーバ時刻との差
  const tick = () => {
    const now = Date.now() / 1000 - offset;
    const skip = $("ov-skip");
    if (skip && sp.skip_after_t != null) skip.hidden = Math.ceil(sp.skip_after_t - now) > 0;
    const left = Math.max(0, Math.round(sp.deadline_t - now));
    $("ov-timer").textContent = `残り ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
    if (left <= 0) {
      clearInterval(timerHandle);
      if (sp.support_type === "clarify_question") clarifySend(sp, "timeout");
      else endSupport(sp, "timeout");
    }
  };
  tick();
  timerHandle = setInterval(tick, 1000);
}

function srcView(code, hl) {
  const pre = el("pre", { class: "src" });
  highlightLines(code).forEach((spans, i) => {
    pre.append(el("span", { class: "ln" + (hl.includes(i + 1) ? " hl" : "") }, el("span", { class: "no", text: String(i + 1) }), spans));
  });
  return pre;
}

function verdict(r) {
  if (r.correct === true) return el("div", { class: "verdict ok", text: "正解です" });
  if (r.correct === false) return el("div", { class: "verdict ng", text: "正解ではありません" });
  return el("div", { class: "verdict", text: "判定できませんでした" });
}

function renderChoice(sp, body, act, last) {
  const p = sp.public;
  const name = "c-" + sp.opportunity_id;
  const box = el("div", { class: "choices", role: "radiogroup" });
  const fin = sp.done && last;
  p.choices.forEach((c, i) => {
    let cls = "choice";
    if (fin && last.answer_index === i) cls += " correct";
    const input = el("input", { type: "radio", name, value: String(i), disabled: sp.done });
    box.append(el("label", { class: cls }, input, el("pre", { text: c })));
  });
  body.append(box);
  if (last && sp.done && last.review) {
    // 2026-12-17：最後まで正解できなかったら解説（正しい答え・考え方・選んだ答えについて・教材の箇所）
    body.append(verdict(last));
    if (last.correct === true) {
      if (last.actual_output != null) body.append(el("div", { class: "note", text: "実際の実行結果:" }), el("pre", { class: "src", text: last.actual_output }));
      if (last.explanation) body.append(el("div", { text: last.explanation }));
      body.append(matLinks(last.review.materials, "教材で確かめる:"));
    } else body.append(reviewBox(last.review));
  } else if (last) {
    body.append(verdict(last));
    if (sp.done && last.actual_output != null) body.append(el("div", { class: "note", text: "実際の実行結果:" }), el("pre", { class: "src", text: last.actual_output }));
    if (last.misconception_feedback) body.append(el("div", { class: "hint", text: last.misconception_feedback }));
    if (sp.done && last.explanation) body.append(el("div", { text: last.explanation }));
    if (!sp.done && last.materials) body.append(matLinks(last.materials, "教材で確かめてから選び直せます:"));
    if (!sp.done) body.append(el("div", { class: "note", text: "もう一度選べます（再挑戦は1回）。" }));
  }
  if (!sp.done) act.append(el("button", { class: "primary", type: "button", text: "回答する", onclick: () => {
    const v = box.querySelector("input:checked");
    if (!v) return toast("選択肢を選んでください");
    answer(sp, Number(v.value));
  } }));
}

function renderText(sp, body, act, last) {
  const ta = el("textarea", { rows: 4, placeholder: "自分の言葉で説明してください", disabled: sp.done });
  const dk = sp.opportunity_id + ":" + sp.attempts;
  ta.value = drafts[dk] || "";
  ta.addEventListener("input", () => (drafts[dk] = ta.value));
  guardPaste(ta, "support_text");          // 記述式の回答欄（2026-11-24 決定）
  body.append(ta);
  if (last) {
    if (last.self_assess) {
      body.append(el("div", { class: "note", text: "次の観点を満たしていたか、自分で確認してください。" }));
      const checks = last.rubric.map((r) => el("input", { type: "checkbox" }));
      last.rubric.forEach((r, i) => body.append(el("label", { class: "choice" }, checks[i], r)));
      body.append(el("div", { class: "note", text: "解答例:" }), el("div", { class: "original", text: last.model_answer }));
      if (sp.done) {
        act.append(el("button", { class: "primary", type: "button", text: S.settings.necessity_rating ? "確認して次へ" : "確認して閉じる", onclick: async () => {
          try { await action("/api/support/self_assess", { opportunity_id: sp.opportunity_id, ratings: checks.map((c) => (c.checked ? 1 : 0)) }); }
          catch (e) { /* 自己評価の記録に失敗しても支援は閉じる */ }
          if (S.settings.necessity_rating) renderRating(sp, S.settings.necessity_rating);
          else endSupport(sp, "completed");
        } }));
      }
    } else if (last.graded === false) {
      body.append(el("div", { class: "note", text: "回答を確認できませんでした。" }));
      if (!sp.done) body.append(el("div", { class: "note", text: "もう一度送れます。" }));
    } else {
      // 正誤は表示しない（2026-11-24 決定）。満たせた観点と、まだ触れていない観点を示す
      const list = (title, items) => el("div", { class: "rubric" }, el("div", { class: "q", text: title }),
        el("ul", {}, ...items.map((t) => el("li", { text: t }))));
      if (last.met && last.met.length) body.append(list("満たせた観点", last.met));
      if (last.unmet && last.unmet.length) body.append(list("まだ触れていない観点", last.unmet));
      if (last.feedback) body.append(el("div", { class: "hint", text: last.feedback }));
      if (!sp.done && last.unmet && last.unmet.length) body.append(el("div", { class: "note", text: "書き足して、もう一度送れます（再挑戦は1回）。" }));
    }
    if (sp.done && last.review) body.append(reviewBox(last.review, last.self_assess ? ["rubric", "model_answer"] : []));
  }
  if (!sp.done) act.append(el("button", { class: "primary", type: "button", text: "回答する", onclick: () => {
    if (!ta.value.trim()) return toast("説明を書いてください");
    answer(sp, ta.value);
  } }));
}

// 2026-12-24：質問の具体化（振り返り）。このやり取りで最初に送った質問を書き直してもらう（AI には送らない。正誤なし）
function renderReflect(sp, body, act, last) {
  const p = sp.public;
  body.insertBefore(el("div", {}, el("div", { class: "note", text: "このやり取りで最初に送った質問:" }),
    el("div", { class: "original", text: p.original_text || "（記録がありません）" })), body.querySelector(".q"));
  const ta = el("textarea", { rows: 3, placeholder: "書き直した質問（AI には送られません）", disabled: sp.done });
  const dk = sp.opportunity_id + ":reflect";
  ta.value = drafts[dk] || "";
  ta.addEventListener("input", () => (drafts[dk] = ta.value));
  guardPaste(ta, "reflect_text");
  body.append(ta);
  if (sp.done) body.append(el("div", { class: "note", text: "書き直した質問を記録しました。次から質問するときの参考にしてください。" }));
  else act.append(el("button", { class: "primary", type: "button", text: "送信する", onclick: () => {
    if (!ta.value.trim()) return toast("書き直した質問を書いてください");
    answer(sp, ta.value);
  } }));
}

function renderCode(sp, body, act, last) {
  const p = sp.public;
  const ed = el("textarea", { class: "mini-editor", spellcheck: "false", disabled: sp.done });
  ed.value = sp._draft || p.starter_code;
  ed.addEventListener("input", () => (sp._draft = ed.value));
  const stdin = el("textarea", { rows: 2, class: "mini-editor", style: "min-height:auto" });
  stdin.value = p.tests[0] || "";
  const out = el("pre", { class: "output", style: "height:auto;max-height:20vh" });
  body.append(ed, el("div", { class: "note", text: "標準入力（試し実行用）" }), stdin);
  guardPaste(ed, "support_code");
  const edHL = attachHighlight(ed);
  attachCodeKeys(ed);
  edHL.wrap.classList.add("mini");
  body.append(out);
  if (last) {
    body.append(verdict(last));
    if (last.compile && !last.compile.ok) body.append(el("pre", { class: "src", text: last.compile.diagnostics }));
    if (last.results && last.results.length) {
      const tbl = el("table", { class: "results" }, el("tr", {}, el("th", { text: "入力" }), el("th", { text: "期待される出力" }), el("th", { text: "あなたの出力" }), el("th", { text: "" })));
      last.results.forEach((r) => tbl.append(el("tr", {}, el("td", {}, el("pre", { text: r.stdin })), el("td", {}, el("pre", { text: r.expected })), el("td", {}, el("pre", { text: r.actual })), el("td", { text: r.pass ? "○" : "×" }))));
      body.append(tbl);
    }
    if (sp.done && last.review) body.append(last.correct === true ? matLinks(last.review.materials, "教材で確かめる:") : reviewBox(last.review));
  }
  if (!sp.done) {
    act.append(el("button", { type: "button", text: "▶ 試しに実行", onclick: async () => {
      out.textContent = "実行中…";
      try { showRun(out, await action("/api/support/run", { opportunity_id: sp.opportunity_id, code: ed.value, stdin: stdin.value })); }
      catch (e) { out.textContent = "実行できませんでした: " + e.message; }
    } }));
    act.append(el("button", { class: "primary", type: "button", text: "提出する", onclick: () => answer(sp, ed.value) }));
  }
}

function renderClarify(sp, body, act) {
  const p = sp.public;
  body.append(el("div", { class: "note", text: "あなたが書いた質問（このまま送ることもできます）:" }), el("div", { class: "original", text: p.original_text }));
  body.append(el("div", { class: "q", text: "何について困っていますか？" }));
  const name = "cl-" + sp.opportunity_id;
  const box = el("div", { class: "choices", role: "radiogroup" });
  p.choices.forEach((c, i) => box.append(el("label", { class: "choice" }, el("input", { type: "radio", name, value: String(i) }), c)));
  body.append(box);
  body.append(el("label", { class: "q", for: "cl-sentence", text: "今いちばん知りたいことを一文で書いてください" }));
  const ta = el("textarea", { id: "cl-sentence", rows: 2 });
  guardPaste(ta, "clarify_sentence");      // P-A の一文（2026-11-24 決定）
  body.append(ta);
  const choice = () => { const v = box.querySelector("input:checked"); return v ? Number(v.value) : null; };
  if (S.settings.allow_skip) act.append(el("button", { type: "button", text: "スキップ（原文のまま送る）", onclick: () => clarifySend(sp, "skipped") }));
  act.append(el("button", { type: "button", text: "原文のまま送る", onclick: () => clarifySend(sp, "original", choice(), ta.value) }));
  act.append(el("button", { class: "primary", type: "button", text: "原文＋この一文で送る", onclick: () => {
    if (!ta.value.trim()) return toast("一文を書いてください");
    clarifySend(sp, "appended", choice(), ta.value);
  } }));
}

async function clarifySend(sp, mode, choice = null, sentence = "") {
  clearInterval(timerHandle);
  $("overlay").hidden = true;
  setBusy(true, "AI が回答を作成しています…");
  try {
    const r = await action("/api/clarify", { opportunity_id: sp.opportunity_id, mode, choice, sentence });
    S = r.state;
  } catch (e) { toast("送信できませんでした: " + e.message); }
  await load();
}

async function answer(sp, value) {
  const btns = $("ov-actions").querySelectorAll("button");
  btns.forEach((b) => (b.disabled = true));
  try {
    const r = await action("/api/support/answer", { opportunity_id: sp.opportunity_id, answer: value });
    S = r.state;
    render();
  } catch (e) {
    toast(e.status === 409 ? "採点中です" : "送信できませんでした: " + e.message);
    btns.forEach((b) => (b.disabled = false));
    if (e.status === 400) load();
  }
}

async function hint(sp) {
  try { S = (await action("/api/support/hint", { opportunity_id: sp.opportunity_id })).state; render(); }
  catch (e) { toast(e.message); }
}

async function endSupport(sp, reason, extra = {}) {
  clearInterval(timerHandle);
  try {
    const r = await action("/api/support/end", { opportunity_id: sp.opportunity_id, reason, ...extra });
    S = r.state;
    if (r.review) pendingReview = { sp, review: r.review };   // 2026-12-17：時間切れでも解説を見せる
  } catch (e) { /* 時間切れ等はサーバ側で終了済み */ }
  await load();
}

// ------------------------------------------------------------------ 提出と次の課題
$("submit-task").addEventListener("click", async () => {
  if (locked()) return;
  $("submit-task").disabled = true;
  $("submit-result").textContent = "採点しています…";
  try {
    const r = await action("/api/task/submit", { code: codeEl.value });
    if (!r.ok) toast(r.error);
    S = r.state;
    render();
  } catch (e) {
    toast(e.status === 409 ? "処理中です。少し待ってから提出してください。" : "提出できませんでした: " + e.message);
    $("submit-result").textContent = "";
  } finally {
    $("submit-task").disabled = false;
  }
});
$("next-task").addEventListener("click", async () => {
  try { S = (await action("/api/task/next")).state; render(); }
  catch (e) { toast("進めませんでした: " + e.message); load(); }
});

// ------------------------------------------------------------------ 起動
async function boot() {
  if (!TOKEN) { toLogin(); return; }           // ログインして開始する（login.html）
  await flushPrevious();                       // 前回送れなかった記録を先に送る（§15.4）
  try {
    const r = await api("/api/hello", { page_id: PAGE_ID, info: clientInfo() });
    S = r.state;
    pageReady = true;                          // ここから記録を送る（net.js）
  } catch (e) {
    if (e.status === 403 && !URL_TOKEN) { toLogin(); return; }
    $("end-msg").textContent = e.status === 403 ? "URL が正しくありません。" + NO_TOKEN_MSG
      : e.status === 503 ? "現在、参加を受け付けていません。研究の担当者に連絡してください。"
      : "接続できません。時間をおいて開き直してください。";
    return;
  }
  // 2026-12-16：終わった参加者が入口の URL を開き直したら、終了の画面ではなくログイン画面へ（別のアカウントで参加できる）
  if (!URL_TOKEN && ["done", "withdrawn", "stopped", "expired"].includes(S.status)) { toLogin(); return; }
  Q.ack(S.next_seq - 1);                       // サーバ側で適用済みのものは捨てる
  Q.seq = Math.max(Q.seq, S.next_seq - 1);     // 端末の記録が消えていても連番を重ねない
  Q.save();
  render();
  if (S.settings && S.settings.long_break) {   // 長い離席を許す設定（テスト用）のときは、中断の説明を差し替える
    $("env-resume").textContent = `中断するときは、右上の「中断してログアウト」を押してください。最初に始めてから ${S.settings.expiry_days} 日以内なら、`
      + "同じ学籍番号とパスワードでログインして続きから再開できます（中断している間は、課題・テストの残り時間は減りません）。";
  }
  checkAway("init");
  setInterval(() => { if (!document.hidden) load(); }, 5000);   // 時間切れによる移行などを反映
}
boot();
