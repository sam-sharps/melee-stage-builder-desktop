import { h } from "./dom.js";
import { openDialog, closeTopDialog } from "./ui/dialog.js";
import { closeMenu, isMenuOpen } from "./ui/menu.js";

// Choose a nearby control in the requested direction. Prefer aligned rows and
// columns. Use logical positions even when the target needs to scroll into view.
function nearest(active, controls, direction) {
  const vertical = direction === "up" || direction === "down";
  const sign = direction === "up" || direction === "left" ? -1 : 1;
  const rect = active.getBoundingClientRect();
  let best = Infinity;
  let winner;
  for (const candidate of controls) {
    if (candidate === active) continue;
    const other = candidate.getBoundingClientRect();
    const dx = (other.left + other.right - rect.left - rect.right) / 2;
    const dy = (other.top + other.bottom - rect.top - rect.bottom) / 2;
    const distance = sign * (vertical ? dy : dx);
    if (distance <= 1) continue;
    const cross = Math.abs(vertical ? dx : dy);
    const gap = vertical
      ? Math.max(other.left - rect.right, rect.left - other.right, 0)
      : Math.max(other.top - rect.bottom, rect.top - other.bottom, 0);
    const score = distance + 4 * gap + 0.35 * cross;
    if (score < best) {
      best = score;
      winner = candidate;
    }
  }
  return winner;
}

function typeWithPad(input) {
  const value = h("output", null, input.value);
  const keys = h("div.pad-keys");
  let upper = true;
  let replace = input.selectionStart === 0 && input.selectionEnd === input.value.length;
  function add(char) {
    value.value = (replace ? "" : value.value) + char;
    replace = false;
  }
  function key(label, action) {
    return h("button.btn", { type: "button", onClick: action }, label);
  }
  const letters = [..."abcdefghijklmnopqrstuvwxyz0123456789"].map((char) =>
    key(char.toUpperCase(), () => add(upper ? char.toUpperCase() : char)));
  keys.append(...letters);
  const dialog = openDialog({
    title: input.getAttribute("aria-label") || "Name",
    body: h("div.pad-keyboard", null, value, keys,
      h("div.row", null, key("Aa", () => {
        upper = !upper;
        letters.forEach((item) => { item.textContent = upper ? item.textContent.toUpperCase() : item.textContent.toLowerCase(); });
      }), key("Space", () => add(" ")), key("Delete", () => {
        value.value = replace ? "" : value.value.slice(0, -1);
        replace = false;
      }), key("Clear", () => { value.value = ""; }))),
    actions: [{ label: "Cancel" }, { label: "Done", primary: true, onClick: () => {
      input.value = value.value;
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.dispatchEvent(new Event("change", { bubbles: true }));
    } }],
  });
  dialog.el.querySelector(".pad-keys button").focus();
}

export function desktopControls(mount, { back, signal }) {
  const documentRoot = document.documentElement;
  const keyboard = () => { delete documentRoot.dataset.pad; };
  window.addEventListener("pointerdown", keyboard, { signal });
  window.addEventListener("keydown", (event) => {
    keyboard();
    if (event.defaultPrevented || isMenuOpen()) return;
    if (event.key === "Escape" && !document.querySelector("dialog[open]")) {
      event.preventDefault();
      back();
      return;
    }
    if (event.target.matches("input,select,textarea") || event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key.startsWith("Arrow")) {
      event.preventDefault();
      move(event.key.slice(5).toLowerCase());
    }
  }, { signal });
  signal.addEventListener("abort", keyboard, { once: true });

  function move(action) {
    const root = document.querySelector(".menu") || [...document.querySelectorAll("dialog[open]")].at(-1) || mount;
    const controls = [...root.querySelectorAll("button, input, select, summary, a[href]")]
      .filter((el) => !el.disabled && el.getClientRects().length && !el.closest("[inert]"));
    // A newly opened library already has a highlighted card. The first pad
    // input should act on it, even before the browser has taken focus.
    const active = controls.includes(document.activeElement)
      ? document.activeElement : controls.find((item) => item.matches("[data-active=true]"));
    const index = controls.indexOf(active);
    let next;
    if (index === -1) {
      next = controls[0];
    } else if (action === "next" || action === "previous") {
      next = controls[(index + (action === "next" ? 1 : -1) + controls.length) % controls.length];
    } else if (action === "accept") {
      if (active.matches("input[type=text],input[type=search]")) typeWithPad(active);
      else if (active.matches("select")) {
        const dialog = openDialog({
          title: active.getAttribute("aria-label") || "Choose",
          body: h("div.stack", null, [...active.options].map((item) => h("button.btn", {
            type: "button", autofocus: item.selected, disabled: item.disabled, onClick: () => {
              active.value = item.value;
              active.dispatchEvent(new Event("change", { bubbles: true }));
              dialog.close();
            },
          }, item.textContent))),
        });
      } else if (active.dataset.openStage) active.dispatchEvent(new Event("open-stage"));
      else active.click();
      return;
    } else if (active.matches("input[type=number]") && ["left", "right"].includes(action)) {
      action === "left" ? active.stepDown() : active.stepUp();
      active.dispatchEvent(new Event("change", { bubbles: true }));
    } else next = nearest(active, controls, action);
    next?.focus({ preventScroll: true });
    next?.scrollIntoView({ block: "nearest", inline: "nearest" });
  }

  return (action) => {
    documentRoot.dataset.pad = "true";
    if (action !== "back") return move(action);
    if (isMenuOpen()) closeMenu();
    else if (!closeTopDialog()) back();
  };
}
