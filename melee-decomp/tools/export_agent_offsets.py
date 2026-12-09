#!/usr/bin/env -S uv run python
"""Export Dolphin agent introspection symbols from a built Melee ELF."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
from pathlib import Path
from typing import Any


SCHEMA = "melee.agent.offsets/v1"

# Stable telemetry names map to source symbols, never guessed runtime addresses.
# The alias retains its canonical key so existing scenarios remain compatible.
SOURCE_SYMBOL_ALIASES = {
    "gm_803DDB80_MinorScenes": "gm_Mode_Training_States",
    "gm_803DFDD8_MinorScenes": "gm_Mode_Boot_States",
    "gm_803DFE18_MinorScenes": "gm_Mode_MemCard_States",
    "gm_80479D30": "state_machine",
    "HSD_GObj_804D7824": "HSD_GObjGXLinkHead",
    "HSD_GObj_Entities": "HSD_GObjPLinkHead",
    "lb_8001CE78": "lbCardGame_DecideGameMode",
    "lb_80433318": "lbCardGame_State",
    "lbl_8046B6A0": "controller",
    "mnStageSel_804D6C90": "mnStageSel_State",
    "Ground_803DFEDC": "stage_datas",
    "grOp_803E6688": "grOp_StageCallbacks",
}


def export_telemetry_symbols(symbols, wanted):
    exported = {}
    for name in sorted(wanted):
        source_name = name if name in symbols else SOURCE_SYMBOL_ALIASES.get(name)
        if source_name not in symbols:
            continue
        exported[name] = {**symbols[source_name], "source_symbol": source_name}
        if source_name != name:
            exported[source_name] = exported[name]
    return exported


BASE_SYMBOLS = (
    "gm_803DDB80_MinorScenes",
    "gm_803DFDD8_MinorScenes",
    "gm_803DFE18_MinorScenes",
    "gm_80479D30",
    "gm_80479D58",
    "gm_804D6720",
    "gmMainLib_804D3EE0",
    "HSD_GObj_804D7820",
    "HSD_GObj_804D7824",
    "HSD_GObj_Entities",
    "lb_8001CE78",
    "lb_80433318",
    "lbl_8046B6A0",
    "mnCharSel_803F0DFC",
    "mnCharSel_804A0BC0",
    "mnCharSel_804A0BD0",
    "mnCharSel_804D6CB0",
    "mnCharSel_804D6CF0",
    "mnCharSel_804D6CF1",
    "mnCharSel_804D6CF5",
    "mnCharSel_804D6CF6",
    "mnCharSel_804D6CF7",
    "mnStageSel_803F06D0",
    "mnStageSel_804D6C90",
    "mnStageSel_804D6CA0",
    "mnStageSel_804D6CA4",
    "mnStageSel_804D6CAC",
    "mnStageSel_804D6CAD",
    "mnStageSel_804D6CAE",
    "mnStageSel_804D6CAF",
    "mn_804A04F0",
    "player_slots",
    "plinklow_gobjs",
    "stage_info",
)

CUSTOM_STAGE_SYMBOLS = (
    "mnCharSel_SkinPackIndex",
    "mnCharSel_SkinCostume",
    "mnCharSel_SkinPortraitTObj",
    "mnCharSel_SkinPortraitImage",
    "ftFc_CostumeList",
    "ftFc_Init_CostumeStrings",
    "ftCa_CostumeList",
    "ftCa_Init_CostumeStrings",
    "ftMs_CostumeList",
    "ftMs_Init_CostumeStrings",
    "CostumeListsForeachCharacter",
    "__ExternalInitStart",
    "__ExternalInitEnd",
    "__ExternalTextStart",
    "__ExternalTextEnd",
    "Ground_803DFEDC",
    "grCustomHost_StageData",
    "grCustomStageBaseOverrideBySlot",
    "grCustomStagePhysicalOverrideByLoadId",
    "grCustomStageDatPathByLoadId",
    "grCustomStageBaseOverrideBySssSlot",
    "grCustomStagePhysicalOverrideBySssSlot",
    "grCustomStageDatPathBySssSlot",
    "grCustomStageExternalKindBySssSlot",
    "grCustomStageMexSourceKindBySssSlot",
    "grCustomStageMexInternalIdBySssSlot",
    "grCustomStageMexCompanionPathBySssSlot",
    "grCustomStageMexSourceStageFilenameBySssSlot",
    "grExternalStageAddressRemapCount",
    "grExternalStageAddressDeltaCount",
    "grExternalStageVanillaAddressByIndex",
    "grExternalStageAddressDeltaIndexByIndex",
    "grExternalStageAddressDeltaByIndex",
    "grExternalStageRuntimeKind",
    "grExternalStageRuntimeLoadStatus",
    "grExternalStageRuntimeFailureReason",
    "grExternalStageRuntimeArchive",
    "grExternalStageRuntimeHostData",
    "grExternalStageRuntimeHostStageId",
    "grExternalStageRuntimeConfiguredMapCount",
    "grExternalStageRuntimeGroundMapCount",
    "grExternalStageRuntimeGroundCreateCount",
    "grExternalStageRuntimeLastMapId",
    "grExternalStageRuntimeMapHead",
    "grExternalStageRuntimeLastGroundGObj",
    "grExternalStageRuntimeFactoryRemapCount",
    "grExternalStageRuntimeFactoryAddress",
    "grExternalStageRuntimeFactoryPatchAddress",
    "grExternalStageRuntimeFactoryInstruction",
    "grExternalStageRuntimeObjectAttachCount",
    "grExternalStageRuntimeObjectExistingKind",
    "grExternalStageRuntimeObjectRequestedKind",
    "grExternalStageRuntimeObjectGObj",
    "grExternalStageRuntimeObjectAddress",
    "grExternalStageRuntimeLifecycleStatus",
    "grExternalStageRuntimeLifecycleCallback",
    "grExternalStageRuntimeDamageHazardRegisterCount",
    "grExternalStageRuntimeDamageHazardGround",
    "grExternalStageRuntimeDamageHazardCallback",
    "grExternalStageRuntimeDamageHazardCallCount",
    "grExternalStageRuntimeDamageHazardActiveCount",
    "grExternalStageRuntimeStageSfxCallCount",
    "grExternalStageRuntimeLastStageSfxId",
    "grExternalStageRuntimeBridgedStageSfxCount",
    "grExternalStageRuntimeActorProcCallCount",
    "grExternalStageRuntimeActorSanitizeCount",
    "grExternalStageRuntimeActorQuarantineCount",
    "grExternalStageRuntimeActorBindingCount",
    "grExternalStageRuntimeActorBindingMissCount",
    "grExternalStageRuntimeActorBindingReleaseCount",
    "grExternalStageRuntimeLastSanitizedMapId",
    "grExternalStageRuntimeLastQuarantinedMapId",
    "grExternalStageRuntimeQuarantinedMapMask",
    "grExternalStageRuntimeQuarantinedMapMaskHigh",
    "grExternalStageRuntimeMexSourceKind",
    "grExternalStageRuntimeMexInternalId",
    "grExternalStageRuntimeMexCallbackFamily",
    "grExternalStageRuntimeMexCompanionPath",
    "grExternalStageRuntimeMexSourceStageFilename",
    "grExternalStageRuntimeMexCompanionArchive",
    "grExternalStageRuntimeMexData",
    "grExternalStageRuntimeMexDescriptor",
    "grExternalStageRuntimeMexMapCallbackMode",
    "grExternalStageRuntimeMexMapCallbacks",
    "grExternalStageRuntimeMexResolvedMapCallbacks",
    "grExternalStageRuntimeMexMapCallbackCount",
    "grExternalStageRuntimeMexMovingCollision",
    "grExternalStageRuntimeMexMovingCollisionCount",
    "grExternalStageRuntimeMexDirectCallbackCount",
    "grExternalStageRuntimeMexRemappedCallbackCount",
    "grExternalStageRuntimeMexUnmappedCallback",
    "ft_80459A8C",
    "ft_804D6570",
    "grCustomStageSelectedSssSlot",
    "grCustomStageHarnessForceSssSlot",
    "grCustomStageSssCursorSnapRequest",
    "grCustomStageSssEditorEntryCheckCount",
    "grCustomStageSssEditorEntryYSeenCount",
    "grCustomStageSssEditorEntryLastYTriggerWord",
    "grCustomStageSssEditorEntryLastYSlot",
    "grCustomStageSssEditorEntryLastYState",
    "grCustomStageSssEditorEntryLastYEditable",
    "grCustomStageSssEditorEntryLastYActiveController",
    "grCustomStageSssEditorEntryAttemptCount",
    "grCustomStageSssEditorEntryLastController",
    "grCustomStageSssEditorEntryLastStartSucceeded",
    "grCustomStageSssEditorEntryRequestCount",
    "mnStageSel_804D50A0",
    "grCustomStageHarnessRandomStageMask",
    "grCustomStageHarnessRandomStageMaskHigh",
    "grCustomStageRandomSelectionCount",
    "grCustomStageRandomLastSelectedSlot",
    "grCustomStageRandomLastHadEnabledSlot",
    "grCustomStageRandomLastMask",
    "grCustomStageAutoStartSingleSlot",
    "grCustomStagePreviewFlags",
    "grCustomStageApplyUcf",
    "grCustomStageUnlockAllCharacters",
    "grCustomStageUnlockAllTrophies",
    "gmCustomTrophyOwnedCount",
    "gmCustomTrophyPendingNoticeCount",
    "grCustomStageBootToVsCss",
    "grCustomTestLaunchConfig",
    "grCustomCameraWholeStageActive",
    "grCustomCameraFitLeft",
    "grCustomCameraFitRight",
    "grCustomCameraFitTop",
    "grCustomCameraFitBottom",
    "grCustomCameraFitDistance",
    "grCustomCameraFitCount",
    "grCustomStageTitleOnFrameCount",
    "grCustomStageTitleOnEnterCount",
    "grCustomStageTitleRedirectCount",
    "grCustomStageTitleLastRedirectTarget",
    "grCustomStageTitleLastBootFlag",
    "grCustomStageStartupDecideCount",
    "grCustomStageStartupDispatchCount",
    "grCustomStageStartupLastBootFlag",
    "grCustomStageStartupSceneBefore",
    "grCustomStageStartupSceneSelected",
    "grCustomStageDisableItems",
    "grCustomStageDisableRumble",
    "gmCustomSettingsRetroMeleeEnabled",
    "gmCustomSettingsRandomizedStageMusicEnabled",
    "gmCustomSettingsAnimeleeEnabled",
    "gmCustomSettingsAnimeleeRevision",
    "mnCustomSettingsMenuOpen",
    "grCustomStageTournamentStockCount",
    "grCustomStageTournamentTimerMinutes",
    "grCustomStageMusicCountBySssSlot",
    "grCustomStageMusicIdBySssSlot",
    "grCustomStageMusicWeightBySssSlot",
    "grCustomStageRandomMusicCount",
    "grCustomStageRandomMusicIds",
    "grCustomMusicTrackAvailable",
    "grCustomMusicSelectedStageId",
    "grCustomMusicSelectedMode",
    "grCustomMusicSelectedCount",
    "grCustomMusicPreviewTrackKey",
    "grCustomMusicPreviewMusicId",
    "grCustomMusicPreviewStarts",
    "grCustomMusicPreviewStops",
    "grCustomStageSssMusicState",
    "grCustomStageSssMusicMode",
    "grCustomStageSssMusicCount",
    "grCustomStageSssMusicCursor",
    "grCustomStageSssMusicStageId",
    "grCustomStageSssMusicPreviewKey",
    "grCustomStageSssMusicResult",
    "grCustomStageSssMusicKeys",
    "grCustomStageMusicLastSssSlot",
    "grCustomStageMusicLastId",
    "grCustomStageMusicLastPlaylistIndex",
    "grCustomStageMotionCountBySssSlot",
    "grCustomStageMotionChildBySssSlot",
    "grCustomStageMotionJointBySssSlot",
    "grCustomStageMotionPeriodBySssSlot",
    "grCustomStageMotionPhaseBySssSlot",
    "grCustomStageMotionStartXBySssSlot",
    "grCustomStageMotionStartYBySssSlot",
    "grCustomStageMotionEndXBySssSlot",
    "grCustomStageMotionEndYBySssSlot",
    "grCustomStageMotionPointCountBySssSlot",
    "grCustomStageMotionPointXBySssSlot",
    "grCustomStageMotionPointYBySssSlot",
    "grCustomStageSssIconColorBySlot",
    "grCustomStageSssIconStyleBySlot",
    "grCustomStageSssIconBySlot",
    "grCustomStageSssNameBySlot",
    "grCustomStageSssCursorWorldX",
    "grCustomStageSssCursorWorldY",
    "grCustomStageSssSelectedSlotWorldX",
    "grCustomStageSssSelectedSlotWorldY",
    "grCustomStageSssCursorSnapDeltaX",
    "grCustomStageSssCursorSnapDeltaY",
    "grCustomStageSssCursorSnapApplied",
    "grCustomStageSssThumbnailPresentBySlot",
    "grCustomStageSssThumbnailCmprBySlot",
    "grCustomStageSssVisibleBySlot",
    "grCustomStageSssRouteKindBySlot",
    "grCustomStageMetaStageIndexBySssSlot",
    "grCustomStageLoadIdByPackageEntry",
    "grCustomStageRandomEnabledByPackageEntry",
    "grCustomStageRandomReadyByPackageEntry",
    "grCustomStageSssPageCount",
    "grCustomStageSssCurrentPage",
    "grCustomStageSssLogicalSlotsPerPage",
    "grCustomStageSssGridColumns",
    "grCustomStageSssGridWorldCenterBySlot",
    "grCustomStageSssGrabbedStageId",
    "grCustomStageSssGrabIndex",
    "grCustomStageSssRandomPoolCount",
    "grCustomStageSssCatalogRandomEnabled",
    "grCustomStageSssTemplateByPackageEntry",
    "grCustomStageSssFolderByPackageEntry",
    "grCustomStageSssDuplicateAssetByPackageEntry",
    "grCustomStageSkinParentByPackageEntry",
    "grCustomStageSkinThemeByPackageEntry",
    "grCustomStageSkinRandomKeyByPackageEntry",
    "grCustomStageSssSkinIndexByAsset",
    "grCustomStageSssHelpVisible",
    "grCustomStageSssStageIdByPackageEntry",
    "grCustomStageSssPackageVersionByPackageEntry",
    "grCustomStageSssPackageSha1ByPackageEntry",
    "grCustomStageSelectedLogicalStageId",
    "grCustomFountainReflectionMapId",
    "grCustomFountainReflectionBindCount",
    "grCustomFountainReflectionMatrixUpdates",
    "grCustomStageSssManageState",
    "grCustomStageSssPresentationReady",
    "grCustomStageSssRenameCursor",
    "grCustomStageSssRenameLength",
    "grCustomStageSssRenameDraft",
    "mnStagePreviewRenderCount",
    "mnStagePreviewLastId",
    "grCustomEditUIInitialLoadConcealed",
    "grCustomEditUIInitialLoadCoverFrames",
    "grCustomStageSssManageAction",
    "grCustomStageSssManageController",
    "grCustomStageSssManageSelectionId",
    "grCustomStageSssCatalogCount",
    "grCustomStageSssCatalogStatus",
    "grCustomStageSssCatalogResult",
    "grCustomStageSssCatalogRevision",
    "grCustomStageSssOrderSavePending",
    "grCustomStageSssOrderSaveBusy",
    "grCustomStageSssOrderSaveCount",
    "grCustomStageSssCatalogId",
    "grCustomStageSssCatalogAsset",
    "grCustomStageSssCatalogFolder",
    "grCustomStageSssCatalogPage",
    "grCustomStageSssCatalogSlot",
    "grCustomStageRandomMenuPage",
    "grCustomMetaBundleBuffer",
    "grCustomMetaBundleSize",
    "grCustomMetaSelectedBundleStageIndex",
    "grCustomMetaBundleReady",
    "grCustomMetaRuntimeStageActive",
    "grCustomMetaRuntimeStageIndex",
    "grCustomMetaRuntimeComponentCount",
    "grCustomMetaRuntimeVisualCount",
    "grCustomMetaRuntimeLineCount",
    "grCustomMetaRuntimeMotionCount",
    "grCustomMetaRuntimeSpawnCount",
    "grCustomMetaRuntimeRespawnCount",
    "grCustomMetaRuntimeCollisionInstalled",
    "grCustomMetaRuntimeCollisionVertexCount",
    "grCustomMetaRuntimeCollisionLineCount",
    "grCustomMetaRuntimeCollisionJointCount",
    "grCustomMetaRuntimeMotionFrame",
    "grCustomMetaRuntimeMotionAppliedCount",
    "grCustomMetaRuntimeActorCount",
    "grCustomMetaRuntimeWhispyCount",
    "grCustomMetaRuntimeTornadoCount",
    "grCustomMetaRuntimeWhispyWind",
    "grCustomMetaRuntimeTornadoWindContacts",
    "grCustomMetaRuntimeTornadoHits",
    "grCustomMetaRuntimeVisualMotionValid",
    "grCustomMetaRuntimeVisualMotionJObj",
    "grCustomMetaRuntimeVisualMotionFrame",
    "grCustomMetaRuntimeVisualMotionX",
    "grCustomMetaRuntimeVisualMotionY",
    "grCustomMetaRuntimeEditableCount",
    "grCustomMetaRuntimeRegisteredWrapperCount",
    "grCustomMetaRuntimeCloneCapacity",
    "grCustomMetaRuntimeActiveCloneCount",
    "grCustomMetaRuntimeLastClearReason",
    "grCustomMetaRuntimeLinePackageIndex",
    "grCustomMetaRuntimeLineComponentIndex",
    "grCustomMetaRuntimeLineCloneSlot",
    "grCustomMetaRuntimeLineJointIndex",
    "grCustomMetaRuntimeComponentSurface",
    "grCustomMetaRuntimeComponentSurfaceValid",
    "grCustomMetaRuntimeCloneSurface",
    "grCustomMetaRuntimeCloneSurfaceValid",
    "grCustomMetaRuntimeLineLedgeEndpoints",
    "grCustomEditUIState",
    "grCustomEditUICursorX",
    "grCustomEditUICatalogIndex",
    "grCustomEditUICatalogCount",
    "grCustomEditUICatalogCategory",
    "grCustomEditUICatalogAll",
    "grCustomEditUICatalogVisibleCount",
    "grCustomEditUIFavoriteCount",
    "grCustomEditUIDraftPrototypeHash",
    "grCustomEditUIDraftVisualLive",
    "grCustomMetaRuntimePaletteLoadCount",
    "grCustomMetaRuntimePaletteLoadFailureCount",
    "grCustomMetaRuntimePaletteResidentBytes",
    "grCustomMetaRuntimePalettePeakResidentBytes",
    "grCustomMetaRuntimePaletteLastPrototypeHash",
    "grCustomEditUIHoldKind",
    "grCustomEditUIPinX",
    "grCustomEditUIPinY",
    "grCustomEditUIBlastLeft",
    "grCustomEditUIBlastRight",
    "grCustomEditUIBlastTop",
    "grCustomEditUIBlastBottom",
    "grCustomEditUICursorY",
    "grCustomEditUISelectionCount",
    "grCustomEditUIPrototypeMode",
    "grCustomEditUISpawnKind",
    "grCustomEditUISpawnIndex",
    "grCustomEditUISpawnCount",
    "grCustomEditUISpawnX",
    "grCustomEditUISpawnY",
    "grCustomEditUIHelpOpen",
    "grCustomEditUIHistoryCount",
    "grCustomEditUIHistoryPosition",
    "grCustomEditUIModelRevision",
    "grCustomEditUIShapePointCount",
    "grCustomEditUIShapeTriangleCount",
    "grCustomEditUIShapeSelectedPoint",
    "grCustomEditUIShapeMirrorPoint",
    "grCustomEditUIOutlinePointCount",
    "grCustomEditUISourceLine",
    "grCustomEditUICollisionKind",
    "grCustomEditUICollisionEffectiveKind",
    "grCustomEditUIShapeHash",
    "grCustomEditUISnapEnabled",
    "grCustomEditUISnapFlags",
    "grCustomEditUISnapLabel",
    "grCustomEditUISnapX",
    "grCustomEditUISnapY",
    "grCustomEditUISnapAngle",
    "grCustomShapeRenderFailures",
    "grCustomShapeRenderDraws",
    "grCustomShapeRenderTriangles",
    "grCustomShapeRenderCacheHits",
    "grCustomShapeRenderCacheMisses",
    "grCustomShapeRenderCacheBytes",
    "grCustomShapeRenderCacheFallbacks",
    "grCustomShapeRenderDecodedVertices",
    "grCustomShapeRenderCellTests",
    "grCustomShapeRenderPacketBytes",
    "grCustomShapeRenderPacketHits",
    "grCustomShapeRenderPacketBuilds",
    "grCustomShapeRenderPacketVertices",
    "grCustomShapeRenderPacketPatchedVertices",
    "grCustomShapeRenderPacketFallbacks",
    "shape_cache_frame",
    "grCustomCameraZoom",
    "grCustomCameraPauseActive",
    "grCustomCameraControlsVisible",
    "game_camera",
    "grCustomEditUIModelError",
    "grCustomEditUIActiveBaseId",
    "grCustomEditUIMode",
    "grCustomEditUISurfaceProperty",
    "grCustomEditUIControllerPort",
    "grCustomEditUIRequestedSssSlot",
    "grCustomEditUIRequestedStageIndex",
    "grCustomEditUISelectedItem",
    "grCustomEditUIItemCount",
    "grCustomEditUIActiveStageIdHash",
    "grCustomEditUISelectedComponentIdHash",
    "grCustomEditUILastAction",
    "grCustomEditUILastCardResult",
    "grCustomEditUIEntryFailure",
    "grCustomEditUINormalOverridesApplied",
    "grCustomEditUILoadedRecordCount",
    "grCustomEditUISelectedX",
    "grCustomEditUISelectedY",
    "grCustomEditUISelectedRotation",
    "grCustomEditUISelectedScaleX",
    "grCustomEditUISelectedScaleY",
    "grCustomEditUISelectedMaterial",
    "grCustomEditUISelectedTractionCode",
    "grCustomEditUISelectedDropThrough",
    "grCustomEditUISelectedLeftLedge",
    "grCustomEditUISelectedRightLedge",
    "grCustomEditUISelectedTechable",
    "grCustomEditUISelectedHidden",
    "grCustomEditUISelectedDeleted",
    "grCustomEditUISelectedIsClone",
    "grCustomEditUIWorkspaceActive",
    "grCustomEditUIHudLive",
    "grCustomEditUIOverlayCreateCount",
    "grCustomEditUIEntryDwellTicks",
    "grCustomEditUIEntrySource",
    "grCustomEditUIPauseOwned",
    "grCustomEditUIMusicPauseOwned",
    "grCustomEditUICameraOwned",
    "grCustomEditUICameraControlActive",
    "grCustomEditUICameraPanX",
    "grCustomEditUICameraPanY",
    "grCustomEditUICameraDistance",
    "grCustomEditUICameraResetCount",
    "grCustomEditUISessionRetained",
    "grCustomEditUIBaseCompatibility",
    "grCustomEditUIActivePackageVersion",
    "grCustomEditUIActivePackageSha1",
    "grCustomEditUIFrozenMotionFrame",
    "grCustomEditUIFreezeAcquireCount",
    "grCustomEditUIResumeCount",
    "grCustomEditUIReentryCount",
    "grCustomEditUIRuntimeFingerprint",
    "grCustomEditUIReentryExpectedFingerprint",
    "grCustomEditUIReentryPreserved",
    "grCustomEditUICloneWrapperCreateCount",
    "grCustomEditUICloneWrapperDestroyCount",
    "grCustomEditUICloneSlotReleaseCount",
    "grCustomEditUICloneWrapperLiveCount",
    "grCustomEditUIResetReleasedCloneCount",
    "grCustomEditUICloneTeardownBalanced",
    "grCustomEditUIStartInterceptedThisFrame",
    "grCustomEditUIStartInterceptCount",
    "grCustomEditUIStockStartPassThroughCount",
    "grCustomEditUILastStartTriggerBeforeConsume",
    "grCustomEditUILastStartTriggerAfterConsume",
    "grCustomEditUIBaseReplaceConfirmPending",
    "grCustomEditUIBaseReplacementCount",
    "grCustomEditUIResetConfirmPending",
    "grCustomEditUIStageResetCount",
    "grCustomEditCardTelemetryState",
    "grCustomEditCardTelemetryOperation",
    "grCustomEditCardTelemetryAsyncDone",
    "grCustomEditCardTelemetryMountActive",
    "grCustomEditCardTelemetryShutdownRequested",
    "grCustomEditCardTelemetryAsyncResult",
    "grCustomEditCardTelemetryRawResult",
    "grCustomEditCardTelemetryWatchdogPumpCount",
    "grCustomHostPhysicalStageId",
    "grOp_803E6688",
    "Stage_OldPupupuCustomMotionInit",
    "Stage_OldPupupuCustomMotionProc",
)

HEAP_DIAGNOSTIC_SYMBOLS = (
    "HeapArray",
    "NumHeaps",
    "current_heap",
    "__OSCurrHeap",
    "ArenaStart",
    "ArenaEnd",
    "hsd_heap_next_arena_lo",
    "hsd_heap_next_arena_hi",
    "HSD_MemAlloc",
    "OSAllocFromHeap",
    "__assert",
    "HSD_Debug_804C2608",
)

COLLISION_SYMBOLS = (
    "mpLib_804D64B4",
    "groundCollVtx",
    "groundCollLine",
    "groundCollJoint",
)


def read_c_string(data: bytes, offset: int) -> str:
    end = data.find(b"\0", offset)
    if end < 0:
        end = len(data)
    return data[offset:end].decode("utf-8", errors="replace")


def parse_elf_symbols(elf_data: bytes) -> dict[str, dict[str, int | str]]:
    if len(elf_data) < 0x34 or elf_data[:4] != b"\x7fELF":
        raise ValueError("input is not an ELF file")
    if elf_data[4] != 1:
        raise ValueError("expected a 32-bit ELF")
    if elf_data[5] != 2:
        raise ValueError("expected a big-endian ELF")

    unpack16 = lambda offset: struct.unpack_from(">H", elf_data, offset)[0]
    unpack32 = lambda offset: struct.unpack_from(">I", elf_data, offset)[0]
    section_offset = unpack32(0x20)
    section_entry_size = unpack16(0x2E)
    section_count = unpack16(0x30)
    if section_entry_size < 0x28:
        raise ValueError("ELF section headers are too small")

    sections: list[dict[str, int]] = []
    for index in range(section_count):
        offset = section_offset + index * section_entry_size
        if offset + section_entry_size > len(elf_data):
            raise ValueError("ELF section table extends past EOF")
        sections.append(
            {
                "type": unpack32(offset + 0x04),
                "offset": unpack32(offset + 0x10),
                "size": unpack32(offset + 0x14),
                "link": unpack32(offset + 0x18),
                "entry_size": unpack32(offset + 0x24),
            }
        )

    symbols: dict[str, dict[str, int | str]] = {}
    ambiguous_local_symbols: set[str] = set()
    for section in sections:
        if section["type"] != 2:  # SHT_SYMTAB
            continue
        entry_size = section["entry_size"]
        if entry_size < 0x10:
            raise ValueError("ELF symbol entries are too small")
        string_index = section["link"]
        if string_index >= len(sections):
            raise ValueError("ELF symbol table references a missing string table")
        string_section = sections[string_index]
        string_start = string_section["offset"]
        string_end = string_start + string_section["size"]
        strings = elf_data[string_start:string_end]
        symbol_start = section["offset"]
        symbol_end = symbol_start + section["size"]
        source_file = ""
        for offset in range(symbol_start, symbol_end, entry_size):
            if offset + 0x10 > len(elf_data):
                raise ValueError("ELF symbol table extends past EOF")
            name_offset = unpack32(offset + 0x00)
            value = unpack32(offset + 0x04)
            size = unpack32(offset + 0x08)
            info = elf_data[offset + 0x0C]
            shndx = unpack16(offset + 0x0E)
            if name_offset == 0 or shndx == 0:
                continue
            name = read_c_string(strings, name_offset)
            if not name:
                continue
            if info & 0x0F == 4:  # STT_FILE scopes subsequent local symbols.
                source_file = Path(name).name
                continue
            record = {
                "address": value,
                "address_hex": f"0x{value:08x}",
                "size": size,
                "size_hex": f"0x{size:x}",
                "binding": info >> 4,
                "type": info & 0x0F,
            }
            if record["binding"] == 0 and source_file:
                scoped_name = f"{source_file}::{name}"
                previous_scoped = symbols.get(scoped_name)
                if (previous_scoped is not None and
                        previous_scoped["address"] != value):
                    del symbols[scoped_name]
                    ambiguous_local_symbols.add(scoped_name)
                elif scoped_name not in ambiguous_local_symbols:
                    symbols[scoped_name] = {**record, "source_file": source_file}
            previous = symbols.get(name)
            # Local symbols are only unique within their translation unit.
            # A generic name such as `state` must not resolve to whichever
            # object happens to be visited last by the ELF symbol table.
            if record["binding"] == 0:
                if name in ambiguous_local_symbols:
                    continue
                if previous is not None:
                    if previous["binding"] != 0:
                        continue
                    if previous["address"] != value:
                        del symbols[name]
                        ambiguous_local_symbols.add(name)
                        continue
            else:
                ambiguous_local_symbols.discard(name)
            symbols[name] = record
    return symbols


def parse_vanilla_symbol_records(path: Path) -> dict[str, dict[str, int | str]]:
    # The split map identifies each retail symbol's translation unit. Names of
    # static callbacks repeat across stages, so address translation must match
    # (source file, symbol) against ELF STT_FILE provenance, never last-wins.
    ranges: list[tuple[int, int, str]] = []
    splits = path.with_name("splits.txt")
    if splits.is_file():
        source_file = ""
        for line in splits.read_text().splitlines():
            if line and not line[0].isspace() and line.endswith(":"):
                source_file = Path(line[:-1]).name
            match = re.search(r"start:0x([0-9A-Fa-f]+) end:0x([0-9A-Fa-f]+)", line)
            if match and source_file:
                ranges.append((int(match[1], 16), int(match[2], 16), source_file))

    records: dict[str, dict[str, int | str]] = {}
    ambiguous: set[str] = set()
    pattern = re.compile(
        r"^(?P<name>\S+) = [^:]+:0x(?P<address>[0-9A-Fa-f]+);"
        r"(?P<metadata>.*)$"
    )
    size_pattern = re.compile(r"\bsize:0x(?P<size>[0-9A-Fa-f]+)\b")
    for line in path.read_text().splitlines():
        match = pattern.match(line)
        if match is None:
            continue
        name = match.group("name")
        if name.startswith("..."):
            continue
        address = int(match.group("address"), 16)
        owners = {owner for start, end, owner in ranges if start <= address < end}
        source_file = next(iter(owners)) if len(owners) == 1 else ""
        size_match = size_pattern.search(match.group("metadata"))
        record = {
            "address": address,
            "size": int(size_match.group("size"), 16) if size_match else 0,
        }
        if "scope:local" in match.group("metadata") and source_file:
            scoped_name = f"{source_file}::{name}"
            previous_scoped = records.get(scoped_name)
            if (previous_scoped is not None and
                    previous_scoped["address"] != address):
                del records[scoped_name]
                ambiguous.add(scoped_name)
            elif scoped_name not in ambiguous:
                records[scoped_name] = {**record, "source_file": source_file}
        # Retain unqualified names only when the retail map is unambiguous.
        previous = records.get(name)
        if previous is not None and previous["address"] != address:
            del records[name]
            ambiguous.add(name)
        elif name not in ambiguous:
            records[name] = record
    return records


def parse_vanilla_symbol_addresses(path: Path) -> dict[str, int]:
    return {
        name: int(record["address"])
        for name, record in parse_vanilla_symbol_records(path).items()
    }


def build_vanilla_address_map(
    symbols: dict[str, dict[str, int | str]], vanilla_symbols_path: Path
) -> dict[str, dict[str, int | str]]:
    candidates: dict[int, list[tuple[str, int, int]]] = {}
    vanilla_records = parse_vanilla_symbol_records(vanilla_symbols_path)
    for name, record in vanilla_records.items():
        vanilla_address = int(record["address"])
        symbol = symbols.get(name)
        if symbol is None:
            continue
        candidates.setdefault(vanilla_address, []).append(
            (name, int(symbol["address"]), int(symbol["binding"]))
        )

    address_map: dict[str, dict[str, int | str]] = {}
    for vanilla_address, entries in sorted(candidates.items()):
        global_entries = [entry for entry in entries if entry[2] != 0]
        preferred = global_entries or entries
        runtime_addresses = {entry[1] for entry in preferred}
        if len(runtime_addresses) != 1:
            continue
        canonical = sorted(preferred, key=lambda entry: (entry[0].startswith("@"), entry[0]))[0]
        runtime_address = canonical[1]
        address_map[f"0x{vanilla_address:08x}"] = {
            "vanilla_address": vanilla_address,
            "vanilla_size": int(vanilla_records[canonical[0]]["size"]),
            "runtime_address": runtime_address,
            "runtime_address_hex": f"0x{runtime_address:08x}",
            "runtime_size": int(symbols[canonical[0]]["size"]),
            "symbol": canonical[0],
        }
    return address_map


def build_offsets_payload(
    *,
    elf_path: Path,
    version: str,
    require_custom_stage_mod: bool,
) -> dict[str, Any]:
    elf_data = elf_path.read_bytes()
    symbols = parse_elf_symbols(elf_data)
    vanilla_symbols_path = (
        Path(__file__).resolve().parents[1] / "config" / version / "symbols.txt"
    )
    if not vanilla_symbols_path.is_file():
        raise ValueError(f"missing vanilla symbol map: {vanilla_symbols_path}")
    wanted = (
        set(BASE_SYMBOLS) | set(CUSTOM_STAGE_SYMBOLS) | set(COLLISION_SYMBOLS)
        | set(HEAP_DIAGNOSTIC_SYMBOLS)
    )
    exported = export_telemetry_symbols(symbols, wanted)
    missing_base = sorted(name for name in BASE_SYMBOLS if name not in exported)
    missing_custom = sorted(name for name in CUSTOM_STAGE_SYMBOLS if name not in exported)
    if missing_base:
        raise ValueError("missing required base symbol(s): " + ", ".join(missing_base))
    if require_custom_stage_mod and missing_custom:
        raise ValueError("missing required custom-stage-mod symbol(s): " + ", ".join(missing_custom))

    return {
        "schema": SCHEMA,
        "version": version,
        "runtime_layout": "source-linked",
        "source_elf": str(elf_path),
        "elf_sha1": hashlib.sha1(elf_data).hexdigest(),
        "custom_stage_mod": not missing_custom,
        "symbols": exported,
        "vanilla_address_map": build_vanilla_address_map(
            symbols, vanilla_symbols_path
        ),
        "missing_optional_symbols": missing_custom,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--elf", type=Path, required=True, help="Built main.elf to inspect.")
    parser.add_argument("--out", type=Path, required=True, help="Output JSON path.")
    parser.add_argument("--version", default="GALE01", help="Melee build version label.")
    parser.add_argument(
        "--require-custom-stage-mod",
        action="store_true",
        help="Fail if custom-stage-mod symbols are missing.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    elf_path = args.elf.resolve()
    if not elf_path.is_file():
        raise SystemExit(f"ELF does not exist: {elf_path}")
    payload = build_offsets_payload(
        elf_path=elf_path,
        version=args.version,
        require_custom_stage_mod=args.require_custom_stage_mod,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
