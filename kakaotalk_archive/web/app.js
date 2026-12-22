"use strict";
// 서버가 보낸 값은 textContent로만 넣는다(로그 등에 어떤 글자가 있어도 화면 코드로 실행되지 않게).
const token = document.querySelector('meta[name="token"]').content;
const $ = (id) => document.getElementById(id);
const tabButtons = {};
let meta = null; // /api/features: 기능 목록과 멈춤 키
let job = null; // 최근 작업
let dismissed = null; // 사용자가 닫은 작업(시작 시각)
let failures = 0;
let jobUI = null;
let wasRunning = false;

function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k in el && typeof v === "boolean") el[k] = v;
    else if (v !== null && v !== undefined) el.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid != null) el.append(kid);
  return el;
}
const tag = (t) => h("span", { class: `tag${t.warn ? " tag--warn" : ""}`, text: t.text });
const callout = (items, title) => h("div", { class: "callout callout--warn callout--strong" }, h("strong", { text: title }), h("ul", {}, items.map((n) => h("li", { text: n }))));
const choice = (input, label, warn) => h("span", { class: "choice" }, input, h("label", { for: input.id, text: label }), warn ? h("span", { class: "tag tag--warn", text: warn }) : null);

async function api(path, body) {
  let r;
  try {
    r = await fetch(path, { method: body === undefined ? "GET" : "POST", headers: { "X-Token": token, "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch {
    throw Object.assign(new Error("대시보드와 연결할 수 없습니다"), { offline: true });
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || "요청에 실패했습니다");
  return data;
}

const pad = (n) => String(n).padStart(2, "0");
function when(iso) {
  if (!iso) return ["없음", ""];
  const d = new Date(iso), days = Math.floor((Date.now() - d) / 86400000);
  return [`${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`, `${pad(d.getHours())}:${pad(d.getMinutes())} (${days <= 0 ? "오늘" : `${days}일 전`})`];
}
const duration = (sec) => (sec >= 60 ? `${Math.floor(sec / 60)}분 ${sec % 60}초` : `${sec}초`);

// ---- 확인할 일·단계별 상태·백업 현황 ----
const number = (n) => (n ?? 0).toLocaleString();
function size(bytes) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"], i = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  const v = bytes / 1024 ** i;
  return `${v >= 100 || i === 0 ? Math.round(v) : v.toFixed(1)} ${units[i]}`;
}
const whenText = (iso) => { const [date, time] = when(iso); return time ? `${date} ${time}` : date; };

function dataTable(d) {
  if (d.computing) return h("p", { class: "muted", text: "백업된 데이터를 집계하는 중입니다(방이 많으면 몇 초 걸립니다)…" });
  const span = d.firstDate && d.lastDate ? `${d.firstDate} ~ ${d.lastDate}` : "";
  const rows = [
    ["대화 텍스트", `방 ${number(d.rooms)}개 · 메시지 ${number(d.messages)}건`, size(d.textBytes), span],
    ["사진", `${number(d.photo.count)}개`, size(d.photo.bytes), ""],
    ["동영상", `${number(d.video.count)}개`, size(d.video.bytes), ""],
    ["파일", `${number(d.file.count)}개`, size(d.file.bytes), ""],
  ];
  const total = d.textBytes + d.photo.bytes + d.video.bytes + d.file.bytes;
  const local = d.localRooms ? ` 방 ${number(d.localRooms)}개는 톡클라우드에 없는 방(PC 전용)이라 사진·첨부가 없습니다.` : "";
  return h("div", {},
    h("table", { class: "data" },
      h("thead", {}, h("tr", {}, ["항목", "저장된 양", "용량"].map((t, i) => h("th", { scope: "col", class: i === 2 ? "num" : "", text: t })))),
      h("tbody", {}, rows.map(([name, count, bytes, note]) => h("tr", {},
        h("th", { scope: "row" }, name, note ? h("span", { class: "muted note", text: note }) : null), h("td", { text: count }), h("td", { class: "num", text: bytes })))),
      h("tfoot", {}, h("tr", {}, h("th", { scope: "row", text: "합계" }), h("td"), h("td", { class: "num", text: size(total) })))),
    h("p", { class: "muted", text: `이 PC의 백업 폴더에 실제로 저장된 것만 셉니다. ${local}` }));
}

function roomsTable(data) {
  if (data.computing) return h("p", { class: "muted", text: "방별 백업 현황을 불러오는 중입니다…" });
  if (!data.roomDetails.length) return h("p", { class: "muted", text: "백업된 방이 없습니다." });
  return h("table", { class: "data room-data" },
    h("caption", { class: "muted", text: "첨부에는 사진·동영상이 포함됩니다." }),
    h("thead", {}, h("tr", {}, ["방", "메시지", "첨부"].map((label, i) => h("th", { scope: "col", class: i ? "num" : "", text: label })))),
    h("tbody", {}, data.roomDetails.map((room) => h("tr", {},
      h("th", { scope: "row", title: room.folder }, room.title,
        h("span", { class: "muted note", text: room.lastDate ? `마지막 대화 ${room.lastDate}` : room.messages === null ? "대화 백업 없음" : "" })),
      h("td", { class: "num", text: room.messages === null ? "—" : `${number(room.messages)}건` }),
      h("td", { class: "num", text: `${number(room.attachments)}개` })))));
}

function updateRoomOptions(select, rooms, placeholder) {
  const selected = select.value;
  const options = JSON.stringify(rooms.map(({ id, title }) => [id, title]));
  if (options === select.dataset.rooms) return;
  select.dataset.rooms = options;
  const titleCounts = new Map();
  for (const { title } of rooms) titleCounts.set(title, (titleCounts.get(title) || 0) + 1);
  select.replaceChildren(h("option", { value: "", text: placeholder }),
    ...rooms.map(({ id, title }) => h("option", { value: id, text: titleCounts.get(title) > 1 ? `${title} (${id})` : title, selected: id === selected })));
  if (select.value !== selected) select.dispatchEvent(new Event("change", { bubbles: true }));
}

// 중단되었거나 저장을 미룬 내보내기: 저장하면 무엇이 비는지 보여 주고 묻는다
function pendingBox(status) {
  const count = `${number(status.pendingExports)}개`;
  const button = h("button", { type: "button", class: "btn btn--small", "data-save": "", text: "지금 백업에 저장", onclick: async () => {
    if (!window.confirm(`내보낸 파일 ${count}를 지금 백업에 저장할까요?${status.pendingNotice ? `\n\n${status.pendingNotice}` : ""}`)) return;
    try { render(await api("/api/save-pending", { confirmed: true })); } catch (e) { alert(e.message); }
  } });
  return h("div", { class: "callout callout--warn pending-save" }, h("strong", { text: `아직 백업에 저장하지 않은 내보내기 ${count}` }),
    status.pendingNotice ? h("p", { text: `지금 저장하면: ${status.pendingNotice}` }) : null,
    h("p", { text: "‘대화 내보내기’를 다시 실행해 끝까지 마치면 함께 저장됩니다." }), button);
}

const ago = (iso) => { const [date, time] = when(iso); return time ? `${date} ${time.slice(time.indexOf("("))}` : date; };
// 백업 단계마다 마지막으로 한 때를 읽는 곳
const LAST_DONE = { snapshot: (s) => s.snapshotAt, backup: (s) => s.coveredThrough, download: (s) => s.syncAt, verify: (s) => s.verifiedAt };
let lastStatus = "";

function goStep(id) {
  selectTab(meta.features.find((f) => f.id === id).group);
  $(`step-${id}`).scrollIntoView({ behavior: "smooth" });
}

function retryLastRange() {
  goStep("backup");
  const button = document.querySelector(".last-range button");
  if (button) button.click();
}

const todo = (text, label, onclick) => h("div", { class: "callout callout--warn todo" }, h("span", { text }),
  label ? h("button", { type: "button", class: "btn btn--ghost btn--small", text: label, onclick }) : null);

function todoItems(status, data) {
  const items = status.pendingExports ? [pendingBox(status)] : [];
  if (!data.computing && !data.roomDetails.length) items.push(todo("아직 백업이 없습니다. 백업을 저장할 곳을 바꾸려면 먼저 아래 ‘백업 현황’의 [폴더 바꾸기]를 누르세요. 아래 백업을 1번부터 차례로 실행하세요. 첫 대화 내보내기는 ‘더 많은 설정’의 ‘처리할 최대 방 수’를 3~5로 두고 시험해 보세요."));
  const search = status.search || {};
  if (search.failed) items.push(todo(`카카오톡 검색 확인을 마치지 못했습니다(${search.failed}). 말한 적 없는 참여자의 방이 빠졌을 수 있습니다. 대화를 다시 내보내면 다시 확인합니다.`));
  for (const room of (search.added || []).slice(0, 5)) items.push(todo(`‘${room.title}’ 방은 ${room.names.join(", ")} 님이 말한 기록은 없지만 카카오톡 검색에 나와 함께 저장했습니다.`));
  if ((search.added || []).length > 5) items.push(todo(`검색으로 함께 저장한 방이 ${number(search.added.length - 5)}개 더 있습니다. 백업 폴더의 report.md에서 확인하세요.`));
  if (search.skippedUnread) items.push(todo(`검색에 나온 안읽은 방 ${number(search.skippedUnread)}개는 열지 않아 확인하지 못했습니다.`));
  const last = status.lastRun;
  if (last && (last.failed || last.stopped)) items.push(todo(last.failed ? `지난 대화 내보내기에서 방 ${number(last.failed)}개를 내보내지 못했습니다.` : "지난 대화 내보내기가 중간에 멈췄습니다.", "같은 구간 다시 고르기", retryLastRange));
  const changedAt = [data.lastBackupAt, status.syncAt].filter(Boolean).sort().pop();
  if (status.verifiedAt && changedAt && changedAt > status.verifiedAt) items.push(todo("검증한 뒤에 백업이 바뀌었습니다.", "백업 검증으로 가기", () => goStep("verify")));
  else if (status.verify && status.verify.suspect) items.push(todo(`검증에서 의심 방이 ${number(status.verify.suspect)}개 나왔습니다.`, "결과 보기", () => goStep("verify")));
  return items;
}

function verifyResult(status) {
  const v = status.verify;
  if (!v) return [];
  const rooms = v.suspectRooms || [];
  return [
    h("p", { class: v.suspect ? "alert" : "", text: `마지막 결과: 일치 ${number(v.ok)} · 의심 ${number(v.suspect)} · 판정 불가 ${number(v.undecidable)}` }),
    rooms.length ? h("details", {}, h("summary", { text: `의심 방 ${number(rooms.length)}개와 이유` }),
      h("ul", {}, rooms.map((r) => h("li", {}, h("b", { text: r.title }), h("ul", {}, r.reasons.map((text) => h("li", { text }))))))) : null,
    h("button", { type: "button", class: "btn btn--ghost btn--small", text: "보고서 열기", onclick: async () => {
      try { await api("/api/open", { target: "report" }); } catch (e) { alert(e.message); }
    } }),
  ];
}

// 다시 그려도 펼쳐 둔 목록은 펼친 채로 둔다
function refill(box, ...kids) {
  const open = [...box.querySelectorAll("details")].map((d) => d.open);
  box.replaceChildren(...kids.flat().filter(Boolean));
  box.querySelectorAll("details").forEach((d, i) => { d.open = !!open[i]; });
}

// 백업 폴더: 선택 창은 서버(이 PC)가 열고, 화면은 보여 준 계획을 승인만 한다
function renderFolder(folder) {
  $("folder-path").textContent = folder.path;
  $("folder-change").hidden = !folder.changeable;
}

function folderPlan(plan) {
  const box = $("folder-plan");
  const close = () => box.replaceChildren();
  const apply = (action) => async () => {
    if (action.id === "move" && !window.confirm(`백업을 아래 폴더로 옮길까요?\n${plan.path}`)) return;
    try {
      render(await api("/api/folder/apply", { planId: plan.planId, action: action.id }));
      close();
      if (action.id !== "move") loadRooms();
      if (action.id === "move") window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (e) { alert(e.message); }
  };
  box.replaceChildren(h("div", { class: "callout folder-plan" },
    h("p", {}, "새 백업 폴더: ", h("strong", { class: "path", text: plan.path })),
    plan.lines.map((text) => h("p", { text })),
    plan.warning ? h("p", { class: "alert", text: plan.warning }) : null,
    h("div", { class: "feature-actions" },
      plan.actions.map((action, i) => h("button", { type: "button", class: `btn${i ? " btn--ghost" : ""}`, text: action.label, onclick: apply(action) })),
      h("button", { type: "button", class: "btn btn--ghost", text: "취소", onclick: close }))));
}

async function chooseFolder() {
  const button = $("folder-change"), box = $("folder-plan");
  button.dataset.busy = "true";
  button.disabled = true;
  box.replaceChildren(h("p", { class: "muted", text: "폴더 선택 창을 열었습니다. 보이지 않으면 작업 표시줄을 확인하세요." }));
  try {
    const plan = await api("/api/folder/pick", {});
    if (plan.planId) folderPlan(plan);
    else box.replaceChildren();
  } catch (e) {
    box.replaceChildren(h("p", { class: "error", role: "alert", text: e.message }));
  } finally {
    delete button.dataset.busy;
    button.disabled = !!job && job.state !== "done";
  }
}

function renderStatus(status, data, folder) {
  const key = JSON.stringify([status, data, folder]);
  if (key === lastStatus) return; // 바뀐 것이 없으면 다시 그리지 않는다(누르고 있는 버튼이 풀리지 않게)
  lastStatus = key;
  if (!data.computing) updateRoomOptions($("cleanup-room"), data.roomDetails.filter((room) => room.attachments), "모든 방");
  const items = folder.error ? [todo(folder.error, "폴더 바꾸기로 가기", () => $("h-status").scrollIntoView({ behavior: "smooth" }))] : todoItems(status, data);
  $("todo").hidden = !items.length;
  $("todo-list").replaceChildren(...items);
  for (const [id, read] of Object.entries(LAST_DONE)) $(`last-${id}`).textContent = read(status) ? ago(read(status)) : "아직 안 함";
  refill($("verify-result"), verifyResult(status));
  $("trashed-count").hidden = !data.trashed;
  $("trashed-count").textContent = `지금까지 휴지통으로 옮긴 파일 ${number(data.trashed)}개`;
  refill($("status"), h("div", { class: "card" }, dataTable(data),
    data.computing || !data.roomDetails.length ? null : h("details", { class: "rooms" }, h("summary", { text: `방별 백업 (${number(data.roomDetails.length)}개)` }), roomsTable(data))));
}

// '지난 실행 구간' 빠른 선택: 지난 실행이 내려가려던 구간을 그대로 다시 실행한다(중간에 멈췄어도 처음 정한 구간).
function renderLastRange(status) {
  const last = status && status.lastRun;
  document.querySelectorAll(".last-range").forEach((box) => {
    const sig = last ? String(last.rangeStart) : "";
    if (box.dataset.sig === sig) return;
    box.dataset.sig = sig;
    box.replaceChildren(last ? h("button", { type: "button", class: "btn btn--ghost btn--small", text: `지난 실행 구간 (${last.rangeStart ? `${last.rangeStart} 이후` : "전체"})`,
      onclick: () => {
        // 날짜가 있었으면 '기간 지정'에 그 날짜를 넣고, 전체였으면 '전체 다시'를 고른다
        document.querySelector(`#${box.dataset.scope} input[value="${last.rangeStart ? "since" : "full"}"]`).click();
        if (last.rangeStart) $(box.dataset.input).value = last.rangeStart;
      } }) : []);
  });
}

// ---- 백업 대상 ----
const CHAT_TYPES = { MemoChat: "나와의 대화", DirectChat: "1:1", MultiChat: "그룹" };
let roomData = null; // /api/rooms
let roomUI = null;

function buildRoomPicker() {
  const ui = {
    summary: h("p", { class: "target-summary", "aria-live": "polite" }),
    detail: h("p", { class: "muted" }),
    error: h("p", { class: "error", role: "alert" }),
    empty: h("p", { class: "muted", text: "아직 아는 대화방이 없습니다. 위의 ‘톡클라우드 목록 수집’을 실행하면 방을 직접 고를 수 있습니다. 사람 조건은 지금도 넣을 수 있습니다." }),
    modes: [["all", "모든 방"], ["allow", "조건에 맞는 방만"]].map(([value, label]) => ({ value, button:
      h("button", { type: "button", class: "btn btn--ghost btn--small", "data-rooms": "", text: label, onclick: () => changeRooms({ mode: value }) }) })),
    names: h("datalist", { id: "room-people" }),
    person: h("input", { type: "text", id: "room-person", list: "room-people", autocomplete: "off", maxlength: 50 }),
    draft: [], // 함께 있어야 하는 조건으로 묶는 중인 이름
    draftText: h("p", { class: "muted", "aria-live": "polite" }),
    rules: h("div", { class: "presets" }),
    search: h("input", { type: "search", id: "room-search", oninput: () => renderRoomList() }),
    on: h("button", { type: "button", class: "btn btn--ghost btn--small", "data-rooms": "", onclick: () => bulkRooms(true) }),
    off: h("button", { type: "button", class: "btn btn--ghost btn--small", "data-rooms": "", onclick: () => bulkRooms(false) }),
    count: h("p", { class: "muted", "aria-live": "polite" }),
    list: h("ul", { class: "room-list" }),
  };
  const showDraft = () => { ui.draftText.textContent = ui.draft.length ? `함께 있어야 하는 사람: ${ui.draft.join(" + ")} (이름을 더 넣거나 [조건 추가]를 누르세요)` : ""; };
  const take = () => {
    const name = ui.person.value.trim();
    if (name && !ui.draft.includes(name)) ui.draft.push(name);
    ui.person.value = "";
    showDraft();
  };
  const addRule = async () => {
    take();
    if (ui.draft.length && await changeRooms({ addRule: ui.draft })) { ui.draft = []; showDraft(); }
  };
  ui.person.addEventListener("keydown", (e) => { if (e.key === "Enter") addRule(); });
  ui.people = h("div", { class: "field" }, h("label", { for: "room-person", text: "이런 사람이 있는 방" }),
    ui.rules,
    h("div", { class: "feature-actions" }, ui.person,
      h("button", { type: "button", class: "btn btn--ghost btn--small", "data-rooms": "", text: "함께 있을 사람 더하기", onclick: take }),
      h("button", { type: "button", class: "btn btn--small", "data-rooms": "", text: "조건 추가", onclick: addRule }), ui.names),
    ui.draftText,
    h("span", { class: "help", text: "조건이 여러 개면 하나라도 맞는 방을 백업합니다. 대화를 내보낼 때 카카오톡에서 이름을 검색해, 말한 적 없는 참여자의 방도 찾습니다. 이름이 방 이름에 들어 있거나 동명이인이 있으면 그 방도 함께 저장될 수 있습니다." }));
  ui.body = h("div", { class: "fields" },
    h("div", { class: "presets", role: "group", "aria-label": "백업 대상 방식" }, ui.modes.map((m) => m.button)),
    ui.people,
    h("details", {}, h("summary", { text: "방 목록에서 직접 넣고 빼기" }),
      h("div", { class: "field" }, h("label", { for: "room-search", text: "방 이름이나 사람 이름으로 찾기" }), ui.search,
        h("div", { class: "presets" }, ui.on, ui.off), ui.count, ui.list)),
    h("details", {}, h("summary", { text: "알아 둘 점" }), h("ul", { class: "muted" }, [
      "대상이 아닌 방도 내보내는 동안 카카오톡에서는 열립니다. ‘안읽은 방도 읽어서 백업’을 켰다면 읽음 처리됩니다. 저장만 하지 않습니다.",
      "이미 저장한 백업은 지우지 않습니다.",
      "직접 다시 넣은 방에 새 대화가 없으면 ‘전체 다시’로 내보내야 저장됩니다.",
    ].map((text) => h("li", { text })))));
  ui.box = h("section", { class: "feature room-picker", "aria-labelledby": "h-target" }, h("div", { class: "feature-head" }, h("h3", { id: "h-target", text: "백업 대상" })),
    ui.summary, ui.detail, ui.error, ui.empty, ui.body);
  ui.empty.hidden = ui.body.hidden = true;
  return ui;
}

function foundRooms() {
  const words = roomUI.search.value.trim().toLowerCase();
  return roomData.rooms.filter((r) => !words || [r.title || r.id, ...r.people].some((text) => text.toLowerCase().includes(words)));
}

function renderRoomList() {
  const ui = roomUI, found = foundRooms(), words = ui.search.value.trim().toLowerCase();
  const titles = new Map();
  for (const r of roomData.rooms) titles.set(r.title, (titles.get(r.title) || 0) + 1);
  ui.on.textContent = `${words ? "찾은" : "모든"} 방 ${number(found.length)}개 켜기`;
  ui.off.textContent = `${words ? "찾은" : "모든"} 방 ${number(found.length)}개 끄기`;
  ui.on.hidden = ui.off.hidden = !found.length;
  ui.count.textContent = found.length ? "" : "찾는 방이 없습니다.";
  const scroll = ui.list.scrollTop;
  ui.list.replaceChildren(...found.map((r, i) => {
    const person = words && !(r.title || "").toLowerCase().includes(words) ? r.people.find((p) => p.toLowerCase().includes(words)) : null;
    const note = [CHAT_TYPES[r.chatType], r.lastDate ? `마지막 대화 ${r.lastDate}` : "", r.saved ? "저장한 백업 있음" : "",
      r.removed ? "직접 뺌" : r.picked && roomData.mode === "allow" ? "직접 넣음" : r.byRules.length ? `조건: ${r.byRules.join(", ")}` : "",
      r.bySearch.length ? `검색에 나옴: ${r.bySearch.join(", ")}` : "", person ? `대화한 사람: ${person}` : ""].filter(Boolean).join(" · ");
    const title = !r.title ? `이름을 모르는 방 (${r.id})` : titles.get(r.title) > 1 ? `${r.title} (${r.id})` : r.title;
    const input = h("input", { type: "checkbox", id: `room-${i}`, "data-rooms": "", checked: r.included, onchange: () => changeRooms({ ids: [r.id], include: input.checked }) });
    return h("li", { class: "choice" }, input, h("label", { for: input.id }, title, note ? h("span", { class: "muted note", text: note }) : null));
  }));
  ui.list.scrollTop = scroll;
  lockRooms();
}

function renderRooms(data) {
  roomData = data;
  const ui = roomUI, only = data.mode === "allow";
  const on = data.rooms.filter((r) => r.included).length;
  const picked = data.rooms.filter((r) => r.included && r.picked && !r.byRules.length).length;
  const removed = data.rooms.filter((r) => r.removed).length;
  const nothing = only && !on && !data.rules.length;
  ui.summary.textContent = only ? (nothing ? "고른 것이 없어 아무 방도 저장하지 않습니다" : `조건에 맞는 방 ${number(on)}개`) : `모든 방${removed ? ` (${number(removed)}개 제외)` : ""}`;
  ui.detail.textContent = only && !nothing ? `사람 조건 ${number(data.rules.length)}개 · 직접 넣은 방 ${number(picked)}개 · 직접 뺀 방 ${number(removed)}개. 개수는 지금 아는 방 기준입니다.` : only ? "" : "새로 생긴 방도 백업합니다.";
  ui.box.classList.toggle("room-picker--warn", nothing);
  ui.error.textContent = "";
  ui.empty.hidden = !!data.rooms.length;
  ui.body.hidden = false;
  for (const m of ui.modes) m.button.setAttribute("aria-pressed", String(m.value === data.mode));
  ui.people.hidden = !only;
  ui.names.replaceChildren(...data.knownPeople.map((name) => h("option", { value: name })));
  ui.rules.replaceChildren(...data.rules.map((rule) => h("button", { type: "button", class: "btn btn--ghost btn--small", "data-rooms": "",
    text: `${rule.names.join(" + ")}${rule.names.length > 1 ? " 함께" : ""} (방 ${number(rule.rooms)}개) 빼기`, onclick: () => changeRooms({ removeRule: rule.names }) })));
  renderRoomList();
}

function lockRooms() {
  const running = !!job && job.state !== "done";
  roomUI.box.querySelectorAll("[data-rooms]").forEach((el) => { el.disabled = running || roomUI.box.dataset.busy === "true"; });
}

async function loadRooms() {
  try { renderRooms(await api("/api/rooms")); } catch (e) { roomUI.error.textContent = e.message; }
}

async function changeRooms(body) {
  roomUI.box.dataset.busy = "true";
  lockRooms();
  let data = null, failed = "";
  try { data = await api("/api/rooms", body); } catch (e) { failed = e.message; }
  delete roomUI.box.dataset.busy;
  if (data) renderRooms(data);
  else if (roomData) renderRooms(roomData); // 저장하지 못한 체크는 되돌린다
  roomUI.error.textContent = failed;
  return !failed;
}

const bulkRooms = (include) => changeRooms({ ids: foundRooms().map((r) => r.id), include });

// ---- 기능 목록 ----
function field(feature, o) {
  const id = `${feature.id}-${o.key}`;
  const radios = o.kind === "choice" && o.choices.length <= 4;
  let control;
  if (o.kind === "flag") control = choice(h("input", { type: "checkbox", id, checked: o.default === true }), o.label, o.warn);
  else if (radios) {
    control = h("div", { class: "choices", id, role: "radiogroup" }, o.choices.map((c, i) =>
      choice(h("input", { type: "radio", name: id, id: `${id}-${i}`, value: c.value, checked: c.value === o.default }), c.label)));
  } else if (o.kind === "choice" || o.kind === "room") {
    const options = o.kind === "room" ? [{ value: "", label: feature.approve ? "방을 고르세요" : "모든 방" }] : o.choices;
    control = h("select", { id }, options.map((c) => h("option", { value: c.value, text: c.label, selected: c.value === o.default })));
  } else if (o.kind === "date") control = h("input", { type: o.kind, id });
  else control = h("input", { type: "number", id, min: o.min, max: o.max, step: o.kind === "float" ? "any" : "1", inputmode: "decimal", value: o.default });
  const label = o.kind === "flag" ? null : radios ? h("span", { class: "label", text: o.label }) : h("label", { for: id, text: o.label });
  const presets = o.presets.length ? h("div", { class: "presets" }, o.presets.map((p) => h("button", { type: "button", class: "btn btn--ghost btn--small", text: `최근 ${p.label}`,
    onclick: () => { const d = new Date(Date.now() - p.days * 86400000); control.value = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; } }))) : null;
  // '지난 실행 구간'은 날짜 칸이 숨겨져 있어도 보이도록 범위를 고르는 설정의 선택지 위에 둔다
  const ranged = feature.options.find((x) => x.lastRange && x.showWhen.key === o.key);
  const lastRange = ranged ? h("div", { class: "last-range", "data-input": `${feature.id}-${ranged.key}`, "data-scope": id }) : null;
  return h("div", { class: "field", id: `${id}-field`, hidden: !!o.showWhen }, label, lastRange, control, presets, o.help ? h("span", { class: "help", text: o.help }) : null);
}

function readValues(feature) {
  const values = {};
  for (const o of feature.options) {
    if ($(`${feature.id}-${o.key}-field`).hidden) continue; // 지금 고른 것과 상관없어 숨겨진 설정은 보내지 않는다
    const el = $(`${feature.id}-${o.key}`);
    if (o.kind === "flag") values[o.key] = el.checked;
    else if (o.kind === "choice" && o.choices.length <= 4) values[o.key] = el.querySelector("input:checked").value;
    else if (el.value !== "") values[o.key] = el.value;
  }
  return values;
}

function suggestionsView(data, chooseRoom) {
  if (!data.count) return h("p", { text: "조건에 맞는 첨부가 없습니다." });
  const download = h("button", { type: "button", class: "btn btn--ghost", text: "후보 목록 CSV 저장", onclick: () => {
    const url = URL.createObjectURL(new Blob(["\uFEFF", data.csv], { type: "text/csv;charset=utf-8" }));
    h("a", { href: url, download: "kakaotalk-cleanup-candidates.csv" }).click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } });
  return h("div", { class: "cleanup-review" }, h("p", { text: `방 ${number(data.rooms.length)}개 · 후보 ${number(data.count)}개 · ${size(data.bytes)}` }),
    h("table", { class: "data room-data" },
      h("thead", {}, h("tr", {}, ["방", "후보", "용량"].map((label, i) => h("th", { scope: "col", class: i ? "num" : "", text: label })))),
      h("tbody", {}, data.rooms.map((room) => h("tr", {},
        h("th", { scope: "row", title: room.id }, chooseRoom ? h("button", { type: "button", class: "link", text: room.title, onclick: () => chooseRoom(room.id) }) : room.title),
        h("td", { class: "num", text: `${number(room.count)}개` }), h("td", { class: "num", text: size(room.bytes) }))))),
    download);
}

function cleanupView(feature, data, result, error) {
  const { candidates, skipped, room, reviewId } = data;
  const move = reviewId ? h("button", { type: "button", class: "btn btn--danger", "data-run": feature.id,
    text: "휴지통 이동 승인", onclick: async () => {
      if (!window.confirm(`‘${room}’의 후보 ${number(candidates.length)}개를 톡클라우드 휴지통으로 옮길까요?`)) return;
      move.dataset.busy = "true";
      move.disabled = true;
      try {
        render(await api(feature.approve, { reviewId, confirmed: true }));
        window.scrollTo({ top: 0, behavior: "smooth" });
      } catch (e) {
        error.textContent = e.message;
      } finally {
        result.replaceChildren();
      }
    } }) : null;
  return h("div", { class: "cleanup-review" },
    h("p", { text: candidates.length ? `‘${room}’에서 휴지통으로 옮길 파일 ${number(candidates.length)}개 · ${size(candidates.reduce((sum, c) => sum + c.bytes, 0))}` : "검증을 통과해 옮길 수 있는 파일이 없습니다." }),
    candidates.length ? h("table", { class: "data room-data" },
      h("thead", {}, h("tr", {}, h("th", { scope: "col", text: "백업 파일명" }), h("th", { scope: "col", class: "num", text: "용량" }))),
      h("tbody", {}, candidates.map((c) => h("tr", {}, h("th", { scope: "row" }, c.name, h("span", { class: "muted note", text: c.kind })),
        h("td", { class: "num", text: size(c.bytes) }))))) : null,
    skipped.length ? h("details", {}, h("summary", { text: `후보에서 제외된 항목 ${number(skipped.length)}개` }),
      h("ul", {}, skipped.map((text) => h("li", { text })))) : null,
    move ? h("p", { class: "muted", text: "승인하면 Chrome이 열립니다. 필요하면 톡클라우드에 로그인하세요. 이 PC의 백업 파일은 그대로 남습니다. 사용 용량은 톡클라우드 휴지통에서 영구 삭제해야 줄어듭니다." }) : null,
    move);
}

const featureHead = (f, ...extra) => h("div", { class: "feature-head" }, h("h3", { text: f.title }), extra, f.tags.map(tag));

// ---- 예약 실행 ----
let scheduleUI = null;

function scheduleRow(f) {
  const error = h("span", { class: "error", role: "alert" });
  const time = h("input", { type: "time", id: "schedule-time" });
  const unread = h("input", { type: "checkbox", id: "schedule-unread" });
  const confirm = h("input", { type: "checkbox", id: "schedule-confirm" });
  const save = async (at) => {
    error.textContent = "";
    try {
      const data = await api(f.schedule, { time: at, readUnread: unread.checked, confirmed: confirm.checked });
      scheduleUI.filled = false; // 저장한 값으로 다시 채운다
      render(data);
    } catch (e) { error.textContent = e.message; }
  };
  const on = h("button", { type: "button", class: "btn", text: "예약 저장", onclick: () => {
    if (!time.value) error.textContent = "시각을 입력하세요.";
    else save(time.value);
  } });
  const off = h("button", { type: "button", class: "btn btn--ghost", text: "예약 끄기", hidden: true, onclick: () => save("") });
  const status = h("p", { class: "schedule-status", "aria-live": "polite" });
  scheduleUI = { time, unread, off, status, filled: false };
  return h("article", { class: "feature", id: `step-${f.id}` }, featureHead(f),
    h("p", { class: "muted", text: f.summary }),
    status,
    h("div", { class: "fields" },
      h("div", { class: "field" }, h("label", { for: time.id, text: "매일 시작할 시각" }), time),
      h("div", { class: "field" }, choice(unread, "안읽은 방도 읽어서 백업", "주의"),
        h("span", { class: "help", text: "켜면 자리를 비운 동안 안읽은 방이 읽음 처리되어 상대에게 읽음으로 보일 수 있습니다." }))),
    callout(f.notice, "예약 전 준비와 주의"),
    choice(confirm, "위 준비·주의사항을 읽었고 예약합니다"),
    h("div", { class: "feature-actions" }, on, off, error));
}

const RESULTS = { started: "시작함", missed: "건너뜀", failed: "시작하지 못함" };
function renderSchedule(s) {
  if (!s || !scheduleUI) return;
  const ui = scheduleUI;
  if (s.error) { ui.status.textContent = s.error; return; }
  if (!ui.filled) {
    ui.filled = true;
    ui.time.value = s.time;
    ui.unread.checked = s.readUnread;
  }
  ui.off.hidden = !s.time;
  const lines = [s.time ? `예약 켜짐: 매일 ${s.time} · 다음 ${s.next.replace("T", " ")}` : "예약이 꺼져 있습니다."];
  if (s.waiting) lines.push(s.waiting);
  if (s.last) lines.push(`지난 예약 ${s.last.slot.slice(0, 16).replace("T", " ")}: ${RESULTS[s.last.result]}${s.last.message ? ` — ${s.last.message}` : ""}`);
  ui.status.textContent = lines.join("\n");
}

function featureRow(f, step) {
  const head = (...extra) => h("div", { class: "feature-head" }, step ? h("span", { class: "step-no", text: step }) : null, h("h3", { text: f.title }), extra, f.tags.map(tag));
  if (f.status !== "ready") return h("article", { class: "feature feature--planned" },
    head(h("span", { class: "tag", text: "준비 중" })), h("p", { class: "muted", text: f.summary }));
  const preview = f.preview;
  const result = preview ? h("div", { class: "cleanup-review", "aria-live": "polite" }) : null;
  let previewRequest = 0;
  const fields = (list) => h("div", { class: "fields" }, list.map((o) => field(f, o)));
  const primary = f.options.filter((o) => o.primary);
  const more = f.options.filter((o) => !o.primary);
  const error = h("span", { class: "error", role: "alert" });
  const confirm = f.notice.length ? h("input", { type: "checkbox", id: `${f.id}-confirm` }) : null;
  const wire = (root) => { // '이 값을 골랐을 때만 보이는' 설정을 고른 값에 맞춰 보이거나 숨긴다
    for (const o of f.options.filter((x) => x.showWhen)) {
      const controller = root.querySelector(`#${f.id}-${o.showWhen.key}`), target = root.querySelector(`#${f.id}-${o.key}-field`);
      controller.addEventListener("change", () => { target.hidden = controller.querySelector("input:checked").value !== o.showWhen.value; });
    }
  };
  // 방 하나를 골랐으면 옮길 파일까지 이어서 확인하고, 아니면 무엇을 해야 옮길 수 있는지 알린다
  const search = async (request) => {
    const values = readValues(f);
    const data = await api(preview, values);
    if (request !== previewRequest) return;
    const move = h("div", { class: "cleanup-review" });
    const chooseRoom = values.room ? null : (id) => { $(`${f.id}-room`).value = id; run.click(); };
    result.replaceChildren(suggestionsView(data, chooseRoom), move);
    if (!data.count) return;
    if (!values.room) move.append(h("p", { class: "muted", text: "휴지통으로 옮기려면 위 표에서 방 이름을 누르세요." }));
    else if (!meta.cleanupRooms.includes(values.room)) move.append(h("p", { text: `이 방은 휴지통 이동을 허용하지 않았습니다. 옮기려면 config.local.toml의 [cleanup] allow에 방 ID ${values.room}를 적고 새로고침하세요.` }));
    else {
      move.textContent = "옮길 파일을 확인하는 중입니다…";
      const review = await api(f.review, values);
      if (request === previewRequest) move.replaceChildren(cleanupView(f, review, result, error));
    }
  };
  const run = h("button", { type: "button", class: "btn", "data-run": f.id, text: preview ? "후보 찾기" : "실행", onclick: async () => {
    error.textContent = "";
    if (preview) {
      const request = ++previewRequest;
      result.textContent = "정리 후보를 찾는 중입니다…";
      run.dataset.busy = "true";
      run.disabled = true;
      try {
        await search(request);
        render();
      } catch (e) {
        if (request === previewRequest) {
          result.replaceChildren();
          error.textContent = e.message;
        }
      } finally {
        delete run.dataset.busy;
        run.disabled = !!job && job.state !== "done";
      }
      return;
    }
    try {
      render(await api("/api/run", { feature: f.id, values: readValues(f), confirmed: confirm ? confirm.checked : true }));
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (e) { error.textContent = e.message; }
  } });
  const article = h("article", { class: "feature", id: `step-${f.id}` },
    head(),
    h("p", { class: "muted", text: f.summary }),
    f.id === "verify" ? h("div", { id: "verify-result", class: "cleanup-review" }) : null,
    f.id === "cleanup" ? h("p", { id: "trashed-count", class: "muted", hidden: true }) : null,
    primary.length ? fields(primary) : null,
    more.length ? h("details", {}, h("summary", { text: "더 많은 설정" }), fields(more)) : null,
    confirm ? callout(f.notice, "시작 전 준비와 주의") : null,
    confirm ? choice(confirm, "위 준비·주의사항을 읽었고 진행합니다") : null,
    h("div", { class: "feature-actions" }, run, error), result);
  if (preview) article.addEventListener("change", () => {
    previewRequest++;
    error.textContent = "";
    result.replaceChildren();
  });
  wire(article);
  return article;
}

function selectTab(id) {
  for (const g of meta.groups) {
    const on = g.id === id;
    tabButtons[g.id].setAttribute("aria-selected", on);
    tabButtons[g.id].tabIndex = on ? 0 : -1;
    $(`panel-${g.id}`).hidden = !on;
  }
  const bar = $("tabs"), tab = tabButtons[id];
  bar.scrollLeft = tab.offsetLeft - (bar.clientWidth - tab.clientWidth) / 2; // 좁은 화면에서 탭 줄이 밀릴 때 선택한 탭이 보이게 한다
  history.replaceState(null, "", `#${id}`);
}

function renderFeatures() {
  const ids = meta.groups.map((g) => g.id);
  $("tabs").replaceChildren(...meta.groups.map((g, i) => (tabButtons[g.id] = h("button", {
    type: "button", class: "tab", role: "tab", id: `tab-${g.id}`, "aria-controls": `panel-${g.id}`, text: g.title, onclick: () => selectTab(g.id),
    onkeydown: (e) => {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
      if (!step) return;
      const next = ids[(i + step + ids.length) % ids.length];
      selectTab(next);
      tabButtons[next].focus();
    },
  }))));
  $("panels").replaceChildren(...meta.groups.map((g) => {
    const items = meta.features.filter((f) => f.group === g.id);
    const ready = items.filter((f) => f.status === "ready" && !f.schedule);
    const scheduled = items.filter((f) => f.status === "ready" && f.schedule);
    // 단계가 있는 탭은 맨 위에 전체 순서와 마지막으로 한 때를 보인다
    const index = g.steps ? h("ol", { class: "step-index" }, ready.map((f) => h("li", {},
      h("button", { type: "button", class: "link", text: f.title, onclick: () => goStep(f.id) }), h("span", { class: "muted", id: `last-${f.id}` })))) : null;
    if (g.id === "backup") roomUI = buildRoomPicker();
    const rows = ready.map((f, i) => featureRow(f, g.steps ? i + 1 : 0));
    if (g.id === "backup") rows.splice(1, 0, roomUI.box); // 목록을 수집한 다음, 내보내기 전에 대상을 정한다
    return h("div", { class: "card panel", role: "tabpanel", id: `panel-${g.id}`, "aria-labelledby": `tab-${g.id}`, hidden: true },
      index,
      rows,
      scheduled.map(scheduleRow),
      items.filter((f) => f.status !== "ready").map((f) => featureRow(f, 0)));
  }));
  selectTab(ids.includes(location.hash.slice(1)) ? location.hash.slice(1) : ids[0]);
  loadRooms();
}

// ---- 실행 중인 작업 ----
function buildJobPanel() {
  const ui = {
    title: h("h2"), elapsed: h("span", { class: "muted" }), warning: h("div", { class: "callout callout--warn" }),
    stats: h("p", { class: "job-stats" }), detail: h("p", { class: "muted" }), bar: h("progress"), guide: h("p"), result: h("p"),
    stop: h("button", { type: "button", class: "btn btn--danger", text: "멈추기", onclick: () => control({}) }),
    force: h("button", { type: "button", class: "btn btn--ghost", text: "강제 종료", onclick: () => confirmForce() }),
    close: h("button", { type: "button", class: "btn btn--ghost", text: "닫기", onclick: () => { dismissed = job.startedAt; render(); } }),
    log: h("pre", { class: "log" }), logSummary: h("summary"),
  };
  ui.logBox = h("details", { open: true }, ui.logSummary, ui.log); // 로그는 처음부터 펼쳐 둔다
  ui.actions = h("div", { class: "feature-actions" }, ui.stop, ui.force, ui.close);
  $("job").replaceChildren(h("div", { class: "row" }, ui.title, ui.elapsed), ui.warning, ui.stats, ui.detail, ui.bar, ui.guide, ui.result, ui.actions, ui.logBox);
  return ui;
}

async function control(body) {
  try { render(await api("/api/stop", body)); } catch (e) { alert(e.message); }
}
function confirmForce() {
  if (confirm("강제로 종료하면 처리 중이던 방과 저장을 마치지 못할 수 있고, 카카오톡에 저장 창이 남을 수 있습니다. 종료할까요?")) control({ force: true });
}

// 진행 수치는 단계마다 따로 기록된다(순회·안읽은 방 읽기). 단계별 한 줄과 전체 합계로 보인다.
function phaseLines(p) {
  const w = (p.phases || {}).walk, u = (p.phases || {}).unread, lines = [];
  if (w) lines.push(`목록 내보내기: 방 ${w.rows ?? 0}개 확인 · 내보냄 ${w.exported ?? 0} · 안읽어서 건너뜀 ${w.skippedUnread ?? 0} · 실패 ${w.failures ?? 0}`);
  if (u) lines.push(`안읽은 방 읽기: ${u.attempts ?? 0}번 시도 · 내보냄 ${u.exported ?? 0} · 실패 ${u.failures ?? 0}`);
  return lines;
}

function totalLine(p) {
  const w = (p.phases || {}).walk || {}, u = (p.phases || {}).unread || {};
  return `내보낸 방 ${(w.exported ?? 0) + (u.exported ?? 0)}개 · 실패 ${(w.failures ?? 0) + (u.failures ?? 0)}개`;
}

function progressText(p, feature) {
  if (feature === "folder") return ["백업 폴더를 옮기는 중", "끝날 때까지 이 창과 검은 창을 닫지 마세요. 진행 상황은 아래 로그에 나옵니다."];
  const lines = phaseLines(p).join("\n"), w = (p.phases || {}).walk || {};
  switch (p.phase) {
    case "walk": return [lines, w.autoStop ? `바뀌지 않은 방이 연속 ${w.unchanged}/${w.unchangedLimit}개 — ${w.unchangedLimit}개가 되면 자동 종료` : "목록 끝까지 처리합니다."];
    case "unread": return [lines, "안읽음 탭이 빌 때까지 반복합니다. 새 대화가 오면 개수가 늘 수 있습니다."];
    case "search": return [lines, `사람 조건을 카카오톡 검색으로 확인하는 중 (${(p.phases.search || {}).current ?? 1}/${(p.phases.search || {}).total ?? 1}번째 이름)`];
    case "save": return [lines, "방 폴더에 저장하는 중. 방이 많으면 몇 분 걸립니다."];
    default: return ["진행 중", "로그에서 상황을 볼 수 있습니다."];
  }
}

function downloadProgress(p, done) {
  const d = p.download;
  if (d.total === null) return done ? ["", ""] : ["톡클라우드 목록을 불러오는 중입니다.", ""];
  const targets = `방별 첨부 목록 ${number(d.checked)} / ${number(d.total)}개 확인`;
  const stats = `${d.dryRun ? "받을 항목" : "받음"} ${number(d.downloaded)}개 (${size(d.bytes)}) · 실패 ${number(d.failed)}건`;
  const room = d.room ? `${d.room} · ${d.kind === "FILE" ? "파일" : "사진·동영상"}` : "";
  const detail = done ? d.stopReason : p.state === "finished" && !d.stopReason ? "기본 검증 중입니다." : d.stopReason || room;
  return [`${targets}\n${stats}`, detail];
}

function resultText(job, p) {
  if (job.forced && job.feature === "folder") return ["bad", "옮기기를 중단했습니다. 아래 ‘백업 현황’의 백업 폴더를 확인하고 필요하면 다시 옮기세요."];
  if (job.forced && job.feature === "cleanup") return ["bad", "휴지통 이동을 중단했습니다. 톡클라우드 휴지통에서 이동된 항목을 확인하세요."];
  if (job.forced && job.feature === "download") return ["bad", "첨부 받기를 중단했습니다. 다시 실행하면 이어서 받습니다."];
  if (job.forced) return ["bad", "강제로 종료했습니다. 카카오톡에 저장 창이 남아 있으면 직접 닫으세요."];
  if (p.outcome) return [p.outcome.kind === "aborted" ? "bad" : "ok", p.outcome.text]; // 종료 코드로 짐작하지 않고 작업이 알려 준 결과를 보인다
  if (job.stopRequested || p.stopped) return ["ok", "멈췄습니다. 그때까지 한 작업은 저장했습니다."];
  switch (job.exitCode) {
    case 0: return ["ok", "끝났습니다."];
    case 1: return ["bad", "끝났지만 확인할 항목이나 오류가 있습니다. 로그를 확인하세요."];
    default: return ["bad", "중단되었습니다. 로그에서 이유를 확인하세요."];
  }
}

function renderJob() {
  const panel = $("job");
  if (!job || job.startedAt === dismissed) { panel.hidden = true; document.title = "KakaoTalk Archive"; return; }
  panel.hidden = false;
  jobUI = jobUI || buildJobPanel();
  const ui = jobUI, p = job.progress || {}, done = job.state === "done";
  const screen = (meta.features.find((f) => f.id === job.feature) || {}).screen;
  const [kind, text] = done ? resultText(job, p) : ["", ""];
  panel.className = `card job${kind ? ` job--${kind}` : ""}`;
  ui.title.textContent = `${done ? "끝남" : job.state === "stopping" ? "멈추는 중" : "실행 중"}: ${job.title}`;
  document.title = done ? "KakaoTalk Archive" : `(실행 중) ${job.title}`;
  ui.elapsed.textContent = `경과 ${duration(job.elapsed)}`;
  ui.warning.hidden = done || !screen;
  ui.warning.textContent = `지금은 이 화면을 건드리지 말고, 휴대폰으로 대화를 읽거나 보내지 마세요.`;
  const download = job.feature === "download" && p.download;
  const lines = done ? phaseLines(p) : [];
  const [stats, detail] = download ? downloadProgress(p, done)
    : done ? [lines.length ? totalLine(p) : "", lines.join("\n")] : progressText(p, job.feature);
  ui.stats.textContent = stats;
  ui.stats.hidden = !ui.stats.textContent;
  ui.detail.textContent = detail;
  ui.detail.hidden = !ui.detail.textContent;
  ui.bar.hidden = done || download?.total === 0;
  ui.bar.setAttribute("aria-label", download ? "방별 첨부 확인 진행률" : "작업 진행률");
  if (download?.total > 0 && p.state !== "finished") {
    ui.bar.max = download.total;
    ui.bar.value = download.checked;
  } else {
    ui.bar.removeAttribute("max");
    ui.bar.removeAttribute("value");
  }
  ui.guide.hidden = done;
  ui.guide.textContent = job.state === "stopping" ? "멈추는 중입니다. 몇 초~1분 걸릴 수 있습니다."
    : job.graceful ? `멈추려면 ${meta.stopKey} 키 또는 [멈추기]. 처리 중인 방까지 마치고 저장합니다.` : "[멈추기]를 누르면 바로 중단합니다.";
  ui.stop.hidden = done || job.state === "stopping";
  ui.force.hidden = done || !(job.state === "stopping" && job.graceful);
  ui.close.hidden = !done;
  ui.result.hidden = !done;
  ui.result.textContent = text;
  ui.logSummary.textContent = `자세한 로그 (${job.log.length}줄${job.logFile ? ` · 파일: ${job.logFile}` : ""})`;
  const atEnd = ui.log.scrollTop + ui.log.clientHeight >= ui.log.scrollHeight - 8;
  ui.log.textContent = job.log.join("\n");
  if (atEnd) ui.log.scrollTop = ui.log.scrollHeight;
}

function render(data) {
  if (data) {
    job = data.job;
    renderFolder(data.folder);
    renderSchedule(data.schedule);
    if (data.status) { renderStatus(data.status, data.data, data.folder); renderLastRange(data.status); }
  }
  renderJob();
  const running = job && job.state !== "done";
  if (roomData) lockRooms();
  if (wasRunning && !running) loadRooms(); // 작업이 끝나면 새로 알게 된 방이 있을 수 있다
  wasRunning = !!running;
  document.querySelectorAll(".pending-save").forEach((box) => { box.hidden = !!running; }); // 작업 중에는 파일이 늘어나는 중이다
  const liveGroup = running ? (meta.features.find((f) => f.id === job.feature) || {}).group : null;
  document.querySelectorAll("button[data-run]").forEach((b) => {
    const planned = meta.features.find((f) => f.id === b.dataset.run).status !== "ready";
    b.disabled = planned || running || b.dataset.busy === "true";
    b.title = running && !planned ? "다른 작업이 실행 중입니다" : "";
  });
  for (const g of meta.groups) {
    const btn = tabButtons[g.id], live = btn.querySelector(".live");
    if (g.id === liveGroup && !live) btn.append(h("span", { class: "live", text: "실행 중" }));
    else if (g.id !== liveGroup && live) live.remove();
  }
  $("folder-change").disabled = !!running || $("folder-change").dataset.busy === "true";
  if (running) $("folder-plan").replaceChildren();
  $("quit").disabled = !!running;
  $("quit").title = running ? "작업이 실행 중입니다. 먼저 멈추세요" : "";
}

async function poll() {
  try {
    render(await api("/api/state"));
    failures = 0;
    $("offline").hidden = true;
  } catch (e) {
    if (e.offline && ++failures >= 2) $("offline").hidden = false;
  }
  setTimeout(poll, job && job.state !== "done" ? 1000 : 3000);
}

$("open-archive").addEventListener("click", async () => {
  try { await api("/api/open", {}); } catch (e) { alert(e.message); }
});

$("folder-change").addEventListener("click", chooseFolder);

$("quit").addEventListener("click", async () => {
  if (!confirm("대시보드를 종료할까요?")) return;
  try { await api("/api/quit", {}); } catch (e) { if (!e.offline) return alert(e.message); }
  $("offline").textContent = "대시보드를 종료했습니다. 이 탭과 검은 창은 닫아도 됩니다."; // 종료되어 연결이 끊긴 것이 정상이다
  $("offline").hidden = false;
});

// 면책 안내는 [확인했습니다]를 누른 뒤부터 한 줄로 접어 둔다
$("disclaimer").open = !localStorage.getItem("disclaimerRead");
$("disclaimer-ok").addEventListener("click", () => {
  localStorage.setItem("disclaimerRead", "1");
  $("disclaimer").open = false;
});

(async () => {
  try { meta = await api("/api/features"); } catch (e) { $("status").textContent = e.message; return; }
  renderFeatures();
  poll();
})();
