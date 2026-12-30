import { datePicker, el, iso, ms, nice, today, MONTHS } from "/static/datepicker.js";

const $ = (id) => document.getElementById(id);
const DAY = 86400000, FIRST = "2017-01-01", START = ms(FIRST), WHOLE = ms(today) - START;
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
const dayBefore = (day) => iso(ms(day) - DAY);

async function api(path, options) {
  const reply = await fetch(path, options);
  if (reply.status === 204) return null;
  const body = await reply.json().catch(() => ({}));
  if (!reply.ok) {
    const detail = Array.isArray(body.detail) ? body.detail.map((d) => d.msg).join("; ") : body.detail;
    throw new Error(detail || `Something went wrong (${reply.status}). Please try again.`);
  }
  return body;
}
const key = () => $("key").value.trim();
const auth = () => (key() ? { headers: { Authorization: `Bearer ${key()}` } } : {});
const button = (text, onclick, className = "") => el("button", { type: "button", textContent: text, onclick, className });

const AREAS = { "Lending and credit": "lending", "Payments and accounts": "payments",
  "Privacy and security": "privacy", "Money laundering": "crime" };
const KINDS = { rule: "Rule", commentary: "Official commentary", appendix: "Appendix", policy: "Your policy" };
const from = (area, text) => {
  const node = el("span", { className: "from", textContent: text });
  node.dataset.area = AREAS[area] || "policy";
  return node;
};

/* ---- choosing the day ---- */
const changes = new Map(); // day -> how many rule texts changed
let day = today;
const dayPicker = datePicker($("day"), { value: today, min: FIRST, marks: () => changes, onpick: (d) => { setDay(d); again(); } });
const slider = $("slider");
slider.max = WHOLE / DAY;

function setDay(value) {
  day = value;
  dayPicker.set(day);
  slider.value = (ms(day) - START) / DAY;
  const share = (ms(day) - START) / WHOLE;
  slider.setAttribute("aria-valuetext", nice(day, "long"));
  $("bubble").textContent = day === today ? "Today" : nice(day);
  $("timeline").style.setProperty("--at", share);
  for (const bar of $("bars").children) bar.classList.toggle("past", +bar.dataset.at <= share);
}
slider.oninput = () => setDay(iso(START + slider.value * DAY));
slider.onchange = () => again();

function drawBars() {
  const months = new Map();
  for (const [d, n] of changes) if (d > FIRST) months.set(d.slice(0, 7), (months.get(d.slice(0, 7)) || 0) + n);
  const most = Math.sqrt(Math.max(...months.values()));
  const svg = $("bars");
  svg.setAttribute("viewBox", "0 0 1000 44");
  for (const [month, n] of months) {
    const at = Math.max(0, (ms(`${month}-01`) - START) / WHOLE), height = 5 + 39 * (Math.sqrt(n) / most);
    const bar = document.createElementNS("http://www.w3.org/2000/svg", "rect");
    for (const [k, v] of Object.entries({ x: at * 1000, y: 44 - height, width: 6, height, rx: 1.5 })) bar.setAttribute(k, v);
    bar.dataset.at = at;
    svg.append(bar);
  }
  slider.onpointermove = (event) => {
    const box = svg.getBoundingClientRect();
    const month = iso(START + Math.min(1, Math.max(0, (event.clientX - box.left) / box.width)) * WHOLE).slice(0, 7);
    slider.title = `${MONTHS[+month.slice(5) - 1]} ${month.slice(0, 4)}: ${plural(months.get(month) || 0, "rule text")} changed`;
  };
  for (let y = 2017; y <= +today.slice(0, 4); y++) {
    const mark = el("span", { textContent: y });
    mark.style.left = `${100 * (ms(`${y}-01-01`) - START) / WHOLE}%`;
    $("years").append(mark);
  }
  setDay(day);
}

/* ---- topic ---- */
let regulations = [], topic = { label: "All topics", keys: [] };
function chooseTopic(next) {
  topic = next;
  drawTopics();
  again();
}
function drawTopics() {
  const all = { label: "All topics", keys: [] };
  const options = [all, ...Object.keys(AREAS).map((area) => (
    { label: area, area, keys: regulations.filter((r) => r.area === area).map((r) => r.key) }))];
  if (!options.some((o) => o.label === topic.label)) options.push(topic); // one regulation
  $("areas").replaceChildren(...options.map((option) => {
    const chosen = option.label === topic.label;
    const chip = button(chosen && option.one ? `${option.label} ×` : option.label, () => chooseTopic(chosen ? all : option), "chip");
    chip.setAttribute("aria-pressed", String(chosen));
    if (option.area) chip.dataset.area = AREAS[option.area];
    return chip;
  }));
}
const only = (r) => ({ label: r.name, area: r.area, keys: [r.key], one: true });

/* ---- search ---- */
let latest = 0; // ignores a slow answer that arrives after a newer one
const again = () => { if ($("question").value.trim().length > 1) runSearch(); else remember(); };

function remember() {
  const place = new URLSearchParams();
  if ($("question").value.trim()) place.set("q", $("question").value.trim());
  if (day !== today) place.set("on", day);
  history.replaceState(null, "", place.size ? `?${place}` : "/");
}

function clearSearch() {
  latest++;
  $("results").replaceChildren();
  $("message").replaceChildren();
  $("reader").hidden = true;
}

async function runSearch({ exact = false, everywhere = false } = {}) {
  const question = $("question").value.trim();
  hideSuggestions();
  if (question.length < 2) { $("question").focus(); return; }
  remember();
  const mine = ++latest;
  document.body.classList.add("searching", "busy");
  const query = new URLSearchParams({ q: question, on: day });
  if (exact) query.set("exact", "true");
  if (everywhere) query.set("everywhere", "true");
  for (const k of topic.keys) query.append("regulation", k);
  try {
    const found = await api(`/api/search?${query}`, auth());
    if (mine !== latest) return;
    $("reader").hidden = true;
    showAnswer(found, question);
  } catch (error) {
    if (mine === latest) { $("results").replaceChildren(); $("message").replaceChildren(note("That search did not work", error.message)); }
  } finally { if (mine === latest) document.body.classList.remove("busy"); }
}

function note(title, text, ...more) {
  return el("div", { className: "note" }, el("h2", { textContent: title }), el("p", { textContent: text }), ...more);
}

function showAnswer(found, question) {
  const parts = [], words = found.searched_for.toLowerCase().match(/[a-z]{4,}/g) || [];
  const list = (hits) => $("results").replaceChildren(...hits.map((hit) => result(hit, words)));
  if (found.corrected) {
    parts.push(el("p", { className: "spelling" }, "Showing results for ", el("strong", { textContent: found.searched_for }), ". ",
      button(`Search for “${question}” instead`, () => runSearch({ exact: true }), "link")));
  }
  const other = found.not_in_force_on_this_date;
  if (other) {
    const [begin, end] = other.in_force[other.in_force.length - 1];
    const later = begin > day, jump = later ? other.in_force[0][0] : dayBefore(end);
    parts.push(el("div", { className: "note warn" },
      el("p", {}, el("strong", { textContent: other.heading.replace(/\.$/, "") }),
        found.results.length ? ` may fit better, but it was not in force on ${nice(day)}. ` : ` was not in force on ${nice(day)}. `,
        later ? `It began on ${nice(jump)}.` : `It ended on ${nice(jump)}.`),
      button(`Go to ${nice(jump)}`, () => { setDay(jump); runSearch(); })));
  }
  if (found.match === "none") {
    parts.push(note("Tell me a little more", "Those words are too common to search for. Name the topic, such as “late fees” or “wrong charge on my card”."));
  } else if (found.match === "name") {
    for (const r of found.regulations) browse(r);
  } else if (found.match === "weak") {
    const show = button("Show the nearest rules anyway", () => { list(found.results); show.remove(); });
    parts.push(note("I could not find a close match", "This covers US rules on lending, payments, privacy and money laundering. Try other words, or choose “All topics”.",
      found.results.length ? show : ""));
  } else if (!found.results.length && !other) {
    parts.push(note("No rules here on this day", "Try a later day, or choose “All topics”."));
  }
  if (found.only_in_named) {
    parts.push(el("p", { className: "spelling" }, "Only in ", el("strong", { textContent: found.regulations.map((r) => r.name).join(" and ") }), ". ",
      button("Search everything", () => runSearch({ everywhere: true }), "link")));
  }
  $("message").replaceChildren(...parts);
  list(found.match === "good" ? found.results : []);
}

async function browse(r) {
  const mine = latest;
  const { rules } = await api(`/api/regulations/${r.key}?on=${day}`);
  if (mine !== latest) return;
  $("message").append(el("section", { className: "note" }, from(r.area, r.area), el("h2", { textContent: r.name }),
    button("Search only here", () => { $("question").value = ""; chooseTopic(only(r)); $("question").focus(); }),
    el("p", { textContent: rules.length ? `${plural(rules.length, "rule")} in force on ${nice(day)}. Choose one to read it.` : `Nothing was in force on ${nice(day)}.` }),
    el("ul", { className: "index" }, ...rules.map((s) => el("li", {}, button(s.heading, () => read(s.id), "link"))))));
}

function highlight(text, words) {
  const stems = words.filter((w) => !/^(when|what|does|must|with|that|this|have|from|will|they|than|your|about|should|which|where|there|their|would|could)$/.test(w))
    .map((w) => w.replace(/^(.{3,}?)(ing|ers?|ed|s)$/, "$1"));
  if (!stems.length) return [text];
  return text.split(new RegExp(`(\\b(?:${stems.map((s) => (s.length > 4 ? `${s}[a-z]*` : `${s}s?`)).join("|")})\\b)`, "i")).map((part, i) => (i % 2 ? el("mark", { textContent: part }) : part));
}

// The first line of commentary is a heading that other passages share.
const body = (hit) => (hit.kind === "commentary" ? hit.text.replace(/^.*\n/, "") : hit.text);

function result(hit, words) {
  const [begin, end] = hit.in_force.find(([a, b]) => a <= day && (!b || day < b)) || hit.in_force[0];
  const age = end ? `Replaced on ${nice(end)}` : begin === FIRST ? "Same since 2017 or earlier" : `This text since ${nice(begin)}`;
  const card = button("", () => {
    for (const b of $("results").querySelectorAll("button")) b.setAttribute("aria-pressed", String(b === card));
    read(hit.section_id, { highlight: body(hit) });
  }, "card");
  card.setAttribute("aria-pressed", "false");
  card.append(from(hit.area, hit.regulation_name || "Your policy"),
    el("strong", { textContent: hit.heading }),
    el("span", { className: "excerpt" }, ...highlight(body(hit), words)),
    el("span", { className: "tags" }, el("span", { textContent: KINDS[hit.kind] }), el("span", { textContent: age, className: end ? "ended" : "" })));
  return el("li", {}, card);
}

/* ---- suggestions while typing ---- */
let timer, choice = -1;
function hideSuggestions() {
  clearTimeout(timer);
  $("suggestions").hidden = true;
  $("question").setAttribute("aria-expanded", "false");
  $("question").removeAttribute("aria-activedescendant");
  choice = -1;
}
$("question").oninput = () => {
  clearTimeout(timer);
  const typed = $("question").value.trim();
  if (typed.length < 3 || typed.length > 60) return hideSuggestions();
  timer = setTimeout(async () => {
    const found = await api(`/api/suggest?q=${encodeURIComponent(typed)}`, auth()).catch(() => []);
    if ($("question").value.trim() !== typed || document.activeElement !== $("question")) return;
    choice = -1;
    $("suggestions").replaceChildren(...found.map((s, i) => {
      const item = el("li", { id: `s${i}`, role: "option", "aria-selected": "false" },
        el("strong", { textContent: s.name }), el("span", { textContent: s.type === "regulation" ? `Regulation, ${s.detail}` : s.detail }));
      item.onpointerdown = (event) => event.preventDefault(); // keep the cursor in the box
      item.onclick = () => {
        $("question").value = s.name;
        if (s.type === "regulation") return runSearch({ exact: true });
        clearSearch(); hideSuggestions(); remember(); read(+s.id);
      };
      return item;
    }));
    $("suggestions").hidden = !found.length;
    $("question").setAttribute("aria-expanded", String(found.length > 0));
  }, 160);
};
$("question").onkeydown = (event) => {
  const items = [...$("suggestions").children];
  if (event.key === "Escape" && !$("suggestions").hidden) { event.preventDefault(); return hideSuggestions(); }
  if ($("suggestions").hidden || !items.length) return;
  if (event.key === "Enter" && choice >= 0) { event.preventDefault(); return items[choice].click(); }
  const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
  if (!step) return;
  event.preventDefault();
  choice = (choice + step + items.length + (choice < 0 && step < 0 ? 1 : 0)) % items.length;
  items.forEach((item, i) => item.setAttribute("aria-selected", String(i === choice)));
  $("question").setAttribute("aria-activedescendant", `s${choice}`);
};
$("question").onblur = hideSuggestions;
$("search-form").onsubmit = (event) => { event.preventDefault(); runSearch(); };

/* ---- reading and comparing ---- */
let reading = null;
async function read(id, { highlight = "", before = "", on = day } = {}) {
  try {
    const section = await api(`/api/sections/${id}?on=${on}`, auth());
    const { versions } = section, last = versions[versions.length - 1];
    const at = (d) => versions.find((v) => v.start <= d && (!v.end || d < v.end));
    reading = { id, highlight, versions, shown: (at(on) || last).start };
    document.body.classList.add("searching");
    $("reader-area").replaceChildren(from(section.area, section.regulation || "Your policy"));
    $("reader-title").textContent = section.heading;
    $("reader-meta").textContent = `${KINDS[section.kind]}. ${plural(versions.length, "version")} since 2017.`
      + (last.end ? ` It ended on ${nice(dayBefore(last.end))}.` : "");
    const old = before && at(before);
    $("before").replaceChildren(el("option", { value: "", textContent: "(do not compare)" }), ...versions.map((v) =>
      el("option", { value: v.start, textContent: v.start === FIRST ? "2017 text" : nice(v.start) })));
    $("before").value = old && old.start !== reading.shown ? old.start : "";
    $("before").parentElement.hidden = versions.length < 2;
    $("reader").hidden = false;
    await showText();
    if (matchMedia("(max-width: 900px)").matches) $("reader").scrollIntoView({ block: "start" });
    $("reader").focus({ preventScroll: true });
  } catch (error) { $("message").replaceChildren(note("That rule could not be opened", error.message)); }
}

function drawVersions() {
  const { versions, shown } = reading;
  $("versions").hidden = versions.length < 2;
  $("versions").replaceChildren(...versions.map((v, i) => {
    const b = button(v.start === FIRST ? "2017" : nice(v.start), () => {
      reading.shown = v.start; reading.highlight = "";
      $("before").value = i ? versions[i - 1].start : "";
      showText();
    });
    b.setAttribute("aria-pressed", String(v.start === shown));
    return b;
  }));
  const chosen = $("versions").querySelector("[aria-pressed=true]");
  $("versions").scrollLeft = chosen.offsetLeft - $("versions").clientWidth / 2;
  const { notices, start } = versions.find((v) => v.start === shown);
  $("why").replaceChildren(...(notices.length ? [el("details", { open: notices.length === 1 },
    el("summary", { textContent: `Why it changed: ${plural(notices.length, "official notice")} from ${nice(start)}` }),
    ...notices.map((n) => el("div", {},
      /^https:\/\/www\.federalregister\.gov\//.test(n.url) ? el("a", { href: n.url, target: "_blank", rel: "noopener", textContent: n.name }) : n.name,
      el("p", { textContent: n.summary || "" }))),
    notices.length > 1 ? el("p", { className: "soft", textContent: "These cover the whole regulation, so some may be about other rules in it." }) : "")] : []));
}

async function showText() {
  const { id, highlight, shown } = reading, before = $("before").value;
  drawVersions();
  try {
    if (!before || before === shown) {
      const { text } = await api(`/api/sections/${id}?on=${shown}`, auth());
      const wanted = new Set(highlight.split("\n"));
      $("reader-text").replaceChildren(...text.split(/\n+/).map((line) =>
        el("p", { textContent: line, className: highlight && wanted.has(line) ? "hit" : "" })));
      const hit = $("reader-text").querySelector(".hit");
      $("reader").scrollTop = hit ? hit.offsetTop - 140 : 0;
      return;
    }
    const [a, b] = [before, shown].sort();
    const { paragraphs } = await api(`/api/sections/${id}/compare?before=${a}&after=${b}`, auth());
    const nodes = [];
    let skipped = 0;
    const flush = () => {
      if (skipped) nodes.push(el("p", { className: "gap", textContent: `${plural(skipped, "paragraph")} unchanged` }));
      skipped = 0;
    };
    for (const parts of paragraphs) {
      if (parts.every(([op]) => op === "same")) { skipped++; continue; }
      flush();
      nodes.push(el("p", {}, ...parts.map(([op, text]) =>
        op === "same" ? text : el(op === "added" ? "ins" : "del", { textContent: text }))));
    }
    flush();
    $("reader-text").replaceChildren(...nodes);
    $("reader").scrollTop = 0;
  } catch (error) { $("reader-text").textContent = error.message; }
}
$("before").onchange = showText;
$("close").onclick = () => {
  $("reader").hidden = true;
  const chosen = $("results").querySelector("[aria-pressed=true]");
  chosen?.setAttribute("aria-pressed", "false");
  (chosen || $("question")).focus();
};

/* ---- first screen ---- */
const EXAMPLES = [
  ["When can a debt collector call me?", today, "Lending and credit"],
  ["What is the debt-to-income limit for a qualified mortgage?", "2019-06-01", "Lending and credit"],
  ["Patient access to medical records", today, "Privacy and security"],
  ["When must a bank report suspicious activity?", today, "Money laundering"],
];
$("examples").replaceChildren(...EXAMPLES.map(([question, on, area]) => {
  const card = button("", () => { $("question").value = question; setDay(on); runSearch(); }, "card");
  card.append(from(area, area), el("strong", { textContent: question }), el("span", { className: "soft", textContent: on === today ? "Today" : `As of ${nice(on)}` }));
  return card;
}));

/* ---- tabs and theme ---- */
function show(name) {
  for (const view of ["search", "policies"]) {
    $(`view-${view}`).hidden = view !== name;
    $(`tab-${view}`).setAttribute("aria-selected", String(view === name));
    $(`tab-${view}`).tabIndex = view === name ? 0 : -1;
  }
}
for (const view of ["search", "policies"]) {
  $(`tab-${view}`).onclick = () => show(view);
  $(`tab-${view}`).onkeydown = (event) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    const other = view === "search" ? "policies" : "search";
    show(other); $(`tab-${other}`).focus();
  };
}
const dark = () => (document.documentElement.dataset.theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")) === "dark";
const nameTheme = () => { $("theme").textContent = dark() ? "Light" : "Dark"; $("theme").setAttribute("aria-label", `Use ${dark() ? "light" : "dark"} colours`); };
$("theme").onclick = () => {
  const next = dark() ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  localStorage.setItem("theme", next);
  nameTheme();
};
nameTheme();

/* ---- policies ---- */
const LABELS = {
  current: "Up to date", changed: "Rule changed", commentary_changed: "Official commentary changed",
  removed: "Rule removed", new: "Not yet in force when reviewed", not_found: "No such rule",
  unclear: "Two rules have this number. Add “12 CFR” or “31 CFR”",
};
const reviewed = datePicker($("reviewed"), { value: null, min: FIRST, marks: () => changes });
let file = null;
function choose(next) {
  if (!next) return;
  file = next;
  $("file-name").textContent = file.name;
  $("drop").classList.add("chosen");
  $("title").value = file.name.replace(/\.[^.]+$/, "").replace(/[-_]+/g, " ");
}
$("file").onchange = () => choose($("file").files[0]);
$("drop").ondragover = (event) => { event.preventDefault(); $("drop").classList.add("over"); };
$("drop").ondragleave = () => $("drop").classList.remove("over");
$("drop").ondrop = (event) => { event.preventDefault(); $("drop").classList.remove("over"); choose(event.dataTransfer.files[0]); };

function policy(report, saved = false) {
  const items = report.findings.map((f) => {
    const item = el("li", { className: f.status },
      el("div", { className: "finding" }, el("strong", { textContent: f.citation }), el("span", { className: "badge", textContent: LABELS[f.status] })),
      f.heading ? el("p", { className: "soft", textContent: f.regulation }) : "",
      el("blockquote", { textContent: f.policy_text.length > 400 ? f.policy_text.slice(0, 400) + "…" : f.policy_text }));
    if (f.section_id && f.status !== "current") {
      const gone = f.status === "removed";
      item.append(button(gone ? "Read the old rule" : "See what changed", () => {
        show("search");
        $("question").value = "";
        clearSearch();
        setDay(gone ? report.reviewed : report.checked);
        remember();
        read(f.section_id, { before: gone ? "" : report.reviewed });
        scrollTo(0, 0);
      }));
    }
    return item;
  });
  const total = items.length, bad = report.findings.filter((f) => f.status !== "current").length;
  const headline = !total ? "No rules quoted, so nothing to check" : bad ? `${bad} of ${total} quoted rules need a look` : `All ${total} quoted rules are up to date`;
  const card = el("section", { className: "policy" },
    el("h2", { textContent: headline }),
    el("p", { className: "soft", textContent: `${report.title}, last reviewed ${nice(report.reviewed)}` }),
    total ? el("div", { className: "meter", "aria-hidden": "true" }, ...report.findings.map((f) => el("i", { className: f.status }))) : "",
    el("ul", {}, ...items));
  if (saved) card.append(button("Delete policy", async () => {
    if (!confirm(`Delete “${report.title}” and all its versions?`)) return;
    try { await api(`/api/policies/${report.id}`, { method: "DELETE", ...auth() }); await loadPolicies(); }
    catch (error) { $("save-status").textContent = error.message; }
  }));
  return card;
}

const form = (extra = {}) => {
  const data = new FormData();
  for (const [k, v] of Object.entries({ file, reviewed: reviewed.value, ...extra })) data.append(k, v);
  return data;
};
function missing() {
  return !file ? "Choose a policy file first." : !reviewed.value ? "Choose the day the policy was last reviewed." : "";
}
async function working(control, status, text, job) {
  control.disabled = true;
  $(status).textContent = text;
  try { await job(); $(status).textContent = ""; }
  catch (error) { $(status).textContent = error.message; }
  finally { control.disabled = false; }
}
const checkFile = (control) => working(control, "policy-status", "Reading the policy and checking each rule…", async () => {
  $("report").replaceChildren();
  $("report").replaceChildren(policy(await api("/api/check", { method: "POST", body: form() })));
  $("report").scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
});
$("policy-form").onsubmit = (event) => {
  event.preventDefault();
  if (missing()) $("policy-status").textContent = missing(); else checkFile(event.submitter);
};
$("sample").onclick = async () => {
  const reply = await fetch("/api/sample");
  choose(new File([await reply.blob()], "Sample mortgage policy.md"));
  reviewed.set("2018-01-15");
  checkFile($("sample"));
};

$("key").value = sessionStorage.getItem("key") || "";
$("key").onchange = () => sessionStorage.setItem("key", key());
async function loadPolicies() {
  const all = await api("/api/policies", auth());
  $("policies").replaceChildren(...all.map((p) => policy(p, true)));
  return all.length;
}
$("load").onclick = () => working($("load"), "save-status", "Loading…", async () => {
  if (!await loadPolicies()) throw new Error("No policies saved yet.");
});
$("save-form").onsubmit = (event) => {
  event.preventDefault();
  const problem = missing() || (!key() && "Enter your access key.") || (!$("title").value.trim() && "Give the policy a name.");
  if (problem) { $("save-status").textContent = problem; return; }
  working($("save"), "save-status", "Saving…", async () => {
    await api("/api/policies", { method: "POST", body: form({ title: $("title").value }), ...auth() });
    await loadPolicies();
  });
};

/* ---- start ---- */
const place = new URLSearchParams(location.search);
const wanted = place.get("on") || "";
setDay(/^\d{4}-\d\d-\d\d$/.test(wanted) && wanted >= FIRST && wanted <= today ? wanted : today);
drawTopics();
Promise.all([api("/api/about"), api("/api/regulations")]).then(([about, all]) => {
  about.change_dates.forEach((d, i) => changes.set(d, about.changes_per_date[i]));
  changes.delete(FIRST);
  regulations = all;
  $("scope").textContent = `${all.length} US regulations on lending, payments, privacy and money laundering, with every change since 2017.`;
  drawBars();
  drawTopics();
  if (place.get("q")) { $("question").value = place.get("q"); runSearch(); }
}).catch((error) => $("message").replaceChildren(note("StrataSearch is not ready", error.message)));
