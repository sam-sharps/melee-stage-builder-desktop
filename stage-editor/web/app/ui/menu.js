import { h, keycap } from "../dom.js";

let current = null;

export function closeMenu() {
  if (!current) return;
  const { el, cleanup, opener } = current;
  const focused = el.contains(document.activeElement);
  current = null;
  cleanup();
  el.remove();
  if (focused && opener?.isConnected) opener.focus({ preventScroll: true });
}

// items: [{label, keys, onClick, danger, disabled, sep, head, checked}]
export function openMenu(anchor, items, { align = "start", testId = "menu" } = {}) {
  closeMenu();
  const opener = document.activeElement;
  const el = h("div.menu", { role: "menu", "data-testid": testId });
  for (const item of items) {
    if (!item) continue;
    if (item.sep) {
      el.appendChild(h("div.menu-sep"));
      continue;
    }
    if (item.head) {
      el.appendChild(h("div.menu-head", null, item.head));
      continue;
    }
    el.appendChild(
      h(
        `button.menu-item${item.danger ? ".menu-item-danger" : ""}`,
        {
          type: "button",
          role: "menuitem",
          disabled: Boolean(item.disabled),
          "data-testid": item.testId,
          onClick: () => {
            closeMenu();
            item.onClick?.();
          },
        },
        h("span", null, item.checked ? "✓ " : "", item.label),
        item.keys ? h("span.row", { style: { gap: "3px" } }, item.keys.map((key) => keycap(key))) : null,
      ),
    );
  }
  document.body.appendChild(el);
  // position
  let x = 0;
  let y = 0;
  if (anchor instanceof Element) {
    const rect = anchor.getBoundingClientRect();
    x = align === "end" ? rect.right - el.offsetWidth : rect.left;
    y = rect.bottom + 4;
  } else {
    x = anchor.x;
    y = anchor.y;
  }
  const maxX = window.innerWidth - el.offsetWidth - 8;
  const maxY = window.innerHeight - el.offsetHeight - 8;
  el.style.left = `${Math.max(8, Math.min(x, maxX))}px`;
  el.style.top = `${Math.max(8, Math.min(y, maxY))}px`;

  const onPointer = (event) => {
    if (!el.contains(event.target)) closeMenu();
  };
  const onKey = (event) => {
    if (event.key === "Escape") {
      event.stopPropagation();
      closeMenu();
      return;
    }
    const buttons = [...el.querySelectorAll("button:not(:disabled)")];
    const index = buttons.indexOf(document.activeElement);
    if (event.key === "ArrowDown") {
      event.preventDefault();
      buttons[(index + 1) % buttons.length]?.focus();
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      buttons[(index - 1 + buttons.length) % buttons.length]?.focus();
    }
  };
  setTimeout(() => {
    document.addEventListener("pointerdown", onPointer, true);
    document.addEventListener("keydown", onKey, true);
    window.addEventListener("blur", closeMenu);
  }, 0);
  const cleanup = () => {
    document.removeEventListener("pointerdown", onPointer, true);
    document.removeEventListener("keydown", onKey, true);
    window.removeEventListener("blur", closeMenu);
  };
  current = { el, cleanup, opener };
  el.querySelector("button:not(:disabled)")?.focus();
  return el;
}

export function isMenuOpen() {
  return Boolean(current);
}
