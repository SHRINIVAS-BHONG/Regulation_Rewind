// Movement and small moments of delight. Everything here is skipped, or made instant, for
// people who have asked their device to reduce motion, or who switched effects off.
import { el } from "/static/datepicker.js";

export const calm = () => document.documentElement.classList.contains("calm")
  || matchMedia("(prefers-reduced-motion: reduce)").matches;
export const wait = (time) => new Promise((done) => setTimeout(done, time));

// The new colours spread out from the button, like ink from a drop.
export function spreadFrom(button, change) {
  if (calm() || !document.startViewTransition) return change();
  const box = button.getBoundingClientRect(), x = box.left + box.width / 2, y = box.top + box.height / 2;
  const far = Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y));
  const root = document.documentElement;
  root.classList.add("spreading");
  const view = document.startViewTransition(change);
  view.ready.then(() => root.animate(
    { clipPath: [`circle(0 at ${x}px ${y}px)`, `circle(${far}px at ${x}px ${y}px)`] },
    { duration: 750, easing: "cubic-bezier(.45, 0, .15, 1)", pseudoElement: "::view-transition-new(root)" })).catch(() => {});
  view.finished.finally(() => root.classList.remove("spreading"));
}

// Bars near the pointer rise, so a crowded month is easy to aim at.
export function lens(area, bars) {
  const rest = () => { for (const bar of bars.children) bar.style.scale = ""; };
  area.addEventListener("pointermove", (event) => {
    if (calm()) return;
    const box = bars.getBoundingClientRect(), at = (event.clientX - box.left) / box.width;
    for (const bar of bars.children) {
      const near = Math.max(0, 1 - Math.abs(bar.dataset.at - at) / 0.05);
      bar.style.scale = near ? `1 ${1 + 0.45 * near * near}` : "";
    }
  });
  area.addEventListener("pointerleave", rest);
}

export function countUp(node, to, write) {
  if (calm() || to < 2) { node.textContent = write(to); return; }
  const start = performance.now(), time = 700;
  const step = (now) => {
    const share = Math.min(1, (now - start) / time);
    node.textContent = write(Math.round(to * (1 - (1 - share) ** 3)));
    if (share < 1) requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
}

export function confetti(from) {
  if (calm()) return;
  const box = from.getBoundingClientRect(), layer = el("div", { className: "confetti", "aria-hidden": "true" });
  document.body.append(layer);
  const falls = Array.from({ length: 70 }, (_, i) => {
    const bit = el("i");
    bit.style.background = ["#ffb52e", "#19a58f", "#3a60ea", "#e2574a"][i % 4];
    bit.style.left = `${box.left + box.width / 2}px`;
    bit.style.top = `${box.top + 30}px`;
    layer.append(bit);
    const x = (Math.random() - 0.5) * 620, up = -90 - Math.random() * 220, turn = Math.random() * 900;
    return bit.animate([
      { transform: "none", opacity: 1 },
      { transform: `translate(${x * 0.7}px, ${up}px) rotate(${turn / 2}deg)`, opacity: 1, offset: 0.35, easing: "ease-in" },
      { transform: `translate(${x}px, 460px) rotate(${turn}deg)`, opacity: 0 },
    ], { duration: 1500 + Math.random() * 900, easing: "ease-out", fill: "forwards" }).finished;
  });
  Promise.allSettled(falls).then(() => layer.remove());
}

let hide;
export function toast(text) {
  const box = document.getElementById("toast");
  box.textContent = text;
  box.classList.add("shown");
  clearTimeout(hide);
  hide = setTimeout(() => box.classList.remove("shown"), 2600);
}
