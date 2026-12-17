// 教材バーとパネル。開閉は MATERIAL_VIEW イベントとして記録する（判定には使わない）。
"use strict";

// 教材用の簡易 Markdown 表示（見出し・段落・箇条書き・番号付き・表・コード・画像・太字・インラインコード）
function renderMarkdown(md) {
  const root = document.createDocumentFragment();
  const lines = md.replace(/<!--[\s\S]*?-->/g, "").split("\n");
  const inline = (text) => {
    const frag = document.createDocumentFragment();
    const re = /(`[^`\n]+`|\*\*[^*\n]+\*\*|!\[[^\]]*\]\([^)\s]+\))/g;
    let last = 0, m;
    while ((m = re.exec(text))) {
      if (m.index > last) frag.append(text.slice(last, m.index));
      const t = m[0];
      if (t.startsWith("`")) { const c = document.createElement("code"); c.textContent = t.slice(1, -1); frag.append(c); }
      else if (t.startsWith("**")) { const b = document.createElement("strong"); b.textContent = t.slice(2, -2); frag.append(b); }
      else {
        const mm = t.match(/^!\[([^\]]*)\]\(([^)\s]+)\)$/);
        const src = mm[2];
        if (/^\/materials\/[\w./-]+$/.test(src) && !src.includes("..")) {   // 教材フォルダ内の画像だけ
          const img = document.createElement("img"); img.alt = mm[1]; img.src = src; frag.append(img);
        } else frag.append(mm[1]);
      }
      last = m.index + t.length;
    }
    if (last < text.length) frag.append(text.slice(last));
    return frag;
  };
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    let m;
    if (/^```/.test(line)) {
      const lang = line.slice(3).trim().toLowerCase();
      const buf = [];
      i++;
      while (i < lines.length && !/^```/.test(lines[i])) buf.push(lines[i++]);
      i++;
      const pre = document.createElement("pre");
      if (["c", "h", ""].includes(lang)) highlightInto(pre, buf.join("\n")); else pre.textContent = buf.join("\n");
      root.append(pre);
    } else if ((m = line.match(/^(#{1,4})\s+(.*)$/))) {
      const h = document.createElement(m[1].length <= 2 ? "h3" : "h4");
      h.append(inline(m[2]));
      root.append(h);
      i++;
    } else if (/^\s*([-*]|\d+\.)\s+/.test(line)) {
      const ordered = /^\s*\d+\./.test(line);
      const list = document.createElement(ordered ? "ol" : "ul");
      while (i < lines.length && /^\s*([-*]|\d+\.)\s+/.test(lines[i])) {
        const li = document.createElement("li");
        li.append(inline(lines[i].replace(/^\s*([-*]|\d+\.)\s+/, "")));
        list.append(li);
        i++;
      }
      root.append(list);
    } else if (/^\|/.test(line)) {
      const table = document.createElement("table");
      let first = true;
      while (i < lines.length && /^\|/.test(lines[i])) {
        const cells = lines[i].replace(/^\||\|\s*$/g, "").split("|").map((c) => c.trim());
        if (!cells.every((c) => /^:?-+:?$/.test(c))) {
          const tr = document.createElement("tr");
          cells.forEach((c) => { const td = document.createElement(first ? "th" : "td"); td.append(inline(c)); tr.append(td); });
          table.append(tr);
          first = false;
        }
        i++;
      }
      root.append(table);
    } else if (line.trim() === "") {
      i++;
    } else {
      const p = document.createElement("p");
      const buf = [];
      while (i < lines.length && lines[i].trim() !== "" && !/^(```|#{1,4}\s|\s*([-*]|\d+\.)\s|\|)/.test(lines[i])) buf.push(lines[i++]);
      buf.forEach((b, k) => { if (k) p.append(document.createElement("br")); p.append(inline(b)); });
      root.append(p);
    }
  }
  return root;
}

const Materials = {
  openId: null,
  key: "",
  render(list) {
    const bar = document.getElementById("materials-bar");
    bar.hidden = !list || !list.length;
    const key = (list || []).map((m) => m.id + (m.highlight ? "*" : "")).join(",");
    if (key === this.key) return;
    this.key = key;
    const box = document.getElementById("materials-list");
    box.textContent = "";
    // 2026-12-17：目立たせる教材（highlight）を先頭に置き、大きいボタンと説明の吹き出しを付ける
    const sorted = [...(list || [])].sort((a, b) => Number(!!b.highlight) - Number(!!a.highlight));
    for (const m of sorted) {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = m.title;
      b.dataset.id = m.id;
      if (m.highlight) {
        b.classList.add("featured");
        b.textContent = "📘 " + m.title + "（課題で使う内容）";
        b.title = "クリックすると、課題で使うポインタの説明が開きます";
        if (!this.seen(m.id)) b.classList.add("pulse");
      }
      b.setAttribute("aria-pressed", String(this.openId === m.id));
      b.addEventListener("click", () => (this.openId === m.id ? this.close() : this.open(m.id)));
      box.append(b);
      if (m.highlight && !this.seen(m.id)) {
        const tip = document.createElement("span");
        tip.className = "featured-tip";
        tip.dataset.for = m.id;
        tip.textContent = "← わからないときは、まずここを開いてください";
        box.append(tip);
      }
    }
    if (this.openId && !(list || []).some((m) => m.id === this.openId)) this.close();
  },
  list() { return [...document.querySelectorAll("#materials-list button")].map((b) => b.dataset.id); },
  // 一度開いた教材は、点滅と吹き出しを出さない（この端末だけの表示の都合。記録には使わない）
  seen(id) { try { return localStorage.getItem("aisup:mat-seen:" + id) === "1"; } catch (_) { return false; } },
  markSeen(id) {
    try { localStorage.setItem("aisup:mat-seen:" + id, "1"); } catch (_) { /* 保存できなくても表示だけの問題 */ }
    document.querySelectorAll(`#materials-list button[data-id="${id}"]`).forEach((b) => b.classList.remove("pulse"));
    document.querySelectorAll(`#materials-list .featured-tip[data-for="${id}"]`).forEach((t) => t.remove());
  },
  // 2026-12-17：解説から教材の対応する箇所を開く（section は見出しの先頭の文字列）
  async openAt(id, section) {
    if (this.openId !== id) await this.open(id);
    if (this.openId !== id) return;
    const body = document.getElementById("mp-body");
    const h = [...body.querySelectorAll("h3, h4")].find((x) => x.textContent.trim().startsWith(section));
    if (!h) return;
    body.querySelectorAll(".mp-target").forEach((x) => x.classList.remove("mp-target"));
    h.classList.add("mp-target");
    body.scrollTop = h.offsetTop - body.offsetTop - 4;
  },
  async open(id) {
    if (this.openId) this.close();
    let m;
    try { m = await api("/api/material?id=" + encodeURIComponent(id)); }
    catch (e) { toast("教材を開けませんでした"); return; }
    this.openId = id;
    document.getElementById("mp-title").textContent = m.title;
    const body = document.getElementById("mp-body");
    body.textContent = "";
    body.append(renderMarkdown(m.content));
    body.scrollTop = 0;
    document.getElementById("materials-panel").hidden = false;
    document.body.classList.add("mat-open");       // 作業画面を詰める（style.css）
    this.mark();
    this.markSeen(id);
    enqueue("MATERIAL_VIEW", { material_id: id, action: "open" });
  },
  close() {
    if (!this.openId) return;
    enqueue("MATERIAL_VIEW", { material_id: this.openId, action: "close" });
    this.openId = null;
    document.getElementById("materials-panel").hidden = true;
    document.body.classList.remove("mat-open");
    this.mark();
  },
  mark() {
    document.querySelectorAll("#materials-list button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.id === this.openId)));
  },
};
document.getElementById("mp-close").addEventListener("click", () => Materials.close());
// ページを閉じる・読み直すときに開いたままなら閉じたと記録する（端末に保存され、次に開いたときに送られる）
window.addEventListener("pagehide", (e) => {
  if (!Materials.openId) return;
  const id = Materials.openId;
  Materials.close();
  if (e.persisted) Materials._restore = id;    // 戻る・進むでページがそのまま復元される場合に備える
});
window.addEventListener("pageshow", (e) => {
  if (e.persisted && Materials._restore) { const id = Materials._restore; Materials._restore = null; Materials.open(id); }
});
