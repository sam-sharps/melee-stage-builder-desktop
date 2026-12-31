import { h, icon } from "../dom.js";

const openDialogs = [];

// openDialog({kicker, title, body, actions:[{label, tone, primary, onClick, autofocus}], tone, wide})
// Returns {el, close}. Esc closes (reject-safe: onClose runs once).
export function openDialog({
  kicker = "",
  title = "",
  body = null,
  actions = [],
  tone = "",
  wide = false,
  onClose = null,
  closeOnEsc = true,
  testId = "dialog",
} = {}) {
  let closed = false;
  const el = h(`dialog.dialog${tone ? `.dialog-${tone}` : ""}${wide ? ".dialog-wide" : ""}`, {
    "data-testid": testId,
    "aria-label": title,
  });
  const close = (result) => {
    if (closed) return;
    closed = true;
    const index = openDialogs.indexOf(entry);
    if (index >= 0) openDialogs.splice(index, 1);
    if (el.open) el.close();
    el.remove();
    onClose?.(result);
  };
  const entry = { el, close };
  const actionButtons = actions.map((action) =>
    h(
      `button.btn${action.primary ? ".btn-primary" : ""}${action.tone === "danger" ? ".btn-danger" : ""}${action.ghost ? ".btn-ghost" : ""}${action.left ? ".btn-left" : ""}`,
      {
        type: "button",
        disabled: Boolean(action.disabled),
        autofocus: Boolean(action.autofocus),
        "data-testid": action.testId,
        onClick: async () => {
          if (action.disabled) return;
          if (action.onClick) {
            const keep = await action.onClick(entry);
            if (keep === false) return;
          }
          close(action.value ?? action.label);
        },
      },
      action.label,
    ),
  );
  el.append(
    h(
      "div.dialog-body",
      null,
      h(
        "div.row.row-between",
        null,
        h("div", null, kicker ? h("p.kicker", null, kicker) : null, h("h2.title", null, title)),
        h("button.btn.btn-icon.btn-ghost", { type: "button", "aria-label": "Close", onClick: () => close(null) }, icon("close")),
      ),
      body,
      actionButtons.length ? h("div.dialog-actions", null, actionButtons) : null,
    ),
  );
  el.addEventListener("cancel", (event) => {
    event.preventDefault();
    if (closeOnEsc) close(null);
  });
  // Selecting text can end outside the window; only a whole click there closes it.
  let pressed = null;
  el.addEventListener("pointerdown", (event) => { pressed = event.target; });
  el.addEventListener("click", (event) => {
    if (event.target === el && pressed === el) close(null);
  });
  document.body.appendChild(el);
  openDialogs.push(entry);
  el.showModal();
  return entry;
}

export function hasOpenDialog() {
  return openDialogs.length > 0;
}

export function closeTopDialog() {
  const top = openDialogs[openDialogs.length - 1];
  if (top) top.close(null);
  return Boolean(top);
}

export function confirmDialog({ kicker = "", title, message, confirmLabel = "Confirm", cancelLabel = "Cancel", tone = "amber", danger = false, detail = null }) {
  return new Promise((resolve) => {
    openDialog({
      kicker,
      title,
      tone,
      body: h("div.stack", null, h("p.body", null, message), detail),
      actions: [
        { label: cancelLabel, ghost: true, value: false, autofocus: danger },
        { label: confirmLabel, primary: !danger, tone: danger ? "danger" : "", value: true, autofocus: !danger, testId: "dialog-confirm" },
      ],
      onClose: (result) => resolve(result === true),
    });
  });
}

export function promptDialog({ kicker = "", title, label = "Name", value = "", placeholder = "", confirmLabel = "Save", hint = "", validate = null }) {
  return new Promise((resolve) => {
    let result = null;
    const input = h("input.input", { type: "text", value, placeholder, "data-testid": "prompt-input" });
    const error = h("p.red.faint", { style: { fontSize: "var(--fs-xs)" } });
    const form = h(
      "form.stack",
      {
        onSubmit: (event) => {
          event.preventDefault();
          submit();
        },
      },
      h("label.field", null, h("span.label", null, label), input),
      hint ? h("p.body", null, hint) : null,
      error,
    );
    let entry = null;
    const submit = () => {
      const text = input.value.trim();
      const problem = validate ? validate(text) : text ? "" : "Enter a name.";
      if (problem) {
        error.textContent = problem;
        input.focus();
        return false;
      }
      result = text;
      entry?.close(text);
      return true;
    };
    entry = openDialog({
      kicker,
      title,
      body: form,
      actions: [
        { label: "Cancel", ghost: true, value: null },
        { label: confirmLabel, primary: true, onClick: () => (submit() ? true : false), testId: "prompt-confirm" },
      ],
      onClose: () => resolve(result),
    });
    if (value && document.documentElement.dataset.pad) {
      entry.el.querySelector("[data-testid=prompt-confirm]").focus();
    } else {
      input.focus();
      input.select();
    }
  });
}
