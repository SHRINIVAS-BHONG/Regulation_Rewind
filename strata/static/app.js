import { datePicker, el, iso, ms, nice, today, MONTHS } from "/static/datepicker.js";
import { start as startEffects } from "/static/effects.js";
import { calm, confetti, countUp, lens, spreadFrom, toast, wait } from "/static/motion.js";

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
let day = today, rule = ""; // the open rule, as "12-1026/rule/1026.43"
const dayPicker = datePicker($("day"), { value: today, min: FIRST, marks: () => changes, onpick: (d) => { stop(); setDay(d); again(); } });
const slider = $("slider");
slider.max = WHOLE / DAY;

function setDay(value) {
  day = value;
  dayPicker.set(day);
  slider.value = (ms(day) - START) / DAY;
  const share = (ms(day) - START) / WHOLE;
  slider.setAttribute("aria-valuetext", nice(day, "long"));
  $("bubble").textContent = day === today ? "Today" : nice(day);
  document.documentElement.style.setProperty("--at", share);
  document.documentElement.style.setProperty("--arc", Math.sin(Math.PI * share).toFixed(3)); // height of the sun
  for (const bar of $("bars").children) bar.classList.toggle("past", +bar.dataset.at <= share);
}
slider.oninput = () => { stop(); setDay(iso(START + slider.value * DAY)); };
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
    bar.style.animationDelay = `${at * 700}ms`;
    svg.append(bar);
  }
  lens(slider, svg);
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

/* ---- moving through time ---- */
const changeDays = () => [FIRST, ...changes.keys(), today].filter((d, i, all) => all.indexOf(d) === i);
function hop(step) {
  stop();
  const days = changeDays();
  const next = step > 0 ? days.find((d) => d > day) : days.findLast((d) => d < day);
  if (!next) return toast(step > 0 ? "That is the latest day." : "The records begin here.");
  setDay(next); again();
}
$("earlier").onclick = () => hop(-1);
$("later").onclick = () => hop(1);

let playing = 0; // changes when playing stops, which ends the loop below
function stop() {
  playing++;
  $("play").textContent = "Play the years";
  document.body.classList.remove("playing");
}
async function play() {
  if (document.body.classList.contains("playing")) return stop();
  const run = ++playing, asked = $("question").value.trim().length > 1;
  $("play").textContent = "Pause";
  document.body.classList.add("playing");
  if (day === today) setDay(FIRST);
  for (const next of changeDays().filter((d) => d >= day)) {
    const pause = wait(asked ? 420 : 110); // slower when there are results to read
    setDay(next);
    if (asked) await runSearch();
    await pause;
    if (run !== playing) return;
  }
  stop();
}
$("play").onclick = play;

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
  if (rule) place.set("rule", rule);
  if ($("question").value.trim()) place.set("q", $("question").value.trim());
  if (day !== today) place.set("on", day);
  history.replaceState(null, "", place.size ? `?${place}` : "/");
}

let shownBefore = new Map(); // section -> its text in the last results
function clearSearch() {
  rule = "";
  latest++;
  $("results").replaceChildren();
  $("message").replaceChildren();
  $("reader").hidden = true;
}

async function runSearch({ exact = false, everywhere = false } = {}) {
  const question = $("question").value.trim();
  hideSuggestions();
  rule = "";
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
    if (found.match === "good" && !document.body.classList.contains("playing")) keepRecent(question);
  } catch (error) {
    if (mine === latest) { $("results").replaceChildren(); $("message").replaceChildren(note("That search did not work", error.message)); }
  } finally { if (mine === latest) document.body.classList.remove("busy"); }
}

function note(title, text, ...more) {
  return el("div", { className: "note" }, el("h2", { textContent: title }), el("p", { textContent: text }), ...more);
}

function showAnswer(found, question) {
  const parts = [], words = found.searched_for.toLowerCase().match(/[a-z]{4,}/g) || [];
  const list = (hits) => {
    const same = $("results").dataset.for === found.searched_for;
    $("results").replaceChildren(...hits.map((hit, i) => {
      const item = result(hit, words), old = shownBefore.get(hit.section_id);
      // The same question on another day: point out what is different instead of fading all in.
      if (!same) item.style.animationDelay = `${i * 45}ms`;
      else item.className = old === hit.text ? "still" : "fresh";
      return item;
    }));
    $("results").dataset.for = found.searched_for;
    shownBefore = new Map(hits.map((hit) => [hit.section_id, hit.text]));
  };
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
const link = (s) => `${s.key}/${s.kind}/${s.number}`;
const findRule = (name) => {
  const [regulation, kind, ...number] = name.split("/");
  return api(`/api/find?${new URLSearchParams({ regulation, kind, number: number.join("/") })}`);
};
async function openRule(name, options) {
  try { await read((await findRule(name)).id, options); }
  catch { toast("That rule could not be found."); }
}
async function read(id, { highlight = "", before = "", on = day } = {}) {
  try {
    const section = await api(`/api/sections/${id}?on=${on}`, auth());
    const { versions } = section, last = versions[versions.length - 1];
    const at = (d) => versions.find((v) => v.start <= d && (!v.end || d < v.end));
    reading = { id, highlight, versions, shown: (at(on) || last).start, section };
    const open = section.kind !== "policy"; // a private policy has no public link
    rule = open ? link(section) : "";
    remember();
    $("reader").querySelector(".actions").hidden = !open;
    nameFollow();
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
    if ($("reader").hidden) $("reader").hidden = false;
    else if (!calm()) $("reader").animate({ opacity: [0.3, 1] }, 220);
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
  quiet();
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
  quiet();
  $("reader").hidden = true;
  rule = "";
  remember();
  if (!$("question").value.trim() && !$("message").childElementCount) document.body.classList.remove("searching");
  const chosen = $("results").querySelector("[aria-pressed=true]");
  chosen?.setAttribute("aria-pressed", "false");
  (chosen || $("question")).focus();
};

const copy = async (text, done) => {
  try { await navigator.clipboard.writeText(text); toast(done); }
  catch { toast("Your browser did not allow copying."); }
};
$("copy-link").onclick = () => {
  const address = new URL(location.href);
  address.searchParams.set("on", day); // even for today, or tomorrow it would mean another day
  copy(address.href, "Link copied. It opens this rule on this day.");
};
$("copy-citation").onclick = () => {
  const { key: regulation, number, kind } = reading.section, title = regulation.split("-")[0];
  const name = kind === "appendix" ? `${title} CFR, ${number}` : `${title} CFR ${number}${kind === "commentary" ? " (official commentary)" : ""}`;
  copy(`${name}, as in force on ${nice(day, "long")}`, "Citation copied.");
};

/* ---- kept in this browser only: followed rules and recent questions ---- */
const stored = (name) => { try { return JSON.parse(localStorage.getItem(name)) || []; } catch { return []; } };
const store = (name, value) => localStorage.setItem(name, JSON.stringify(value));
const following = () => stored("following").find((f) => f.rule === rule);
function nameFollow() {
  $("follow").setAttribute("aria-pressed", String(Boolean(following())));
  $("follow").textContent = following() ? "Following" : "Follow this rule";
}
$("follow").onclick = () => {
  const { section, versions } = reading, was = following();
  const rest = stored("following").filter((f) => f.rule !== rule);
  store("following", was ? rest : [{ rule, heading: section.heading, seen: versions[versions.length - 1].start }, ...rest].slice(0, 20));
  nameFollow(); drawFollowed();
  toast(was ? "No longer following this rule." : "Following. The first page will tell you if it changes.");
};
const row = (heading, detail, onclick, badge = "") => {
  const open = button("", onclick, "row-link");
  open.append(el("strong", { textContent: heading }), el("span", { className: "soft", textContent: detail }));
  if (badge) open.append(el("span", { className: "badge", textContent: badge }));
  return el("li", {}, open);
};
async function drawFollowed() {
  const all = stored("following");
  const rows = await Promise.all(all.map(async (f) => {
    const now = await findRule(f.rule).catch(() => null);
    const changed = now && now.changed > f.seen;
    return row(f.heading, now ? `Last changed ${now.changed === FIRST ? "in 2017 or earlier" : nice(now.changed)}` : "Not found any more", () => {
      setDay(today);
      if (changed) store("following", stored("following").map((x) => (x.rule === f.rule ? { ...x, seen: now.changed } : x)));
      openRule(f.rule, { before: changed ? f.seen : "" }).then(drawFollowed);
    }, changed ? "Changed since you last looked" : "");
  }));
  $("watching").hidden = !rows.length;
  $("watching").querySelector("ul").replaceChildren(...rows);
}
function keepRecent(question) {
  store("recent", [question, ...stored("recent").filter((q) => q.toLowerCase() !== question.toLowerCase())].slice(0, 6));
  drawRecent();
}
function drawRecent() {
  const all = stored("recent");
  $("recent").hidden = !all.length;
  $("recent").replaceChildren(el("span", { className: "soft", textContent: "Your recent questions" }),
    ...all.map((q) => button(q, () => { $("question").value = q; runSearch(); }, "chip")),
    button("Clear", () => { store("recent", []); drawRecent(); }, "link"));
}
async function drawLately() {
  const seen = await api(`/api/changes?after=${iso(ms(today) - 365 * DAY)}`);
  const rules = seen.filter((c) => c.kind !== "appendix").slice(0, 5);
  const words = { added: "New rule", removed: "Removed", changed: "Changed" };
  $("lately").hidden = !rules.length;
  $("lately").querySelector("ul").replaceChildren(...rules.map((c) => row(c.heading, `${words[c.what]} ${nice(c.last_change)}${c.kind === "commentary" ? ", official commentary" : ""}`, () => {
    const gone = c.what === "removed", before = dayBefore(c.last_change);
    setDay(gone ? before : today);
    read(c.section_id, { before: c.what === "changed" ? before : "" });
  })));
}

/* ---- listening, text size and progress ---- */
let speech = 0;
function quiet() {
  speech++;
  window.speechSynthesis?.cancel();
  $("listen").textContent = "Listen";
  $("reader-text").querySelector(".spoken")?.classList.remove("spoken");
}
$("listen").onclick = () => {
  if ($("listen").textContent === "Stop") return quiet();
  // Only voices on this device: others send the text to a company's servers.
  const voice = window.speechSynthesis?.getVoices().find((v) => v.localService && v.lang.startsWith("en"));
  if (!voice) return toast("No English voice is installed on this device.");
  quiet();
  const run = speech, lines = [...$("reader-text").children];
  const from = Math.max(0, lines.findIndex((p) => p.classList.contains("hit")));
  $("listen").textContent = "Stop";
  const say = (i) => {
    if (run !== speech) return;
    lines[i - 1]?.classList.remove("spoken");
    if (i >= lines.length) return quiet();
    lines[i].classList.add("spoken");
    lines[i].scrollIntoView({ block: "center", behavior: calm() ? "auto" : "smooth" });
    const words = Object.assign(new SpeechSynthesisUtterance(lines[i].textContent), { voice, lang: voice.lang });
    words.onend = () => say(i + 1);
    words.onerror = () => { if (run === speech) quiet(); };
    speechSynthesis.speak(words);
  };
  say(from);
};
window.speechSynthesis?.getVoices(); // browsers load the list on first use
addEventListener("pagehide", quiet);

function resize(step) {
  const size = Math.min(1.5, Math.max(0.85, (+localStorage.getItem("size") || 1) + step));
  localStorage.setItem("size", size.toFixed(2));
  document.documentElement.style.setProperty("--size", size.toFixed(2));
}
$("smaller").onclick = () => resize(-0.1);
$("larger").onclick = () => resize(0.1);
resize(0);
$("reader").onscroll = () => {
  const long = $("reader").scrollHeight - $("reader").clientHeight;
  $("progress").style.scale = `${long > 0 ? $("reader").scrollTop / long : 0} 1`;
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

// A rule that has changed at least once, shown with its latest change.
async function surprise() {
  $("surprise").disabled = true;
  try {
    for (let tries = 0; tries < 12; tries++) {
      const { key: chosen } = regulations[Math.floor(Math.random() * regulations.length)];
      const { rules } = await api(`/api/regulations/${chosen}`);
      const { id } = rules[Math.floor(Math.random() * rules.length)];
      const { versions } = await api(`/api/sections/${id}`);
      if (versions.length < 2 && tries < 11) continue;
      show("search"); stop(); clearSearch(); $("question").value = ""; setDay(today);
      await read(id, { before: versions.at(-2)?.start || "" });
      return;
    }
  } catch (error) { toast(error.message); }
  finally { $("surprise").disabled = false; }
}
$("surprise").onclick = surprise;

// The empty box suggests a different question every few seconds.
let hint = 0;
setInterval(() => {
  if (calm() || document.hidden || document.activeElement === $("question") || $("question").value) return;
  $("question").classList.add("swap");
  setTimeout(() => {
    $("question").placeholder = EXAMPLES[++hint % EXAMPLES.length][0];
    $("question").classList.remove("swap");
  }, 250);
}, 4500);

/* ---- tabs and theme ---- */
function show(name) {
  for (const view of ["search", "policies"]) {
    $(`view-${view}`).hidden = view !== name;
    $(`tab-${view}`).setAttribute("aria-selected", String(view === name));
    $(`tab-${view}`).tabIndex = view === name ? 0 : -1;
  }
  if (name !== "search") { quiet(); stop(); }
  slidePill();
}
function slidePill() {
  const tab = document.querySelector("nav [aria-selected=true]"), nav = tab.parentElement;
  nav.style.setProperty("--x", `${tab.offsetLeft}px`);
  nav.style.setProperty("--w", `${tab.offsetWidth}px`);
}
addEventListener("resize", slidePill);
document.fonts.ready.then(slidePill);
for (const view of ["search", "policies"]) {
  $(`tab-${view}`).onclick = () => show(view);
  $(`tab-${view}`).onkeydown = (event) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    const other = view === "search" ? "policies" : "search";
    show(other); $(`tab-${other}`).focus();
  };
}
const dark = () => (document.documentElement.dataset.theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")) === "dark";
const nameTheme = () => { document.documentElement.classList.toggle("night", dark()); $("theme").setAttribute("aria-label", `Use ${dark() ? "light" : "dark"} colours`); };
$("theme").onclick = () => spreadFrom($("theme"), () => {
  const next = dark() ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  localStorage.setItem("theme", next);
  nameTheme();
});
nameTheme();

/* ---- keyboard ---- */
$("help").onclick = () => $("shortcuts").showModal();
$("effects").checked = !document.documentElement.classList.contains("calm");
$("effects").onchange = () => {
  document.documentElement.classList.toggle("calm", !$("effects").checked);
  localStorage.setItem("effects", $("effects").checked ? "on" : "off");
};
$("shortcuts").onclick = (event) => { if (event.target === $("shortcuts")) $("shortcuts").close(); };
const KEYS = {
  "/": () => { show("search"); $("question").focus(); $("question").select(); },
  "[": () => hop(-1), "]": () => hop(1), p: play, s: surprise, t: () => $("theme").click(), "?": () => $("help").click(),
};
document.addEventListener("keydown", (event) => {
  if (event.ctrlKey || event.metaKey || event.altKey || $("shortcuts").open) return;
  if (event.target.matches("input:not([type=range]), select, textarea")) return;
  if (event.key === "Escape") {
    if (document.querySelector(":popover-open")) return;
    if (document.body.classList.contains("playing")) return stop();
    if (!$("reader").hidden && !$("view-search").hidden) return $("close").click();
  }
  const action = KEYS[event.key.toLowerCase()];
  if (!action || ($("view-search").hidden && "[]p".includes(event.key.toLowerCase()))) return;
  event.preventDefault();
  action();
});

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
  $("drop").classList.remove("chosen");
  void $("drop").offsetWidth; // lets the small bounce play again for a second file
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
  const headline = !total ? "No rules quoted, so nothing to check" : bad ? `${bad} of ${total} quoted rules need a look` : total === 1 ? "The quoted rule is up to date" : `All ${total} quoted rules are up to date`;
  const title = el("h2", { textContent: headline });
  if (!saved && bad) countUp(title, bad, (n) => headline.replace(/^\d+/, n));
  const card = el("section", { className: "policy" },
    title,
    el("p", { className: "soft", textContent: `${report.title}, last reviewed ${nice(report.reviewed)}` }),
    total ? el("div", { className: "meter", "aria-hidden": "true" }, ...report.findings.map((f, i) => {
      const part = el("i", { className: f.status });
      part.style.animationDelay = `${i * 70}ms`;
      return part;
    })) : "",
    el("ul", {}, ...items));
  if (!saved && total) card.append(button("Print or save as PDF", () => print()));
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
  const report = await api("/api/check", { method: "POST", body: form() });
  $("report").replaceChildren(policy(report));
  if (report.findings.length && !report.needs_review) confetti($("report"));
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
// A fresh page also clears any policy text still on this one.
$("forget").onclick = () => {
  sessionStorage.removeItem("key");
  localStorage.removeItem("recent"); // questions can say a lot about a company
  $("key").value = "";
  location.replace("/"); // the address can hold the last question
};
// Left alone for 15 minutes, for example on a shared computer, the page locks itself.
let idle;
const active = () => { clearTimeout(idle); idle = setTimeout(() => { if (key()) $("forget").click(); }, 15 * 60000); };
for (const kind of ["pointerdown", "keydown"]) addEventListener(kind, active);
active();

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
startEffects();
const place = new URLSearchParams(location.search);
const wanted = place.get("on") || "";
setDay(/^\d{4}-\d\d-\d\d$/.test(wanted) && wanted >= FIRST && wanted <= today ? wanted : today);
drawTopics();
drawRecent();
Promise.all([api("/api/about"), api("/api/regulations")]).then(([about, all]) => {
  about.change_dates.forEach((d, i) => changes.set(d, about.changes_per_date[i]));
  changes.delete(FIRST);
  regulations = all;
  $("scope").textContent = `${all.length} US regulations on lending, payments, privacy and money laundering, with every change since 2017.`;
  drawBars();
  drawTopics();
  drawFollowed();
  drawLately().catch(() => {}); // an extra; the page works without it
  const wantedRule = place.get("rule");
  $("question").value = place.get("q") || "";
  if (place.get("q")) return runSearch().then(() => wantedRule && openRule(wantedRule));
  if (wantedRule) return openRule(wantedRule);
}).catch((error) => $("message").replaceChildren(note("StrataSearch is not ready", error.message)));
