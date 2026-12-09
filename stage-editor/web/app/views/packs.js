// Packs page: pack rail, the pack's stage queue, the stage select preview, and the
// Build & Play dock.

import { h, replace, icon, iconButton, plural, dataUrlFromFile, slugify } from "../dom.js";
import { toast, toastError } from "../ui/toast.js";
import { openMenu } from "../ui/menu.js";
import { openDialog, confirmDialog, promptDialog } from "../ui/dialog.js";
import { assignSlots } from "../slots.js";
import { mountBuildDock } from "./build.js";
import { stagePhoto, refreshStagePhotos, drawStageThumbnail, mountThumbnail, mountDocumentThumbnail, invalidateThumbnail } from "../thumbnail.js";
import { fromSaved } from "../stage-doc.js";
import { openHelp } from "./help.js";
import { packWrites } from "../pack-writes.js";
import { groupStageFolders } from "../stage-folders.js";

export async function mountPacks(mount, ctx, route) {
  const view = {
    destroy: null,
    onData: null,
    beforeLeave: null,
  };
  let packSlug = route.pack || "";
  let drag = null;
  let hotStage = "";
  let dock = null;
  let destroyed = false;
  let previewFolderId = "originals";
  const writes = packWrites(ctx);
  const templateDocuments = new Map();
  let showDevelopment = false;
  try { showDevelopment = localStorage.getItem("msb.showDevelopmentLibrary") === "true"; } catch {}

  function isDevelopment(entry) {
    return entry?.purpose === "test" || entry?.purpose === "reference";
  }

  const topbar = h(
    "header.topbar",
    null,
    h("div.topbar-group", null,
      ctx.desktopHome ? h("button.btn.btn-ghost", { type: "button", onClick: ctx.desktopHome }, icon("back"), "Home") : null,
      h("a.brand", { href: "#/packs" }, h("span.brand-mark", null, h("i"), h("i")), "Melee Stage Builder")),
    h("div.topbar-group.topbar-group-grow"),
    h(
      "div.topbar-group",
      null,
      ctx.data.player_setup ? h("a.btn", { href: "#/curated" }, "Sam’s mod pack") : null,
      h("button.btn.btn-ghost", { type: "button", onClick: () => openHelp("packs", Boolean(ctx.data.player_setup)) }, icon("help"), "Help"),
    ),
  );
  const rail = h("aside.column.packs-rail", { "aria-label": "Packs" });
  const main = h("section.column.packs-main");
  const dockEl = h("aside.column.build-dock", { "aria-label": "Play and export" });
  replace(mount, topbar, h("div.workspace", null, rail, main, dockEl));

  function packs() {
    return (ctx.data.packs || []).filter((pack) => showDevelopment || !isDevelopment(pack));
  }

  function currentPack() {
    const list = packs();
    if (packSlug) return list.find((pack) => pack.slug === packSlug) || null;
    return list.find((pack) => pack.managed && !isDevelopment(pack)) || list.find((pack) => !isDevelopment(pack)) || list[0] || null;
  }

  function setDevelopmentLibrary(visible) {
    showDevelopment = visible;
    try { localStorage.setItem("msb.showDevelopmentLibrary", String(visible)); } catch {}
    const requested = (ctx.data.packs || []).find((pack) => pack.slug === packSlug);
    if (!visible && isDevelopment(requested)) {
      packSlug = "";
      ctx.navigate({ view: "packs" }, { replaceState: true });
    }
    renderRail();
    renderMain();
  }

  function stageEntry(slug) {
    return (ctx.data.stages || []).find((stage) => stage.slug === slug) || null;
  }

  function packStages(pack) {
    if (!pack) return [];
    return (pack.stage_order || []).map((slug) => stageEntry(slug)).filter(Boolean);
  }

  function isOwned(pack, entry) {
    return entry.slug.startsWith(`${pack.slug}/`);
  }

  function externalStages() {
    const caps = ctx.data.capabilities || {};
    const list = caps.external_stages?.stages || caps.external_stages?.inventory || caps.external_stages || [];
    return Array.isArray(list) ? list : [];
  }

  // ---- ordered pack writes ----

  async function updateComposition(pack, patch) {
    if (destroyed || writes.locked(pack.slug)) return false;
    const snapshot = {
      stage_order: [...(pack.stage_order || [])],
      selected_stage_slugs: [...(pack.selected_stage_slugs || [])],
      launch_stage_slug: pack.launch_stage_slug || null,
      ...patch,
    };
    if (snapshot.launch_stage_slug && !snapshot.selected_stage_slugs.includes(snapshot.launch_stage_slug)) {
      snapshot.selected_stage_slugs = [...snapshot.selected_stage_slugs, snapshot.launch_stage_slug];
    }
    try {
      await writes.write(pack, "composition", snapshot, submitted => ctx.api.packs.composition({
        pack: pack.slug,
        stageOrder: submitted.stage_order,
        selectedStageSlugs: submitted.selected_stage_slugs,
        launchStageSlug: submitted.launch_stage_slug,
      }));
      return !destroyed;
    } catch (error) {
      if (!destroyed) toastError(error, "Could not update the pack");
      return false;
    }
  }

  async function mutatePack(pack, operation, { allPacks = false } = {}) {
    const slugs = allPacks ? (ctx.data.packs || []).map(item => item.slug) : pack.slug;
    return writes.run(slugs, async () => {
      const result = await operation();
      await ctx.refresh();
      return result;
    });
  }

  // ---- rail ----

  function renderRail() {
    if (destroyed) return;
    const list = packs();
    const managed = list.filter((pack) => pack.managed && !isDevelopment(pack));
    const folders = list.filter((pack) => !pack.managed && !isDevelopment(pack));
    const tests = list.filter((pack) => pack.purpose === "test");
    const references = list.filter((pack) => pack.purpose === "reference");
    const active = currentPack();
    const item = (pack) =>
      h(
        "button.pack-item",
        {
          type: "button",
          "aria-current": active && pack.slug === active.slug ? "true" : "false",
          "data-testid": `pack-${pack.slug}`,
          onClick: () => ctx.navigate({ view: "packs", pack: pack.slug }),
        },
        h(
          "span",
          null,
          h("span.pack-item-name.truncate", null, pack.name || pack.slug),
          h("span.pack-item-meta", null, " ", plural(pack.stage_order?.length ?? pack.stage_count ?? 0, "stage"), pack.managed ? ` · ${pack.build_stage_count ?? (pack.selected_stage_slugs || []).length} included` : ""),
        ),
        h("span.pack-item-count", null, pack.managed ? "" : icon("folder")),
      );
    replace(
      rail,
      h("div.column-head", null, h("h2.section-title", null, "Your packs"), h("button.btn.btn-sm", { type: "button", "data-testid": "new-pack", onClick: createPack }, icon("plus"), "New")),
      h(
        "div.column-scroll",
        null,
        managed.length
          ? h("div.pack-list", null, managed.map(item))
          : null,
        folders.length ? h("div.section-head.pad-x", { style: { marginTop: "8px" } }, h("h3.section-title.muted", null, "Loose stages")) : null,
        folders.length ? h("div.pack-list", null, folders.map(item)) : null,
        tests.length ? h("div.section-head.pad-x", null, h("h3.section-title.muted", null, "Test packs")) : null,
        tests.length ? h("div.pack-list", null, tests.map(item)) : null,
        references.length ? h("div.section-head.pad-x", null, h("h3.section-title.muted", null, "Reference stages")) : null,
        references.length ? h("div.pack-list", null, references.map(item)) : null,
      ),
      (ctx.data.packs || []).some(isDevelopment) ? h("div.library-options", null,
        h("label.check", null,
          h("input", { type: "checkbox", checked: showDevelopment, "data-testid": "show-development-library", onChange: (event) => setDevelopmentLibrary(event.target.checked) }),
          "Show development library"),
        showDevelopment ? h("p.hint", null, "Test packs and imported source stages are kept for development. They are separate from your packs.") : null) : null,
    );
  }

  async function createPack() {
    const name = await promptDialog({ kicker: "New pack", title: "Name the pack", label: "Pack name", placeholder: "Friday Night Stages", confirmLabel: "Create" });
    if (!name) return;
    try {
      const result = await ctx.api.packs.create({ name });
      await ctx.refresh();
      const slug = result?.stage_pack?.slug || result?.pack?.slug || result?.slug || slugify(name);
      toast("Pack created", { tone: "ok", detail: name });
      ctx.navigate({ view: "packs", pack: slug });
    } catch (error) {
      toastError(error, "Could not create the pack");
    }
  }

  // ---- main ----

  function renderMain() {
    if (destroyed) return;
    const pack = currentPack();
    dockEl.hidden = !pack;
    if (!pack) {
      const hidden = (ctx.data.packs || []).find((item) => item.slug === packSlug);
      replace(
        main,
        h(
          "div.empty",
          { class: "empty-library" },
          h("h1.title.title-lg", null, hidden ? hidden.name : packSlug ? "Pack not found" : "No packs yet"),
          h("p", null, hidden ? "This pack belongs to the development library. Show that library to open it." : packSlug ? "This pack may have been renamed or removed." : "Create a stage pack to play with friends or export for a console."),
          hidden ? h("button.btn.btn-primary", { type: "button", onClick: () => setDevelopmentLibrary(true) }, "Show development library") : null,
          packSlug ? h("button.btn", { type: "button", onClick: () => ctx.navigate({ view: "packs" }) }, "Back to your packs")
            : h("button.btn.btn-primary", { type: "button", onClick: createPack }, icon("plus"), "New pack"),
        ),
      );
      dock?.update(null);
      return;
    }
    const stages = packStages(pack);
    const selected = new Set(pack.selected_stage_slugs || []);
    const launch = stages.find((entry) => entry.slug === pack.launch_stage_slug) || null;
    const options = pack.package_options || {};
    const nameInput = h("input.input.input-title", {
      type: "text",
      value: pack.name || pack.slug,
      "aria-label": "Pack name",
      disabled: !pack.managed || writes.pending(pack.slug),
      "data-testid": "pack-name",
      onChange: async (event) => {
        const name = event.target.value.trim();
        if (!name || name === pack.name) {
          event.target.value = pack.name;
          return;
        }
        try {
          await writes.write(pack, "name", { name }, submitted => ctx.api.packs.rename({ pack: pack.slug, name: submitted.name }));
          if (destroyed) return;
          toast("Pack renamed", { tone: "ok" });
        } catch (error) {
          if (!destroyed) toastError(error, "Could not rename the pack");
        }
      },
      onKeydown: (event) => {
        if (event.key === "Enter") event.target.blur();
        if (event.key === "Escape") {
          event.target.value = pack.name;
          event.target.blur();
        }
      },
    });
    const header = h(
      "div.pack-header",
      null,
      h(
        "div",
        null,
        isDevelopment(pack) ? h("p.kicker", null, pack.purpose === "test" ? "Development · Test pack" : "Development · Reference stages") : null,
        nameInput,
        h(
          "div.pack-stats",
          null,
          h("span", null, h("span.num", null, stages.length), " ", stages.length === 1 ? "stage" : "stages"),
          pack.managed ? h("span", null, h("span.num", null, selected.size), " included") : null,
          pack.managed ? h("span", null, "Launches ", h("span.num", null, launch ? launch.name : "–")) : null,
        ),
      ),
      h(
        "div.row",
        null,
        pack.managed ? h("button.btn.btn-primary", { type: "button", disabled: writes.pending(pack.slug), "data-testid": "add-stage", onClick: () => openAddStage(pack) }, icon("plus"), "Add stage") : null,
        pack.managed
          ? iconButton("more", {
              title: "Pack actions",
              disabled: writes.pending(pack.slug),
              onClick: (event) =>
                openMenu(event.currentTarget, [
                  { label: "Rename", onClick: () => nameInput.focus() },
                  { label: "Duplicate pack", onClick: () => duplicatePack(pack) },
                  { sep: true },
                  { label: "Delete pack", danger: true, onClick: () => deletePack(pack) },
                ]),
            })
          : null,
      ),
    );

    const cards = stages.map((entry, index) => renderCard(pack, entry, index, selected.has(entry.slug), pack.launch_stage_slug === entry.slug));
    const queue = h(
      "div.queue",
      { "data-testid": "stage-queue" },
      cards,
    );
    const empty = !stages.length
      ? h("div.empty", null, h("p.title.title-sm", null, "This pack is empty"), h("p", null, "Add a stage from a template or an existing stage."))
      : null;

    replace(main, header, h("div.column-scroll", null, empty, queue, pack.managed ? renderSssPreview(pack, stages, selected, options) : null));
    dock?.update(pack);
  }

  function renderCard(pack, entry, index, included, isLaunch) {
    const owned = isOwned(pack, entry);
    // block_count counts compiled blocks, which already include the components
    const pieces = Math.max(entry.component_count || 0, entry.block_count || 0);
    const thumb = entry.stage_photo ? stagePhoto(entry.stage_photo) : entry.custom_icon ? h("img", { src: entry.custom_icon, alt: "" }) : mountThumbnail(h("canvas.stage-thumb-canvas", { width: 320, height: 240, "aria-hidden": "true" }), ctx.api, ctx.catalog, entry.slug, { width: 320, height: 240 });
    const card = h(
      "article.stage-card",
      {
        "data-slug": entry.slug,
        "data-excluded": pack.managed && !included ? "true" : "false",
        "data-hot": hotStage === entry.slug ? "true" : undefined,
        "data-testid": `stage-card-${entry.slug}`,
        onPointerdown: (event) => startDrag(event, pack, entry.slug),
        onDblclick: () => openStage(entry.slug),
      },
      h(
        "div.stage-thumb",
        null,
        thumb,
        h("span.stage-thumb-order", null, String(index + 1).padStart(2, "0")),
        pack.managed
          ? h(
              "button.stage-thumb-launch",
              {
                type: "button",
                disabled: writes.locked(pack.slug),
                title: isLaunch ? "Launches first" : "Launch this stage first",
                "aria-pressed": isLaunch ? "true" : "false",
                "data-testid": "launch-toggle",
                onClick: (event) => {
                  event.stopPropagation();
                  if (!isLaunch) updateComposition(pack, { launch_stage_slug: entry.slug });
                },
              },
              icon("star"),
            )
          : null,
        h(
          "div.stage-thumb-badges",
          null,
          entry.creation_available === false ? h("span.badge.badge-amber", null, "Source reference") : null,
          entry.runtime_edits ? h("span.badge.badge-cyan", null, "In-game edits") : null,
        ),
      ),
      h(
        "div.stage-card-body",
        null,
        h(
          "div.stage-card-title",
          null,
          h("button.stage-card-name", { type: "button", onClick: () => openStage(entry.slug), title: entry.name }, entry.name),
        ),
        h(
          "div.stage-card-row",
          null,
          pack.managed
            ? h(
                "button.toggle",
                {
                  type: "button",
                  disabled: writes.locked(pack.slug),
                  role: "switch",
                  "aria-checked": included ? "true" : "false",
                  "data-testid": "include-toggle",
                  onClick: () => {
                    const next = included
                      ? (pack.selected_stage_slugs || []).filter((slug) => slug !== entry.slug)
                      : [...(pack.selected_stage_slugs || []), entry.slug];
                    const patch = { selected_stage_slugs: next };
                    if (included && pack.launch_stage_slug === entry.slug) patch.launch_stage_slug = next[0] || null;
                    updateComposition(pack, patch);
                  },
                },
                icon(included ? "check" : "plus"),
                h("span", null, included ? "Included" : "Excluded"),
              )
            : h("span.badge", null, entry.base_stage || "stage"),
          h(
            "div.row",
            { style: { gap: "4px" } },
            h("span.stage-card-meta", null, plural(pieces, "piece")),
            iconButton("more", {
              title: "Stage actions",
              disabled: writes.pending(),
              small: true,
              onClick: (event) => openCardMenu(event.currentTarget, pack, entry, owned),
            }),
          ),
        ),
      ),
    );
    return card;
  }

  function openCardMenu(anchor, pack, entry, owned) {
    openMenu(anchor, [
      { label: "Open in editor", onClick: () => openStage(entry.slug), testId: "menu-open" },
      { label: "Duplicate", onClick: () => duplicateStage(pack, entry), disabled: !pack.managed },
      { label: "Rename", onClick: () => renameStage(entry) },
      { label: "Add to another pack", onClick: () => addToPack(entry) },
      { sep: true },
      { label: "Upload icon…", onClick: () => pickIcon(entry) },
      { label: "Use automatic photo", onClick: () => resetIcon(entry), disabled: !entry.stage_photo && !entry.custom_icon },
      { sep: true },
      pack.managed && !owned ? { label: "Remove from pack", onClick: () => removeFromPack(pack, entry) } : null,
      { label: "Delete stage", danger: true, onClick: () => deleteStage(entry), testId: "menu-delete" },
    ]);
  }

  function openStage(slug) {
    ctx.navigate({ view: "editor", slug, pack: currentPack()?.slug });
  }

  async function duplicateStage(pack, entry) {
    const name = await promptDialog({ kicker: "Duplicate stage", title: entry.name, label: "New name", value: `${entry.name} Copy`, confirmLabel: "Duplicate" });
    if (!name || destroyed) return;
    try {
      await mutatePack(pack, () => ctx.api.duplicateStage({ slug: entry.slug, name, pack: pack.slug }));
      if (destroyed) return;
      renderRail();
      renderMain();
      toast("Stage duplicated", { tone: "ok", detail: name });
    } catch (error) {
      if (!destroyed) toastError(error, "Could not duplicate the stage");
    }
  }

  async function renameStage(entry) {
    const name = await promptDialog({
      kicker: "Rename stage",
      title: entry.name,
      label: "Stage name",
      value: entry.name,
      confirmLabel: "Rename",
      hint: "Renaming changes the stage's identity. In-game edits saved for the old name will not apply.",
    });
    if (!name || name === entry.name) return;
    try {
      const loaded = await ctx.api.stage(entry.slug);
      const stage = { ...loaded.stage, name };
      await ctx.api.saveStage(stage, entry.relative_path);
      await ctx.refresh();
      renderRail();
      renderMain();
      toast("Stage renamed", { tone: "ok", detail: name });
    } catch (error) {
      toastError(error, "Could not rename the stage");
    }
  }

  async function addToPack(entry) {
    const targets = packs().filter((pack) => pack.managed && !(pack.stage_order || []).includes(entry.slug));
    if (!targets.length) {
      toast("Every pack already has this stage", { tone: "warn" });
      return;
    }
    const select = h("select.select", null, targets.map((pack) => h("option", { value: pack.slug }, pack.name)));
    await new Promise((resolve) => {
      openDialog({
        kicker: "Add to pack",
        title: entry.name,
        body: h("label.field", null, h("span.label", null, "Pack"), select),
        actions: [
          { label: "Cancel", ghost: true },
          {
            label: "Add",
            primary: true,
            onClick: async () => {
              const target = targets.find((pack) => pack.slug === select.value);
              if (!target) return false;
              const saved = await updateComposition(target, {
                stage_order: [...(target.stage_order || []), entry.slug],
                selected_stage_slugs: [...(target.selected_stage_slugs || []), entry.slug],
              });
              if (!saved) return false;
              toast("Added to pack", { tone: "ok", detail: target.name });
              return true;
            },
          },
        ],
        onClose: resolve,
      });
    });
  }

  async function pickIcon(entry) {
    const input = h("input", { type: "file", accept: "image/png,image/jpeg,image/webp", style: "display:none" });
    document.body.appendChild(input);
    input.addEventListener("change", async () => {
      const file = input.files?.[0];
      input.remove();
      if (!file) return;
      try {
        const dataUrl = await dataUrlFromFile(file);
        await ctx.api.setIcon(entry.slug, dataUrl);
        refreshStagePhotos();
        await ctx.refresh();
        renderMain();
        toast("Icon updated", { tone: "ok" });
      } catch (error) {
        toastError(error, "Could not set the icon");
      }
    });
    input.click();
  }

  async function resetIcon(entry) {
    try {
      await ctx.api.resetIcon(entry.slug);
      refreshStagePhotos();
      await ctx.refresh();
      renderMain();
      toast("Icon reset", { tone: "ok" });
    } catch (error) {
      toastError(error, "Could not reset the icon");
    }
  }

  function removeFromPack(pack, entry) {
    updateComposition(pack, {
      stage_order: (pack.stage_order || []).filter((slug) => slug !== entry.slug),
      selected_stage_slugs: (pack.selected_stage_slugs || []).filter((slug) => slug !== entry.slug),
      launch_stage_slug: pack.launch_stage_slug === entry.slug ? null : pack.launch_stage_slug,
    });
  }

  async function deleteStage(entry) {
    const ok = await confirmDialog({
      kicker: "Delete stage",
      title: entry.name,
      message: "This permanently deletes the saved stage JSON and its icon, and removes it from every pack.",
      confirmLabel: "Delete stage",
      tone: "red",
      danger: true,
    });
    if (!ok || destroyed) return;
    try {
      await mutatePack(null, () => ctx.api.deleteStage(entry.slug), { allPacks: true });
      if (destroyed) return;
      renderRail();
      renderMain();
      toast("Stage deleted", { tone: "ok", detail: entry.name });
    } catch (error) {
      if (!destroyed) toastError(error, "Could not delete the stage");
    }
  }

  async function duplicatePack(pack) {
    const name = await promptDialog({ kicker: "Duplicate pack", title: pack.name, label: "New pack name", value: `${pack.name} Copy`, confirmLabel: "Duplicate" });
    if (!name || destroyed) return;
    try {
      const result = await mutatePack(pack, () => ctx.api.packs.duplicate({ pack: pack.slug, name }));
      if (destroyed) return;
      const slug = result?.stage_pack?.slug || result?.pack?.slug || result?.slug;
      toast("Pack duplicated", { tone: "ok", detail: name });
      if (slug) ctx.navigate({ view: "packs", pack: slug });
      else {
        renderRail();
        renderMain();
      }
    } catch (error) {
      if (!destroyed) toastError(error, "Could not duplicate the pack");
    }
  }

  async function deletePack(pack) {
    const owned = packStages(pack).filter((entry) => isOwned(pack, entry));
    const ok = await confirmDialog({
      kicker: "Delete pack",
      title: pack.name,
      message: owned.length
        ? `This permanently deletes the pack and the ${plural(owned.length, "stage")} stored inside it. Stages from other folders are kept.`
        : "This deletes the pack. Stages from other folders are kept.",
      confirmLabel: "Delete pack",
      tone: "red",
      danger: true,
    });
    if (!ok || destroyed) return;
    try {
      await mutatePack(pack, () => ctx.api.packs.delete({ pack: pack.slug, deleteOwnedStages: owned.length > 0 }), { allPacks: true });
      if (destroyed) return;
      toast("Pack deleted", { tone: "ok", detail: pack.name });
      packSlug = "";
      ctx.navigate({ view: "packs", pack: "" }, { replaceState: true });
      renderRail();
      renderMain();
    } catch (error) {
      if (destroyed) return;
      if (error.status === 409 && error.payload?.referenced_by) {
        toast("Other packs reference stages in this pack", { tone: "warn", detail: "Remove those references first." });
      } else {
        toastError(error, "Could not delete the pack");
      }
    }
  }

  // ---- drag to reorder ----

  function startDrag(event, pack, slug) {
    if (!pack.managed || writes.locked(pack.slug) || event.button !== 0) return;
    if (event.target.closest("button, input, a, select")) return;
    const card = event.currentTarget;
    const startX = event.clientX;
    const startY = event.clientY;
    drag = { pack, slug, card, active: false, target: null, position: null };
    const onMove = (moveEvent) => {
      if (!drag) return;
      if (!drag.active) {
        if (Math.hypot(moveEvent.clientX - startX, moveEvent.clientY - startY) < 6) return;
        drag.active = true;
        card.dataset.dragging = "true";
        card.setPointerCapture?.(event.pointerId);
      }
      const under = document.elementFromPoint(moveEvent.clientX, moveEvent.clientY)?.closest?.(".stage-card");
      main.querySelectorAll(".stage-card[data-drop]").forEach((el) => delete el.dataset.drop);
      if (under && under !== card) {
        const rect = under.getBoundingClientRect();
        const position = moveEvent.clientX < rect.left + rect.width / 2 ? "before" : "after";
        under.dataset.drop = position;
        drag.target = under.dataset.slug;
        drag.position = position;
      } else {
        drag.target = null;
      }
    };
    const onUp = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
      const state = drag;
      drag = null;
      if (!state) return;
      delete card.dataset.dragging;
      main.querySelectorAll(".stage-card[data-drop]").forEach((el) => delete el.dataset.drop);
      if (!state.active || !state.target || state.target === state.slug) return;
      const order = [...(state.pack.stage_order || [])].filter((item) => item !== state.slug);
      let index = order.indexOf(state.target);
      if (index < 0) return;
      if (state.position === "after") index += 1;
      order.splice(index, 0, state.slug);
      updateComposition(state.pack, { stage_order: order });
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);
  }

  // ---- stage select preview ----

  function renderSssPreview(pack, stages, selected, options) {
    const includeOriginals = Boolean(options.include_original_tournament_stages ?? true);
    const external = externalStages();
    const exactIds = Array.isArray(options.external_stage_ids) ? options.external_stage_ids : [];
    const exactStages = exactIds.map((id) => {
      const found = external.find((stage) => (stage.id || stage.stage_id) === id);
      return { id, name: found?.name || found?.display_name || id, folder_id: found?.folder_id, folder_name: found?.folder_name };
    });
    const customStages = stages.filter((entry) => selected.has(entry.slug)).map((entry) => ({ slug: entry.slug, name: entry.name }));
    const layout = assignSlots({ customStages, exactStages, includeOriginals, capabilities: ctx.data.capabilities });
    const panel = h("div.sss-pages", { role: "tabpanel", id: "sss-folder-panel" });
    if (!layout.folders.some((folder) => folder.id === previewFolderId)) previewFolderId = layout.folders[0]?.id;
    const tabs = h("div.stage-folder-tabs", { role: "tablist", "aria-label": "Stage folders" }, layout.folders.map((folder) =>
      h("button.stage-folder-tab", {
        type: "button", role: "tab", id: `sss-folder-${folder.id}`, "aria-controls": "sss-folder-panel",
        "aria-selected": String(folder.id === previewFolderId), tabindex: folder.id === previewFolderId ? 0 : -1,
        "data-testid": `sss-folder-${folder.id}`, "data-folder-id": folder.id,
        onClick: () => selectFolder(folder.id),
        onKeydown: (event) => {
          const index = layout.folders.findIndex((item) => item.id === folder.id);
          const next = event.key === "Home" ? 0 : event.key === "End" ? layout.folders.length - 1
            : event.key === "ArrowRight" ? (index + 1) % layout.folders.length
            : event.key === "ArrowLeft" ? (index - 1 + layout.folders.length) % layout.folders.length : null;
          if (next === null) return;
          event.preventDefault();
          selectFolder(layout.folders[next].id);
          tabs.querySelector(`[data-folder-id="${layout.folders[next].id}"]`)?.focus();
        },
      }, icon("folder"), folder.name, h("span.num", null, String(folder.entries.length)))));

    function selectFolder(id) {
      previewFolderId = id;
      tabs.querySelectorAll("[role=tab]").forEach((tab) => {
        const selected = tab.dataset.folderId === id;
        tab.setAttribute("aria-selected", String(selected));
        tab.tabIndex = selected ? 0 : -1;
      });
      renderFolder();
    }

    function tileArtwork(tile) {
      if (tile.kind === "custom") {
        const entry = stageEntry(tile.key);
        if (entry?.stage_photo) return stagePhoto(entry.stage_photo);
        const custom = entry?.custom_icon;
        if (custom) return h("img", { src: custom, alt: "" });
        return mountThumbnail(h("canvas", { "aria-hidden": "true" }), ctx.api, ctx.catalog, tile.key, { width: 160, height: 120 });
      }
      const art = ctx.data.selector_art || {};
      const stock = tile.kind === "original" && !tile.key;
      const src = stock ? art.originals?.[tile.label] : art.imports?.[tile.key];
      if (src) return h("img", { src, alt: "", onError: event => event.currentTarget.remove() });
      const template = (ctx.data.templates || []).find(item => stock
        ? item.kind === "neutral" && item.base_stage === tile.id : item.source_stage_id === tile.key);
      return template ? templateThumbnail(template) : null;
    }

    function renderFolder() {
      const folder = layout.folders.find((item) => item.id === previewFolderId);
      panel.setAttribute("aria-labelledby", `sss-folder-${folder.id}`);
      const count = folder.entries.length;
      if (!count) {
        replace(panel, h("p.empty.sss-empty", null, "Saved copies and your included stages appear here."));
        return;
      }
      let columns = count <= 4 ? count : count <= 6 || count === 9 ? 3 : count <= 12 ? 4 : 6;
      let rows = 4;
      // Match the runtime's dense folder layout once the original 6×4 grid fills.
      while (columns * rows < count) {
        if (columns <= Math.floor(3 * rows / 2)) columns++;
        else rows++;
      }
      const tiles = folder.entries.map((tile) => {
        const isLaunch = tile.kind === "custom" && tile.key === pack.launch_stage_slug;
        const editability = tile.kind === "custom" ? "Editable custom stage" : tile.editable_copy ? "Duplicate to edit" : "Play only";
        return h(`div.sss-tile.sss-tile-${tile.kind}${isLaunch ? ".sss-tile-launch" : ""}`, {
          title: `${tile.label} · ${editability}${isLaunch ? " · Launches first" : ""}`,
          "data-tile-key": tile.key || undefined,
          "data-hot": tile.kind === "custom" && hotStage === tile.key ? "true" : undefined,
          onMouseenter: tile.kind === "custom" ? () => setHot(tile.key) : undefined,
          onMouseleave: tile.kind === "custom" ? () => setHot("") : undefined,
        }, tileArtwork(tile), h("span.sss-tile-name", null, tile.label),
        tile.kind === "custom" || tile.editable_copy ? h("span.sss-editability", { title: editability }, tile.kind === "custom" ? "EDIT" : "COPY") : null);
      });
      const screen = h("div.sss-screen", { style: { "--columns": columns }, dataset: { sparse: String(count <= 12) } });
      for (let i = 0; i < count; i += columns) {
        screen.append(h("div.sss-row", null, tiles.slice(i, i + columns)));
      }
      replace(panel, screen);
    }
    renderFolder();
    return h(
      "section.sss-preview",
      { "data-testid": "sss-preview" },
      h(
        "div.section-head",
        null,
        h("h3.section-title", null, "Stage select preview"),
        layout.overflow.length ? h("span.badge.badge-red", null, `${layout.overflow.length} over capacity`) : h("span.section-note", null, "Default order · saved in-game order and copies take precedence"),
      ),
      tabs,
      panel,
      h("p.section-note", null, "Random draws from enabled stages across all folders."),
    );
  }

  function setHot(slug) {
    hotStage = slug;
    main.querySelectorAll(".stage-card").forEach((card) => {
      if (card.dataset.slug === slug) card.dataset.hot = "true";
      else delete card.dataset.hot;
    });
    main.querySelectorAll(".sss-tile[data-tile-key]").forEach((tile) => {
      if (tile.dataset.tileKey === slug) tile.dataset.hot = "true";
      else delete tile.dataset.hot;
    });
  }

  // ---- add stage dialog ----

  function templateThumbnail(template) {
    if (template.stage_photo) return stagePhoto(template.stage_photo);
    const canvas = h("canvas", { width: 192, height: 144, "aria-hidden": "true" });
    const options = { width: 192, height: 144 };
    if (template.preview_layout) {
      const doc = fromSaved(template.preview_layout, { definitions: ctx.catalog.definitions });
      return drawStageThumbnail(canvas, doc, ctx.catalog, { ...options, api: ctx.api });
    }
    if (template.stage_slug) return mountThumbnail(canvas, ctx.api, ctx.catalog, template.stage_slug, options);
    if (!templateDocuments.has(template.id)) {
      const document = ctx.api.template(template.id)
        .then(({ stage }) => fromSaved(stage, { definitions: ctx.catalog.definitions }))
        .catch((error) => { templateDocuments.delete(template.id); throw error; });
      templateDocuments.set(template.id, document);
    }
    return mountDocumentThumbnail(canvas, ctx.api, ctx.catalog, templateDocuments.get(template.id), options);
  }

  function openAddStage(pack) {
    let tab = ctx.data.player_setup?.has_ingame_saves ? "native" : "templates";
    const body = h("div.stack");
    const tabs = h(
      "div.tabs",
      { role: "tablist" },
      ["templates", "existing", "native", "import"].map((id) =>
        h(
          "button.tab",
          {
            type: "button",
            role: "tab",
            "aria-selected": tab === id ? "true" : "false",
            "data-testid": `add-tab-${id}`,
            onClick: () => {
              tab = id;
              tabs.querySelectorAll(".tab").forEach((el) => (el.setAttribute("aria-selected", el.dataset.tab === id ? "true" : "false")));
              renderTab();
            },
            dataset: { tab: id },
          },
          id === "templates" ? "Templates" : id === "existing" ? "Existing stages" : id === "native" ? "In-game saves" : "Import JSON",
        ),
      ),
    );
    const content = h("div");
    body.append(tabs, content);
    let nativeListVersion = 0;
    const refreshSaves = () => { if (tab === "native") showNativeSaves(); };
    const dialog = openDialog({ kicker: pack.name, title: "Add stage", body, wide: true, testId: "add-stage-dialog",
      onClose: () => window.removeEventListener("focus", refreshSaves) });
    window.addEventListener("focus", refreshSaves);

    async function showNativeSaves() {
      const version = ++nativeListVersion;
      replace(content, h("p.section-note", null, "Reading in-game saves…"));
      try {
        const listing = await ctx.api.nativeLibrary.list();
        if (version !== nativeListVersion || tab !== "native" || destroyed || !content.isConnected) return;
        const rows = listing.stages.map((entry) => h("button.existing-item", {
          type: "button",
          onClick: async (event) => {
            const button = event.currentTarget;
            button.disabled = true;
            try {
              const { stage, icon } = await ctx.api.nativeLibrary.document(entry);
              const result = await mutatePack(pack, () => ctx.api.createStage({
                pack: pack.slug, stage, slug: slugify(stage.name), icon,
              }));
              if (destroyed) return;
              dialog.close();
              const slug = result.stage.slug;
              const refreshed = packs().find((item) => item.slug === pack.slug);
              if (refreshed && !refreshed.selected_stage_slugs.includes(slug)) {
                await updateComposition(refreshed, { selected_stage_slugs: [...refreshed.selected_stage_slugs, slug] });
              }
              if (ctx.data.player_setup) {
                setHot(slug);
                toast(`Added ${stage.name} to ${pack.name}`, { tone: "ok" });
              } else {
                ctx.navigate({ view: "editor", slug, pack: pack.slug });
              }
            } catch (error) {
              toastError(error, "Could not open the saved stage");
            } finally {
              button.disabled = false;
            }
          },
        }, ctx.data.player_setup ? stagePhoto(entry.stage_photo) : mountDocumentThumbnail(h("canvas", { "aria-hidden": "true" }), ctx.api, ctx.catalog,
          ctx.api.nativeLibrary.document(entry).then(({ stage }) => fromSaved(stage, { definitions: ctx.catalog.definitions })), { width: 96, height: 72 }),
          h("span", null, h("span.stage-card-name", null, entry.name || `Stage ${entry.id}`),
          h("span.stage-card-meta", null, entry.store === "session" ? "Friend session" : "My save")), icon("chevronRight")));
        replace(content, ...listing.warnings.map((text) => h("p.section-note", null, text)),
          rows.length ? h("div.existing-list", null, ...rows) : h("p.empty", null, "Stages saved with a controller will appear here."));
      } catch (error) {
        if (tab === "native" && !destroyed) replace(content, h("p.section-note", null, error.message));
      }
    }

    function renderTab() {
      if (tab === "native") {
        showNativeSaves();
      } else if (tab === "templates") {
        const templates = ctx.data.templates || [];
        const folders = groupStageFolders(templates.map((template) => ({ ...template,
          folder_id: template.folder_id || (template.kind === "neutral" ? "originals" : "imported"),
        })), { capabilities: ctx.data.capabilities });
        replace(
          content,
          templates.some((template) => template.kind === "imported")
            ? h("p.template-scope-note", { "data-testid": "template-scope-note" }, "Imported templates are static layouts. Original motion and hazards are not included.")
            : null,
          templates.length
            ? h(
                "div.template-folders",
                null,
                folders.map((folder) => h("section.template-folder", { "data-testid": `template-folder-${folder.id}` },
                  h("h3.stage-folder-heading", null, icon("folder"), folder.name, h("span.num.faint", null, String(folder.entries.length))),
                  h("div.template-grid", null, folder.entries.map((template) =>
                  h(
                    "button.template-card",
                    { type: "button", "data-testid": `template-${template.id}`, onClick: () => createFromTemplate(pack, template, dialog) },
                    templateThumbnail(template),
                    h("span.template-card-name", null, template.name),
                    template.kind === "imported" ? h("span.template-card-status", { "data-testid": "template-review-status" }, "Contact tested · Static layout") : null,
                  ),
                )))),
              )
            : h("div.empty", null, "No templates are available."),
        );
      } else if (tab === "existing") {
        const inPack = new Set(pack.stage_order || []);
        const candidates = (ctx.data.stages || []).filter((entry) => !inPack.has(entry.slug) && entry.creation_available !== false && (showDevelopment || !isDevelopment(entry)));
        replace(
          content,
          candidates.length
            ? h(
                "div.existing-list",
                null,
                candidates.map((entry) =>
                  h(
                    "button.existing-item",
                    {
                      type: "button",
                      onClick: async () => {
                        dialog.close();
                        const saved = await updateComposition(pack, {
                          stage_order: [...(pack.stage_order || []), entry.slug],
                          selected_stage_slugs: [...(pack.selected_stage_slugs || []), entry.slug],
                        });
                        if (!saved) return;
                        toast("Stage added", { tone: "ok", detail: entry.name });
                      },
                    },
                    entry.stage_photo ? stagePhoto(entry.stage_photo) : entry.custom_icon ? h("img", { src: entry.custom_icon, alt: "" }) : mountThumbnail(h("canvas", { "aria-hidden": "true" }), ctx.api, ctx.catalog, entry.slug, { width: 96, height: 72 }),
                    h("span", null, h("span.stage-card-name", null, entry.name), h("span.stage-card-meta", null, " ", entry.folder || "")),
                    h("span.badge", null, entry.base_stage || ""),
                  ),
                ),
              )
            : h("div.empty", null, "No other stages are available in this library."),
        );
      } else {
        const input = h("input", { type: "file", accept: "application/json,.json", style: "display:none" });
        const zone = h(
          "div.dropzone",
          {
            onDragover: (event) => {
              event.preventDefault();
              zone.dataset.active = "true";
            },
            onDragleave: () => delete zone.dataset.active,
            onDrop: (event) => {
              event.preventDefault();
              delete zone.dataset.active;
              const file = event.dataTransfer?.files?.[0];
              if (file) importFile(pack, file, dialog);
            },
          },
          icon("folder"),
          h("p", null, "Drop a stage JSON here, or"),
          h("button.btn", { type: "button", onClick: () => input.click() }, "Choose file"),
          input,
        );
        input.addEventListener("change", () => {
          const file = input.files?.[0];
          if (file) importFile(pack, file, dialog);
        });
        replace(content, zone);
      }
    }
    renderTab();
  }

  async function createFromTemplate(pack, template, dialog) {
    const name = await promptDialog({
      kicker: `From ${template.name}`,
      title: "Name the new stage",
      label: "Stage name",
      value: `${template.name} New`,
      confirmLabel: "Create stage",
      hint: "The name is shown on the stage select screen (letters, numbers, and spaces).",
    });
    if (!name || destroyed) return;
    try {
      const fetched = await ctx.api.template(template.id);
      if (destroyed) return;
      const stage = { ...fetched.stage, name };
      delete stage.id;
      const result = await mutatePack(pack, () => ctx.api.createStage({ pack: pack.slug, stage, slug: slugify(name), sourceSlug: template.stage_slug || undefined }));
      dialog.close();
      if (destroyed) return;
      const slug = result?.stage?.slug || result?.slug;
      if (slug) {
        const freshPack = packs().find((item) => item.slug === pack.slug);
        if (freshPack && !(freshPack.selected_stage_slugs || []).includes(slug)) {
          if (!await updateComposition(freshPack, { selected_stage_slugs: [...(freshPack.selected_stage_slugs || []), slug] })) return;
        }
        toast("Stage created", { tone: "ok", detail: name });
        ctx.navigate({ view: "editor", slug, pack: pack.slug });
      } else {
        renderRail();
        renderMain();
      }
    } catch (error) {
      if (!destroyed) toastError(error, "Could not create the stage");
    }
  }

  async function importFile(pack, file, dialog) {
    let stage;
    try {
      stage = JSON.parse(await file.text());
    } catch {
      toast("That file is not valid JSON", { tone: "error" });
      return;
    }
    const name = await promptDialog({ kicker: "Import stage", title: file.name, label: "Stage name", value: stage.name || file.name.replace(/\.json$/i, ""), confirmLabel: "Import" });
    if (!name || destroyed) return;
    try {
      const result = await mutatePack(pack, () => ctx.api.createStage({ pack: pack.slug, stage: { ...stage, name }, slug: slugify(name) }));
      dialog.close();
      if (destroyed) return;
      const slug = result?.stage?.slug || result?.slug;
      if (slug) {
        const freshPack = packs().find((item) => item.slug === pack.slug);
        if (freshPack && !(freshPack.selected_stage_slugs || []).includes(slug)) {
          if (!await updateComposition(freshPack, { selected_stage_slugs: [...(freshPack.selected_stage_slugs || []), slug] })) return;
        }
        toast("Stage imported", { tone: "ok", detail: name });
        ctx.navigate({ view: "editor", slug, pack: pack.slug });
      }
    } catch (error) {
      if (!destroyed) toastError(error, "Could not import the stage");
    }
  }

  // ---- mount ----

  writes.restore();
  dock = mountBuildDock(dockEl, ctx, { onPackWrite: () => { renderRail(); renderMain(); } });
  renderRail();
  renderMain();
  mount.dataset.ready = "true";

  view.onData = () => {
    writes.restore();
    for (const entry of ctx.data.stages || []) invalidateThumbnail(entry.slug);
    renderRail();
    renderMain();
  };
  view.destroy = () => {
    destroyed = true;
    dock?.destroy?.();
  };
  return view;
}
