// Boot, routing, and the shared context every view receives.

import { api } from "./api.js";
import { h, replace } from "./dom.js";
import { createCatalog } from "./catalog.js";
import { configureComponentBudget } from "./stage-doc.js";
import { toast } from "./ui/toast.js";
import { mountDesktop } from "./views/desktop.js";
import { packWrites } from "./pack-writes.js";

const root = document.getElementById("app");

const ctx = {
  data: null,
  catalog: null,
  api,
  navigate,
  refresh,
  current: null,
  desktopHome: new URLSearchParams(location.search).get("desktop") === "1" ? returnHome : null,
  desktopView: new URLSearchParams(location.search).get("view"),
};

if (ctx.desktopHome) window.chrome?.webview?.addEventListener("message", ({ data }) => {
  if (data === "saving-file") toast("Saving your file…", { detail: "Home will open when the save finishes." });
  if (data === "save-failed") toast("Your file could not be saved", { tone: "error", detail: "Choose Save again to retry." });
});

let currentView = null;
let currentRoute = "";
let suppressHashChange = false;

async function returnHome() {
  if (currentView?.beforeLeave && !await currentView.beforeLeave()) return;
  await packWrites(ctx).settled();
  location.assign("/__stage_builder_home__");
}

export function parseRoute(hash = location.hash) {
  const [path, query = ""] = String(hash || "").replace(/^#\/?/, "").split("?", 2);
  const parts = path.split("/").filter(Boolean).map(decodeURIComponent);
  if (ctx.desktopHome) {
    return { view: ["iso", "play"].includes(parts[0]) ? parts[0] : "library", slug: parts[0] === "edit" ? parts.slice(1).join("/") : "" };
  }
  if (parts[0] === "edit" && parts[1]) return { view: "editor", slug: parts.slice(1).join("/"), pack: new URLSearchParams(query).get("pack") || "" };
  if (parts[0] === "curated") return { view: "curated" };
  if (parts[0] === "packs") return { view: "packs", pack: parts.slice(1).join("/") || "" };
  return { view: "packs", pack: "" };
}

export function routeHash(route) {
  if (ctx.desktopHome) return ["iso", "play"].includes(route.view) ? "#/" + route.view : "#/library";
  if (route.view === "curated") return "#/curated";
  if (route.view === "editor") return `#/edit/${route.slug.split("/").map(encodeURIComponent).join("/")}${route.pack ? `?pack=${encodeURIComponent(route.pack)}` : ""}`;
  if (route.pack) return `#/packs/${route.pack.split("/").map(encodeURIComponent).join("/")}`;
  return "#/packs";
}

async function navigate(route, { replaceState = false } = {}) {
  const hash = typeof route === "string" ? route : routeHash(route);
  if (hash === location.hash) {
    await render();
    return true;
  }
  if (currentView?.beforeLeave) {
    const ok = await currentView.beforeLeave();
    if (!ok) return false;
  }
  suppressHashChange = true;
  if (replaceState) history.replaceState(null, "", hash);
  else location.hash = hash;
  suppressHashChange = false;
  await render();
  return true;
}

let refreshSeq = 0;
async function refresh() {
  const seq = ++refreshSeq;
  const data = await api.bootstrap();
  if (seq !== refreshSeq) return ctx.data;
  configureComponentBudget(data.capabilities?.editor_v2?.component_budget);
  ctx.data = data;
  ctx.catalog = createCatalog(data.definitions || {});
  currentView?.onData?.(data);
  return data;
}

let mounting = false;
let renderSeq = 0;
let mountController = null;

// The source authoring tool remains available in a browser. The installed app
// always hands editing and testing to the game in the same window.
async function mountView(mount, route, signal) {
  if (ctx.desktopHome) return mountDesktop(mount, ctx, route, signal);
  if (route.view === "editor") {
    const { mountEditor } = await import("./views/editor.js");
    return mountEditor(mount, ctx, route, { signal });
  }
  if (route.view === "curated") {
    const { mountCurated } = await import("./views/build.js");
    return mountCurated(mount, ctx);
  }
  const { mountPacks } = await import("./views/packs.js");
  return mountPacks(mount, ctx, route);
}

async function render() {
  const route = parseRoute();
  const key = JSON.stringify(route);
  // the same route may be requested twice in a row (navigate() plus the hashchange
  // event it triggers); mount it once
  if (key === currentRoute && (currentView || mounting)) return;
  const seq = ++renderSeq;
  mountController?.abort();
  const controller = new AbortController();
  mountController = controller;
  currentView?.destroy?.();
  currentView = null;
  currentRoute = key;
  mounting = true;
  root.dataset.view = route.view;
  const mount = h("div.view", { id: "main", tabindex: -1 });
  replace(root, mount);
  try {
    const view = await mountView(mount, route, controller.signal);
    if (seq !== renderSeq) {
      view.destroy?.();
      return;
    }
    currentView = view;
  } catch (error) {
    if (seq !== renderSeq) return;
    console.error(error);
    replace(
      root,
      h(
        "div.boot",
        null,
        h("div.boot-error", null, h("p.kicker", null, "Could not open this view"), h("h1.title", null, error.message || String(error)), h("pre", null, error.stack || "")),
        h("button.btn", { type: "button", onClick: () => navigate(ctx.desktopHome ? "#/library" : "#/packs") }, ctx.desktopHome ? "Stage library" : "Back to packs"),
        ctx.desktopHome ? h("button.btn", { type: "button", onClick: ctx.desktopHome }, "Home") : null,
      ),
    );
  } finally {
    if (seq === renderSeq) mounting = false;
  }
}

window.addEventListener("hashchange", async () => {
  if (suppressHashChange) return;
  if (currentView?.beforeLeave) {
    const next = location.hash;
    const previous = routeHash(JSON.parse(currentRoute || "{}"));
    const ok = await currentView.beforeLeave();
    if (!ok) {
      suppressHashChange = true;
      history.replaceState(null, "", previous);
      suppressHashChange = false;
      return;
    }
    if (location.hash !== next) return;
  }
  await render();
});

async function boot() {
  try {
    await refresh();
  } catch (error) {
    replace(
      root,
      h(
        "div.boot",
        null,
        h(
          "div.boot-error",
          null,
          h("p.kicker", null, "Melee Stage Builder"),
          h("h1.title", null, "The editor server did not answer"),
          h("p.muted", null, ctx.desktopHome ? "Return Home and reopen the stage library." : "Start it from the repo root with ./stage-editor/server.py and reload this page."),
          h("pre", null, error.message || String(error)),
        ),
        h("button.btn.btn-primary", { type: "button", onClick: () => location.reload() }, "Retry"),
        ctx.desktopHome ? h("button.btn", { type: "button", onClick: ctx.desktopHome }, "Home") : null,
      ),
    );
    return;
  }
  await render();
}

window.StageBuilder = {
  ctx,
  controller: (action) => currentView?.controller?.(action),
  get view() {
    return currentView;
  },
  navigate,
  refresh,
  toast,
  parseRoute,
};

boot();
