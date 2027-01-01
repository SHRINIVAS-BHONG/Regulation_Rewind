import { page } from "/static/chrome.js";
import { el, iso, ms, nice, today } from "/static/datepicker.js";
import { calm } from "/static/motion.js";
import { mayBeSignedIn } from "/static/session.js";

const $ = (id) => document.getElementById(id);
const DAY = 86400000, REVIEWED = "2018-01-15";
// Real dates: what the policy check answers for these sentences on every day since the review.
const LINES = [
  ["We acknowledge a written notice of error within five business days.", "§ 1024.35(d)", []],
  ["A loan qualifies only if monthly debt is at most 43 percent of income.", "§ 1026.43(e)", [["2019-01-01", "Commentary changed"], ["2020-12-28", "Rule changed"]]],
  ["Periodic statements are sent for every billing cycle.", "§ 1026.41(d)", [["2020-02-28", "Rule changed"]]],
  ["We review a complete application within 30 days.", "§ 1024.41(c)", [["2020-07-01", "Rule changed"]]],
  ["We telephone no later than the 36th day after a missed payment.", "§ 1024.39(a)", [["2021-08-31", "Rule changed"]]],
];
const items = LINES.map(([text, cited]) => {
  const state = el("b", { className: "state" });
  const item = el("li", {}, el("p", { textContent: `${text} ` }, el("cite", { textContent: cited })), state);
  $("lines").append(item);
  return { item, state };
});
const slider = $("moment");
slider.max = (ms(today) - ms(REVIEWED)) / DAY;

function draw() {
  const day = iso(ms(REVIEWED) + slider.value * DAY);
  let old = 0;
  LINES.forEach(([, , changes], i) => {
    const last = changes.filter(([from]) => from <= day).pop();
    items[i].item.classList.toggle("old", Boolean(last));
    items[i].state.textContent = last ? `${last[1]} ${nice(last[0])}` : "Up to date";
    old += last ? 1 : 0;
  });
  $("moment-day").textContent = nice(day);
  $("moment-count").textContent = old ? `${old} of ${LINES.length} need a look` : "All up to date";
  slider.setAttribute("aria-valuetext", `${nice(day)}: ${$("moment-count").textContent}`);
  slider.style.setProperty("--done", slider.value / slider.max);
}

// Plays once by itself, so the point is clear before anyone touches it.
const END = (ms("2022-01-01") - ms(REVIEWED)) / DAY;
let playing = !calm();
for (const kind of ["pointerdown", "keydown", "input"]) slider.addEventListener(kind, () => { playing = false; });
slider.value = playing ? 0 : END;
slider.oninput = draw;
draw();
if (playing) {
  const start = performance.now() + 900;
  const step = (now) => {
    if (!playing) return;
    const share = Math.min(1, Math.max(0, (now - start) / 5200));
    slider.value = END * share;
    draw();
    if (share < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

if (mayBeSignedIn()) { $("enter").textContent = "Open Regulation Rewind"; $("enter").href = "/app#policies"; }
page();
