/* Причал: фронт без сборки. Данные берёт из scripts/web.py (/api/...). */
"use strict";

/* ---------- общие хелперы ---------- */
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const svg = n => `<svg class="i"><use href="#i-${n}"/></svg>`;
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const fmt = v => esc(String(v).replace(".", ","));
const todayISO = () => new Date().toLocaleDateString("sv-SE");
const dayISO = off => new Date(Date.now() + off * 864e5).toLocaleDateString("sv-SE");
const cap = s => (s = String(s || "")) ? s[0].toUpperCase() + s.slice(1) : s;
const MON = ["янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"];
const MONL = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря"];
const plural = (n, a, b, c) => { n = Math.abs(n) % 100; const k = n % 10; return n > 10 && n < 20 ? c : k > 1 && k < 5 ? b : k === 1 ? a : c; };
const isDay = d => /^\d{4}-\d{2}-\d{2}/.test(d || "");
function dshort(d) {
  if (!isDay(d)) return esc(d || "");
  d = d.slice(0, 10);
  if (d === todayISO()) return "сегодня";
  if (d === dayISO(-1)) return "вчера";
  if (d === dayISO(1)) return "завтра";
  return `${+d.slice(8, 10)} ${MON[+d.slice(5, 7) - 1]}`;
}
const dlong = d => isDay(d) ? `${+d.slice(8, 10)} ${MONL[+d.slice(5, 7) - 1]}` : esc(d || "");
function icons(root = document) { $$("i[data-i]", root).forEach(e => { if (!e.firstChild) e.innerHTML = svg(e.dataset.i); }); }
async function api(path, body) {
  // X-Prichal: сервер принимает POST только с этим заголовком (защита от чужих страниц)
  const r = await fetch(path, body ? {method: "POST", headers: {"Content-Type": "application/json", "X-Prichal": "1"}, body: JSON.stringify(body)} : {});
  let j = {};
  try { j = await r.json(); } catch (e) { /* пустой ответ */ }
  if (!r.ok) { const err = new Error(j.error || "ошибка " + r.status); err.conflict = !!j.conflict; throw err; }
  return j;
}
// ссылки из данных (index.json, tracker.csv) пускаем только http(s): javascript: и прочее отбрасываем
const safeUrl = u => /^https?:\/\//i.test(String(u || "").trim()) ? String(u).trim() : "";
function toast(t, ms = 2600) {
  const e = $("#toast");
  $("span", e).textContent = t;
  e.classList.add("on");
  clearTimeout(e._t);
  e._t = setTimeout(() => e.classList.remove("on"), ms);
}
const fail = e => toast(e.message || String(e), 5000);
/* кто делает работу ИИ: Claude Code, своя локальная модель или облачный API */
const AI_LABEL = {claude: "Claude Code", local: "Локальная модель", api: "Облачный API", none: "Без ИИ"};
const AI_VIA = {claude: "Claude Code", local: "локальную модель", api: "облачный API", none: "ИИ"};
const engine = () => ((S.sum || {}).gen || {}).engine || "ИИ";
const aiVia = () => AI_VIA[((S.sum || {}).gen || {}).mode] || "ИИ";
async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch (e) {
    const t = document.createElement("textarea");
    t.value = text; document.body.appendChild(t); t.select();
    const ok = document.execCommand("copy"); t.remove(); return ok;
  }
}
function initials(name) {
  const p = String(name || "").split(/\s+/).filter(Boolean);
  return ((p[0] || "?")[0] + (p[1] ? p[1][0] : "")).toUpperCase();
}
// селект шириной по выбранному варианту, а не по самому длинному
const meas = document.createElement("span");
meas.style.cssText = "position:absolute;visibility:hidden;white-space:pre;left:-9999px;top:0";
function fit(sel) {
  if (!sel) return;
  if (!meas.isConnected) document.body.appendChild(meas);
  const o = sel.options[sel.selectedIndex];
  meas.style.font = getComputedStyle(sel).font;
  meas.textContent = o ? o.text : "";
  sel.style.width = Math.ceil(meas.offsetWidth + 20) + "px";
}
function codebox(text) { return `<div class="codebox"><span>${esc(text)}</span><button data-copy="${esc(text)}" title="Скопировать">${svg("copy")}</button></div>`; }

/* ---------- состояние ---------- */
const S = {sum: null, items: [], apps: [], statuses: [], screen: "", sel: null, detail: null,
  letter: null, text: "", dirty: false, hl: -1, jobs: [], showBad: false, order: []};

/* кольцо балла: сплошное от ИИ, пунктирное «по словам» */
function ring(score, cls, size = "", src = "") {
  if (score == null || score === "") {
    return `<span class="ring ${size} none" title="Оценки нет"><svg viewBox="0 0 36 36"><circle class="t" cx="18" cy="18" r="15.5"/></svg><b>?</b></span>`;
  }
  const v = Math.max(0, Math.min(10, +score)), words = src === "words";
  // целый балл (рубрика v1) пишем без дроби: «8», а не «8,0»
  const sv = Number.isInteger(v) ? String(v) : (Math.round(v * 10) / 10).toFixed(1);
  let dash = `${v * 10} 100`;
  if (words) { const n = Math.floor(v * 10 / 3); dash = "1.8 1.2 ".repeat(n) + "0 100"; }
  const title = (words ? "Посчитано по совпадению слов: " : "Оценка: ") + fmt(sv) + " из 10";
  return `<span class="ring ${size} ${cls} ${words ? "words" : ""}" title="${title}"><svg viewBox="0 0 36 36"><circle class="t" cx="18" cy="18" r="15.5"/><circle class="b" cx="18" cy="18" r="15.5" pathLength="100" stroke-dasharray="${dash}"/></svg><b>${size === "lg" ? fmt(sv) + `<small>${words ? "по словам" : "из 10"}</small>` : fmt(sv)}</b></span>`;
}
function vcls(v) {
  v = (v || "").toLowerCase();
  if (/подозр/.test(v)) return "sus";
  if (/откликаться|брать/.test(v)) return "go";
  if (/можно/.test(v)) return "ok";
  if (/мимо/.test(v)) return "no";
  return v ? "ok" : "none";
}
const vtext = i => i.score_src === "words" ? "По словам" : i.verdict ? cap(i.verdict) : "Без оценки";
// «стоит откликнуться» только по оценке ИИ: балл по словам грубый и обычно завышен
const isGo = i => i.score_src === "ai" && vcls(i.verdict) === "go";
const srcName = i => (i.source || "").startsWith("tg-") ? "telegram" : (i.source || "");
// подписи источников как в настройках: в чипсах и карточках «hh.ru», «Хабр Карьера», в кнопке «Открыть на Хабр Карьере»
const SRC_NAME = {hh: "hh.ru", habr: "Хабр Карьера", getmatch: "getmatch", hirehi: "hirehi", geekjob: "GeekJob", telegram: "Telegram",
  kwork: "Kwork", flru: "FL.ru", freelanceru: "Freelance.ru", wellfound: "Wellfound", careerspace: "Careerspace", persmarket: "PersMarket",
  workaem: "workaem", unjobs: "unjobs", jobtoo: "jobtoo", telegram_freelance: "Telegram"};
const SRC_ON = {habr: "Хабр Карьере"};
// свои сайты и ленты: источник «site-example.com» показываем как «example.com»
const srcLabel = key => SRC_NAME[key] || (/^(site|rss)-/.test(key || "") ? key.slice(key.indexOf("-") + 1) : key) || "";
const srcOn = key => SRC_ON[key] || SRC_NAME[key] || key || "сайте";
const NOT_APPLIED = ["", "к отклику", "письмо готово", "не интересно"];
const vacApplied = i => !!i.status && !NOT_APPLIED.includes(i.status);
// группа отклика по статусу (как в старом интерфейсе)
function grp(a) {
  const s = (a.status || "").toLowerCase().trim();
  if (!s || s === "к отклику" || s === "письмо готово") return "todo";
  if (/отказ|не интересно/.test(s)) return "closed";
  if (s === "откликнулся") return a.remind && a.remind <= todayISO() ? "remind" : "wait";
  return "active";
}
const isApplied = a => ["remind", "wait", "active"].includes(grp(a)) || /отказ/.test(a.status || "");
function grpVd(a) {
  const g = grp(a), s = (a.status || "").split(/[:;,(]/)[0].trim();
  if (g === "todo") return `<span class="vd acc">Письмо готово</span>`;
  if (g === "wait") return `<span class="vd ok">Ждём ответа</span>`;
  if (g === "remind") return `<span class="vd sus">Напомнить</span>`;
  if (g === "active") return `<span class="vd go">${esc(cap(s))}</span>`;
  return `<span class="vd no">${esc(cap(s))}</span>`;
}
const jobFor = (action, target) => S.jobs.find(j => j.status === "running" && j.action === action && j.target === target);

/* ---------- загрузка ---------- */
async function loadSummary() { S.sum = await api("/api/summary"); S.statuses = S.sum.statuses; }
async function loadItems() { const d = await api("/api/items"); S.items = d.items.map(i => ({...i, copies: i.copies || [], open: i.open || {source: i.source, url: i.url}})); S.statuses = d.statuses; }
async function loadApps() { const d = await api("/api/apps"); S.apps = d.apps; }
async function refreshAll() {
  await Promise.all([loadSummary(), loadItems(), loadApps()]);
  renderSide();
  rerender();
}
function rerender() {
  if (S.screen === "feed") renderFeed(true);
  else if (S.screen === "letters") renderLetters();
  else if (S.screen === "tracker") renderTracker();
}

/* ---------- боковая панель ---------- */
function renderSide() {
  const s = S.sum;
  if (!s) return;
  $("#demoNote").hidden = !s.demo;
  $("#demoM").hidden = !s.demo;
  // считаем так же, как плашки в ленте: последний сбор, без скрытых, с фильтром «Вид»
  const latest = S.items.filter(i => i.date === s.latest && !i.hidden && (!F.kind || i.kind === F.kind));
  const unseen = latest.filter(i => !i.seen).length;
  const go = latest.filter(isGo);
  const what = F.kind === "заказ" ? ["заказ", "заказа", "заказов"] : F.kind ? ["вакансия", "вакансии", "вакансий"] : ["вакансия или заказ", "вакансии и заказа", "вакансий и заказов"];
  const todo = S.apps.filter(a => grp(a) === "todo" && a.letters.length);
  const remind = S.apps.filter(a => grp(a) === "remind");
  const interviews = S.apps.filter(a => /^интервью/i.test(a.status || ""));
  $("#cntFeed").textContent = unseen || "";
  $("#cntFeed").title = unseen ? `${unseen} ${plural(unseen, ...what)} из последнего сбора ещё не открыты` : "";
  $("#cntLetters").textContent = todo.length || "";
  $("#cntTracker").textContent = remind.length || "";
  const rows = [];
  if (go.length) rows.push(`<a href="#feed"><span class="dot"></span><span class="t">${go.length} ${plural(go.length, "стоит", "стоят", "стоят")} откликнуться</span></a>`);
  if (unseen) rows.push(`<a href="#feed"><span class="dot mid"></span><span class="t">${unseen} ещё не ${plural(unseen, "открыта", "открыты", "открыты")}</span></a>`);
  if (todo.length) rows.push(`<a href="#letters"><span class="dot acc"></span><span class="t">${todo.length} ${plural(todo.length, "письмо готово", "письма готовы", "писем готово")}</span></a>`);
  remind.slice(0, 2).forEach(a => rows.push(`<a href="#tracker/${encodeURIComponent(a.id)}"><span class="dot sus"></span><span class="t">Напомнить «${esc(a.company || a.title)}»</span></a>`));
  interviews.slice(0, 2).forEach(a => rows.push(`<a href="#tracker/${encodeURIComponent(a.id)}"><span class="dot mid"></span><span class="t">Интервью: ${esc(a.company || a.title)}${a.interview ? ", " + esc(a.interview) : ""}</span></a>`));
  $("#today").innerHTML = rows.join("") || `<a class="faint" href="#feed"><span class="dot no"></span><span class="t">Пока тихо</span></a>`;
  const c = s.claude, mode = s.gen.mode || "claude";
  const ai = mode === "none" ? `<span class="dot no"></span><span><b>Без ИИ</b> · балл по словам</span>`
    : mode !== "claude" ? `<span class="dot ${s.gen.enabled ? "" : "sus"}"></span><span title="${esc(s.gen.enabled ? AI_LABEL[mode] : s.gen.reason)}"><b>${esc(s.gen.engine)}</b> ${s.gen.enabled ? "" : "не настроена"}</span>`
    : c.found ? `<span class="dot"></span><span><b>Claude Code</b> ${s.gen.enabled ? "подключён" : "найден"}</span>`
      : `<span class="dot sus"></span><span><b>Claude Code</b> не найден</span>`;
  $("#sideStatus").innerHTML = `<div class="row">${ai}</div><div class="row">${svg("clock")}<span>${s.latest ? "Последний сбор: " + dshort(s.latest) : "Вакансий ещё не собирали"}</span></div>`;
  const me = s.me || {};
  $("#me").innerHTML = me.name ? `<div class="ava">${esc(initials(me.name))}</div><div>${esc(me.name)}<br><small>${esc(me.role || "")}</small></div>`
    : `<div class="ava">?</div><div>Профиль не настроен<br><small><a href="#onboarding">пройти настройку</a></small></div>`;
}

/* ---------- роутер ---------- */
let ignoreHash = false;
function route() {
  if (ignoreHash) { ignoreHash = false; return; }
  const h = decodeURIComponent(location.hash.slice(1) || "feed");
  let scr = "feed", arg = "";
  if (/^onboarding(-\d)?$/.test(h)) { scr = "onboarding"; arg = h.split("-")[1] || "1"; }
  else if (h.startsWith("letter/")) { scr = "letter"; arg = h.slice(7); }
  else if (h.startsWith("feed/")) { scr = "feed"; arg = h.slice(5); }
  else if (h.startsWith("tracker/")) { scr = "tracker"; arg = h.slice(8); }
  else if (h.startsWith("settings/")) { scr = "settings"; arg = h.slice(9); }
  else if (["feed", "letters", "tracker", "settings"].includes(h)) scr = h;
  if (S.screen === "letter" && S.dirty && !(scr === "letter" && arg === (S.letter || {}).path)) {
    if (!confirm("Письмо изменено и не сохранено. Уйти без сохранения?")) {
      ignoreHash = true;
      location.hash = "#letter/" + S.letter.path;
      return;
    }
    S.dirty = false;
  }
  S.screen = scr;
  if (scr !== "tracker" || !arg) closeApp(true);
  $$(".screen").forEach(s => s.classList.toggle("on", s.id === "s-" + scr));
  const nav = scr === "letter" ? "letters" : scr;
  $$(".nav a").forEach(a => a.classList.toggle("on", a.dataset.nav === nav));
  if (scr === "feed") showFeed(arg);
  else if (scr === "letters") renderLetters();
  else if (scr === "letter") openLetter(arg);
  else if (scr === "tracker") { renderTracker(); if (arg) openApp(arg); }
  else if (scr === "settings") loadSettings(arg);
  else if (scr === "onboarding") showOnb(+arg);
}

/* ================= ЛЕНТА ================= */
const FDEF = {new: "new", date: "", score: "", kind: "вакансия", format: "", source: "", status: "", verdict: "", hidden: false, q: "", sort: "score"};
let F = {...FDEF};
try { F = {...FDEF, ...JSON.parse(localStorage.pr_feed || "{}")}; } catch (e) { /* битые настройки */ }
const saveF = () => { localStorage.pr_feed = JSON.stringify(F); };
const FMT = {remote: /удал|remote|дистанц/i, hybrid: /гибрид|hybrid/i, office: /офис|office|on-?site/i};
const FCTL = {fDate: "date", fKind: "kind", fFormat: "format", fSource: "source", fStatus: "status", fSort: "sort"};
// «Балл» один селект на два поля: порог (s:7) или вид оценки (v:top, v:ai, v:words, v:bad)
const scoreVal = () => F.verdict ? "v:" + F.verdict : F.score ? "s:" + F.score : "";

function feedBase() {
  return S.items.filter(i => {
    if (F.new === "new") { if (i.date !== S.sum.latest) return false; }
    else if (F.date && i.date !== F.date) return false;
    return !F.kind || i.kind === F.kind;
  });
}
function feedFiltered() {
  const q = F.q.toLowerCase().trim();
  return feedBase().filter(i => {
    if (i.hidden && !F.hidden) return false;
    if (F.score && (i.score == null || i.score < +F.score)) return false;
    if (F.format && !FMT[F.format].test(i.formats || "")) return false;
    if (F.source && srcName(i) !== F.source) return false;
    const st = F.status;
    if (st === "none" ? i.status : st === "applied" ? !vacApplied(i) : st === "notapplied" ? vacApplied(i) : st && i.status !== st) return false;
    if (F.verdict === "top" && !i.top) return false;
    if (F.verdict === "ai" && i.score_src !== "ai") return false;
    if (F.verdict === "words" && i.score_src === "ai") return false;
    if (F.verdict === "bad" && (i.score_src !== "ai" || !/мимо|подозр/i.test(i.verdict || ""))) return false;
    if (q && !`${i.title} ${i.company} ${i.why} ${i.city} ${i.formats} ${i.salary} ${(i.match || []).join(" ")} ${i.source}`.toLowerCase().includes(q)) return false;
    return true;
  });
}
function feedControls() {
  const dates = S.sum.dates || [];
  $("#fDate").innerHTML = `<option value="">все</option>` + dates.map(d => `<option value="${d}">${dlong(d)}</option>`).join("");
  const srcs = [...new Set(S.items.map(srcName))].filter(Boolean).sort((a, b) => srcLabel(a).localeCompare(srcLabel(b)));
  $("#fSource").innerHTML = `<option value="">все</option>` + srcs.map(x => `<option value="${esc(x)}">${esc(srcLabel(x))}</option>`).join("");
  $("#fStatus").innerHTML = `<option value="">любой</option><option value="none">без статуса</option><option value="applied">был отклик</option><option value="notapplied">отклика не было</option>` + S.statuses.map(x => `<option>${esc(x)}</option>`).join("");
  for (const [id, key] of Object.entries(FCTL)) {
    const el = $("#" + id);
    el.value = F[key];
    if (el.value !== F[key]) { F[key] = FDEF[key]; el.value = F[key]; }
    el.closest(".fsel").classList.toggle("on", !!F[key] && !["sort", "kind"].includes(key));
    fit(el);
  }
  const fs = $("#fScore");
  fs.value = scoreVal();
  if (fs.value !== scoreVal()) { F.score = ""; F.verdict = ""; fs.value = ""; }
  fs.closest(".fsel").classList.toggle("on", !!fs.value);
  fit(fs);
  $("#fQ").value = F.q;
  $$("#fNew button").forEach(b => b.classList.toggle("on", b.dataset.v === F.new));
  $("#fDateW").hidden = F.new === "new";
  $("#fHidden").classList.toggle("on", F.hidden);
}
function tags(i) {
  const m = i.match || [], g = i.gaps || [];
  const more = (arr, n) => arr.slice(0, n).join(", ") + (arr.length > n ? ` +${arr.length - n}` : "");
  return (m.length ? `<span class="tag ok">${svg("check")}совпало: ${esc(more(m, 5))}</span>` : "")
    + (g.length ? `<span class="tag miss">не хватает: ${esc(more(g, 4))}</span>` : "");
}
const short = (s, n) => (s = String(s || "")).length > n ? s.slice(0, n - 1).trim() + "…" : s;
const salary = s => /не указан/i.test(s || "") ? "" : (s || "");
// зарплата для карточки коротко: «от 220 000 до 280 000 ₽ на руки» -> «220–280 тыс ₽», полная остаётся в деталях
function shortSal(s) {
  s = salary(s);
  if (!s) return "";
  const nums = (s.match(/\d[\d\s\u00a0\u202f]*\d|\d/g) || []).map(x => +x.replace(/\D/g, "")).filter(n => n >= 1000);
  const cur = /\$|usd|долл/i.test(s) ? "$" : /€|eur/i.test(s) ? "€" : "₽";
  const k = n => n >= 1e6 ? fmt(Math.round(n / 1e5) / 10) + " млн" : Math.round(n / 1000) + "";
  const unit = n => n >= 1e6 ? "" : " тыс";
  if (nums.length >= 2 && nums[1] > nums[0]) return `${k(nums[0])}–${k(nums[1])}${unit(nums[1])} ${cur}`;
  if (nums.length === 1 || nums.length >= 2) {
    const pre = /^\s*до\b/i.test(s) ? "до " : /^\s*от\b/i.test(s) ? "от " : "";
    return `${pre}${k(nums[0])}${unit(nums[0])} ${cur}`;
  }
  return short(s, 24);
}
const when = i => dshort(isDay(i.published) ? i.published : i.date);
/* копии вакансии с других площадок (dedup.py): в ленте одна карточка, остальные ссылками */
const copySrcs = i => [...new Set(i.copies.map(c => srcLabel(srcName(c))))].join(", ");
function copiesLine(i) {
  const links = [i, ...i.copies].filter(c => safeUrl(c.url) && c.url !== i.open.url).map(c => `<a href="${esc(safeUrl(c.url))}" target="_blank" rel="noopener noreferrer" title="${esc([c.title, c.company].filter(Boolean).join(" · "))}">${esc(srcLabel(srcName(c)))}${c.date ? ` <small>${esc(dshort(c.date))}</small>` : ""}</a>`);
  return links.length ? `<div class="copies"><span>Ещё на:</span>${links.join("")}</div>` : "";
}
function card(i) {
  const c = vcls(i.verdict), applied = vacApplied(i), chips = [];
  if (i.kind === "заказ") chips.push(`<span class="st-chip order">заказ</span>`);
  if (i.top) chips.push(`<span class="st-chip done">топ</span>`);
  if (applied) chips.push(`<span class="st-chip done">${svg("check")}${i.status === "откликнулся" ? "отклик" : esc(i.status)}${i.applied_date ? " " + dshort(i.applied_date) : ""}</span>`);
  else if (i.status) chips.push(`<span class="st-chip">${esc(i.status)}</span>`);
  if (i.remind && i.remind <= todayISO() && i.status === "откликнулся") chips.push(`<span class="st-chip hot">напомнить</span>`);
  if (i.letters.length && !applied) chips.push(`<span class="st-chip">${svg("pen")}письмо готово</span>`);
  if (i.company_applied) chips.push(`<span class="st-chip hot">сюда уже был отклик</span>`);
  if (i.copies.length) chips.push(`<span class="st-chip" title="Та же вакансия: ${esc(copySrcs(i))}">ещё на ${i.copies.length} ${plural(i.copies.length, "странице", "страницах", "страницах")}</span>`);
  if (i.rubric && /низк/i.test(i.confidence || "")) chips.push(`<span class="st-chip" title="Мало данных в вакансии: балл может сильно измениться">оценка неуверенная</span>`);
  const meta = [i.company || "компания не указана", short(i.formats, 42), short(i.city, 30)].filter(x => x && x !== "-");
  return `<div class="vc ${S.sel === i.file ? "sel" : ""} ${c === "no" || c === "sus" ? "dim" : ""} ${i.seen ? "seen" : "unseen"}" data-f="${esc(i.file)}"><span class="new" title="Новая"></span>
   <div class="lft">${ring(i.score, c, "", i.score_src)}${i.score_src === "words" ? `<span class="vdt words">по словам</span>` : ""}</div>
   <div style="min-width:0">
    <div class="r1"><h4>${esc(i.title)}${i.starred ? `<span class="star" title="В избранном">★</span>` : ""}</h4><span class="sal" title="${esc(salary(i.salary))}">${esc(shortSal(i.salary))}</span></div>
    <div class="r2">${meta.map(esc).join(`<span class="sep">·</span>`)}</div>
    <div class="tags">${tags(i)}</div>
    <div class="r3"><div class="r3l"><span class="src-n">${esc(srcLabel(srcName(i)))}</span><span>·</span><span>${esc(when(i))}</span>${chips.join("")}</div><span class="vd ${c} ${i.score_src === "words" ? "words" : ""}">${esc(vtext(i))}</span></div>
   </div></div>`;
}
const GROUPS = [["go", "Стоит откликнуться"], ["ok", "Можно посмотреть"], ["noai", "Без оценки ИИ"], ["bad", "Мимо и подозрительное"]];
const GROUP_HINT = {noai: "балл по словам, с оценкой ИИ не сравнивать"};
// балл по словам и вакансии без оценки отдельно: их нельзя смешивать с оценками ИИ
const gkey = i => { if (i.score_src !== "ai") return "noai"; const c = vcls(i.verdict); return c === "no" || c === "sus" ? "bad" : c === "none" ? "noai" : c; };
function sortItems(r) {
  const byDate = (a, b) => (b.date + (b.published || "")).localeCompare(a.date + (a.published || ""));
  return r.sort(F.sort === "date" ? byDate : (a, b) => (b.starred - a.starred) || ((b.score_src === "ai") - (a.score_src === "ai")) || ((b.score ?? -1) - (a.score ?? -1)) || byDate(a, b));
}
function renderFeed(keepDetail) {
  if (!S.sum) return;
  feedControls();
  const base = feedBase(), r = sortItems(feedFiltered());
  const latestItems = S.items.filter(i => i.date === S.sum.latest && (!F.kind || i.kind === F.kind));
  const allItems = S.items.filter(i => !F.kind || i.kind === F.kind);
  $("#cNew").textContent = latestItems.length;
  $("#cAll").textContent = allItems.length;
  $("#cHidden").textContent = base.filter(i => i.hidden).length;
  const go = latestItems.filter(i => !i.hidden && isGo(i)).length;
  const latest = S.sum.latest;
  $("#pillNew").innerHTML = latest ? `${cap(dshort(latest))} <b class="num">${latestItems.length}</b> ${plural(latestItems.length, "новая", "новых", "новых")}` : "Пока пусто";
  $("#pillGo").innerHTML = `<b class="num">${go}</b> ${plural(go, "стоит", "стоят", "стоят")} откликнуться`;
  const nsrc = new Set(S.items.filter(i => i.date === latest).map(srcName)).size;
  $("#feedSub").textContent = latest ? `Собрано ${dlong(latest)} из ${nsrc} ${plural(nsrc, "источника", "источников", "источников")}` : "Вакансий пока нет";
  S.order = [];
  let html = "";
  if (!S.items.length) {
    html = `<div class="empty"><b>Вакансий пока нет</b>${S.sum.rules ? "" : "Сначала пройдите <a href=\"#onboarding\">настройку</a>, потом "}соберите их в терминале:<br><code>python3 scripts/fetch.py</code></div>`;
  } else if (!r.length) {
    html = `<div class="empty"><b>Ничего не найдено</b>Ослабьте фильтры или включите «Все».</div>`;
  }
  for (const [g, title] of GROUPS) {
    const xs = r.filter(i => gkey(i) === g);
    if (!xs.length) continue;
    const open = g !== "bad" || S.showBad || F.verdict === "bad" || xs.length + S.order.length <= 6 || !r.some(i => gkey(i) !== "bad");
    html += `<div class="grp">${title} <span>${xs.length}</span>${GROUP_HINT[g] ? `<small class="grp-h">${GROUP_HINT[g]}</small>` : ""}${g === "bad" && open && S.showBad && F.verdict !== "bad" ? `<button class="gbtn" data-bad>свернуть</button>` : ""}</div>`;
    if (open) { html += xs.map(card).join(""); S.order.push(...xs); }
    else html += `<button class="more" data-bad>Ещё ${xs.length} ${plural(xs.length, "вакансия", "вакансии", "вакансий")} с вердиктом «мимо» или «подозрительно»</button>`;
  }
  $("#vlist").innerHTML = html;
  if (!keepDetail || !S.sel) {
    const first = S.order.find(i => i.file === S.sel) || S.order[0];
    if (first && window.innerWidth > 760) openItem(first.file, {noScroll: true});
    else if (!first) { S.sel = null; $("#vdetail").innerHTML = ""; }
  } else if (S.sel && S.detail) {
    const i = S.items.find(x => x.file === S.sel);
    if (i) renderDetail(i, S.detail, true);
  }
}
function showFeed(arg) {
  if (arg) {
    const i = S.items.find(x => x.file === arg);
    if (i && F.new === "new" && i.date !== S.sum.latest) { F.new = "all"; F.date = ""; }
    if (i && F.kind && i.kind !== F.kind) F.kind = "";
    // вакансия из свёрнутой группы «мимо»: разворачиваем, чтобы карточка была видна и J/K шли от неё
    if (i && gkey(i) === "bad") S.showBad = true;
    if (i && i.hidden && !F.hidden) F.hidden = true;
    S.sel = arg;
    renderFeed(true);
    openItem(arg, {mobile: window.innerWidth <= 760});
    return;
  }
  renderFeed(!!S.sel);
}
function markSel() {
  $$("#vlist .vc").forEach(e => {
    const on = e.dataset.f === S.sel;
    e.classList.toggle("sel", on);
    if (on) { e.classList.add("seen"); e.classList.remove("unseen"); }
  });
}
async function openItem(file, opts = {}) {
  S.sel = file;
  const i = S.items.find(x => x.file === file);
  if (!i) { $("#vdetail").innerHTML = `<div class="empty">Вакансия не найдена</div>`; return; }
  if (!i.seen) { i.seen = true; api("/api/ui", {file, seen: true}).then(renderSide).catch(() => {}); }
  markSel();
  if (!opts.noScroll) { const el = $(`#vlist .vc[data-f="${CSS.escape(file)}"]`); if (el) el.scrollIntoView({block: "nearest"}); }
  if (opts.mobile) $("#feedWrap").classList.add("show-d");
  const want = "#feed/" + encodeURIComponent(file);
  if (S.screen === "feed" && location.hash !== want) history.replaceState(null, "", want);
  let d;
  try { d = await api("/api/item?file=" + encodeURIComponent(file)); } catch (e) { return fail(e); }
  if (S.sel !== file) return;
  S.detail = d;
  renderDetail(i, d);
}
function renderDetail(i, d, keepScroll) {
  const box = $("#vdetail"), scroll = box.scrollTop;
  const c = vcls(i.verdict), src = srcName(i), gen = S.sum.gen;
  const ljob = jobFor("letter", i.file), sjob = jobFor("score", i.file);
  const letterBtn = i.letters.length ? `<a class="btn primary" href="#letter/${encodeURIComponent(i.letters[0])}">${svg("pen")}Открыть письмо</a>`
    : ljob ? `<button class="btn primary" disabled><span class="spin"></span>Пишем письмо…</button>`
      : gen.mode === "none" ? `<button class="btn primary" data-a="tpl" title="Письмо из шаблона profile/letter-template.md и вашего профиля, без ИИ">${svg("pen")}Черновик по шаблону</button>`
      : `<button class="btn primary" data-a="write" title="${esc(gen.enabled ? engine() + " напишет черновик по правилам letter-writer" : gen.reason)}">${svg("pen")}Написать письмо</button>`;
  const statusSel = `<select class="input" data-a="status" style="height:34px"><option value="">${i.in_tracker ? "без статуса" : "статус: нет"}</option>${S.statuses.map(s => `<option ${s === i.status ? "selected" : ""}>${esc(s)}</option>`).join("")}${i.status && !S.statuses.includes(i.status) ? `<option selected>${esc(i.status)}</option>` : ""}</select>`;
  const metas = [
    salary(i.salary) && `<span class="meta">${svg("wallet")}<b>${esc(short(i.salary, 60))}</b></span>`,
    i.formats && i.formats !== "-" && `<span class="meta">${svg("brief")}${esc(short(i.formats, 60))}</span>`,
    i.city && i.city !== "-" && `<span class="meta">${svg("pin")}${esc(short(i.city, 50))}</span>`,
    `<span class="meta">${svg("globe")}${esc(srcLabel(src))}</span>`,
    `<span class="meta">${svg("clock")}${esc(when(i))}</span>`,
    i.experience && i.experience !== "-" && `<span class="meta">${svg("user")}${esc(short(i.experience, 50))}</span>`,
  ].filter(Boolean).join("");
  const words = i.score_src === "words", m = d.match || [], g = d.gaps || [];
  const why = d.why || (words ? `Оценки ИИ нет. Балл посчитан по словам: технологии из вашего профиля против текста вакансии. Совпало ${m.length}, не хватает ${g.length}.` : "Оценки пока нет.");
  const who = d.score_src === "ai" ? `${svg("spark")}Оценил ${esc(d.by || "Claude Code")}${d.rubric ? ", итог по рубрике " + esc(d.rubric.version) : ""} · ${esc(d.scores_file)}`
    : `${svg("type")}Посчитано по словам · навыков в профиле: ${d.skills.length}${d.skills.length ? "" : " (заполните profile/)"}`;
  const scoreBtn = d.score_src !== "ai" ? (sjob ? `<span class="muted" style="margin-left:auto;display:inline-flex;gap:6px;align-items:center"><span class="spin"></span>оцениваем…</span>`
    : `<button class="btn sm" data-a="score" style="margin-left:auto" title="${esc(gen.enabled ? engine() : gen.reason)}">${svg("spark")}Оценить через ${esc(aiVia())}</button>`) : "";
  let reqs = "";
  if (d.requirements && d.requirements.length) {
    reqs = `<div class="dsec"><div class="sect-t">Требования и ваше резюме</div><div class="reqs">${d.requirements.map(reqRow).join("")}</div></div>`;
  } else if (m.length || g.length) {
    reqs = `<div class="dsec"><div class="sect-t">Совпало и не хватает</div><div class="reqs">${m.map(x => `<div class="req"><span class="ri y">${svg("check")}</span><span>${esc(x)}</span><small>совпало</small></div>`).join("")}${g.map(x => `<div class="req nn"><span class="ri n">${svg("x")}</span><span>${esc(x)}</span><small>не хватает</small></div>`).join("")}</div></div>`;
  }
  const pr = d.pros.length || d.risks.length ? `<div class="dsec pr"><div><div class="sect-t">Плюсы</div><ul>${d.pros.map(x => `<li>${esc(x)}</li>`).join("") || `<li class="muted">не названы</li>`}</ul></div><div class="risk"><div class="sect-t">Риски</div><ul>${d.risks.map(x => `<li>${esc(x)}</li>`).join("") || `<li class="muted">не названы</li>`}</ul></div></div>` : "";
  const analysis = d.analysis ? `<div class="dsec"><details class="fold" ${reqs || pr ? "" : "open"}><summary><span class="sect-t">Разбор из оценки</span></summary><pre class="analysis" style="margin-top:10px">${esc(d.analysis)}</pre></details></div>` : "";
  const letters = d.letters.length ? `<div class="dsec"><div class="sect-t">Письма</div><div class="letters-mini">${d.letters.map(l => `<a href="#letter/${encodeURIComponent(l.rel)}">${svg("pen")}<span>${esc(l.name)}</span><span>${esc(l.rel.split("/")[1] || "")}</span></a>`).join("")}</div></div>` : "";
  const trk = `<div class="dsec"><div class="sect-t">Трекер</div><div class="trk">${statusSel}${vacApplied(i) ? `<span class="vd go">отклик ${dshort(i.applied_date)}</span>` : `<button class="btn good" data-a="applied">${svg("check")}Отметить отклик</button>`}${i.remind && i.status === "откликнулся" ? `<span class="remind ${i.remind <= todayISO() ? "hot" : ""}">${svg("bell")}${i.remind <= todayISO() ? "пора напомнить" : "напомнить " + dshort(i.remind)}</span>` : ""}</div>
    <textarea id="dNote" class="note-in" placeholder="Заметка: рекрутер, куда отправили, что спросить">${esc(i.notes)}</textarea><div class="hint" id="dNoteH">${i.in_tracker ? "Сохраняется в tracker.csv, когда уходите из поля." : "Строка в tracker.csv появится после смены статуса или заметки."}</div></div>`;
  box.innerHTML = `<button class="btn sm d-close" style="margin-bottom:10px">${svg("left")}Назад к ленте</button><div class="dcard">
   <div class="dhead">${ring(i.score, c, "lg", i.score_src)}
    <div style="flex:1;min-width:0"><div class="dtitle"><h2>${esc(i.title)}</h2><button class="star-b ${i.starred ? "on" : ""}" data-a="star" title="${i.starred ? "Убрать из избранного" : "В избранное: поднимается наверх ленты"}">${svg("star")}</button></div>
     <div class="co"><b style="color:var(--text);font-weight:600">${esc(i.company || "компания не указана")}</b><span class="vd ${c} ${words ? "words" : ""}">${esc(vtext(i))}</span>${i.kind === "заказ" ? `<span class="vd acc">заказ</span>` : ""}${confLabel(d.rubric)}</div>
     <div class="metas">${metas}</div>
    </div></div>
   ${rubricBlock(d.rubric, i.score)}
   <div class="dact">${letterBtn}${i.in_tracker ? "" : `<button class="btn" data-a="track">${svg("bookmark")}В трекер</button>`}<button class="btn" data-a="hide">${svg(i.hidden ? "eye" : "eyeoff")}${i.hidden ? "Вернуть" : "Скрыть"}</button><span class="sp"></span>${safeUrl(i.open.url) ? `<a class="btn ghost" href="${esc(safeUrl(i.open.url))}" target="_blank" rel="noopener noreferrer">${svg("ext")}Открыть на ${esc(srcOn(srcName(i.open)))}</a>` : ""}</div>
   ${copiesLine(i)}
   <div id="genHint"></div>
   ${i.company_applied ? `<div class="warnline">${svg("alert")}В эту компанию уже был отклик. Посмотрите на экране «Отклики».</div>` : ""}
   <div class="dsec"><div class="sect-t">Почему ${i.score != null ? fmt(i.score) : "без балла"}</div><p class="why">${esc(why)}</p><div class="who">${who}${scoreBtn}</div></div>
   ${reqs}${pr}${analysis}${letters}${trk}
   <div class="dsec"><details class="fold"><summary><span class="sect-t">Полный текст вакансии</span></summary><pre class="vtext">${esc(d.text)}</pre><div class="tmeta">${esc(i.file)}</div></details></div>
  </div>`;
  box.scrollTop = keepScroll ? scroll : 0;
  $(".d-close", box).onclick = () => $("#feedWrap").classList.remove("show-d");
  $$("[data-a]", box).forEach(b => {
    const a = b.dataset.a;
    if (a === "status") b.onchange = () => setItemStatus(i, {status: b.value});
    else b.onclick = () => itemAction(i, a);
  });
  const note = $("#dNote");
  note.onchange = () => setItemStatus(i, {notes: note.value}, true);
}
/* требование: галочка (есть), тильда (смежное, partial), крестик (нет); метка must/nice */
function reqRow(r) {
  const st = r.ok === false ? (r.partial ? "p" : "n") : "y";
  const icon = st === "y" ? "check" : st === "p" ? "half" : "x";
  const tip = st === "p" ? "Смежное: в резюме есть похожее" : st === "n" ? "Нет в резюме" : "Есть в резюме";
  const kind = r.kind ? `<em class="kind ${r.kind}" title="${r.kind === "must" ? "обязательно" : "будет плюсом"}">${r.kind}</em>` : "";
  return `<div class="req ${st === "y" ? "" : "nn"} ${st === "p" ? "pp" : ""}"><span class="ri ${st}" title="${tip}">${svg(icon)}</span><span>${kind}${esc(r.text)}</span><small>${esc(r.note)}</small></div>`;
}
const CONF = {"высокая": "hi", "средняя": "mid", "низкая": "low"};
function confLabel(rb) {
  if (!rb || !rb.confidence) return "";
  const k = CONF[rb.confidence.toLowerCase()] || "mid";
  return `<span class="conf ${k}" title="Уверенность в оценке: насколько полны данные вакансии">уверенность: ${esc(rb.confidence.toLowerCase())}</span>`;
}
/* полоски пяти осей рубрики: значение, вес, подсказка axes_why; потолок и «до 10 не хватает» */
function rubricBlock(rb, score) {
  if (!rb) return "";
  const rows = rb.axes.map(a => {
    const off = a.value == null || !a.weight;
    const lvl = a.value == null ? "" : a.value >= 8 ? "hi" : a.value >= 5 ? "mid" : "low";
    const tip = [a.why, a.note].filter(Boolean).join(". ");
    const sub = a.value == null ? a.note : a.why || a.note;
    return `<div class="ax ${off ? "off" : ""}" title="${esc(tip)}"><span class="al">${esc(a.label)}</span><span class="bar"><i class="${lvl}" style="width:${a.value == null ? 0 : a.value * 10}%"></i></span><b>${a.value == null ? "-" : a.value}</b><small>${a.weight ? "вес " + fmt(a.weight) : "вес 0"}</small>${sub ? `<span class="aw">${esc(sub)}</span>` : ""}</div>`;
  }).join("");
  const bad = (rb.flags || []).some(f => f === "stop" || f === "suspicious");
  const capLine = rb.capped && rb.cap_reason ? `<div class="hintbox ${bad && (rb.cap_by === "stop" || rb.cap_by === "suspicious") ? "bad" : "warn"} capline">${svg("alert")}<span><b>Ограничено:</b> ${esc(rb.cap_reason)}</span></div>` : "";
  /* флаги, которые итог не срезали или срезали слабее «навыки + 2»: видны отдельно */
  const fl = rb.flag_lines || [];
  const flagLine = fl.length ? `<div class="hintbox ${fl.some(f => f.flag === "stop" || f.flag === "suspicious") ? "bad" : "warn"} capline">${svg("alert")}<span><b>Флаги:</b> ${fl.map(f => `${esc(f.text)} (потолок ${f.cap})`).join("; ")}</span></div>` : "";
  const warns = rb.warnings && rb.warnings.length ? `<p class="rb-notes">${svg("alert")}В profile/rules.md, раздел «Веса оценки»: ${esc(rb.warnings.join("; "))}</p>` : "";
  const toTen = rb.to_ten && score < 10 ? `<p class="toten"><b>До 10 не хватает:</b> ${esc(rb.to_ten)}</p>` : "";
  const notes = rb.notes && rb.notes.length ? `<p class="rb-notes">${svg("alert")}Исправлено при подсчёте: ${esc(rb.notes.join("; "))}</p>` : "";
  const foot = `Средняя с весами ${fmt(rb.base)}${rb.capped ? `, потолок ${rb.cap}` : ""}, итог округлён вниз. Откликаться от ${fmt(rb.thresholds.go)}, можно от ${fmt(rb.thresholds.maybe)}${rb.weights_custom ? " (свои веса из profile/rules.md)" : ""}.`;
  return `<div class="dsec rb"><div class="sect-t">Из чего балл</div><div class="axes">${rows}</div>${capLine}${flagLine}${toTen}${notes}${warns}<div class="rb-foot">${foot}</div></div>`;
}
function genHint(reason) {
  const el = $("#genHint");
  if (el) el.innerHTML = `<div class="hintbox warn" style="margin:12px 24px 0">${svg("alert")}<span>${esc(reason)}</span></div>`;
}
async function itemAction(i, a) {
  try {
    if (a === "write" || a === "score") {
      if (!S.sum.gen.enabled) { genHint(S.sum.gen.reason); return toast(S.sum.gen.reason, 5000); }
      await runJob(a === "write" ? {action: "letter", file: i.file} : {action: "score", file: i.file});
      if (S.detail) renderDetail(i, S.detail, true);
    } else if (a === "tpl") await tplLetter(i.file);
    else if (a === "track") await setItemStatus(i, {status: "к отклику"});
    else if (a === "applied") await setItemStatus(i, {status: "откликнулся"});
    else if (a === "hide" || a === "star") {
      const key = a === "hide" ? "hidden" : "starred";
      i[key] = !i[key];
      await api("/api/ui", {file: i.file, [key]: i[key]});
      if (a === "hide") toast(i.hidden ? "Скрыли. Вернуть можно фильтром «Скрытые»" : "Вернули в ленту");
      renderFeed(true);
      renderSide();
    }
  } catch (e) { fail(e); }
}
async function setItemStatus(i, body, quiet) {
  try {
    const row = await api("/api/status", {url: i.open.url, letters: i.letters, title: i.title, company: i.company, source: i.open.source, ...body});
    if (row && Object.keys(row).length) {
      i.status = row["статус"] || ""; i.remind = row["напомнить"] || ""; i.notes = row["заметки"] || "";
      i.applied_date = vacApplied(i) ? row["дата"] || "" : ""; i.in_tracker = true;
    }
    if (body.status === "откликнулся") toast(`Отметили отклик. Напомним ${dshort(i.remind)}, если не ответят`);
    else if (body.status) toast(body.status ? `Статус: ${body.status}` : "Статус снят");
    else if (!quiet || body.notes !== undefined) toast("Заметка сохранена");
    renderFeed(true);
    loadApps().then(renderSide).catch(() => {});
  } catch (e) { fail(e); }
}

/* ================= ПИСЬМА: список ================= */
const LDEF = {q: "", group: "", kind: ""};
let LF = {...LDEF};
try { LF = {...LDEF, ...JSON.parse(localStorage.pr_letters || "{}")}; } catch (e) { /* ничего */ }
function renderLetters() {
  $("#lQ").value = LF.q; $("#lKind").value = LF.kind; fit($("#lKind"));
  $$("#lGroup button").forEach(b => b.classList.toggle("on", b.dataset.v === LF.group));
  const all = S.apps.filter(a => a.letters.length);
  const q = LF.q.toLowerCase().trim();
  const r = all.filter(a => {
    const g = grp(a);
    if (LF.kind && a.kind !== LF.kind) return false;
    if (LF.group === "todo" && g !== "todo") return false;
    if (LF.group === "applied" && !["wait", "remind", "active"].includes(g)) return false;
    if (LF.group === "closed" && g !== "closed") return false;
    return !q || `${a.title} ${a.company} ${a.summary} ${a.notes} ${a.source} ${a.status} ${a.letters.join(" ")}`.toLowerCase().includes(q);
  });
  const todo = all.filter(a => grp(a) === "todo").length;
  const nl = all.reduce((n, a) => n + a.letters.length, 0);
  $("#lettersSub").textContent = `${nl} ${plural(nl, "письмо", "письма", "писем")} · ${todo} ${plural(todo, "ждёт", "ждут", "ждут")} отклика`;
  const by = {};
  r.forEach(a => { const d = a.letter_date || a.date || "без даты"; (by[d] = by[d] || []).push(a); });
  const days = Object.keys(by).sort().reverse();
  $("#lettersBody").innerHTML = days.map(d => `<div class="lday">${isDay(d) ? dlong(d) + (dshort(d) === "сегодня" || dshort(d) === "вчера" ? ", " + dshort(d) : "") : esc(d)} <span>${by[d].length}</span></div><div class="lgrid2">${by[d].map(letterCard).join("")}</div>`).join("")
    || `<div class="empty"><b>Писем пока нет</b>Откройте вакансию в ленте и нажмите «Написать письмо», или попросите Claude Code: «прогони вакансии».</div>`;
}
function factsMini(f) {
  if (!f) return `<span class="fcmini">${svg("shield")}проверка не запускалась</span>`;
  return `<span class="fcmini">${svg("shield")}<span class="ok">${f.confirmed} подтверждено</span>${f.unconfirmed ? `<span class="w">${f.unconfirmed} под вопросом</span>` : ""}</span>`;
}
function letterCard(a) {
  const n = a.letters.length;
  return `<a class="lc" href="#letter/${encodeURIComponent(a.letters[0])}"><div class="top"><div><small class="co">${esc(a.company || srcLabel(a.source) || "компания не указана")}</small><b class="t">${esc(a.title || "без названия")}</b></div>${a.score != null ? ring(a.score, vcls(a.verdict), "sm", a.score_src) : ""}</div>
   ${a.summary && !a.company ? `<div class="sum">${esc(a.summary)}</div>` : ""}
   <div class="bot">${grpVd(a)}${a.kind === "заказ" ? `<span class="vd acc">заказ</span>` : ""}${n > 1 ? `<span class="tag plain">${n} ${plural(n, "вариант", "варианта", "вариантов")}</span>` : ""}<span class="sp"></span>${factsMini(a.facts)}</div></a>`;
}

/* ================= ПИСЬМО ================= */
const STYLE = [
  [/[—–]/g, "длинное тире"],
  [/→|->/g, "стрелка"],
  [/\*\*|`|^#{1,6}\s/gm, "разметка"],
  [/не просто/gi, "«не просто X, а Y»"],
  [/ключев[а-яё]*/gi, "«ключевой»"],
  [/уникальн[а-яё]*/gi, "«уникальный»"],
  [/с радостью/gi, "«с радостью»"],
  [/идеально подхож[а-яё]*/gi, "«идеально подхожу»"],
  [/в рамках/gi, "«в рамках»"],
  [/(?<![а-яё])данн(?:ый|ая|ое|ую|ого|ой|ом|ым)(?![а-яё])/gi, "«данный»"],
];
function styleIssues(text) {
  const out = [];
  for (const [rx, label] of STYLE) {
    rx.lastIndex = 0;
    let m;
    while ((m = rx.exec(text))) { out.push({s: m.index, e: m.index + m[0].length, label}); if (!m[0].length) rx.lastIndex++; }
  }
  return out;
}
const escRe = s => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
function findClaim(text, claim) {
  const words = String(claim || "").trim().replace(/[.!?,;:]+$/, "").split(/\s+/).filter(Boolean).map(escRe);
  if (!words.length) return null;
  try { return new RegExp(words.join("\\s+"), "i").exec(text); } catch (e) { return null; }
}
function claimMarks(text, facts) {
  const marks = [];
  ((facts && facts.claims) || []).forEach((c, k) => {
    if (!c || c.status === "removed") return;
    const m = findClaim(text, c.text);
    if (!m) return;
    const e = m.index + m[0].length;
    // номер сноски ставим после знака препинания, которым кончается утверждение, а не поверх него
    const tail = /^[.,:;!?…»")]*/.exec(text.slice(e))[0].length;
    marks.push({s: m.index, e, at: e + tail, cls: "cl" + (c.status === "unconfirmed" ? " w" : "") + (S.hl === k ? " hl" : ""), sup: k + 1, w: c.status === "unconfirmed"});
  });
  return marks;
}
function paint(text, marks) {
  const cuts = new Set([0, text.length]);
  marks.forEach(m => { cuts.add(m.s); cuts.add(m.e); if (m.sup) cuts.add(m.at); });
  const pts = [...cuts].sort((a, b) => a - b);
  let html = "";
  for (let n = 0; n < pts.length - 1; n++) {
    const a = pts[n], b = pts[n + 1];
    const act = marks.filter(m => m.s <= a && m.e >= b);
    let seg = esc(text.slice(a, b));
    if (act.length) seg = `<mark class="${act.map(m => m.cls).join(" ")}">${seg}</mark>`;
    seg += marks.filter(m => m.sup && m.at === b).map(m => `<sup class="fn ${m.w ? "w" : ""}">${m.sup}</sup>`).join("");
    html += seg;
  }
  return html + "\n ";
}
async function openLetter(path) {
  if (S.letter && S.letter.path === path && S.dirty) { renderLetter(); return; }
  $("#letterBody").innerHTML = `<div class="empty">Загружаем письмо…</div>`;
  try { S.letter = await api("/api/letter?path=" + encodeURIComponent(path)); } catch (e) {
    $("#letterBody").innerHTML = `<div class="empty"><b>Письмо не найдено</b>${esc(e.message)}<br><a href="#letters">К списку писем</a></div>`;
    $("#letterPill").innerHTML = "";
    return;
  }
  S.text = S.letter.text; S.dirty = false; S.hl = -1;
  renderLetter();
}
function renderLetter() {
  const d = S.letter, a = d.app || {}, gen = S.sum.gen;
  const aurl = safeUrl(a.url);
  $("#letterPill").innerHTML = a.title ? `<span class="vac-pill" id="vacPill" title="${a.file ? "Открыть вакансию в ленте" : aurl ? "Открыть вакансию на сайте" : ""}">${ring(a.score, vcls(a.verdict), "sm", a.score_src)}<span><b>${esc(a.title)}</b> <span class="muted">· ${esc([a.company, srcLabel(a.source)].filter(Boolean).join(" · "))}</span></span></span>` : "";
  const vp = $("#vacPill");
  if (vp) vp.onclick = () => { if (a.file) location.hash = "#feed/" + a.file; else if (aurl) window.open(aurl, "_blank", "noopener,noreferrer"); };
  const vs = d.variants, k = Math.max(0, vs.findIndex(v => v.path === d.path));
  const seg = vs.length > 1 ? `<div class="seg" id="varSeg">${vs.map(v => `<button data-p="${esc(v.path)}" class="${v.path === d.path ? "on" : ""}">${esc(v.label)}</button>`).join("")}</div>` : `<span class="muted" style="font-size:13px">${esc(vs[0].label)}</span>`;
  const ljob = a.file && jobFor("letter", a.file);
  const tplMode = gen.mode === "none";
  const regen = a.file ? (ljob ? `<button class="btn sm" disabled><span class="spin"></span>Пишем…</button>`
    : tplMode ? `<button class="btn sm" id="regen" title="Ещё один черновик из шаблона, этот останется">${svg("refresh")}Ещё вариант по шаблону</button>`
      : `<button class="btn sm" id="regen" title="${esc(gen.enabled ? engine() + " напишет новый вариант, этот останется" : gen.reason)}">${svg("refresh")}Новый вариант</button>`) : "";
  const applied = isApplied(a);
  $("#letterBody").innerHTML = `<div class="lcol"><div class="card">
     <div class="ltool">${seg}<span class="sp"></span>${regen}</div>
     ${tplNote(d)}
     <div class="ed" id="ed"><div class="bd" id="bd"></div><textarea id="ta" spellcheck="false" ${d.editable ? "" : "readonly"}></textarea></div>
     <div class="lcheck" id="lcheck"></div>
     <div class="lfoot">
      <div class="info">${vs.length > 1 ? `<span class="ver"><button id="vPrev" title="Предыдущий вариант">${svg("left")}</button>вариант ${k + 1} из ${vs.length}<button id="vNext" title="Следующий вариант">${svg("right")}</button></span>` : ""}<span id="dirty"></span></div>
      <span class="sp"></span>
      <button class="btn" id="saveB" ${d.editable ? "" : `disabled title="Письма вне letters/&lt;дата&gt;/ только для чтения"`}>${svg("save")}Сохранить</button>
      <button class="btn" id="copyB">${svg("copy")}Скопировать</button>
      ${applied ? `<span class="vd go">${a.status === "откликнулся" ? "отклик" : esc(a.status)} ${dshort(a.date)}</span>` : `<button class="btn primary" id="sentB">${svg("send")}Отметить отклик</button>`}
     </div>
     <div class="lpath" title="${esc(d.abs)}">${esc(d.path)}${d.editable ? "" : " · только чтение"}</div>
    </div>
    ${aurl || a.notes ? `<div class="card" style="margin-top:16px"><div class="card-h"><h3>Отклик</h3><div class="r">${grpVd(a)}</div></div><div class="card-b">
      ${aurl ? `<div class="kv"><span class="k">Вакансия</span><span class="v"><a href="${esc(aurl)}" target="_blank" rel="noopener noreferrer">${esc(short(aurl, 70))}</a></span></div>` : ""}
      ${a.remind ? `<div class="kv"><span class="k">Напомнить</span><span class="v">${dlong(a.remind)}</span></div>` : ""}
      ${a.notes ? `<div class="kv"><span class="k">Заметка</span><span class="v">${esc(a.notes)}</span></div>` : ""}
    </div></div>` : ""}
   </div>
   <div class="lcol">${factsCard(d)}</div>`;
  const ta = $("#ta");
  ta.value = S.text;
  paintLetter();
  ta.oninput = () => { S.text = ta.value; S.dirty = S.text !== S.letter.text; paintLetter(); };
  $("#saveB").onclick = saveLetter;
  $("#copyB").onclick = async () => { toast(await copyText(S.text) ? "Письмо скопировано" : "Не удалось скопировать"); };
  if ($("#sentB")) $("#sentB").onclick = markSent;
  if ($("#regen")) $("#regen").onclick = () => {
    if (tplMode) return tplLetter(a.file).catch(fail);
    if (!gen.enabled) return toast(gen.reason, 5000);
    runJob({action: "letter", file: a.file}).then(renderLetter);
  };
  $$("#varSeg button").forEach(b => b.onclick = () => { location.hash = "#letter/" + b.dataset.p; });
  if ($("#vPrev")) $("#vPrev").onclick = () => { location.hash = "#letter/" + vs[(k - 1 + vs.length) % vs.length].path; };
  if ($("#vNext")) $("#vNext").onclick = () => { location.hash = "#letter/" + vs[(k + 1) % vs.length].path; };
  bindFacts();
}
function paintLetter() {
  const text = S.text, issues = styleIssues(text);
  const marks = claimMarks(text, S.letter.facts).concat(issues.map(x => ({s: x.s, e: x.e, cls: "sty"})));
  $("#bd").innerHTML = paint(text, marks);
  const words = (text.match(/[A-Za-zА-Яа-яЁё0-9]+/g) || []).length;
  $("#dirty").innerHTML = S.dirty ? `<span class="dirty-dot"></span> не сохранено` : "";
  $("#saveB").classList.toggle("primary", S.dirty);
  const by = {};
  issues.forEach(x => { (by[x.label] = by[x.label] || []).push(x); });
  const has = l => !!by[l];
  const okOr = (cond, ok) => cond ? "" : `<span class="ok">${svg("check")}${ok}</span>`;
  const bad = Object.entries(by).map(([l, xs]) => `<span class="bad" data-s="${xs[0].s}" data-e="${xs[0].e}" title="Показать в тексте">${svg("alert")}${esc(l)}${xs.length > 1 ? " × " + xs.length : ""}</span>`).join("");
  const stamp = Object.keys(by).some(l => l.startsWith("«"));
  $("#lcheck").innerHTML = bad + okOr(has("длинное тире"), "без длинных тире") + okOr(has("стрелка"), "без стрелок") + okOr(stamp, "без штампов") + okOr(has("разметка"), "без разметки")
    + `<span class="cnt">${text.replace(/\s+/g, " ").trim().length} знаков · ${words} ${plural(words, "слово", "слова", "слов")}</span>`;
  $$("#lcheck .bad").forEach(b => b.onclick = () => selectRange(+b.dataset.s, +b.dataset.e));
}
function selectRange(s, e) {
  const ta = $("#ta");
  ta.focus();
  ta.setSelectionRange(s, e);
  const ed = $("#ed"), line = ta.value.slice(0, s).split("\n").length;
  ed.closest(".lcol").scrollTop = Math.max(0, ed.offsetTop + line * 24 - 160);
}
// сохраняем с mtime, который пришёл при открытии: если письмо поменяли на диске (проверка фактов,
// другая вкладка), сервер ответит 409 и мы спросим, перезаписывать ли
async function putLetter(text, force) {
  const r = await api("/api/letter", {path: S.letter.path, text, mtime: S.letter.mtime, force: !!force});
  S.letter.mtime = r.mtime; S.letter.text = text;
  return r;
}
async function saveLetter() {
  if (!S.letter.editable) return false;
  try {
    try { await putLetter(S.text); } catch (e) {
      if (!e.conflict) throw e;
      if (!confirm("Письмо изменилось на диске после того, как вы его открыли (например, его поправила проверка фактов).\n\nOK: перезаписать вашим текстом.\nОтмена: оставить как есть, ваш текст можно скопировать и открыть письмо заново.")) return false;
      await putLetter(S.text, true);
    }
    S.dirty = false;
    paintLetter();
    toast("Сохранено в " + S.letter.path);
    return true;
  } catch (e) { fail(e); return false; }
}
async function markSent() {
  const a = S.letter.app || {};
  const letters = S.letter.variants.map(v => v.path).filter(p => /^letters\/\S+\.txt$/.test(p));
  try {
    if (S.dirty && !(await saveLetter())) return;
    const row = await api("/api/status", {url: a.url || "", letters, rowkey: a.rowkey || "", title: a.title || "", company: a.company || "", source: a.source || "", date: a.date || "", status: "откликнулся"});
    toast(`Отметили отклик. Напомним ${dshort(row["напомнить"] || "")}, если не ответят`, 3500);
    await loadApps();
    renderSide();
    S.letter = await api("/api/letter?path=" + encodeURIComponent(S.letter.path));
    renderLetter();
  } catch (e) { fail(e); }
}
function factsCard(d) {
  const gen = S.sum.gen, f = d.facts, fjob = jobFor("factcheck", d.path), ro = !d.editable;
  // образцы вне letters/<дата>/ только читаем: ни проверки, ни правок из панели
  const runBtn = label => ro ? "" : fjob ? `<button class="btn sm" disabled><span class="spin"></span>Проверяем…</button>` : `<button class="btn sm" id="fcRun" title="${esc(gen.enabled ? engine() + " проверит письмо по правилам fact-checker" : gen.reason)}">${svg("shield")}${label}</button>`;
  if (!f || !Array.isArray(f.claims)) {
    return `<div class="card"><div class="card-h"><h3>Проверка фактов</h3><div class="r"><span class="vd no">не запускалась</span></div></div>
      <div class="fc-none">Проверка не запускалась. ${ro ? "Это образец только для чтения, его не проверяем." : `Агент fact-checker сверит каждое утверждение письма с резюме, уберёт выдумки и запишет результат в <code>${esc(d.facts_file)}</code>.<br>${runBtn("Запустить проверку")}
      ${gen.enabled ? "" : `<div class="hintbox">${svg("alert")}<span>${esc(gen.reason)}</span></div>`}`}</div></div>`;
  }
  const claims = f.claims.map((c, k) => ({...(c || {}), k}));
  const un = claims.filter(c => c.status === "unconfirmed"), ok = claims.filter(c => c.status === "confirmed"), rm = claims.filter(c => c.status === "removed");
  const total = un.length + ok.length;
  const inText = c => !!findClaim(S.text, c.text);
  const q = c => c.quote || c.source ? `<div class="q">${c.quote ? "«" + esc(c.quote) + "»" : ""}<small>${esc(c.source || "")}</small></div>` : "";
  const item = c => {
    if (c.status === "unconfirmed") {
      return `<div class="fci w" data-k="${c.k}"><div class="c"><span class="n">${c.k + 1}</span><span>${esc(c.text)}</span></div>
        <div class="warn">${svg("alert")}<span>${c.note && /цитата не найдена/.test(c.note) ? "Модель сослалась на резюме, но цитаты там нет." : "Не нашёл в резюме."} Уберите из письма или подтвердите, если это правда.${inText(c) ? "" : " Фразы уже нет в тексте."}</span></div>
        ${q(c)}${ro ? "" : `<div class="acts"><button class="btn sm" data-rm="${c.k}">${svg("x")}Убрать из письма</button><button class="btn sm" data-ok="${c.k}">${svg("check")}Это правда</button></div>`}</div>`;
    }
    if (c.status === "removed") return `<div class="fci rm" data-k="${c.k}"><div class="c"><span class="n">${c.k + 1}</span><span>${esc(c.text)}</span></div><div class="ftag">убрано при проверке</div></div>`;
    return `<div class="fci" data-k="${c.k}"><div class="c"><span class="n">${c.k + 1}</span><span>${esc(c.text)}</span><span class="ok-l">${svg("check")}${c.by_owner ? "подтвердили вы" : "в резюме"}</span></div>${q(c)}${inText(c) ? "" : `<div class="ftag">фразы нет в тексте</div>`}</div>`;
  };
  return `<div class="card"><div class="card-h"><h3>Проверка фактов</h3><div class="r">${un.length ? `<span class="vd ok">${un.length} ${plural(un.length, "вопрос", "вопроса", "вопросов")}</span>` : `<span class="vd go">всё сходится</span>`}</div></div>
    <div class="fc-sum"><div style="font-size:13px"><b class="num">${ok.length} из ${total}</b> <span class="muted">подтверждены резюме</span></div><div class="fc-bar">${claims.filter(c => c.status !== "removed").map(c => `<i class="${c.status === "unconfirmed" ? "w" : ""}" style="flex:1"></i>`).join("")}</div></div>
    <div class="fcl">
     ${un.length ? `<div class="fc-g">Нужно решить</div>${un.map(item).join("")}` : ""}
     ${ok.length ? `<div class="fc-g">Подтверждено резюме</div>${ok.map(item).join("")}` : ""}
     ${rm.length ? `<div class="fc-g">Убрано проверкой</div>${rm.map(item).join("")}` : ""}
     ${claims.length ? "" : `<div class="fc-none">В письме нет утверждений об опыте.</div>`}
     ${Array.isArray(f.style) && f.style.length ? `<div class="fc-g">Стиль (проверил код)</div><div class="hintbox warn" style="margin:0 0 8px">${svg("alert")}<span>${f.style.map(esc).join("; ")}</span></div>` : ""}
    </div>
    <div class="fc-foot"><span title="${esc(d.facts_file)}">${f.checked ? "Проверено " + dlong(f.checked) : "Результат проверки"}${f.by ? " · " + esc(f.by) : ""}</span><span class="sp"></span>${runBtn("Проверить заново")}</div></div>`;
}
function bindFacts() {
  const gen = S.sum.gen;
  if ($("#fcRun")) $("#fcRun").onclick = async () => {
    if (!gen.enabled) return toast(gen.reason, 5000);
    if (S.dirty && !(await saveLetter())) return;
    await runJob({action: "factcheck", file: S.letter.path});
    renderLetter();
  };
  $$(".fci[data-k]").forEach(el => {
    const k = +el.dataset.k;
    el.onmouseenter = () => { S.hl = k; paintLetter(); };
    el.onmouseleave = () => { S.hl = -1; paintLetter(); };
    el.onclick = e => {
      if (e.target.closest("button")) return;
      const m = findClaim(S.text, S.letter.facts.claims[k].text);
      if (m) selectRange(m.index, m.index + m[0].length);
    };
  });
  $$("[data-rm]").forEach(b => b.onclick = () => removeClaim(+b.dataset.rm));
  $$("[data-ok]").forEach(b => b.onclick = () => confirmClaim(+b.dataset.ok));
}
function sentenceBounds(t, s, e) {
  let a = s;
  while (a > 0 && !/[.!?\n]/.test(t[a - 1])) a--;
  while (a < s && t[a] === " ") a++;
  let b = e;
  while (b < t.length && !/[.!?\n]/.test(t[b])) b++;
  if (b < t.length && /[.!?]/.test(t[b])) b++;
  while (b < t.length && t[b] === " ") b++;
  return [a, b];
}
async function removeClaim(k) {
  const c = S.letter.facts.claims[k], m = findClaim(S.text, c.text);
  try {
    if (m) {
      const [a, b] = sentenceBounds(S.text, m.index, m.index + m[0].length);
      const text = (S.text.slice(0, a) + S.text.slice(b)).replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n").replace(/ {2,}/g, " ");
      if (!S.letter.editable) return;
      if (S.dirty) {
        // есть несохранённые правки: убираем фразу из текста в редакторе, сохранить можно кнопкой
        S.text = text;
      } else {
        await putLetter(text);
        S.text = text;
      }
    }
    S.letter.facts = await api("/api/facts", {path: S.letter.path, index: k, status: "removed"});
    S.hl = -1;
    renderLetter();
    toast(m ? (S.dirty ? "Убрали из текста. Не забудьте сохранить" : "Убрали из письма и сохранили") : "Фразы уже не было в тексте, отметили как убранную");
    loadApps().catch(() => {});
  } catch (e) { fail(e); }
}
async function confirmClaim(k) {
  try {
    S.letter.facts = await api("/api/facts", {path: S.letter.path, index: k, status: "confirmed"});
    renderLetter();
    toast("Отметили. Чтобы агенты знали этот факт, допишите его в profile/resume-short.md", 5000);
    loadApps().catch(() => {});
  } catch (e) { fail(e); }
}

/* ================= ОТКЛИКИ ================= */
const TDEF = {q: "", kind: "вакансия"};
let TF = {...TDEF};
try { TF = {...TDEF, ...JSON.parse(localStorage.pr_tracker || "{}")}; } catch (e) { /* ничего */ }
const COLS = [["todo", "Письмо готово", "acc"], ["wait", "Ждём ответа", "mid"], ["active", "В работе", ""], ["closed", "Закрыто", "no"]];
const DROP = {todo: "к отклику", wait: "откликнулся", active: "ответили", closed: "отказ"};
const colOf = a => { const g = grp(a); return g === "remind" ? "wait" : g; };
function renderTracker() {
  $("#tQ").value = TF.q; $("#tKind").value = TF.kind; fit($("#tKind"));
  const q = TF.q.toLowerCase().trim();
  const base = S.apps.filter(a => !TF.kind || a.kind === TF.kind);
  const r = base.filter(a => !q || `${a.title} ${a.company} ${a.summary} ${a.notes} ${a.source} ${a.status}`.toLowerCase().includes(q));
  renderStats(base);
  const byDate = (x, y) => (y.date || "").localeCompare(x.date || "");
  $("#board").innerHTML = COLS.map(([col, title, dot]) => {
    let xs = r.filter(a => colOf(a) === col).sort(byDate);
    if (col === "wait") xs = xs.sort((x, y) => (grp(y) === "remind") - (grp(x) === "remind") || (x.remind || "").localeCompare(y.remind || ""));
    return `<div class="col" data-col="${col}"><div class="col-h"><span class="dot ${dot}"></span>${title}<span class="cn">${xs.length}</span></div>
      <div class="col-b">${xs.map(tcard).join("") || `<div class="col-empty">Перетащите карточку сюда</div>`}</div></div>`;
  }).join("");
  bindBoard();
}
function tcard(a) {
  const g = grp(a), today = todayISO();
  const line = g === "todo" ? `${svg("pen")}${a.letters.length ? "Письмо " + dshort(a.letter_date || a.date) + " · отклика ещё не было" : "Добавлено " + dshort(a.date)}`
    : g === "closed" ? `${svg("cal")}${esc(cap((a.status || "").split(/[:;,(]/)[0]))} ${dshort(a.answer || a.date)}`
      : `${svg("cal")}Отклик ${dshort(a.date)}${g === "active" && a.answer ? " · ответили " + dshort(a.answer) : a.source ? " · " + esc(srcLabel(a.source)) : ""}`;
  let chip = "";
  if (g === "remind") chip = `<span class="remind hot" title="Ответа нет 5 рабочих дней, напоминание стоит с ${dlong(a.remind)}">${svg("bell")}Ответа нет 5 рабочих дней · пора напомнить</span>`;
  else if (g === "wait" && a.remind) chip = `<span class="remind">${svg("bell")}напомнить ${dshort(a.remind)}</span>`;
  else if (a.interview) chip = `<span class="remind">${svg("clock")}${esc(a.interview)}</span>`;
  const opts = statusOpts(a);
  return `<div class="tc ${g === "remind" ? "hot" : ""} ${APP_OPEN === a.id ? "sel" : ""}" draggable="true" tabindex="0" data-id="${esc(a.id)}" title="Открыть карточку отклика">
    <div class="tt"><div><small class="co">${esc(a.company || a.source || "компания не указана")}</small><b>${esc(a.title || "без названия")}</b></div>${a.score != null ? ring(a.score, vcls(a.verdict), "sm", a.score_src) : ""}</div>
    <div class="tm">${line}</div>
    <div class="tf"><select class="sel-mini" data-st title="Статус в tracker.csv">${opts}</select>${chip}<span class="links">${a.letters.length ? `<a href="#letter/${encodeURIComponent(a.letters[0])}">Письмо</a>` : ""}${safeUrl(a.url) ? `<a href="${esc(safeUrl(a.url))}" target="_blank" rel="noopener noreferrer">Вакансия</a>` : ""}</span></div>
    <div class="note ${a.notes ? "" : "empty-n"}" data-note title="Нажмите, чтобы изменить">${a.notes ? esc(a.notes) : "добавить заметку"}</div>
  </div>`;
}
function statusOpts(a) {
  return `<option value="" ${a.status ? "" : "selected"}>${a.in_tracker ? "без статуса" : "нет в трекере"}</option>` + S.statuses.map(s => `<option ${s === a.status ? "selected" : ""}>${esc(s)}</option>`).join("") + (a.status && !S.statuses.includes(a.status) ? `<option selected>${esc(short(a.status, 40))}</option>` : "");
}
function renderStats(base) {
  const today = todayISO();
  const applied = base.filter(isApplied);
  const days = [...Array(7)].map((_, n) => dayISO(n - 6));
  const perDay = days.map(d => applied.filter(a => (a.date || "").slice(0, 10) === d).length);
  const week = perDay.reduce((x, y) => x + y, 0);
  const prev = applied.filter(a => a.date >= dayISO(-13) && a.date < dayISO(-6)).length;
  const max = Math.max(1, ...perDay);
  const answered = applied.filter(a => a.answer || grp(a) === "active");
  const conv = applied.length ? Math.round(answered.length / applied.length * 100) : 0;
  const tests = base.filter(a => /^(тестовое|интервью)/i.test(a.status || ""));
  const next = tests.map(a => a.interview).filter(Boolean)[0];
  const rem = base.filter(a => grp(a) === "wait" || grp(a) === "remind").filter(a => a.remind).sort((x, y) => x.remind.localeCompare(y.remind)).slice(0, 3);
  const delta = week - prev;
  $("#tStats").innerHTML = `
   <div class="tile"><div class="tl">Откликов за 7 дней</div><div style="display:flex;align-items:flex-end;gap:10px"><div class="tv">${week}</div>
     <div class="spark" title="Отклики по дням">${perDay.map((n, k) => `<i class="${n ? "" : "z"}" style="height:${n ? Math.max(18, n / max * 100) : 10}%" title="${dlong(days[k])}: ${n}"></i>`).join("")}</div></div>
     <div class="td ${delta > 0 ? "up" : ""}">${delta > 0 ? `на ${delta} больше, чем неделей раньше` : delta < 0 ? `на ${-delta} меньше, чем неделей раньше` : `всего откликов: ${applied.length}`}</div></div>
   <div class="tile"><div class="tl">Ответили</div><div class="tv">${answered.length}<small>из ${applied.length}</small></div><div class="td">конверсия в ответ ${conv}%</div></div>
   <div class="tile"><div class="tl">Тестовые и интервью</div><div class="tv">${tests.length}</div><div class="td">${next ? "ближайшее: " + esc(next) : tests.length ? esc(tests.map(a => a.company).filter(Boolean).slice(0, 2).join(", ")) : "пока нет"}</div></div>
   <div class="tile"><div class="tl">${svg("bell")}Ближайшие напоминания</div><div class="rem">${rem.map(a => `<a href="#tracker" data-find="${esc(a.id)}"><span class="dot ${a.remind <= today ? "sus" : "mid"}"></span>${esc(short(a.company || a.title, 34))}<span class="${a.remind <= today ? "hot" : ""}">${a.remind <= today ? "пора напомнить" : "напомнить " + dshort(a.remind)}</span></a>`).join("") || `<span class="muted" style="font-size:13px">Напоминаний нет</span>`}</div></div>`;
  $$("#tStats [data-find]").forEach(x => x.onclick = e => {
    e.preventDefault();
    const el = $(`.tc[data-id="${CSS.escape(x.dataset.find)}"]`);
    if (el) el.scrollIntoView({block: "center", behavior: "smooth"});
    showApp(x.dataset.find);
  });
}
/* добавить отклик вручную: строка в tracker.csv через тот же /api/status */
function addForm() {
  const box = $("#addBox");
  if (!box.hidden) { box.hidden = true; return; }
  box.hidden = false;
  box.innerHTML = `<div class="addf"><input class="input" id="aCo" placeholder="Компания"><input class="input" id="aRole" placeholder="Должность"><input class="input" id="aUrl" placeholder="Ссылка (необязательно)">
    <select class="input" id="aSt">${S.statuses.filter(x => x !== "не интересно").map(x => `<option ${x === "откликнулся" ? "selected" : ""}>${esc(x)}</option>`).join("")}</select>
    <button class="btn primary" id="aSave">${svg("plus")}Добавить</button><button class="btn ghost" id="aCancel">Отмена</button></div>
    <div class="hint">Для откликов мимо ленты: письмо в личку, вакансия из чата. Строка появится в tracker.csv.</div>`;
  $("#aCo").focus();
  $("#aCancel").onclick = () => { box.hidden = true; };
  $("#aSave").onclick = async () => {
    const company = $("#aCo").value.trim(), title = $("#aRole").value.trim(), url = $("#aUrl").value.trim();
    if (!company && !title) return toast("Укажите компанию или должность", 4000);
    if (url && !safeUrl(url)) return toast("Ссылка должна начинаться с http:// или https://", 4000);
    if (S.apps.some(a => a.in_tracker && a.rowkey === company + "|" + title)) return toast("Такая строка уже есть в трекере", 4000);
    try {
      await api("/api/status", {company, title, url, rowkey: company + "|" + title, source: "вручную", status: $("#aSt").value});
      box.hidden = true;
      await loadApps(); renderSide(); renderTracker();
      toast("Добавили в tracker.csv");
    } catch (e) { fail(e); }
  };
  box.onkeydown = e => { if (e.key === "Enter" && e.target.tagName === "INPUT") $("#aSave").click(); if (e.key === "Escape") box.hidden = true; };
}
async function setApp(a, body) {
  try {
    await api("/api/status", {url: a.url, letters: a.letters, rowkey: a.rowkey, title: a.title, company: a.company, source: a.source, date: a.date, ...body});
    await loadApps();
    renderSide();
    if (S.screen === "tracker") { renderTracker(); if (APP_OPEN) openApp(APP_OPEN); }
    if (body.status !== undefined) toast(body.status ? "Статус: " + body.status : "Статус снят");
    loadItems().catch(() => {});
  } catch (e) { fail(e); }
}
function bindBoard() {
  const byId = id => S.apps.find(a => a.id === id);
  $$("#board .tc").forEach(el => {
    const a = byId(el.dataset.id);
    el.ondragstart = e => { e.dataTransfer.setData("text/plain", a.id); el.classList.add("drag"); };
    el.ondragend = () => el.classList.remove("drag");
    el.onclick = e => { if (!e.target.closest("select,a,button,textarea,input,[data-note]")) showApp(a.id); };
    el.onkeydown = e => { if (e.key === "Enter" && e.target === el) showApp(a.id); };
    $("[data-st]", el).onchange = e => setApp(a, {status: e.target.value});
    const note = $("[data-note]", el);
    note.onclick = () => {
      const t = document.createElement("textarea");
      t.className = "nt"; t.value = a.notes || ""; t.placeholder = "рекрутер, что спросить, когда созвон";
      note.replaceWith(t); t.focus();
      const done = () => { if (t.value.trim() !== (a.notes || "").trim()) setApp(a, {notes: t.value}); else renderTracker(); };
      t.onblur = done;
      t.onkeydown = e => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) t.blur(); if (e.key === "Escape") { t.value = a.notes || ""; t.blur(); } };
    };
  });
  $$("#board .col").forEach(col => {
    col.ondragover = e => { e.preventDefault(); col.classList.add("over"); };
    col.ondragleave = () => col.classList.remove("over");
    col.ondrop = e => {
      e.preventDefault(); col.classList.remove("over");
      const a = byId(e.dataTransfer.getData("text/plain"));
      if (a && colOf(a) !== col.dataset.col) setApp(a, {status: DROP[col.dataset.col]});
    };
  });
}

/* ---------- карточка отклика: боковая панель (#tracker/<id>) ---------- */
let APP_OPEN = "", APP_DET = {id: "", det: null};
function showApp(id) {
  const want = "#tracker/" + encodeURIComponent(id);
  if (location.hash !== want) history.pushState(null, "", want);
  openApp(id);
}
function drawer() {
  let d = $("#appDrawer");
  if (!d) {
    d = document.createElement("div");
    d.id = "appDrawer"; d.className = "drawer"; d.hidden = true;
    d.innerHTML = `<div class="dr-back"></div><aside class="dr-panel" role="dialog" aria-modal="true" aria-label="Карточка отклика"></aside>`;
    document.body.appendChild(d);
    $(".dr-back", d).onclick = () => closeApp();
  }
  return d;
}
function closeApp(silent) {
  const d = $("#appDrawer");
  const was = APP_OPEN;
  if (d) d.hidden = true;
  APP_OPEN = "";
  if (was) $$("#board .tc.sel").forEach(x => x.classList.remove("sel"));
  if (!silent && location.hash.startsWith("#tracker/")) history.pushState(null, "", "#tracker");
}
async function openApp(id) {
  const a = S.apps.find(x => x.id === id);
  if (!a) { closeApp(true); history.replaceState(null, "", "#tracker"); return toast("Отклик не найден: возможно, строку переименовали", 4000); }
  const first = APP_OPEN !== id;
  APP_OPEN = id;
  $$("#board .tc").forEach(x => x.classList.toggle("sel", x.dataset.id === id));
  const d = drawer(), p = $(".dr-panel", d);
  const scroll = first ? 0 : p.scrollTop;
  d.hidden = false;
  const cached = APP_DET.id === id ? APP_DET.det : null;
  p.innerHTML = appPanel(a, cached);
  bindAppPanel(a, p);
  p.scrollTop = scroll;
  if (first) $(".dr-x", p).focus({preventScroll: true});
  if (!a.file || (cached && !first)) return;
  let det;
  try { det = await api("/api/item?file=" + encodeURIComponent(a.file)); } catch (e) { det = {error: e.message}; }
  if (APP_OPEN !== id) return;
  APP_DET = {id, det};
  const box = $("#drVac", p);
  if (box) box.innerHTML = vacBlock(a, det);
}
function appPanel(a, det) {
  const g = grp(a), today = todayISO(), c = vcls(a.verdict);
  const ev = [
    a.letter_date && {i: "pen", t: "Письмо готово", d: a.letter_date},
    g === "todo" && !a.letter_date && a.date && {i: "plus", t: "Добавлено в трекер", d: a.date},
    isApplied(a) && a.date && {i: "send", t: "Отклик", d: a.date},
    a.answer && {i: "msg", t: "Ответили", d: a.answer},
    a.interview && {i: "clock", t: "Тестовое или интервью", x: a.interview},
    /отказ/i.test(a.status || "") && {i: "x", t: "Отказ", d: a.answer || ""},
    (g === "wait" || g === "remind") && a.remind && {i: "bell", t: a.remind <= today ? "Пора напомнить о себе" : "Напомнить о себе", d: a.remind, hot: a.remind <= today},
  ].filter(Boolean);
  const metas = [
    a.kind === "заказ" && `<span class="vd acc">заказ</span>`,
    grpVd(a),
    a.source && `<span class="meta">${svg("globe")}${esc(srcLabel(a.source))}</span>`,
    salary(a.salary) && `<span class="meta">${svg("wallet")}<b>${esc(short(a.salary, 50))}</b></span>`,
    a.formats && a.formats !== "-" && `<span class="meta">${svg("brief")}${esc(short(a.formats, 50))}</span>`,
  ].filter(Boolean).join("");
  const url = safeUrl(a.url);
  const letters = a.letters.length ? `<div class="dsec"><div class="sect-t">Письма</div><div class="letters-mini">${a.letters.map(l => `<a href="#letter/${encodeURIComponent(l)}">${svg("pen")}<span>${esc(l.split("/").pop())}</span><span>${esc(l.split("/")[1] || "")}</span></a>`).join("")}</div>${a.summary ? `<p class="why" style="margin-top:10px">${esc(a.summary)}</p>` : ""}</div>` : "";
  const vac = a.file ? (det ? vacBlock(a, det) : `<div class="dsec"><p class="muted"><span class="spin"></span> Загружаем вакансию…</p></div>`)
    : `<div class="dsec"><div class="sect-t">Вакансия</div><p class="muted">Этой вакансии нет в ленте: отклик добавлен вручную или из письма без ссылки на вакансию.${url ? " Текст можно посмотреть на сайте." : ""}</p></div>`;
  return `<div class="dr-h"><div style="flex:1;min-width:0"><small class="co">${esc(a.company || "компания не указана")}</small><h2>${esc(a.title || "без названия")}</h2><div class="dr-meta">${metas}</div></div>
     ${a.score != null ? ring(a.score, c, "", a.score_src) : ""}<button class="btn sm ghost dr-x" title="Закрыть (Esc)" aria-label="Закрыть">${svg("x")}</button></div>
   <div class="dact"><select class="input" data-st style="height:34px" title="Статус в tracker.csv">${statusOpts(a)}</select>
     ${a.letters.length ? `<a class="btn primary" href="#letter/${encodeURIComponent(a.letters[0])}">${svg("pen")}Письмо</a>` : ""}
     ${a.file ? `<a class="btn" href="#feed/${encodeURIComponent(a.file)}">${svg("inbox")}В ленте</a>` : ""}
     <span class="sp"></span>${url ? `<a class="btn ghost" href="${esc(url)}" target="_blank" rel="noopener noreferrer">${svg("ext")}Открыть на ${esc(srcOn(a.source))}</a>` : ""}</div>
   <div class="dsec"><div class="sect-t">История</div>${ev.length ? `<ul class="tline">${ev.map(e => `<li class="${e.hot ? "hot" : ""}">${svg(e.i)}<span>${esc(e.t)}</span><b>${e.d ? dlong(e.d) : esc(e.x || "")}</b></li>`).join("")}</ul>` : `<p class="muted">Событий пока нет.</p>`}</div>
   <div class="dsec"><div class="sect-t">Заметка</div><textarea class="note-in" id="drNote" placeholder="Рекрутер, куда отправили, что спросить, когда созвон">${esc(a.notes)}</textarea><div class="hint">${a.in_tracker ? "Сохраняется в tracker.csv, когда уходите из поля." : "Строка в tracker.csv появится после смены статуса или заметки."}</div></div>
   ${letters}<div id="drVac">${vac}</div>`;
}
function vacBlock(a, d) {
  if (!d || d.error) return `<div class="dsec"><p class="muted">Не удалось загрузить вакансию${d && d.error ? ": " + esc(d.error) : ""}</p></div>`;
  const pros = d.pros || [], risks = d.risks || [];
  const reqs = d.requirements && d.requirements.length ? `<div class="dsec"><div class="sect-t">Требования и ваше резюме</div><div class="reqs">${d.requirements.map(reqRow).join("")}</div></div>` : "";
  const pr = pros.length || risks.length ? `<div class="dsec pr"><div><div class="sect-t">Плюсы</div><ul>${pros.map(x => `<li>${esc(x)}</li>`).join("") || `<li class="muted">не названы</li>`}</ul></div><div class="risk"><div class="sect-t">Риски</div><ul>${risks.map(x => `<li>${esc(x)}</li>`).join("") || `<li class="muted">не названы</li>`}</ul></div></div>` : "";
  return `${rubricBlock(d.rubric, a.score)}<div class="dsec"><div class="sect-t">Почему ${a.score != null ? fmt(a.score) : "без балла"}</div><p class="why">${esc(d.why || "Оценки пока нет.")}</p></div>${reqs}${pr}
    <div class="dsec"><details class="fold"><summary><span class="sect-t">Полный текст вакансии</span></summary><pre class="vtext">${esc(d.text)}</pre></details></div>`;
}
function bindAppPanel(a, p) {
  $(".dr-x", p).onclick = () => closeApp();
  $("[data-st]", p).onchange = e => setApp(a, {status: e.target.value});
  const n = $("#drNote", p);
  n.onchange = () => setApp(a, {notes: n.value});
}

/* ================= НАСТРОЙКИ ================= */
async function loadSettings(focus) {
  let d;
  try { [d, SE.d, SE.tpl] = await Promise.all([api("/api/settings"), api("/api/sources"), api("/api/letter-template")]); } catch (e) { return fail(e); }
  S.settings = d;
  S.aiPresets = d.ai.presets;
  const me = d.me || {}, c = d.claude, mode = d.gen.mode || "claude";
  const kb = n => n > 1024 ? Math.round(n / 1024) + " КБ" : n + " Б";
  const on = d.sources.filter(s => s.enabled).length;
  $("#setBody").innerHTML = `
   <div class="card" id="setProfile"><div class="card-h"><h3>Профиль и резюме</h3><div class="r"><a class="btn sm" href="#onboarding">${svg("refresh")}Пройти настройку заново</a></div></div><div class="card-b">
     <div class="sprof"><div class="ava">${esc(initials(me.name))}</div><div><b>${esc(me.name || "Профиль не настроен")}</b><span>${esc(me.role || "")}</span></div></div>
     ${d.rules ? `<div class="hintbox ok" style="margin:0 0 12px">${svg("check")}<span><b>profile/rules.md</b> есть: агенты знают, кто вы и что ищете.</span></div>` : `<div class="hintbox warn" style="margin:0 0 12px">${svg("alert")}<span>Нет <b>profile/rules.md</b>: оценка и письма не запустятся. <a href="#onboarding">Пройдите настройку</a> или скопируйте examples/profile/ в profile/.</span></div>`}
     ${d.profile.map(f => `<div class="pfile ${f.backup ? "bak" : ""}">${svg(f.link ? "link" : "file")}<b>${esc(f.name)}</b>${f.link ? `<span class="tag plain">ссылка</span>` : ""}<span class="m">${f.dir ? "папка" : kb(f.size)} · ${esc(f.mtime)}</span></div>`).join("") || `<div class="muted">Папка profile/ пуста.</div>`}
     <div class="hint">Агенты берут факты только из этих файлов. Копии .bak появляются, когда онбординг перезаписывает файл.${d.demo ? " В демо профиль вымышленный, настройка заново ничего не сохранит." : ""}</div>
   </div></div>
   <div class="card" id="setData"><div class="card-h"><h3>Ваши данные</h3><div class="r"><span class="vd go">только на этом компьютере</span></div></div><div class="card-b">
     <div class="path">${svg("folder")}<span style="flex:1;word-break:break-all">${esc(d.root)}</span><button class="btn sm" data-copy="${esc(d.root)}">Скопировать путь</button></div>
     <div class="tree"><div>${svg("file")}<b>profile/</b> резюме и правила</div><div>${svg("file")}<b>inbox/</b> вакансии</div><div>${svg("file")}<b>letters/</b> письма</div><div>${svg("file")}<b>tracker.csv</b> отклики</div><div>${svg("file")}<b>digest/</b> оценки</div><div>${svg("file")}<b>state/</b> отметки и логи</div></div>
     <div class="pv"><div>${svg("shield")}<span>Сервера нет: интерфейс работает на 127.0.0.1 и читает файлы из этой папки.</span></div>
       <div>${svg("shield")}<span>Наружу уходят только запросы к сайтам с вакансиями и тексты для ИИ в выбранном режиме (что именно, написано в блоке «ИИ-помощник»).</span></div>
       <div>${svg("shield")}<span>Личные файлы перечислены в .gitignore и в общий репозиторий не попадают.</span></div>
       ${d.demo ? `<div>${svg("shield")}<span>Демо открыто во временной копии examples/demo: клики ничего не меняют в репозитории, копия удалится при выходе.</span></div>` : ""}</div>
   </div></div>
   <div class="card" id="setAI"><div class="card-h"><h3>ИИ-помощник</h3><div class="r"><span class="faint" style="font-size:12px">${esc(AI_LABEL[mode])}</span></div></div><div class="card-b">
     <div class="kv"><span class="k">Режим</span><span class="v"><div class="seg wrap" id="aiMode">${["claude", "local", "api", "none"].map(m => `<button data-m="${m}" class="${mode === m ? "on" : ""}">${AI_LABEL[m]}</button>`).join("")}</div></span></div>
     ${mode === "claude" ? `<div class="kv"><span class="k">Claude Code</span><span class="v" style="display:flex;align-items:center;gap:8px">${c.found ? `<span class="dot"></span>найден · ${esc(c.version || "версия не определилась")}` : `<span class="dot sus"></span>не найден`}</span><button class="btn sm ghost" id="aiCheck">${svg("refresh")}Проверить</button></div>
     ${c.found ? `<div class="kv"><span class="k">Путь</span><span class="v mono" style="word-break:break-all" title="${esc(c.path)}">${esc(c.where || c.path)}</span></div>` : ""}` : ""}
     <div class="kv"><span class="k">Что делает</span><span class="v">${mode === "none" ? "балл по совпадению слов, черновик письма по шаблону" : mode === "claude" ? "оценка, письма и проверка фактов по агентам из .claude/agents/" : "оценка, письма и проверка фактов: запрос собирает программа по правилам агентов, ответ проверяет код"}</span></div>
     ${mode === "local" || mode === "api" ? aiForm(mode, d.ai) : ""}
     ${d.gen.enabled ? `<div class="hintbox ok">${svg("check")}<span>Кнопки «Написать письмо», «Проверить» и «Оценить» запускают ${esc(d.gen.engine)} в фоне. Ничего не отправляется работодателям.</span></div>` : `<div class="hintbox warn">${svg("alert")}<span>${esc(d.gen.reason)}</span></div>`}
     ${mode === "claude" && !c.found ? `<div class="flabel" style="margin-top:12px">Установить Claude Code:</div>${codebox("npm install -g @anthropic-ai/claude-code")}<div class="hint">Потом запустите <code>claude</code> в терминале и войдите в аккаунт Claude. Нужна подписка Claude.</div>` : ""}
     <div class="hintbox ${mode === "claude" || mode === "api" ? "warn" : ""} outnote">${svg("shield")}<span>${outNote(mode, d.ai)}</span></div>
   </div></div>
   <div class="card" id="setFetch"><div class="card-h"><h3>Как часто собирать</h3></div><div class="card-b">
     <div class="muted" style="font-size:13.5px;line-height:1.55">Сбор сам не запускается. Раз в день хватает: сайты не любят частые запросы, hh.ru и Kwork особенно. Новые вакансии обычно появляются утром.</div>
     <div class="flabel" style="margin-top:14px">Собрать сейчас, в терминале:</div>${codebox(d.fetch_cmd)}
     <div class="flabel" style="margin-top:14px">Каждый день в 9:00 через cron (<code>crontab -e</code>, добавить строку):</div>${codebox(`0 9 * * * ${d.fetch_cmd} >> state/fetch.log 2>&1`)}
     <div class="hint">На macOS можно и через launchd (файл в ~/Library/LaunchAgents с StartCalendarInterval), но cron проще. Оценку и письма после сбора запускает Claude Code: откройте папку проекта и напишите «прогони вакансии».${d.repo_root ? "" : " Сейчас открыта папка данных не из корня репозитория: команда выше собирает в корень."}</div>
   </div></div>
   <div class="card wide" id="setFilters"><div class="card-h"><h3>Фильтры поиска</h3><div class="r"><span class="faint" style="font-size:12px">общие для всех источников</span></div></div><div class="card-b" id="filtBox"></div></div>
   <div class="card wide" id="setSources"><div class="card-h"><h3>Источники</h3><div class="r"><span class="faint" style="font-size:12px" id="srcCount"></span><button class="btn sm primary" data-addopen>${svg("plus")}Добавить источник</button></div></div><div class="card-b" id="srcBox"></div></div>
   ${tplCard(SE.tpl)}`;
  renderFilters();
  renderSources();
  if ($("#aiCheck")) $("#aiCheck").onclick = async () => { await api("/api/claude?refresh=1"); await loadSummary(); renderSide(); loadSettings(); toast("Проверили"); };
  $$("#aiMode button[data-m]").forEach(b => b.onclick = async () => {
    try { await api("/api/settings", {ai_mode: b.dataset.m}); await loadSummary(); renderSide(); loadSettings(); toast("Режим: " + AI_LABEL[b.dataset.m]); } catch (e) { fail(e); }
  });
  if (mode === "local" || mode === "api") bindAiForm($("#setAI"), mode, async () => { await loadSummary(); renderSide(); await loadSettings(); });
  if (focus) {
    const el = document.getElementById(focus);
    if (el) { el.scrollIntoView({block: "start"}); $$("#snav a").forEach(x => x.classList.toggle("on", x.dataset.to === focus)); }
  }
}

/* ---------- источники: редактор секций config.json ---------- */
const SE = {d: null, tpl: null, open: new Set(), drafts: {}, extra: {}, filt: {}, checks: {}, saved: {}, err: {}, hhForm: {}, tgIn: {}, add: null};
const clone = o => JSON.parse(JSON.stringify(o ?? null));
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const HH_PERIODS = [["", "за всё время"], ["1", "за сутки"], ["3", "за 3 дня"], ["7", "за неделю"], ["30", "за месяц"]];
const HH_OWN = ["text", "search_field", "area", "schedule", "search_period"];
const LIST_LABEL = {urls: "Ссылки на подборки, по одной в строке", pages: "Страницы со списками, по одной в строке",
  paths: "Пути на сайте, по одному в строке (начинаются с /)", slices: "Разделы сайта, по одному в строке", roles: "Роли как в адресе сайта, по одной в строке"};
const LIST_HINT = {hirehi: "Подборки берите с hirehi.ru: откройте нужную и скопируйте адрес.", jobtoo: "Страницы-подборки jobtoo.ru, например по городу.",
  careerspace: "Подборки careerspace.app: /jobs, /collection/remote и т.п.", unjobs: "Часть адреса раздела на unjobs, например python-junior.",
  wellfound: "Роль из адреса wellfound.com/role/<роль>, например python-developer."};
const FREELANCE_NOTE = {kwork: "Kwork: фриланс-заказы по программированию", flru: "FL.ru: фриланс-заказы", freelanceru: "Freelance.ru: фриланс-заказы"};
const PH_HINT = {"имя": "имя из «Кто я» в profile/rules.md", "роль": "роль из «Кто я»", "стаж": "стаж из «Кто я», например «около 3 лет»",
  "должность": "название вакансии", "компания": "компания из вакансии", "совпало": "навыки из вакансии, которые есть в профиле",
  "факты": "2-3 строки-пункта из резюме с этими навыками, дословно (лучше отдельной строкой)", "контакты": "контакты из «Контакты и подпись»",
  "подпись": "подпись из «Контакты и подпись»"};
const LAT_CYR = {c: "с", a: "а", e: "е", o: "о", p: "р", x: "х", y: "у"};
const toCyr = w => w.replace(/[caeopxy]/g, c => LAT_CYR[c]);

const secByKey = k => (SE.d.sections || []).find(s => s.key === k);
function draft(k) { if (!SE.drafts[k]) SE.drafts[k] = clone(secByKey(k).section); return SE.drafts[k]; }
function applySources(r) {
  SE.d = {...SE.d, ...Object.fromEntries(["file", "latest", "sections", "filters", "globals", "hh_areas", "demo", "fetch"].filter(k => k in r).map(k => [k, r[k]]))};
}
/* регулярка в слова: так же, как srcedit.regex_words на сервере */
function regexWords(rx) {
  rx = String(rx ?? "");
  if (rx === "" || rx === "(?!)") return [];
  const out = [];
  for (const part of rx.split("|")) {
    const toks = part.match(/\\b|\\[^A-Za-z0-9]|\\[\s\S]|[.^$*+?{}[\]()|\\]|[^\\.^$*+?{}[\]()|]/g) || [];
    if (toks.join("") !== part) return null;
    const st = toks[0] === "\\b", en = toks.length > (st ? 1 : 0) && toks[toks.length - 1] === "\\b";
    let t = "";
    for (const k of toks.slice(st ? 1 : 0, toks.length - (en ? 1 : 0))) {
      if (k === "\\b" || (k.length === 1 && ".^$*+?{}[]()|\\".includes(k))) return null;
      if (k[0] === "\\") { if (/^\\[A-Za-z0-9]$/.test(k)) return null; t += k.slice(1); } else t += k;
    }
    if (!t.trim() || t !== t.trim()) return null;
    out.push({t, s: st, e: en});
  }
  return out;
}
const wordsRegex = (ws, empty) => ws.map(w => (w.s ? "\\b" : "") + w.t.replace(/[()[\]{}?*+|^$\\.&~#]/g, "\\$&") + (w.e ? "\\b" : "")).join("|") || empty;

/* фильтры словами: общий (id "g") и свои у секции (id "s:<ключ>") */
const fpart = v => ({mode: v.words ? "words" : "regex", words: clone(v.words) || [], regex: v.regex, can: !!v.words});
function fstate(id, fv) {
  if (!SE.filt[id]) SE.filt[id] = {orig: clone(fv), inc: fpart(fv.include), exc: fpart(fv.exclude), res: null, err: ""};
  return SE.filt[id];
}
const fvalue = p => p.mode === "words" ? {words: p.words} : p.regex;
const partChanged = (p, o) => p.mode === "words" ? !(o.words && same(p.words, o.words)) : p.regex !== o.regex;
const filtDirty = id => { const st = SE.filt[id]; return !!st && (partChanged(st.inc, st.orig.include) || partChanged(st.exc, st.orig.exclude)); };
function wordChip(w, k, acc, all) {
  const mark = w.s && w.e ? "целиком" : w.s ? "начало слова" : w.e ? "конец слова" : "";
  const lat = /[caeopxy]/.test(w.t) && all.some(x => x !== w && x.t === toCyr(w.t)) ? " (лат.)" : "";
  const tip = mark ? "Ищется только как отдельное слово. Нажмите, чтобы искать и внутри других слов" : "Ищется и как часть слова. Нажмите, чтобы искать только целое слово";
  return `<span class="chip ${acc ? "acc" : ""} ${mark ? "whole" : ""}" data-fk="${k}" title="${tip}">${esc(w.t)}${lat}${mark ? `<em>${mark}</em>` : ""}<span class="x" data-fx="${k}" title="Убрать">${svg("x")}</span></span>`;
}
function filterEditor(id, tg) {
  const st = SE.filt[id];
  const part = (p, which, label, hint) => `<div class="fblk" data-fid="${esc(id)}" data-fp="${which}">
    <div class="fhead"><span class="sblk-t">${label}</span><span class="sp"></span><label class="rxsw" title="Для опытных: Python-регулярка, без учёта регистра"><span class="sw sm ${p.mode === "regex" ? "on" : ""}" data-fmode></span>Регулярное выражение</label></div>
    ${p.mode === "words" ? `<div class="chips">${p.words.map((w, k) => wordChip(w, k, which === "inc", p.words)).join("")}<span class="chip add" data-fadd>${svg("plus")}слово</span></div>`
      : `<textarea class="input area mono" data-frx rows="2" spellcheck="false">${esc(p.regex)}</textarea>${p.can ? "" : `<div class="hint">Это выражение не разложить на слова (в нём спецсимволы), поэтому оно открыто как есть. Проверим, что оно компилируется, при сохранении.</div>`}`}
    <div class="hint">${hint}</div></div>`;
  // у секции без своего поля действует общий фильтр: показываем его и говорим, что он общий
  const inh = w => (st.orig.inherited || []).includes(w) ? " Сейчас здесь общий список из «Фильтров»: если поменять его тут, у источника будет свой." : "";
  return part(st.inc, "inc", tg ? "Искать в тексте поста" : "Искать в названии",
    (tg ? "Пост попадает в ленту, если в тексте есть хотя бы одно слово." : "Вакансия попадает в ленту, если в названии есть хотя бы одно слово. У постов Telegram слова ищутся во всём тексте.") + " Пусто: проходят все." + inh("include"))
    + part(st.exc, "exc", "Исключать", "Если слово есть в названии, вакансия не попадёт в ленту. Слово ищется и как часть: «тестиров» отсечёт «тестировщик» и «тестирование». Нажмите на слово, чтобы искать только целиком." + inh("exclude"))
    + (st.err ? `<div class="hintbox bad">${svg("alert")}<span>${esc(st.err)}</span></div>` : "");
}
function ftestBox(r) {
  if (!r) return "";
  if (r.loading) return `<div class="hintbox"><span class="spin"></span><span>Считаем по собранным…</span></div>`;
  if (r.error) return `<div class="hintbox bad">${svg("alert")}<span>${esc(r.error)}</span></div>`;
  if (!r.dates.length) return `<div class="hintbox">${svg("alert")}<span>Собранных вакансий пока нет: запустите сбор, потом проверьте фильтр.</span></div>`;
  const list = (t, xs) => xs.length ? `<div style="margin-top:4px"><b>${t}:</b> ${xs.map(x => "«" + esc(x) + "»").join(", ")}</div>` : "";
  return `<div class="hintbox ok">${svg("check")}<div>За ${r.dates.length} ${plural(r.dates.length, "день", "дня", "дней")} сбора (${r.dates.map(dshort).join(", ")}): из ${r.total} ${plural(r.total, "вакансии", "вакансий", "вакансий")} в ленте фильтр прошли бы ${r.passed}.${r.filtered ? ` Отсеянных при сборе ${r.filtered}, из них теперь прошли бы ${r.filtered_back}.` : ""}
    ${list("Проходят", r.pass_examples)}${list("Не проходят", r.drop_examples)}${list("Вернулись бы", r.back_examples)}<div class="hint" style="margin-top:6px">Считается на этом компьютере, без запросов к сайтам. В ленте только то, что уже прошло старый фильтр при сборе.</div></div></div>`;
}
function renderFilters() {
  const box = $("#filtBox");
  if (!box || !SE.d) return;
  const st = fstate("g", SE.d.filters);
  box.innerHTML = filterEditor("g") + `<div class="sfoot"><button class="btn sm primary" data-fsave="g">${svg("save")}Сохранить фильтры</button><button class="btn sm" data-ftest="g">${svg("search")}Проверить на собранных</button>${filtDirty("g") ? `<span class="dirty-dot"></span><span class="faint">не сохранено</span>` : ""}</div>${ftestBox(st.res)}`;
}

/* ---------- источники: список и редакторы ---------- */
function renderSources() {
  const d = SE.d, box = $("#srcBox");
  if (!box || !d) return;
  const on = d.sections.filter(s => s.enabled).length;
  $("#srcCount").textContent = `${on} из ${d.sections.length} включены`;
  box.innerHTML = addPanel() + `<div class="srclist">${d.sections.map(srcRow).join("")}</div>
    <div class="hint">${d.file === "config.json" ? "Всё пишется в config.json. Перед первой правкой за сеанс рядом остаётся копия config.json.bak-<время>." : "config.json пока нет, сборщик работает по config.example.json. Первая правка создаст config.json из примера."} Нажмите на источник, чтобы открыть его настройки.</div>`;
}
function srcRow(s) {
  const open = SE.open.has(s.key);
  const dirty = (SE.drafts[s.key] && !same(SE.drafts[s.key], s.section)) || SE.extra[s.key] !== undefined || filtDirty("s:" + s.key);
  return `<div class="src2 ${s.enabled ? "" : "off"} ${open ? "open" : ""}" data-key="${esc(s.key)}">
   <div class="src srch" data-toggle="${esc(s.key)}"><div class="lg">${esc(s.logo)}</div><div class="nm"><b>${esc(s.label)}${dirty ? ` <span class="dirty-dot" title="Есть несохранённые правки"></span>` : ""}</b><span>${esc(s.note)}${s.kind === "заказ" ? " · заказы" : ""}${s.new ? ` · ${s.new} в последнем сборе` : ""}</span></div>
   <span class="chev">${svg(open ? "down" : "right")}</span><span class="sw ${s.enabled ? "on" : ""}" data-src="${esc(s.key)}" title="Включить или выключить"></span></div>
   ${open ? `<div class="sedit">${srcEditor(s)}</div>` : ""}</div>`;
}
function srcEditor(s) {
  const k = s.key, dr = draft(k), ed = s.editor;
  let body = ed === "telegram" ? tgEditor(s, dr) : ed === "hh" ? hhEditor(s, dr) : ed === "habr" ? habrEditor(s, dr)
    : ed === "list" ? listEditor(s, dr) : ed === "site" || ed === "rss" ? siteEditor(s, dr) : "";
  if (ed === "freelance") {
    body = `<div class="hintbox ${s.limited ? "warn" : ""}">${svg(s.limited ? "alert" : "file")}<span>${esc(FREELANCE_NOTE[s.use] || "Фриланс-биржа")}. ${s.limited ? esc(s.limited) + " " : ""}Здесь только включение: категории и фильтры этой биржи правятся в config.json вручную.</span></div>`;
  } else {
    if (s.filters) { fstate("s:" + k, s.filters); body += `<div class="sblk"><div class="sblk-t">Свои фильтры этого источника <span class="faint" style="font-weight:400">· заменяют общие</span></div>${filterEditor("s:" + k, s.use === "telegram")}<div><button class="btn sm" data-ftest="s:${esc(k)}">${svg("search")}Проверить на собранных</button></div>${ftestBox(SE.filt["s:" + k].res)}</div>`; }
    body += extraEditor(s, dr);
  }
  const fst = SE.d.fetch || {};
  return body + `<div class="sfoot">${ed !== "freelance" ? `<button class="btn sm primary" data-ssave="${esc(k)}">${svg("save")}Сохранить</button>` : ""}
     <button class="btn sm" data-sfetch="${esc(k)}" ${fst.enabled && s.enabled ? "" : "disabled"} title="${esc(!fst.enabled ? fst.reason : !s.enabled ? "Источник выключен" : "Запустить fetch.py --only " + k)}">${svg("download")}Собрать сейчас только этот источник</button>
     ${s.custom ? `<button class="btn sm ghost" data-sdel="${esc(k)}">${svg("x")}Удалить источник</button>` : ""}<span class="sp"></span><span class="faint mono" style="font-size:11.5px">${esc(k)}</span></div>
     ${SE.err[k] ? `<div class="hintbox bad">${svg("alert")}<span>${esc(SE.err[k])}</span></div>` : ""}
     ${SE.saved[k] ? `<div class="hintbox ok">${svg("check")}<span>Сохранили. Новые источники заработают при следующем сборе.</span></div>` : ""}`;
}
function extraKeys(s, dr) { return Object.keys(dr).filter(x => !s.handled.includes(x)); }
function extraEditor(s, dr) {
  const ks = extraKeys(s, dr);
  if (!ks.length && s.editor !== "json") return "";
  const obj = {};
  ks.forEach(x => { obj[x] = dr[x]; });
  const text = SE.extra[s.key] ?? JSON.stringify(obj, null, 1);
  return `<details class="fold sblk" ${s.editor === "json" ? "open" : ""}><summary><span class="sblk-t">Дополнительно (JSON)</span></summary>
    <textarea class="input area mono" data-sextra="${esc(s.key)}" spellcheck="false" rows="${Math.min(16, text.split("\n").length + 1)}">${esc(text)}</textarea>
    <div class="hint">Остальные настройки источника как в config.json. Перед сохранением проверим, что это правильный JSON и поля знакомы сборщику.</div></details>`;
}
function checkBox(r) {
  if (!r) return "";
  if (r.loading) return `<div class="hintbox"><span class="spin"></span><span>Проверяем… обычно до 20 секунд${r.site ? ", если вакансии на отдельных страницах, чуть дольше" : ""}</span></div>`;
  if (r.error) return `<div class="hintbox bad">${svg("alert")}<span>${esc(r.error)}</span></div>`;
  let head;
  if (r.kind === "telegram") head = r.found && r.total ? `Канал @${esc(r.channel)} найден: за ${r.days} ${plural(r.days, "день", "дня", "дней")} ${r.posts} ${plural(r.posts, "пост", "поста", "постов")}, фильтр проходят ${r.passed}.` : esc(r.note);
  else if (r.kind === "site") head = r.ok ? `Нашли ${r.found} ${plural(r.found, "вакансию", "вакансии", "вакансий")}, фильтр проходят ${r.passed}.` : esc(r.note);
  else head = r.ok ? `В ленте ${r.found} ${plural(r.found, "запись", "записи", "записей")}, за ${r.days} ${plural(r.days, "день", "дня", "дней")} ${r.recent}, фильтр проходят ${r.passed}.` : esc(r.note);
  const note = r.ok && r.note ? `<div class="hint" style="margin-top:4px">${esc(r.note)}</div>` : "";
  const ex = (r.examples || []).map(x => `<li class="${x.pass ? "" : "nopass"}"><b>${esc(short(x.title, 110))}</b>${[x.company, x.salary].filter(v => v && v !== "см. текст").map(v => ` · ${esc(short(v, 60))}`).join("")}${safeUrl(x.url) ? ` · <a href="${esc(safeUrl(x.url))}" target="_blank" rel="noopener noreferrer">ссылка</a>` : ""}${x.pass ? "" : ` <span class="faint">(не проходит фильтр)</span>`}</li>`).join("");
  return `<div class="hintbox ${r.ok ? "ok" : "warn"} checkres">${svg(r.ok ? "check" : "alert")}<div>${head}${note}${ex ? `<ul class="exl">${ex}</ul>` : ""}</div></div>`;
}
function tgEditor(s, dr) {
  const ch = dr.channels || [];
  return `<div class="sblk"><div class="sblk-t">Каналы <span class="faint" style="font-weight:400">· ${ch.length}</span></div>
   <div class="chips">${ch.map((c, n) => `<span class="chip"><a href="https://t.me/s/${encodeURIComponent(c)}" target="_blank" rel="noopener noreferrer">@${esc(c)}</a><span class="x" data-tgdel="${esc(s.key)}" data-n="${n}" title="Убрать канал">${svg("x")}</span></span>`).join("") || `<span class="muted">Каналов пока нет</span>`}</div>
   <div class="airow"><input class="input" data-tgin="${esc(s.key)}" placeholder="@канал или ссылка t.me/..." value="${esc(SE.tgIn[s.key] || "")}"><button class="btn sm" data-tgcheck="${esc(s.key)}">${svg("search")}Проверить</button><button class="btn sm" data-tgadd="${esc(s.key)}">${svg("plus")}Добавить</button></div>
   ${checkBox(SE.checks["tg:" + s.key])}
   <div class="hint">Подходят публичные каналы с веб-лентой t.me/s/имя. Канал удаляется крестиком, изменения запишутся кнопкой «Сохранить».</div></div>`;
}
function hhSummary(q) {
  const area = q.area ? ((SE.d.hh_areas.find(a => a[0] === String(q.area)) || [])[1] || "регион " + q.area) : "все регионы";
  const per = (HH_PERIODS.find(p => p[0] === String(q.search_period || "")) || ["", "период " + q.search_period])[1];
  return [q.text ? "«" + q.text + "»" : "без текста", q.search_field === "name" ? "в названии" : "везде", area, q.schedule === "remote" ? "удалёнка" : "", per].filter(Boolean).join(" · ");
}
function hhEditor(s, dr) {
  const qs = dr.queries || [], f = SE.hhForm[s.key];
  return `<div class="hintbox warn" style="margin:0">${svg("alert")}<span>Кнопки «Проверить» для hh.ru нет: сайт блокирует частые запросы. Поиск проверится при следующем сборе, а собирать hh.ru стоит раз в день.</span></div>
   <div class="sblk"><div class="sblk-t">Поиски</div>
   ${qs.map((q, n) => f && f.i === n ? hhForm(s.key, f) : `<div class="qrow"><span>${esc(hhSummary(q))}</span><span class="sp"></span><button class="btn sm ghost" data-hhedit="${esc(s.key)}" data-n="${n}">Изменить</button><button class="btn sm ghost" data-hhdel="${esc(s.key)}" data-n="${n}" title="Удалить поиск">${svg("x")}</button></div>`).join("") || `<div class="muted">Поисков нет</div>`}
   ${f && f.i === -1 ? hhForm(s.key, f) : f ? "" : `<div><button class="btn sm" data-hhnew="${esc(s.key)}">${svg("plus")}Добавить поиск</button></div>`}</div>`;
}
function hhForm(key, f) {
  const q = f.q, areas = SE.d.hh_areas, custom = f.custom;
  const rest = Object.keys(q).filter(x => !HH_OWN.includes(x));
  return `<div class="qform" data-hhform="${esc(key)}">
   <div class="grid2"><div class="field"><label>Текст запроса</label><input class="input" data-hq="text" value="${esc(q.text || "")}" placeholder="python OR django"></div>
    <div class="field"><label>Где искать</label><select class="input" data-hq="search_field"><option value="name" ${q.search_field === "name" ? "selected" : ""}>в названии вакансии</option><option value="" ${q.search_field !== "name" ? "selected" : ""}>везде: название, описание, компания</option></select></div></div>
   <div class="grid2"><div class="field"><label>Город или регион</label><select class="input" data-hq="area_sel"><option value="" ${!custom && !q.area ? "selected" : ""}>не задан: все регионы</option>${areas.map(([c, n]) => `<option value="${c}" ${!custom && String(q.area) === c ? "selected" : ""}>${esc(n)}</option>`).join("")}<option value="custom" ${custom ? "selected" : ""}>свой код…</option></select>
     ${custom ? `<input class="input" data-hq="area" value="${esc(q.area || "")}" placeholder="код региона, например 88" style="margin-top:6px">` : ""}
     <div class="hint">Нужного города нет? Выберите его в поиске на hh.ru: код будет в адресе страницы после area=, его и впишите в «свой код».</div></div>
    <div class="field"><label>Период</label><select class="input" data-hq="search_period">${HH_PERIODS.map(([v, l]) => `<option value="${v}" ${String(q.search_period || "") === v ? "selected" : ""}>${l}</option>`).join("")}</select></div></div>
   <label class="chk"><input type="checkbox" data-hq="remote" ${q.schedule === "remote" ? "checked" : ""}>Только удалёнка</label>
   ${rest.length ? `<div class="hint" style="margin:0">Остальные параметры остаются как были: ${rest.map(x => esc(x + "=" + q[x])).join(", ")}</div>` : ""}
   <div class="airow"><button class="btn sm primary" data-hhok="${esc(key)}">${svg("check")}${key === "__add" ? "Добавить поиск" : "Готово"}</button>${key === "__add" ? "" : `<button class="btn sm ghost" data-hhcancel="${esc(key)}">Отмена</button>`}</div></div>`;
}
function readHhForm(form, f) {
  const v = name => { const el = $(`[data-hq="${name}"]`, form); return el ? (el.type === "checkbox" ? el.checked : el.value.trim()) : null; };
  const q = f.q;
  q.text = v("text") || "";
  if (v("search_field") === "name") q.search_field = "name"; else delete q.search_field;
  const sel = v("area_sel");
  f.custom = sel === "custom";
  const area = f.custom ? (v("area") ?? q.area ?? "") : sel;
  if (area) q.area = String(area); else delete q.area;
  if (v("remote")) q.schedule = "remote"; else if (q.schedule === "remote") delete q.schedule;
  const per = v("search_period");
  if (per) q.search_period = per; else delete q.search_period;
}
function hhFormDone(f) {
  if (!f.q.text) throw new Error("Впишите текст запроса, например python");
  if (f.q.area && !/^\d{1,7}$/.test(f.q.area)) throw new Error("Код региона hh.ru это число, например 88");
  return f.q;
}
function habrEditor(s, dr) {
  const qs = dr.queries || [];
  return `<div class="sblk"><div class="sblk-t">Поиски</div>${qs.map((q, n) => {
    const rest = Object.entries(q).filter(([x]) => x !== "q" && x !== "remote").flatMap(([x, v]) => Array.isArray(v) ? v.map(y => `${x}=${y}`) : [`${x}=${v}`]).join("\n");
    return `<div class="qform" data-habr="${esc(s.key)}" data-n="${n}"><div class="grid2"><div class="field"><label>Текст (q)</label><input class="input" data-hb="q" value="${esc(q.q || "")}" placeholder="например, python"></div>
      <div class="field"><label>Формат</label><label class="chk" style="height:34px"><input type="checkbox" data-hb="remote" ${String(q.remote) === "true" ? "checked" : ""}>Только удалёнка</label></div></div>
      <div class="field"><label>Остальные параметры, по одному в строке: ключ=значение</label><textarea class="input area mono" data-hb="rest" rows="2" spellcheck="false" placeholder="skills[]=446">${esc(rest)}</textarea></div>
      <div class="airow"><span class="hint" style="margin:0;flex:1">Как в адресе поиска на career.habr.com: skills[]=446 это Python, s[]=2 бэкенд, locations[]=c_&lt;код города&gt;.</span><button class="btn sm ghost" data-hbdel="${esc(s.key)}" data-n="${n}">${svg("x")}Удалить поиск</button></div></div>`;
  }).join("") || `<div class="muted">Поисков нет</div>`}<div><button class="btn sm" data-hbnew="${esc(s.key)}">${svg("plus")}Добавить поиск</button></div></div>`;
}
function readHabr(box, q) {
  const get = n => $(`[data-hb="${n}"]`, box);
  const out = {};
  const text = get("q").value.trim();
  if (text) out.q = text;
  if (get("remote").checked) out.remote = "true";
  get("rest").value.split("\n").map(x => x.trim()).filter(Boolean).forEach(line => {
    const i = line.indexOf("="), k = (i > 0 ? line.slice(0, i) : line).trim(), v = i > 0 ? line.slice(i + 1).trim() : "";
    if (k in out && k !== "q" && k !== "remote") out[k] = [].concat(out[k], v); else if (k !== "q" && k !== "remote") out[k] = v;
  });
  Object.keys(q).forEach(x => delete q[x]);
  Object.assign(q, out);
}
function listEditor(s, dr) {
  const f = s.list_field, arr = dr[f] || [];
  return `<div class="sblk"><div class="sblk-t">${esc(LIST_LABEL[f] || f)}</div><textarea class="input area mono" data-slist="${esc(s.key)}" data-lf="${esc(f)}" rows="${Math.max(3, Math.min(12, arr.length + 1))}" spellcheck="false">${esc(arr.join("\n"))}</textarea>${LIST_HINT[s.use] ? `<div class="hint" style="margin:0">${LIST_HINT[s.use]}</div>` : ""}</div>`;
}
function siteEditor(s, dr) {
  const site = s.editor === "site", f = site ? "pages" : "feeds", arr = dr[f] || [];
  return `<div class="sblk"><div class="field"><label>Название в интерфейсе</label><input class="input" data-stitle="${esc(s.key)}" value="${esc(dr.title || "")}" maxlength="80" style="width:100%"></div>
   <div class="field"><label>${site ? "Страницы со списком вакансий" : "Ленты RSS или Atom"}, по одной в строке</label><textarea class="input area mono" data-slist="${esc(s.key)}" data-lf="${f}" rows="${Math.max(2, Math.min(8, arr.length + 1))}" spellcheck="false">${esc(arr.join("\n"))}</textarea></div>
   ${site ? `<div class="grid2"><div class="field"><label>Часть адреса страницы вакансии (необязательно)</label><input class="input mono" data-spat="${esc(s.key)}" value="${esc(dr.link_pattern || "")}" placeholder="/vacancy/" style="width:100%"></div>
     <div class="field"><label>Сколько страниц вакансий открывать за сбор</label><input class="input" type="number" min="1" max="100" data-smax="${esc(s.key)}" value="${esc(dr.max_details || 20)}" style="width:110px"></div></div>` : ""}
   <div class="airow"><button class="btn sm" data-scheck="${esc(s.key)}">${svg("search")}Проверить ${site ? "первую страницу" : "первую ленту"}</button></div>${checkBox(SE.checks["src:" + s.key])}</div>`;
}

/* ---------- «Добавить источник» ---------- */
const ADD_TYPES = [["tg", "msg", "Telegram-канал", "публичный канал с вакансиями"], ["hh", "search", "Поиск hh.ru", "запрос, город, удалёнка"],
  ["site", "globe", "Сайт с вакансиями", "страница поиска с разметкой schema.org"], ["rss", "link", "RSS или Atom", "лента вакансий"]];
function addPanel() {
  const a = SE.add;
  if (!a) return "";
  const close = `<button class="btn sm ghost" data-addclose title="Закрыть">${svg("x")}</button>`;
  const back = `<button class="btn sm ghost" data-addtype="">${svg("left")}Другой тип</button>`;
  if (!a.type) return `<div class="addsrc"><div class="addsrc-h"><b>Какой источник добавить?</b><span class="sp"></span>${close}</div><div class="addtypes">${ADD_TYPES.map(([t, ic, l, d]) => `<button class="addtype" data-addtype="${t}"><span class="mi">${svg(ic)}</span><b>${l}</b><span>${d}</span></button>`).join("")}</div></div>`;
  if (a.type === "done") return `<div class="addsrc"><div class="hintbox ok" style="margin:0">${svg("check")}<span>Добавили: ${esc(a.label)}. Новые источники заработают при следующем сборе.</span></div>
    <div class="airow"><button class="btn sm" data-sfetch="${esc(a.key)}" ${(SE.d.fetch || {}).enabled ? "" : `disabled title="${esc((SE.d.fetch || {}).reason || "")}"`}>${svg("download")}Собрать сейчас только этот источник</button><button class="btn sm" data-addtype="">${svg("plus")}Добавить ещё</button><span class="sp"></span>${close}</div></div>`;
  const head = `<div class="addsrc-h">${back}<b>${ADD_TYPES.find(t => t[0] === a.type)[2]}</b><span class="sp"></span>${close}</div>`;
  if (a.type === "tg") return `<div class="addsrc">${head}<div class="airow"><input class="input" data-addin="channel" value="${esc(a.channel || "")}" placeholder="@канал или ссылка t.me/..."><button class="btn sm" data-addcheck>${svg("search")}Проверить</button><button class="btn sm primary" data-addsave>${svg("plus")}Добавить</button></div>
    ${checkBox(a.res)}<div class="hint" style="margin:0">Канал добавится в источник «Telegram-каналы». Проверка покажет, сколько постов за последние дни и сколько проходят фильтры.</div></div>`;
  if (a.type === "hh") return `<div class="addsrc">${head}<div class="hintbox warn" style="margin:0">${svg("alert")}<span>Проверки для hh.ru нет: сайт блокирует частые запросы. Поиск заработает при следующем сборе.</span></div>${hhForm("__add", a.f)}</div>`;
  const site = a.type === "site", ready = a.res && a.res.ok && a.checked === addSig(a);
  return `<div class="addsrc">${head}
    <div class="field"><label>${site ? "Ссылка на страницу поиска или списка вакансий" : "Ссылка на ленту RSS или Atom"}</label><input class="input mono" data-addin="url" value="${esc(a.url || "")}" placeholder="https://" style="width:100%"></div>
    ${site ? `<div class="field"><label>Часть адреса страницы вакансии (необязательно)</label><input class="input mono" data-addin="pattern" value="${esc(a.pattern || "")}" placeholder="/vacancy/" style="width:100%"><div class="hint">Нужна, если на странице списка нет разметки: тогда откроем ссылки с этой частью адреса и прочитаем вакансии на них.</div></div>` : ""}
    <div class="field"><label>Название в интерфейсе (необязательно)</label><input class="input" data-addin="title" value="${esc(a.title || "")}" maxlength="80" style="width:100%"></div>
    <div class="airow"><button class="btn sm" data-addcheck>${svg("search")}Проверить</button><button class="btn sm primary" data-addsave ${ready ? "" : `disabled title="Сначала проверьте: добавить можно источник, где нашлись вакансии"`}>${svg("plus")}Добавить</button></div>
    ${checkBox(a.res)}
    <div class="hint" style="margin:0">${site ? "Подходят сайты с разметкой schema.org JobPosting (её используют многие сайты вакансий для поисковиков). hh.ru и kwork.ru здесь не подойдут: у них свои источники." : "Ленту обычно видно по значку RSS или в адресе вроде /feed, /rss, .xml."}</div></div>`;
}
const addSig = a => `${(a.url || "").trim()}|${(a.pattern || "").trim()}`;
const tgName = v => { v = String(v || "").trim(); const m = /^(?:https?:\/\/)?(?:www\.)?(?:t\.me|telegram\.me)\/(?:s\/)?([A-Za-z0-9_]+)\/?(?:\?.*)?$/i.exec(v); if (m) v = m[1]; v = v.replace(/^@/, ""); return /^[A-Za-z0-9_]{4,32}$/.test(v) ? v : ""; };

async function runCheck(slot, body, site) {
  if (SE.checking) return toast("Уже идёт проверка, дождитесь её");
  SE.checking = true;
  const set = v => { if (slot === "add") SE.add.res = v; else SE.checks[slot] = v; };
  set({loading: true, site});
  renderSources();
  try {
    const r = await api("/api/sources/check", body);
    set(r);
    if (slot === "add" && SE.add) SE.add.checked = addSig(SE.add);
  } catch (e) { set({error: e.message}); }
  SE.checking = false;
  renderSources();
}
async function saveAdd() {
  const a = SE.add, d = SE.d;
  try {
    let r, label;
    if (a.type === "tg") {
      const c = tgName(a.channel);
      if (!c) throw new Error("Имя канала: латинские буквы, цифры и _, от 4 до 32 символов. Можно @канал или ссылку t.me/канал");
      const cur = secByKey("telegram");
      const sec = clone(cur ? (SE.drafts.telegram || cur.section) : {channels: []});
      sec.channels = sec.channels || [];
      if (sec.channels.includes(c)) throw new Error(`Канал @${c} уже есть в списке`);
      sec.channels.push(c);
      r = await api("/api/sources", {key: "telegram", section: sec});
      delete SE.drafts.telegram;
      label = "канал @" + c; a.key = "telegram";
    } else if (a.type === "hh") {
      readHhForm($('[data-hhform="__add"]'), a.f);
      const q = hhFormDone(a.f), cur = secByKey("hh");
      const sec = clone(cur ? (SE.drafts.hh || cur.section) : {queries: []});
      sec.queries = (sec.queries || []).concat([q]);
      r = await api("/api/sources", {key: "hh", section: sec});
      delete SE.drafts.hh;
      label = "поиск hh.ru " + hhSummary(q); a.key = "hh";
    } else {
      const site = a.type === "site", url = (a.url || "").trim();
      const sec = site ? {use: "jsonld", pages: [url], link_pattern: (a.pattern || "").trim(), max_details: 20} : {use: "rss", feeds: [url]};
      let host = "";
      try { host = new URL(url).hostname.replace(/^www\./, ""); } catch (e) { /* проверит сервер */ }
      sec.title = (a.title || "").trim() || host;
      sec.enabled = true;
      r = await api("/api/sources", {section: sec});
      label = `${site ? "сайт" : "лента"} «${sec.title}»`; a.key = r.key;
    }
    applySources(r);
    SE.add = {type: "done", key: a.key, label};
    toast(r.backup ? `Добавили. Копия config.json до правки: ${r.backup}` : "Добавили в config.json", 4000);
    renderSources();
  } catch (e) { a.res = {error: e.message}; renderSources(); }
}
async function runFetch(key) {
  const s = secByKey(key);
  if (s && s.limited && !confirm(s.limited + "\n\nЗапустить сбор сейчас?")) return;
  try {
    const j = await api("/api/sources/fetch", {key, confirm: !!(s && s.limited)});
    S.jobs = S.jobs.filter(x => x.id !== j.id).concat(j);
    renderJobs();
    pollJobs();
    toast("Сбор запущен, ход видно в углу экрана");
  } catch (e) { fail(e); }
}
async function saveSection(k) {
  const s = secByKey(k), dr = clone(draft(k));
  delete SE.err[k];
  if (SE.extra[k] !== undefined) {
    let obj;
    try { obj = JSON.parse(SE.extra[k].trim() || "{}"); } catch (e) { SE.err[k] = "В «Дополнительно (JSON)» ошибка: " + e.message; return renderSources(); }
    if (!obj || typeof obj !== "object" || Array.isArray(obj)) { SE.err[k] = "«Дополнительно (JSON)»: нужен объект в фигурных скобках"; return renderSources(); }
    extraKeys(s, dr).forEach(x => { delete dr[x]; });
    Object.assign(dr, obj);
  }
  const st = SE.filt["s:" + k];
  if (st) {
    if (partChanged(st.inc, st.orig.include)) dr.filter_include = fvalue(st.inc);
    if (partChanged(st.exc, st.orig.exclude)) dr.filter_exclude = fvalue(st.exc);
  }
  try {
    const r = await api("/api/sources", {key: k, section: dr});
    applySources(r);
    SE.saved[k] = true;
    delete SE.drafts[k]; delete SE.extra[k]; delete SE.filt["s:" + k]; delete SE.hhForm[k];
    toast(r.created ? "Создали config.json из примера и сохранили" : r.backup ? `Сохранили. Копия до правки: ${r.backup}` : "Сохранили в config.json", r.backup ? 5000 : 2600);
  } catch (e) { SE.err[k] = e.message; }
  renderSources();
}
async function saveFilters() {
  const st = SE.filt.g, body = {};
  if (partChanged(st.inc, st.orig.include)) body.include = fvalue(st.inc);
  if (partChanged(st.exc, st.orig.exclude)) body.exclude = fvalue(st.exc);
  if (!Object.keys(body).length) return toast("Фильтры не менялись");
  try {
    const r = await api("/api/sources", {filters: body});
    applySources(r);
    const res = st.res;
    delete SE.filt.g;
    renderFilters();
    SE.filt.g.res = res;
    toast("Фильтры сохранены. Они сработают при следующем сборе", 3500);
  } catch (e) { st.err = e.message; }
  renderFilters();
}
async function testFilter(id) {
  const st = SE.filt[id], body = {include: fvalue(st.inc), exclude: fvalue(st.exc)};
  if (id.startsWith("s:")) body.key = id.slice(2);
  st.res = {loading: true};
  id === "g" ? renderFilters() : renderSources();
  try { st.res = await api("/api/sources/filter-test", body); st.err = ""; } catch (e) { st.res = {error: e.message}; }
  id === "g" ? renderFilters() : renderSources();
}
function addWordInput(chip, st, which, rerender) {
  chip.innerHTML = `<input class="chip-in" placeholder="Enter, чтобы добавить">`;
  const inp = $("input", chip);
  inp.focus();
  let done = false;
  const commit = () => {
    if (done) return;
    done = true;
    const p = st[which];
    inp.value.split(",").map(x => x.trim().replace(/\s+/g, " ")).filter(Boolean).forEach(t => { if (!p.words.some(w => w.t === t)) p.words.push({t, s: false, e: false}); });
    rerender();
  };
  inp.onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); commit(); } if (e.key === "Escape") { done = true; rerender(); } };
  inp.onblur = commit;
}

/* события блока настроек: один обработчик на весь #setBody, разметка перерисовывается частями */
function bindSettingsEditor() {
  const box = $("#setBody");
  box.addEventListener("click", async e => {
    const t = e.target, at = sel => t.closest(sel);
    let el;
    if ((el = at("[data-src]"))) {
      e.stopPropagation();
      try {
        const k = el.dataset.src, on = !el.classList.contains("on");
        const r = await api("/api/source", {key: k, enabled: on});
        if (SE.drafts[k]) SE.drafts[k].enabled = on;
        SE.d = await api("/api/sources");
        renderSources();
        toast(r.created ? "Создали config.json из примера и записали" : r.backup ? `Записали в config.json. Копия до правки: ${r.backup}` : "Записали в config.json", r.backup ? 5000 : 2600);
      } catch (err) { fail(err); }
      return;
    }
    if ((el = at("[data-toggle]"))) { const k = el.dataset.toggle; SE.open.has(k) ? SE.open.delete(k) : SE.open.add(k); delete SE.saved[k]; return renderSources(); }
    if (at("[data-addopen]")) { SE.add = {type: null}; renderSources(); $("#setSources").scrollIntoView({block: "start", behavior: "smooth"}); return; }
    if (at("[data-addclose]")) { SE.add = null; return renderSources(); }
    if ((el = at("[data-addtype]"))) {
      const ty = el.dataset.addtype;
      SE.add = {type: ty || null};
      if (ty === "hh") SE.add.f = {i: -1, q: {text: "", search_field: "name", schedule: "remote", search_period: "3", order_by: "publication_time", items_on_page: "50"}, custom: false};
      return renderSources();
    }
    if (at("[data-addcheck]")) {
      const a = SE.add;
      if (a.type === "tg") return runCheck("add", {kind: "telegram", channel: a.channel || ""});
      return runCheck("add", {kind: a.type, url: (a.url || "").trim(), link_pattern: (a.pattern || "").trim()}, a.type === "site");
    }
    if (at("[data-addsave]")) return saveAdd();
    if ((el = at("[data-ssave]"))) return saveSection(el.dataset.ssave);
    if ((el = at("[data-sfetch]"))) return runFetch(el.dataset.sfetch);
    if ((el = at("[data-sdel]"))) {
      const k = el.dataset.sdel, s = secByKey(k);
      if (!confirm(`Удалить источник «${s ? s.label : k}» из config.json? Уже собранные вакансии останутся.`)) return;
      try { const r = await api("/api/sources", {delete: k}); applySources(r); SE.open.delete(k); delete SE.drafts[k]; toast("Удалили из config.json"); renderSources(); } catch (err) { fail(err); }
      return;
    }
    if ((el = at("[data-scheck]"))) {
      const k = el.dataset.scheck, dr = draft(k), s = secByKey(k), site = s.editor === "site";
      const url = ((site ? dr.pages : dr.feeds) || [])[0] || "";
      if (!url) return toast("Сначала впишите ссылку");
      return runCheck("src:" + k, {kind: site ? "site" : "rss", url, link_pattern: dr.link_pattern || "", key: k}, site);
    }
    if ((el = at("[data-tgcheck]"))) { const k = el.dataset.tgcheck; return runCheck("tg:" + k, {kind: "telegram", channel: SE.tgIn[k] || "", key: k}); }
    if ((el = at("[data-tgadd]"))) {
      const k = el.dataset.tgadd, c = tgName(SE.tgIn[k]);
      if (!c) return toast("Имя канала: латинские буквы, цифры и _, от 4 до 32 символов. Можно @канал или ссылку t.me/канал", 5000);
      const dr = draft(k);
      dr.channels = dr.channels || [];
      if (!dr.channels.includes(c)) dr.channels.push(c);
      SE.tgIn[k] = "";
      toast(`@${c} в списке. Нажмите «Сохранить», чтобы записать`);
      return renderSources();
    }
    if ((el = at("[data-tgdel]"))) { const dr = draft(el.dataset.tgdel); dr.channels.splice(+el.dataset.n, 1); return renderSources(); }
    if ((el = at("[data-hhnew]"))) { SE.hhForm[el.dataset.hhnew] = {i: -1, q: {text: "", search_field: "name", schedule: "remote", search_period: "3", order_by: "publication_time", items_on_page: "50"}, custom: false}; return renderSources(); }
    if ((el = at("[data-hhedit]"))) {
      const k = el.dataset.hhedit, n = +el.dataset.n, q = clone(draft(k).queries[n]);
      SE.hhForm[k] = {i: n, q, custom: !!q.area && !SE.d.hh_areas.some(a => a[0] === String(q.area))};
      return renderSources();
    }
    if ((el = at("[data-hhdel]"))) { const dr = draft(el.dataset.hhdel); dr.queries.splice(+el.dataset.n, 1); return renderSources(); }
    if ((el = at("[data-hhcancel]"))) { delete SE.hhForm[el.dataset.hhcancel]; return renderSources(); }
    if ((el = at("[data-hhok]"))) {
      const k = el.dataset.hhok;
      if (k === "__add") return saveAdd();
      const f = SE.hhForm[k];
      readHhForm(el.closest("[data-hhform]"), f);
      try { hhFormDone(f); } catch (err) { return toast(err.message, 4000); }
      const dr = draft(k);
      dr.queries = dr.queries || [];
      if (f.i < 0) dr.queries.push(f.q); else dr.queries[f.i] = f.q;
      delete SE.hhForm[k];
      toast("Поиск изменён. Нажмите «Сохранить», чтобы записать");
      return renderSources();
    }
    if ((el = at("[data-hbnew]"))) { const dr = draft(el.dataset.hbnew); dr.queries = (dr.queries || []).concat([{q: "", remote: "true"}]); return renderSources(); }
    if ((el = at("[data-hbdel]"))) { const dr = draft(el.dataset.hbdel); dr.queries.splice(+el.dataset.n, 1); return renderSources(); }
    /* фильтры */
    const fb = at("[data-fid]");
    if (fb) {
      const id = fb.dataset.fid, which = fb.dataset.fp, st = SE.filt[id], p = st[which];
      const rer = () => (id === "g" ? renderFilters() : renderSources());
      if (at("[data-fmode]")) {
        if (p.mode === "words") { p.regex = wordsRegex(p.words, which === "inc" ? "" : "(?!)"); p.mode = "regex"; }
        else {
          const w = regexWords(p.regex);
          if (!w) return toast("Это выражение не разложить на слова: в нём спецсимволы. Оставьте режим регулярного выражения", 5000);
          p.words = w; p.mode = "words"; p.can = true;
        }
        return rer();
      }
      if ((el = at("[data-fx]"))) { p.words.splice(+el.dataset.fx, 1); return rer(); }
      if ((el = at("[data-fadd]"))) { if (!$("input", el)) addWordInput(el, st, which, rer); return; }
      if ((el = at("[data-fk]")) && !at("input")) { const w = p.words[+el.dataset.fk]; const on = !(w.s && w.e); w.s = on; w.e = on; return rer(); }
    }
    if (at("[data-fsave]")) return saveFilters();
    if ((el = at("[data-ftest]"))) return testFilter(el.dataset.ftest);
    if ((el = at("[data-tplins]"))) {
      const ta = $("#tplText");
      if (!ta || ta.readOnly) return;
      const ins = "{" + el.dataset.tplins + "}", a = ta.selectionStart, b = ta.selectionEnd;
      ta.value = ta.value.slice(0, a) + ins + ta.value.slice(b);
      ta.focus(); ta.setSelectionRange(a + ins.length, a + ins.length);
      return;
    }
    if (at("#tplSave")) return saveTemplate();
  });
  box.addEventListener("input", e => {
    const t = e.target, d = t.dataset;
    if (d.addin && SE.add) { SE.add[d.addin] = t.value; return; }
    if (d.tgin !== undefined) { SE.tgIn[d.tgin] = t.value; return; }
    if (d.slist) { draft(d.slist)[d.lf] = t.value.split("\n").map(x => x.trim()).filter(Boolean); return; }
    if (d.stitle) { const v = t.value.trim(); if (v) draft(d.stitle).title = v; else delete draft(d.stitle).title; return; }
    if (d.spat) { draft(d.spat).link_pattern = t.value.trim(); return; }
    if (d.smax) { const n = parseInt(t.value, 10); if (n > 0) draft(d.smax).max_details = n; return; }
    if (d.sextra) { SE.extra[d.sextra] = t.value; return; }
    if (d.hb) { const f = t.closest("[data-habr]"); readHabr(f, draft(f.dataset.habr).queries[+f.dataset.n]); return; }
    if (d.frx !== undefined) { const fb = t.closest("[data-fid]"); SE.filt[fb.dataset.fid][fb.dataset.fp].regex = t.value; return; }
  });
  box.addEventListener("change", e => {
    const t = e.target;
    if (t.dataset.hq === "area_sel") {
      const form = t.closest("[data-hhform]"), k = form.dataset.hhform, f = k === "__add" ? SE.add.f : SE.hhForm[k];
      readHhForm(form, f);
      if (f.custom) f.q.area = "";
      renderSources();
    } else if (t.dataset.hb === "remote") {
      const f = t.closest("[data-habr]");
      readHabr(f, draft(f.dataset.habr).queries[+f.dataset.n]);
    }
  });
  box.addEventListener("keydown", e => {
    if (e.key !== "Enter") return;
    const d = e.target.dataset;
    if (d.tgin !== undefined) { e.preventDefault(); $(`[data-tgadd="${CSS.escape(d.tgin)}"]`).click(); }
    else if (d.addin === "channel") { e.preventDefault(); $("[data-addcheck]").click(); }
  });
}

/* ---------- шаблон письма (режим «без ИИ») ---------- */
function tplCard(t) {
  if (!t) return "";
  const miss = Object.entries(t.values || {}).filter(([, v]) => !v).map(([k]) => "{" + k + "}");
  return `<div class="card wide" id="setTemplate"><div class="card-h"><h3>Шаблон письма</h3><div class="r"><span class="faint" style="font-size:12px">для режима «Без ИИ»</span></div></div><div class="card-b">
   <div class="muted" style="font-size:13.5px;line-height:1.55">Кнопка «Черновик по шаблону» в ленте собирает письмо из этого шаблона, вашего профиля и вакансии. Факты берутся из резюме дословно: строки-пункты, где есть навыки из вакансии. Если чего-то нет, строка с пустым местом убирается. Нажмите на плейсхолдер, чтобы вставить его в текст.</div>
   <div class="chips" style="margin:12px 0 10px">${t.placeholders.map(p => `<span class="chip pick" data-tplins="${esc(p)}" title="${esc(PH_HINT[p] || "")}">{${esc(p)}}</span>`).join("")}</div>
   <textarea class="input area" id="tplText" rows="16" spellcheck="false" ${t.demo ? "readonly" : ""}>${esc(t.text)}</textarea>
   ${miss.length ? `<div class="hintbox warn">${svg("alert")}<span>В profile/rules.md не нашлось: ${esc(miss.join(", "))}. В письме эти места останутся пустыми. Имя, роль и стаж пишутся в разделе «Кто я», контакты и подпись в «Контакты и подпись».</span></div>` : ""}
   <div class="sfoot"><button class="btn sm primary" id="tplSave" ${t.demo ? `disabled title="В демо шаблон не сохраняется"` : ""}>${svg("save")}Сохранить шаблон</button><span class="faint mono" style="font-size:11.5px">${esc(t.path)}${t.exists ? "" : " · файла ещё нет, показан пример"}</span></div>
  </div></div>`;
}
async function saveTemplate() {
  try {
    const r = await api("/api/letter-template", {text: $("#tplText").value});
    SE.tpl = r;
    toast(r.unknown && r.unknown.length ? `Сохранили. Незнакомые плейсхолдеры останутся как есть: ${r.unknown.map(x => "{" + x + "}").join(", ")}` : "Шаблон сохранён в profile/letter-template.md", 4500);
  } catch (e) { fail(e); }
}
async function tplLetter(file) {
  try {
    const r = await api("/api/letter/template", {file});
    toast(r.hints.length ? "Черновик готов. Над письмом подсказки, что дописать в профиль" : "Черновик по шаблону готов: перечитайте и поправьте", 4500);
    await Promise.all([loadItems(), loadApps()]);
    renderSide();
    location.hash = "#letter/" + r.letter;
  } catch (e) { fail(e); }
}
function tplNote(d) {
  const f = d.facts;
  if (!f || f.generator !== "template") return "";
  const hints = Array.isArray(f.hints) && f.hints.length ? `<ul class="exl">${f.hints.map(h => `<li>${esc(h)}</li>`).join("")}</ul>` : "";
  return `<div class="hintbox warn tplnote">${svg("alert")}<div><b>Собрано по шаблону без ИИ: перечитайте и поправьте.</b> Факты взяты из резюме дословно, остальное из шаблона. <a href="#settings/setTemplate">Изменить шаблон</a>${hints}</div></div>`;
}

/* ---------- своя нейросеть: форма подключения (настройки и онбординг) ---------- */
const AID = {};  // черновики формы по режимам: {local: {preset, base_url, model}, api: {...}}
function aiDraft(mode, ai) {
  if (!AID[mode]) { const c = ai[mode]; AID[mode] = {preset: c.preset, base_url: c.base_url, model: c.model, dirty: false}; }
  return AID[mode];
}
function outNote(mode, ai) {
  if (mode === "claude") return "Наружу: резюме, правила, вакансии и письма уходят в Claude (Anthropic) целиком, вместе с именем и контактами. Агенты Claude Code сами читают файлы, поэтому маскирования в этом режиме нет.";
  if (mode === "local") return "Наружу ничего не уходит: модель работает на этом компьютере, адрес только 127.0.0.1 или localhost.";
  if (mode === "api") {
    const label = ai && ai.api ? ai.api.label : "";
    return `Провайдеру${label ? " (" + esc(label) + ")" : ""} уходят текст вакансии, ваши правила (rules.md) и резюме, при проверке фактов ещё и письмо. Перед отправкой телефоны, e-mail, Telegram, ссылки и имя из «Кто я» заменяются метками [телефон], [email], [telegram], [ссылка], [имя], а в готовое письмо подставляются обратно уже на этом компьютере. Остальной текст резюме (места работы, проекты, город) уходит как есть. Ключ лежит в state/secrets.json с правами 600 и отправляется только на указанный адрес.`;
  }
  return "Наружу ничего не уходит: балл считается по словам на этом компьютере.";
}
function aiForm(mode, ai) {
  const f = aiDraft(mode, ai), p = ai.presets[f.preset] || {}, ks = ai[mode].key || {};
  const sameKey = !f.dirty || f.base_url === ai[mode].base_url;
  const presets = Object.entries(ai.presets).filter(([, v]) => v.modes.includes(mode));
  const keyField = p.key === "no" ? "" : `<div class="field"><label>Ключ API${p.key === "optional" ? " (если сервер его просит)" : ""}</label>
     <div class="airow"><input class="input mono" type="password" autocomplete="off" spellcheck="false" data-ai="key" placeholder="${esc(ks.saved && sameKey ? "ключ сохранён, " + ks.hint : "вставьте ключ")}">${ks.saved && sameKey ? `<button class="btn sm ghost" data-ai-clear title="Удалить ключ из state/secrets.json">${svg("x")}Удалить</button>` : ""}</div>
     <div class="hint">Хранится в state/secrets.json (права 600), в браузер не возвращается. Привязан к адресу: на другой адрес не уйдёт.</div></div>`;
  const help = f.preset === "ollama" ? `<div class="flabel" style="margin-top:12px">Если Ollama ещё нет (ничего не ставим сами, команды для терминала):</div>${codebox("brew install ollama")}${codebox("ollama pull qwen2.5:7b")}<div class="hint">Потом откройте приложение Ollama или выполните <code>ollama serve</code>. Промпт с резюме длинный: если ответы обрезаются, запускайте <code>OLLAMA_CONTEXT_LENGTH=16384 ollama serve</code>. Модель 7B работает и на ноутбуке, но пишет слабее облачных.</div>`
    : f.preset === "lmstudio" ? `<div class="hint" style="margin-top:10px">В LM Studio загрузите модель и включите сервер (Developer, Start Server, порт 1234). Имя модели как в списке LM Studio.</div>`
      : f.preset === "custom" ? `<div class="hint" style="margin-top:10px">Любой OpenAI-совместимый сервер: адрес до /v1, запросы идут на /chat/completions. ${mode === "local" ? "Только 127.0.0.1 или localhost." : "Только https:// (или http:// на 127.0.0.1)."}</div>` : "";
  return `<div class="aiform" data-mode="${mode}">
    <div class="field"><label>Провайдер</label><select class="input" data-ai="preset">${presets.map(([k, v]) => `<option value="${k}" ${k === f.preset ? "selected" : ""}>${esc(v.label)}</option>`).join("")}</select></div>
    <div class="field"><label>Адрес API</label><input class="input mono" data-ai="base_url" spellcheck="false" value="${esc(f.base_url)}" placeholder="${mode === "local" ? "http://127.0.0.1:11434/v1" : "https://…/v1"}"></div>
    <div class="field"><label>Модель</label><input class="input mono" data-ai="model" spellcheck="false" value="${esc(f.model)}" placeholder="${esc(p.model || "имя модели")}"></div>
    ${keyField}
    <div class="airow"><button class="btn sm primary" data-ai-save>${svg("save")}Сохранить</button><button class="btn sm" data-ai-test>${svg("refresh")}Проверить подключение</button></div>
    <div class="aires"></div>${help}</div>`;
}
function bindAiForm(box, mode, after) {
  const form = $(".aiform", box);
  if (!form) return;
  const f = AID[mode], res = $(".aires", form);
  const show = (cls, html) => { res.innerHTML = `<div class="hintbox ${cls}">${svg(cls === "ok" ? "check" : "alert")}<span>${html}</span></div>`; };
  $$("[data-ai]", form).forEach(el => {
    const k = el.dataset.ai;
    if (k === "preset") el.onchange = () => {
      const p = S.aiPresets[el.value] || {};
      Object.assign(f, {preset: el.value, base_url: p.base_url || "", model: p.model || "", dirty: true});
      after(true);
    };
    else if (k !== "key") el.oninput = () => { f[k] = el.value.trim(); f.dirty = true; };
  });
  const save = async (quiet, extra = {}) => {
    const key = ($("[data-ai=key]", form) || {}).value || "";
    const r = await api("/api/ai", {mode, preset: f.preset, base_url: f.base_url, model: f.model, key: key.trim(), activate: true, ...extra});
    S.aiPresets = r.presets;
    AID[mode] = null; aiDraft(mode, r);
    if (!quiet) toast(key ? "Сохранили. Ключ записан в state/secrets.json" : "Сохранили настройки");
    return r;
  };
  $("[data-ai-save]", form).onclick = async () => { try { await save(false); after(); } catch (e) { show("bad", esc(e.message)); } };
  const clr = $("[data-ai-clear]", form);
  if (clr) clr.onclick = async () => { try { await save(true, {key: "", clear_key: true}); toast("Ключ удалён"); after(); } catch (e) { fail(e); } };
  $("[data-ai-test]", form).onclick = async e => {
    const b = e.currentTarget;
    b.disabled = true; b.innerHTML = `<span class="spin"></span>Проверяем…`;
    try {
      await save(true);
      const r = await api("/api/ai/test", {mode});
      await after();
      const out = $(".aiform[data-mode=" + mode + "] .aires");
      if (out) out.innerHTML = `<div class="hintbox ok">${svg("check")}<span>Подключение работает: ${esc(r.label)} · ${esc(r.model)} ответила за ${fmt(r.seconds)} с: «${esc(r.reply)}»</span></div>`;
    } catch (err) {
      await after();
      const out = $(".aiform[data-mode=" + mode + "] .aires");
      if (out) out.innerHTML = `<div class="hintbox bad">${svg("alert")}<span>${esc(err.message)}</span></div>`;
    }
  };
}

/* ================= ОНБОРДИНГ ================= */
const OB = {loaded: false, step: 1, data: null, text: "", file: null, showPaste: false, preview: null, skills: [], removed: [], form: null, mode: "claude", backups: []};
const MAIN_LANGS = ["Python", "Django", "FastAPI", "Flask", "Go", "Java", "Kotlin", "JavaScript", "TypeScript", "React", "Vue", "Node.js", "PHP", "Laravel", "C++", "C#", "Rust", "Ruby", "1С"];
async function showOnb(step) {
  if (!OB.loaded) {
    try { OB.data = await api("/api/onboarding"); } catch (e) { return fail(e); }
    OB.loaded = true;
    OB.text = OB.data.resume || "";
    OB.showPaste = !!OB.text;
    OB.preview = OB.data.preview;
    OB.skills = OB.preview ? [...OB.preview.skills] : [];
    OB.mode = (OB.data.settings || {}).ai_mode || "claude";
  }
  OB.step = Math.max(1, Math.min(3, step || 1));
  $$(".st").forEach(s => {
    const k = +s.dataset.step;
    s.classList.toggle("on", k === OB.step); s.classList.toggle("done", k < OB.step);
    $(".n", s).innerHTML = k < OB.step ? svg("check") : k;
  });
  $$(".st-line").forEach(l => l.classList.toggle("done", +l.dataset.line < OB.step));
  $("#wBack").disabled = OB.step === 1;
  $("#wMid").textContent = ["", "Шаг 1 из 3 · дальше: что ищем", "Шаг 2 из 3 · дальше: ИИ-помощник", "Шаг 3 из 3 · всё готово к первому сбору"][OB.step];
  $("#wNext").innerHTML = OB.step === 3 ? svg("check") + "Начать поиск" : "Далее" + svg("right");
  if (OB.step === 2 && !OB.form) OB.form = defaultForm();
  $("#obBody").innerHTML = OB.step === 1 ? obStep1() : OB.step === 2 ? obStep2() : obStep3();
  $("#obBody").scrollTop = 0;
  icons($("#obBody"));
  bindOb();
}
function chipsHtml(list, arr, acc) {
  return `<div class="chips" data-list="${list}">${arr.map((v, k) => `<span class="chip ${acc ? "acc" : ""}">${esc(v)}<span class="x" data-k="${k}" title="Убрать">${svg("x")}</span></span>`).join("")}<span class="chip add" data-add="${list}">${svg("plus")}${{skills: "навык", stack: "навык", include: "слово", exclude: "слово"}[list]}</span></div>`;
}
function obStep1() {
  const p = OB.preview, f = OB.file;
  const prev = p && OB.text.trim() ? `
    <div class="prof"><div class="ava">${esc(initials(p.first_line))}</div><div style="flex:1;min-width:0"><h2>${esc(p.first_line || "Имя не найдено")}</h2><p>первая строка резюме · ${p.lines} ${plural(p.lines, "строка", "строки", "строк")} · ${p.chars} знаков</p></div></div>
    <div class="facts"><div class="fact"><small>Навыков найдено</small><b>${p.skills.length}</b></div><div class="fact"><small>Откуда</small><b>${f ? esc(short(f.name, 22)) : OB.data.resume_exists && OB.text === OB.data.resume ? "profile/" : "вставлено"}</b></div><div class="fact"><small>Сохраним в</small><b>resume-short.md</b></div></div>
    <div class="flabel">Навыки <span class="faint" style="font-weight:400">· нажмите ×, чтобы убрать; на шаге 2 станут стеком</span></div>
    ${chipsHtml("skills", OB.skills)}
    <div class="note-i">${svg("shield")}<span>Проверьте, всё ли верно. Оценка и письма опираются только на резюме: чего в нём нет, того не будет и в письме. Навыки ищем по словарю популярных технологий, без ИИ.</span></div>`
    : `<div class="empty" style="padding:40px 10px"><b>Здесь появится разбор</b>Загрузите файл или вставьте текст резюме слева: покажем имя из первой строки и найденные навыки.</div>`;
  return `<div class="step s1 on">
   <div class="card"><div class="card-h"><h3>Загрузите резюме</h3></div><div class="card-b">
     <div class="drop" id="drop"><div class="ic">${svg("upload")}</div><h4>Перетащите файл сюда</h4><p>или выберите на компьютере</p>
       <div class="fmts"><span>PDF</span><span>DOCX</span><span>TXT</span><span>MD</span></div><button class="btn" id="pick">Выбрать файл</button>
       <input type="file" id="file" accept=".pdf,.docx,.txt,.md" hidden></div>
     ${f ? `<div class="filerow"><div class="fico">${esc((f.name.split(".").pop() || "").toUpperCase().slice(0, 4))}</div><div style="flex:1;min-width:0"><div class="t">${esc(f.name)}</div><div class="m">${Math.max(1, Math.round(f.size / 1024))} КБ · ${esc(f.how)}</div></div><div class="ok-ic">${svg("check")}</div></div>` : ""}
     <div class="or">или</div>
     <div class="alt" id="pasteT"><div class="ai">${svg("clip")}</div><div><b>Вставить текстом</b><span>Скопируйте резюме откуда угодно</span></div><i class="go-r">${svg(OB.showPaste ? "down" : "right")}</i></div>
     <div class="pastebox" ${OB.showPaste ? "" : "hidden"}><textarea id="resText" placeholder="Вставьте текст резюме: имя в первой строке, дальше опыт и навыки">${esc(OB.text)}</textarea>
       <div class="hint">Сохраним как есть в profile/resume-short.md. Markdown можно, но не обязательно.</div></div>
     ${OB.data.demo ? `<div class="hintbox warn">${svg("alert")}<span>Демо-режим: можно пройти шаги и посмотреть, но резюме и профиль не сохраняются. Свой профиль настраивается при запуске без --demo.</span></div>` : ""}
     ${OB.data.resume_exists ? `<div class="hintbox">${svg("alert")}<span>profile/resume-short.md уже есть${OB.text === OB.data.resume ? ", текст выше из него" : ""}. Если текст изменится, старый файл сохраним рядом с пометкой .bak-&lt;время&gt;.</span></div>` : ""}
     ${OB.data.resume_link ? `<div class="hintbox warn">${svg("link")}<span>profile/resume-short.md сейчас ссылка на <b>${esc(OB.data.resume_link)}</b>. Если текст изменится, ссылку заменим обычным файлом с новым текстом: файл по ссылке останется как был, но правки в нём перестанут попадать в профиль.</span></div>` : ""}
     <div class="privacy">${svg("lock")}<div>Резюме лежит в папке на вашем компьютере. Наружу оно уходит только в ИИ, который вы выберете на третьем шаге.</div></div>
   </div></div>
   <div class="card"><div class="card-h"><h3>Что мы поняли из резюме</h3><div class="r"><span class="vd acc">по словарю, без ИИ</span></div></div><div class="card-b" id="obPrev">${prev}</div></div>
  </div>`;
}
function defaultForm() {
  // при повторной настройке берём роль, грейд, формат, город и зарплату из profile/rules.md, чтобы их не сбросить
  const d = OB.data, me = d.me || {}, pr = d.prefs || {};
  const name = me.name || (OB.preview && OB.preview.first_line) || "";
  const langs = OB.skills.filter(s => MAIN_LANGS.includes(s));
  const role = pr.role || me.role_only || (langs.includes("Python") ? "Python-разработчик (Backend)" : langs[0] ? `${langs[0]}-разработчик` : "");
  const include = d.config_exists && d.include.length ? d.include : (langs.slice(0, 4).map(x => x.toLowerCase()).concat(/back|бэк|бек/i.test(role) ? ["backend", "бэкенд"] : []));
  const sources = {};
  d.sources.forEach(s => { sources[s.key] = s.enabled; });
  return {name, role, grades: pr.grades ? [...pr.grades] : ["Middle"], formats: pr.formats && pr.formats.length ? [...pr.formats] : ["удалёнка"],
    city: pr.city || me.city || "", salary: pr.salary || "",
    stack: OB.skills.length ? [...OB.skills] : [...d.stack], include: include.length ? include : [...d.include], exclude: [...d.exclude],
    telegram: d.contacts.telegram || "", email: d.contacts.email || "", phone: d.contacts.phone || "",
    freelance: pr.freelance != null ? pr.freelance : d.sources.some(s => s.kind === "заказ" && s.enabled),
    relocate: pr.relocate != null ? pr.relocate : true, sources};
}
function obStep2() {
  const f = OB.form, d = OB.data;
  const pick = (key, vals, labels) => `<div class="chips">${vals.map((v, k) => `<span class="chip pick ${f[key].includes(v) ? "on" : ""}" data-pick="${key}" data-v="${esc(v)}">${esc(labels ? labels[k] : v)}</span>`).join("")}</div>`;
  const on = Object.values(f.sources).filter(Boolean).length;
  const exist = [d.rules_exists && "profile/rules.md", d.config_exists && "config.json"].filter(Boolean);
  return `<div class="step s2 on">
   <div class="card"><div class="card-h"><h3>Что ищем</h3><div class="r"><span class="faint" style="font-size:12px">предложено по резюме</span></div></div><div class="card-b">
     <div class="grid2"><div class="field"><label>Имя и фамилия (для подписи)</label><input class="input ob-in" data-f="name" value="${esc(f.name)}" placeholder="Мария Котова"></div>
       <div class="field"><label>Роль</label><input class="input ob-in" data-f="role" value="${esc(f.role)}" placeholder="Python-разработчик (Backend)"></div></div>
     <div class="two f-block f-row" style="grid-template-columns:minmax(0,2.3fr) minmax(170px,1fr)"><div><div class="flabel">Грейд <em>· ничего не выбрано: любой</em></div>${pick("grades", ["Junior", "Middle", "Middle+", "Senior", "Lead"])}</div>
       <div><div class="flabel">Зарплата от</div><input class="input num" data-f="salary" value="${esc(f.salary)}" placeholder="например, 200 000 ₽" style="width:170px"><div class="hint">Вакансии ниже не прячем, просто учитываем в оценке</div></div></div>
     <div class="two f-block"><div><div class="flabel">Формат</div>${pick("formats", ["удалёнка", "гибрид", "офис"], ["Удалёнка", "Гибрид", "Офис"])}</div>
       <div><div class="flabel">Город для офиса и гибрида</div><input class="input ob-in" data-f="city" value="${esc(f.city)}" placeholder="например, Казань"></div></div>
     <div class="f-block"><div class="flabel">Стек <em>· сильные стороны, плюс к баллу</em></div>${chipsHtml("stack", f.stack)}</div>
     <div class="f-block"><div class="flabel">Ключевые слова поиска <em>· вакансия попадёт в ленту, если слово есть в названии</em></div>${chipsHtml("include", f.include, true)}<div class="hint">Для hh.ru станет запросом «${esc(f.include.slice(0, 8).join(" OR ") || "…")}».</div></div>
     <div class="f-block"><div class="flabel">Не показывать, если в названии есть <em>· слова-исключения</em></div>${chipsHtml("exclude", f.exclude)}<div class="hint">Слово ищется как часть названия: «тестиров» отсечёт и «тестировщик», и «тестирование». «1c (лат.)» это то же слово, набранное латиницей.</div></div>
     <div class="f-block"><div class="flabel">Контакты для писем</div><div class="grid2" style="grid-template-columns:1fr 1fr 1fr">
       <input class="input ob-in" data-f="telegram" value="${esc(f.telegram)}" placeholder="Telegram, например @username"><input class="input ob-in" data-f="email" value="${esc(f.email)}" placeholder="e-mail"><input class="input ob-in" data-f="phone" value="${esc(f.phone)}" placeholder="телефон"></div></div>
     <div class="f-block" style="margin-top:14px">
       <div class="opt-row"><div><b>Фриланс и частичная занятость</b><span>Проекты и подработка рядом с основной работой, включает биржи заказов</span></div><span class="sw ${f.freelance ? "on" : ""}" data-flag="freelance"></span></div>
       <div class="opt-row"><div><b>Офис в другом городе</b><span>Показывать, но снижать балл (готов к переезду)</span></div><span class="sw ${f.relocate ? "on" : ""}" data-flag="relocate"></span></div>
     </div>
   </div></div>
   <div class="card"><div class="card-h"><h3>Где искать</h3><div class="r"><span class="faint" style="font-size:12px">${on} из ${d.sources.length} включены</span></div></div><div class="card-b">
     ${d.sources.map(s => { const en = !!f.sources[s.key] && (s.kind !== "заказ" || f.freelance); return `<div class="src ${en ? "" : "off"}"><div class="lg">${esc(s.logo)}</div><div class="nm"><b>${esc(s.label)}</b><span>${esc(s.note)}${s.kind === "заказ" ? " · нужен фриланс" : ""}</span></div><span class="sw ${en ? "on" : ""}" data-srcob="${esc(s.key)}"></span></div>`; }).join("")}
     <div class="flabel" style="margin-top:18px">Как часто собирать</div>
     <div class="hint" style="margin-top:0">Раз в день, командой <code>python3 scripts/fetch.py</code> или по расписанию (подсказка в настройках). Сайты не любят частые запросы.</div>
     ${d.demo ? `<div class="hintbox warn">${svg("alert")}<span>Демо-режим: «Далее» покажет следующий шаг, но ничего не сохранит.</span></div>`
       : exist.length ? `<div class="hintbox warn bak-note">${svg("alert")}<span>${exist.join(" и ")} уже есть. При сохранении заменим, а старые файлы оставим рядом как .bak-&lt;время&gt;.${d.config_exists ? " В config.json поменяем только слова, источники и текст первого запроса hh, остальные настройки останутся." : ""}</span></div>` : `<div class="hintbox">${svg("file")}<span>Сохраним profile/rules.md (правила для агентов) и config.json (настройки сборщика).</span></div>`}
   </div></div>
  </div>`;
}
function obStep3() {
  const c = OB.data.claude, mode = OB.mode, repo = S.sum.repo_root;
  return `<div class="step s3 on">
   ${OB.backups.length ? `<div class="hintbox ok" style="margin:0">${svg("check")}<span>Сохранили. Старые файлы остались рядом: ${OB.backups.map(esc).join(", ")}</span></div>` : ""}
   <div class="modes">
    <div class="mode ${mode === "claude" ? "on" : ""}" data-mode="claude"><div class="top"><div class="mi">${svg("term")}</div><span class="vd go">Рекомендуем</span><span class="radio"></span></div>
      <h4>Claude Code на этом компьютере</h4>
      <p>Если у вас есть подписка Claude. Оценку, письма и проверку фактов делают агенты из .claude/agents/ прямо у вас. Ключи не нужны.</p>
      ${c.found ? `<div class="found"><span class="ok-ic">${svg("check")}</span><span><b>Найден</b> <span class="muted">· ${esc(c.version || "версия не определилась")}</span></span><a href="#" id="obCheck" style="margin-left:auto;font-size:12.5px">Проверить</a></div>`
        : `<div class="notfound">${svg("alert")}<span>Не найден на этом компьютере</span><a href="#" id="obCheck" style="margin-left:auto;font-size:12.5px">Проверить</a></div>`}
      <div><div class="flabel" style="margin-bottom:5px">${c.found ? "Если Claude Code перестанет находиться, установите заново:" : "Установите и войдите в аккаунт:"}</div>${codebox("npm install -g @anthropic-ai/claude-code")}<div class="hint">Потом в терминале: <code>claude</code>, вход в аккаунт Claude. Затем «Проверить».</div></div>
      ${repo ? "" : `<div class="hintbox warn" style="margin-top:0">${svg("alert")}<span>Сейчас открыты данные не из корня репозитория (демо или --root): Claude Code здесь не запустится. Подойдёт локальная модель или облачный API.</span></div>`}
    </div>
    <div class="mode ${mode === "local" ? "on" : ""}" data-mode="local"><div class="top"><div class="mi">${svg("db")}</div><span class="vd go">Бесплатно</span><span class="radio"></span></div>
      <h4>Локальная модель</h4>
      <p>Ollama или LM Studio на этом компьютере. Ничего не уходит в сеть. Модели 7-8B пишут слабее облачных, письма придётся править больше.</p>
    </div>
    <div class="mode ${mode === "api" ? "on" : ""}" data-mode="api"><div class="top"><div class="mi">${svg("key")}</div><span class="radio"></span></div>
      <h4>Облачный API</h4>
      <p>Свой ключ OpenAI, OpenRouter, DeepSeek, Anthropic или другого сервиса. Платите за использование. Контакты и имя перед отправкой заменяются метками.</p>
    </div>
    <div class="mode ${mode === "none" ? "on" : ""}" data-mode="none"><div class="top"><div class="mi">${svg("type")}</div><span class="radio"></span></div>
      <h4>Без ИИ</h4>
      <p>Балл считаем по совпадению технологий из вашего профиля с текстом вакансии. Черновик письма собирается по шаблону из строк резюме, дальше правите сами, проверка стиля подсветит тире и штампы.</p>
      <p style="font-size:12.5px">Бесплатно, ничего не уходит в сеть. ИИ можно подключить позже в настройках.</p>
    </div>
   </div>
   ${mode === "local" || mode === "api" ? `<div class="card" id="obAI"><div class="card-h"><h3>Подключение: ${esc(AI_LABEL[mode])}</h3></div><div class="card-b">${aiForm(mode, OB.data.ai)}<div class="hintbox ${mode === "api" ? "warn" : ""}">${svg("shield")}<span>${outNote(mode, OB.data.ai)}</span></div>${OB.data.demo ? `<div class="hintbox warn">${svg("alert")}<span>Демо-режим: настройки подключения сохранятся только во временной копии и пропадут при выходе.</span></div>` : ""}</div></div>`
     : mode === "claude" ? `<div class="hintbox warn" style="margin:0">${svg("shield")}<span>${outNote("claude")}</span></div>` : ""}
   <div class="card"><div class="card-h"><h3>Что даёт каждый режим</h3></div><div class="card-b" style="padding-top:8px">
    <table class="cmp"><thead><tr><th></th>${["claude", "local", "api", "none"].map(m => `<th class="${mode === m ? "sel" : ""}">${AI_LABEL[m]}</th>`).join("")}</tr></thead><tbody>
     ${[["Оценка вакансий", ["понимает смысл, а не слова", 3], ["зависит от модели, 7B грубее", 2], ["зависит от модели", 3], ["совпадение слов", 1]],
        ["Сопроводительные письма", ["под вакансию, по вашим правилам", 3], ["черновик, править больше", 2], ["под вакансию", 3], ["по шаблону, без подстройки", 1]],
        ["Проверка фактов", ["каждое утверждение", 3], ["цитаты сверяет код", 2], ["цитаты сверяет код", 2], ["только стиль", 0]],
        ["Сколько стоит", ["входит в подписку", -1], ["бесплатно, нужен мощный компьютер", -1], ["по использованию", -1], ["бесплатно", -1]],
        ["Куда уходит резюме", ["в Claude целиком", -1], ["никуда", -1], ["провайдеру, без контактов и имени", -1], ["никуда", -1]]].map(r => {
        const lv = n => n < 0 ? "" : `<span class="lvl">${[0, 1, 2].map(x => `<i class="${x < n ? "f" : ""}"></i>`).join("")}</span>`;
        return `<tr><td>${r[0]}</td>${["claude", "local", "api", "none"].map((m, k) => `<td class="${mode === m ? "sel" : ""}">${lv(r[k + 1][1])}${r[k + 1][0]}</td>`).join("")}</tr>`;
      }).join("")}
    </tbody></table></div></div>
  </div>`;
}
let prevTimer = null;
function updatePreview() {
  clearTimeout(prevTimer);
  prevTimer = setTimeout(async () => {
    try {
      OB.preview = await api("/api/onboarding/preview", {text: OB.text});
      OB.skills = OB.preview.skills.filter(s => !OB.removed.includes(s)).concat(OB.skills.filter(s => !OB.preview.skills.includes(s) && OB.added && OB.added.includes(s)));
      OB.form = null;
      const box = $("#obPrev");
      if (box && OB.step === 1) { const tmp = document.createElement("div"); tmp.innerHTML = obStep1(); box.innerHTML = $("#obPrev", tmp).innerHTML; bindChips(); }
    } catch (e) { /* молча */ }
  }, 400);
}
async function uploadFile(file) {
  if (!file) return;
  if (file.size > 10 * 1024 * 1024) return toast("Файл больше 10 МБ", 4000);
  const data = await new Promise((ok, bad) => { const r = new FileReader(); r.onload = () => ok(String(r.result).split(",")[1] || ""); r.onerror = bad; r.readAsDataURL(file); });
  try {
    const d = await api("/api/onboarding/extract", {name: file.name, data});
    OB.text = d.text; OB.file = {name: d.name, size: d.size, how: d.how === "как есть" ? "прочитан как есть" : "текст достали через " + d.how};
    OB.preview = d; OB.skills = d.skills.filter(s => !OB.removed.includes(s)); OB.showPaste = true; OB.form = null;
    showOnb(1);
    toast("Резюме прочитано. Проверьте текст и навыки");
  } catch (e) { OB.showPaste = true; showOnb(1); toast(e.message, 7000); }
}
function obArr(list) { return list === "skills" ? OB.skills : OB.form[list]; }
function bindChips() {
  $$("#obBody .chips[data-list] .x").forEach(x => x.onclick = () => {
    const list = x.closest("[data-list]").dataset.list, arr = obArr(list), v = arr[+x.dataset.k];
    arr.splice(+x.dataset.k, 1);
    if (list === "skills") { OB.removed.push(v); OB.form = null; }
    showOnb(OB.step);
  });
  $$("#obBody .chip.add").forEach(add => add.onclick = () => {
    if ($("input", add)) return;
    add.innerHTML = `<input class="chip-in" placeholder="Enter, чтобы добавить">`;
    const inp = $("input", add);
    inp.focus();
    const commit = () => {
      const v = inp.value.trim(), list = add.dataset.add;
      if (v) { const arr = obArr(list); if (!arr.includes(v)) arr.push(v); if (list === "skills") { OB.added = (OB.added || []).concat(v); OB.form = null; } }
      showOnb(OB.step);
    };
    inp.onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); commit(); } if (e.key === "Escape") showOnb(OB.step); };
    inp.onblur = commit;
  });
}
function bindOb() {
  bindChips();
  if (OB.step === 1) {
    const drop = $("#drop"), inp = $("#file");
    $("#pick").onclick = () => inp.click();
    inp.onchange = () => uploadFile(inp.files[0]);
    drop.ondragover = e => { e.preventDefault(); drop.classList.add("over"); };
    drop.ondragleave = () => drop.classList.remove("over");
    drop.ondrop = e => { e.preventDefault(); drop.classList.remove("over"); uploadFile(e.dataTransfer.files[0]); };
    $("#pasteT").onclick = () => { OB.showPaste = !OB.showPaste; showOnb(1); if (OB.showPaste) $("#resText").focus(); };
    const ta = $("#resText");
    if (ta) ta.oninput = () => { OB.text = ta.value; OB.file = null; updatePreview(); };
  }
  if (OB.step === 2) {
    $$("#obBody [data-f]").forEach(el => el.oninput = () => { OB.form[el.dataset.f] = el.value; });
    $$("#obBody [data-pick]").forEach(el => el.onclick = () => {
      const arr = OB.form[el.dataset.pick], v = el.dataset.v, k = arr.indexOf(v);
      if (k >= 0) arr.splice(k, 1); else arr.push(v);
      el.classList.toggle("on", k < 0);
    });
    $$("#obBody [data-flag]").forEach(el => el.onclick = () => { OB.form[el.dataset.flag] = !OB.form[el.dataset.flag]; showOnb(2); });
    $$("#obBody [data-srcob]").forEach(el => el.onclick = () => { const k = el.dataset.srcob; OB.form.sources[k] = !el.classList.contains("on"); showOnb(2); });
  }
  if (OB.step === 3) {
    $$("#obBody .mode[data-mode]").forEach(el => el.onclick = e => { if (e.target.closest("a,button,input")) return; OB.mode = el.dataset.mode; showOnb(3); });
    if (OB.mode === "local" || OB.mode === "api") {
      S.aiPresets = OB.data.ai.presets;
      bindAiForm($("#obBody"), OB.mode, async () => { OB.data.ai = await api("/api/ai"); await loadSummary(); renderSide(); showOnb(3); });
    }
    const chk = $("#obCheck");
    if (chk) chk.onclick = async e => { e.preventDefault(); OB.data.claude = await api("/api/claude?refresh=1"); await loadSummary(); renderSide(); showOnb(3); toast(OB.data.claude.found ? "Claude Code найден" : "Claude Code не найден"); };
  }
}
async function obNext() {
  try {
    if (OB.data.demo && OB.step < 3) {
      // демо: шаги можно посмотреть, но профиль вымышленный и не сохраняется
      toast("Демо-режим: ничего не сохраняем", 3000);
      location.hash = "#onboarding-" + (OB.step + 1);
      return;
    }
    if (OB.step === 1) {
      if (OB.text.trim().length < 30) {
        if (OB.data.resume_exists) { location.hash = "#onboarding-2"; return; }
        return toast("Загрузите файл или вставьте текст резюме", 4000);
      }
      const r = await api("/api/onboarding/resume", {text: OB.text});
      if (r.unlinked) OB.data.resume_link = "";
      if (r.backup) { OB.backups.push(r.backup); toast("Сохранили profile/resume-short.md. Старый файл: " + r.backup, 5000); }
      else if (!r.unchanged) toast("Сохранили profile/resume-short.md");
      OB.data.resume = OB.text; OB.data.resume_exists = true;
      location.hash = "#onboarding-2";
    } else if (OB.step === 2) {
      const f = OB.form;
      if (!f.name.trim()) { toast("Укажите имя: оно пойдёт в подпись письма", 4000); $("[data-f=name]").focus(); return; }
      const r = await api("/api/onboarding/profile", f);
      OB.backups.push(...r.backups);
      OB.data.rules_exists = true; OB.data.config_exists = true;
      toast(r.backups.length ? "Сохранили. Старые файлы: " + r.backups.join(", ") : "Сохранили profile/rules.md и config.json", 5000);
      await loadSummary(); renderSide();
      location.hash = "#onboarding-3";
    } else {
      if (OB.mode === "local" || OB.mode === "api") {
        // форма подключения: сохраняем то, что ввели, даже если «Сохранить» не нажимали
        const f = AID[OB.mode], key = (($("#obBody [data-ai=key]") || {}).value || "").trim();
        if (f && (f.dirty || key)) await api("/api/ai", {mode: OB.mode, preset: f.preset, base_url: f.base_url, model: f.model, key, activate: true});
      }
      if (!OB.data.demo || OB.mode === "local" || OB.mode === "api") await api("/api/settings", {ai_mode: OB.mode});
      sessionStorage.skipOnb = "1";
      await refreshAll();
      location.hash = "#feed";
      toast("Готово. Соберите вакансии: python3 scripts/fetch.py", 6000);
    }
  } catch (e) { fail(e); }
}

/* ================= ЗАДАЧИ CLAUDE CODE ================= */
const JOBNAME = {letter: "письмо", factcheck: "проверка фактов", score: "оценка", fetch: "сбор"};
const JOBVERB = {letter: "Пишем письмо", factcheck: "Проверяем факты", score: "Оцениваем", fetch: "Собираем"};
let dismissed = new Set(JSON.parse(sessionStorage.pr_dismissed || "[]"));
let pollT = null, tickT = null;
async function runJob(body) {
  try {
    const j = await api("/api/run", body);
    S.jobs = S.jobs.filter(x => x.id !== j.id).concat(j);
    renderJobs();
    pollJobs();
    toast(`Запустили: ${engine()}. Обычно это пара минут`);
  } catch (e) { fail(e); }
}
async function pollJobs() {
  clearTimeout(pollT);
  let d;
  try { d = await api("/api/jobs"); } catch (e) { pollT = setTimeout(pollJobs, 4000); return; }
  const before = new Map(S.jobs.map(j => [j.id, j.status]));
  S.jobs = d.jobs;
  if (S.sum) S.sum.gen = d.gen;
  const finished = S.jobs.filter(j => before.get(j.id) === "running" && j.status !== "running");
  renderJobs();
  if (finished.length) {
    await refreshAll();
    finished.forEach(j => toast(j.status === "done" ? `Готово${(j.denied || []).length ? ", но агент видел не все файлы" : ""}: ${JOBNAME[j.action]}` : `Не получилось: ${j.result || JOBNAME[j.action]}`, 5000));
    if (S.screen === "letter" && S.letter) {
      const touched = finished.some(j => (j.files || []).includes(S.letter.path));
      if (!S.dirty) openLetter(S.letter.path);
      else if (touched) toast("Задача изменила это письмо, а у вас есть несохранённые правки. При сохранении спросим, что оставить", 7000);
    }
    if (S.screen === "feed" && S.sel) { const i = S.items.find(x => x.file === S.sel); if (i) openItem(i.file, {noScroll: true}); }
  }
  if (S.jobs.some(j => j.status === "running")) pollT = setTimeout(pollJobs, 2000);
}
function renderJobs() {
  const now = Date.now() / 1000;
  const xs = S.jobs.filter(j => !dismissed.has(j.id) && (j.status === "running" || now - (j.finished || 0) < 900)).slice(-3);
  $("#jobs").innerHTML = xs.map(j => {
    const sec = Math.round((j.status === "running" ? now : j.finished) - j.started);
    const t = `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;
    const target = esc(short(j.target.split("/").pop(), 40));
    if (j.status === "running") {
      return `<div class="job"><span class="spin"></span><div style="min-width:0"><b>${JOBVERB[j.action]} · ${t}</b><div class="s">${target} · ${esc(short(j.step, 60))}</div></div></div>`;
    }
    // письмо берём то, что задача сама назвала или что относится к её вакансии (сервер отфильтровал)
    const letter = j.letter || (j.files || []).find(p => /^letters\/.*\.txt$/.test(p)) || "";
    const link = j.status === "done" ? (letter ? `<a href="#letter/${encodeURIComponent(letter)}">Открыть письмо</a>` : j.action === "fetch" ? `<a href="#feed">К ленте</a>` : j.action === "score" ? `<a href="#feed/${encodeURIComponent(j.target.endsWith(".md") ? j.target : "")}">К ленте</a>` : "") : `<span class="mono">${esc(j.log)}</span>`;
    const outside = (j.outside || []).length ? `<div class="s warn-t">${svg("alert")}Задача изменила файлы вне letters/ и digest/: ${esc(j.outside.slice(0, 3).join(", "))}${j.outside.length > 3 ? " и ещё " + (j.outside.length - 3) : ""}. Проверьте их.</div>` : "";
    const denied = (j.denied || []).length ? `<div class="s warn-t">${svg("alert")}Агенту не дали открыть: ${esc(j.denied.slice(0, 3).join(", "))}${j.denied.length > 3 ? " и ещё " + (j.denied.length - 3) : ""}. Результат мог получиться без этих данных.</div>` : "";
    const clean = j.status === "done" && !outside && !denied;
    return `<div class="job ${clean ? "ok" : "err"}"><span class="ic">${svg(clean ? "check" : "alert")}</span><div style="min-width:0"><b>${j.status === "done" ? "Готово" : "Ошибка"}: ${JOBNAME[j.action]} · ${t}</b><div class="s">${target}${j.result ? " · " + esc(short(j.result, 140)) : ""}</div>${outside}${denied}<div>${link}</div></div><button class="x" data-dismiss="${esc(j.id)}" title="Скрыть">${svg("x")}</button></div>`;
  }).join("");
  $$("#jobs [data-dismiss]").forEach(b => b.onclick = () => { dismissed.add(b.dataset.dismiss); sessionStorage.pr_dismissed = JSON.stringify([...dismissed]); renderJobs(); });
  clearInterval(tickT);
  if (xs.some(j => j.status === "running")) tickT = setInterval(renderJobs, 1000);
}

/* ================= СОБЫТИЯ ================= */
function bindStatic() {
  for (const [id, key] of Object.entries(FCTL)) {
    $("#" + id).onchange = e => { F[key] = e.target.value; saveF(); renderFeed(true); };
  }
  $("#fScore").onchange = e => {
    const v = e.target.value;
    F.score = v.startsWith("s:") ? v.slice(2) : "";
    F.verdict = v.startsWith("v:") ? v.slice(2) : "";
    saveF(); renderFeed(true);
  };
  $("#fQ").oninput = e => { F.q = e.target.value; saveF(); renderFeed(true); };
  $$("#fNew button").forEach(b => b.onclick = () => { F.new = b.dataset.v; saveF(); renderFeed(true); });
  $("#fHidden").onclick = () => { F.hidden = !F.hidden; saveF(); renderFeed(true); };
  $("#pillGo").onclick = () => { F.new = "new"; F.verdict = ""; F.score = ""; saveF(); renderFeed(true); $("#vlist").scrollTop = 0; };
  $("#pillNew").onclick = () => { F.new = "new"; saveF(); renderFeed(true); };
  $("#vlist").onclick = e => {
    if (e.target.closest("[data-bad]")) { S.showBad = !S.showBad; renderFeed(true); return; }
    const c = e.target.closest(".vc");
    if (c) openItem(c.dataset.f, {noScroll: true, mobile: true});
  };
  $("#lQ").oninput = e => { LF.q = e.target.value; localStorage.pr_letters = JSON.stringify(LF); renderLetters(); };
  $("#lKind").onchange = e => { LF.kind = e.target.value; localStorage.pr_letters = JSON.stringify(LF); renderLetters(); };
  $$("#lGroup button").forEach(b => b.onclick = () => { LF.group = b.dataset.v; localStorage.pr_letters = JSON.stringify(LF); renderLetters(); });
  $("#tQ").oninput = e => { TF.q = e.target.value; localStorage.pr_tracker = JSON.stringify(TF); renderTracker(); };
  $("#tAdd").onclick = addForm;
  $("#tKind").onchange = e => { TF.kind = e.target.value; localStorage.pr_tracker = JSON.stringify(TF); renderTracker(); };
  bindSettingsEditor();
  $("#wNext").onclick = obNext;
  $("#wBack").onclick = () => { location.hash = "#onboarding-" + (OB.step - 1); };
  $("#wSkip").onclick = () => { sessionStorage.skipOnb = "1"; location.hash = "#feed"; };
  $$(".st").forEach(s => s.onclick = () => { location.hash = "#onboarding-" + s.dataset.step; });
  $$("#snav a").forEach(a => a.onclick = () => {
    $$("#snav a").forEach(x => x.classList.toggle("on", x === a));
    const el = document.getElementById(a.dataset.to);
    if (el) el.scrollIntoView({behavior: "smooth", block: "start"});
  });
  document.addEventListener("click", async e => {
    const b = e.target.closest("[data-copy]");
    if (b) { e.preventDefault(); toast(await copyText(b.dataset.copy) ? "Скопировано" : "Не удалось скопировать"); }
  });
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && APP_OPEN && !["INPUT", "SELECT", "TEXTAREA"].includes(e.target.tagName)) { closeApp(); return; }
    if ((e.metaKey || e.ctrlKey) && e.key === "s" && S.screen === "letter") { e.preventDefault(); saveLetter(); return; }
    const tag = e.target.tagName;
    if (["INPUT", "SELECT", "TEXTAREA"].includes(tag) || e.target.isContentEditable) {
      if (e.key === "Escape") e.target.blur();
      return;
    }
    if (e.metaKey || e.ctrlKey || e.altKey || S.screen !== "feed") return;
    const idx = S.order.findIndex(x => x.file === S.sel);
    if (e.key === "j" || e.key === "ArrowDown") { e.preventDefault(); const n = S.order[idx + 1] || S.order[0]; if (n) openItem(n.file); }
    else if (e.key === "k" || e.key === "ArrowUp") { e.preventDefault(); const n = S.order[idx - 1]; if (n) openItem(n.file); }
    else if (e.key === "/") { e.preventDefault(); $("#fQ").focus(); $("#fQ").select(); }
    else if (e.key === "h" && idx >= 0) { const i = S.order[idx], n = S.order[idx + 1] || S.order[idx - 1]; itemAction(i, "hide").then(() => { if (n && !F.hidden) openItem(n.file); }); }
    else if (e.key === "l" && idx >= 0) {
      // L открывает готовое письмо. Генерацию одной клавишей не запускаем: это минуты работы и расход подписки
      const i = S.order[idx];
      if (i.letters.length) location.hash = "#letter/" + i.letters[0];
      else { const b = $('#vdetail [data-a="write"]'); if (b) { b.focus(); toast(`Письма ещё нет. Enter запустит ${engine()}, будет черновик`, 4000); } }
    }
  });
  window.addEventListener("beforeunload", e => { if (S.dirty) { e.preventDefault(); e.returnValue = ""; } });
  window.addEventListener("hashchange", route);
}

async function init() {
  const t = new URLSearchParams(location.search).get("theme");
  if (t) document.documentElement.dataset.theme = t;
  icons();
  bindStatic();
  try {
    await Promise.all([loadSummary(), loadItems(), loadApps()]);
  } catch (e) {
    fail(e);
    return;
  }
  S.jobs = S.sum.jobs || [];
  renderSide();
  renderJobs();
  if (S.jobs.some(j => j.status === "running")) pollJobs();
  const h = location.hash.slice(1);
  if (!S.sum.rules && !sessionStorage.skipOnb && (!h || h === "feed")) history.replaceState(null, "", "#onboarding");
  route();
}
init();
