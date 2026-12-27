"use strict";

const STORAGE_KEY = "mungyeong-grants-v1";
const PROGRESS = ["검토 중", "서류 준비", "신청 완료", "선정", "미선정", "보류"];
const CATEGORIES = ["인건비·운영지원", "시설·환경개선", "체험·관광상품", "공모전·시상", "홍보·판로"];
const VIEWS = [
  ["open", "신청 가능", (n) => !isClosed(n)],
  ["soon", "7일 내 마감", (n) => daysLeft(n) !== null && daysLeft(n) >= 0 && daysLeft(n) <= 7],
  ["fresh", "새 공고", (n) => !isClosed(n) && isFresh(n)],
  ["mine", "관심·진행 중", (n) => Boolean(record(n.id).favorite || record(n.id).progress)],
  ["closed", "마감", (n) => isClosed(n)],
];

const state = { view: "open", category: "", search: "", region: "", progress: "", sort: "score" };
let notices = [];
let meta = {};
let saved = loadSaved();

const $ = (id) => document.getElementById(id);

// ---------------------------------------------------------------- 공통 도구

/** 공고 내용은 외부 사이트에서 온 값이므로 항상 텍스트로만 넣는다(innerHTML 사용 안 함). */
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat().filter((child) => child !== null && child !== undefined && child !== ""));
  return node;
}

function safeUrl(value) {
  try {
    const url = new URL(value);
    return ["http:", "https:"].includes(url.protocol) ? url.href : null;
  } catch {
    return null;
  }
}

function loadSaved() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEY)) || {};
  } catch {
    return {};
  }
}

const record = (id) => saved[id] || {};

/** 관심 공고는 수집 목록에서 빠져도 볼 수 있도록 내용 사본(snapshot)을 함께 저장한다. */
function updateRecord(notice, change) {
  const next = { ...record(notice.id), ...change };
  if (next.favorite || next.progress || next.memo) saved[notice.id] = { ...next, snapshot: notice };
  else delete saved[notice.id];
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(saved));
  } catch {
    toast("브라우저 저장 공간을 쓸 수 없어 변경 내용이 유지되지 않습니다.");
  }
}

/** 컴퓨터 시간대와 무관하게 한국 날짜를 기준으로 한다. */
function todayKst() {
  return new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Seoul" }).format(new Date());
}

const dayDiff = (from, to) => Math.round((Date.parse(to) - Date.parse(from)) / 86400000);
const daysLeft = (n) => (n.end_date ? dayDiff(todayKst(), n.end_date) : null);
const isClosed = (n) => daysLeft(n) !== null && daysLeft(n) < 0;
const isFresh = (n) => dayDiff(n.posted_date || n.first_seen, todayKst()) <= 7;
const shortDate = (value) => (value ? value.replaceAll("-", ".") : "");

function deadlineLabel(n) {
  const left = daysLeft(n);
  if (left === null) return n.ongoing ? "상시 접수" : "마감일 확인";
  if (left < 0) return "마감";
  return left === 0 ? "오늘 마감" : `D-${left}`;
}

function periodText(n) {
  if (!n.end_date) return n.ongoing ? "상시 또는 예산 소진 시까지" : "원문에서 확인";
  return n.start_date ? `${shortDate(n.start_date)} ~ ${shortDate(n.end_date)}` : `${shortDate(n.end_date)}까지`;
}

let toastTimer;
function toast(message) {
  $("toast").textContent = message;
  $("toast").classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("toast").classList.remove("show"), 3500);
}

// ---------------------------------------------------------------- 목록 계산

function matchesFilters(n) {
  const words = state.search.toLowerCase().split(/\s+/).filter(Boolean);
  const text = [n.title, n.agency, n.department, n.summary, n.target, n.support, record(n.id).memo, ...n.keywords]
    .join(" ").toLowerCase();
  return words.every((word) => text.includes(word))
    && (!state.region || String(n.region_tier) === state.region)
    && (!state.category || n.categories.includes(state.category))
    && (!state.progress || record(n.id).progress === state.progress);
}

const SORTERS = {
  score: (a, b) => b.relevance_score - a.relevance_score || SORTERS.deadline(a, b),
  deadline: (a, b) => (a.end_date || "9999").localeCompare(b.end_date || "9999"),
  recent: (a, b) => (b.posted_date || "").localeCompare(a.posted_date || ""),
};

function visibleNotices() {
  const inView = VIEWS.find(([id]) => id === state.view)[2];
  return notices.filter((n) => inView(n) && matchesFilters(n)).sort(SORTERS[state.sort]);
}

// ---------------------------------------------------------------- 그리기

function renderViews() {
  $("views").replaceChildren(...VIEWS.map(([id, label, test]) => el("button", {
    type: "button", class: "tab", "aria-pressed": String(state.view === id), "data-view": id,
    onclick: () => { state.view = id; render(); $("views").querySelector(`[data-view=${id}]`).focus(); },
  }, label, el("span", { class: "tab-count" }, String(notices.filter(test).length)))));
}

function renderCategories() {
  $("categories").replaceChildren(...["", ...CATEGORIES].map((name) => el("button", {
    type: "button", class: "chip", "aria-pressed": String(state.category === name), "data-category": name,
    onclick: () => {
      state.category = name;
      render();
      $("categories").querySelector(`[data-category="${name}"]`).focus();
    },
  }, name || "모든 분야")));
}

function factRow(label, value) {
  return value ? [el("dt", { class: "text-slate-600" }, label), el("dd", { class: "min-w-0 break-words" }, value)] : [];
}

function card(n) {
  const mine = record(n.id);
  const left = daysLeft(n);
  const url = safeUrl(n.url);
  const urgent = left !== null && left >= 0 && left <= 7;

  const favorite = el("button", {
    type: "button", class: "star", "aria-pressed": String(Boolean(mine.favorite)),
    "aria-label": `관심 공고: ${n.title}`,
    onclick: () => {
      const on = !record(n.id).favorite;
      updateRecord(n, { favorite: on });
      favorite.setAttribute("aria-pressed", String(on));
      favorite.textContent = on ? "★" : "☆";
      renderViews();
    },
  }, mine.favorite ? "★" : "☆");

  const progress = el("select", {
    class: "field field-small", "aria-label": `진행상태: ${n.title}`,
    onchange: (event) => { updateRecord(n, { progress: event.target.value }); renderViews(); },
  }, el("option", { value: "" }, "진행상태 없음"),
  PROGRESS.map((name) => el("option", { value: name, selected: mine.progress === name }, name)));

  const memo = el("textarea", {
    class: "field w-full", rows: "2", placeholder: "담당자 통화 내용, 준비 서류 등", "aria-label": `메모: ${n.title}`,
    onchange: (event) => updateRecord(n, { memo: event.target.value.trim() }),
  });
  memo.value = mine.memo || "";

  return el("li", { class: "rounded-lg border border-slate-200 bg-white p-4 sm:p-5" },
    el("div", { class: "flex items-start gap-3 sm:gap-5" },
      el("div", { class: "w-12 shrink-0 text-center" },
        el("div", { class: "text-2xl font-bold tabular-nums leading-none" }, String(n.relevance_score)),
        el("div", { class: "mt-1 text-xs text-slate-600" }, "적합도")),
      el("div", { class: "min-w-0 flex-1" },
        el("p", { class: "text-sm text-slate-600" },
          el("span", { class: "font-semibold text-ink" }, n.region), ` · ${n.agency}`,
          n.department && !n.agency.includes(n.department) ? ` ${n.department}` : "",
          !isClosed(n) && isFresh(n) ? el("span", { class: "ml-2 whitespace-nowrap font-semibold text-omija" }, "새 공고") : ""),
        el("h2", { class: "mt-1 text-lg font-semibold leading-snug break-words" },
          url ? el("a", { href: url, target: "_blank", rel: "noopener noreferrer", class: "hover:underline" }, n.title) : n.title),
        n.summary ? el("p", { class: "mt-2 line-clamp-2 text-[15px] leading-relaxed text-slate-700" }, n.summary) : "",
        el("ul", { class: "mt-2 flex flex-wrap gap-1.5" }, n.categories.map((name) => el("li", { class: "tag" }, name)))),
      favorite),

    el("div", { class: "mt-4 flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-slate-100 pt-3 text-sm sm:pl-17" },
      el("span", { class: urgent ? "deadline deadline-urgent" : "deadline" }, deadlineLabel(n)),
      el("span", { class: "tabular-nums" }, periodText(n), n.deadline_from_file ? " (첨부 공고문 기준)" : ""),
      n.amount ? el("span", {}, n.amount) : "",
      el("span", { class: "text-slate-600" }, n.eligibility),
      el("span", { class: "sm:ml-auto" }, progress)),

    el("details", { class: "mt-2 text-sm sm:pl-17", open: Boolean(mine.memo) },
      el("summary", { class: "cursor-pointer py-1 text-slate-700" }, "상세·메모"),
      el("dl", { class: "mt-2 grid grid-cols-[5.5rem_1fr] gap-x-3 gap-y-1.5 leading-relaxed" },
        factRow("지원대상", n.target), factRow("지원내용", n.support), factRow("신청방법", n.how_to_apply),
        factRow("문의", n.contact), factRow("게시일", shortDate(n.posted_date)),
        factRow("읽은 첨부", (n.attachments || []).join(", ")),
        factRow("탐지 키워드", n.keywords.join(", ")), factRow("점수 근거", n.score_reasons.join(" / "))),
      el("div", { class: "mt-3" }, memo)));
}

function render() {
  const rows = visibleNotices();
  renderViews();
  renderCategories();
  $("count").textContent = `${rows.length}건`;
  $("copy").disabled = $("print").disabled = !rows.length;
  $("list").replaceChildren(...(rows.length ? rows.map(card) : [emptyMessage()]));
  $("report").replaceChildren(reportHeading(rows.length), reportTable(rows));
}

function emptyMessage() {
  const filtered = state.search || state.region || state.category || state.progress;
  const text = filtered ? "조건에 맞는 공고가 없습니다."
    : state.view === "mine" ? "☆를 누르거나 진행상태를 정한 공고가 여기에 모입니다."
      : "해당하는 공고가 없습니다.";
  return el("li", { class: "rounded-lg border border-dashed border-slate-300 px-4 py-12 text-center text-slate-600" },
    el("p", {}, text),
    filtered ? el("button", { type: "button", class: "btn mt-4", onclick: resetFilters }, "필터 초기화") : "");
}

function resetFilters() {
  Object.assign(state, { category: "", search: "", region: "", progress: "" });
  for (const id of ["search", "region", "progress"]) $(id).value = "";
  render();
}

// ---------------------------------------------------------------- 보고용 표

const REPORT_COLUMNS = [
  ["연번", (n, i) => String(i + 1)],
  ["사업명", (n) => n.title],
  ["주관기관", (n) => n.agency],
  ["분야", (n) => n.categories.join(", ")],
  ["신청기간", periodText],
  ["지원내용", (n) => n.amount || n.support || "원문 확인"],
  ["적합도", (n) => String(n.relevance_score)],
  ["진행상태", (n) => record(n.id).progress || "-"],
  ["비고", (n) => record(n.id).memo || ""],
];

function reportHeading(count) {
  return el("div", {}, el("h1", {}, "지원사업·공모전 현황"),
    el("p", {}, `문경큰사람 농촌체험휴양마을 | ${shortDate(todayKst())} 기준 | ${count}건`));
}

/** 한글·엑셀·워드에 붙여도 모양이 유지되도록 테두리를 인라인으로 지정한다. */
function reportTable(rows) {
  const cell = "border:1px solid #666;padding:5px 7px;font-size:10pt;vertical-align:middle;";
  return el("table", { style: "border-collapse:collapse;width:100%;" },
    el("thead", {}, el("tr", {}, REPORT_COLUMNS.map(([name]) =>
      el("th", { style: `${cell}background:#eef1f5;text-align:center;` }, name)))),
    el("tbody", {}, rows.map((n, i) => el("tr", {}, REPORT_COLUMNS.map(([, value]) =>
      el("td", { style: cell }, value(n, i)))))));
}

function copyWithSelection(table) {
  const holder = el("div", { style: "position:fixed;left:-9999px;top:0;background:#fff;" }, table);
  document.body.append(holder);
  const selection = getSelection();
  selection.removeAllRanges();
  const range = document.createRange();
  range.selectNode(table);
  selection.addRange(range);
  const done = document.execCommand("copy");
  selection.removeAllRanges();
  holder.remove();
  return done;
}

async function copyReport() {
  const rows = visibleNotices();
  const table = reportTable(rows);
  const plain = [REPORT_COLUMNS.map(([name]) => name), ...rows.map((n, i) => REPORT_COLUMNS.map(([, value]) =>
    value(n, i).replace(/\s+/g, " ")))].map((line) => line.join("\t")).join("\n");
  let done = false;
  try {
    await navigator.clipboard.write([new ClipboardItem({
      "text/html": new Blob([table.outerHTML], { type: "text/html" }),
      "text/plain": new Blob([plain], { type: "text/plain" }),
    })]);
    done = true;
  } catch {
    done = copyWithSelection(table);
  }
  toast(done ? `${rows.length}건을 표로 복사했습니다. 한글이나 엑셀에 붙여넣으세요.` : "복사하지 못했습니다. 브라우저의 클립보드 권한을 확인하세요.");
}

// ---------------------------------------------------------------- 시작

function showBanner(text, kind) {
  $("banner").textContent = text;
  $("banner").classList.remove("hidden");
  $("banner").classList.add(...(kind === "error"
    ? ["border-red-300", "bg-red-50", "text-red-900"] : ["border-amber-300", "bg-amber-50", "text-amber-950"]));
}

function renderMeta() {
  const time = new Intl.DateTimeFormat("ko-KR", { timeZone: "Asia/Seoul", dateStyle: "long", timeStyle: "short" });
  const generated = new Date(meta.generated_at);
  $("updated").textContent = `${time.format(generated)} 갱신`;

  const failed = meta.sources.filter((source) => source.status === "error");
  const partial = meta.sources.filter((source) => source.status === "partial");
  const stale = (Date.now() - generated) / 3600000 > 48;
  if (meta.is_sample) showBanner("지금 보이는 공고는 화면 확인용 샘플이며 실제 공고가 아닙니다.");
  else if (stale) showBanner("48시간 넘게 갱신되지 않았습니다. GitHub의 Actions 탭에서 자동 수집 결과를 확인하세요.");
  else if (failed.length || partial.length) {
    const names = (sources) => sources.map((source) => source.name).join(", ");
    showBanner([
      failed.length ? `수집 실패: ${names(failed)}.` : "",
      partial.length ? `일부만 수집: ${names(partial)}.` : "",
      "이 기관의 공고는 빠진 것이 있을 수 있습니다.",
    ].filter(Boolean).join(" "));
  }
  const label = { ok: (s) => `${s.count}건`, partial: (s) => `일부만 수집: ${s.count}건 (${s.message})`, error: (s) => `실패: ${s.message}`, skipped: (s) => s.message };
  $("sources").replaceChildren(...meta.sources.map((source) => el("li", { class: "flex justify-between gap-4" },
    el("span", {}, source.name),
    el("span", { class: ["error", "partial"].includes(source.status) ? "text-right text-red-800" : "text-right text-slate-600" },
      label[source.status](source)))));
}

async function start() {
  $("progress").append(...PROGRESS.map((name) => el("option", { value: name }, name)));
  for (const id of ["search", "region", "progress", "sort"]) {
    $(id).addEventListener("input", (event) => { state[id] = event.target.value; render(); });
  }
  $("copy").addEventListener("click", copyReport);
  $("print").addEventListener("click", () => window.print());
  window.addEventListener("beforeprint", () => {
    const rows = visibleNotices();
    $("report").replaceChildren(reportHeading(rows.length), reportTable(rows));
  });

  try {
    const response = await fetch("data/notices.json", { cache: "no-cache" });
    if (!response.ok) throw new Error(String(response.status));
    ({ meta, notices } = await response.json());
  } catch {
    $("updated").textContent = "";
    showBanner(location.protocol === "file:"
      ? "파일을 직접 열면 브라우저가 공고 데이터를 막습니다. README의 ‘내 컴퓨터에서 보기’ 방법으로 여세요."
      : "공고 데이터를 불러오지 못했습니다. 잠시 후 새로고침하세요.", "error");
    return;
  }
  const known = new Set(notices.map((n) => n.id));
  if (!meta.is_sample) {
    for (const [id, item] of Object.entries(saved)) {
      if (!known.has(id) && item.snapshot && !item.snapshot.is_sample) notices.push(item.snapshot);
    }
  }
  renderMeta();
  render();
}

start();
