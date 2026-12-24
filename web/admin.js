"use strict";
const $ = (id) => document.getElementById(id);
let TOKEN = "";
try { TOKEN = sessionStorage.getItem("adminToken") || ""; } catch (_) { /* 使えない環境 */ }

function toast(msg) {
  const t = $("toast"); t.textContent = msg; t.hidden = false;
  clearTimeout(toast._h); toast._h = setTimeout(() => (t.hidden = true), 3500);
}

async function api(path, body) {
  const opt = { headers: { "X-Admin-Token": TOKEN } };
  if (body !== undefined) { opt.method = "POST"; opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  const r = await fetch(path, opt);
  if (!r.ok) { const j = await r.json().catch(() => ({})); const e = new Error(j.detail || j.error || r.statusText); e.status = r.status; throw e; }
  return r;
}

function learnerUrl(token) { return `${location.origin}/s/${encodeURIComponent(token)}`; }
function td(text, cls) { const e = document.createElement("td"); e.textContent = text ?? ""; if (cls) e.className = cls; return e; }
function btn(label, fn, cls) { const b = document.createElement("button"); b.textContent = label; b.onclick = fn; if (cls) b.className = cls; return b; }
function mmss(s) { return s == null ? "" : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; }
function ago(s) { if (s == null) return ""; if (s < 60) return `${s}秒前`; if (s < 3600) return `${Math.floor(s / 60)}分前`; return `${Math.floor(s / 3600)}時間前`; }
const STATUS = { not_started: "未開始", active: "参加中", done: "完了", withdrawn: "不同意", stopped: "停止", expired: "期限切れ" };

async function refresh() {
  let data;
  try { data = await (await api("/api/admin/overview")).json(); }
  catch (e) {
    if (e.status === 403) { $("main").hidden = true; $("login").hidden = false; }
    return;
  }
  $("login").hidden = true; $("main").hidden = false;
  const v = data.app_version || {};
  $("meta").textContent = `版: ${v.tag || "（タグなし）"} ${String(v.commit || "").slice(0, 12)}${v.dirty ? "（未コミットの変更あり）" : ""}`
    + ` ／ LLM: ${data.llm_provider} ／ 規則: ${data.rule_version} ／ サーバ設定: ${data.server_config_hash}`;
  $("alloc").textContent = data.allocation.total
    ? `割付表: 残り ${data.allocation.remaining} / ${data.allocation.total} 枠（ハッシュ ${data.allocation.hash}）`
    : "割付表がありません。サーバで python -m server.allocation を実行して作成してください（手動割付のみ可能。参加者は登録しても開始できません）。";
  // 2026-12-17：長い離席（テスト用）を許しているときは目立つように出す（本番の前に server_config.json で false に戻す）
  // 2026-12-24：本検証の前の確認（server/preflight.py と同じ内容）
  const pf = data.preflight;
  if (pf) {
    const box = $("preflight");
    box.textContent = "";
    box.hidden = false;
    box.append(mk("div", { text: `判定の規則：${pf.rule_version}　` + (pf.ok ? "テスト用の設定は残っていません。" : "本検証の前に戻す設定があります：") }));
    if (!pf.ok) box.append(mk("ul", {}, ...pf.warnings.map((w) => mk("li", { text: w }))));
    box.append(mk("div", { text: "各段階の制限時間：" + pf.phases.map((p) => `${p.phase} ${p.effective_s == null ? "上限なし" : p.effective_min + "分"}`
      + (p.extra_s ? `（延長 ${p.extra_s / 60} 分を含む）` : "")).join("・") }));
    box.style.background = pf.ok ? "#e9f5ec" : "";
  }
  const lb = data.long_break || {};
  $("long-break").hidden = !lb.enabled;
  if (lb.enabled) $("long-break").textContent = `テスト用：長い離席を許可中（ログアウト・通信の途絶 ${Math.round((lb.idle_pause_s || 0) / 60)} 分で一時停止、`
    + `期限 ${Math.round((lb.expiry_s || 0) / 86400)} 日、一時停止の上限なし）。本番の前に server_config.json の session.long_break.enabled を false に戻してください。`;
  const ac = data.accounts || { registered: 0, not_started: 0 };
  $("accounts").textContent = `登録済み ${ac.registered} 件（まだ開始していないもの ${ac.not_started} 件）`;
  const inv = data.invites || { issued: 0, not_started: 0 };
  $("invites").textContent = `発行済みの参加 URL: ${inv.issued} 件（まだ開かれていないもの ${inv.not_started} 件）`;
  $("sandbox").textContent = `実行中 ${data.sandbox.running}・待ち ${data.sandbox.waiting}`;
  const al = $("alerts"); al.textContent = "";
  for (const a of data.alerts.slice().reverse()) {
    const li = document.createElement("li");
    li.textContent = `${new Date(a.t * 1000).toLocaleString()}　${a.message}`;
    al.append(li);
  }
  $("alerts-card").hidden = !data.alerts.length;
  const tb = $("rows"); tb.textContent = "";
  for (const p of data.participants) {
    const tr = document.createElement("tr");
    tr.append(td(p.participant_id), td(p.login_id || "（URLで参加）"), td(p.group === "adaptive" ? "適応" : "一律"), td((STATUS[p.status] || p.status) + (p.paused ? (["logout", "idle"].includes(p.pause_by) ? "（離席中）" : "（一時停止中）") : "")),
      td(p.phase), td(p.task_id), td(mmss(p.remaining_s), "num"), td(ago(p.idle_s), "num"),
      td(String(p.cycles), "num"), td(String(p.interventions), "num"),
      td(p.posttest ? `${p.posttest.score} / ${p.posttest.n}` : "", "num"), td(String(p.questions), "num"),
      td(p.bulk_inserts ? `${p.bulk_inserts}（${p.bulk_chars}字）` : "0", "num"),
      td(p.cost_usd.toFixed(2), "num"), td(String(p.contaminated_cycles), "num"), td(`${p.anomalies}/${p.errors}`, "num"));
    const u = td("");
    u.append(btn("URLをコピー", async () => {
      try { await navigator.clipboard.writeText(learnerUrl(p.token)); toast("コピーしました"); }
      catch (_) { $("created").textContent = learnerUrl(p.token); }
    }));
    tr.append(u);
    const ops = td("");
    ops.append(btn("結果", () => results(p.participant_id, p.login_id)));
    ops.append(" ", btn("判定", () => detail(p.participant_id)));
    ops.append(" ", btn("時系列", () => timeline(p.participant_id)));
    if (p.status === "active") {
      ops.append(" ", btn("次のフェーズへ", () => confirmDo(`${p.participant_id} を次のフェーズへ強制的に進めます。`, () => post("/api/admin/force_next", { participant_id: p.participant_id }))));
      ops.append(" ", btn("停止", () => confirmDo(`${p.participant_id} の参加を停止します。元に戻せません。`, () => post("/api/admin/stop", { participant_id: p.participant_id, reason: "admin" }))));
    }
    // テスト用の参加者の削除（2026-12-16）。元に戻せないので、参加者 ID を打ち込んで確かめる
    ops.append(" ", btn("削除", () => deleteParticipant(p.participant_id, p.login_id), "danger"));
    tr.append(ops);
    if (p.limits.length || p.errors) tr.style.background = "#fff8e1";
    if (p.limits.some((k) => k.startsWith("block:"))) { tr.style.background = "#fdecea"; tr.title = "AI 利用上限で質問を停止中"; }
    tb.append(tr);
  }
}

// 確認ダイアログの代わり（ページ内で2度押し）
let pending = null;
function confirmDo(msg, fn) {
  if (pending && pending.msg === msg) { pending = null; fn(); return; }
  pending = { msg };
  toast(msg + " もう一度押すと実行します。");
  setTimeout(() => { pending = null; }, 5000);
}

async function deleteParticipant(pid, loginId) {
  const typed = window.prompt(`${pid}${loginId ? `（ログインID：${loginId}）` : ""} の記録をすべて削除します（テスト用の参加者だけに使ってください）。\n`
    + "アカウントも消え、割付表の枠は次の参加者が使います。元に戻せません。\n"
    + `よければ、参加者 ID「${pid}」を入力してください。`);
  if (typed === null) return;
  if (typed.trim() !== pid) { toast("ID が一致しないので削除しませんでした"); return; }
  try {
    const r = await api("/api/admin/delete", { participant_id: pid, confirm: pid });
    const j = await r.json();
    toast(`${pid} を削除しました（記録 ${j.events} 件）`);
  } catch (e) { toast("削除できませんでした: " + e.message); }
  refresh();
}

async function post(path, body) {
  try { await api(path, body); toast("実行しました"); } catch (e) { toast("失敗: " + e.message); }
  refresh();
}

async function detail(pid) {
  const d = await (await api(`/api/admin/participant?id=${encodeURIComponent(pid)}`)).json();
  $("detail").hidden = false;
  $("detail-title").textContent = `${pid} の判定（サイクル ${d.cycles.length}・判断 ${d.decisions.length}）`;
  const brief = {
    cycles: d.cycles.map((c) => ({ id: c.cycle_id, task: c.task_id, state: c.state, hs: c.hs, ru: c.ru, ru_reason: c.ru_reason,
      D: c.features.D, S: c.features.S, C: c.features.C, T: c.features.T, E: c.features.E, I: c.features.I, Q: c.features.Q,
      away_s: c.features.away_s, blocked_pastes: c.features.blocked_pastes, contamination: c.features.contamination_suspected,
      intervened: c.intervened, support: c.support_types, unknown: c.unknown_reasons, review: c.review })),
    decisions: d.decisions.map((x) => ({ id: x.opportunity_id, cycle: x.cycle_id, rule: x.decision_rule,
      cell: x.decision_cell, hs_now: x.hs_now, ru_prev: x.ru_prev, prev: x.prev_cycle_id, prev_cell: x.prev_cycle_cell,
      window: x.window_states, outcome: x.outcome, support: x.support_type, shadow: x.shadow_support_type,
      timing: x.timing, reason: x.reason })),
    open_cycle: d.open_cycle, anomalies: d.anomalies,
  };
  $("detail-body").textContent = JSON.stringify(brief, null, 1);
}

// ------------------------------------------------------------------ 時系列（読み取り専用）
function mk(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "text") e.textContent = v; else if (k === "class") e.className = v; else e.setAttribute(k, v);
  }
  kids.forEach((c) => e.append(c));
  return e;
}
const fmt = (v) => (v === null || v === undefined ? "—" : typeof v === "object" ? JSON.stringify(v) : String(v));
let TL = null;
let tlSel = null;

async function timeline(pid) {
  try { TL = await (await api(`/api/admin/timeline?id=${encodeURIComponent(pid)}`)).json(); }
  catch (e) { toast("読み込めません: " + e.message); return; }
  tlSel = null;
  $("tl").hidden = false;
  $("tl-title").textContent = `${TL.participant_id}（${TL.group === "adaptive" ? "適応群" : "一律群"}）の時系列・${TL.rule_version}`;
  const c = TL.consistency;
  $("tl-check").textContent = c.matches ? `再生した判定は保存済みの判定と一致（介入判断 ${c.stored} 件）`
    : `一致しません：保存 ${c.stored} 件・再生 ${c.replayed} 件・不一致 ${c.mismatches.length} 件`;
  $("tl-check").className = c.matches ? "meta ok" : "meta ng";
  const box = $("tl-cycles");
  box.textContent = "";
  box.append(mk("div", { class: "meta", text: `サイクル ${TL.cycles.length}` }));
  for (const cy of TL.cycles) {
    const b = mk("button", { type: "button", class: "tl-cyc", text: `${cy.cycle_id} ${cy.state}${cy.intervened ? " ●" : ""}` });
    b.title = `${cy.task_id}・HS=${cy.hs}・RU=${cy.ru}`;
    b.onclick = () => selectCycle(cy.cycle_id);
    b.dataset.cycle = cy.cycle_id;
    box.append(b);
  }
  if (TL.open_cycle) box.append(mk("div", { class: "meta", text: `開いているサイクル ${TL.open_cycle.cycle_id}（未確定）` }));
  renderItems();
  $("tl-detail").textContent = "";
  $("tl-detail").append(mk("p", { class: "meta", text: "サイクルを選んでください。" }));
  $("tl").scrollIntoView({ behavior: "smooth" });
}

function renderItems() {
  const box = $("tl-items");
  box.textContent = "";
  const t0 = TL.items.length ? TL.items[0].t : 0;
  const only = $("tl-only").checked && tlSel;
  for (const it of TL.items) {
    if (only && it.cycle_id !== tlSel) continue;
    const s = Math.round(it.t - t0);
    const div = mk("div", { class: `tl-item k-${it.kind}${it.in_support ? " insup" : ""}${tlSel && it.cycle_id === tlSel ? " hl" : ""}` });
    div.append(mk("span", { class: "when", text: `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}` }),
      mk("span", { text: it.title }));
    if (it.cycle_id) div.append(mk("span", { class: "cyc", text: it.cycle_id }));
    if (it.detail) div.append(mk("pre", { text: it.detail }));
    if (it.cycle_id) { div.style.cursor = "pointer"; div.onclick = () => selectCycle(it.cycle_id); }
    box.append(div);
  }
}

function kvTable(obj) {
  const tb = mk("tbody");
  for (const [k, v] of Object.entries(obj)) tb.append(mk("tr", {}, mk("th", { text: k }), mk("td", { text: fmt(v) })));
  return mk("table", {}, tb);
}

function selectCycle(id) {
  tlSel = id;
  document.querySelectorAll(".tl-cyc").forEach((b) => b.classList.toggle("sel", b.dataset.cycle === id));
  renderItems();
  const first = document.querySelector("#tl-items .tl-item.hl");
  if (first && !$("tl-only").checked) first.scrollIntoView({ block: "nearest" });
  const cy = TL.cycles.find((c) => c.cycle_id === id);
  const d = $("tl-detail");
  d.textContent = "";
  if (!cy) return;
  d.append(mk("h3", { text: `${cy.cycle_id}：${cy.state}` }),
    mk("div", { class: "meta", text: `${cy.task_id}・${cy.phase}・閉じた理由 ${cy.close_reason}${cy.intervened ? `・介入あり（${cy.support_types.join(", ")}）` : ""}` }));
  if (cy.pending_reasons.length) {
    d.append(mk("h3", { text: "保留（Pending）の理由" }));
    const ul = mk("ul");
    cy.pending_reasons.forEach((r) => ul.append(mk("li", { text: r })));
    d.append(ul);
  }
  d.append(mk("h3", { text: `HS = ${fmt(cy.hs)}（${cy.hs_reason}${cy.hs_conflict ? "・h1 と競合" : ""}）` }));
  const hs = mk("tbody");
  cy.hs_rules.forEach((r) => hs.append(mk("tr", { class: r.reason === cy.hs_reason ? "pill on" : "" },
    mk("td", { text: r.reason === cy.hs_reason ? "✓" : "" }), mk("td", { text: r.text }), mk("td", { text: "→ " + r.result }))));
  d.append(mk("table", {}, hs));
  if (cy.hs_features) d.append(kvTable(Object.fromEntries(["h1", "h2", "h3", "h4", "is_followup", "asks_about_answer", "off_task"]
    .map((k) => [k, cy.hs_features[k]]))));
  d.append(mk("h3", { text: `RU = ${cy.ru}（${cy.ru_reason_text}${cy.ru_basis.length ? "・根拠 " + cy.ru_basis.join("+") : ""}）` }));
  const ru = mk("tbody");
  ru.append(mk("tr", {}, mk("th", { text: "" }), mk("th", { text: "規則（上から順）" }), mk("th", { text: "このサイクルの値" })));
  cy.ru_rules.forEach((r) => {
    const mark = r.holds === true ? "✓" : r.holds === false ? "✗" : "？";
    const used = cy.ru_reason.startsWith(r.rule);
    ru.append(mk("tr", { class: used ? "pill on" : "" }, mk("td", { text: mark }), mk("td", { text: `${r.rule}: ${r.text} → ${r.result}` }),
      mk("td", { text: Object.entries(r.values).map(([k, v]) => `${k}=${fmt(v)}`).join("  ") })));
  });
  d.append(mk("table", {}, ru), mk("div", { class: "meta", text: "✓ 当てはまる ✗ 当てはまらない ？ 特徴量が Unknown で決まらない。色つきの行が実際に使われた規則。" }));
  if (cy.unknown_reasons.length) d.append(mk("h3", { text: "Unknown の特徴量" }), mk("div", { text: cy.unknown_reasons.join("、") }));
  if (cy.review.length) d.append(mk("h3", { text: "人手確認の印" }), mk("div", { text: cy.review.join("、") }));
  d.append(mk("h3", { text: "特徴量" }), kvTable(cy.features));
}

$("tl-close").addEventListener("click", () => { $("tl").hidden = true; TL = null; });
$("tl-only").addEventListener("change", () => { if (TL) renderItems(); });

$("login-form").addEventListener("submit", (e) => {
  e.preventDefault(); TOKEN = $("token").value.trim();
  try { sessionStorage.setItem("adminToken", TOKEN); } catch (_) { /* 保存できなくても続行 */ }
  refresh();
});
$("create").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const r = await (await api("/api/admin/participants", { group: $("c-group").value, note: $("c-note").value })).json();
    $("created").textContent = `${r.participant_id}（${r.group === "adaptive" ? "適応群" : "一律群"}・${r.assignment === "block_randomized" ? `割付表 ${r.slot} 番` : "手動"}）: ${learnerUrl(r.token)}`;
    $("c-note").value = "";
  } catch (err) { toast("発行できません: " + err.message); }
  refresh();
});
$("invite").addEventListener("submit", async (e) => {
  e.preventDefault();
  const n = Number($("i-count").value);
  try {
    const r = await (await api("/api/admin/invites", { count: n, note: $("i-note").value })).json();
    toast(`${r.invites.length} 件発行しました。一覧を CSV で書き出します`);
    $("i-note").value = "";
    downloadFile("/api/admin/invites.csv", "invites", "csv");
  } catch (err) { toast("発行できません: " + err.message); }
  refresh();
});
$("invites-csv").addEventListener("click", () => downloadFile("/api/admin/invites.csv", "invites", "csv"));
$("accounts-csv").addEventListener("click", () => downloadFile("/api/admin/accounts.csv", "accounts", "csv"));
$("backup").addEventListener("click", () => post("/api/admin/backup", {}));
async function downloadFile(path, name, ext) {
  try {
    const blob = await (await api(path)).blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob); a.download = `${name}_${Date.now()}.${ext}`; a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  } catch (e) { toast("失敗: " + e.message); }
}
const download = (path, name) => downloadFile(path, name, "zip");
$("export").addEventListener("click", () => download("/api/admin/export", "aisup_export"));
$("analysis").addEventListener("click", () => download("/api/admin/analysis", "aisup_analysis"));

refresh();
setInterval(refresh, 5000);

// ------------------------------------------------------------------ 結果（2026-12-17）：テストと支援問題の回答と採点
// 学習者の文字列はすべて textContent で表示する
const END_REASON = { completed: "解き終えた", skipped: "スキップ", timeout: "時間切れ", aborted: "打ち切り" };
function mark(c) { return c === true ? mk("span", { class: "ok", text: "○ 正解" }) : c === false ? mk("span", { class: "ng", text: "× 不正解" }) : mk("span", { class: "meta", text: "（自動採点なし）" }); }
function showAnswer(a) {
  if (a == null || a === "") return mk("span", { class: "meta", text: "（無回答）" });
  if (typeof a === "string") return a.includes("\n") || a.length > 60 ? mk("pre", { text: a }) : mk("span", { text: a });
  return mk("pre", { text: JSON.stringify(a, null, 1) });
}

async function results(pid, loginId) {
  let d;
  try { d = await (await api(`/api/admin/results?id=${encodeURIComponent(pid)}`)).json(); }
  catch (e) { toast("読み込めませんでした: " + e.message); return; }
  $("res").hidden = false;
  $("res-title").textContent = `${pid}${loginId ? `（${loginId}）` : ""} の結果（${d.group === "adaptive" ? "適応群" : "一律群"}）`;
  const body = $("res-body"); body.textContent = "";
  // テスト：事後 → 事前の順
  for (const ph of ["posttest", "pretest"]) {
    const t = d.tests[ph];
    if (!t) continue;
    body.append(mk("h3", { text: `${t.title}：自動採点 ${t.score} / ${t.auto_n}${t.manual_n ? `（ほかに手で採点する問題 ${t.manual_n}）` : ""}${t.submitted ? "" : "　※提出前に時間切れ"}` }));
    const tb = mk("tbody");
    for (const it of t.items) {
      const q = mk("td", { class: "res-q" }); q.append(mk("span", { text: it.prompt || it.item_id }));
      if (it.code) q.append(mk("pre", { text: it.code }));
      const a = mk("td"); a.append(showAnswer(it.answer));
      const c = mk("td"); c.append(mark(it.correct));
      if (it.correct === false && it.correct_answer != null) c.append(mk("div", { class: "meta", text: `正答：${it.correct_answer}` }));
      tb.append(mk("tr", {}, mk("td", { text: String(it.no) }), q, a, c));
    }
    body.append(mk("table", {}, mk("thead", {}, mk("tr", {}, mk("th", { text: "問" }), mk("th", { text: "問題" }),
      mk("th", { text: "回答" }), mk("th", { text: "採点" }))), tb));
  }
  if (!Object.keys(d.tests).length) body.append(mk("p", { class: "meta", text: "テストはまだ始まっていません。" }));
  // 支援問題
  body.append(mk("h3", { text: `支援問題（${d.supports.length} 件）` }));
  if (!d.supports.length) body.append(mk("p", { class: "meta", text: "支援問題は出ていません。" }));
  d.supports.forEach((s, i) => {
    const pub = s.public || {};
    const box = mk("div", { class: "res-sup" });
    box.append(mk("div", { class: "head", text: `${i + 1}. ${s.label}　課題 ${s.task_id}　${new Date(s.t * 1000).toLocaleString()}` }));
    if (pub.question) box.append(mk("div", { class: "res-q", text: pub.question }));
    if (pub.original_text) box.append(mk("div", { class: "meta", text: "元の質問：" }), mk("pre", { text: pub.original_text }));
    if (pub.code) box.append(mk("pre", { text: pub.code }));
    if (pub.stdin) box.append(mk("div", { class: "meta", text: `入力：${pub.stdin}` }));
    if (pub.starter_code) box.append(mk("div", { class: "meta", text: "初期コード：" }), mk("pre", { text: pub.starter_code }));
    if (Array.isArray(pub.choices)) {
      const ol = mk("ol");
      pub.choices.forEach((c, k) => ol.append(mk("li", { class: k === s.answer_index ? "right" : "", text: c + (k === s.answer_index ? "　← 正答" : "") })));
      box.append(ol);
    }
    if (s.actual_output != null) box.append(mk("div", { class: "meta", text: "実際の出力：" }), mk("pre", { text: s.actual_output }));
    if (Array.isArray(s.rubric) && s.rubric.length) box.append(mk("div", { class: "meta", text: "観点：" + s.rubric.join(" ／ ") }));
    if (!s.answers.length) box.append(mk("div", { class: "meta", text: "（回答なし）" }));
    for (const a of s.answers) {
      const line = mk("div");
      if (a.self_assessment != null) { line.append(mk("span", { text: `自己評価：${JSON.stringify(a.self_assessment)}` })); box.append(line); continue; }
      line.append(mk("strong", { text: `${a.attempt === 1 ? "1 回目" : a.attempt === 2 ? "再挑戦" : `${a.attempt} 回目`}：` }));
      const ans = a.answer;
      if (typeof ans === "number" && Array.isArray(pub.choices)) line.append(mk("span", { text: `${ans + 1}. ${pub.choices[ans] ?? ""}` }));
      else line.append(showAnswer(ans));
      line.append(" ");
      if (a.met_count != null) line.append(mk("span", { text: `（観点 ${a.met_count} / ${a.rubric_n} を満たす）` }));
      else line.append(mark(a.correct));
      box.append(line);
    }
    const tail = [s.hint_used ? "ヒントを見た" : "ヒントなし", `終わり方：${END_REASON[s.end_reason] || s.end_reason || "（途中）"}${s.end_by ? `（${s.end_by}）` : ""}`];
    if (s.skip_reason) tail.push(`スキップの理由：${s.skip_reason}`);
    tail.push(s.rating != null ? `必要性の評価：${s.rating}${s.rating_label ? `（${s.rating_label}）` : ""}` : "必要性の評価：なし");
    box.append(mk("div", { class: "meta", text: tail.join("　／　") }));
    body.append(box);
  });
  $("res").scrollIntoView({ behavior: "smooth" });
}
$("res-close").onclick = () => { $("res").hidden = true; };
