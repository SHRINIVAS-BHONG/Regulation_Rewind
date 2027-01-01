// The pointer and what follows it. The real cursor stays in charge (its pictures are set in
// style.css), so clicking is never delayed. The dots, label and tilt only decorate it.
import { el } from "/static/datepicker.js";
import { calm } from "/static/motion.js";

const mouse = matchMedia("(hover: hover) and (pointer: fine)");
const on = () => mouse.matches && !calm();

const LABELS = [["#slider", "Drag"], ["#results .card, #examples .card, .row-link", "Open"], ["#drop", "Drop a file"], ["#theme", "Switch"]];
const PRESS = "button, a, summary, select, #drop, #suggestions li";
const PULLED = ".primary, .round, #play, #surprise";

function follow() {
  const layer = el("div", { id: "trail", "aria-hidden": "true" });
  const dots = [el("i"), el("i"), el("i")].map((node) => ({ node, x: 0, y: 0 }));
  const label = el("b");
  layer.append(...dots.map((d) => d.node), label);
  document.body.append(layer);
  let x = 0, y = 0, running = false, awake = false, still;

  function step() {
    let moving = false, aimX = x + 9, aimY = y + 12;
    dots.forEach((dot, i) => {
      const pull = 0.34 - i * 0.07;
      dot.x += (aimX - dot.x) * pull;
      dot.y += (aimY - dot.y) * pull;
      moving ||= Math.abs(aimX - dot.x) + Math.abs(aimY - dot.y) > 0.3;
      dot.node.style.transform = `translate(${dot.x}px, ${dot.y}px)`;
      [aimX, aimY] = [dot.x, dot.y]; // each dot chases the one before it
    });
    label.style.transform = `translate(${Math.min(dots[0].x + 12, innerWidth - label.offsetWidth - 8)}px, ${dots[0].y + 10}px)`;
    if (moving) requestAnimationFrame(step); else running = false; // rests when the mouse does
  }
  document.addEventListener("pointermove", (event) => {
    if (event.pointerType !== "mouse" || !on()) { layer.classList.remove("shown"); return; }
    ({ clientX: x, clientY: y } = event);
    if (!awake) { awake = true; for (const dot of dots) [dot.x, dot.y] = [x, y]; }
    const over = event.target;
    const text = LABELS.find(([where]) => over.closest?.(where))?.[1] || "";
    if (text) label.textContent = text;
    layer.className = `shown ${text ? "labelled" : ""} ${over.closest?.(PRESS) ? "press" : ""}`;
    clearTimeout(still); // a resting mouse means reading, so nothing should cover the text
    still = setTimeout(() => layer.classList.remove("shown"), 650);
    if (!running) { running = true; requestAnimationFrame(step); }
  });
  document.documentElement.addEventListener("pointerleave", () => { layer.classList.remove("shown"); awake = false; });

  // Three rings, in the colours of the logo, spread from every click.
  document.addEventListener("pointerdown", (event) => {
    if (!on() || event.pointerType !== "mouse") return;
    for (let i = 0; i < 3; i++) {
      const ring = el("u", { className: `ring ring${i}`, "aria-hidden": "true" });
      ring.style.left = `${event.clientX}px`;
      ring.style.top = `${event.clientY}px`;
      document.body.append(ring);
      ring.animate([{ scale: 0, opacity: 0.9 }, { scale: 1, opacity: 0 }], { duration: 480 + i * 110, delay: i * 60, easing: "ease-out", fill: "both" })
        .finished.catch(() => {}).then(() => ring.remove());
    }
  });
}

// Buttons lean towards the mouse, and cards tilt with a light under it.
function lean() {
  let last = null;
  const rest = () => {
    if (!last) return;
    last.style.translate = "";
    for (const name of ["--rx", "--ry"]) last.style.removeProperty(name);
    last = null;
  };
  document.addEventListener("pointermove", (event) => {
    if (!on() || event.pointerType !== "mouse") return rest();
    const node = event.target.closest?.(`${PULLED}, .card`);
    if (node !== last) rest();
    if (!node || node.disabled) return;
    last = node;
    const box = node.getBoundingClientRect();
    const across = (event.clientX - box.left) / box.width - 0.5, down = (event.clientY - box.top) / box.height - 0.5;
    if (node.matches(".card")) {
      const most = box.width > 400 ? 2 : 7; // a wide card needs less to be noticed
      node.style.setProperty("--rx", `${-down * most}deg`);
      node.style.setProperty("--ry", `${across * most}deg`);
      node.style.setProperty("--mx", `${event.clientX - box.left}px`);
      node.style.setProperty("--my", `${event.clientY - box.top}px`);
    } else node.style.translate = `${across * 9}px ${down * 9}px`;
  });
  document.documentElement.addEventListener("pointerleave", rest);
}

// The background drifts a little against the mouse, which gives it depth.
function depth() {
  let waiting = false;
  document.addEventListener("pointermove", (event) => {
    if (waiting || !on()) return;
    waiting = true;
    requestAnimationFrame(() => {
      document.documentElement.style.setProperty("--px", (event.clientX / innerWidth - 0.5).toFixed(3));
      waiting = false;
    });
  });
}

export function riseWords(title) {
  title.replaceChildren(...title.textContent.split(" ").flatMap((word, i) => {
    const span = el("span", { className: "word", textContent: word });
    span.style.animationDelay = `${i * 70}ms`;
    return [span, " "];
  }));
}

export function start() {
  follow();
  lean();
  depth();
  for (const title of document.querySelectorAll(".hero h1")) riseWords(title);
}
