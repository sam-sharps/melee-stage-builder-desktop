(() => {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";
  const KEYBOARD_MAP = Object.freeze({
    face: { a: "A", b: "B", x: "X", y: "Y" },
    mainStick: { left: "ArrowLeft", up: "ArrowUp", down: "ArrowDown", right: "ArrowRight" },
    cStick: { left: "J", up: "I", down: "K", right: "L" },
    dPad: { left: "F", up: "T", down: "G", right: "H" },
    shoulders: { l: "Q", r: "E", z: "Z" },
    start: "Enter",
  });

  const MATERIALS = [
    { name: "NATIVE", color: null },
    { name: "BASIC", color: "#7b8792" },
    { name: "ROCK", color: "#667985" },
    { name: "GRASS", color: "#527f54" },
    { name: "WOOD", color: "#9b6d45" },
    { name: "METAL", color: "#91a6ad" },
    { name: "ICE", color: "#73cbd3" },
    { name: "RUBBER", color: "#a45f9b" },
  ];
  const TRACTION_LEVELS = [0.05, 0.1, 0.2, 0.35, 0.5, 0.7, 0.9, 1.0, 1.15, 1.3, 1.5, 1.75];
  const FALLBACK_PALETTE = [
    {
      definitionId: "battlefield_left_platform",
      name: "Battlefield platform",
      label: "Battlefield",
      source: "Battlefield",
      kind: "platform",
      category: "platforms",
      width: 116,
      height: 18,
      color: "#7d91a2",
      surfaceEditable: true,
      defaultSurface: {
        dropThrough: true,
        techable: true,
        leftLedge: false,
        rightLedge: false,
        material: 0,
        traction: 7,
      },
    },
    { definitionId: "dream_land_left_platform", name: "Dream Land platform", label: "Dream Land", source: "Dream Land", kind: "platform", category: "platforms", width: 126, height: 20, color: "#8f6d82", surfaceEditable: true },
    { definitionId: "yoshis_story_left_platform", name: "Yoshi platform", label: "Yoshi's", source: "Yoshi's Story", kind: "platform", category: "platforms", width: 106, height: 18, color: "#c98d68", surfaceEditable: true },
    { definitionId: "fountain_left_platform", name: "Fountain platform", label: "Fountain", source: "Fountain of Dreams", kind: "platform", category: "platforms", width: 112, height: 18, color: "#5a93a3", surfaceEditable: true },
    { definitionId: "generic_left_wall", name: "Wall", label: "Wall", source: "Primitives", kind: "wall", category: "walls", width: 22, height: 112, color: "#6f7d86", surfaceEditable: true },
  ];
  const CATALOG_CATEGORIES = ["all", "recent", "favorites", "bases", "platforms", "walls"];
  const CATALOG_COLUMNS = 6;
  const CATALOG_ROWS = 4;
  const CATALOG_PAGE_SIZE = CATALOG_COLUMNS * CATALOG_ROWS;
  const GRID_SIZE_UNITS = 5;
  const PROTOTYPE_PIXELS_PER_UNIT = 4;
  const PLACEMENT_NUDGE_UNITS = 1;
  const PLACEMENT_MICRO_UNITS = 0.25;
  const PLACEMENT_NUDGE_PIXELS = PLACEMENT_NUDGE_UNITS * PROTOTYPE_PIXELS_PER_UNIT;
  const PLACEMENT_MICRO_PIXELS = PLACEMENT_MICRO_UNITS * PROTOTYPE_PIXELS_PER_UNIT;
  const GRID_STEP_PIXELS = GRID_SIZE_UNITS * PROTOTYPE_PIXELS_PER_UNIT;
  const STAGE_ORIGIN = Object.freeze({ x: 320, y: 240 });
  const FAVORITES_STORAGE_KEY = "melee-ingame-prototype-favorites-v1";
  const GAMEPAD_PROFILE_STORAGE_KEY = "melee-ingame-prototype-gamepad-profile-v1";
  const GAMEPAD_PROFILE_PREFERENCES = ["auto", "standard-gamecube", "mayflash-gamecube"];
  const GAMEPAD_STICK_PRESS_THRESHOLD = 0.52;
  const GAMEPAD_STICK_RELEASE_THRESHOLD = 0.34;
  const GAMEPAD_TRIGGER_PRESS_THRESHOLD = 0.95;
  const GAMEPAD_TRIGGER_RELEASE_THRESHOLD = 0.9;
  const GAMEPAD_BUTTON_PRESS_THRESHOLD = 0.5;
  const GAMEPAD_BUTTON_RELEASE_THRESHOLD = 0.3;
  const GAMEPAD_AXIS_DEADZONE = 0.22;
  const GAMEPAD_EDGE_ORDER = [
    "q", "e", "z",
    "a", "b", "x", "y", "enter",
    "arrowleft", "arrowright", "arrowup", "arrowdown",
    "j", "l", "i", "k", "f", "h", "t", "g",
  ];
  const MAYFLASH_GAMECUBE_ID = /(mayflash|dragonrise|0079.{0,28}184[34]|vendor\s*[:=]?\s*0079.{0,28}product\s*[:=]?\s*184[34])/i;
  const GAMECUBE_ID = /(game\s*cube|gamecube|wup-028|057e.{0,28}0337|nintendo.{0,28}controller adapter)/i;
  const MAIN_STICK_KEYS = new Set(["arrowleft", "arrowright", "arrowup", "arrowdown"]);
  const C_STICK_KEYS = new Set(["i", "j", "k", "l"]);
  const D_PAD_KEYS = new Set(["f", "h", "t", "g"]);
  const DIRECT_TRANSFORM_KEYS = new Set([...MAIN_STICK_KEYS, ...C_STICK_KEYS]);
  const CATALOG_NAVIGATION_KEYS = new Set([...MAIN_STICK_KEYS, ...D_PAD_KEYS]);
  const CONTINUOUS_INITIAL_DELAY = 150;
  const CONTINUOUS_REPEAT_INTERVAL = 55;
  const ANALOG_REFERENCE_INTERVAL = 55;
  const KEYBOARD_TAP_STEP_FACTOR = (1000 / 60) / ANALOG_REFERENCE_INTERVAL;
  const CORNER_TURN_STEP_DEGREES = 5;
  const CURSOR_MOTION = Object.freeze({
    deadzone: 0.18,
    responseExponent: 1.6,
    precisionSpeed: 210,
    normalSpeed: 840,
    fastSpeed: 1320,
    attackMs: 45,
    reverseMs: 30,
    releaseMs: 10,
    maxFrameMs: 32,
  });
  const CONTROL_REFERENCE_DECKS = Object.freeze({
    canvas: {
      title: "BUILD",
      commands: [
        { label: "CURSOR", glyphs: ["stick"], dynamic: "canvas-motion" },
        { label: "SELECT / HOLD DRAG", glyphs: ["a"], dynamic: "canvas-a" },
        { label: "ADD PIECE", glyphs: ["r", "plus", "a"], when: "free" },
        { label: "ROTATE", glyphs: ["cstick"], hideDuringCorner: true },
        { label: "LEVEL", glyphs: ["z", "plus", "l"] },
        { label: "STEP 1° / 15°", glyphs: ["l/r", "plus", "cstick"], hideDuringCorner: true },
        { label: "MICRO .25", glyphs: ["l", "plus", "dpad"], when: "carrying", dynamic: "canvas-micro" },
        { label: "DESELECT", glyphs: ["b"] },
        { label: "UNDO", glyphs: ["l", "plus", "b"] },
        { label: "REDO", glyphs: ["r", "plus", "b"] },
        { label: "DUPLICATE", glyphs: ["x"], dynamic: "canvas-x" },
        { label: "MIRROR COPY", glyphs: ["r", "plus", "x"] },
        { label: "DELETE", glyphs: ["y"] },
        { label: "STEP 1", glyphs: ["dpad"], when: "carrying", dynamic: "canvas-dpad" },
        { label: "FAST 5", glyphs: ["r", "plus", "dpad"], when: "carrying", dynamic: "canvas-fast" },
        { label: "BOUNDS", glyphs: ["l", "plus", "a"], when: "free" },
        { label: "SURFACE / ALIGN", glyphs: ["z", "dpad"] },
        { label: "PLAY", glyphs: ["start"] },
      ],
    },
    placement: {
      title: "PLACE",
      commands: [
        { label: "MOVE", glyphs: ["stick"] },
        { label: "NUDGE 1", glyphs: ["dpad"] },
        { label: "MICRO .25", glyphs: ["l", "plus", "dpad"] },
        { label: "FAST 5", glyphs: ["r", "plus", "dpad"] },
        { label: "ROTATE", glyphs: ["cstick"] },
        { label: "RESIZE", glyphs: ["x", "plus", "stick"] },
        { label: "LEVEL", glyphs: ["z", "plus", "l"] },
        { label: "STEP 1° / 15°", glyphs: ["l/r", "plus", "cstick"] },
        { label: "SURFACE / ALIGN", glyphs: ["z"] },
        { label: "PLACE", glyphs: ["a"] },
        { label: "BACK", glyphs: ["b"] },
      ],
    },
    library: {
      title: "PICK PIECE",
      commands: [
        { label: "BROWSE", glyphs: ["stick", "dpad"] },
        { label: "CATEGORY", glyphs: ["l/r"] },
        { label: "FAVORITE", glyphs: ["x"] },
        { label: "PREVIEW", glyphs: ["a"] },
        { label: "CLOSE", glyphs: ["b"] },
        { label: "ALL CONTROLS", glyphs: ["z", "plus", "dpad"] },
      ],
    },
    bounds: {
      title: "BOUNDS",
      commands: [
        { label: "MOVE", glyphs: ["stick"] },
        { label: "WIDTH / HEIGHT", glyphs: ["cstick"] },
        { label: "FINE / FAST", glyphs: ["l/r"] },
        { label: "RESET", glyphs: ["x"] },
        { label: "BACK", glyphs: ["b"] },
        { label: "UNDO", glyphs: ["l", "plus", "b"] },
        { label: "REDO", glyphs: ["r", "plus", "b"] },
        { label: "DONE", glyphs: ["a"] },
      ],
    },
  });

  const screen = document.querySelector("#game-screen");
  const cameraWorld = document.querySelector("#camera-world");
  const blastZoneElement = document.querySelector("#blast-zone");
  const blastZoneHandles = document.querySelector("#blast-zone-handles");
  const layoutAxisOverlay = document.querySelector("#layout-axis-overlay");
  const layoutAxisMarker = document.querySelector("#layout-axis-marker");
  const layoutAxis = document.querySelector("#layout-axis");
  const symmetryAxis = document.querySelector("#symmetry-axis");
  const groupSelectionOverlay = document.querySelector("#group-selection-overlay");
  const groupSelectionBox = document.querySelector("#group-selection-box");
  const groupPivotHorizontal = document.querySelector("#group-pivot-horizontal");
  const groupPivotVertical = document.querySelector("#group-pivot-vertical");
  const groupSelectionPivot = document.querySelector("#group-selection-pivot");
  const cornerTransformOverlay = document.querySelector("#corner-transform-overlay");
  const cornerTransformHandles = [...document.querySelectorAll(".corner-transform-handle")];
  const cornerRotationOrbit = document.querySelector("#corner-rotation-orbit");
  const pinnedAnchorMarker = document.querySelector("#pinned-anchor-marker");
  const selectionMarquee = document.querySelector("#selection-marquee");
  const selectionCursor = document.querySelector("#selection-cursor");
  const piecesRoot = document.querySelector("#stage-pieces");
  const partPreviewRoot = document.querySelector("#part-preview");
  const actionToast = document.querySelector("#action-toast");
  const gestureHud = document.querySelector("#gesture-hud");
  const gestureHudLabel = document.querySelector("#gesture-hud-label");
  const cornerResizeHudButton = document.querySelector("#corner-resize-hud-button");
  const cornerTurnHudButton = document.querySelector("#corner-turn-hud-button");
  const surfaceInspector = document.querySelector("#surface-inspector");
  const surfaceInspectorName = document.querySelector("#surface-inspector-name");
  const surfaceInspectorGrid = document.querySelector("#surface-inspector-grid");
  const surfaceInspectorEmpty = document.querySelector("#surface-inspector-empty");
  const surfaceInspectorEmptyTitle = document.querySelector("#surface-inspector-empty-title");
  const surfaceInspectorEmptyCopy = document.querySelector("#surface-inspector-empty-copy");
  const surfaceInspectorMaterial = document.querySelector("#surface-inspector-material");
  const surfaceInspectorTraction = document.querySelector("#surface-inspector-traction");
  const surfaceInspectorTractionMeter = document.querySelector("#surface-inspector-traction-meter");
  const crtControlsReference = document.querySelector("#crt-controls-reference");
  const crtControlsReferenceTitle = document.querySelector("#crt-controls-reference-title");
  const crtControlsReferenceGrid = document.querySelector("#crt-controls-reference-grid");
  const controlsOverlay = document.querySelector("#controls-overlay");
  const controlsPanel = document.querySelector(".controls-panel");
  const teachingContext = document.querySelector("#teaching-context");
  const desktopControlGroups = [...document.querySelectorAll(".desktop-control-group")];
  const partPicker = document.querySelector("#part-picker");
  const catalogView = document.querySelector("#catalog-view");
  const placementView = document.querySelector("#placement-view");
  const pickerItems = document.querySelector("#picker-items");
  const catalogPage = document.querySelector("#catalog-page");
  const catalogCategory = document.querySelector("#catalog-category");
  const catalogSelectionName = document.querySelector("#catalog-selection-name");
  const catalogSelectionBadges = document.querySelector("#catalog-selection-badges");
  const placementName = document.querySelector("#placement-name");
  const placementSource = document.querySelector("#placement-source");
  const placementMaterial = document.querySelector("#placement-material");
  const placementTraction = document.querySelector("#placement-traction");
  const materialReadout = document.querySelector("#material-readout");
  const tractionReadout = document.querySelector("#traction-readout");
  const toggleCrtButton = document.querySelector("#toggle-crt");
  const gamepadStatus = document.querySelector("#gamepad-status");
  const gamepadStatusLabel = document.querySelector("#gamepad-status-label");
  const cycleGamepadProfileButton = document.querySelector("#cycle-gamepad-profile");
  const resetButton = document.querySelector("#reset-prototype");
  const playFlash = document.querySelector("#play-flash");

  const heldKeys = new Set();
  const heldGamepadKeys = new Set();
  const gamepadAnalog = new Map();
  let undoStack = [];
  let redoStack = [];
  let toastTimer = 0;
  let playTimer = 0;
  let nextPieceNumber = 7;
  let editGestureActive = false;
  let editGesturePivot = null;
  let gridGestureActive = false;
  let cStickGesture = null;
  let catalogDPadGesture = null;
  let placementDPadGesture = null;
  let canvasDPadGesture = null;
  let cornerDPadGesture = null;
  let levelChordLatch = false;
  let bPressPending = false;
  let continuousNextAt = Number.POSITIVE_INFINITY;
  let cursorFrameAt = null;
  let adjustmentFrameAt = null;
  let cursorVelocity = { x: 0, y: 0 };
  let cursorPositionUpdates = 0;
  let gamepadOverride = null;
  let activeGamepadIndex = null;
  let gamepadInputSuspended = false;
  let gamepadProfilePreference = loadGamepadProfilePreference();
  let gamepadState = {
    supported: typeof navigator.getGamepads === "function",
    connected: false,
    active: false,
    index: null,
    id: "",
    mapping: "",
    profile: "none",
    preference: gamepadProfilePreference,
    buttons: {},
    axes: { mainX: 0, mainY: 0, cX: 0, cY: 0 },
  };
  let lastGamepadStatusSignature = "";
  let layoutCommandLatch = false;
  let PALETTE = FALLBACK_PALETTE.map((part) => ({ ...part }));

  function loadGamepadProfilePreference() {
    try {
      const saved = window.localStorage.getItem(GAMEPAD_PROFILE_STORAGE_KEY);
      return GAMEPAD_PROFILE_PREFERENCES.includes(saved) ? saved : "auto";
    } catch (_error) {
      return "auto";
    }
  }

  function saveGamepadProfilePreference() {
    try {
      window.localStorage.setItem(GAMEPAD_PROFILE_STORAGE_KEY, gamepadProfilePreference);
    } catch (_error) {
      // Manual profile selection is still useful for the current session.
    }
  }

  function inputHeld(key) {
    return heldKeys.has(key) || heldGamepadKeys.has(key);
  }

  function inputAxis(negativeKey, positiveKey) {
    const keyboardNegative = heldKeys.has(negativeKey);
    const keyboardPositive = heldKeys.has(positiveKey);
    if (keyboardNegative || keyboardPositive) {
      return Number(keyboardPositive) - Number(keyboardNegative);
    }
    const gamepadNegative = heldGamepadKeys.has(negativeKey)
      ? gamepadAnalog.get(negativeKey) || 0
      : 0;
    const gamepadPositive = heldGamepadKeys.has(positiveKey)
      ? gamepadAnalog.get(positiveKey) || 0
      : 0;
    return gamepadPositive - gamepadNegative;
  }

  function numericInputAxis(negativeKey, positiveKey) {
    const keyboardNegative = heldKeys.has(negativeKey);
    const keyboardPositive = heldKeys.has(positiveKey);
    if (keyboardNegative || keyboardPositive) {
      return Number(keyboardPositive) - Number(keyboardNegative);
    }
    return (gamepadAnalog.get(positiveKey) || 0) - (gamepadAnalog.get(negativeKey) || 0);
  }

  function roundedInput(value) {
    return Math.round(clamp(Number(value) || 0, -1, 1) * 1000) / 1000;
  }

  function buttonValue(gamepad, index) {
    const button = gamepad?.buttons?.[index];
    if (typeof button === "number") {
      return clamp(button, 0, 1);
    }
    if (!button) {
      return 0;
    }
    const value = Number(button.value);
    return Number.isFinite(value) ? clamp(value, 0, 1) : 0;
  }

  function buttonMagnitude(gamepad, index) {
    const button = gamepad?.buttons?.[index];
    return clamp(Math.max(buttonValue(gamepad, index), button?.pressed ? 1 : 0), 0, 1);
  }

  function standardTriggerMagnitude(gamepad, travelIndex, clickIndex) {
    return Math.max(
      buttonValue(gamepad, travelIndex),
      buttonMagnitude(gamepad, clickIndex),
    );
  }

  function axisValue(gamepad, index, fallback = 0) {
    const value = gamepad?.axes?.[index];
    return Number.isFinite(value) ? clamp(Number(value), -1, 1) : fallback;
  }

  function rawAxisValue(gamepad, index, fallback = 0) {
    const value = gamepad?.axes?.[index];
    return Number.isFinite(value) ? Number(value) : fallback;
  }

  function rawTriggerMagnitude(gamepad, axisIndex, clickButtonIndex) {
    const axis = gamepad?.axes?.[axisIndex];
    const analog = Number.isFinite(axis) ? clamp((Number(axis) + 1) / 2, 0, 1) : 0;
    return Math.max(analog, buttonMagnitude(gamepad, clickButtonIndex));
  }

  function decodeHatAxis(value) {
    const result = { up: 0, down: 0, left: 0, right: 0 };
    if (!Number.isFinite(value) || Math.abs(value) < 0.1 || Math.abs(value) > 1.05) {
      return result;
    }
    if (value < -0.875) {
      result.up = 1;
    } else if (value < -0.625) {
      result.up = 1;
      result.right = 1;
    } else if (value < -0.375) {
      result.right = 1;
    } else if (value < -0.1) {
      result.right = 1;
      result.down = 1;
    } else if (value < 0.375) {
      result.down = 1;
    } else if (value < 0.625) {
      result.down = 1;
      result.left = 1;
    } else if (value < 0.875) {
      result.left = 1;
    } else {
      result.left = 1;
      result.up = 1;
    }
    return result;
  }

  function detectGamepadProfile(gamepad) {
    if (gamepadProfilePreference !== "auto") {
      return gamepadProfilePreference;
    }
    const id = String(gamepad?.id || "");
    if (gamepad?.mapping === "standard" && (GAMECUBE_ID.test(id) || MAYFLASH_GAMECUBE_ID.test(id))) {
      return "standard-gamecube";
    }
    if (MAYFLASH_GAMECUBE_ID.test(id) || GAMECUBE_ID.test(id)) {
      return "mayflash-gamecube";
    }
    return gamepad?.mapping === "standard" ? "standard-generic" : "standard-generic";
  }

  function mapGamepad(gamepad, profile = detectGamepadProfile(gamepad)) {
    const isRawMayflash = profile === "mayflash-gamecube";
    const isStandardGameCube = profile === "standard-gamecube";
    const rawHat = isRawMayflash ? decodeHatAxis(rawAxisValue(gamepad, 9, Number.NaN)) : null;
    const buttons = {
      a: buttonMagnitude(gamepad, isRawMayflash ? 1 : 0),
      b: buttonMagnitude(gamepad, isRawMayflash || isStandardGameCube ? 2 : 1),
      x: buttonMagnitude(gamepad, isRawMayflash ? 0 : isStandardGameCube ? 1 : 2),
      y: buttonMagnitude(gamepad, 3),
      l: isRawMayflash
        ? rawTriggerMagnitude(gamepad, 3, 4)
        : isStandardGameCube
          ? standardTriggerMagnitude(gamepad, 6, 17)
          : buttonValue(gamepad, 6),
      r: isRawMayflash
        ? rawTriggerMagnitude(gamepad, 4, 5)
        : isStandardGameCube
          ? standardTriggerMagnitude(gamepad, 7, 18)
          : buttonValue(gamepad, 7),
      z: buttonMagnitude(gamepad, isRawMayflash ? 7 : 5),
      start: buttonMagnitude(gamepad, 9),
      dpadUp: Math.max(buttonMagnitude(gamepad, 12), rawHat?.up || 0),
      dpadDown: Math.max(buttonMagnitude(gamepad, isRawMayflash ? 14 : 13), rawHat?.down || 0),
      dpadLeft: Math.max(buttonMagnitude(gamepad, isRawMayflash ? 15 : 14), rawHat?.left || 0),
      dpadRight: Math.max(buttonMagnitude(gamepad, isRawMayflash ? 13 : 15), rawHat?.right || 0),
    };
    const axes = {
      mainX: axisValue(gamepad, 0),
      mainY: axisValue(gamepad, 1),
      cX: axisValue(gamepad, isRawMayflash ? 5 : 2),
      cY: axisValue(gamepad, isRawMayflash ? 2 : 3),
    };
    return { profile, buttons, axes };
  }

  function gamepadHasIntent(mapped) {
    return Object.entries(mapped.buttons).some(([key, value]) => value >= (
      key === "l" || key === "r"
        ? GAMEPAD_TRIGGER_PRESS_THRESHOLD
        : GAMEPAD_BUTTON_PRESS_THRESHOLD
    ))
      || Object.values(mapped.axes).some((value) => Math.abs(value) >= GAMEPAD_STICK_PRESS_THRESHOLD);
  }

  function applyAxisDeadzone(value) {
    const magnitude = Math.abs(value);
    if (magnitude <= GAMEPAD_AXIS_DEADZONE) {
      return 0;
    }
    return Math.sign(value) * (magnitude - GAMEPAD_AXIS_DEADZONE) / (1 - GAMEPAD_AXIS_DEADZONE);
  }

  function thresholdForGamepadKey(key, wasHeld) {
    if (["q", "e"].includes(key)) {
      return wasHeld ? GAMEPAD_TRIGGER_RELEASE_THRESHOLD : GAMEPAD_TRIGGER_PRESS_THRESHOLD;
    }
    if (DIRECT_TRANSFORM_KEYS.has(key)) {
      return wasHeld ? GAMEPAD_STICK_RELEASE_THRESHOLD : GAMEPAD_STICK_PRESS_THRESHOLD;
    }
    return wasHeld ? GAMEPAD_BUTTON_RELEASE_THRESHOLD : GAMEPAD_BUTTON_PRESS_THRESHOLD;
  }

  function desiredGamepadInputs(mapped) {
    const { buttons, axes } = mapped;
    return new Map([
      ["a", buttons.a], ["b", buttons.b], ["x", buttons.x], ["y", buttons.y],
      ["q", buttons.l], ["e", buttons.r], ["z", buttons.z], ["enter", buttons.start],
      ["t", buttons.dpadUp], ["g", buttons.dpadDown],
      ["f", buttons.dpadLeft], ["h", buttons.dpadRight],
      ["arrowleft", Math.max(0, -axes.mainX)], ["arrowright", Math.max(0, axes.mainX)],
      ["arrowup", Math.max(0, -axes.mainY)], ["arrowdown", Math.max(0, axes.mainY)],
      ["j", Math.max(0, -axes.cX)], ["l", Math.max(0, axes.cX)],
      ["i", Math.max(0, -axes.cY)], ["k", Math.max(0, axes.cY)],
    ]);
  }

  function updateGamepadAnalog(mapped) {
    const mainX = applyAxisDeadzone(mapped.axes.mainX);
    const mainY = applyAxisDeadzone(mapped.axes.mainY);
    const cX = applyAxisDeadzone(mapped.axes.cX);
    const cY = applyAxisDeadzone(mapped.axes.cY);
    gamepadAnalog.clear();
    gamepadAnalog.set("arrowleft", Math.max(0, -mainX));
    gamepadAnalog.set("arrowright", Math.max(0, mainX));
    gamepadAnalog.set("arrowup", Math.max(0, -mainY));
    gamepadAnalog.set("arrowdown", Math.max(0, mainY));
    gamepadAnalog.set("j", Math.max(0, -cX));
    gamepadAnalog.set("l", Math.max(0, cX));
    gamepadAnalog.set("i", Math.max(0, -cY));
    gamepadAnalog.set("k", Math.max(0, cY));
    gamepadAnalog.set("t", mapped.buttons.dpadUp);
    gamepadAnalog.set("g", mapped.buttons.dpadDown);
    gamepadAnalog.set("f", mapped.buttons.dpadLeft);
    gamepadAnalog.set("h", mapped.buttons.dpadRight);
  }

  function applyGamepadInputs(mapped) {
    const desired = desiredGamepadInputs(mapped);
    const keys = new Set([...heldGamepadKeys, ...desired.keys()]);
    const previouslyHeld = new Map([...keys].map((key) => [key, inputHeld(key)]));
    const nextHeld = new Set();
    desired.forEach((value, key) => {
      const threshold = thresholdForGamepadKey(key, heldGamepadKeys.has(key));
      if (value >= threshold) {
        nextHeld.add(key);
      }
    });
    heldGamepadKeys.clear();
    nextHeld.forEach((key) => heldGamepadKeys.add(key));
    updateGamepadAnalog(mapped);

    const released = [...keys].filter((key) => previouslyHeld.get(key) && !inputHeld(key));
    released.forEach((key) => handleLogicalKeyUp(key, "gamepad"));
    let handledDirectEdge = false;
    let handledDPadEdge = false;
    GAMEPAD_EDGE_ORDER.forEach((key) => {
      if (!previouslyHeld.get(key) && inputHeld(key)) {
        const duplicateCombinedDirection = D_PAD_KEYS.has(key) && handledDPadEdge;
        if ((!DIRECT_TRANSFORM_KEYS.has(key) || !handledDirectEdge)
          && !duplicateCombinedDirection) {
          handleLogicalKeyDown(key, "gamepad", previouslyHeld);
        }
        handledDirectEdge ||= DIRECT_TRANSFORM_KEYS.has(key);
        handledDPadEdge ||= D_PAD_KEYS.has(key);
      }
    });
  }

  function releaseGamepadInputs() {
    if (!heldGamepadKeys.size && !gamepadAnalog.size) {
      return;
    }
    const keys = [...heldGamepadKeys];
    heldGamepadKeys.clear();
    gamepadAnalog.clear();
    keys.forEach((key) => {
      if (!inputHeld(key)) {
        handleLogicalKeyUp(key, "gamepad");
      }
    });
    if (typeof state !== "undefined" && !state.boundsMode && !state.pickerOpen
      && ![...MAIN_STICK_KEYS].some((key) => heldKeys.has(key))) {
      resetCursorMotion(window.performance.now());
    }
  }

  function gamepadProfileLabel(profile) {
    return {
      "standard-gamecube": "GameCube · browser standard",
      "mayflash-gamecube": "GameCube · Mayflash PC mode",
      "standard-generic": "Generic standard controller",
    }[profile] || "Waiting for input";
  }

  function renderGamepadStatus() {
    const signature = JSON.stringify({
      supported: gamepadState.supported,
      connected: gamepadState.connected,
      active: gamepadState.active,
      index: gamepadState.index,
      id: gamepadState.id,
      profile: gamepadState.profile,
      preference: gamepadProfilePreference,
    });
    if (signature === lastGamepadStatusSignature) {
      return;
    }
    lastGamepadStatusSignature = signature;
    const unsupported = !gamepadState.supported;
    gamepadStatus.dataset.state = unsupported
      ? "unsupported"
      : gamepadState.connected ? "connected" : "waiting";
    gamepadStatus.dataset.profile = gamepadState.profile;
    gamepadStatus.dataset.index = gamepadState.index === null ? "" : String(gamepadState.index);
    if (unsupported) {
      gamepadStatusLabel.textContent = "Gamepad API unavailable · use keyboard";
    } else if (gamepadState.active) {
      gamepadStatusLabel.textContent = `Port ${gamepadState.index + 1} · ${gamepadProfileLabel(gamepadState.profile)}`;
    } else if (gamepadState.connected) {
      gamepadStatusLabel.textContent = "Adapter found · press a controller button";
    } else {
      gamepadStatusLabel.textContent = "Press any controller button";
    }
    gamepadStatus.title = gamepadState.id || gamepadStatusLabel.textContent;
    cycleGamepadProfileButton.hidden = !gamepadState.connected;
    cycleGamepadProfileButton.textContent = `Mapping: ${gamepadProfilePreference === "auto" ? "auto" : gamepadProfileLabel(gamepadProfilePreference)}`;
    screen.dataset.gamepadState = gamepadStatus.dataset.state;
    screen.dataset.gamepadProfile = gamepadState.profile;
    if (typeof state !== "undefined") {
      screen.dataset.prototypeState = JSON.stringify(publicSnapshot());
    }
  }

  function availableGamepads() {
    if (gamepadOverride !== null) {
      return Array.from(gamepadOverride);
    }
    if (typeof navigator.getGamepads !== "function") {
      return [];
    }
    try {
      return Array.from(navigator.getGamepads() || []);
    } catch (_error) {
      return [];
    }
  }

  function gamepadIndex(gamepad, fallbackIndex) {
    return Number.isInteger(gamepad?.index) ? gamepad.index : fallbackIndex;
  }

  function pollGamepads() {
    const pads = availableGamepads()
      .map((gamepad, sourceIndex) => ({ gamepad, index: gamepadIndex(gamepad, sourceIndex) }))
      .filter(({ gamepad }) => gamepad && gamepad.connected !== false);
    const supported = gamepadOverride !== null || typeof navigator.getGamepads === "function";
    let selected = pads.find(({ index }) => index === activeGamepadIndex) || null;
    if (activeGamepadIndex !== null && !selected) {
      releaseGamepadInputs();
      activeGamepadIndex = null;
    }
    if (!selected) {
      selected = pads.find(({ gamepad }) => gamepadHasIntent(mapGamepad(gamepad))) || null;
      if (!selected && pads.length === 1) {
        [selected] = pads;
      }
      if (selected) {
        activeGamepadIndex = selected.index;
      }
    }

    if (!selected) {
      releaseGamepadInputs();
      gamepadState = {
        supported,
        connected: pads.length > 0,
        active: false,
        index: null,
        id: "",
        mapping: "",
        profile: "none",
        preference: gamepadProfilePreference,
        buttons: {},
        axes: { mainX: 0, mainY: 0, cX: 0, cY: 0 },
      };
      renderGamepadStatus();
      return;
    }

    const mapped = mapGamepad(selected.gamepad);
    gamepadState = {
      supported,
      connected: true,
      active: true,
      index: selected.index,
      id: String(selected.gamepad.id || "Unknown controller"),
      mapping: String(selected.gamepad.mapping || ""),
      profile: mapped.profile,
      preference: gamepadProfilePreference,
      buttons: Object.fromEntries(Object.entries(mapped.buttons).map(([key, value]) => [key, roundedInput(value)])),
      axes: Object.fromEntries(Object.entries(mapped.axes).map(([key, value]) => [key, roundedInput(value)])),
    };
    renderGamepadStatus();
    if (gamepadInputSuspended || document.hidden) {
      releaseGamepadInputs();
      return;
    }
    applyGamepadInputs(mapped);
  }

  function defaultSurface(material = 0) {
    return {
      dropThrough: false,
      techable: true,
      leftLedge: true,
      rightLedge: true,
      material,
      traction: 7,
    };
  }

  function loadFavorites() {
    try {
      const parsed = JSON.parse(window.localStorage.getItem(FAVORITES_STORAGE_KEY) || "[]");
      return Array.isArray(parsed) ? parsed.map(String) : [];
    } catch (_error) {
      return [];
    }
  }

  function saveFavorites() {
    try {
      window.localStorage.setItem(FAVORITES_STORAGE_KEY, JSON.stringify(state.favoriteIds));
    } catch (_error) {
      // The interaction mock remains usable when storage is unavailable.
    }
  }

  function initialPieces() {
    return [
      {
        id: "main-floor",
        name: "Main floor",
        kind: "base",
        definitionId: "battlefield_base",
        baseId: "main-floor",
        x: 320,
        y: 356,
        width: 344,
        height: 34,
        rotation: 0,
        scaleX: 1,
        scaleY: 1,
        color: "#7b8792",
        hidden: false,
        clone: false,
        surface: defaultSurface(1),
      },
      {
        id: "left-platform",
        name: "Left platform",
        kind: "platform",
        definitionId: "battlefield_left_platform",
        baseId: "main-floor",
        x: 214,
        y: 278,
        width: 116,
        height: 18,
        rotation: 0,
        scaleX: 1,
        scaleY: 1,
        color: "#9b6d45",
        hidden: false,
        clone: false,
        surface: {
          ...defaultSurface(0),
          dropThrough: true,
          leftLedge: false,
          rightLedge: false,
        },
      },
      {
        id: "top-platform",
        name: "Top platform",
        kind: "platform",
        definitionId: "battlefield_top_platform",
        baseId: "main-floor",
        x: 320,
        y: 219,
        width: 116,
        height: 18,
        rotation: 0,
        scaleX: 1,
        scaleY: 1,
        color: "#9b6d45",
        hidden: false,
        clone: false,
        surface: {
          ...defaultSurface(0),
          dropThrough: true,
          leftLedge: false,
          rightLedge: false,
        },
      },
      {
        id: "right-platform",
        name: "Right platform",
        kind: "platform",
        definitionId: "battlefield_right_platform",
        baseId: "main-floor",
        x: 426,
        y: 278,
        width: 116,
        height: 18,
        rotation: 0,
        scaleX: 1,
        scaleY: 1,
        color: "#9b6d45",
        hidden: false,
        clone: false,
        surface: {
          ...defaultSurface(0),
          dropThrough: true,
          leftLedge: false,
          rightLedge: false,
        },
      },
    ];
  }

  function makeInitialState() {
    const fullCatalogLoaded = PALETTE.length > FALLBACK_PALETTE.length;
    return {
      pieces: initialPieces(),
      selectedId: null,
      selectedIds: [],
      activeBaseId: "main-floor",
      canvasGrabId: null,
      layoutAxis: null,
      lastTranslation: null,
      buttonReferenceOpen: false,
      buttonReferenceContext: "canvas",
      cursor: { x: 320, y: 356 },
      selectionMarquee: null,
      cornerTransform: null,
      dirty: false,
      pickerOpen: false,
      pickerPhase: "catalog",
      pickerIndex: 0,
      pickerPage: 0,
      catalogCategoryIndex: 0,
      catalogLoaded: fullCatalogLoaded,
      catalogError: "",
      favoriteIds: loadFavorites(),
      recentIds: FALLBACK_PALETTE.map((part) => part.definitionId),
      pickerPosition: { x: 320, y: 210 },
      pickerRotation: 0,
      pickerScaleX: 1,
      pickerScaleY: 1,
      pickerSurface: defaultSurface(),
      pickerDefinitionId: FALLBACK_PALETTE[0].definitionId,
      boundsMode: false,
      blastZone: { left: 42, right: 598, top: 42, bottom: 428 },
      crtSoft: true,
      camera: { x: 0, y: 0, zoom: 1 },
      lastAction: "ready",
    };
  }

  let state = makeInitialState();

  function deepCopy(value) {
    return JSON.parse(JSON.stringify(value));
  }

  function historySnapshot() {
    return deepCopy({
      pieces: state.pieces,
      selectedId: state.selectedId,
      selectedIds: state.selectedIds,
      activeBaseId: state.activeBaseId,
      blastZone: state.blastZone,
      dirty: state.dirty,
    });
  }

  function restoreSnapshot(snapshot) {
    state.pieces = deepCopy(snapshot.pieces);
    const requestedIds = Array.isArray(snapshot.selectedIds)
      ? snapshot.selectedIds
      : [snapshot.selectedId];
    const restoredIds = requestedIds.filter(
      (id, index) => id && requestedIds.indexOf(id) === index
        && state.pieces.some((piece) => piece.id === id),
    );
    const restoredPrimary = restoredIds.includes(snapshot.selectedId)
      ? snapshot.selectedId
      : restoredIds[0] || null;
    state.selectedId = restoredPrimary;
    state.selectedIds = restoredIds;
    state.activeBaseId = snapshot.activeBaseId;
    state.blastZone = deepCopy(snapshot.blastZone);
    state.dirty = snapshot.dirty;
    state.lastAction = "history";
    state.pickerOpen = false;
    state.pickerPhase = "catalog";
    state.boundsMode = false;
    state.canvasGrabId = null;
    state.layoutAxis = null;
    state.lastTranslation = null;
    layoutCommandLatch = false;
    state.buttonReferenceOpen = false;
    state.buttonReferenceContext = "canvas";
    state.selectionMarquee = null;
    state.cornerTransform = null;
    cornerDPadGesture = null;
    canvasDPadGesture = null;
    resetCursorMotion();
  }

  function remember() {
    undoStack.push(historySnapshot());
    if (undoStack.length > 120) {
      undoStack.shift();
    }
    redoStack = [];
  }

  function selectedPiece() {
    return state.pieces.find((piece) => piece.id === state.selectedId) || null;
  }

  function selectedPieces() {
    const selectedIds = new Set(state.selectedIds || [state.selectedId]);
    return state.pieces.filter((piece) => selectedIds.has(piece.id));
  }

  function setSelection(ids, primaryId = ids[0], message = "select") {
    finishEditGesture({ preserveRepeat: true });
    state.canvasGrabId = null;
    state.cornerTransform = null;
    cornerDPadGesture = null;
    canvasDPadGesture = null;
    const requestedIds = new Set(ids);
    const validIds = state.pieces.filter((piece) => requestedIds.has(piece.id)).map((piece) => piece.id);
    if (!validIds.length) {
      state.selectedId = null;
      state.selectedIds = [];
      state.lastAction = message;
      return true;
    }
    state.selectedId = validIds.includes(primaryId) ? primaryId : validIds[0];
    state.selectedIds = validIds;
    const primary = selectedPiece();
    const base = referenceBaseFor(primary);
    if (base) {
      state.activeBaseId = base.id;
    }
    state.lastAction = message;
    return true;
  }

  function selectedIndex() {
    return state.pieces.findIndex((piece) => piece.id === state.selectedId);
  }

  const CORNER_SIGNS = Object.freeze({
    nw: [-1, -1],
    ne: [1, -1],
    se: [1, 1],
    sw: [-1, 1],
  });
  const OPPOSITE_CORNER = Object.freeze({ nw: "se", ne: "sw", se: "nw", sw: "ne" });

  function rotateVector(x, y, degrees) {
    const radians = degrees * Math.PI / 180;
    const cosine = Math.cos(radians);
    const sine = Math.sin(radians);
    return {
      x: x * cosine - y * sine,
      y: x * sine + y * cosine,
    };
  }

  function pieceWorldCorners(piece) {
    const scaleX = piece.scaleX ?? piece.scale ?? 1;
    const scaleY = piece.scaleY ?? piece.scale ?? 1;
    return Object.fromEntries(Object.entries(CORNER_SIGNS).map(([corner, [signX, signY]]) => {
      const offset = rotateVector(
        signX * piece.width * scaleX / 2,
        signY * piece.height * scaleY / 2,
        piece.rotation || 0,
      );
      return [corner, { x: piece.x + offset.x, y: piece.y + offset.y }];
    }));
  }

  function pieceBounds(piece) {
    const corners = Object.values(pieceWorldCorners(piece));
    return {
      left: Math.min(...corners.map((corner) => corner.x)),
      right: Math.max(...corners.map((corner) => corner.x)),
      top: Math.min(...corners.map((corner) => corner.y)),
      bottom: Math.max(...corners.map((corner) => corner.y)),
    };
  }

  function boundsForPieces(pieces = selectedPieces()) {
    if (!pieces.length) {
      return null;
    }
    const bounds = pieces.map(pieceBounds);
    const result = {
      left: Math.min(...bounds.map((item) => item.left)),
      right: Math.max(...bounds.map((item) => item.right)),
      top: Math.min(...bounds.map((item) => item.top)),
      bottom: Math.max(...bounds.map((item) => item.bottom)),
    };
    result.x = (result.left + result.right) / 2;
    result.y = (result.top + result.bottom) / 2;
    return result;
  }

  function hoveredPiece() {
    const { x, y } = state.cursor;
    return [...state.pieces].reverse().find((piece) => {
      if (piece.hidden) {
        return false;
      }
      const scaleX = piece.scaleX ?? piece.scale ?? 1;
      const scaleY = piece.scaleY ?? piece.scale ?? 1;
      const angle = -(piece.rotation || 0) * Math.PI / 180;
      const offsetX = x - piece.x;
      const offsetY = y - piece.y;
      const localX = offsetX * Math.cos(angle) - offsetY * Math.sin(angle);
      const localY = offsetX * Math.sin(angle) + offsetY * Math.cos(angle);
      return Math.abs(localX) <= piece.width * scaleX / 2
        && Math.abs(localY) <= piece.height * scaleY / 2;
    }) || null;
  }

  function selectionCornerFrame(ignoreActiveFrame = false) {
    const pieces = selectedPieces();
    if (!pieces.length) return null;
    if (pieces.length === 1) return pieces[0];
    if (!ignoreActiveFrame && state.cornerTransform?.frame) return state.cornerTransform.frame;
    const rotation = selectedPiece()?.rotation || 0;
    const points = pieces.flatMap((piece) => Object.values(pieceWorldCorners(piece)))
      .map((point) => rotateVector(point.x, point.y, -rotation));
    const left = Math.min(...points.map((point) => point.x));
    const right = Math.max(...points.map((point) => point.x));
    const top = Math.min(...points.map((point) => point.y));
    const bottom = Math.max(...points.map((point) => point.y));
    const center = rotateVector((left + right) / 2, (top + bottom) / 2, rotation);
    return {
      id: state.selectedId, ...center, rotation,
      width: right - left, height: bottom - top, scaleX: 1, scaleY: 1,
    };
  }

  function cornerHandleAtCursor() {
    const pieces = selectedPieces();
    if (!pieces.length || state.canvasGrabId || state.boundsMode || state.pickerOpen) {
      return null;
    }
    const piece = selectionCornerFrame();
    const corners = pieceWorldCorners(piece);
    const threshold = 13 / Math.max(0.55, state.camera.zoom || 1);
    return Object.entries(corners)
      .map(([corner, point]) => ({
        piece,
        corner,
        point,
        distance: Math.hypot(state.cursor.x - point.x, state.cursor.y - point.y),
      }))
      .filter((candidate) => candidate.distance <= threshold)
      .sort((left, right) => left.distance - right.distance)[0] || null;
  }

  function piecesInMarquee(marquee) {
    if (!marquee) {
      return [];
    }
    const left = Math.min(marquee.start.x, marquee.end.x);
    const right = Math.max(marquee.start.x, marquee.end.x);
    const top = Math.min(marquee.start.y, marquee.end.y);
    const bottom = Math.max(marquee.start.y, marquee.end.y);
    return state.pieces.filter((piece) => {
      if (piece.hidden) {
        return false;
      }
      const bounds = pieceBounds(piece);
      return bounds.right >= left && bounds.left <= right
        && bounds.bottom >= top && bounds.top <= bottom;
    });
  }

  function clamp(value, minimum, maximum) {
    return Math.max(minimum, Math.min(maximum, value));
  }

  function svgElement(tag, attributes = {}) {
    const node = document.createElementNS(SVG_NS, tag);
    Object.entries(attributes).forEach(([name, value]) => node.setAttribute(name, String(value)));
    return node;
  }

  function pieceTransform(piece) {
    const scaleX = piece.scaleX ?? piece.scale ?? 1;
    const scaleY = piece.scaleY ?? piece.scale ?? 1;
    return `translate(${piece.x} ${piece.y}) rotate(${piece.rotation}) scale(${scaleX} ${scaleY})`;
  }

  function appendSurfaceVisuals(group, piece, surface) {
    const scaleX = Math.max(0.001, Math.abs(piece.scaleX ?? piece.scale ?? 1));
    const scaleY = Math.max(0.001, Math.abs(piece.scaleY ?? piece.scale ?? 1));
    const glyphTransform = (x, y) => (
      `translate(${x} ${y}) scale(${1 / scaleX} ${1 / scaleY})`
    );
    group.append(svgElement("line", {
      class: `piece-top ${surface.dropThrough ? "is-drop-through" : "is-solid"}`,
      x1: -piece.width / 2 + 5,
      x2: piece.width / 2 - 5,
      y1: -piece.height / 2 + 4,
      y2: -piece.height / 2 + 4,
    }));

    if (piece.kind !== "wall" && surface.leftLedge) {
      const marker = svgElement("g", {
        class: "surface-glyph",
        transform: glyphTransform(-piece.width / 2, -piece.height / 2),
      });
      marker.append(svgElement("circle", {
        class: "ledge-mark",
        "data-edge": "left",
        r: 6,
      }));
      group.append(marker);
    }
    if (piece.kind !== "wall" && surface.rightLedge) {
      const marker = svgElement("g", {
        class: "surface-glyph",
        transform: glyphTransform(piece.width / 2, -piece.height / 2),
      });
      marker.append(svgElement("circle", {
        class: "ledge-mark",
        "data-edge": "right",
        r: 6,
      }));
      group.append(marker);
    }
    if (surface.techable) {
      const marker = svgElement("g", {
        class: "surface-glyph techable-mark",
        transform: glyphTransform(0, 0),
        "aria-label": "Techable surface",
      });
      marker.append(svgElement("path", { d: "M 0 -7 L 8 0 L 0 7 L -8 0 Z" }));
      group.append(marker);
    }
  }

  function renderPiece(piece) {
    const surface = piece.surface || defaultSurface();
    const group = svgElement("g", {
      class: `stage-piece ${piece.kind}${piece.hidden ? " hidden-piece" : ""}`,
      "data-piece-id": piece.id,
      "data-selected": String((state.selectedIds || [state.selectedId]).includes(piece.id)),
      "data-primary": String(piece.id === state.selectedId),
      "data-mirrored": String(Boolean(piece.mirrored)),
      "data-drop-through": String(Boolean(surface.dropThrough)),
      "data-techable": String(Boolean(surface.techable)),
      "data-left-ledge": String(Boolean(surface.leftLedge)),
      "data-right-ledge": String(Boolean(surface.rightLedge)),
      "data-attached": String(Boolean(
        state.canvasGrabId && (state.selectedIds || []).includes(piece.id)
      )),
      transform: pieceTransform(piece),
    });
    const material = MATERIALS[surface.material] || MATERIALS[0];
    const body = svgElement("rect", {
      class: "piece-body",
      x: -piece.width / 2,
      y: -piece.height / 2,
      width: piece.width,
      height: piece.height,
      rx: piece.kind === "wall" ? 4 : 7,
      fill: surface.material === 0 ? piece.color : material.color,
    });
    const title = svgElement("title");
    title.textContent = piece.name;
    group.append(title, body);
    appendSurfaceVisuals(group, piece, surface);
    if ((state.selectedIds || [state.selectedId]).includes(piece.id)) {
      group.append(svgElement("rect", {
        class: `selection-ring${piece.id === state.selectedId ? " primary-selection" : " secondary-selection"}`,
        x: -piece.width / 2 - 9,
        y: -piece.height / 2 - 9,
        width: piece.width + 18,
        height: piece.height + 18,
        rx: 8,
      }));
    }
    if (piece.kind === "base") {
      const marker = svgElement("g", {
        class: `base-marker${piece.id === state.activeBaseId ? " is-active" : ""}`,
        transform: `translate(0 ${-piece.height / 2 - 17})`,
        "aria-hidden": "true",
      });
      marker.append(svgElement("path", { d: "M 0 -10 L 10 0 L 0 10 L -10 0 Z" }));
      group.append(marker);
    }
    return group;
  }

  function updateRenderedPieceTransforms(pieces) {
    const changed = new Map(pieces.map((piece) => [piece.id, piece]));
    piecesRoot.querySelectorAll(".stage-piece").forEach((element) => {
      const piece = changed.get(element.dataset.pieceId);
      if (piece) {
        element.setAttribute("transform", pieceTransform(piece));
      }
    });
  }

  function materialIndex(value) {
    const normalized = String(value || "native").toUpperCase();
    const index = MATERIALS.findIndex((material) => material.name === normalized);
    return index >= 0 ? index : 0;
  }

  function tractionIndex(value) {
    const numeric = Number(value);
    if (!Number.isFinite(numeric)) {
      return TRACTION_LEVELS.indexOf(1.0);
    }
    return TRACTION_LEVELS.reduce(
      (best, candidate, index) => (
        Math.abs(candidate - numeric) < Math.abs(TRACTION_LEVELS[best] - numeric) ? index : best
      ),
      0,
    );
  }

  function colorForId(id) {
    let hash = 0;
    for (const character of String(id)) {
      hash = ((hash << 5) - hash + character.charCodeAt(0)) | 0;
    }
    const colors = ["#7d91a2", "#8f6d82", "#c98d68", "#5a93a3", "#718b69", "#927d58", "#6f7d86"];
    return colors[Math.abs(hash) % colors.length];
  }

  function normalizeCatalogDefinition(definitionId, definition) {
    const block = definition?.block && typeof definition.block === "object" ? definition.block : {};
    const collision = definition?.collision && typeof definition.collision === "object"
      ? definition.collision
      : {};
    const sourceTransform = definition?.visual?.sourceTransform || {};
    const rawWidth = Math.abs(Number(block.width ?? sourceTransform.width ?? 52)) || 52;
    const rawHeight = Math.abs(Number(block.height ?? sourceTransform.height ?? 5)) || 5;
    const name = String(definition?.name || definitionId);
    const role = String(collision.role || definition?.visual?.role || "").toLowerCase();
    const exactBaseIds = new Set([
      "battlefield_base", "dream_land_base", "yoshis_story_base", "final_destination_base", "fountain_base",
    ]);
    const isBase = exactBaseIds.has(definitionId) || /\bbase\b/.test(name.toLowerCase()) || role.includes("playable base");
    const directions = Array.isArray(collision.directions) ? collision.directions : [];
    const isWall = !isBase && (
      rawHeight > rawWidth * 1.65
      || (directions.length > 0 && directions.every((direction) => /wall/.test(String(direction))))
    );
    const kind = isBase ? "base" : isWall ? "wall" : "platform";
    const ledge = Boolean(block.ledgeGrab ?? collision.ledgeGrab ?? isBase);
    const source = String(definition?.source?.stage || definition?.source?.project || "Authoring");
    return {
      definitionId,
      name,
      label: name.replace(/\s*\(Portable\)$/i, ""),
      source,
      kind,
      category: isBase ? "bases" : isWall ? "walls" : "platforms",
      width: clamp(rawWidth * 2, isWall ? 16 : 34, isBase ? 360 : 220),
      height: clamp(rawHeight * 2, isWall ? 44 : 14, isBase ? 190 : 150),
      color: String(block.color || colorForId(definitionId)),
      surfaceEditable: definition?.kind !== "decorative",
      defaultSurface: {
        dropThrough: Boolean(block.dropThrough ?? collision.dropThrough ?? false),
        techable: Boolean(block.techable ?? collision.techable ?? true),
        leftLedge: ledge,
        rightLedge: ledge,
        material: materialIndex(block.material ?? collision.material),
        traction: tractionIndex(block.traction ?? collision.traction),
      },
    };
  }

  async function loadCatalog() {
    if (state.catalogLoaded || state.catalogLoading) {
      return;
    }
    state.catalogLoading = true;
    render();
    try {
      const response = await window.fetch("/api/stages");
      if (!response.ok) {
        throw new Error(`catalog request returned ${response.status}`);
      }
      const payload = await response.json();
      const definitions = payload.component_definitions || {};
      const reusable = Object.entries(definitions)
        .filter(([, definition]) => definition?.reusable !== false)
        .map(([definitionId, definition]) => normalizeCatalogDefinition(definitionId, definition));
      const primitive = {
        definitionId: "primitive_solid",
        name: "Solid Surface",
        label: "Solid Surface",
        source: "Authoring",
        kind: "platform",
        category: "platforms",
        width: 104,
        height: 16,
        color: "#7f8994",
        surfaceEditable: true,
        defaultSurface: defaultSurface(1),
      };
      PALETTE = [primitive, ...reusable].sort((left, right) => (
        left.source.localeCompare(right.source) || left.name.localeCompare(right.name)
      ));
      state.catalogLoaded = true;
      state.catalogError = "";
      state.pickerIndex = 0;
      state.pickerPage = 0;
    } catch (error) {
      state.catalogError = `Using the five-piece offline sample: ${error.message}`;
    } finally {
      state.catalogLoading = false;
      render();
    }
  }

  function filteredCatalogParts() {
    const category = CATALOG_CATEGORIES[state.catalogCategoryIndex] || "all";
    let parts = PALETTE;
    if (category === "recent") {
      const order = new Map(state.recentIds.map((id, index) => [id, index]));
      parts = parts.filter((part) => order.has(part.definitionId))
        .sort((left, right) => order.get(left.definitionId) - order.get(right.definitionId));
    } else if (category === "favorites") {
      parts = parts.filter((part) => state.favoriteIds.includes(part.definitionId));
    } else if (category !== "all") {
      parts = parts.filter((part) => part.category === category);
    }
    return parts;
  }

  function currentCatalogPart() {
    const parts = filteredCatalogParts();
    if (!parts.length) {
      return null;
    }
    state.pickerIndex = clamp(state.pickerIndex, 0, parts.length - 1);
    return parts[state.pickerIndex];
  }

  function placementPart() {
    return PALETTE.find((part) => part.definitionId === state.pickerDefinitionId) || currentCatalogPart();
  }

  function renderPicker() {
    if (!state.pickerOpen) {
      return;
    }
    partPicker.dataset.phase = state.pickerPhase;
    catalogView.hidden = state.pickerPhase !== "catalog";
    placementView.hidden = state.pickerPhase !== "placement";
    if (state.pickerPhase === "placement") {
      const part = placementPart();
      const surface = state.pickerSurface;
      placementName.textContent = part?.name || "Piece preview";
      placementSource.textContent = `${part?.source || "Unknown source"} · ${part?.kind || "component"}`;
      document.querySelectorAll("[data-placement-property]").forEach((row) => {
        const property = row.dataset.placementProperty;
        const value = Boolean(surface?.[property]);
        row.classList.toggle("is-on", value);
        row.lastElementChild.textContent = value ? "ON" : "OFF";
      });
      placementMaterial.textContent = MATERIALS[surface?.material ?? 0].name;
      placementTraction.textContent = `${TRACTION_LEVELS[surface?.traction ?? 7].toFixed(2).replace(/0$/, "")}×`;
      return;
    }

    const parts = filteredCatalogParts();
    if (parts.length) {
      state.pickerIndex = clamp(state.pickerIndex, 0, parts.length - 1);
    } else {
      state.pickerIndex = 0;
    }
    state.pickerPage = Math.floor(state.pickerIndex / CATALOG_PAGE_SIZE);
    const pageCount = Math.max(1, Math.ceil(parts.length / CATALOG_PAGE_SIZE));
    const pageStart = state.pickerPage * CATALOG_PAGE_SIZE;
    const visibleParts = parts.slice(pageStart, pageStart + CATALOG_PAGE_SIZE);
    pickerItems.replaceChildren();
    visibleParts.forEach((part, visibleIndex) => {
      const absoluteIndex = pageStart + visibleIndex;
      const item = document.createElement("div");
      item.className = `picker-item${absoluteIndex === state.pickerIndex ? " is-selected" : ""}`;
      item.dataset.pickerIndex = String(absoluteIndex);
      item.dataset.definitionId = part.definitionId;
      item.setAttribute("aria-label", `${part.name}, ${part.source}`);
      const swatch = document.createElement("div");
      swatch.className = `part-swatch ${part.kind}`;
      swatch.style.setProperty("--swatch-color", part.color);
      swatch.style.setProperty("--part-aspect", String(clamp(part.width / part.height, 0.18, 7)));
      item.append(swatch);
      if (state.favoriteIds.includes(part.definitionId)) {
        const favorite = document.createElement("span");
        favorite.className = "favorite-mark";
        favorite.textContent = "★";
        item.append(favorite);
      }
      pickerItems.append(item);
    });
    if (!visibleParts.length) {
      const empty = document.createElement("div");
      empty.className = "catalog-empty";
      empty.textContent = state.catalogLoading ? "Loading pieces…" : "No pieces in this category";
      pickerItems.append(empty);
    }
    const selected = currentCatalogPart();
    catalogPage.textContent = `${state.pickerPage + 1} / ${pageCount}`;
    catalogCategory.textContent = `${(
      CATALOG_CATEGORIES[state.catalogCategoryIndex] || "all"
    ).toUpperCase()}`;
    catalogSelectionName.textContent = selected?.name || "No piece";
    catalogSelectionBadges.replaceChildren();
    if (selected) {
      const surface = selected.defaultSurface || defaultSurface();
      const ledges = Number(surface.leftLedge) + Number(surface.rightLedge);
      const traction = TRACTION_LEVELS[surface.traction];
      [
        selected.surfaceEditable === false ? "DECORATIVE" : surface.dropThrough ? "DROP" : "SOLID",
        `${ledges} LEDGE${ledges === 1 ? "" : "S"}`,
        MATERIALS[surface.material]?.name || "NATIVE",
        `${Number.isFinite(traction) ? traction : 1}×`,
      ].forEach((textValue) => {
        const badge = document.createElement("span");
        badge.textContent = textValue;
        catalogSelectionBadges.append(badge);
      });
    }
  }

  function renderPickerPreview() {
    partPreviewRoot.replaceChildren();
    if (!state.pickerOpen || state.pickerPhase !== "placement") {
      return;
    }
    const part = placementPart();
    if (!part) {
      return;
    }
    const group = svgElement("g", {
      class: "part-preview-ghost",
      "data-drop-through": String(Boolean(state.pickerSurface.dropThrough)),
      "data-techable": String(Boolean(state.pickerSurface.techable)),
      "data-left-ledge": String(Boolean(state.pickerSurface.leftLedge)),
      "data-right-ledge": String(Boolean(state.pickerSurface.rightLedge)),
      transform: pickerPreviewTransform(),
    });
    group.append(svgElement("rect", {
      class: "piece-body",
      x: -part.width / 2,
      y: -part.height / 2,
      width: part.width,
      height: part.height,
      rx: part.kind === "wall" ? 4 : 7,
      fill: part.color,
    }));
    appendSurfaceVisuals(group, {
      ...part,
      scaleX: state.pickerScaleX,
      scaleY: state.pickerScaleY,
    }, state.pickerSurface);
    group.append(
      svgElement("line", {
        class: "preview-crosshair",
        x1: -part.width / 2 - 12,
        x2: part.width / 2 + 12,
        y1: 0,
        y2: 0,
      }),
      svgElement("line", {
        class: "preview-crosshair",
        x1: 0,
        x2: 0,
        y1: -part.height / 2 - 12,
        y2: part.height / 2 + 12,
      }),
    );
    partPreviewRoot.append(group);
  }

  function controlsVisible() {
    if (state.pickerOpen && state.pickerPhase === "catalog") {
      return false;
    }
    return inputHeld("z");
  }

  function currentControlReferenceContext() {
    if (state.boundsMode) {
      return "bounds";
    }
    if (state.pickerOpen && state.pickerPhase === "catalog") {
      return "library";
    }
    if (state.pickerOpen && state.pickerPhase === "placement") {
      return "placement";
    }
    return "canvas";
  }

  function controlReferenceGlyph(type) {
    const glyph = document.createElement("span");
    if (type === "plus") {
      glyph.className = "crt-reference-plus";
      glyph.textContent = "+";
      return glyph;
    }
    if (type === "stick") {
      glyph.className = "stick-glyph";
      glyph.append(document.createElement("span"));
      return glyph;
    }
    if (type === "cstick") {
      glyph.className = "cstick-glyph";
      glyph.textContent = "C";
      return glyph;
    }
    if (type === "dpad") {
      glyph.className = "dpad-glyph";
      glyph.append(document.createElement("i"));
      return glyph;
    }
    if (["l", "r", "l/r"].includes(type)) {
      glyph.className = "trigger-cap";
      glyph.textContent = type === "l/r" ? "L / R" : type.toUpperCase();
      return glyph;
    }
    if (type === "z") {
      glyph.className = "z-cap";
      glyph.textContent = "Z";
      return glyph;
    }
    if (type === "start") {
      glyph.className = "start-cap";
      glyph.textContent = "START";
      return glyph;
    }
    glyph.className = `gc-button button-${type}`;
    glyph.textContent = ["x", "y"].includes(type) ? type.toUpperCase() : "";
    return glyph;
  }

  function renderControlReference() {
    crtControlsReference.hidden = !state.buttonReferenceOpen;
    if (!state.buttonReferenceOpen) {
      return;
    }
    const context = state.buttonReferenceContext;
    const deck = CONTROL_REFERENCE_DECKS[context] || CONTROL_REFERENCE_DECKS.canvas;
    crtControlsReference.dataset.context = context;
    crtControlsReferenceTitle.textContent = deck.title;
    const bodyDragging = context === "canvas" && Boolean(state.canvasGrabId);
    const cornering = context === "canvas" && Boolean(state.cornerTransform);
    const cornerTargeted = context === "canvas" && Boolean(cornerHandleAtCursor());
    const canvasTargeted = context === "canvas" && Boolean(hoveredPiece());
    const directManipulation = bodyDragging || cornering;
    const cornerRotating = cornering && state.cornerTransform.mode === "rotate";
    const commands = deck.commands.filter((command) => (
      !command.hideDuringCorner || !cornering
    ) && (
      !command.when
      || (command.when === "carrying" && directManipulation)
      || (command.when === "free" && !directManipulation)
    ));
    crtControlsReferenceGrid.replaceChildren(...commands.map((command) => {
      let commandLabel = command.label;
      if (command.dynamic === "canvas-motion") {
        commandLabel = cornering
          ? cornerRotating ? "ORBIT" : "RESIZE"
          : bodyDragging ? "DRAG" : "CURSOR";
      } else if (command.dynamic === "canvas-a") {
        commandLabel = directManipulation
          ? "RELEASE TO SET"
          : cornerTargeted
            ? "HOLD RESIZE"
            : canvasTargeted ? "SELECT / HOLD DRAG" : "BOX / CLEAR";
      } else if (command.dynamic === "canvas-x") {
        commandLabel = cornering
          ? cornerRotating ? "RELEASE X · RESIZE" : "HOLD X · ORBIT TURN"
          : "DUPLICATE";
      } else if (command.dynamic === "canvas-micro") {
        commandLabel = cornerRotating ? "TURN 1°" : "MICRO .25";
      } else if (command.dynamic === "canvas-dpad") {
        commandLabel = cornerRotating ? "TURN 5°" : "STEP 1";
      } else if (command.dynamic === "canvas-fast") {
        commandLabel = cornerRotating ? "TURN 15°" : "FAST 5";
      }
      const card = document.createElement("div");
      card.className = "crt-reference-card";
      card.setAttribute("aria-label", commandLabel);
      const glyphs = document.createElement("span");
      glyphs.className = "crt-reference-glyphs";
      glyphs.setAttribute("aria-hidden", "true");
      glyphs.append(...command.glyphs.map(controlReferenceGlyph));
      const label = document.createElement("strong");
      label.textContent = commandLabel;
      card.append(glyphs, label);
      return card;
    }));
  }

  function toggleControlReference(force) {
    finishEditGesture();
    canvasDPadGesture = null;
    state.layoutAxis = null;
    layoutCommandLatch = false;
    const nextOpen = typeof force === "boolean" ? force : !state.buttonReferenceOpen;
    if (nextOpen) {
      state.buttonReferenceContext = currentControlReferenceContext();
      state.selectionMarquee = null;
      window.clearTimeout(toastTimer);
      actionToast.textContent = "";
    }
    state.buttonReferenceOpen = nextOpen;
    resetCursorMotion(nextOpen ? null : window.performance.now());
    render();
  }

  function cameraMode() {
    return inputHeld("q") && inputHeld("e")
      && !state.buttonReferenceOpen
      && !state.boundsMode
      && !state.pickerOpen
      && selectedPieces().length === 0;
  }

  function stageBases({ includeHidden = false } = {}) {
    return state.pieces.filter(
      (piece) => piece.kind === "base" && (includeHidden || !piece.hidden),
    );
  }

  function exactBaseById(id) {
    return id
      ? stageBases({ includeHidden: true }).find((base) => base.id === id) || null
      : null;
  }

  function referenceBaseFor(piece = selectedPiece()) {
    const bases = stageBases({ includeHidden: true });
    if (!bases.length) {
      return null;
    }
    const owned = exactBaseById(piece?.baseId);
    if (owned) {
      return owned;
    }
    const active = exactBaseById(state.activeBaseId);
    if (active) {
      return active;
    }
    return bases.length === 1 ? bases[0] : null;
  }

  function blastAxisX() {
    return (state.blastZone.left + state.blastZone.right) / 2;
  }

  function resolveBaseForSelection(pieces = selectedPieces()) {
    if (!pieces.length) {
      return null;
    }
    const ownerIds = pieces.map((piece) => {
      if (piece.kind === "base") {
        return piece.id;
      }
      return exactBaseById(piece.baseId)?.id || null;
    });
    const explicitOwnerIds = new Set(ownerIds.filter(Boolean));
    const mixesOwnedAndOwnerless = explicitOwnerIds.size > 0
      && ownerIds.some((ownerId) => ownerId === null);
    if (explicitOwnerIds.size > 1 || mixesOwnedAndOwnerless) {
      return null;
    }
    if (explicitOwnerIds.size === 1) {
      return exactBaseById([...explicitOwnerIds][0]);
    }
    return referenceBaseFor(pieces[0]);
  }

  function selectionAnchor(pieces = selectedPieces()) {
    if (!pieces.length) {
      return null;
    }
    const primary = selectedPiece();
    if (pieces.length === 1
      || (primary?.kind === "base" && pieces.some((piece) => piece.id === primary.id))) {
      const anchorPiece = pieces.length === 1 ? pieces[0] : primary;
      return { x: anchorPiece.x, y: anchorPiece.y };
    }
    const bounds = boundsForPieces(pieces);
    return bounds ? { x: bounds.x, y: bounds.y } : null;
  }

  function clampGroupTranslation(pieces, desiredX, desiredY) {
    if (!pieces.length) {
      return { x: 0, y: 0 };
    }
    const minimumX = Math.max(...pieces.map((piece) => 38 - piece.x));
    const maximumX = Math.min(...pieces.map((piece) => 602 - piece.x));
    const minimumY = Math.max(...pieces.map((piece) => 58 - piece.y));
    const maximumY = Math.min(...pieces.map((piece) => 432 - piece.y));
    return {
      x: clamp(desiredX, minimumX, maximumX),
      y: clamp(desiredY, minimumY, maximumY),
    };
  }

  function exactGroupTranslation(pieces, desiredX, desiredY) {
    const clamped = clampGroupTranslation(pieces, desiredX, desiredY);
    const epsilon = 0.001;
    return Math.abs(clamped.x - desiredX) < epsilon
      && Math.abs(clamped.y - desiredY) < epsilon
      ? { x: desiredX, y: desiredY }
      : null;
  }

  function translatePieces(pieces, deltaX, deltaY) {
    pieces.forEach((piece) => {
      piece.x = Math.round((piece.x + deltaX) * 1000) / 1000;
      piece.y = Math.round((piece.y + deltaY) * 1000) / 1000;
    });
    state.lastTranslation = {
      deltaX,
      deltaY,
      pieceIds: pieces.map((piece) => piece.id),
    };
  }

  function nextGridLine(value, origin, step, direction) {
    if (!direction) {
      return value;
    }
    const units = (value - origin) / step;
    const epsilon = 1e-6;
    if (direction > 0) {
      return origin + (Math.floor(units + epsilon) + 1) * step;
    }
    return origin + (Math.ceil(units - epsilon) - 1) * step;
  }

  function gridMoveAvailable() {
    return !state.buttonReferenceOpen
      && !state.boundsMode
      && !(state.pickerOpen && state.pickerPhase === "catalog")
      && !cameraMode();
  }

  function snapGridState() {
    const placementGrid = Boolean(
      state.pickerOpen
        && state.pickerPhase === "placement"
        && inputHeld("e")
        && !inputHeld("q")
        && [...D_PAD_KEYS].some((key) => inputHeld(key)),
    );
    const canvasGrid = Boolean(
      !state.pickerOpen
        && state.canvasGrabId
        && inputHeld("e")
        && !inputHeld("q")
        && [...D_PAD_KEYS].some((key) => inputHeld(key)),
    );
    return {
      active: Boolean((placementGrid || canvasGrid) && gridMoveAvailable()),
      step: GRID_SIZE_UNITS,
      stepPixels: GRID_STEP_PIXELS,
      origin: { ...STAGE_ORIGIN },
      reference: "stage",
    };
  }

  function nudgeSelectionOnGrid(dx, dy, withAnnouncement = false) {
    if ((!dx && !dy) || !gridMoveAvailable()) {
      return false;
    }
    if (state.pickerOpen && state.pickerPhase === "placement") {
      const nextX = nextGridLine(
        state.pickerPosition.x,
        STAGE_ORIGIN.x,
        GRID_STEP_PIXELS,
        dx,
      );
      const nextY = nextGridLine(
        state.pickerPosition.y,
        STAGE_ORIGIN.y,
        GRID_STEP_PIXELS,
        dy,
      );
      if (nextX < 38 || nextX > 602 || nextY < 58 || nextY > 432) {
        if (withAnnouncement) {
          announce("Edge");
        }
        return false;
      }
      const deltaX = nextX - state.pickerPosition.x;
      const deltaY = nextY - state.pickerPosition.y;
      state.pickerPosition.x = nextX;
      state.pickerPosition.y = nextY;
      state.lastTranslation = {
        deltaX,
        deltaY,
        pieceIds: ["placement-draft"],
      };
      state.lastAction = "fast placement";
      updatePickerPreviewTransform();
      if (withAnnouncement) {
        announce("Fast move · 5 units");
      }
      return true;
    }

    const selected = selectedPieces();
    const carriedPiece = state.pieces.find((piece) => piece.id === state.canvasGrabId) || null;
    const anchor = carriedPiece
      ? { x: carriedPiece.x, y: carriedPiece.y }
      : selectionAnchor(selected);
    if (!anchor) {
      if (withAnnouncement) {
        announce("Select a piece first");
      }
      return false;
    }
    const desiredX = dx
      ? nextGridLine(anchor.x, STAGE_ORIGIN.x, GRID_STEP_PIXELS, dx) - anchor.x
      : 0;
    const desiredY = dy
      ? nextGridLine(anchor.y, STAGE_ORIGIN.y, GRID_STEP_PIXELS, dy) - anchor.y
      : 0;
    const affected = carriedPiece ? carriedPieces() : selected;
    const delta = exactGroupTranslation(affected, desiredX, desiredY);
    const cursorCanMove = !carriedPiece || (
      state.cursor.x + desiredX >= 22
        && state.cursor.x + desiredX <= 618
        && state.cursor.y + desiredY >= 38
        && state.cursor.y + desiredY <= 442
    );
    if (!delta || !cursorCanMove) {
      if (withAnnouncement) {
        announce("Edge");
      }
      return false;
    }
    beginEditGesture();
    gridGestureActive = true;
    translatePieces(affected, delta.x, delta.y);
    if (carriedPiece) {
      state.cursor.x += delta.x;
      state.cursor.y += delta.y;
      screen.dataset.cursorX = String(state.cursor.x);
      screen.dataset.cursorY = String(state.cursor.y);
      cursorPositionUpdates += 1;
    }
    state.dirty = true;
    state.lastAction = "fast move";
    render();
    if (withAnnouncement) {
      announce("Fast move · 5 units");
    }
    return true;
  }

  function centerLayoutTarget(kind) {
    const placementDraft = state.pickerOpen && state.pickerPhase === "placement";
    const selected = selectedPieces();
    const base = placementDraft
      ? referenceBaseFor(selectedPiece())
      : resolveBaseForSelection(selected);
    const targetX = kind === "stage"
      ? STAGE_ORIGIN.x
      : kind === "blast"
        ? blastAxisX()
        : base?.x;
    if (!Number.isFinite(targetX)) {
      announce(kind === "base" ? "No single owning base" : "Nothing to align");
      return false;
    }
    state.layoutAxis = {
      kind,
      x: targetX,
      baseId: kind === "base" ? base?.id || null : null,
    };

    if (placementDraft) {
      if (targetX < 38 || targetX > 602) {
        render();
        announce(`${kind.toUpperCase()} center blocked`);
        return false;
      }
      const deltaX = targetX - state.pickerPosition.x;
      state.pickerPosition.x = targetX;
      state.lastTranslation = {
        deltaX,
        deltaY: 0,
        pieceIds: ["placement-draft"],
      };
      state.lastAction = `center ${kind}`;
      render();
      announce(`${kind.toUpperCase()} center`);
      return true;
    }

    const carriedPiece = state.pieces.find((piece) => piece.id === state.canvasGrabId) || null;
    const anchor = carriedPiece
      ? { x: carriedPiece.x, y: carriedPiece.y }
      : selectionAnchor(selected);
    if (!anchor) {
      render();
      announce("Select a piece first");
      return false;
    }
    const affected = selected;
    const desiredX = targetX - anchor.x;
    if (Math.abs(desiredX) < 0.001) {
      state.lastTranslation = {
        deltaX: 0,
        deltaY: 0,
        pieceIds: affected.map((piece) => piece.id),
      };
      render();
      announce(`Already on ${kind.toUpperCase()} center`);
      return true;
    }
    const delta = exactGroupTranslation(affected, desiredX, 0);
    const cursorCanMove = !carriedPiece
      || (state.cursor.x + desiredX >= 22 && state.cursor.x + desiredX <= 618);
    if (!delta || !cursorCanMove) {
      render();
      announce(`${kind.toUpperCase()} center blocked`);
      return false;
    }
    mutate(`Centered · ${kind}`, () => {
      translatePieces(affected, delta.x, 0);
      if (carriedPiece) {
        state.cursor.x += delta.x;
        cursorPositionUpdates += 1;
      }
      state.layoutAxis = {
        kind,
        x: targetX,
        baseId: kind === "base" ? base?.id || null : null,
      };
    }, { preserveAttachment: true });
    return true;
  }

  function activeSurface() {
    if (state.pickerOpen && state.pickerPhase === "placement") {
      return state.pickerSurface;
    }
    return selectedPiece()?.surface || null;
  }

  function activeSurfaceTarget() {
    if (state.pickerOpen && state.pickerPhase === "placement") {
      return {
        y: state.pickerPosition.y,
        draft: true,
        hidden: false,
      };
    }
    const piece = selectedPiece();
    return piece ? {
      y: piece.y,
      draft: false,
      hidden: Boolean(piece.hidden),
    } : null;
  }

  function renderLayoutAxisIndicator() {
    const showLayoutAxis = Boolean(
      state.layoutAxis
        && inputHeld("z")
        && !state.buttonReferenceOpen
        && !state.boundsMode
        && !(state.pickerOpen && state.pickerPhase === "catalog"),
    );
    layoutAxisOverlay.toggleAttribute("hidden", !showLayoutAxis);
    layoutAxisOverlay.dataset.axis = showLayoutAxis ? state.layoutAxis.kind : "none";
    layoutAxis.toggleAttribute("hidden", !showLayoutAxis);
    if (showLayoutAxis) {
      layoutAxis.setAttribute("x1", String(state.layoutAxis.x));
      layoutAxis.setAttribute("x2", String(state.layoutAxis.x));
      layoutAxisMarker.setAttribute("cx", String(state.layoutAxis.x));
    } else {
      layoutAxisMarker.setAttribute("cx", String(STAGE_ORIGIN.x));
    }
    layoutAxisMarker.setAttribute("cy", String(STAGE_ORIGIN.y));
    screen.dataset.gridVisible = "false";
    screen.dataset.layoutAxis = showLayoutAxis ? state.layoutAxis.kind : "none";
  }

  function renderStageTools() {
    renderLayoutAxisIndicator();
    const bounds = state.blastZone;
    blastZoneElement.setAttribute("x", String(bounds.left));
    blastZoneElement.setAttribute("y", String(bounds.top));
    blastZoneElement.setAttribute("width", String(bounds.right - bounds.left));
    blastZoneElement.setAttribute("height", String(bounds.bottom - bounds.top));
    blastZoneElement.classList.toggle("is-active", state.boundsMode);
    blastZoneHandles.toggleAttribute("hidden", !state.boundsMode);
    const handlePositions = {
      left: [bounds.left, (bounds.top + bounds.bottom) / 2],
      top: [(bounds.left + bounds.right) / 2, bounds.top],
      right: [bounds.right, (bounds.top + bounds.bottom) / 2],
      bottom: [(bounds.left + bounds.right) / 2, bounds.bottom],
    };
    blastZoneHandles.querySelectorAll("circle").forEach((handle) => {
      const [x, y] = handlePositions[handle.dataset.edge];
      handle.setAttribute("cx", String(x));
      handle.setAttribute("cy", String(y));
    });
    const base = resolveBaseForSelection();
    const showAxis = Boolean(
      base
        && selectedPiece()
        && inputHeld("e")
        && !inputHeld("q")
        && inputHeld("x")
        && !state.boundsMode
        && !state.pickerOpen,
    );
    symmetryAxis.toggleAttribute("hidden", !showAxis);
    if (base) {
      symmetryAxis.setAttribute("x1", String(base.x));
      symmetryAxis.setAttribute("x2", String(base.x));
    }
    renderSelectionTools();
  }

  function renderSelectionTools() {
    const pieces = selectedPieces();
    const groupBounds = boundsForPieces(pieces);
    const showGroup = Boolean(
      groupBounds && pieces.length > 1 && !state.boundsMode && !state.pickerOpen,
    );
    groupSelectionOverlay.toggleAttribute("hidden", !showGroup);
    groupSelectionOverlay.dataset.count = String(pieces.length);
    groupSelectionOverlay.dataset.primaryId = state.selectedId || "";
    if (showGroup) {
      const padding = 12;
      const pivot = editGesturePivot || { x: groupBounds.x, y: groupBounds.y };
      groupSelectionBox.setAttribute("x", String(groupBounds.left - padding));
      groupSelectionBox.setAttribute("y", String(groupBounds.top - padding));
      groupSelectionBox.setAttribute("width", String(groupBounds.right - groupBounds.left + padding * 2));
      groupSelectionBox.setAttribute("height", String(groupBounds.bottom - groupBounds.top + padding * 2));
      groupPivotHorizontal.setAttribute("x1", String(pivot.x - 10));
      groupPivotHorizontal.setAttribute("x2", String(pivot.x + 10));
      groupPivotHorizontal.setAttribute("y1", String(pivot.y));
      groupPivotHorizontal.setAttribute("y2", String(pivot.y));
      groupPivotVertical.setAttribute("x1", String(pivot.x));
      groupPivotVertical.setAttribute("x2", String(pivot.x));
      groupPivotVertical.setAttribute("y1", String(pivot.y - 10));
      groupPivotVertical.setAttribute("y2", String(pivot.y + 10));
      groupSelectionPivot.setAttribute("cx", String(pivot.x));
      groupSelectionPivot.setAttribute("cy", String(pivot.y));
    }

    const cornerPiece = selectionCornerFrame();
    const showCorners = Boolean(
      cornerPiece
        && !state.canvasGrabId
        && !state.boundsMode
        && !state.pickerOpen
        && !state.buttonReferenceOpen,
    );
    if (cornerTransformOverlay) {
      cornerTransformOverlay.toggleAttribute("hidden", !showCorners);
      cornerTransformOverlay.dataset.active = String(Boolean(state.cornerTransform));
      cornerTransformOverlay.dataset.mode = state.cornerTransform?.mode || "idle";
      cornerTransformOverlay.style.setProperty(
        "--corner-ui-scale",
        String(1 / Math.max(0.55, state.camera.zoom || 1)),
      );
      if (showCorners) {
        const corners = pieceWorldCorners(cornerPiece);
        const hotCorner = state.cornerTransform?.activeCorner || cornerHandleAtCursor()?.corner || "";
        cornerTransformHandles.forEach((handle) => {
          const point = corners[handle.dataset.corner];
          handle.setAttribute("transform", `translate(${point.x} ${point.y})`);
          handle.dataset.hot = String(handle.dataset.corner === hotCorner);
          handle.dataset.active = String(
            handle.dataset.corner === state.cornerTransform?.activeCorner,
          );
          handle.dataset.pinned = String(
            handle.dataset.corner === state.cornerTransform?.pinnedCorner,
          );
        });
      }
    }
    if (cornerRotationOrbit) {
      const rotating = Boolean(
        showCorners && state.cornerTransform?.mode === "rotate" && state.cornerTransform.pin,
      );
      cornerRotationOrbit.toggleAttribute("hidden", !rotating);
      if (rotating) {
        const activePoint = pieceWorldCorners(cornerPiece)[state.cornerTransform.activeCorner];
        cornerRotationOrbit.setAttribute("cx", String(state.cornerTransform.pin.x));
        cornerRotationOrbit.setAttribute("cy", String(state.cornerTransform.pin.y));
        cornerRotationOrbit.setAttribute("r", String(Math.hypot(
          activePoint.x - state.cornerTransform.pin.x,
          activePoint.y - state.cornerTransform.pin.y,
        )));
      }
    }
    if (pinnedAnchorMarker) {
      const pin = state.cornerTransform?.pin || null;
      pinnedAnchorMarker.toggleAttribute("hidden", !showCorners || !pin);
      if (showCorners && pin) {
        pinnedAnchorMarker.setAttribute("transform", `translate(${pin.x} ${pin.y})`);
      }
    }

    const showCursor = !state.boundsMode
      && !state.pickerOpen
      && !state.buttonReferenceOpen;
    const hovered = showCursor ? hoveredPiece() : null;
    const hoveredCorner = showCursor ? cornerHandleAtCursor() : null;
    selectionCursor.toggleAttribute("hidden", !showCursor);
    selectionCursor.classList.toggle("has-target", Boolean(hovered));
    selectionCursor.classList.toggle("has-corner", Boolean(hoveredCorner || state.cornerTransform));
    selectionCursor.setAttribute("transform", `translate(${state.cursor.x} ${state.cursor.y})`);
    selectionCursor.dataset.hoveredId = hovered?.id || "";
    selectionCursor.dataset.targetId = hovered?.id || "";
    selectionCursor.dataset.corner = state.cornerTransform?.activeCorner || hoveredCorner?.corner || "";
    selectionCursor.dataset.speed = cursorSpeedMode();
    selectionCursor.dataset.attached = String(Boolean(state.canvasGrabId));
    selectionCursor.classList.toggle("is-attached", Boolean(state.canvasGrabId));
    selectionCursor.classList.toggle("is-moving", Math.hypot(cursorVelocity.x, cursorVelocity.y) >= 1);

    const marquee = showCursor ? state.selectionMarquee : null;
    selectionMarquee.toggleAttribute("hidden", !marquee);
    if (marquee) {
      selectionMarquee.setAttribute("x", String(Math.min(marquee.start.x, marquee.end.x)));
      selectionMarquee.setAttribute("y", String(Math.min(marquee.start.y, marquee.end.y)));
      selectionMarquee.setAttribute("width", String(Math.abs(marquee.end.x - marquee.start.x)));
      selectionMarquee.setAttribute("height", String(Math.abs(marquee.end.y - marquee.start.y)));
    }
  }

  function publicSnapshot() {
    const piece = selectedPiece();
    const selectionBounds = boundsForPieces();
    return deepCopy({
      keyboardMap: KEYBOARD_MAP,
      gamepad: gamepadState,
      selectedId: state.selectedId,
      primarySelectedId: state.selectedId,
      selectedIds: state.selectedIds,
      selectionCount: selectedPieces().length,
      selectedPieces: selectedPieces(),
      pieces: state.pieces,
      selectionBounds,
      selectionPivot: selectionBounds
        ? { x: selectionBounds.x, y: selectionBounds.y }
        : null,
      selectedIndex: selectedIndex(),
      pieceCount: state.pieces.length,
      baseCount: stageBases().length,
      selected: piece,
      activeBaseId: state.activeBaseId,
      camera: state.camera,
      blastZone: state.blastZone,
      boundsMode: state.boundsMode,
      bodyDragActive: Boolean(state.canvasGrabId),
      canvasGrabActive: Boolean(state.canvasGrabId),
      snapGrid: snapGridState(),
      gridVisible: false,
      layoutAxis: state.layoutAxis,
      lastTranslation: state.lastTranslation,
      controlReferenceVisible: state.buttonReferenceOpen,
      controlReferenceContext: state.buttonReferenceContext,
      cursor: state.cursor,
      cursorMotion: {
        velocity: {
          x: Math.round(cursorVelocity.x * 1000) / 1000,
          y: Math.round(cursorVelocity.y * 1000) / 1000,
        },
        speedMode: cursorSpeedMode(),
        maxSpeed: cursorMaxSpeed(),
        positionUpdates: cursorPositionUpdates,
      },
      cStickGesture,
      cursorHoveredId: !state.boundsMode && !state.pickerOpen
        ? hoveredPiece()?.id || null
        : null,
      cornerTransform: state.cornerTransform
        ? {
          active: true,
          pieceId: state.cornerTransform.pieceId,
          activeCorner: state.cornerTransform.activeCorner,
          pinnedCorner: state.cornerTransform.pinnedCorner,
          pin: state.cornerTransform.pin,
          mode: state.cornerTransform.mode,
        }
        : {
          active: false,
          pieceId: null,
          activeCorner: null,
          pinnedCorner: null,
          pin: null,
          mode: null,
        },
      cornerHandles: selectionCornerFrame()
        ? pieceWorldCorners(selectionCornerFrame())
        : null,
      selectionMarquee: state.selectionMarquee,
      dirty: state.dirty,
      helpVisible: controlsVisible(),
      pickerVisible: state.pickerOpen,
      pickerPhase: state.pickerPhase,
      pickerPosition: state.pickerPosition,
      placementNudge: {
        stepUnits: PLACEMENT_NUDGE_UNITS,
        stepPixels: PLACEMENT_NUDGE_PIXELS,
        microUnits: PLACEMENT_MICRO_UNITS,
        microPixels: PLACEMENT_MICRO_PIXELS,
      },
      pickerRotation: state.pickerRotation,
      pickerScaleX: state.pickerScaleX,
      pickerScaleY: state.pickerScaleY,
      pickerSurface: state.pickerSurface,
      pickerDefinitionId: state.pickerDefinitionId,
      catalogLoaded: state.catalogLoaded,
      catalogCount: PALETTE.length,
      catalogFilteredCount: filteredCatalogParts().length,
      catalogRenderedCount: pickerItems.children.length,
      catalogCategory: CATALOG_CATEGORIES[state.catalogCategoryIndex],
      undoDepth: undoStack.length,
      redoDepth: redoStack.length,
      lastAction: state.lastAction,
    });
  }

  function updatePropertyRows(surface) {
    document.querySelectorAll(".property-row").forEach((row) => {
      const property = row.dataset.property;
      const isOn = Boolean(surface?.[property]);
      row.classList.toggle("is-on", isOn);
      const value = row.querySelector(".property-state");
      if (value) {
        value.textContent = surface ? (isOn ? "ON" : "OFF") : "N/A";
      }
    });
    if (surface) {
      materialReadout.textContent = MATERIALS[surface.material]?.name || "—";
      const traction = TRACTION_LEVELS[surface.traction];
      tractionReadout.textContent = Number.isFinite(traction)
        ? `${traction.toFixed(2).replace(/0$/, "")}×`
        : "—";
    } else {
      materialReadout.textContent = "—";
      tractionReadout.textContent = "—";
    }
  }

  function renderSurfaceInspector(surface, visible) {
    const target = activeSurfaceTarget();
    const targetScreenY = target
      ? 240 + state.camera.y + (target.y - 240) * state.camera.zoom
      : 240;
    const dock = targetScreenY >= 240 ? "top" : "bottom";
    surfaceInspector.hidden = !visible;
    surfaceInspector.setAttribute(
      "aria-label",
      target ? "Surface properties" : "No selection",
    );
    surfaceInspector.dataset.dock = dock;
    screen.dataset.surfaceInspectorVisible = String(visible);
    screen.dataset.surfaceInspectorDock = dock;
    if (!visible) {
      return;
    }

    surfaceInspectorName.textContent = "SURFACE";

    const hasSurface = Boolean(surface);
    surfaceInspectorGrid.hidden = !hasSurface;
    surfaceInspectorEmpty.hidden = hasSurface;
    if (!hasSurface) {
      surfaceInspectorEmptyTitle.textContent = target
        ? "NO SURFACE"
        : "NO SELECTION";
      surfaceInspectorEmptyCopy.textContent = target
        ? "NO COLLISION DATA"
        : "A SELECT / BOX";
      return;
    }

    surfaceInspector.querySelectorAll("[data-inspector-property]").forEach((row) => {
      const property = row.dataset.inspectorProperty;
      const isOn = Boolean(surface[property]);
      const value = row.querySelector(".surface-inspector-state");
      row.classList.toggle("is-on", isOn);
      row.dataset.state = isOn ? "on" : "off";
      if (value) {
        value.textContent = isOn ? "ON" : "OFF";
      }
    });

    const material = MATERIALS[surface.material];
    const traction = TRACTION_LEVELS[surface.traction];
    const tractionIndex = Number.isFinite(traction) ? surface.traction : 0;
    const tractionPercent = TRACTION_LEVELS.length > 1
      ? (tractionIndex / (TRACTION_LEVELS.length - 1)) * 100
      : 100;
    surfaceInspectorMaterial.textContent = material?.name || "—";
    surfaceInspectorTraction.textContent = Number.isFinite(traction)
      ? `${traction.toFixed(2)}×`
      : "—";
    surfaceInspector.style.setProperty("--traction-level", `${tractionPercent}%`);
    surfaceInspectorTractionMeter.setAttribute("aria-valuenow", String(traction ?? 0));
    surfaceInspectorTractionMeter.setAttribute(
      "aria-valuetext",
      Number.isFinite(traction) ? `${traction.toFixed(2)} times` : "Unavailable",
    );
  }

  function render() {
    piecesRoot.replaceChildren(...state.pieces.map(renderPiece));
    cameraWorld.setAttribute(
      "transform",
      `translate(${320 + state.camera.x} ${240 + state.camera.y}) scale(${state.camera.zoom}) translate(-320 -240)`,
    );
    renderStageTools();
    const transformMode = cStickModeLabel();
    const currentMode = state.boundsMode
      ? "BOUNDS"
      : cameraMode()
        ? "CAMERA"
        : state.cornerTransform
          ? "CORNER"
        : state.canvasGrabId
          ? "DRAG"
        : state.pickerOpen && state.pickerPhase === "catalog"
          ? "LIBRARY"
          : state.pickerOpen
            ? transformMode || "PLACE"
            : transformMode || "BUILD";
    screen.classList.toggle("crt-soft", state.crtSoft);

    const showControls = controlsVisible();
    const catalogHelp = state.pickerOpen && state.pickerPhase === "catalog";
    const placementHelp = state.pickerOpen && state.pickerPhase === "placement";
    const cornerRotating = Boolean(
      state.cornerTransform?.mode === "rotate" && !state.pickerOpen && !state.boundsMode,
    );
    const bodyDragging = Boolean(state.canvasGrabId && !state.pickerOpen && !state.boundsMode);
    const cornering = Boolean(state.cornerTransform && !state.pickerOpen && !state.boundsMode);
    const draftResizing = placementHelp && inputHeld("x");
    controlsOverlay.hidden = false;
    controlsOverlay.dataset.consoleActive = String(showControls);
    const teachingMode = state.boundsMode
      ? "Bounds tool"
      : catalogHelp
        ? "Piece picker"
        : placementHelp
          ? showControls ? "Surface layer" : "Placement"
          : cameraMode()
            ? "Camera"
          : state.cornerTransform
            ? showControls ? "Surface layer" : cornerRotating ? "Pinned turn" : "Corner resize"
          : state.canvasGrabId
            ? showControls ? "Surface layer" : "Body drag"
          : showControls
            ? "Surface layer"
            : "Canvas";
    teachingContext.textContent = teachingMode;
    const teachingContextId = teachingMode.toLowerCase().replaceAll(" ", "-");
    controlsOverlay.dataset.context = teachingContextId;
    desktopControlGroups.forEach((group) => {
      const contexts = (group.dataset.controlContexts || "").split(" ");
      group.classList.toggle(
        "is-active",
        contexts.includes("*") || contexts.includes(teachingContextId),
      );
    });
    partPicker.hidden = !state.pickerOpen || showControls;
    renderPicker();
    renderPickerPreview();
    renderControlReference();
    renderSurfaceInspector(
      activeSurface(),
      showControls && !state.buttonReferenceOpen && !state.boundsMode && !catalogHelp,
    );
    screen.dataset.helpVisible = String(showControls);
    screen.dataset.controlReferenceVisible = String(state.buttonReferenceOpen);
    screen.dataset.pickerVisible = String(state.pickerOpen && !showControls);
    screen.dataset.selectedId = state.selectedId || "";
    screen.dataset.selectedIds = state.selectedIds.join(" ");
    screen.dataset.selectionCount = String(selectedPieces().length);
    screen.dataset.cursorSpeed = cursorSpeedMode();
    screen.dataset.transformLayer = cStickGesture?.layer || "none";
    screen.dataset.dirty = String(state.dirty);
    screen.dataset.mode = currentMode.toLowerCase();
    const gestureHudVisible = !state.buttonReferenceOpen
      && !state.boundsMode
      && !catalogHelp
      && !inputHeld("z")
      && (cornering || draftResizing);
    gestureHud.hidden = !gestureHudVisible;
    cornerResizeHudButton.hidden = !cornering || cornerRotating;
    cornerTurnHudButton.hidden = !cornerRotating && !draftResizing;
    gestureHudLabel.textContent = cornering
      ? cornerRotating ? "ORBIT TURN · PINNED" : "RESIZE · PINNED"
      : "RESIZE";
    screen.dataset.prototypeState = JSON.stringify(publicSnapshot());
    toggleCrtButton.setAttribute("aria-pressed", String(state.crtSoft));
    toggleCrtButton.textContent = `CRT softness: ${state.crtSoft ? "on" : "off"}`;
    updatePropertyRows(activeSurface());
    renderGamepadStatus();
  }

  function announce(message, sticky = false) {
    window.clearTimeout(toastTimer);
    actionToast.textContent = message;
    if (!sticky) {
      toastTimer = window.setTimeout(() => {
        actionToast.textContent = "";
      }, 1450);
    }
  }

  function mutate(message, callback, options = {}) {
    finishEditGesture();
    if (!options.preserveAttachment) {
      state.canvasGrabId = null;
      state.cornerTransform = null;
      canvasDPadGesture = null;
      cornerDPadGesture = null;
    }
    remember();
    callback();
    state.dirty = true;
    state.lastAction = message;
    render();
    announce(message);
  }

  function speedForHeldKeys() {
    if (inputHeld("q") && !inputHeld("e")) {
      return { move: 1, rotate: 1, scale: 0.015 };
    }
    if (inputHeld("e") && !inputHeld("q")) {
      return { move: 13, rotate: 15, scale: 0.14 };
    }
    return { move: 5, rotate: 5, scale: 0.05 };
  }

  function cStickStepMode() {
    if (inputHeld("q") && !inputHeld("e")) {
      return { name: "fine", rotation: 1 };
    }
    if (inputHeld("e") && !inputHeld("q")) {
      return { name: "fast", rotation: 15 };
    }
    return null;
  }

  function nextFixedBoundary(value, direction, step, minimum = -Infinity, maximum = Infinity) {
    if (!direction) {
      return clamp(value, minimum, maximum);
    }
    const epsilon = step / 1000;
    const boundary = direction > 0
      ? (Math.floor((value + epsilon) / step) + 1) * step
      : (Math.ceil((value - epsilon) / step) - 1) * step;
    return clamp(Math.round(boundary * 10000) / 10000, minimum, maximum);
  }

  function fixedCStickPulse(gesture) {
    const mode = cStickStepMode();
    if (!mode) {
      if (gesture.stepMode && gesture.stepDefinition) {
        return { mode: gesture.stepDefinition, apply: false, rebase: false };
      }
      return { mode: null, apply: true };
    }
    const now = window.performance.now();
    if (gesture.stepMode !== mode.name) {
      const rebase = !gesture.fixedModeSeen && gesture.smoothApplied;
      gesture.stepMode = mode.name;
      gesture.stepDefinition = mode;
      gesture.fixedModeSeen = true;
      gesture.nextStepAt = now + CONTINUOUS_INITIAL_DELAY;
      return { mode, apply: true, rebase };
    }
    if (now < gesture.nextStepAt) {
      return { mode, apply: false, rebase: false };
    }
    gesture.nextStepAt = now + CONTINUOUS_REPEAT_INTERVAL;
    return { mode, apply: true, rebase: false };
  }

  function captureCStickStartState() {
    return {
      pieces: Object.fromEntries(selectedPieces().map((piece) => [piece.id, {
        rotation: piece.rotation || 0,
        deltaX: 0,
        deltaY: 0,
      }])),
      picker: { rotation: state.pickerRotation },
    };
  }

  function restoreCStickStartState(gesture) {
    const start = gesture?.startState;
    if (!start) return;
    // Only rewind this stick's rotation. Independent body movement, cursor
    // travel, and draft resizing during the same hold must survive a full click.
    state.pieces.forEach((piece) => {
      const geometry = start.pieces[piece.id];
      if (!geometry) return;
      piece.x -= geometry.deltaX;
      piece.y -= geometry.deltaY;
      piece.rotation = geometry.rotation;
      geometry.deltaX = 0;
      geometry.deltaY = 0;
    });
    state.pickerRotation = start.picker.rotation;
  }

  function beginCStickGesture(horizontalC, verticalC) {
    if (!horizontalC && !verticalC) {
      return null;
    }
    if (!cStickGesture) {
      cStickGesture = {
        layer: state.boundsMode ? "bounds" : "rotate",
        axis: Math.abs(horizontalC) >= Math.abs(verticalC) ? "horizontal" : "vertical",
        stepMode: null,
        stepDefinition: null,
        fixedModeSeen: false,
        smoothApplied: false,
        nextStepAt: 0,
        startState: captureCStickStartState(),
      };
    }
    return cStickGesture;
  }

  function cStickModeLabel() {
    return cStickGesture ? "ROTATE" : "";
  }

  function levelSelection() {
    if (state.pickerOpen && state.pickerPhase === "placement") {
      if (Math.abs(state.pickerRotation) < 0.0001) {
        announce("Already level · 0°");
        return false;
      }
      state.pickerRotation = 0;
      state.lastAction = "placement leveled";
      updatePickerPreviewTransform();
      syncContinuousState();
      announce("Level · 0°");
      return true;
    }

    const pieces = selectedPieces();
    const primary = selectedPiece();
    if (!pieces.length || !primary) {
      announce("Select a piece to level");
      return false;
    }
    const angle = -(primary.rotation || 0);
    if (Math.abs(angle) < 0.0001) {
      announce("Already level · 0°");
      return false;
    }
    const bounds = boundsForPieces(pieces);
    const pivot = state.cornerTransform?.pin || { x: bounds.x, y: bounds.y };
    const applyLevel = () => {
      pieces.forEach((piece) => {
        const offset = rotateVector(piece.x - pivot.x, piece.y - pivot.y, angle);
        piece.x = pivot.x + offset.x;
        piece.y = pivot.y + offset.y;
        piece.rotation = Math.round(((piece.rotation || 0) + angle) * 10000) / 10000;
      });
    };

    if (state.cornerTransform) {
      beginEditGesture();
      editGesturePivot = { ...pivot };
      applyLevel();
      const frame = state.cornerTransform.frame;
      if (frame) {
        const offset = rotateVector(frame.x - pivot.x, frame.y - pivot.y, angle);
        frame.x = pivot.x + offset.x;
        frame.y = pivot.y + offset.y;
        frame.rotation += angle;
      }
      rebaseCornerTransform();
      state.dirty = true;
      state.lastAction = "leveled at pinned corner";
      render();
      announce("Level · 0° · corner pinned");
      return true;
    }

    mutate("Level · 0°", applyLevel, { preserveAttachment: true });
    return true;
  }

  function cursorSpeedMode() {
    const placementDraft = state.pickerOpen && state.pickerPhase === "placement";
    const directManipulation = Boolean(
      state.canvasGrabId || state.cornerTransform || placementDraft,
    );
    if (!directManipulation) {
      return "normal";
    }
    if (inputHeld("q") && !inputHeld("e")) {
      return "precision";
    }
    if (inputHeld("e") && !inputHeld("q")) {
      return "fast";
    }
    return "normal";
  }

  function cursorMaxSpeed() {
    return {
      precision: CURSOR_MOTION.precisionSpeed,
      normal: CURSOR_MOTION.normalSpeed,
      fast: CURSOR_MOTION.fastSpeed,
    }[cursorSpeedMode()];
  }

  function resetCursorMotion(timestamp = null) {
    cursorFrameAt = timestamp;
    cursorVelocity = { x: 0, y: 0 };
  }

  function cursorInputVector() {
    const keyboardX = Number(heldKeys.has("arrowright")) - Number(heldKeys.has("arrowleft"));
    const keyboardY = Number(heldKeys.has("arrowdown")) - Number(heldKeys.has("arrowup"));
    if (keyboardX || keyboardY) {
      const magnitude = Math.hypot(keyboardX, keyboardY);
      return { x: keyboardX / magnitude, y: keyboardY / magnitude, magnitude: 1 };
    }

    if (!gamepadState.active) {
      return { x: 0, y: 0, magnitude: 0 };
    }
    const rawX = clamp(Number(gamepadState.axes.mainX) || 0, -1, 1);
    const rawY = clamp(Number(gamepadState.axes.mainY) || 0, -1, 1);
    const rawMagnitude = Math.hypot(rawX, rawY);
    if (rawMagnitude <= CURSOR_MOTION.deadzone) {
      return { x: 0, y: 0, magnitude: 0 };
    }
    const directionX = rawX / rawMagnitude;
    const directionY = rawY / rawMagnitude;
    const remappedMagnitude = clamp(
      (Math.min(rawMagnitude, 1) - CURSOR_MOTION.deadzone) / (1 - CURSOR_MOTION.deadzone),
      0,
      1,
    ) ** CURSOR_MOTION.responseExponent;
    return {
      x: directionX * remappedMagnitude,
      y: directionY * remappedMagnitude,
      magnitude: remappedMagnitude,
    };
  }

  function cursorMotionAllowed() {
    const placementDraft = state.pickerOpen && state.pickerPhase === "placement";
    return !state.buttonReferenceOpen
      && !state.boundsMode
      && (!state.pickerOpen || placementDraft)
      && !inputHeld("z")
      && !cameraMode();
  }

  function cursorResponseMs(targetX, targetY) {
    if (!targetX && !targetY) {
      return CURSOR_MOTION.releaseMs;
    }
    const reversingX = targetX && cursorVelocity.x && Math.sign(targetX) !== Math.sign(cursorVelocity.x);
    const reversingY = targetY && cursorVelocity.y && Math.sign(targetY) !== Math.sign(cursorVelocity.y);
    return reversingX || reversingY ? CURSOR_MOTION.reverseMs : CURSOR_MOTION.attackMs;
  }

  function approachCursorVelocity(current, target, deltaSeconds, responseMs) {
    const blend = 1 - Math.exp(-deltaSeconds / (responseMs / 1000));
    return current + (target - current) * blend;
  }

  function beginEditGesture() {
    if (!editGestureActive) {
      remember();
      editGestureActive = true;
      const bounds = boundsForPieces();
      editGesturePivot = bounds ? { x: bounds.x, y: bounds.y } : null;
    }
  }

  function finishEditGesture(options = {}) {
    editGestureActive = false;
    editGesturePivot = null;
    gridGestureActive = false;
    cStickGesture = null;
    if (!options.preserveRepeat) {
      continuousNextAt = Number.POSITIVE_INFINITY;
    }
  }

  function finishCStickGestureAtNeutral() {
    const cActive = Boolean(
      numericInputAxis("j", "l") || (state.boundsMode && numericInputAxis("k", "i")),
    );
    if (cActive || !cStickGesture) {
      return false;
    }
    cStickGesture = null;
    const mainActive = Boolean(
      numericInputAxis("arrowleft", "arrowright")
        || numericInputAxis("arrowup", "arrowdown"),
    );
    const keepCombinedGesture = Boolean(state.canvasGrabId || state.cornerTransform)
      || (state.boundsMode && mainActive);
    if (!keepCombinedGesture) {
      finishEditGesture({ preserveRepeat: true });
    }
    return true;
  }

  function syncContinuousState() {
    screen.dataset.cursorX = String(state.cursor.x);
    screen.dataset.cursorY = String(state.cursor.y);
    screen.dataset.cursorSpeed = cursorSpeedMode();
    screen.dataset.transformLayer = cStickGesture?.layer || "none";
    screen.dataset.dirty = String(state.dirty);
    screen.dataset.prototypeState = JSON.stringify(publicSnapshot());
  }

  function renderContinuousPieceChange(pieces) {
    updateRenderedPieceTransforms(pieces);
    renderStageTools();
    syncContinuousState();
  }

  function memberResizeFactors(piece, frameRotation, factorX, factorY) {
    const angle = ((piece.rotation || 0) - frameRotation) * Math.PI / 180;
    const cos = Math.cos(angle);
    const sin = Math.sin(angle);
    // Project the group stretch onto each member's local axes. Perpendicular
    // pieces swap factors; arbitrary angles stay rectangular rather than shear.
    return {
      x: Math.hypot(factorX * cos, factorY * sin),
      y: Math.hypot(factorX * sin, factorY * cos),
    };
  }

  function clampedGroupResizeFactors(pieces, rotation, desiredX, desiredY) {
    const targetX = Math.max(0.001, desiredX);
    const targetY = Math.max(0.001, desiredY);
    const at = (progress) => ({
      x: 1 + (targetX - 1) * progress,
      y: 1 + (targetY - 1) * progress,
    });
    const allowed = (factors) => pieces.every((piece) => {
      const local = memberResizeFactors(piece, rotation, factors.x, factors.y);
      const x = piece.scaleX * local.x;
      const y = piece.scaleY * local.y;
      return x >= 0.2 - 1e-9 && x <= 4 + 1e-9 && y >= 0.2 - 1e-9 && y <= 4 + 1e-9;
    });
    if (allowed(at(1))) return at(1);
    let low = 0;
    let high = 1;
    for (let iteration = 0; iteration < 32; iteration += 1) {
      const middle = (low + high) / 2;
      if (allowed(at(middle))) low = middle;
      else high = middle;
    }
    return at(low);
  }

  function applyHeldDirectInputs(withAnnouncement = false, stepFactor = 1) {
    const horizontalC = numericInputAxis("j", "l");
    const pieces = selectedPieces();
    if (!horizontalC || !pieces.length || state.cornerTransform) return false;
    const gesture = beginCStickGesture(horizontalC, 0);
    const pulse = fixedCStickPulse(gesture);
    if (pulse.rebase) restoreCStickStartState(gesture);
    if (pulse.mode && !pulse.apply) return false;
    if (!pulse.mode) gesture.smoothApplied = true;
    beginEditGesture();
    const primary = selectedPiece();
    const angle = pulse.mode
      ? nextFixedBoundary(primary.rotation, Math.sign(horizontalC), pulse.mode.rotation)
        - primary.rotation
      : horizontalC * speedForHeldKeys().rotate * stepFactor;
    const bounds = boundsForPieces(pieces);
    const pivot = pieces.length === 1 ? primary : editGesturePivot || bounds;
    const center = { x: pivot.x, y: pivot.y };
    pieces.forEach((piece) => {
      const offset = rotateVector(piece.x - center.x, piece.y - center.y, angle);
      const geometry = gesture.startState.pieces[piece.id];
      geometry.deltaX += center.x + offset.x - piece.x;
      geometry.deltaY += center.y + offset.y - piece.y;
      piece.x = center.x + offset.x;
      piece.y = center.y + offset.y;
      piece.rotation += angle;
    });
    state.dirty = true;
    state.lastAction = "Selection rotated";
    renderContinuousPieceChange(pieces);
    if (withAnnouncement) {
      announce(pulse.mode
        ? `${Math.round(primary.rotation * 100) / 100}° · ${pulse.mode.rotation}° step`
        : "Selection rotated");
    }
    return true;
  }

  function moveSelectionCursorBy(deltaX, deltaY, withAnnouncement = false) {
    if (!deltaX && !deltaY) {
      return false;
    }
    if (state.cornerTransform?.mode === "rotate" && inputHeld("a")) {
      return rotateCornerFromCursorDelta(deltaX, deltaY, withAnnouncement);
    }
    const previousX = state.cursor.x;
    const previousY = state.cursor.y;
    let appliedX = clamp(state.cursor.x + deltaX, 22, 618) - previousX;
    let appliedY = clamp(state.cursor.y + deltaY, 38, 442) - previousY;
    const grabbedPiece = inputHeld("a")
      ? state.pieces.find((piece) => piece.id === state.canvasGrabId) || null
      : null;
    const grabbedPieces = grabbedPiece ? carriedPieces() : [];
    if (grabbedPiece) {
      const constrained = clampGroupTranslation(grabbedPieces, appliedX, appliedY);
      appliedX = constrained.x;
      appliedY = constrained.y;
    }
    state.cursor.x += appliedX;
    state.cursor.y += appliedY;
    if (state.cursor.x === previousX && state.cursor.y === previousY) {
      return false;
    }
    const cornerMoved = state.cornerTransform && inputHeld("a")
      ? applyCornerTransformFromCursor(withAnnouncement)
      : false;
    if (grabbedPiece) {
      beginEditGesture();
      translatePieces(grabbedPieces, appliedX, appliedY);
      state.dirty = true;
      state.lastAction = grabbedPieces.length > 1 ? "Selection moved" : "Piece moved";
    }
    if (state.selectionMarquee) {
      state.selectionMarquee.end = { ...state.cursor };
      state.selectionMarquee.moved = Math.hypot(
        state.selectionMarquee.end.x - state.selectionMarquee.start.x,
        state.selectionMarquee.end.y - state.selectionMarquee.start.y,
      ) >= 4;
    }
    if (!grabbedPiece && !state.cornerTransform) {
      state.lastAction = state.selectionMarquee?.moved ? "marquee select" : "move cursor";
    }
    cursorPositionUpdates += 1;
    screen.dataset.cursorX = String(state.cursor.x);
    screen.dataset.cursorY = String(state.cursor.y);
    if (grabbedPiece) {
      renderContinuousPieceChange(grabbedPieces);
    } else if (!cornerMoved) {
      renderSelectionTools();
    }
    if (withAnnouncement && !cornerMoved) {
      announce(hoveredPiece() ? "Target" : "Cursor");
    }
    return true;
  }

  function moveCursorFromVelocity(deltaSeconds) {
    const placementDraft = state.pickerOpen && state.pickerPhase === "placement";
    const motionTarget = placementDraft ? state.pickerPosition : state.cursor;
    const previousX = motionTarget.x;
    const previousY = motionTarget.y;
    const zoom = Math.max(0.01, state.camera.zoom || 1);
    const moved = placementDraft
      ? (inputHeld("x") ? resizePickerPreviewBy : movePickerPreviewBy)(
        cursorVelocity.x * deltaSeconds / zoom,
        cursorVelocity.y * deltaSeconds / zoom,
      )
      : moveSelectionCursorBy(
        cursorVelocity.x * deltaSeconds / zoom,
        cursorVelocity.y * deltaSeconds / zoom,
      );
    // Resizing does not move the draft, so position limits cannot stop its input.
    if (placementDraft && inputHeld("x")) return moved;
    const nextTarget = placementDraft ? state.pickerPosition : state.cursor;
    const minimumX = placementDraft ? 38 : 22;
    const maximumX = placementDraft ? 602 : 618;
    const minimumY = placementDraft ? 58 : 38;
    const maximumY = placementDraft ? 432 : 442;
    if (nextTarget.x === previousX && cursorVelocity.x
      && (nextTarget.x === minimumX || nextTarget.x === maximumX)) {
      cursorVelocity.x = 0;
    }
    if (nextTarget.y === previousY && cursorVelocity.y
      && (nextTarget.y === minimumY || nextTarget.y === maximumY)) {
      cursorVelocity.y = 0;
    }
    return moved;
  }

  function advanceSelectionCursor(timestamp) {
    if (!Number.isFinite(timestamp)) {
      return false;
    }
    if (cursorFrameAt === null) {
      cursorFrameAt = timestamp;
      return false;
    }
    const deltaSeconds = clamp(
      (timestamp - cursorFrameAt) / 1000,
      0,
      CURSOR_MOTION.maxFrameMs / 1000,
    );
    cursorFrameAt = timestamp;
    if (!deltaSeconds) {
      return false;
    }
    if (!cursorMotionAllowed()) {
      cursorVelocity = { x: 0, y: 0 };
      return false;
    }

    const input = cursorInputVector();
    const maxSpeed = cursorMaxSpeed();
    const targetX = input.x * maxSpeed;
    const targetY = input.y * maxSpeed;
    const responseMs = cursorResponseMs(targetX, targetY);
    cursorVelocity.x = approachCursorVelocity(cursorVelocity.x, targetX, deltaSeconds, responseMs);
    cursorVelocity.y = approachCursorVelocity(cursorVelocity.y, targetY, deltaSeconds, responseMs);
    if (!input.magnitude && Math.hypot(cursorVelocity.x, cursorVelocity.y) < 1) {
      cursorVelocity = { x: 0, y: 0 };
    }
    return moveCursorFromVelocity(deltaSeconds);
  }

  function pulseKeyboardCursor() {
    if (!cursorMotionAllowed()) {
      return false;
    }
    const deltaSeconds = 1 / 60;
    const input = cursorInputVector();
    const maxSpeed = cursorMaxSpeed();
    const targetX = input.x * maxSpeed;
    const targetY = input.y * maxSpeed;
    const responseMs = cursorResponseMs(targetX, targetY);
    cursorVelocity.x = approachCursorVelocity(cursorVelocity.x, targetX, deltaSeconds, responseMs);
    cursorVelocity.y = approachCursorVelocity(cursorVelocity.y, targetY, deltaSeconds, responseMs);
    cursorFrameAt = window.performance.now();
    return moveCursorFromVelocity(deltaSeconds);
  }

  function beginMarqueeSelection() {
    state.selectionMarquee = {
      start: { ...state.cursor },
      end: { ...state.cursor },
      moved: false,
    };
    state.lastAction = "select start";
    render();
  }

  function finishMarqueeSelection() {
    const marquee = state.selectionMarquee;
    if (!marquee) {
      return;
    }
    let hits = [];
    if (marquee.moved) {
      hits = piecesInMarquee(marquee);
    } else {
      const hovered = hoveredPiece();
      hits = hovered ? [hovered] : [];
    }
    state.selectionMarquee = null;
    const primary = hits[hits.length - 1] || null;
    setSelection(
      hits.map((piece) => piece.id),
      primary?.id,
      hits.length
        ? marquee.moved ? "marquee selected" : "selected"
        : "selection cleared",
    );
    render();
    announce(hits.length ? `${hits.length} selected` : "Selection cleared");
  }

  function applyHeldBoundsInputs(withAnnouncement = false, stepFactor = 1) {
    const dx = numericInputAxis("arrowleft", "arrowright");
    const dy = numericInputAxis("arrowup", "arrowdown");
    let widthDirection = numericInputAxis("j", "l");
    let heightDirection = numericInputAxis("k", "i");
    if (!dx && !dy && !widthDirection && !heightDirection) {
      return false;
    }
    beginEditGesture();
    const cGesture = beginCStickGesture(widthDirection, heightDirection);
    if (cGesture?.axis === "horizontal") {
      heightDirection = 0;
    } else if (cGesture?.axis === "vertical") {
      widthDirection = 0;
    }
    const speed = speedForHeldKeys();
    const bounds = state.blastZone;
    const move = speed.move * stepFactor;
    const resize = speed.scale * 40 * stepFactor;
    bounds.left = clamp(bounds.left + dx * move - widthDirection * resize, -120, bounds.right - 100);
    bounds.right = clamp(bounds.right + dx * move + widthDirection * resize, bounds.left + 100, 760);
    bounds.top = clamp(bounds.top + dy * move - heightDirection * resize, -100, bounds.bottom - 100);
    bounds.bottom = clamp(bounds.bottom + dy * move + heightDirection * resize, bounds.top + 100, 580);
    state.dirty = true;
    state.lastAction = "blast zone adjusted";
    render();
    if (withAnnouncement) {
      announce("Blast zone adjusted");
    }
    return true;
  }

  function changeView(message, callback) {
    callback();
    state.lastAction = message;
    render();
    announce(message);
  }

  function resetCamera() {
    changeView("Camera reset", () => {
      state.camera = { x: 0, y: 0, zoom: 1 };
    });
  }

  function beginCornerTransform(candidate = cornerHandleAtCursor()) {
    if (!candidate || !selectedPieces().length) {
      return false;
    }
    finishEditGesture();
    state.canvasGrabId = null;
    canvasDPadGesture = null;
    cornerDPadGesture = null;
    const corners = pieceWorldCorners(candidate.piece);
    const pinnedCorner = OPPOSITE_CORNER[candidate.corner];
    state.cornerTransform = {
      pieceId: candidate.piece.id,
      frame: selectedPieces().length > 1 ? deepCopy(candidate.piece) : null,
      initialPieces: deepCopy(selectedPieces()),
      activeCorner: candidate.corner,
      pinnedCorner,
      pin: { ...corners[pinnedCorner] },
      mode: "resize",
      initialPiece: deepCopy(candidate.piece),
      initialHandle: { ...corners[candidate.corner] },
    };
    state.cursor = { ...corners[candidate.corner] };
    state.lastAction = "corner resize ready";
    resetCursorMotion(window.performance.now());
    render();
    announce("Resize corner · opposite corner pinned", true);
    return true;
  }

  function cornerTransformPiece(transform = state.cornerTransform) {
    return transform
      ? transform.frame || state.pieces.find((candidate) => candidate.id === transform.pieceId) || null
      : null;
  }

  function positionPieceFromPinnedCorner(piece, transform, geometry) {
    const [signX, signY] = CORNER_SIGNS[transform.activeCorner];
    const rotation = geometry.rotation || 0;
    const initial = transform.initialPiece;
    if (transform.frame) {
      const factors = clampedGroupResizeFactors(
        transform.initialPieces, initial.rotation,
        geometry.scaleX / initial.scaleX, geometry.scaleY / initial.scaleY,
      );
      transform.initialPieces.forEach((start) => {
        const member = state.pieces.find((item) => item.id === start.id);
        if (!member) return;
        const local = rotateVector(
          start.x - transform.pin.x, start.y - transform.pin.y, -initial.rotation,
        );
        const offset = rotateVector(local.x * factors.x, local.y * factors.y, rotation);
        const localScale = memberResizeFactors(start, initial.rotation, factors.x, factors.y);
        member.x = transform.pin.x + offset.x;
        member.y = transform.pin.y + offset.y;
        member.rotation = start.rotation + rotation - initial.rotation;
        member.scaleX = start.scaleX * localScale.x;
        member.scaleY = start.scaleY * localScale.y;
      });
      // Differently angled rectangles cannot undergo exact anisotropic affine
      // scaling without shear. Fit the actual rectangles and anchor their real
      // bounds so the pin stays true and handles cannot jump when A is released.
      const fitted = selectionCornerFrame(true);
      const actualPin = pieceWorldCorners(fitted)[transform.pinnedCorner];
      const correction = {
        x: transform.pin.x - actualPin.x,
        y: transform.pin.y - actualPin.y,
      };
      selectedPieces().forEach((member) => {
        member.x += correction.x;
        member.y += correction.y;
      });
      piece.x = fitted.x + correction.x;
      piece.y = fitted.y + correction.y;
      piece.rotation = rotation;
      piece.scaleX = fitted.width / piece.width;
      piece.scaleY = fitted.height / piece.height;
    } else {
      const scaleX = clamp(geometry.scaleX, 0.2, 4);
      const scaleY = clamp(geometry.scaleY, 0.2, 4);
      const vector = rotateVector(
        signX * piece.width * scaleX, signY * piece.height * scaleY, rotation,
      );
      piece.rotation = rotation;
      piece.scaleX = scaleX;
      piece.scaleY = scaleY;
      piece.x = transform.pin.x + vector.x / 2;
      piece.y = transform.pin.y + vector.y / 2;
    }
    const activePoint = pieceWorldCorners(piece)[transform.activeCorner];
    state.cursor = activePoint;
    return activePoint;
  }

  function rebaseCornerTransform(mode = state.cornerTransform?.mode || "resize") {
    const transform = state.cornerTransform;
    const piece = cornerTransformPiece(transform);
    if (!transform || !piece) {
      return false;
    }
    const activePoint = pieceWorldCorners(piece)[transform.activeCorner];
    transform.mode = mode;
    transform.initialPieces = deepCopy(selectedPieces());
    transform.initialPiece = deepCopy(piece);
    transform.initialHandle = { ...activePoint };
    state.cursor = { ...activePoint };
    cornerDPadGesture = null;
    cStickGesture = null;
    return true;
  }

  function setCornerTransformMode(mode, withAnnouncement = true) {
    const transform = state.cornerTransform;
    if (!transform || transform.mode === mode || !rebaseCornerTransform(mode)) {
      return false;
    }
    resetCursorMotion(window.performance.now());
    state.lastAction = mode === "rotate" ? "orbit turn ready" : "corner resize ready";
    render();
    if (withAnnouncement) {
      announce(mode === "rotate"
        ? "X held · steer corner around orbit"
        : "X released · resize corner", true);
    }
    return true;
  }

  function applyCornerTransformFromCursor(withAnnouncement = false) {
    const transform = state.cornerTransform;
    const piece = cornerTransformPiece(transform);
    if (!transform || !piece || transform.mode !== "resize") {
      return false;
    }
    const initial = transform.initialPiece;
    const pin = transform.pin;
    const rawVector = {
      x: state.cursor.x - pin.x,
      y: state.cursor.y - pin.y,
    };
    if (Math.hypot(rawVector.x, rawVector.y) < 0.001) {
      return false;
    }

    beginEditGesture();
    editGesturePivot = { ...pin };
    const [signX, signY] = CORNER_SIGNS[transform.activeCorner];
    const rotation = initial.rotation || 0;
    const local = rotateVector(rawVector.x, rawVector.y, -rotation);
    const scaleX = signX * local.x / initial.width;
    const scaleY = signY * local.y / initial.height;
    positionPieceFromPinnedCorner(piece, transform, { rotation, scaleX, scaleY });
    state.dirty = true;
    state.lastAction = "corner resized";
    cursorPositionUpdates += 1;
    renderContinuousPieceChange(selectedPieces());
    if (withAnnouncement) {
      announce("Corner resized · opposite corner pinned");
    }
    return true;
  }

  function rotateCornerFromCursorDelta(deltaX, deltaY, withAnnouncement = false) {
    const transform = state.cornerTransform;
    const piece = cornerTransformPiece(transform);
    if (!transform || !piece || transform.mode !== "rotate") {
      return false;
    }
    const activePoint = pieceWorldCorners(piece)[transform.activeCorner];
    const radiusVector = {
      x: activePoint.x - transform.pin.x,
      y: activePoint.y - transform.pin.y,
    };
    const radius = Math.hypot(radiusVector.x, radiusVector.y);
    if (radius < 0.001) {
      return false;
    }

    // Keep the grabbed corner on its orbit. Only the component of cursor travel
    // tangent to that orbit changes the angle; radial travel cannot change size.
    const tangent = {
      x: -radiusVector.y / radius,
      y: radiusVector.x / radius,
    };
    const tangentTravel = deltaX * tangent.x + deltaY * tangent.y;
    if (Math.abs(tangentTravel) < 0.001) {
      return false;
    }
    const deltaAngle = Math.atan2(tangentTravel, radius) * 180 / Math.PI;
    return rotateCornerBy(deltaAngle, withAnnouncement);
  }

  function rotateCornerBy(deltaAngle, withAnnouncement = false) {
    const transform = state.cornerTransform;
    const piece = cornerTransformPiece(transform);
    if (!transform || !piece || transform.mode !== "rotate" || !deltaAngle) {
      return false;
    }
    beginEditGesture();
    editGesturePivot = { ...transform.pin };
    positionPieceFromPinnedCorner(piece, transform, {
      rotation: (piece.rotation || 0) + deltaAngle,
      scaleX: piece.scaleX ?? piece.scale ?? 1,
      scaleY: piece.scaleY ?? piece.scale ?? 1,
    });
    transform.initialPiece = deepCopy(piece);
    transform.initialPieces = deepCopy(selectedPieces());
    transform.initialHandle = { ...state.cursor };
    state.dirty = true;
    state.lastAction = "turned around corner pin";
    cursorPositionUpdates += 1;
    renderContinuousPieceChange(selectedPieces());
    if (withAnnouncement) {
      announce(`Pinned turn · ${Math.round(piece.rotation * 100) / 100}°`);
    }
    return true;
  }

  function commitCornerTransform() {
    if (!state.cornerTransform) {
      return false;
    }
    const moved = editGestureActive;
    state.cornerTransform = null;
    cornerDPadGesture = null;
    finishEditGesture();
    resetCursorMotion(window.performance.now());
    state.lastAction = moved ? "corner set" : "corner released";
    render();
    announce(moved ? "Corner set" : "Corner released");
    return true;
  }

  function finishCanvasDrag() {
    if (!state.canvasGrabId) {
      return false;
    }
    const moved = editGestureActive;
    const movedCount = selectedPieces().length;
    state.canvasGrabId = null;
    canvasDPadGesture = null;
    finishEditGesture();
    resetCursorMotion(window.performance.now());
    render();
    announce(moved
      ? movedCount > 1 ? `${movedCount} pieces moved` : "Piece moved"
      : movedCount > 1 ? `${movedCount} pieces selected` : "Selected · hold A to drag");
    return true;
  }

  function beginCanvasSelection() {
    const corner = cornerHandleAtCursor();
    if (corner) {
      return beginCornerTransform(corner);
    }
    const target = hoveredPiece();
    state.canvasGrabId = null;
    canvasDPadGesture = null;
    if (!target) {
      beginMarqueeSelection();
      announce("Drag to box-select · release to clear");
      return false;
    }
    const targetAlreadySelected = state.selectedIds.includes(target.id);
    setSelection(
      targetAlreadySelected ? state.selectedIds : [target.id],
      target.id,
      "selected",
    );
    // Keep the exact press point. A quick tap therefore selects without
    // snapping anything, while holding A turns the same point into a body grab.
    state.canvasGrabId = target.id;
    canvasDPadGesture = null;
    resetCursorMotion(window.performance.now());
    render();
    announce(selectedPieces().length > 1
      ? `${selectedPieces().length} selected · hold A to drag`
      : "Selected · hold A to drag");
    return true;
  }

  function openPicker() {
    state.canvasGrabId = null;
    state.cornerTransform = null;
    state.selectionMarquee = null;
    resetCursorMotion();
    catalogDPadGesture = null;
    placementDPadGesture = null;
    state.pickerOpen = true;
    state.pickerPhase = "catalog";
    state.lastAction = "piece picker";
    render();
    announce("Choose a piece · stick or D-pad browses", true);
    void loadCatalog();
  }

  function closePicker() {
    if (state.pickerPhase === "placement") {
      resetCursorMotion(window.performance.now());
      catalogDPadGesture = null;
      placementDPadGesture = null;
      state.pickerPhase = "catalog";
      state.lastAction = "back to piece picker";
      render();
      announce("Back to pieces", true);
      return;
    }
    state.pickerOpen = false;
    state.pickerPhase = "catalog";
    catalogDPadGesture = null;
    placementDPadGesture = null;
    resetCursorMotion(window.performance.now());
    state.lastAction = "picker closed";
    render();
    announce("Piece picker closed");
  }

  function resetCatalogCursor() {
    state.pickerIndex = 0;
    state.pickerPage = 0;
  }

  function moveCatalogCursor(dx, dy, withAnnouncement = false) {
    const parts = filteredCatalogParts();
    if (!parts.length) {
      return false;
    }
    const nextIndex = clamp(
      state.pickerIndex + dx + dy * CATALOG_COLUMNS,
      0,
      parts.length - 1,
    );
    if (nextIndex === state.pickerIndex) {
      return false;
    }
    state.pickerIndex = nextIndex;
    state.lastAction = "browse pieces";
    render();
    if (withAnnouncement) {
      announce(currentCatalogPart()?.name || "No component", true);
    }
    return true;
  }

  function cycleCatalogCategory(direction) {
    catalogDPadGesture = null;
    state.catalogCategoryIndex =
      (state.catalogCategoryIndex + direction + CATALOG_CATEGORIES.length)
      % CATALOG_CATEGORIES.length;
    resetCatalogCursor();
    render();
    announce(`Category · ${CATALOG_CATEGORIES[state.catalogCategoryIndex]}`, true);
  }

  function toggleCatalogFavorite() {
    const part = currentCatalogPart();
    if (!part) {
      announce("No component to favorite");
      return;
    }
    const existingIndex = state.favoriteIds.indexOf(part.definitionId);
    const adding = existingIndex < 0;
    if (adding) {
      state.favoriteIds.unshift(part.definitionId);
    } else {
      state.favoriteIds.splice(existingIndex, 1);
    }
    saveFavorites();
    render();
    announce(`${part.name} ${adding ? "favorited" : "removed from favorites"}`, true);
  }

  function beginPlacement() {
    const part = currentCatalogPart();
    if (!part) {
      announce("Choose a component first");
      return;
    }
    const anchor = state.cursor;
    state.pickerDefinitionId = part.definitionId;
    state.pickerPosition = {
      x: clamp(anchor.x, 70, 570),
      y: clamp(anchor.y, 70, 410),
    };
    state.pickerRotation = 0;
    state.pickerScaleX = 1;
    state.pickerScaleY = 1;
    state.pickerSurface = deepCopy(
      part.defaultSurface || defaultSurface(part.kind === "wall" ? 1 : 0),
    );
    state.pickerPhase = "placement";
    catalogDPadGesture = null;
    placementDPadGesture = null;
    resetCursorMotion(window.performance.now());
    state.lastAction = "placement preview";
    render();
    announce("Move · D-pad step · L plus D-pad micro · A places", true);
  }

  function pickerPreviewTransform() {
    return `translate(${state.pickerPosition.x} ${state.pickerPosition.y}) rotate(${state.pickerRotation}) scale(${state.pickerScaleX} ${state.pickerScaleY})`;
  }

  function updatePickerPreviewTransform() {
    const preview = partPreviewRoot.querySelector(".part-preview-ghost");
    if (preview) {
      preview.setAttribute("transform", pickerPreviewTransform());
    }
  }

  function movePickerPreviewBy(deltaX, deltaY, withAnnouncement = false, action = "position new part") {
    const previousX = state.pickerPosition.x;
    const previousY = state.pickerPosition.y;
    state.pickerPosition.x = clamp(previousX + deltaX, 38, 602);
    state.pickerPosition.y = clamp(previousY + deltaY, 58, 432);
    const appliedX = state.pickerPosition.x - previousX;
    const appliedY = state.pickerPosition.y - previousY;
    if (!appliedX && !appliedY) {
      return false;
    }
    state.lastTranslation = {
      deltaX: appliedX,
      deltaY: appliedY,
      pieceIds: ["placement-draft"],
    };
    state.lastAction = action;
    cursorPositionUpdates += 1;
    updatePickerPreviewTransform();
    if (withAnnouncement) {
      announce("Positioning preview");
    }
    return true;
  }

  function transformPickerPreview(horizontalC, withAnnouncement = false, stepFactor = 1) {
    if (!horizontalC) return false;
    const gesture = beginCStickGesture(horizontalC, 0);
    const pulse = fixedCStickPulse(gesture);
    if (pulse.rebase) restoreCStickStartState(gesture);
    if (pulse.mode && !pulse.apply) return false;
    if (!pulse.mode) gesture.smoothApplied = true;
    state.pickerRotation = pulse.mode
      ? nextFixedBoundary(state.pickerRotation, Math.sign(horizontalC), pulse.mode.rotation)
      : state.pickerRotation + horizontalC * speedForHeldKeys().rotate * stepFactor;
    state.lastAction = "Rotate preview";
    updatePickerPreviewTransform();
    syncContinuousState();
    if (withAnnouncement) announce("Rotate preview");
    return true;
  }

  function resizePickerPreviewBy(deltaX, deltaY) {
    const part = placementPart();
    if (!part) return false;
    const beforeX = state.pickerScaleX;
    const beforeY = state.pickerScaleY;
    state.pickerScaleX = clamp(beforeX + deltaX / part.width, 0.2, 4);
    state.pickerScaleY = clamp(beforeY - deltaY / part.height, 0.2, 4);
    if (state.pickerScaleX === beforeX && state.pickerScaleY === beforeY) return false;
    state.lastAction = "Resize preview";
    updatePickerPreviewTransform();
    syncContinuousState();
    return true;
  }

  function placePickerPart() {
    const part = placementPart();
    if (!part) {
      announce("No component selected");
      return;
    }
    const id = `copy-${nextPieceNumber}`;
    mutate("Component added", () => {
      const owningBase = part.kind === "base" ? null : referenceBaseFor();
      state.pieces.push({
        id,
        name: part.name,
        kind: part.kind,
        definitionId: part.definitionId,
        source: part.source,
        baseId: part.kind === "base" ? id : owningBase?.id || null,
        x: state.pickerPosition.x,
        y: state.pickerPosition.y,
        width: part.width,
        height: part.height,
        rotation: state.pickerRotation,
        scaleX: state.pickerScaleX,
        scaleY: state.pickerScaleY,
        color: part.color,
        hidden: false,
        clone: true,
        mirrored: false,
        surface: deepCopy(state.pickerSurface),
      });
      setSelection([id], id, "new piece selected");
      state.cursor = { ...state.pickerPosition };
      if (part.kind === "base") {
        state.activeBaseId = id;
      } else if (owningBase) {
        state.activeBaseId = owningBase.id;
      }
      state.recentIds = [
        part.definitionId,
        ...state.recentIds.filter((definitionId) => definitionId !== part.definitionId),
      ].slice(0, 24);
      state.pickerOpen = false;
      state.pickerPhase = "catalog";
      nextPieceNumber += 1;
    });
    placementDPadGesture = null;
    resetCursorMotion(window.performance.now());
  }

  function duplicateMirroredSelection() {
    const pieces = selectedPieces();
    if (!pieces.length) {
      return false;
    }
    if (pieces.some((piece) => piece.kind === "base")) {
      announce("Duplicate bases normally, then position them");
      return false;
    }
    const base = resolveBaseForSelection(pieces);
    if (!base) {
      announce("Select pieces from one owning base");
      return false;
    }
    const mirroredPositions = pieces.map((piece) => 2 * base.x - piece.x);
    if (mirroredPositions.some((x) => x < 38 || x > 602)) {
      announce("Mirror would leave the build area");
      return false;
    }
    if (pieces.some((piece, index) => Math.abs(mirroredPositions[index] - piece.x) < 0.001)) {
      announce("Already on the base axis");
      return false;
    }

    const originalPrimaryId = state.selectedId;
    const cloneIds = pieces.map((_piece, index) => `copy-${nextPieceNumber + index}`);
    mutate(pieces.length > 1 ? "Mirrored group" : "Mirrored duplicate", () => {
      const clones = pieces.map((piece, index) => {
        const clone = deepCopy(piece);
        clone.id = cloneIds[index];
        clone.name = `${piece.name} mirror`;
        clone.x = mirroredPositions[index];
        clone.y = piece.y;
        clone.rotation = -(piece.rotation || 0);
        clone.baseId = base.id;
        clone.mirrored = !piece.mirrored;
        clone.clone = true;
        if (clone.surface) {
          const leftLedge = clone.surface.leftLedge;
          clone.surface.leftLedge = clone.surface.rightLedge;
          clone.surface.rightLedge = leftLedge;
        }
        return clone;
      });
      state.pieces.push(...clones);
      const primaryIndex = Math.max(0, pieces.findIndex((piece) => piece.id === originalPrimaryId));
      setSelection(cloneIds, cloneIds[primaryIndex], "mirror selected");
      state.activeBaseId = base.id;
      nextPieceNumber += clones.length;
    });
    return true;
  }

  function duplicateSelected(mirror = false) {
    if (mirror) {
      duplicateMirroredSelection();
      return;
    }
    const selected = selectedPieces();
    if (!selected.length) {
      return;
    }
    const pieces = selected;
    const offset = clampGroupTranslation(pieces, 20, -20);
    const sourcePrimaryId = state.selectedId;
    const cloneIds = pieces.map((_piece, index) => `copy-${nextPieceNumber + index}`);
    const cloneIdBySourceId = new Map(
      pieces.map((piece, index) => [piece.id, cloneIds[index]]),
    );
    mutate(pieces.length > 1 ? "Duplicates selected" : "Duplicate selected", () => {
      const clones = pieces.map((piece, index) => {
        const clone = deepCopy(piece);
        clone.id = cloneIds[index];
        clone.name = `${piece.name} copy`;
        clone.x = piece.x + offset.x;
        clone.y = piece.y + offset.y;
        clone.mirrored = Boolean(piece.mirrored);
        clone.clone = true;
        if (piece.kind === "base") {
          clone.baseId = clone.id;
        } else if (cloneIdBySourceId.has(piece.baseId)) {
          clone.baseId = cloneIdBySourceId.get(piece.baseId);
        }
        return clone;
      });
      state.pieces.push(...clones);
      const primaryId = cloneIdBySourceId.get(sourcePrimaryId) || cloneIds[0];
      setSelection(cloneIds, primaryId, "duplicate selected");
      const primaryClone = state.pieces.find((piece) => piece.id === primaryId);
      if (primaryClone) {
        state.cursor = { x: primaryClone.x, y: primaryClone.y };
        canvasDPadGesture = null;
        resetCursorMotion(window.performance.now());
      }
      if (primaryClone?.kind === "base") {
        state.activeBaseId = primaryClone.id;
      } else if (primaryClone?.baseId) {
        state.activeBaseId = primaryClone.baseId;
      }
      nextPieceNumber += clones.length;
    });
  }

  function deleteSelected() {
    const selected = selectedPieces();
    if (!selected.length) {
      return;
    }
    if (state.pieces.length - selected.length < 1) {
      announce("The stage needs at least one piece");
      return;
    }
    const selectedIds = new Set(selected.map((piece) => piece.id));
    const deletedBaseIds = new Set(
      selected.filter((piece) => piece.kind === "base").map((piece) => piece.id),
    );
    mutate(selected.length > 1 ? `${selected.length} pieces deleted · L+B undoes` : "Piece deleted · L+B undoes", () => {
      state.pieces = state.pieces.filter((piece) => !selectedIds.has(piece.id));
      const remainingBases = stageBases({ includeHidden: true });
      const replacementBase = remainingBases.find((base) => base.id === state.activeBaseId)
        || remainingBases[0]
        || null;
      state.pieces.forEach((piece) => {
        if (deletedBaseIds.has(piece.baseId)) {
          piece.baseId = replacementBase?.id || null;
        }
      });
      state.activeBaseId = replacementBase?.id || null;
      setSelection([], null, "selection cleared");
    });
  }

  function toggleSurface(property, label) {
    const placementDraft = state.pickerOpen && state.pickerPhase === "placement";
    const target = placementDraft ? state.pickerSurface : selectedPiece()?.surface;
    if (!target) {
      return;
    }
    const message = `${label} ${target[property] ? "off" : "on"}`;
    if (placementDraft) {
      target[property] = !target[property];
      state.lastAction = message;
      render();
      announce(`${message} · placement draft`, true);
      return;
    }
    mutate(message, () => {
      target[property] = !target[property];
    }, { preserveAttachment: true });
  }

  function cycleSurface(kind, direction) {
    const placementDraft = state.pickerOpen && state.pickerPhase === "placement";
    const target = placementDraft ? state.pickerSurface : selectedPiece()?.surface;
    if (!target) {
      return;
    }
    const change = () => {
      if (kind === "material") {
        target.material = (target.material + direction + MATERIALS.length) % MATERIALS.length;
      } else {
        target.traction =
          (target.traction + direction + TRACTION_LEVELS.length) % TRACTION_LEVELS.length;
      }
    };
    const message = kind === "material" ? "Material changed" : "Traction changed";
    if (placementDraft) {
      change();
      state.lastAction = message;
      render();
      announce(`${message} · placement draft`, true);
      return;
    }
    mutate(message, change, { preserveAttachment: true });
  }

  function enterBoundsMode() {
    finishEditGesture();
    state.canvasGrabId = null;
    state.cornerTransform = null;
    cornerDPadGesture = null;
    state.selectionMarquee = null;
    resetCursorMotion();
    state.pickerOpen = false;
    state.boundsMode = true;
    state.lastAction = "blast zone tool";
    render();
    announce("Blast zone · main stick moves · C-stick changes width and height", true);
  }

  function exitBoundsMode() {
    finishEditGesture();
    state.boundsMode = false;
    state.lastAction = "blast zone done";
    render();
    announce("Blast zone set");
  }

  function resetBlastZone() {
    mutate("Blast zone reset", () => {
      state.blastZone = { left: 42, right: 598, top: 42, bottom: 428 };
    });
  }

  function deselectCanvas() {
    const hadSelection = selectedPieces().length > 0
      || Boolean(state.canvasGrabId)
      || Boolean(state.selectionMarquee);
    state.selectionMarquee = null;
    setSelection([], null, "selection cleared");
    resetCursorMotion(window.performance.now());
    render();
    announce(hadSelection ? "Selection cleared" : "Nothing selected");
  }

  function performBareBAction() {
    if (state.boundsMode) {
      exitBoundsMode();
      return;
    }
    deselectCanvas();
  }

  function undo(options = {}) {
    finishEditGesture({ preserveRepeat: true });
    const snapshot = undoStack.pop();
    if (!snapshot) {
      announce("Nothing to undo");
      return;
    }
    redoStack.push(historySnapshot());
    restoreSnapshot(snapshot);
    if (options.keepBoundsMode) {
      state.boundsMode = true;
    }
    render();
    announce("Undone");
  }

  function redo(options = {}) {
    finishEditGesture({ preserveRepeat: true });
    const snapshot = redoStack.pop();
    if (!snapshot) {
      announce("Nothing to redo");
      return;
    }
    undoStack.push(historySnapshot());
    restoreSnapshot(snapshot);
    if (options.keepBoundsMode) {
      state.boundsMode = true;
    }
    render();
    announce("Redone");
  }

  function heldHistoryDirection() {
    if (inputHeld("q") && !inputHeld("e")) {
      return "undo";
    }
    if (inputHeld("e") && !inputHeld("q")) {
      return "redo";
    }
    return null;
  }

  function runHistoryShortcut(direction = heldHistoryDirection()) {
    if (!direction) {
      return false;
    }
    bPressPending = false;
    const options = { keepBoundsMode: state.boundsMode };
    if (direction === "undo") {
      undo(options);
    } else {
      redo(options);
    }
    return true;
  }

  function saveAndPlay() {
    state.dirty = false;
    state.canvasGrabId = null;
    state.cornerTransform = null;
    cornerDPadGesture = null;
    state.selectionMarquee = null;
    resetCursorMotion();
    state.pickerOpen = false;
    state.pickerPhase = "catalog";
    state.boundsMode = false;
    state.lastAction = "save and play";
    render();
    window.clearTimeout(playTimer);
    playFlash.hidden = false;
    playTimer = window.setTimeout(() => {
      playFlash.hidden = true;
      announce("Prototype stays open so you can keep testing");
    }, 850);
  }

  function resetPrototype() {
    finishEditGesture();
    state = makeInitialState();
    layoutCommandLatch = false;
    levelChordLatch = false;
    bPressPending = false;
    undoStack = [];
    redoStack = [];
    heldKeys.clear();
    catalogDPadGesture = null;
    placementDPadGesture = null;
    canvasDPadGesture = null;
    cornerDPadGesture = null;
    resetCursorMotion();
    cursorPositionUpdates = 0;
    nextPieceNumber = 7;
    playFlash.hidden = true;
    render();
    announce("Prototype reset");
    screen.focus();
  }

  function normalizedKey(event) {
    return event.key.length === 1 ? event.key.toLowerCase() : event.key.toLowerCase();
  }

  function isHandledKey(key) {
    return [
      "a", "b", "x", "y", "z", "q", "e",
      "i", "j", "k", "l", "t", "f", "g", "h",
      "arrowleft", "arrowright", "arrowup", "arrowdown", "enter",
    ].includes(key);
  }

  function applyHeldPickerInputs(withAnnouncement = false, stepFactor = 1) {
    const horizontalC = numericInputAxis("j", "l");
    return transformPickerPreview(horizontalC, withAnnouncement, stepFactor);
  }

  function applyHeldCatalogInputs(withAnnouncement = false) {
    const mainX = inputAxis("arrowleft", "arrowright");
    const mainY = inputAxis("arrowup", "arrowdown");
    const dPadX = inputAxis("f", "h");
    const dPadY = inputAxis("t", "g");
    const dx = Math.sign(mainX || dPadX);
    const dy = Math.sign(mainY || dPadY);
    if (!dx && !dy) {
      return false;
    }
    return moveCatalogCursor(dx, dy, withAnnouncement);
  }

  function beginCatalogDPadGesture() {
    if (!catalogDPadGesture) {
      catalogDPadGesture = {
        pickerIndex: state.pickerIndex,
        pickerPage: state.pickerPage,
        lastAction: state.lastAction,
      };
    }
  }

  function rollbackCatalogDPadGesture() {
    if (!catalogDPadGesture) {
      return false;
    }
    state.pickerIndex = catalogDPadGesture.pickerIndex;
    state.pickerPage = catalogDPadGesture.pickerPage;
    state.lastAction = catalogDPadGesture.lastAction;
    catalogDPadGesture = null;
    render();
    return true;
  }

  function placementDPadMode() {
    if (inputHeld("q") && !inputHeld("e")) {
      return "micro";
    }
    if (inputHeld("e") && !inputHeld("q")) {
      return "grid";
    }
    return "nudge";
  }

  function rollbackInitialPlacementDPadInput() {
    const canRollback = Boolean(
      placementDPadGesture
        && placementDPadGesture.applications === 1
        && Math.abs(state.pickerPosition.x - placementDPadGesture.endPosition.x) < 0.001
        && Math.abs(state.pickerPosition.y - placementDPadGesture.endPosition.y) < 0.001,
    );
    if (!canRollback) {
      return false;
    }
    state.pickerPosition = { ...placementDPadGesture.startPosition };
    state.lastTranslation = deepCopy(placementDPadGesture.startLastTranslation);
    state.lastAction = placementDPadGesture.startLastAction;
    placementDPadGesture.applications = 0;
    placementDPadGesture.endPosition = { ...state.pickerPosition };
    updatePickerPreviewTransform();
    return true;
  }

  function applyHeldPlacementDPadInputs(withAnnouncement = false, options = {}) {
    if (!state.pickerOpen || state.pickerPhase !== "placement" || inputHeld("z")) {
      return false;
    }
    const dx = Math.sign(inputAxis("f", "h"));
    const dy = Math.sign(inputAxis("t", "g"));
    const mode = placementDPadMode();
    if (!dx && !dy) {
      return false;
    }

    if (!placementDPadGesture) {
      placementDPadGesture = {
        startPosition: { ...state.pickerPosition },
        endPosition: { ...state.pickerPosition },
        startLastTranslation: deepCopy(state.lastTranslation),
        startLastAction: state.lastAction,
        applications: 0,
      };
    }
    if (options.replaceInitial) {
      rollbackInitialPlacementDPadInput();
    }

    let moved = false;
    if (mode === "grid") {
      moved = nudgeSelectionOnGrid(dx, dy, withAnnouncement);
    } else {
      const distance = mode === "micro"
        ? PLACEMENT_MICRO_PIXELS
        : PLACEMENT_NUDGE_PIXELS;
      moved = movePickerPreviewBy(
        dx * distance,
        dy * distance,
        false,
        mode === "micro" ? "micro placement" : "nudge placement",
      );
      if (moved && withAnnouncement) {
        announce(mode === "micro" ? "Micro · 0.25 unit" : "Nudge · 1 unit");
      }
    }
    if (moved) {
      placementDPadGesture.applications += 1;
      placementDPadGesture.endPosition = { ...state.pickerPosition };
    }
    return moved;
  }

  function carriedPieces() {
    const grabbed = state.pieces.find((piece) => piece.id === state.canvasGrabId) || null;
    if (!grabbed) {
      return [];
    }
    return state.selectedIds.includes(grabbed.id) ? selectedPieces() : [grabbed];
  }

  function piecePositions(pieces) {
    return Object.fromEntries(pieces.map((piece) => [piece.id, { x: piece.x, y: piece.y }]));
  }

  function positionsMatch(pieces, expected) {
    return pieces.every((piece) => {
      const position = expected[piece.id];
      return position
        && Math.abs(piece.x - position.x) < 0.001
        && Math.abs(piece.y - position.y) < 0.001;
    });
  }

  function rollbackInitialCanvasDPadInput() {
    const pieces = carriedPieces();
    const canRollback = Boolean(
      canvasDPadGesture
        && canvasDPadGesture.applications === 1
        && Math.abs(state.cursor.x - canvasDPadGesture.endCursor.x) < 0.001
        && Math.abs(state.cursor.y - canvasDPadGesture.endCursor.y) < 0.001
        && positionsMatch(pieces, canvasDPadGesture.endPiecePositions),
    );
    if (!canRollback) {
      return false;
    }
    pieces.forEach((piece) => {
      const position = canvasDPadGesture.startPiecePositions[piece.id];
      piece.x = position.x;
      piece.y = position.y;
    });
    state.cursor = { ...canvasDPadGesture.startCursor };
    state.lastTranslation = deepCopy(canvasDPadGesture.startLastTranslation);
    state.lastAction = canvasDPadGesture.startLastAction;
    state.dirty = canvasDPadGesture.startDirty;
    if (canvasDPadGesture.startedEditGesture
      && undoStack.length === canvasDPadGesture.startUndoDepth + 1) {
      undoStack.pop();
      redoStack = deepCopy(canvasDPadGesture.startRedoStack);
      editGestureActive = false;
      editGesturePivot = null;
      gridGestureActive = false;
    }
    canvasDPadGesture.applications = 0;
    canvasDPadGesture.endCursor = { ...state.cursor };
    canvasDPadGesture.endPiecePositions = piecePositions(pieces);
    render();
    return true;
  }

  function applyHeldCanvasDPadInputs(withAnnouncement = false, options = {}) {
    if (!state.canvasGrabId || state.pickerOpen || state.boundsMode || inputHeld("z")) {
      return false;
    }
    const dx = Math.sign(inputAxis("f", "h"));
    const dy = Math.sign(inputAxis("t", "g"));
    const mode = placementDPadMode();
    if (!dx && !dy) {
      return false;
    }

    if (!canvasDPadGesture) {
      const pieces = carriedPieces();
      canvasDPadGesture = {
        startCursor: { ...state.cursor },
        endCursor: { ...state.cursor },
        startPiecePositions: piecePositions(pieces),
        endPiecePositions: piecePositions(pieces),
        startLastTranslation: deepCopy(state.lastTranslation),
        startLastAction: state.lastAction,
        startDirty: state.dirty,
        startUndoDepth: undoStack.length,
        startRedoStack: deepCopy(redoStack),
        startedEditGesture: !editGestureActive,
        applications: 0,
      };
    }
    if (options.replaceInitial) {
      rollbackInitialCanvasDPadInput();
    }

    let moved = false;
    if (mode === "grid") {
      moved = nudgeSelectionOnGrid(dx, dy, withAnnouncement);
    } else {
      const distance = mode === "micro"
        ? PLACEMENT_MICRO_PIXELS
        : PLACEMENT_NUDGE_PIXELS;
      moved = moveSelectionCursorBy(dx * distance, dy * distance, false);
      if (moved && withAnnouncement) {
        announce(mode === "micro" ? "Micro · 0.25 unit" : "Nudge · 1 unit");
      }
    }
    if (moved) {
      canvasDPadGesture.applications += 1;
      canvasDPadGesture.endCursor = { ...state.cursor };
      canvasDPadGesture.endPiecePositions = piecePositions(carriedPieces());
    }
    return moved;
  }

  function rollbackInitialCornerDPadInput() {
    const gesture = cornerDPadGesture;
    const transform = state.cornerTransform;
    const piece = cornerTransformPiece(transform);
    const canRollback = Boolean(
      gesture
        && transform
        && piece
        && gesture.applications === 1
        && Math.abs(state.cursor.x - gesture.endCursor.x) < 0.001
        && Math.abs(state.cursor.y - gesture.endCursor.y) < 0.001,
    );
    if (!canRollback) {
      return false;
    }
    Object.assign(piece, deepCopy(gesture.startPiece));
    gesture.startPieces.forEach((start) => {
      const member = state.pieces.find((item) => item.id === start.id);
      if (member) Object.assign(member, deepCopy(start));
    });
    transform.initialPieces = deepCopy(selectedPieces());
    state.cursor = { ...gesture.startCursor };
    transform.initialPiece = deepCopy(piece);
    transform.initialHandle = {
      ...pieceWorldCorners(piece)[transform.activeCorner],
    };
    state.lastAction = gesture.startLastAction;
    state.dirty = gesture.startDirty;
    if (gesture.startedEditGesture && undoStack.length === gesture.startUndoDepth + 1) {
      undoStack.pop();
      redoStack = deepCopy(gesture.startRedoStack);
      editGestureActive = false;
      editGesturePivot = null;
      gridGestureActive = false;
    }
    gesture.applications = 0;
    gesture.endCursor = { ...state.cursor };
    render();
    return true;
  }

  function applyHeldCornerDPadInputs(withAnnouncement = false, options = {}) {
    const transform = state.cornerTransform;
    const piece = cornerTransformPiece(transform);
    if (!transform || !piece || state.pickerOpen || state.boundsMode || inputHeld("z")) {
      return false;
    }
    const dx = Math.sign(inputAxis("f", "h"));
    const dy = Math.sign(inputAxis("t", "g"));
    if (!dx && !dy) {
      return false;
    }
    if (transform.mode === "rotate" && !dx) {
      if (withAnnouncement) {
        announce("Pinned turn · D-pad left / right", true);
      }
      return false;
    }
    if (!cornerDPadGesture) {
      cornerDPadGesture = {
        startCursor: { ...state.cursor },
        endCursor: { ...state.cursor },
        startPiece: deepCopy(piece),
        startPieces: deepCopy(selectedPieces()),
        startLastAction: state.lastAction,
        startDirty: state.dirty,
        startUndoDepth: undoStack.length,
        startRedoStack: deepCopy(redoStack),
        startedEditGesture: !editGestureActive,
        applications: 0,
      };
    }
    if (options.replaceInitial) {
      rollbackInitialCornerDPadInput();
    }

    const mode = placementDPadMode();
    if (transform.mode === "rotate") {
      const turnStep = mode === "micro"
        ? 1
        : mode === "grid" ? 15 : CORNER_TURN_STEP_DEGREES;
      const targetRotation = nextFixedBoundary(piece.rotation || 0, dx, turnStep);
      const moved = rotateCornerBy(targetRotation - (piece.rotation || 0), false);
      if (moved) {
        cornerDPadGesture.applications += 1;
        cornerDPadGesture.endCursor = { ...state.cursor };
        if (withAnnouncement) {
          announce(`Pinned turn · ${Math.round(piece.rotation * 100) / 100}° · ${turnStep}° step`);
        }
      }
      return moved;
    }
    let deltaX;
    let deltaY;
    if (mode === "grid") {
      const nextX = dx
        ? nextGridLine(state.cursor.x, STAGE_ORIGIN.x, GRID_STEP_PIXELS, dx)
        : state.cursor.x;
      const nextY = dy
        ? nextGridLine(state.cursor.y, STAGE_ORIGIN.y, GRID_STEP_PIXELS, dy)
        : state.cursor.y;
      deltaX = nextX - state.cursor.x;
      deltaY = nextY - state.cursor.y;
    } else {
      const distance = mode === "micro" ? PLACEMENT_MICRO_PIXELS : PLACEMENT_NUDGE_PIXELS;
      deltaX = dx * distance;
      deltaY = dy * distance;
    }
    const moved = moveSelectionCursorBy(deltaX, deltaY, false);
    if (moved) {
      cornerDPadGesture.applications += 1;
      cornerDPadGesture.endCursor = { ...state.cursor };
      if (withAnnouncement) {
        announce(mode === "micro"
          ? "Corner micro · 0.25 unit"
          : mode === "grid" ? "Corner fast · 5 units" : "Corner nudge · 1 unit");
      }
    }
    return moved;
  }

  function heldLayoutShortcutKey() {
    if (state.boundsMode) {
      return inputHeld("g") ? "g" : null;
    }
    return ["f", "t", "h", "g"].find((key) => inputHeld(key)) || null;
  }

  function applyLayoutShortcut(key = heldLayoutShortcutKey()) {
    if (!key || layoutCommandLatch) {
      return false;
    }
    layoutCommandLatch = true;
    if (key === "g") {
      toggleControlReference();
      // Opening the reference clears transient state, but the same physical
      // D-pad gesture must remain consumed until every direction is neutral.
      layoutCommandLatch = true;
      return true;
    }
    return centerLayoutTarget({ f: "stage", t: "blast", h: "base" }[key]);
  }

  function applyHeldCameraInputs(withAnnouncement = false, stepFactor = 1) {
    const dx = numericInputAxis("arrowleft", "arrowright");
    const dy = numericInputAxis("arrowup", "arrowdown");
    const zoom = numericInputAxis("k", "i");
    if (!dx && !dy && !zoom) {
      return false;
    }
    state.camera.x = clamp(state.camera.x + dx * 12 * stepFactor, -180, 180);
    state.camera.y = clamp(state.camera.y + dy * 12 * stepFactor, -140, 140);
    state.camera.zoom = clamp(
      state.camera.zoom + zoom * 0.08 * stepFactor,
      0.55,
      1.85,
    );
    state.lastAction = "camera control";
    render();
    if (withAnnouncement) {
      announce("Camera control");
    }
    return true;
  }

  function advanceNumericAdjustments(timestamp) {
    if (!Number.isFinite(timestamp)) {
      return false;
    }
    if (adjustmentFrameAt === null) {
      adjustmentFrameAt = timestamp;
      return false;
    }
    const deltaMs = clamp(timestamp - adjustmentFrameAt, 0, CURSOR_MOTION.maxFrameMs);
    adjustmentFrameAt = timestamp;
    if (!deltaMs || state.buttonReferenceOpen
      || (state.pickerOpen && state.pickerPhase === "catalog")
      || inputHeld("z")) {
      return false;
    }

    const mainX = numericInputAxis("arrowleft", "arrowright");
    const mainY = numericInputAxis("arrowup", "arrowdown");
    const cX = numericInputAxis("j", "l");
    const cY = numericInputAxis("k", "i");
    const mainActive = Boolean(mainX || mainY);
    const cActive = Boolean(cX || cY);
    const stepFactor = deltaMs / ANALOG_REFERENCE_INTERVAL;

    finishCStickGestureAtNeutral();

    if (state.boundsMode) {
      if (!mainActive && !cActive && editGestureActive) {
        finishEditGesture({ preserveRepeat: true });
        return false;
      }
      return mainActive || cActive
        ? applyHeldBoundsInputs(false, stepFactor)
        : false;
    }
    if (cameraMode()) {
      return mainActive || cActive
        ? applyHeldCameraInputs(false, stepFactor)
        : false;
    }
    if (state.pickerOpen && state.pickerPhase === "placement") {
      return cActive ? applyHeldPickerInputs(false, stepFactor) : false;
    }
    return cActive ? applyHeldDirectInputs(false, stepFactor) : false;
  }

  function repeatHeldInputs(timestamp) {
    pollGamepads();
    if (state.buttonReferenceOpen) {
      adjustmentFrameAt = timestamp;
      window.requestAnimationFrame(repeatHeldInputs);
      return;
    }
    advanceSelectionCursor(timestamp);
    advanceNumericAdjustments(timestamp);
    if (timestamp >= continuousNextAt) {
      if (state.pickerOpen && state.pickerPhase === "catalog") {
        applyHeldCatalogInputs();
        continuousNextAt = timestamp + CONTINUOUS_REPEAT_INTERVAL;
      } else if (inputHeld("z")) {
        continuousNextAt = timestamp + CONTINUOUS_REPEAT_INTERVAL;
      } else if (state.pickerOpen && state.pickerPhase === "placement") {
        if ([...D_PAD_KEYS].some((key) => inputHeld(key))) {
          applyHeldPlacementDPadInputs();
          continuousNextAt = timestamp + CONTINUOUS_REPEAT_INTERVAL;
        } else {
          continuousNextAt = Number.POSITIVE_INFINITY;
        }
      } else if (state.cornerTransform
        && [...D_PAD_KEYS].some((key) => inputHeld(key))) {
        applyHeldCornerDPadInputs();
        continuousNextAt = timestamp + CONTINUOUS_REPEAT_INTERVAL;
      } else if (state.canvasGrabId
        && [...D_PAD_KEYS].some((key) => inputHeld(key))) {
        applyHeldCanvasDPadInputs();
        continuousNextAt = timestamp + CONTINUOUS_REPEAT_INTERVAL;
      } else {
        continuousNextAt = Number.POSITIVE_INFINITY;
      }
    }
    window.requestAnimationFrame(repeatHeldInputs);
  }

  function handleKeyDown(event) {
    const key = normalizedKey(event);
    if (!isHandledKey(key)) {
      return;
    }
    event.preventDefault();
    const firstPress = !inputHeld(key);
    heldKeys.add(key);
    if (!firstPress || event.repeat) {
      return;
    }
    handleLogicalKeyDown(key, "keyboard");
  }

  function dPadHeldBeforeModifier(source, previouslyHeld = null) {
    const wasHeld = (directionKey) => source === "gamepad"
      ? Boolean(previouslyHeld?.get(directionKey))
      : heldKeys.has(directionKey);
    if (state.boundsMode) {
      return wasHeld("g") ? "g" : null;
    }
    return ["f", "t", "h", "g"].find(wasHeld) || null;
  }

  function handleLogicalKeyDown(key, source = "keyboard", previouslyHeld = null) {
    if (state.buttonReferenceOpen) {
      if (key === "b") {
        toggleControlReference(false);
      } else if ((key === "g" && inputHeld("z"))
        || (key === "z" && dPadHeldBeforeModifier(source, previouslyHeld) === "g")) {
        toggleControlReference(false);
        layoutCommandLatch = true;
      }
      return;
    }

    const placementDraft = state.pickerOpen && state.pickerPhase === "placement";
    const catalogOpen = state.pickerOpen && state.pickerPhase === "catalog";
    if (!catalogOpen && !state.boundsMode
      && ((key === "q" && inputHeld("z")) || (key === "z" && inputHeld("q")))) {
      if (!levelChordLatch) {
        levelChordLatch = true;
        levelSelection();
      }
      return;
    }
    if (placementDraft
      && (key === "q" || key === "e")
      && !inputHeld(key === "q" ? "e" : "q")
      && !inputHeld("z")
      && dPadHeldBeforeModifier(source, previouslyHeld)) {
      continuousNextAt = window.performance.now() + CONTINUOUS_INITIAL_DELAY;
      applyHeldPlacementDPadInputs(true, { replaceInitial: true });
      return;
    }

    if (state.cornerTransform
      && (key === "q" || key === "e")
      && !inputHeld(key === "q" ? "e" : "q")
      && !inputHeld("z")
      && dPadHeldBeforeModifier(source, previouslyHeld)) {
      continuousNextAt = window.performance.now() + CONTINUOUS_INITIAL_DELAY;
      applyHeldCornerDPadInputs(true, { replaceInitial: true });
      return;
    }

    if (state.canvasGrabId
      && (key === "q" || key === "e")
      && !inputHeld(key === "q" ? "e" : "q")
      && !inputHeld("z")
      && dPadHeldBeforeModifier(source, previouslyHeld)) {
      continuousNextAt = window.performance.now() + CONTINUOUS_INITIAL_DELAY;
      applyHeldCanvasDPadInputs(true, { replaceInitial: true });
      return;
    }

    if (DIRECT_TRANSFORM_KEYS.has(key)
      || (state.cornerTransform && D_PAD_KEYS.has(key))
      || (state.canvasGrabId && D_PAD_KEYS.has(key))
      || (placementDraft && D_PAD_KEYS.has(key))
      || (state.pickerOpen && state.pickerPhase === "catalog" && D_PAD_KEYS.has(key))) {
      continuousNextAt = window.performance.now() + CONTINUOUS_INITIAL_DELAY;
    }

    if (key === "enter") {
      saveAndPlay();
      return;
    }

    if (catalogOpen) {
      const heldDirection = dPadHeldBeforeModifier(source, previouslyHeld);
      if (key === "z") {
        if (heldDirection === "g") {
          rollbackCatalogDPadGesture();
          applyLayoutShortcut("g");
        } else {
          announce("D-pad down · all controls", true);
        }
      } else if (inputHeld("z")) {
        if (key === "g") {
          rollbackCatalogDPadGesture();
          applyLayoutShortcut("g");
        }
      } else if (key === "a") {
        beginPlacement();
      } else if (key === "b") {
        closePicker();
      } else if (key === "x") {
        toggleCatalogFavorite();
      } else if (key === "q") {
        cycleCatalogCategory(-1);
      } else if (key === "e") {
        cycleCatalogCategory(1);
      } else if (CATALOG_NAVIGATION_KEYS.has(key)) {
        if (D_PAD_KEYS.has(key)) {
          beginCatalogDPadGesture();
        }
        applyHeldCatalogInputs(true);
      }
      return;
    }

    if (!state.pickerOpen) {
      if (key === "b" && !inputHeld("z")) {
        if (!runHistoryShortcut()) {
          bPressPending = true;
        }
        return;
      }
      if ((key === "q" || key === "e")
        && inputHeld("b")
        && bPressPending
        && !inputHeld("z")
        && runHistoryShortcut()) {
        return;
      }
      if (key === "z" && inputHeld("b") && bPressPending && !state.boundsMode) {
        bPressPending = false;
        toggleSurface("techable", "Techable");
        return;
      }
    }

    if (state.cornerTransform && key === "x" && !inputHeld("z")) {
      setCornerTransformMode("rotate");
      return;
    }

    if (key === "z") {
      const heldDirection = dPadHeldBeforeModifier(source, previouslyHeld);
      if (placementDraft && heldDirection) {
        rollbackInitialPlacementDPadInput();
      } else if (state.cornerTransform && heldDirection) {
        rollbackInitialCornerDPadInput();
      } else if (state.canvasGrabId && heldDirection) {
        rollbackInitialCanvasDPadInput();
      }
      state.layoutAxis = null;
      layoutCommandLatch = false;
      render();
      if (applyLayoutShortcut(heldDirection)) {
        return;
      }
      announce(state.boundsMode
        ? "Blast-zone controls are live while Z is held"
        : "Surface shortcuts are live while Z is held", true);
      return;
    }

    if (inputHeld("z") && D_PAD_KEYS.has(key)) {
      if (key === "g" || !state.boundsMode) {
        applyLayoutShortcut(key);
      }
      return;
    }

    if (state.boundsMode) {
      if (key === "a") {
        exitBoundsMode();
      } else if (key === "x") {
        resetBlastZone();
      } else if (key === "q" || key === "e") {
        render();
        announce(key === "q" ? "Precision bounds control" : "Fast bounds control", true);
      } else if (source === "keyboard" && DIRECT_TRANSFORM_KEYS.has(key)) {
        applyHeldBoundsInputs(true, KEYBOARD_TAP_STEP_FACTOR);
      }
      return;
    }

    if (state.pickerOpen && state.pickerPhase === "placement") {
      if (D_PAD_KEYS.has(key)) {
        applyHeldPlacementDPadInputs(true);
        return;
      }
      if (inputHeld("z")) {
        if (key === "a") {
          toggleSurface("dropThrough", "Drop-through");
        } else if (key === "b") {
          toggleSurface("techable", "Techable");
        } else if (key === "x") {
          toggleSurface("leftLedge", "Left ledge");
        } else if (key === "y") {
          toggleSurface("rightLedge", "Right ledge");
        } else if (key === "j") {
          cycleSurface("material", -1);
        } else if (key === "l") {
          cycleSurface("material", 1);
        } else if (key === "i") {
          cycleSurface("traction", 1);
        } else if (key === "k") {
          cycleSurface("traction", -1);
        }
        return;
      }
      if (key === "x") {
        resetCursorMotion(window.performance.now());
        render();
        announce("Resize · stick width / height", true);
      } else if (key === "q" || key === "e") {
        render();
        announce(key === "q" ? "Fine adjustment" : "Fast adjustment", true);
      } else if (key === "a") {
        placePickerPart();
      } else if (key === "b") {
        closePicker();
      } else if (source === "keyboard" && MAIN_STICK_KEYS.has(key)) {
        pulseKeyboardCursor();
      } else if (source === "keyboard" && C_STICK_KEYS.has(key)) {
        applyHeldPickerInputs(true, KEYBOARD_TAP_STEP_FACTOR);
      }
      return;
    }

    if (inputHeld("z")) {
      if (key === "a") {
        toggleSurface("dropThrough", "Drop-through");
      } else if (key === "b") {
        toggleSurface("techable", "Techable");
      } else if (key === "x") {
        toggleSurface("leftLedge", "Left ledge");
      } else if (key === "y") {
        toggleSurface("rightLedge", "Right ledge");
      } else if (key === "j") {
        cycleSurface("material", -1);
      } else if (key === "l") {
        cycleSurface("material", 1);
      } else if (key === "i") {
        cycleSurface("traction", 1);
      } else if (key === "k") {
        cycleSurface("traction", -1);
      }
      return;
    }

    if (key === "q" || key === "e") {
      if (cameraMode()) {
        render();
        announce("Camera control", true);
      } else {
        render();
        if (state.canvasGrabId || state.cornerTransform) {
          announce(key === "q" ? "Fine adjustment" : "Fast adjustment", true);
        }
      }
      return;
    }

    if (cameraMode()) {
      if (key === "x") {
        resetCamera();
      } else if (source === "keyboard" && DIRECT_TRANSFORM_KEYS.has(key)) {
        applyHeldCameraInputs(true, KEYBOARD_TAP_STEP_FACTOR);
      }
      return;
    }

    if (state.canvasGrabId && D_PAD_KEYS.has(key)) {
      applyHeldCanvasDPadInputs(true);
      return;
    }

    if (state.cornerTransform && D_PAD_KEYS.has(key)) {
      applyHeldCornerDPadInputs(true);
      return;
    }

    if (key === "a") {
      if (inputHeld("q") && !inputHeld("e")) {
        enterBoundsMode();
      } else if (inputHeld("e") && !inputHeld("q")) {
        openPicker();
      } else if (!state.canvasGrabId && !state.cornerTransform) {
        beginCanvasSelection();
      }
    } else if (key === "x" && !inputHeld("q")) {
      duplicateSelected(inputHeld("e") && !inputHeld("q"));
    } else if (key === "y" && !inputHeld("q")) {
      deleteSelected();
    } else if (source === "keyboard" && MAIN_STICK_KEYS.has(key)) {
      pulseKeyboardCursor();
    } else if (source === "keyboard" && C_STICK_KEYS.has(key)) {
      applyHeldDirectInputs(true, KEYBOARD_TAP_STEP_FACTOR);
    }
  }

  function handleKeyUp(event) {
    const key = normalizedKey(event);
    const wasHeld = heldKeys.delete(key);
    if (!wasHeld) {
      return;
    }
    handleLogicalKeyUp(key, "keyboard");
  }

  function handleLogicalKeyUp(key, source = "gamepad") {
    if (inputHeld(key)) {
      return;
    }
    if (key === "b" && bPressPending) {
      bPressPending = false;
      performBareBAction();
      return;
    }
    if (key === "a") {
      if (state.cornerTransform) {
        commitCornerTransform();
      } else if (state.canvasGrabId) {
        finishCanvasDrag();
      } else if (state.selectionMarquee) {
        finishMarqueeSelection();
      }
    }
    if (key === "x" && state.cornerTransform?.mode === "rotate") {
      setCornerTransformMode("resize");
    }
    if ((key === "z" || key === "q") && !(inputHeld("z") && inputHeld("q"))) {
      levelChordLatch = false;
    }
    if (D_PAD_KEYS.has(key)
      && ![...D_PAD_KEYS].some((directionKey) => inputHeld(directionKey))) {
      layoutCommandLatch = false;
      catalogDPadGesture = null;
      placementDPadGesture = null;
      canvasDPadGesture = null;
      cornerDPadGesture = null;
    }
    if (state.buttonReferenceOpen) {
      if (source === "keyboard" && MAIN_STICK_KEYS.has(key)) {
        resetCursorMotion(window.performance.now());
      }
      if (key === "z") {
        state.layoutAxis = null;
        layoutCommandLatch = false;
        render();
      }
      return;
    }
    const mainStickReleased = MAIN_STICK_KEYS.has(key)
      && ![...MAIN_STICK_KEYS].some((mainKey) => inputHeld(mainKey));
    if (mainStickReleased) {
      resetCursorMotion(window.performance.now());
      renderSelectionTools();
      if (state.boundsMode
        && !numericInputAxis("j", "l")
        && !numericInputAxis("k", "i")) {
        finishEditGesture({ preserveRepeat: true });
      }
    }
    if (key === "x") {
      if (state.pickerOpen && state.pickerPhase === "placement") {
        resetCursorMotion(window.performance.now());
        render();
      } else {
        renderStageTools();
      }
    }
    const cStickReleased = C_STICK_KEYS.has(key)
      && ![...C_STICK_KEYS].some((cKey) => inputHeld(cKey));
    if (cStickReleased) {
      finishCStickGestureAtNeutral();
      render();
    }
    const finishedGridMove = key === "e" && gridGestureActive && !state.canvasGrabId;
    if (finishedGridMove) {
      finishEditGesture();
    }
    if (key === "z") {
      state.layoutAxis = null;
      layoutCommandLatch = false;
      render();
      if (!state.pickerOpen || state.pickerPhase === "placement") {
        announce(state.boundsMode ? "Bounds deck hidden" : "Controls hidden · keep building");
      }
    } else if ((key === "q" || key === "e") && !cameraMode()) {
      render();
      if (finishedGridMove) {
        announce("Fast move set");
      } else if (state.boundsMode) {
        announce("Direct bounds control");
      } else if (state.pickerOpen && state.pickerPhase === "placement") {
        announce("Direct placement");
      } else if (!state.pickerOpen && (state.canvasGrabId || state.cornerTransform)) {
        announce("Direct editing");
      }
    }
  }

  screen.addEventListener("keydown", handleKeyDown);
  document.addEventListener("keyup", handleKeyUp);
  window.addEventListener("blur", () => {
    gamepadInputSuspended = true;
    state.selectionMarquee = null;
    state.canvasGrabId = null;
    state.cornerTransform = null;
    state.layoutAxis = null;
    layoutCommandLatch = false;
    levelChordLatch = false;
    bPressPending = false;
    heldKeys.clear();
    catalogDPadGesture = null;
    placementDPadGesture = null;
    canvasDPadGesture = null;
    cornerDPadGesture = null;
    releaseGamepadInputs();
    resetCursorMotion();
    finishEditGesture();
    render();
  });
  window.addEventListener("focus", () => {
    gamepadInputSuspended = false;
  });
  document.addEventListener("visibilitychange", () => {
    gamepadInputSuspended = document.hidden;
    if (document.hidden) {
      state.selectionMarquee = null;
      state.canvasGrabId = null;
      state.cornerTransform = null;
      state.layoutAxis = null;
      layoutCommandLatch = false;
      levelChordLatch = false;
      bPressPending = false;
      catalogDPadGesture = null;
      placementDPadGesture = null;
      canvasDPadGesture = null;
      cornerDPadGesture = null;
      releaseGamepadInputs();
      resetCursorMotion();
      finishEditGesture();
      render();
    }
  });
  window.addEventListener("gamepadconnected", pollGamepads);
  window.addEventListener("gamepaddisconnected", pollGamepads);
  screen.addEventListener("pointerdown", () => screen.focus());
  controlsPanel.addEventListener("pointerdown", () => screen.focus());
  toggleCrtButton.addEventListener("click", () => {
    state.crtSoft = !state.crtSoft;
    render();
    screen.focus();
  });
  cycleGamepadProfileButton.addEventListener("click", () => {
    const currentIndex = GAMEPAD_PROFILE_PREFERENCES.indexOf(gamepadProfilePreference);
    gamepadProfilePreference = GAMEPAD_PROFILE_PREFERENCES[
      (currentIndex + 1) % GAMEPAD_PROFILE_PREFERENCES.length
    ];
    saveGamepadProfilePreference();
    releaseGamepadInputs();
    lastGamepadStatusSignature = "";
    pollGamepads();
    render();
    announce(`Controller mapping · ${gamepadProfilePreference === "auto" ? "automatic" : gamepadProfileLabel(gamepadProfilePreference)}`);
    screen.focus();
  });
  resetButton.addEventListener("click", resetPrototype);

  window.getPrototypeState = publicSnapshot;
  window.setPrototypeGamepadsForTest = (gamepads) => {
    gamepadOverride = gamepads === null ? null : Array.from(gamepads || []);
    lastGamepadStatusSignature = "";
    pollGamepads();
    return publicSnapshot();
  };

  render();
  pollGamepads();
  window.requestAnimationFrame(repeatHeldInputs);
})();
