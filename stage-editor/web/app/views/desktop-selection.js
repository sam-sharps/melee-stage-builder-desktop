// A selection is a list of references. Exporting or activating it never moves
// the underlying stage files, which continue to live in their own folders.
import { h, icon, iconButton, plural, replace, slugify } from "../dom.js";
import { openDialog, promptDialog, confirmDialog } from "../ui/dialog.js";
import { toast } from "../ui/toast.js";
import { capacity, ORIGINAL_TILES } from "../slots.js";
import { stagePhoto } from "../thumbnail.js";
import { groupStageFolders } from "../stage-folders.js";
import { buildOptionsFromPack, createJobPanel, externalStageList, OPTION_FIELDS, runBuildJob } from "./build.js";

const PREFIX = "iso_selection_";

export function folderName(pack) {
  return pack.slug === "sam_test" && pack.name === "Sam Test" ? "Starter stages" : pack.name;
}

export function isSelection(pack, documents) {
  return pack.managed && pack.slug.startsWith(PREFIX) && !documents.some((entry) => entry.slug.startsWith(pack.slug + "/"));
}

export function selectionFromPack(pack) {
  const options = buildOptionsFromPack(pack?.package_options || { include_original_tournament_stages: false });
  const stages = (pack?.stage_order || []).filter((slug) => pack.selected_stage_slugs.includes(slug));
  return { stages, options, launch: pack?.launch_stage_slug };
}

export function selectionSize({ stages, options }, capabilities) {
  const exactStageIds = options.external_stage_ids;
  const includeOriginals = options.include_original_tournament_stages;
  const cap = capacity({ exactStageIds, exactCount: exactStageIds.length, includeOriginals, capabilities });
  const count = stages.length + exactStageIds.length + (includeOriginals ? ORIGINAL_TILES.length : 0);
  return { count, over: Math.max(0, stages.length + exactStageIds.length + cap.reserved - cap.total) };
}

export function mountSelection({ ctx, actions, body, footer, signal, documents, folders, run }, view) {
  const iso = view === "iso";
  const data = ctx.data;
  const { api, desktopState: state } = ctx;
  const onDisc = externalStageList(data.capabilities);
  const library = new Map(documents().map((item) => [item.slug, item]));
  const packs = () => ctx.data.packs.filter((item) => item.managed && !["test", "reference"].includes(item.purpose));
  const presets = () => packs().filter((pack) => isSelection(pack, ctx.data.stages));
  const rail = h("nav.desk-rail", { "aria-label": "Choose stages from" });
  const heading = h("h1");
  const search = h("input", { type: "search", placeholder: "Search stages", "aria-label": "Search stages", onInput: renderList });
  const list = h("div.desk-list");
  const queue = h("div.desk-queue");
  const primary = h("button.btn.btn-primary", { type: "button", "data-testid": iso ? "build-iso" : "build-native",
    onClick: () => build(iso ? "build" : "build-native") }, icon(iso ? "card" : "play"), iso ? "Build console ISO" : "Use for play & netplay");
  const summary = h("div.desk-selected");
  const options = h("button.btn", { type: "button", onClick: showOptions }, "Settings");
  const group = h("div.desk-tools", null, heading, h("label.desk-search", null, icon("search"), search));
  const side = h("aside.desk-sidebar", null, h("div.desk-tools", null, h("h2", null, "Selected"),
    h("button.btn.btn-ghost", { type: "button", onClick: clear }, "Clear")), queue);
  const panel = createJobPanel();
  let folder = "all";
  let selection = state.selection ??= selectionFromPack(null);
  const launched = () => selection.stages.includes(selection.launch) ? selection.launch : selection.stages[0] || null;
  const groups = [
    { id: "all", name: "My stages", entries: [...library.values()] },
    ...folders().map((folder) => ({ id: "folder:" + folder.slug, name: folder.name,
      entries: [...library.values()].filter((doc) => doc.slug.split("/")[0] === folder.slug) })),
    { id: "originals", name: "Melee", entries: ORIGINAL_TILES },
    ...groupStageFolders(onDisc, { capabilities: data.capabilities }),
  ];
  replace(actions, h("button.btn", { type: "button", onClick: load }, "Load selection"),
    h("button.btn", { type: "button", onClick: save }, "Save selection"));
  replace(body, rail, h("section.desk-main", null, group, list), side);
  replace(footer, summary, iso ? null : h("button.btn.btn-ghost", {
    type: "button", onClick: () => build("build-curated"),
  }, "Use Sam’s pack"), options, primary);

  function choose(id) {
    folder = id;
    search.value = "";
    list.scrollTop = 0;
    render();
    list.querySelector("button")?.focus({ preventScroll: true });
  }
  function render() {
    selection.stages = selection.stages.filter((slug) => library.has(slug));
    replace(rail, groups.map((item) => [
      item.id === "originals" ? h("div.desk-group", null, "Original stages") : null,
      h("div.desk-folder-row", { dataset: { selected: item.id === folder } },
        h("button.desk-folder", { type: "button", "aria-current": String(item.id === folder), onClick: () => choose(item.id) },
          icon(item.id === "all" ? "stages" : "folder"), h("span", null, item.name), h("small", null, item.entries.length))),
    ]));
    renderList();
    renderQueue();
  }

  function renderList() {
    const current = groups.find((item) => item.id === folder);
    heading.textContent = current.name;
    const query = search.value.trim().toLocaleLowerCase();
    const candidates = current.entries.filter((item) => item.name.toLocaleLowerCase().includes(query));
    const originals = folder === "originals";
    const all = candidates.every((item) => contains(item));
    const batch = h("button.btn.btn-ghost", { type: "button", onClick: () => {
      for (const item of candidates) toggle(item, !all);
      renderList();
      renderQueue();
      list.querySelector("button")?.focus();
    } }, all ? "Remove all" : "Add all");
    const cards = candidates.map((entry) => {
      const image = entry.slug ? stagePhoto(entry.stage_photo || entry.custom_icon)
        : h("img", { alt: "", loading: "lazy", src: originals ? data.selector_art.originals[entry.name] : data.selector_art.imports[entry.id] });
      return h("button.desk-card", {
        type: "button", "aria-pressed": String(contains(entry)), "data-testid": "select-stage",
        "data-slug": entry.slug || entry.id,
        onClick: (event) => {
          toggle(entry, !contains(entry));
          renderQueue();
          if (originals) {
            list.querySelectorAll(".desk-card").forEach((card) => card.setAttribute("aria-pressed", String(contains(entry))));
          } else event.currentTarget.setAttribute("aria-pressed", String(contains(entry)));
          batch.textContent = candidates.every((item) => contains(item)) ? "Remove all" : "Add all";
        },
      }, image, h("span.desk-name", null, entry.name), h("span.desk-tick", null, icon("check")));
    });
    replace(list, cards.length ? [
      h("div.desk-subtitle", null, originals ? "Added together" : plural(cards.length, "stage"), originals ? null : batch),
      h("div.desk-grid", null, cards),
    ] : h("div.desk-empty", null, query ? "No matching stages" : "This folder is empty"));
  }

  function contains(entry) {
    if (entry.slug) return selection.stages.includes(entry.slug);
    if (folder === "originals") return selection.options.include_original_tournament_stages;
    return selection.options.external_stage_ids.includes(entry.id);
  }
  function toggle(entry, included) {
    if (folder === "originals") {
      selection.options.include_original_tournament_stages = included;
      return;
    }
    const items = entry.slug ? selection.stages : selection.options.external_stage_ids;
    const key = entry.slug || entry.id;
    if (included && !items.includes(key)) items.push(key);
    if (!included && items.includes(key)) items.splice(items.indexOf(key), 1);
  }
  function renderQueue() {
    const { count, over } = selectionSize(selection, data.capabilities);
    const { options, stages } = selection;
    const imported = options.external_stage_ids;
    const focusIndex = [...queue.querySelectorAll("button")].indexOf(document.activeElement);
    function row(title, items, index) {
      const move = (by) => {
        const [slug] = items.splice(index, 1);
        items.splice(index + by, 0, slug);
        renderQueue();
        queue.querySelectorAll(".desk-chosen")[items === stages ? index + by : stages.length + index + by]?.querySelector("button:not(:disabled)")?.focus();
      };
      return h("div.desk-chosen", null, h("span", { title }, title),
        items ? iconButton("up", { title: "Move up", disabled: !index, onClick: () => move(-1) }) : null,
        items ? iconButton("down", { title: "Move down", disabled: index === items.length - 1, onClick: () => move(1) }) : null,
        iconButton("close", { title: "Remove " + title, onClick: () => {
          if (items) items.splice(index, 1);
          else options.include_original_tournament_stages = false;
          renderList();
          renderQueue();
        } }));
    }
    replace(queue, !count ? h("p.muted", null, "No stages yet") : null,
      stages.map((slug, index) => row(library.get(slug)?.name || slug, stages, index)),
      imported.map((id, index) => row(onDisc.find((item) => item.id === id)?.name || id, imported, index)),
      options.include_original_tournament_stages ? row("Melee originals (6)") : null);
    if (focusIndex >= 0) {
      const buttons = [...queue.querySelectorAll("button:not(:disabled)")];
      (buttons[Math.min(focusIndex, buttons.length - 1)] || list.querySelector("button"))?.focus();
    }
    replace(summary, h("strong", null, plural(count, "stage") + " selected"),
      over ? h("span.red", null, "Remove " + plural(over, "stage") + " to fit.") : null);
    primary.disabled = !count || over > 0;
  }

  function clear() {
    selection.stages = [];
    selection.options.include_original_tournament_stages = false;
    selection.options.external_stage_ids = [];
    render();
  }
  function load() {
    const choices = [...presets(), ...packs().filter((item) => !presets().includes(item))];
    const dialog = openDialog({
      title: "Load selection", body: h("div.stack", null, choices.length ? choices.map((pack) => {
        const saved = isSelection(pack, ctx.data.stages);
        const candidate = selectionFromPack(pack);
        return h("div.desk-preset", null, h("button.btn", { type: "button", onClick: () => {
          state.selection = selection = candidate;
          dialog.close();
          render();
        } }, icon(saved ? "card" : "folder"), folderName(pack), h("span.muted", null, plural(selectionSize(candidate, data.capabilities).count, "stage"))),
        saved ? iconButton("trash", { title: "Delete " + pack.name, onClick: async () => {
          if (!await confirmDialog({ title: "Delete selection?", message: "The stages stay in your library.", danger: true, confirmLabel: "Delete" })) return;
          dialog.close();
          await run("Deleting selection…", async () => { await api.packs.delete({ pack: pack.slug }); await ctx.refresh(); });
        } }) : null);
      }) : h("p.muted", null, "Saved selections and existing packs will appear here.")),
    });
  }
  async function save() {
    const name = await promptDialog({ title: "Save selection", label: "Selection name", value: "Selection " + (presets().length + 1) });
    if (!name) return;
    await run("Saving selection…", async () => {
      const { pack } = await api.packs.create({ name, slug: PREFIX + (slugify(name) || "1") });
      try {
        await api.packs.composition({ pack: pack.slug, stageOrder: selection.stages, selectedStageSlugs: selection.stages, launchStageSlug: launched() });
        await api.packs.packageOptions({ pack: pack.slug, options: selection.options });
      } catch (error) {
        await api.packs.delete({ pack: pack.slug });
        throw error;
      }
      await ctx.refresh();
      toast("Selection saved", { tone: "ok", detail: name });
    });
  }
  function showOptions() {
    const draft = structuredClone(selection.options);
    const flags = OPTION_FIELDS.filter((field) => field.key !== "include_original_tournament_stages");
    const number = (name, key, min) => h("label.field", null, h("span.label", null, name), h("input.input", {
      type: "number", min, max: 99, value: draft[key],
      onChange: (event) => { draft[key] = Math.max(min, Math.min(99, Math.round(Number(event.target.value)))); },
    }));
    openDialog({ title: iso ? "Console settings" : "Match settings", body: h("div.stack", null,
      flags.map(({ label, key }) => h("label.check", null, h("input", { type: "checkbox",
        checked: draft[key], onChange: (event) => { draft[key] = event.target.checked; } }), label)),
      h("div.row", null, number("Stocks", "tournament_stocks", 1), number("Minutes", "tournament_timer_minutes", 0))),
      actions: [{ label: "Cancel" }, { label: "Apply", primary: true, onClick: () => { selection.options = draft; } }] });
  }
  async function build(kind) {
    if (panel.running) return;
    const builtIn = kind === "build-curated";
    const title = iso ? "Console ISO" : "Play & netplay";
    const dialog = openDialog({ title, body: panel.el, onClose: () => {
      if (panel.running) toast("Your selection is still being prepared");
    } });
    const final = await run("Preparing stages…", () => runBuildJob(ctx, panel, {
      kind, title, stages: builtIn ? [] : selection.stages,
      launchStageSlug: builtIn ? undefined : launched(),
      options: builtIn ? undefined : selection.options,
      contentProfile: builtIn ? undefined : "curated",
    }));
    if (signal.aborted) return;
    if (!final) dialog.close();
    else if (!dialog.el.open) openDialog({ title, body: panel.el });
    panel.el.querySelector("a[download]")?.focus();
  }
  render();
  return {
    render,
    destroy: () => panel.destroy(),
    back() {
      if (!search.value) return false;
      search.value = "";
      renderList();
      return true;
    },
  };
}
