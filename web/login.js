// 参加者の入口：アカウントの作成・ログイン・開始（2026-12-08。2026-12-16 に参加登録コードをなくし、ログイン ID は学籍番号にした）。
// ログインの鍵（account token）は sessionStorage、開始後の参加コードは localStorage に置き、学習画面（/）へ移る。
"use strict";

const $ = (id) => document.getElementById(id);
const ACCT_KEY = "aisup:account";
const SESSION_KEY = "aisup:session";

function store(kind, key, val) {
  try {
    const s = kind === "local" ? localStorage : sessionStorage;
    if (val == null) s.removeItem(key); else s.setItem(key, val);
  } catch (_) { /* 使えない環境では保存しない */ }
}
function load(kind, key) {
  try { return (kind === "local" ? localStorage : sessionStorage).getItem(key) || ""; } catch (_) { return ""; }
}

async function call(path, body) {
  const headers = { "X-Account-Token": load("session", ACCT_KEY) };
  const opt = { headers };
  if (body !== undefined) {
    opt.method = "POST";
    headers["Content-Type"] = "application/json";
    opt.body = JSON.stringify(body);
  }
  const r = await fetch(path, opt);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) {
    const e = new Error(j.message || j.error || r.statusText);
    e.status = r.status;
    throw e;
  }
  return j;
}

function show(id) {
  for (const v of ["view-login", "view-register", "view-registered", "view-start", "view-msg"]) $(v).hidden = v !== id;
}
function err(id, msg) { $(id).textContent = msg || ""; $(id).hidden = !msg; }
function netMsg(e) { return e.status ? e.message : "接続できません。時間をおいて試してください。"; }

let regOpen = true;
let mapping = { url: "", message: "" };
function toRegister() {
  show("view-register");
  err("reg-err", regOpen ? "" : "現在、参加の登録を受け付けていません。");
}

async function showStart() {
  let me;
  try { me = await call("/api/account/me"); }
  catch (e) {
    if (e.status === 403) { store("session", ACCT_KEY, null); show("view-login"); return; }
    show("view-msg"); $("msg").textContent = netMsg(e); return;
  }
  err("start-err", "");
  $("start").hidden = false;
  $("logout").textContent = "ログアウト";
  if (!me.started) {
    $("start-title").textContent = "開始";
    $("start-msg").textContent = `学籍番号 ${me.login_id} でログインしています。準備ができたら「開始する」を押してください。`
      + "開始すると、説明と同意、環境の確認のあと、課題に進みます。"
      + "練習と課題では AI を使えますが、最後に AI を使わずに自分だけで解くテストがあります。";
    $("start").textContent = "開始する";
  } else if (me.status === "active" || me.status === "not_started") {
    $("start-title").textContent = "再開";
    $("start-msg").textContent = `学籍番号 ${me.login_id} でログインしています。前回の続きから再開できます。`;
    $("start").textContent = "続きから再開する";
  } else {
    $("start-title").textContent = "終了";
    $("start-msg").textContent = me.status === "expired"
      ? `学籍番号 ${me.login_id} の参加の期限が過ぎました。研究の担当者に連絡してください。`
      : `学籍番号 ${me.login_id} の参加は終了しています。ご協力ありがとうございました。`;
    $("start").hidden = true;
    $("logout").textContent = "別のアカウントで参加する";   // 2026-12-16：終わった後も別のアカウントで参加できる
  }
  show("view-start");
}

$("login-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  err("login-err", "");
  try {
    const r = await call("/api/account/login", { login_id: $("login-id").value.trim(), password: $("login-pw").value });
    store("session", ACCT_KEY, r.account_token);
    $("login-pw").value = "";
    await showStart();
  } catch (e) { err("login-err", netMsg(e)); }
});

$("register-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  err("reg-err", "");
  if ($("reg-pw").value !== $("reg-pw2").value) { err("reg-err", "確認のパスワードが一致しません。"); return; }
  try {
    const id = $("reg-id").value.trim();
    const r = await call("/api/account/register", { login_id: id, password: $("reg-pw").value });
    store("session", ACCT_KEY, r.account_token);
    $("reg-pw").value = ""; $("reg-pw2").value = "";
    // 登録の後：募集のフォームに ID を書いてもらう案内を設定したときだけ、その画面を出す（2026-12-16：学籍番号を ID に
    // したので既定では出さず、そのまま開始画面へ）
    if (!mapping.message && !mapping.url) { await showStart(); return; }
    $("reg-done-id").textContent = id;
    $("reg-done-msg").textContent = mapping.message;
    $("reg-done-link").hidden = !mapping.url;
    if (mapping.url) $("reg-done-a").href = mapping.url;
    show("view-registered");
  } catch (e) { err("reg-err", netMsg(e)); }
});

$("start").addEventListener("click", async () => {
  $("start").disabled = true;
  err("start-err", "");
  try {
    const r = await call("/api/account/start", {});
    store("local", SESSION_KEY, r.token);
    location.replace("/");
  } catch (e) {
    if (e.status === 403) { store("session", ACCT_KEY, null); show("view-login"); }
    else err("start-err", netMsg(e));
  } finally {
    $("start").disabled = false;
  }
});

$("logout").addEventListener("click", async () => {
  try { await call("/api/account/logout", {}); } catch (_) { /* 失敗しても端末の鍵は消す */ }
  store("session", ACCT_KEY, null);
  store("local", SESSION_KEY, null);
  show("view-login");
});

$("reg-done-next").addEventListener("click", showStart);
$("to-register").addEventListener("click", toRegister);
$("to-login").addEventListener("click", () => show("view-login"));

(async function boot() {
  try {
    const c = await call("/api/account/config");
    regOpen = !!c.registration_open;
    mapping = { url: c.mapping_form_url || "", message: c.mapping_message || "" };
    if (c.contact_email) { $("contact-email").textContent = c.contact_email; $("contact").hidden = false; }
  } catch (_) { /* 表示だけの情報 */ }
  // 学習画面の「中断してログアウト」から来たとき（2026-12-17）
  if (new URLSearchParams(location.search).has("break")) $("break-msg").hidden = false;
  if (load("session", ACCT_KEY)) await showStart();
  else show("view-login");
})();
