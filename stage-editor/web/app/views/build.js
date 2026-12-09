// Build & Play: pack ISO options, capacity, and build/launch jobs with a live log.
// The same job panel is reused by the editor's Play action.

import { h, replace, icon, fmt } from "../dom.js";
import { toast, toastError } from "../ui/toast.js";
import { followJob } from "../api.js";
import { capacity as slotCapacity, ORIGINAL_TILES } from "../slots.js";
import { packWrites } from "../pack-writes.js";
import { groupStageFolders, selectFolderStages } from "../stage-folders.js";

export const OPTION_FIELDS = [
  { key: "ucf", label: "UCF", kind: "bool", default: true },
  { key: "unlock_all_characters", label: "Unlock characters", kind: "bool", default: true },
  { key: "unlock_all_trophies", label: "Unlock trophies", kind: "bool", default: true },
  { key: "boot_to_vs_css", label: "Boot to VS select", kind: "bool", default: true },
  { key: "disable_items", label: "Start items off", kind: "bool", default: true },
  { key: "disable_rumble", label: "Rumble off", kind: "bool", default: true },
  { key: "include_original_tournament_stages", label: "Original neutral stages", kind: "bool", default: true },
];

export const LAUNCH_FIELDS = [{ key: "play_with_sound", label: "Dolphin sound", kind: "bool", default: false }];

const NON_BUILD_OPTION_KEYS = new Set(["play_with_sound", "autostart_single_stage_preview"]);

export function buildOptionsFromPack(options = {}) {
  const result = {};
  for (const field of OPTION_FIELDS) {
    result[field.key] = options[field.key] === undefined ? field.default : Boolean(options[field.key]);
  }
  result.tournament_stocks = Number.isFinite(Number(options.tournament_stocks)) ? Number(options.tournament_stocks) : 4;
  result.tournament_timer_minutes = Number.isFinite(Number(options.tournament_timer_minutes)) ? Number(options.tournament_timer_minutes) : 8;
  result.external_stage_ids = Array.isArray(options.external_stage_ids) ? [...options.external_stage_ids] : [];
  result.external_stage_music = options.external_stage_music && typeof options.external_stage_music === "object" ? { ...options.external_stage_music } : {};
  for (const [key, value] of Object.entries(options)) {
    if (!(key in result) && !NON_BUILD_OPTION_KEYS.has(key)) result[key] = value;
  }
  return result;
}

export function launchOptionsFromPack(options = {}, capabilities = {}) {
  if (capabilities.desktop_launch?.preserves_profile) return {};
  return { play_with_sound: Boolean(options.play_with_sound) };
}

export function externalStageList(capabilities = {}) {
  const raw = capabilities.external_stages;
  const list = Array.isArray(raw) ? raw : Array.isArray(raw?.stages) ? raw.stages : Array.isArray(raw?.inventory) ? raw.inventory : [];
  const editable = new Set(capabilities.package?.external_hidden_template_ids || []);
  return list
    .map((entry) => ({
      id: entry.id || entry.stage_id || entry.external_stage_id || "",
      name: entry.name || entry.display_name || entry.title || entry.id || "",
      project: entry.project || entry.source_project || "",
      folder_id: entry.folder_id || "imported",
      folder_name: entry.folder_name || "Other imports",
      editable_copy: editable.has(entry.id || entry.stage_id || entry.external_stage_id),
    }))
    .filter((entry) => entry.id);
}

// ---- job panel ----

export function createJobPanel({ compact = false } = {}) {
  const el = h("div.job", { "data-testid": "job-panel" });
  let job = null;
  let lines = [];
  let timer = 0;
  let startedAt = 0;
  let kind = "";
  let title = "";
  let observer = null;
  let destroyed = false;
  const log = h("div.log", { "data-testid": "job-log" });
  const logSummary = h("summary.label", { style: { cursor: "pointer" } });
  const logDetails = h("details", null, logSummary, log);
  let renderedLines = 0;

  function stopFollowing() {
    observer?.abort();
    observer = null;
    clearInterval(timer);
    timer = 0;
  }

  function clearLog() {
    lines = [];
    renderedLines = 0;
    replace(log);
    logDetails.open = !window.StageBuilder?.ctx?.data?.player_setup;
  }

  function render() {
    if (!job) {
      replace(el);
      return;
    }
    const running = job.status === "queued" || job.status === "running";
    const elapsed = job.elapsed_seconds ?? (startedAt ? (Date.now() - startedAt) / 1000 : 0);
    const phase = running ? job.phase || job.status : job.status === "done" ? "done" : "failed";
    const result = job.result || {};
    const isoPath = result.iso_path || result.output_iso_file || "";
    const sha1 = result.iso_sha1 || result.sha1 || result.output_iso_sha1 || "";
    const stageCount = result.selectable_stage_count ?? result.stage_count;
    const scrollTop = log.scrollTop;
    const atBottom = log.scrollHeight - log.clientHeight - scrollTop <= 2;
    for (; renderedLines < lines.length; renderedLines++) {
      const line = lines[renderedLines];
      log.appendChild(h(`div${/error|failed|traceback/i.test(line) ? ".log-line-error" : ""}`, null, line));
    }
    logSummary.textContent = `Log (${lines.length})`;
    replace(
      el,
      h(
        "div.job-head",
        null,
        h(
          "span.job-phase",
          null,
          running ? h("span.spin") : job.status === "done" ? h("span.dot.dot-green") : h("span.dot.dot-red"),
          h("span", null, title || (kind === "build-and-launch" ? "Build & launch" : "Build ISO")),
          h("span.muted", null, "·"),
          h("span.cyan", { "data-testid": "job-phase" }, String(phase).replace(/_/g, " ")),
        ),
        h("span.num.muted", null, `${fmt(elapsed, 0)}s`),
      ),
      running ? h("div.meter.meter-amber", null, h("span", { style: { width: "100%", opacity: 0.5 } })) : null,
      job.status === "failed"
        ? h("div.job-result.job-result-failed", null, h("strong", null, "Build failed"), h("span.num", null, job.error || "Unknown error"))
        : null,
      job.status === "done"
        ? h(
            "div.job-result",
            { "data-testid": "job-result" },
            h("strong", null, ["build-native", "build-curated"].includes(kind) ? "Pack ready in native game" : kind === "test-stage" ? "Test Stage launched" : kind === "build-and-launch" ? "Built and launched" : "ISO ready"),
            result.message && !result.console_iso_url ? h("span", null, result.message) : null,
            isoPath && !result.console_iso_url && !["build-native", "build-curated", "test-stage"].includes(kind) ? h("span.num", null, isoPath) : null,
            sha1 && kind !== "test-stage" ? h("span.num", null, `SHA-1 ${sha1}`) : null,
            h(
              "div.row",
              null,
              result.console_iso_url ? h("a.btn.btn-primary", { href: result.console_iso_url, download: "Melee Stage Builder.iso" }, "Save console ISO…") : null,
              isoPath && kind !== "test-stage" ? h("button.btn.btn-sm", { type: "button", onClick: () => reveal(isoPath) }, icon("reveal"), "Show in folder") : null,
              stageCount !== undefined ? h("span.muted", null, `${stageCount} stage${stageCount === 1 ? "" : "s"}`) : null,
            ),
          )
        : null,
      compact && !running && !lines.length ? null : logDetails,
    );
    log.scrollTop = atBottom ? log.scrollHeight : scrollTop;
  }

  async function reveal(path) {
    try {
      await window.StageBuilder.ctx.api.reveal(path);
    } catch (error) {
      toastError(error, "Could not reveal the file");
    }
  }

  return {
    el,
    get running() {
      return Boolean(!destroyed && job && (job.status === "queued" || job.status === "running"));
    },
    get job() {
      return job;
    },
    async follow(jobId, { kind: jobKind = "build", title: jobTitle = "", onFinish = null } = {}) {
      if (destroyed) return null;
      stopFollowing();
      const current = new AbortController();
      observer = current;
      const isCurrent = () => observer === current && !current.signal.aborted;
      kind = jobKind;
      title = jobTitle;
      clearLog();
      startedAt = Date.now();
      job = { id: jobId, status: "queued", phase: "queued" };
      render();
      timer = setInterval(() => {
        if (isCurrent() && job && (job.status === "queued" || job.status === "running")) render();
      }, 1000);
      try {
        const final = await followJob(jobId, (snapshot) => {
          if (!isCurrent()) return;
          job = snapshot;
          if (Array.isArray(snapshot.lines) && snapshot.lines.length) lines = lines.concat(snapshot.lines);
          render();
        }, { signal: current.signal });
        if (!isCurrent()) return null;
        job = final;
      } catch (error) {
        if (!isCurrent()) return null;
        job = { ...(job || {}), status: "failed", error: error.message };
      }
      clearInterval(timer);
      timer = 0;
      observer = null;
      render();
      const final = job;
      onFinish?.(final);
      return final;
    },
    reset() {
      stopFollowing();
      job = null;
      clearLog();
      render();
    },
    destroy() {
      destroyed = true;
      stopFollowing();
    },
  };
}

// Starts a build job and follows it in the given panel. Returns the final job.
export async function runBuildJob(ctx, panel, { kind, stages, launchStageSlug, options, launchOptions, testOptions, contentProfile, title }) {
  const payload = {
    kind,
    stages,
    launch_stage_slug: launchStageSlug,
    options,
    content_profile: contentProfile,
    launch_options: launchOptions,
    test_options: testOptions,
    desktop_view: kind === "test-stage" && ctx.desktopHome ? ctx.desktopView : undefined,
    reveal: false,
  };
  let started;
  try {
    started = await ctx.api.jobs.start(payload);
  } catch (error) {
    toastError(error, "Could not start the build");
    return null;
  }
  const jobId = started.job_id || started.id;
  try {
    sessionStorage.setItem("msb.lastJob", JSON.stringify({ id: jobId, kind, title }));
  } catch {
    // ignore storage failures
  }
  const final = await panel.follow(jobId, {
    kind,
    title,
    onFinish: (job) => {
      if (job.status === "done") toast(kind === "test-stage" ? "Stage test started" : kind === "build-and-launch" ? "Built and launched in Dolphin" : kind === "build" ? "Console ISO ready" : "Pack selected for play", { tone: "ok" });
      else toast("Build failed", { tone: "error", detail: job.error || "" , timeout: 8000 });
    },
  });
  return final;
}

export function mountCurated(mount, ctx) {
  const panel = createJobPanel();
  const status = h("p.curated-status");
  const button = h("button.btn.btn-primary", { type: "button", "data-testid": "build-curated", onClick: build }, "Use Sam’s pack for play");
  const refresh = h("button.btn", { type: "button", onClick: () => ctx.refresh().catch(error => toastError(error)) }, "Check again");
  function render() {
    const setup = ctx.data.player_setup;
    const ready = setup?.recipe && setup?.assets;
    status.textContent = !setup ? "Open Game setup in the native app and choose your Melee disc."
      : !setup.recipe ? "This app is missing its stage pack recipe."
      : !setup.assets ? "Open a complete asset pack or finish Get assets in the native app."
      : "Your pack is ready to use for local play and netplay.";
    button.disabled = !ready || panel.running;
    refresh.hidden = ready && setup.complete !== false;
  }
  async function build() {
    button.disabled = true;
    try { await runBuildJob(ctx, panel, { kind: "build-curated", stages: [], title: "Sam’s mod pack" }); }
    finally { render(); }
  }
  replace(mount, h("header.topbar", null, h("a.btn.btn-ghost", { href: "#/packs" }, icon("back"), "Stage library")),
    h("section.column-scroll", null, h("section.curated-overview", null, h("h1.title.title-lg", null, "Sam’s mod pack"),
      h("p", null, "Custom stages, costumes and music for local play and netplay."), status, h("div.row", null, button, refresh), panel.el)));
  render();
  return { destroy: () => panel.destroy(), onData: render };
}

// ---- the dock ----

export function mountBuildDock(container, ctx, { onPackWrite } = {}) {
  let pack = null;
  let destroyed = false;
  const writes = packWrites(ctx);
  const panel = createJobPanel();
  const reconnect = new AbortController();
  const openFolders = new Set();
  let skinHelpOpen = false;
  const body = h("div.column-scroll");
  replace(container, h("div.column-head", null, h("h2.section-title", null, ctx.data.player_setup ? "Play & export" : "Build & play")), body);

  async function saveOptions(patch) {
    if (!pack || destroyed || writes.locked(pack.slug)) return;
    const target = pack;
    try {
      await writes.write(target, "options", {
        package_options: { ...(target.package_options || {}), ...patch },
      }, snapshot => ctx.api.packs.packageOptions({ pack: target.slug, options: snapshot.package_options }));
    } catch (error) {
      if (!destroyed) toastError(error, "Could not save the ISO settings");
    }
  }

  function buildState() {
    const options = pack?.package_options || {};
    const selected = pack?.selected_stage_slugs || [];
    const order = pack?.stage_order || [];
    const stages = order.filter((slug) => selected.includes(slug));
    const includeOriginals = Boolean(options.include_original_tournament_stages ?? true);
    const exact = Array.isArray(options.external_stage_ids) ? options.external_stage_ids : [];
    const cap = slotCapacity({ includeOriginals, exactCount: exact.length, exactStageIds: exact, capabilities: ctx.data.capabilities });
    const reasons = [];
    if (!pack?.managed) reasons.push("Folders cannot build. Create a pack and add these stages.");
    if (!stages.length && !includeOriginals && !exact.length) {
      reasons.push("Include at least one stage to build this pack.");
    }
    if (stages.length > cap.available) reasons.push(`Over capacity by ${stages.length - cap.available}.`);
    const launchStage = stages.includes(pack?.launch_stage_slug) ? pack.launch_stage_slug : stages[0] || null;
    return { stages, launchStage, cap, reasons, options };
  }

  async function start(kind) {
    const state = buildState();
    if (destroyed || state.reasons.length || panel.running || writes.pending(pack?.slug)) return;
    await runBuildJob(ctx, panel, {
      kind,
      stages: state.stages,
      launchStageSlug: state.launchStage,
      contentProfile: ctx.data.player_setup ? "curated" : undefined,
      options: buildOptionsFromPack(state.options),
      launchOptions: launchOptionsFromPack(state.options, ctx.data.capabilities),
      title: kind === "build" ? `Export ${pack.name}` : pack.name,
    });
  }

  function renderFolders(state, options, locked) {
    const selected = new Set(options.external_stage_ids);
    const custom = state.stages.map((slug) => ({
      id: slug, folder_id: "custom", name: ctx.data.stages?.find((stage) => stage.slug === slug)?.name || slug,
    }));
    const groups = groupStageFolders([
      ...ORIGINAL_TILES.map((stage) => ({ ...stage, folder_id: "originals" })),
      ...custom,
      ...(custom.length ? [] : [{ folder_id: "custom", placeholder: true }]),
      ...externalStageList(ctx.data.capabilities),
    ], { capabilities: ctx.data.capabilities });
    return h("div.stage-folders", { "data-testid": "build-stage-folders" }, groups.map((folder) => {
      const stages = folder.entries.filter((stage) => !stage.placeholder);
      const isOriginal = folder.id === "originals";
      const isCustom = folder.id === "custom";
      const count = isOriginal ? (options.include_original_tournament_stages ? stages.length : 0)
        : isCustom ? stages.length : stages.filter((stage) => selected.has(stage.id)).length;
      const details = h("details.stage-folder", {
        open: openFolders.has(folder.id), "data-testid": `build-folder-${folder.id}`,
        onToggle: (event) => {
          if (event.currentTarget.open) openFolders.add(folder.id);
          else openFolders.delete(folder.id);
        },
      }, h("summary.stage-folder-head", null,
        icon("folder"), h("span", null, folder.name),
        h("span.stage-folder-count.num", null, isCustom ? String(count) : `${count} / ${stages.length}`)),
      h("div.stage-folder-body", null,
        isCustom ? h("p.section-note", null, "Stages included from this pack. Add or edit them in the stage list.")
          : h("label.check.stage-folder-all", null,
            h("input", {
              type: "checkbox", checked: count === stages.length, indeterminate: count > 0 && count < stages.length,
              disabled: !pack.managed || locked, "data-testid": `include-folder-${folder.id}`,
              ...(isOriginal ? { "data-option": "include_original_tournament_stages" } : {}),
              onChange: (event) => saveOptions(isOriginal
                ? { include_original_tournament_stages: event.target.checked }
                : { external_stage_ids: selectFolderStages(options.external_stage_ids, stages, event.target.checked) }),
            }), isOriginal ? "Include original neutrals" : "Include all"),
        h("div.exact-list", null, stages.map((stage) => isCustom || isOriginal
          ? h("span.stage-folder-stage", null, h("span", null, stage.name),
            isCustom || stage.editable_copy ? h("span.editability-badge", { title: isCustom ? "Edit this custom stage" : "Duplicate this stage in-game to edit its copy" }, isCustom ? "Editable" : "Editable copy") : null)
          : h("label.check", null,
            h("input", {
              type: "checkbox", checked: selected.has(stage.id), disabled: !pack.managed || locked,
              "data-stage-id": stage.id,
              onChange: (event) => saveOptions({ external_stage_ids: selectFolderStages(options.external_stage_ids, [stage], event.target.checked) }),
            }), h("span", null, stage.name), stage.editable_copy
              ? h("span.editability-badge", { title: "Duplicate this stage in-game to edit its copy", "data-testid": "editable-copy-badge" }, "Editable copy") : null)))));
      return details;
    }));
  }

  function render() {
    if (destroyed) return;
    if (!pack) {
      replace(body, h("div.empty", null, "Select a pack to build."));
      return;
    }
    const state = buildState();
    const options = buildOptionsFromPack(state.options);
    const launch = launchOptionsFromPack(state.options, ctx.data.capabilities);
    const used = state.stages.length;
    const locked = writes.locked(pack.slug);
    const disabled = state.reasons.length > 0 || panel.running || !pack.managed || writes.pending(pack.slug);
    replace(
      body,
      h("div.section", null,
        h(
          ctx.data.player_setup ? "div.build-actions.desktop-pack-actions" : "div.build-actions",
          null,
          h("button.btn.btn-primary", { type: "button", disabled, "data-testid": "build-native", onClick: () => start("build-native") }, icon("play"), ctx.data.player_setup ? "Use for play & netplay" : "Use in native game"),
          h("button.btn", { type: "button", disabled, "data-testid": "build-iso", onClick: () => start("build") }, icon("card"), ctx.data.player_setup ? "Export console ISO" : "Build ISO"),
          ctx.data.player_setup ? null : h("button.btn.btn-primary", { type: "button", disabled, "data-testid": "build-launch", onClick: () => start("build-and-launch") }, icon("play"), "Build & launch"),
        ),
        state.reasons.length ? h("p.build-reason", { "data-testid": "build-reason" }, state.reasons[0]) : ctx.data.player_setup ? null : h("p.section-note", null, ctx.data.capabilities?.desktop_launch?.description || "Build & launch opens the ISO in Dolphin."),
      ),
      panel.el,
      h(
        "div.section",
        null,
        h("div.section-head", null, h("h3.section-title", null, ctx.data.player_setup ? "Pack settings" : "ISO settings")),
        h(
          "div.options-grid",
          null,
          OPTION_FIELDS.filter((field) => field.key !== "include_original_tournament_stages").map((field) =>
            h(
              "label.check",
              null,
              h("input", {
                type: "checkbox",
                checked: Boolean(options[field.key]),
                disabled: !pack.managed || locked,
                "data-option": field.key,
                onChange: (event) => saveOptions({ [field.key]: event.target.checked }),
              }),
              field.label,
            ),
          ),
          (ctx.data.player_setup || ctx.data.capabilities?.desktop_launch?.preserves_profile ? [] : LAUNCH_FIELDS).map((field) =>
            h(
              "label.check",
              null,
              h("input", {
                type: "checkbox",
                checked: Boolean(launch[field.key]),
                disabled: !pack.managed || locked,
                "data-option": field.key,
                onChange: (event) => saveOptions({ [field.key]: event.target.checked }),
              }),
              field.label,
            ),
          ),
        ),
        state.cap.skins ? h("details.skin-help", { open: skinHelpOpen, onToggle: event => { skinHelpOpen = event.currentTarget.open; } },
          h("summary", null, `${state.cap.skins} stage skin${state.cap.skins === 1 ? "" : "s"} included`),
          h("p.section-note", null, "On stage select, use D-pad left or right to change skins. D-pad up includes or removes a skin from the random pool. Enable Animelee in Custom Settings to see its skins.")) : null,
        h(
          "div.field-grid",
          null,
          h(
            "label.field-row",
            null,
            h("span.label", null, "Stocks"),
            h("input.input.input-num.input-sm", {
              type: "number",
              min: 1,
              max: 99,
              value: options.tournament_stocks,
              disabled: !pack.managed || locked,
              "data-option": "tournament_stocks",
              onChange: (event) => saveOptions({ tournament_stocks: Math.max(1, Math.min(99, Math.round(Number(event.target.value) || 4))) }),
            }),
          ),
          h(
            "label.field-row",
            null,
            h("span.label", null, "Minutes"),
            h("input.input.input-num.input-sm", {
              type: "number",
              min: 0,
              max: 99,
              value: options.tournament_timer_minutes,
              disabled: !pack.managed || locked,
              "data-option": "tournament_timer_minutes",
              onChange: (event) => saveOptions({ tournament_timer_minutes: Math.max(0, Math.min(99, Math.round(Number(event.target.value) || 0))) }),
            }),
          ),
        ),
      ),
      h("div.section", null,
        h("div.section-head", null, h("h3.section-title", null, "Stage folders")),
        h("p.section-note", null, "Choose stages by source. These folders become tabs on the in-game stage select screen."),
        renderFolders(state, options, locked)),
      h(
        "div.section",
        null,
        h(
          "div.capacity",
          null,
          h(
            "div.capacity-row",
            null,
            h("span.label", null, "Stage slots"),
            h("span.num", { "data-testid": "capacity" }, `${used} / ${state.cap.available} used`),
          ),
          h(`div.meter${used > state.cap.available ? ".meter-red" : used > state.cap.available * 0.85 ? ".meter-amber" : ""}`, null, h("span", { style: { width: `${Math.min(100, (used / Math.max(1, state.cap.available)) * 100)}%` } })),
          h("p.section-note", null, `${state.cap.available} custom stages available${state.cap.exact ? ` with ${state.cap.exact} imported originals` : ""}.`),
        ),

      ),

    );
  }

  // re-attach to a job that was running before a reload
  try {
    const last = JSON.parse(sessionStorage.getItem("msb.lastJob") || "null");
    if (last?.id) {
      ctx.api.jobs.get(last.id, 0, { signal: reconnect.signal }).then((job) => {
        if (!reconnect.signal.aborted && (job.status === "queued" || job.status === "running")) {
          panel.follow(last.id, { kind: last.kind, title: last.title });
        }
      }).catch(() => {});
    }
  } catch {
    // ignore
  }

  const unsubscribe = writes.subscribe(onPackWrite || render);
  return {
    update(nextPack) {
      pack = nextPack;
      render();
    },
    destroy() {
      destroyed = true;
      unsubscribe();
      reconnect.abort();
      panel.destroy();
    },
  };
}
