// The installed app has one editor. This view owns the stage library, and
// hands a saved document to the renderer for either editing or playtesting.
import { h, icon, iconButton, plural, replace, slugify, dataUrlFromFile } from "../dom.js";
import { followJob } from "../api.js";
import { desktopControls } from "../desktop-controls.js";
import { stagePhoto, invalidateStagePhotos } from "../thumbnail.js";
import { confirmDialog, openDialog, promptDialog } from "../ui/dialog.js";
import { openMenu, closeMenu, isMenuOpen } from "../ui/menu.js";
import { toast, toastError } from "../ui/toast.js";
import { groupStageFolders } from "../stage-folders.js";
import { mountSelection, isSelection, folderName } from "./desktop-selection.js";

const visible = (item) => !["test", "reference"].includes(item.purpose);
const owner = (entry) => entry.slug.split("/")[0];
const matches = (entry, query) => entry.name.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase());

// Restoring by slug keeps the same document selected even after a rename.
// Retain the player's search and folder whenever that stage is still visible.
export function restoreStage(state, stage) {
  if (!stage) return;
  state.slug = stage.slug;
  state.target = owner(stage);
  if (state.folder !== "all") state.folder = "folder:" + state.target;
  if (!matches(stage, state.query)) state.query = "";
}

function showControls() {
  const rows = [
    ["Choose a stage", "Arrow keys", "Stick / D-pad"],
    ["Edit stage", "Double-click / Enter", "A"],
    ["Play stage", "F2", "A on Play"],
    ["Stage actions", "Right-click", "A on Actions"],
    ["Delete stage", "Delete", "A on Actions"],
    ["Search stages", "Ctrl / ⌘ F", "A on search"],
    ["Next or previous control", "Tab / Shift+Tab", "R / L"],
    ["Back", "Esc", "B"],
  ];
  openDialog({ title: "Controls", body: h("table.desk-controls", null,
    h("thead", null, h("tr", null, ["Action", "Keyboard & mouse", "Controller"].map((heading) => h("th", null, heading)))),
    h("tbody", null, rows.map((row) => h("tr", null, row.map((value) => h("td", null, value)))))),
    actions: [{ label: "Done", primary: true, autofocus: true }] });
}

export function suggestedName(name, entries) {
  const names = new Set(entries.map((item) => item.name.toLocaleLowerCase()));
  let number = 1;
  while (names.has((name + " " + number).toLocaleLowerCase())) number++;
  return name + " " + number;
}

// Where the stages went, and what did not go. results: what sending each of them returned.
export function sentMessage(results, opens) {
  const sent = results.filter((stage) => stage.music_missing);
  const full = results.filter((stage) => stage.full).length;
  return {
    title: !sent.length ? "Not sent" : sent.length === 1 ? sent[0].name + " is in Melee Unlocked" : plural(sent.length, "stage") + " sent to Melee Unlocked",
    lines: [
      !sent.length ? "" : opens ? "Always open Melee Unlocked from here. Then pick Custom stage on its stage select." : "Pick Custom stage on its stage select.",
      full ? "Melee Unlocked holds 32 stages." + (results.length > 1 ? " " + full + (full === 1 ? " was" : " were") + " not sent." : "") : "",
      ...sent.filter((stage) => stage.music_missing.length).map((stage) =>
        "Music missing from " + stage.name + ": " + stage.music_missing.join(", ") + "."),
      ...results.filter((stage) => stage.error).map((stage) => stage.name + ": " + stage.error),
    ].filter(Boolean),
  };
}

// What the player has to settle before a stage can be sent or the game opened, and what to try again with.
export function sendQuestion({ code, message }, options = {}) {
  if (code === "melee_unlocked_not_found") return { title: message, confirm: "Choose it…", options: { choose: true } };
  if (code === "melee_unlocked_is_open") return { title: message, confirm: "Try again", options };
  if (code !== "melee_unlocked_needs_patch") return null;
  const confirm = message.split(" ")[0];
  return { title: message, confirm, options: { patch: true },
    text: confirm === "Add" ? "Needed to play your stages. Online, your friend needs it too." : "" };
}

// What the switch for stage support says under it, and the label of a button that turns it on again.
export function supportMessage({ found, on, problem, opponents }) {
  if (!found) return { lines: ["It was not found on this computer."] };
  if (problem) return { lines: [problem], retry: problem.startsWith("Close") ? "Try again" : "" };
  if (!on) return { lines: ["Turn it on to play your stages and your friends' stages there."] };
  if (!opponents) return { lines: ["Your friends' stages are off in Melee Unlocked."], retry: "Turn them on" };
  return { lines: ["Your stages and your friends' stages work there."] };
}

function filePicker(accept, receive) {
  const input = h("input", { type: "file", accept, onChange: async () => {
    if (input.files.length) {
      try { await receive(input.files[0]); } catch (error) { toastError(error); }
    }
  } });
  input.click();
}

function stageNameDialog({ title, value, folders, selected, confirm }) {
  const name = h("input.input", { type: "text", value, "aria-label": "Stage name", "data-testid": "prompt-input" });
  const folder = h("select.input", { "aria-label": "Folder" }, folders.map((item) =>
    h("option", { value: item.slug, selected: item.slug === selected }, item.name)));
  if (!folders.length) folder.append(h("option", { value: "" }, "My stages"));
  const error = h("p.red", { role: "alert" });
  return new Promise((resolve) => {
    function submit() {
      const text = name.value.trim();
      if (!text) {
        error.textContent = "Enter a stage name.";
        name.focus();
        return false;
      }
      dialog.close({ name: text, folder: folder.value });
    }
    const dialog = openDialog({
      title,
      body: h("form.stack", { onSubmit: (event) => { event.preventDefault(); submit(); } },
        h("label.field", null, h("span.label", null, "Stage name"), name),
        h("label.field", null, h("span.label", null, "Folder"), folder), error),
      actions: [{ label: "Cancel", ghost: true }, { label: confirm, primary: true,
        testId: "prompt-confirm", onClick: submit, autofocus: true }],
      onClose: resolve,
    });
    if (!document.documentElement.dataset.pad) {
      name.focus();
      name.select();
    }
  });
}

export function mountDesktop(mount, ctx, route, signal) {
  document.documentElement.classList.add("desktop");
  const state = ctx.desktopState ??= { folder: "all", slug: "", query: "", scroll: 0 };
  if (route.slug) Object.assign(state, { slug: route.slug, folder: "all", query: "", scroll: 0 });
  const selecting = route.view !== "library";
  const top = h("header.desk-top");
  const body = h("div.desk-body");
  const footer = h("footer.desk-footer");
  const note = h("span");
  const stop = h("button.btn", { type: "button", onClick: () => { stop.disabled = true; cancel(); } }, "Cancel");
  const banner = h("div.desk-busy", { role: "status", hidden: true }, h("span.spin"), note, stop);
  replace(mount, top, body, footer, banner);
  let busy = false;
  let working = null;
  let page;
  let cancel = null;
  function setBusy(message, onCancel = null) {
    busy = Boolean(message);
    if (busy && !top.inert) working = document.activeElement;
    top.inert = body.inert = footer.inert = busy;
    banner.hidden = !busy;
    note.textContent = message;
    stop.hidden = !onCancel;
    if (onCancel && onCancel !== cancel) {
      stop.disabled = false;
      stop.focus();
    }
    cancel = onCancel;
    if (busy) return;
    // Work must not cost a controller its place on the page.
    if (mount.contains(working) && (document.activeElement ?? document.body) === document.body) working.focus({ preventScroll: true });
    working = null;
    page?.afterBusy?.();
  }
  async function run(label, action) {
    if (busy || signal.aborted) return;
    setBusy(label);
    try { return await action(); }
    catch (error) { if (!signal.aborted) toastError(error); }
    finally { setBusy(""); }
  }

  function documents() {
    return ctx.data.stages.filter((item) => visible(item) && item.creation_available !== false);
  }
  function folders() {
    return ctx.data.packs.filter((pack) => visible(pack) && !isSelection(pack, ctx.data.stages))
      .map((pack) => ({ ...pack, name: folderName(pack) }));
  }

  function switchTo(view) {
    if (view !== route.view) ctx.navigate({ view });
  }
  const tabs = ["library", "play", "iso"].map((view) => h("button.desk-tab", {
    type: "button", "aria-current": route.view === view ? "page" : undefined,
    "data-testid": view === "library" ? "stage-library" : view === "play" ? "play-selection" : "console-iso",
    onClick: () => switchTo(view),
  }, view === "library" ? "Stage library" : view === "play" ? "Stage select" : "Console ISO"));
  const actions = h("div.desk-actions");
  const { api } = ctx;
  const unlocked = ctx.data.melee_unlocked;
  replace(top, h("button.btn.btn-ghost", { type: "button", onClick: ctx.desktopHome }, icon("back"), "Home"),
    h("nav.desk-tabs", { "aria-label": "Stages" }, tabs), actions,
    unlocked ? h("button.btn.btn-ghost", { type: "button", "data-testid": "melee-unlocked",
      onClick: () => (unlocked === "open" ? openUnlocked() : unlockedSupport()) }, unlocked === "open" ? "Open Melee Unlocked" : "Melee Unlocked") : null,
    h("button.btn.btn-ghost.desk-help", { type: "button", title: "Controls", "aria-label": "Controls", onClick: showControls },
      icon("help"), h("span", null, "Controls")));

  function ask({ title, text, confirm, options }, retry) {
    openDialog({ title, body: text ? h("p.body", null, text) : null, actions: [{ label: "Cancel", ghost: true },
      { label: confirm, primary: true, autofocus: true, testId: "dialog-confirm", onClick: () => { retry(options); } }] });
  }

  async function openUnlocked(options) {
    let question = null;
    const result = await run("Opening Melee Unlocked…", async () => {
      try { return await api.openUnlocked(options); }
      catch (error) { question = sendQuestion(error, options) || { title: "Melee Unlocked did not open", text: error.message, confirm: "Try again" }; }
    });
    if (signal.aborted) return;
    if (question) ask(question, openUnlocked);
    else if (result && !result.cancelled && !result.supported) {
      openDialog({ title: "Melee Unlocked opened without your stages", body: h("p.body", null,
        "Stage support is not ready for this version of it yet. Look for an update of Melee Stage Builder."), actions: [{ label: "Done", primary: true, autofocus: true }] });
    }
  }

  // Windows: stage support is files in the game's folder, so it can be switched.
  async function unlockedSupport(options = {}) {
    let question = null;
    const label = options.on === undefined ? "Looking for Melee Unlocked…" : options.on ? "Turning on stage support…" : "Turning off stage support…";
    const state = await run(label, async () => {
      try { return await api.unlockedSupport(options); }
      catch (error) {
        question = sendQuestion(error, options);
        if (!question) throw error;
      }
    });
    if (signal.aborted) return;
    if (question) return ask(question, unlockedSupport);
    if (!state) return options.on === undefined ? undefined : unlockedSupport();
    if (!state.cancelled) showSupport(state);
  }

  function showSupport(state) {
    const again = (options) => { dialog.close(); unlockedSupport(options); };
    const { lines, retry } = supportMessage(state);
    const dialog = openDialog({ title: "Melee Unlocked", body: h("div.stack", null,
      state.found ? h("button.toggle", { type: "button", role: "switch", "aria-checked": String(state.on), autofocus: true,
        "data-testid": "stage-support", onClick: () => again({ on: !state.on }) },
      "Stage support", h("span.toggle-value", null, state.on ? "On" : "Off")) : null,
      lines.map((line) => h("p.body", null, line)),
      retry ? h("button.btn", { type: "button", onClick: () => again({ on: true }) }, retry) : null,
      state.found ? h("p.faint.mono", null, state.folder) : null),
    actions: [{ label: state.found ? "Change folder…" : "Choose it…", left: state.found, primary: !state.found, autofocus: !state.found,
      onClick: () => { unlockedSupport({ choose: true }); } }, state.found ? { label: "Done", primary: true } : null].filter(Boolean) });
  }

  function back() {
    if (cancel) stop.click();
    if (busy) return;
    if (page.back?.()) return;
    if (selecting) switchTo("library");
    else ctx.desktopHome();
  }
  const controls = desktopControls(mount, { back, signal });
  const surface = { ctx, actions, body, footer, signal, documents, folders, setBusy, run, ask, openUnlocked };
  let resuming = false;

  async function syncEditor() {
    if (resuming) return;
    resuming = true;
    try {
      invalidateStagePhotos();
      await ctx.refresh();
    } catch (error) { toastError(error); }
    finally { resuming = false; }
  }

  // Bootstrap collects a draft once, including after an interrupted game.
  // Apply it before rendering the grid, and report it even on an ISO startup.
  function update() {
    const result = ctx.data.editor_result;
    const previous = state.lastResult;
    const report = result && result !== previous &&
      (resuming || !result.error || result.error !== previous?.error || result.slug !== previous?.slug);
    state.lastResult = result;
    const slug = (report || resuming) && (result?.slug || state.openedSlug);
    const stage = slug && documents().find((entry) => entry.slug === slug);
    if (stage) restoreStage(state, stage);
    if (resuming) state.openedSlug = "";
    if (page) page.render();
    else page = selecting ? mountSelection(surface, route.view) : mountLibrary(surface);
    if (stage) page.focusCard?.();
    if (report && result.error) {
      openDialog({ title: "Stage editor", body: h("p", null, result.error),
        actions: [{ label: "Retry", primary: true, onClick: syncEditor }, { label: "Close" }] });
    } else if (report && result.saved) {
      toast(result.message || (resuming ? "Stage saved" : "Recovered " + (stage?.name || "stage")), { tone: "ok" });
    }
  }
  window.addEventListener("stage-builder-resumed", syncEditor, { signal });
  update();
  mount.dataset.ready = "true";
  return {
    controller: (action) => { if (!busy || cancel) controls(action); },
    beforeLeave: () => !busy,
    onData: update,
    destroy() {
      closeMenu();
      page.destroy?.();
    },
  };
}

function mountLibrary({ ctx, actions, body, footer, signal, documents, folders, setBusy, run, ask, openUnlocked }) {
  const state = ctx.desktopState;
  const { api } = ctx;
  const rail = h("nav.desk-rail", { "aria-label": "Folders" });
  const heading = h("h1");
  const search = h("input", { type: "search", placeholder: "Search stages", "aria-label": "Search stages",
    value: state.query, onInput: () => { state.query = search.value; renderGrid(true); } });
  const list = h("div.desk-list", { onScroll: () => { state.scroll = list.scrollTop; } });
  const main = h("section.desk-main", null, h("div.desk-tools", null,
    heading, h("label.desk-search", null, icon("search"), search)), list);
  replace(body, rail, main);
  const newStage = h("button.btn.btn-primary", { type: "button", "data-testid": "add-stage",
    onClick: () => chooseFolder("templates", true) }, icon("plus"), "New stage");
  replace(actions, h("button.btn.btn-ghost", { type: "button", onClick: importStage }, "Import"), newStage);

  let entries = [];
  let saves = [];
  let active;
  let openingCopy;
  let pendingFocus = false;
  const writable = () => folders().filter((folder) => folder.managed);
  const packFor = (entry) => folders().find((item) => item.slug === owner(entry));

  async function start(entry, mode = "edit") {
    if (entry.template || entry.store) return makeCopy(entry, true);
    await run(mode === "edit" ? "Opening " + entry.name + "…" : "Starting " + entry.name + "…", async () => {
      state.openedSlug = entry.slug;
      const job = await api.jobs.start({
        kind: "test-stage", editor_mode: mode, desktop_view: ctx.desktopView,
        stages: [entry.slug], test_options: ctx.data.capabilities.test_stage?.defaults,
      });
      const result = await followJob(job.job_id || job.id, null, { interval: 180, signal });
      if (result.status === "failed") throw new Error(result.error || "Could not open this stage.");
    });
  }

  async function makeCopy(entry, open = false) {
    const name = entry.file ? entry.name : suggestedName(entry.name, documents());
    const preferred = state.target || (entry.slug ? owner(entry) : "");
    const result = await stageNameDialog({
      title: entry.file ? "Import stage" : open ? "New stage" : "Duplicate stage",
      value: name, selected: preferred, folders: writable(), confirm: open ? "Create and edit" : "Save copy",
    });
    if (!result?.name || signal.aborted) return;
    const created = await run("Saving stage…", async () => {
      const pack = result.folder || (await api.packs.create({ name: "My stages" })).pack.slug;
      let saved;
      if (entry.template || entry.store || entry.file) {
        const source = entry.file ? { stage: entry.file } : entry.store
          ? await api.nativeLibrary.document(entry) : await api.template(entry.id);
        const stage = { ...source.stage, name: result.name };
        delete stage.id;
        saved = await api.createStage({ pack, stage, slug: slugify(stage.name), sourceSlug: entry.stage_slug, icon: source.icon });
      } else {
        saved = await api.duplicateStage({ slug: entry.slug, pack, name: result.name });
      }
      // Until the first edit, the copy looks exactly like its source. Requesting
      // a fresh render here would race the editor to compile the same new stage.
      if (open) openingCopy = { slug: saved.stage.slug, photo: entry.stage_photo || entry.custom_icon };
      try { await reveal(saved.stage, pack); }
      finally { openingCopy = null; }
      return saved.stage;
    });
    if (created && open) await start(created);
  }

  async function reveal(stage, pack) {
    Object.assign(state, { folder: "folder:" + pack, target: pack, slug: stage.slug, query: "" });
    search.value = "";
    await ctx.refresh();
    focusCard();
  }
  function focusCard() {
    pendingFocus = body.inert;
    if (pendingFocus) return;
    const card = list.querySelector("[data-active=true]");
    card?.focus({ preventScroll: true });
    card?.scrollIntoView({ block: "nearest" });
  }
  function chooseFolder(slug, focus = false) {
    if (slug.startsWith("folder:")) state.target = slug.slice(7);
    Object.assign(state, { folder: slug, slug: "", query: "", scroll: 0 });
    search.value = "";
    render();
    if (focus) focusCard();
    else rail.querySelector("[aria-current=true]")?.focus({ preventScroll: true });
  }

  async function newFolder() {
    const name = await promptDialog({ title: "New folder", label: "Folder name",
      value: suggestedName("Folder", folders()), confirmLabel: "Create" });
    if (!name) return;
    return run("Creating folder…", async () => {
      const { pack } = await api.packs.create({ name, slug: "folder_" + (slugify(name) || "1") });
      await ctx.refresh();
      chooseFolder("folder:" + pack.slug);
      return pack.slug;
    });
  }

  async function renameFolder(pack) {
    const name = await promptDialog({ title: "Rename folder", label: "Folder name", value: pack.name });
    if (!name || name === pack.name) return;
    await run("Renaming…", async () => { await api.packs.rename({ pack: pack.slug, name }); await ctx.refresh(); });
  }
  async function removeFolder(pack) {
    const count = documents().filter((item) => owner(item) === pack.slug).length;
    const ok = await confirmDialog({ title: "Delete " + pack.name + "?", danger: true, confirmLabel: "Delete",
      message: count ? "This deletes the folder and " + plural(count, "stage") + " inside it, also from saved selections." : "This deletes the empty folder." });
    if (!ok) return;
    await run("Deleting folder…", async () => {
      await api.packs.delete({ pack: pack.slug, deleteOwnedStages: Boolean(count) });
      state.folder = "all";
      await ctx.refresh();
    });
  }

  async function move(entry) {
    const targets = writable().filter((pack) => pack.slug !== owner(entry));
    const target = await new Promise((resolve) => {
      const dialog = openDialog({ title: "Move " + entry.name + " to", onClose: resolve,
        body: h("div.stack", null, targets.map((item) => h("button.btn", { type: "button", onClick: () => dialog.close(item.slug) }, icon("folder"), item.name)),
          h("button.btn", { type: "button", onClick: () => dialog.close("+") }, icon("plus"), "New folder")) });
    });
    if (!target) return;
    const pack = target === "+" ? await newFolder() : target;
    if (!pack) return;
    await run("Moving stage…", async () => {
      const { stage } = await api.moveStage(entry.slug, pack);
      if (state.selection) {
        state.selection.stages = state.selection.stages.map((slug) => slug === entry.slug ? stage.slug : slug);
        if (state.selection.launch === entry.slug) state.selection.launch = stage.slug;
      }
      await reveal(stage, pack);
    });
  }
  async function rename(entry) {
    const name = await promptDialog({ title: "Rename stage", label: "Stage name", value: entry.name });
    if (!name || name === entry.name) return;
    await run("Renaming…", async () => {
      const { stage } = await api.stage(entry.slug);
      await api.saveStage({ ...stage, name }, entry.relative_path);
      restoreStage(state, { slug: entry.slug, name });
      await ctx.refresh();
      focusCard();
    });
  }
  async function remove(entry) {
    if (!await confirmDialog({ title: "Delete " + entry.name + "?", message: "This removes the stage from the library and any saved selections.", confirmLabel: "Delete", danger: true })) return;
    await run("Deleting stage…", async () => {
      const shown = entries.filter((item) => matches(item, state.query));
      const at = shown.indexOf(entry);
      const next = shown[at + 1] || shown[at - 1];
      await api.deleteStage(entry.slug);
      if (next) state.slug = next.slug;
      await ctx.refresh();
      focusCard();
    });
  }

  // One at a time, so that the player sees how far it is and what is sent stays sent.
  async function sendToUnlocked(stages, options) {
    const results = [];
    let question = null;
    let stopped = false;
    const cancel = stages.length > 1 ? () => { stopped = true; } : null;
    await run("Sending " + stages[0].name + "…", async () => {
      for (const [index, entry] of stages.entries()) {
        if (stopped || signal.aborted) return;
        if (cancel) setBusy("Sending " + (index + 1) + " of " + stages.length + "…", cancel);
        try {
          const result = await api.sendToUnlocked(entry.slug, index ? {} : options);
          if (result.cancelled) return;
          results.push({ ...result, name: entry.name });
        } catch (error) {
          question = sendQuestion(error, options);
          if (question) return;
          if (!index) throw error;
          results.push({ name: entry.name, error: error.message });
          return;
        }
      }
    });
    if (signal.aborted) return;
    if (question) ask(question, (again) => sendToUnlocked(stages.slice(results.length), again));
    else if (results.length) showSent(results);
  }

  function showSent(results) {
    const opens = ctx.data.melee_unlocked === "open" && results.some((stage) => stage.music_missing);
    const { title, lines } = sentMessage(results, opens);
    if (lines.length < 2 && !opens && results.every((stage) => stage.music_missing)) return toast(title, { detail: lines[0], tone: "ok", timeout: 5000 });
    openDialog({ title, body: h("div.stack", null, lines.map((line) => h("p", null, line))), actions: [
      results.some((stage) => stage.full) ? { label: "Open stage folder", left: true, onClick: () => { run("Opening folder…", api.showUnlockedFolder); } } : null,
      { label: "Done", primary: !opens, autofocus: !opens },
      opens ? { label: "Open Melee Unlocked", primary: true, autofocus: true, onClick: () => { openUnlocked(); } } : null].filter(Boolean) });
  }

  function stageMenu(anchor, entry) {
    openMenu(anchor, [
      { label: "Rename…", onClick: () => rename(entry) },
      { label: "Duplicate…", onClick: () => makeCopy(entry) },
      { label: "Move to…", onClick: () => move(entry) },
      { sep: true },
      { label: "Send to Melee Unlocked", testId: "send-unlocked", onClick: () => sendToUnlocked([entry]) },
      { sep: true },
      { label: "Choose photo…", onClick: () => filePicker("image/png,image/jpeg,image/webp", async (file) => {
        await api.setIcon(entry.slug, await dataUrlFromFile(file));
        invalidateStagePhotos();
        await ctx.refresh();
      }) },
      { label: "Use automatic photo", onClick: () => run("Restoring photo…", async () => {
        await api.resetIcon(entry.slug);
        invalidateStagePhotos();
        await ctx.refresh();
      }) },
      { sep: true }, { label: "Delete stage…", danger: true, onClick: () => remove(entry) },
    ], { align: "end" });
  }

  function importStage() {
    filePicker("application/json,.json", async (file) => {
      let stage = null;
      try { stage = JSON.parse(await file.text()); } catch { /* reported below */ }
      if (!stage || typeof stage !== "object" || Array.isArray(stage)) throw new Error(file.name + " is not a stage from Melee Stage Builder.");
      await makeCopy({ name: stage.name || file.name.replace(/\.json$/i, ""), file: stage });
    });
  }

  function folderRow(id, name, count, symbol, pack) {
    const selected = state.folder === id;
    const select = h("button.desk-folder", { type: "button", title: name, "aria-current": String(selected),
      onClick: () => chooseFolder(id, true) }, icon(symbol), h("span", null, name), h("small", null, String(count)));
    const more = pack?.managed && iconButton("more", { title: pack.name + " folder actions", onClick: (event) =>
      openMenu(event.currentTarget, [
        { label: "Rename folder…", onClick: () => renameFolder(pack) },
        count ? { label: "Send to Melee Unlocked", onClick: () => sendToUnlocked(documents().filter((item) => owner(item) === pack.slug)) } : null,
        { label: "Delete folder…", danger: true, onClick: () => removeFolder(pack) },
      ]) });
    return h("div.desk-folder-row", { dataset: { selected } }, select, more);
  }

  function render() {
    const focused = list.contains(document.activeElement);
    search.value = state.query;
    const docs = documents();
    const templates = ctx.data.templates.map((item) => ({ ...item, key: "template:" + item.id, template: true }));
    const groups = groupStageFolders(templates, { capabilities: ctx.data.capabilities });
    const folder = folders().find((item) => "folder:" + item.slug === state.folder);
    const group = groups.find((item) => "base:" + item.id === state.folder);
    if (!folder && !group && !["all", "templates", "saves"].includes(state.folder)) state.folder = "all";
    const create = iconButton("plus", { title: "New folder", onClick: newFolder });
    replace(rail, folderRow("all", "My stages", docs.length, "stages"),
      saves.length ? folderRow("saves", "Previous saves", saves.length, "card") : null,
      h("div.desk-group", null, "Folders", create),
      folders().map((item) => folderRow("folder:" + item.slug, item.name, docs.filter((doc) => owner(doc) === item.slug).length, "folder", item)),
      h("div.desk-group", null, "Templates"),
      folderRow("templates", "All templates", templates.length, "pieces"),
      groups.map((item) => folderRow("base:" + item.id, item.id === "originals" ? "Melee" : item.name, item.entries.length, "folder")));
    heading.textContent = folder?.name || (group?.id === "originals" ? "Melee" : group?.name) || (state.folder === "templates" ? "Choose a template" : state.folder === "saves" ? "Previous saves" : "My stages");
    entries = folder ? docs.filter((item) => owner(item) === folder.slug) : group ? group.entries :
      state.folder === "templates" ? templates : state.folder === "saves" ? saves : docs;
    renderGrid(false);
    if (focused) focusCard();
  }

  function renderGrid(reset) {
    const filter = state.query.trim();
    const results = entries.filter((item) => matches(item, filter));
    const match = results.find((entry) => (entry.key || entry.slug) === state.slug) || results[0];
    const cards = results.map((entry) => {
      const key = entry.key || entry.slug;
      const card = h("button.desk-card", { type: "button", title: entry.name,
        "data-testid": entry.template ? "template-" + entry.id : "library-card",
        dataset: { slug: key, openStage: true },
        onFocus: () => select(entry, card), onClick: () => select(entry, card),
        onDblclick: () => start(entry),
        onKeydown: (event) => { if (event.key === "Enter") { event.preventDefault(); start(entry); } },
        onContextmenu: (event) => {
          event.preventDefault();
          select(entry, card);
          if (entry.slug) stageMenu({ x: event.clientX, y: event.clientY }, entry);
        },
      }, stagePhoto(openingCopy && openingCopy.slug === entry.slug ? openingCopy.photo : entry.stage_photo || entry.custom_icon),
      h("span.desk-name", null, entry.name));
      card.addEventListener("open-stage", () => start(entry));
      return card;
    });
    const empty = filter ? "No matching stages" : "No stages in this folder";
    const scroll = reset ? 0 : state.scroll;
    replace(list, cards.length ? h("div.desk-grid", null, cards) : h("div.desk-empty", null,
      h("h2", null, empty),
      h("button.btn", { type: "button", onClick: () => chooseFolder(filter ? state.folder : "templates", true) },
        filter ? "Clear search" : "Choose a template")));
    list.scrollTop = scroll;
    select(match, cards[results.indexOf(match)]);
  }

  function select(entry, card) {
    list.querySelector("[data-active=true]")?.removeAttribute("data-active");
    list.querySelector("[aria-pressed=true]")?.setAttribute("aria-pressed", "false");
    active = entry;
    if (!entry) { replace(footer); return; }
    state.slug = entry.key || entry.slug;
    card.dataset.active = "true";
    card.setAttribute("aria-pressed", "true");
    const writable = entry.slug && !entry.store;
    const source = entry.template ? (entry.kind === "imported" ? "Static layout" : entry.folder_id === "originals" ? "Melee" : entry.folder_name) :
      entry.store ? "Copy into your library" : packFor(entry)?.name;
    const action = entry.template ? "Create and edit" : entry.store ? "Copy and edit" : "Edit";
    replace(footer, h("div.desk-selected", null, h("strong", null, entry.name), h("span", null, source)),
      h("span.desk-pad-hints", null, "A  Open    B  Back    L / R  Navigate"),
      writable ? h("button.btn.btn-ghost", { type: "button", "aria-label": "Stage actions", onClick: (event) => stageMenu(event.currentTarget, entry) }, "Actions", icon("chevronDown")) : null,
      writable ? h("button.btn", { type: "button", "data-testid": "test-stage", onClick: () => start(entry, "play") }, icon("play"), "Play") : null,
      h("button.btn.btn-primary", { type: "button", "data-testid": "edit-stage", onClick: () => start(entry) }, action));
  }

  window.addEventListener("keydown", (event) => {
    if (event.defaultPrevented || isMenuOpen() || document.querySelector("dialog[open]")) return;
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "f") {
      event.preventDefault();
      search.focus();
      search.select();
    } else if (event.target === search && event.key === "Enter") {
      event.preventDefault();
      focusCard();
    } else if (active && (event.target === document.body || event.target.closest(".desk-card"))) {
      if (event.key === "Enter") start(active);
      if (event.key === "F2" && active.slug) start(active, "play");
      if ((event.key === "Delete" || event.key === "Backspace") && active.slug) remove(active);
    }
  }, { signal });

  render();
  if (ctx.data.player_setup?.has_ingame_saves) {
    api.nativeLibrary.list().then((result) => {
      if (signal.aborted) return;
      saves = result.stages.map((entry) => ({ ...entry, name: entry.name || "Unnamed stage", key: entry.store + ":" + entry.id }));
      if (result.warnings?.length) toast("Some saved stages could not be read", { detail: result.warnings[0], tone: "warn" });
      render();
    }).catch((error) => { if (!signal.aborted) toastError(error); });
  }
  return {
    render,
    focusCard,
    afterBusy() { if (pendingFocus) focusCard(); },
    back() {
      if (!state.query && state.folder === "all") return false;
      chooseFolder(state.query ? state.folder : "all", true);
      return true;
    },
  };
}
