// Small DOM helpers. No framework: elements are built with h() and replaced wholesale
// by views, except the canvas, which the renderer owns.

const SVG_NS = "http://www.w3.org/2000/svg";

export function h(tag, props = null, ...children) {
  let name = tag;
  const classes = [];
  if (tag.includes(".")) {
    const parts = tag.split(".");
    name = parts.shift() || "div";
    classes.push(...parts.filter(Boolean));
  }
  const el = document.createElement(name || "div");
  if (classes.length) {
    el.className = classes.join(" ");
  }
  if (props) {
    applyProps(el, props);
  }
  appendChildren(el, children);
  return el;
}

export function svg(tag, props = null, ...children) {
  const el = document.createElementNS(SVG_NS, tag);
  if (props) {
    for (const [key, value] of Object.entries(props)) {
      if (value == null || value === false) continue;
      el.setAttribute(key, String(value));
    }
  }
  appendChildren(el, children);
  return el;
}

function applyProps(el, props) {
  for (const [key, value] of Object.entries(props)) {
    if (value == null || value === false) continue;
    if (key === "class" || key === "className") {
      el.className = [el.className, value].filter(Boolean).join(" ");
    } else if (key === "dataset") {
      for (const [dk, dv] of Object.entries(value)) {
        if (dv != null) el.dataset[dk] = String(dv);
      }
    } else if (key === "style") {
      if (typeof value === "string") {
        el.style.cssText = value;
      } else {
        for (const [sk, sv] of Object.entries(value)) {
          if (sk.startsWith("--")) el.style.setProperty(sk, sv);
          else el.style[sk] = sv;
        }
      }
    } else if (key === "html") {
      el.innerHTML = value;
    } else if (key === "ref") {
      value(el);
    } else if (key.startsWith("on") && typeof value === "function") {
      el.addEventListener(key.slice(2).toLowerCase(), value);
    } else if (key === "value" && (el instanceof HTMLInputElement || el instanceof HTMLSelectElement || el instanceof HTMLTextAreaElement)) {
      el.value = String(value);
    } else if (key === "checked" || key === "disabled" || key === "selected" || key === "indeterminate" || key === "open" || key === "autofocus") {
      el[key] = Boolean(value);
      if (value === true && key !== "indeterminate") el.setAttribute(key, "");
    } else if (value === true) {
      el.setAttribute(key, "");
    } else {
      el.setAttribute(key, String(value));
    }
  }
}

function appendChildren(el, children) {
  for (const child of children.flat(Infinity)) {
    if (child == null || child === false || child === true) continue;
    if (child instanceof Node) {
      el.appendChild(child);
    } else {
      el.appendChild(document.createTextNode(String(child)));
    }
  }
}

export function clear(el) {
  while (el.firstChild) el.removeChild(el.firstChild);
  return el;
}

export function replace(el, ...children) {
  clear(el);
  appendChildren(el, children);
  return el;
}

export function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

const IS_MAC = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent || "");

export const MOD_LABEL = IS_MAC ? "⌘" : "CTRL";
export const ALT_LABEL = IS_MAC ? "⌥" : "ALT";
export const SHIFT_LABEL = "⇧";

export function keyLabel(key) {
  switch (key) {
    case "mod": return MOD_LABEL;
    case "alt": return ALT_LABEL;
    case "shift": return SHIFT_LABEL;
    case "enter": return "⏎";
    case "esc": return "ESC";
    case "backspace": return "⌫";
    case "space": return "SPACE";
    case "up": return "↑";
    case "down": return "↓";
    case "left": return "←";
    case "right": return "→";
    case "drag": return "DRAG";
    case "click": return "CLICK";
    case "wheel": return "SCROLL";
    case "dblclick": return "2×CLICK";
    default: return String(key).toUpperCase();
  }
}

// keycap("mod") -> <kbd class="key">⌘</kbd>; keycap("a", "green")
export function keycap(key, tone = "") {
  const cls = tone ? `kbd.key.key-${tone}` : "kbd.key";
  return h(cls, { title: typeof key === "string" ? key : undefined }, keyLabel(key));
}

// prompt(["shift", "drag"], "Box select") -> keycaps followed by a label
export function promptItem(keys, label, { muted = false, tone = "" } = {}) {
  const caps = (Array.isArray(keys) ? keys : [keys]).map((key) => keycap(key, tone));
  return h(muted ? "span.prompt.prompt-muted" : "span.prompt", null, caps, h("span", null, label));
}

export function fmt(value, digits = 1) {
  const number = Number(value);
  if (!Number.isFinite(number)) return "–";
  const rounded = Math.round(number * 10 ** digits) / 10 ** digits;
  return rounded.toFixed(digits).replace(/\.?0+$/, (match) => (digits === 0 ? "" : match.includes(".") ? "" : match));
}

export function fmtFixed(value, digits = 1) {
  const number = Number(value);
  if (!Number.isFinite(number)) return "–";
  return number.toFixed(digits);
}

export function plural(count, singular, pluralForm = `${singular}s`) {
  return `${count} ${count === 1 ? singular : pluralForm}`;
}

// Inline SVG icons: a tiny set drawn with a 16px grid, stroke-based.
const ICONS = {
  back: "M10 3 5 8l5 5",
  undo: "M4 6h6a3 3 0 0 1 0 6H7M4 6l2.5-2.5M4 6l2.5 2.5",
  redo: "M12 6H6a3 3 0 0 0 0 6h3M12 6 9.5 3.5M12 6 9.5 8.5",
  play: "M5 3v10l8-5z",
  check: "M3 8.5 6.5 12 13 4.5",
  plus: "M8 3v10M3 8h10",
  minus: "M3 8h10",
  more: "M4 8h.01M8 8h.01M12 8h.01",
  close: "M4 4l8 8M12 4l-8 8",
  star: "M8 2.2 9.8 6l4 .5-2.9 2.8.7 4L8 11.4l-3.6 1.9.7-4L2.2 6.5l4-.5z",
  eye: "M1.5 8s2.5-4.5 6.5-4.5S14.5 8 14.5 8 12 12.5 8 12.5 1.5 8 1.5 8zM8 10a2 2 0 1 0 0-4 2 2 0 0 0 0 4z",
  eyeOff: "M2 2l12 12M6.3 6.3A2 2 0 0 0 9.7 9.7M4.5 4.6C2.6 5.8 1.5 8 1.5 8s2.5 4.5 6.5 4.5c1.1 0 2.1-.3 3-.8M7 3.6c.3 0 .7-.1 1-.1 4 0 6.5 4.5 6.5 4.5s-.6 1.1-1.7 2.2",
  trash: "M3 4h10M6 4V2.5h4V4M5 4v9h6V4M6.5 6.5v4M9.5 6.5v4",
  copy: "M6 6h7v7H6zM3 10V3h7",
  mirror: "M8 2v12M3 5l2.5 3L3 11M13 5l-2.5 3L13 11",
  fit: "M2 6V2h4M10 2h4v4M14 10v4h-4M6 14H2v-4",
  grid: "M2 6h12M2 10h12M6 2v12M10 2v12",
  stages: "M2.5 2.5h4.5v4.5H2.5zM9 2.5h4.5v4.5H9zM2.5 9h4.5v4.5H2.5zM9 9h4.5v4.5H9z",
  search: "M7 11.5a4.5 4.5 0 1 0 0-9 4.5 4.5 0 0 0 0 9zM10.5 10.5 14 14",
  drag: "M6 4h.01M10 4h.01M6 8h.01M10 8h.01M6 12h.01M10 12h.01",
  chevronDown: "M4 6l4 4 4-4",
  chevronRight: "M6 4l4 4-4 4",
  warn: "M8 2l6.5 11h-13zM8 6.5v3M8 11.5h.01",
  info: "M8 14.5a6.5 6.5 0 1 0 0-13 6.5 6.5 0 0 0 0 13zM8 7v4M8 5h.01",
  spawn: "M8 14a6 6 0 1 0 0-12 6 6 0 0 0 0 12zM8 5v6M5 8h6",
  bounds: "M2.5 3.5h11v9h-11zM5 3.5v9M11 3.5v9",
  pieces: "M2 11h12l-2-3H4zM6 5h4v3H6z",
  level: "M2 8h12M5 5l3-3 3 3",
  up: "M8 13V3M4 7l4-4 4 4",
  down: "M8 3v10M4 9l4 4 4-4",
  external: "M7 3H3v10h10V9M9 3h4v4M13 3 7 9",
  folder: "M2 4h4l1.5 1.5H14v7H2z",
  rotate: "M12.5 8a4.5 4.5 0 1 1-1.3-3.2M12.5 2.5v3h-3",
  music: "M6 12.5a1.5 1.5 0 1 1-3 0 1.5 1.5 0 0 1 3 0zM13 11a1.5 1.5 0 1 1-3 0 1.5 1.5 0 0 1 3 0zM6 12.5V4l7-2v9",
  image: "M2.5 3.5h11v9h-11zM2.5 10l3-3 3 3 2-2 3 3M10.5 6.5h.01",
  reveal: "M2 4h12v9H2zM2 7h12",
  pause: "M5 3v10M11 3v10",
  help: "M8 14.5a6.5 6.5 0 1 0 0-13 6.5 6.5 0 0 0 0 13zM6 6.3a2 2 0 0 1 3.9.6c0 1.3-1.9 1.6-1.9 2.6M8 11.5h.01",
  camera: "M2 5h3l1.5-2h3L11 5h3v8H2zM8 11a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z",
  card: "M2 4h12v8H2zM2 7h12M5 10h2",
  link: "M6.5 9.5a2.5 2.5 0 0 0 3.5 0l2-2a2.5 2.5 0 0 0-3.5-3.5l-.6.6M9.5 6.5a2.5 2.5 0 0 0-3.5 0l-2 2a2.5 2.5 0 0 0 3.5 3.5l.6-.6",
  hide: "M2 2l12 12",
};

export function icon(name, extraClass = "") {
  const d = ICONS[name] || ICONS.info;
  return svg(
    "svg",
    {
      viewBox: "0 0 16 16",
      width: 14,
      height: 14,
      fill: "none",
      stroke: "currentColor",
      "stroke-width": 1.6,
      "stroke-linecap": "round",
      "stroke-linejoin": "round",
      class: ["icon", extraClass].filter(Boolean).join(" "),
      "aria-hidden": "true",
    },
    svg("path", { d }),
  );
}

export function iconButton(name, { title, onClick, cls = "", active = false, disabled = false, small = false } = {}) {
  return h(
    `button.btn.btn-icon.btn-ghost${small ? ".btn-sm" : ""}${active ? ".btn-active" : ""}${cls ? "." + cls.split(" ").join(".") : ""}`,
    { type: "button", title, "aria-label": title, "aria-pressed": active ? "true" : undefined, disabled, onClick },
    icon(name),
  );
}

export function debounce(fn, wait = 120) {
  let timer = 0;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), wait);
  };
}

export function onNextFrame(fn) {
  requestAnimationFrame(() => requestAnimationFrame(fn));
}

// "dream_land" -> "Dream Land"; leaves already-human names alone.
export function prettyName(value) {
  const text = String(value || "");
  if (!text) return "";
  if (!/^[a-z0-9_]+$/.test(text)) return text;
  return text.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

export function slugify(value) {
  return String(value || "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .replace(/_{2,}/g, "_");
}

export function uid(prefix = "id") {
  return `${prefix}_${Math.random().toString(36).slice(2, 8)}${Date.now().toString(36).slice(-3)}`;
}

export function dataUrlFromFile(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error || new Error("Could not read file"));
    reader.readAsDataURL(file);
  });
}
