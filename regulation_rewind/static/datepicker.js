// A calendar that opens under a button. Days on which rules changed have a dot.
const DAY = 86400000;
export const iso = (ms) => new Date(ms).toISOString().slice(0, 10);
export const ms = (day) => Date.parse(day + "T00:00Z");
export const today = (() => {
  const d = new Date();
  return iso(Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()));
})();
export const nice = (day, month = "short") => new Date(ms(day)).toLocaleDateString("en-GB",
  { day: "numeric", month, year: "numeric", timeZone: "UTC" });
export const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
  "September", "October", "November", "December"];
const two = (n) => String(n).padStart(2, "0");

// Text always goes in as text, never as HTML, because policies are uploaded files.
export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name in node) node[name] = value; else node.setAttribute(name, value);
  }
  node.append(...children);
  return node;
}

export function yearsAgo(n) {
  const [y, m, d] = today.split("-").map(Number);
  return iso(Date.UTC(y - n, m - 1, m === 2 && d === 29 ? 28 : d));
}

// "9/7/2021", "9 Jul 2021", "july 9 2021", "2021-07-09" and "2021". Day first, as shown.
export function parse(text) {
  const words = text.trim().toLowerCase().split(/[\s,./-]+/).filter(Boolean);
  const name = words.findIndex((w) => /^[a-z]{3,}$/.test(w));
  let y, m, d;
  if (words.length === 1 && /^\d{4}$/.test(words[0])) [y, m, d] = [+words[0], 1, 1];
  else if (name >= 0) {
    m = MONTHS.findIndex((x) => x.toLowerCase().startsWith(words[name])) + 1;
    const rest = words.filter((_, i) => i !== name).map((w) => parseInt(w, 10));
    y = rest.find((n) => n > 31); d = rest.find((n) => n <= 31) ?? 1;
  } else if (words.length === 3) [d, m, y] = (words[0].length === 4 ? [...words].reverse() : words).map(Number);
  if (!y || !m || !d) return null;
  const day = `${y}-${two(m)}-${two(d)}`;
  return Number.isFinite(ms(day)) && iso(ms(day)) === day ? day : null;
}

export function datePicker(button, { value, min, max = today, marks = () => new Map(), onpick }) {
  let shown; // the first day of the month on screen
  const panel = el("div", { className: "calendar", role: "dialog", "aria-label": "Choose a date" });
  panel.popover = "auto";
  button.after(panel);
  button.setAttribute("aria-haspopup", "dialog");

  const clamp = (day) => (day < min ? min : day > max ? max : day);
  const label = () => { button.textContent = !value ? "Choose a date" : value === today ? "Today" : nice(value); };
  const set = (day) => { value = day; label(); };
  const pick = (day) => { set(clamp(day)); panel.hidePopover(); button.focus(); onpick?.(value); };

  function draw(focus) {
    const [y, m] = shown.split("-").map(Number);
    const first = Date.UTC(y, m - 1, 1), length = new Date(Date.UTC(y, m, 0)).getUTCDate();
    const changed = marks();
    const move = (months) => {
      const next = iso(Date.UTC(y, m - 1 + months, 1));
      shown = next < min ? min.slice(0, 8) + "01" : next > max ? max.slice(0, 8) + "01" : next;
      draw();
    };
    const typed = el("input", { type: "text", placeholder: "Type a date, like 9 Jul 2021", "aria-label": "Type a date" });
    const problem = el("p", { className: "problem", role: "status" });
    typed.onkeydown = (event) => {
      if (event.key !== "Enter") return;
      event.preventDefault();
      const day = parse(typed.value);
      if (day && day >= min && day <= max) pick(day);
      else problem.textContent = day ? `Choose a day from ${nice(min)} to ${nice(max)}.` : "Try a date like 9 Jul 2021.";
    };
    const shortcuts = [["Today", max], ["1 year ago", yearsAgo(1)], ["3 years ago", yearsAgo(3)], ["5 years ago", yearsAgo(5)]];
    const months = el("select", { "aria-label": "Month" }, ...MONTHS.map((name, i) => el("option", { value: i, textContent: name })));
    months.value = m - 1;
    months.onchange = () => { shown = iso(Date.UTC(y, +months.value, 1)); move0(".months"); };
    const years = el("select", { "aria-label": "Year" });
    for (let year = +max.slice(0, 4); year >= +min.slice(0, 4); year--) years.append(el("option", { value: year, textContent: year }));
    years.value = y;
    years.onchange = () => { shown = iso(Date.UTC(+years.value, m - 1, 1)); move0(".years"); };
    months.className = "months"; years.className = "years";
    const move0 = (again) => { draw(); panel.querySelector(again).focus(); };
    const arrow = (text, name, months, off) => {
      const b = el("button", { type: "button", className: "arrow", textContent: text, "aria-label": name, disabled: off });
      b.onclick = () => move(months);
      return b;
    };
    const cells = [..."MTWTFSS"].map((d) => el("span", { textContent: d, "aria-hidden": "true" }));
    const active = focus || (value?.startsWith(shown.slice(0, 7)) ? value : clamp(shown));
    for (let i = 0; i < length; i++) {
      const day = iso(first + i * DAY), n = changed.get(day);
      const cell = el("button", {
        type: "button", textContent: i + 1, disabled: day < min || day > max, tabIndex: day === active ? 0 : -1,
        "aria-label": nice(day, "long") + (n ? `, ${n} rule texts changed` : ""),
        "aria-pressed": String(day === value),
      });
      cell.dataset.day = day;
      if (n) { cell.classList.add("changed"); cell.title = `${n} rule text${n > 1 ? "s" : ""} changed`; }
      if (!i) cell.style.gridColumnStart = ((new Date(first).getUTCDay() + 6) % 7) + 1;
      cell.onclick = () => pick(day);
      cells.push(cell);
    }
    const grid = el("div", { className: "days" }, ...cells);
    grid.onkeydown = (event) => {
      const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7, PageUp: -30, PageDown: 30 }[event.key];
      if (!step || !event.target.dataset.day) return;
      event.preventDefault();
      const next = clamp(iso(ms(event.target.dataset.day) + step * DAY));
      shown = next.slice(0, 8) + "01";
      draw(next);
    };
    panel.replaceChildren(
      el("div", { className: "shortcuts" }, ...shortcuts.map(([text, day]) => {
        const b = el("button", { type: "button", textContent: text });
        b.onclick = () => pick(day);
        return b;
      })),
      typed, problem,
      el("div", { className: "month" },
        arrow("‹", "Earlier month", -1, shown <= min), months, years, arrow("›", "Later month", 1, shown.slice(0, 7) >= max.slice(0, 7))),
      grid,
      changed.size ? el("p", { className: "key", textContent: "Rules changed that day" }) : "");
    if (focus) grid.querySelector(`[data-day="${focus}"]`).focus();
  }

  function place() {
    const at = button.getBoundingClientRect(), { offsetWidth: w, offsetHeight: h } = panel;
    panel.style.left = `${Math.max(8, Math.min(at.left, innerWidth - w - 8))}px`;
    const below = at.bottom + 8;
    panel.style.top = `${below + h > innerHeight ? Math.max(8, Math.min(at.top - h - 8, innerHeight - h - 8)) : below}px`;
  }
  // Pressing the button while the calendar is open closes it; this stops it reopening.
  let wasOpen = false;
  button.onpointerdown = () => { wasOpen = panel.matches(":popover-open"); };
  button.onclick = () => {
    if (wasOpen) { wasOpen = false; return; }
    shown = (value || max).slice(0, 8) + "01";
    draw();
    panel.showPopover();
    place();
    panel.querySelector(".days [tabindex='0']")?.focus({ preventScroll: true });
  };
  addEventListener("resize", () => panel.matches(":popover-open") && place());
  label();
  return { get value() { return value; }, set };
}
