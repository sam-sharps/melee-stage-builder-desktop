// HTTP client for the stage editor server. Every call returns parsed JSON or throws
// an ApiError carrying the status and the server's structured error list.

export class ApiError extends Error {
  constructor(message, { status = 0, payload = null } = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.payload = payload;
    this.errors = Array.isArray(payload?.errors) ? payload.errors : [];
    this.code = payload?.error_code || null;
  }
}

// The launcher checks a pack the player just chose. Until then the server turns
// requests away untouched, so the same request can simply be made again.
const CHECKING_LIMIT = 120000;

async function request(method, url, body, options) {
  const giveUp = Date.now() + CHECKING_LIMIT;
  for (;;) {
    try { return await requestOnce(method, url, body, options); }
    catch (error) {
      if (error.code !== "checking_assets" || Date.now() > giveUp) throw error;
      await pollingDelay(300, options?.signal);
    }
  }
}

async function requestOnce(method, url, body, { signal } = {}) {
  const init = { method, headers: {}, signal };
  if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(url, init);
  } catch (error) {
    if (signal?.aborted || error.name === "AbortError") throw error;
    throw new ApiError(`The editor server is not reachable (${error.message}).`, { status: 0 });
  }
  const text = await response.text();
  let payload = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      payload = { error: text.slice(0, 400) };
    }
  }
  if (!response.ok || (payload && payload.success === false)) {
    const message = payload?.error || `${response.status} ${response.statusText}`;
    throw new ApiError(message, { status: response.status, payload });
  }
  return payload;
}

const geometryCache = new Map();

export const api = {
  stopPlaytest: () => request("POST", "/api/web/playtest/stop", {}),
  bootstrap: () => request("GET", "/api/web/bootstrap"),
  stage: (slug, options) => request("GET", `/api/stages/${encodeURIComponent(slug)}`, undefined, options),
  template: (id) => request("GET", `/api/web/templates/${encodeURIComponent(id)}`),
  saveStage: (stage, relativePath) => request("POST", "/api/stages/save", { stage, relative_path: relativePath }),
  createStage: ({ pack, stage, slug, sourceSlug, icon }) =>
    request("POST", "/api/stages/create", { pack, stage, slug, source_slug: sourceSlug, icon }),
  duplicateStage: ({ slug, name, pack }) => request("POST", "/api/stages/duplicate", { slug, name, pack }),
  copyStage: ({ sourceSlug, targetPack, name }) =>
    request("POST", "/api/stages/copy", { source_slug: sourceSlug, target_pack: targetPack, name }),
  deleteStage: (slug) => request("POST", "/api/stages/delete", { slug }),
  moveStage: (slug, pack) => request("POST", "/api/stages/move", { slug, pack }),
  validate: (stage) => request("POST", "/api/web/validate", { stage }),
  sendToUnlocked: (stage, options = {}) => request("POST", "/api/web/melee-unlocked", { stage, ...options }),
  openUnlocked: (options = {}) => request("POST", "/api/web/melee-unlocked/open", options),
  unlockedSupport: (options = {}) => request("POST", "/api/web/melee-unlocked/support", options),
  showUnlockedFolder: () => request("POST", "/api/web/melee-unlocked/folder", {}),
  reveal: (path) => request("POST", "/api/web/reveal", { path }),
  setIcon: (slug, dataUrl) => request("POST", "/api/stages/icon", { slug, data_url: dataUrl }),
  resetIcon: (slug) => request("POST", "/api/stages/icon/reset", { slug }),
  geometry(id) {
    if (!geometryCache.has(id)) {
      geometryCache.set(
        id,
        request("GET", `/api/components/${encodeURIComponent(id)}/geometry`).catch((error) => {
          geometryCache.delete(id);
          throw error;
        }),
      );
    }
    return geometryCache.get(id);
  },
  packs: {
    create: ({ name, slug }) => request("POST", "/api/stage-packs/create", { name, slug }),
    rename: ({ pack, name }) => request("POST", "/api/stage-packs/rename", { pack, name }),
    duplicate: ({ pack, name }) => request("POST", "/api/stage-packs/duplicate", { pack, name }),
    delete: ({ pack, deleteOwnedStages }) =>
      request("POST", "/api/stage-packs/delete", { pack, delete_owned_stages: Boolean(deleteOwnedStages) }),
    composition: ({ pack, stageOrder, selectedStageSlugs, launchStageSlug }) =>
      request("POST", "/api/stage-packs/composition", {
        pack,
        stage_order: stageOrder,
        selected_stage_slugs: selectedStageSlugs,
        launch_stage_slug: launchStageSlug,
      }),
    packageOptions: ({ pack, options }) => request("POST", "/api/stage-packs/package-options", { pack, options }),
  },
  runtime: {
    status: (slug) => request("GET", `/api/runtime-editor/stages/${encodeURIComponent(slug)}`),
    edits: (slug) => request("GET", `/api/runtime-editor/stages/${encodeURIComponent(slug)}/edits`),
    reset: ({ slug, expectedStageIdHash }) =>
      request("POST", "/api/runtime-editor/stages/reset", {
        slug,
        confirm: true,
        expected_stage_id_hash: expectedStageIdHash,
      }),
  },
  nativeLibrary: {
    list: () => request("GET", "/api/native-library"),
    document: ({ store, id, revision }) => request("POST", "/api/native-library/document", { store, id, revision }),
  },
  jobs: {
    start: (payload) => request("POST", "/api/jobs", payload),
    get: (id, since = 0, { signal } = {}) => request("GET", `/api/jobs/${encodeURIComponent(id)}?since=${since}`, undefined, { signal }),
    list: () => request("GET", "/api/jobs"),
  },
  reveal: (path) => request("POST", "/api/web/reveal", { path }),
  musicPreviewUrl: (trackId) => `/api/music-preview/${encodeURIComponent(trackId)}`,
};

// Polls a job until it finishes. onUpdate receives the job snapshot with only new
// lines; the resolved value is the final snapshot. Aborting stops observation,
// not the server job, including its current request or the delay between polls.
function pollingDelay(interval, signal) {
  return new Promise((resolve, reject) => {
    signal?.throwIfAborted();
    const finish = () => {
      signal?.removeEventListener("abort", abort);
      resolve();
    };
    const timer = setTimeout(finish, interval);
    const abort = () => {
      clearTimeout(timer);
      signal.removeEventListener("abort", abort);
      reject(signal.reason);
    };
    signal?.addEventListener("abort", abort, { once: true });
  });
}

export async function followJob(jobId, onUpdate, { interval = 500, signal } = {}) {
  let since = 0;
  for (;;) {
    signal?.throwIfAborted();
    const job = await api.jobs.get(jobId, since, { signal });
    signal?.throwIfAborted();
    since = Number(job.next ?? since + (job.lines?.length || 0));
    onUpdate?.(job);
    signal?.throwIfAborted();
    if (job.status === "done" || job.status === "failed") {
      return job;
    }
    await pollingDelay(interval, signal);
  }
}
