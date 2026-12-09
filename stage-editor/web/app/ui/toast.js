import { h } from "../dom.js";

let host = null;

function ensureHost() {
  if (!host) {
    host = h("div.toast-host", { role: "status", "aria-live": "polite" });
    document.body.appendChild(host);
  }
  return host;
}

// toast("Saved", {tone: "ok", detail: "Battlefield New"})
export function toast(message, { tone = "", detail = "", timeout = 3200 } = {}) {
  const el = h(
    `div.toast${tone ? `.toast-${tone}` : ""}`,
    { "data-testid": "toast" },
    h("div.grow", null, h("div", null, message), detail ? h("div.toast-detail", null, detail) : null),
  );
  ensureHost().appendChild(el);
  const remove = () => {
    if (el.parentNode) el.parentNode.removeChild(el);
  };
  if (timeout > 0) setTimeout(remove, timeout);
  el.addEventListener("click", remove);
  return remove;
}

export function toastError(error, fallback = "Something went wrong") {
  const message = error?.message || fallback;
  const detail = error?.errors?.length ? error.errors.map((e) => e.message).slice(0, 3).join(" · ") : "";
  return toast(message, { tone: "error", detail, timeout: 6000 });
}
