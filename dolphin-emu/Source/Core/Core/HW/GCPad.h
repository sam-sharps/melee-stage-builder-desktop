// Copyright 2008 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <vector>

#include "Common/CommonTypes.h"
#include "InputCommon/ControllerInterface/CoreDevice.h"

class InputConfig;
enum class PadGroup;
struct GCPadStatus;

namespace ControllerEmu
{
class ControlGroup;
}

namespace Pad
{
void Shutdown();
void Initialize();
void LoadConfig();
void GenerateDynamicInputTextures();
bool IsInitialized();

InputConfig* GetConfig();

GCPadStatus GetStatus(int pad_num);
ControllerEmu::ControlGroup* GetGroup(int pad_num, PadGroup group);
void Rumble(int pad_num, ControlState strength);
void ResetRumble(int pad_num);

bool GetMicButton(int pad_num);

// Frame-exact input override (Retro Melee)
// Queue entry: one keyframe of controller state at a specific game frame.
struct FrameInputEntry {
  u32 frame;
  u8 pad;
  u8 stickX, stickY, substickX, substickY;
  u16 buttons;
  u8 triggerL, triggerR;
  u64 sequence = 0;
};
// Called from Callback_NewField (GPU thread) — appends entries keyed to absolute frames.
void LoadFrameInputQueue(std::vector<FrameInputEntry> queue);
// Called from Callback_NewField (GPU thread) — advances the absolute emulation frame by 1.
void FrameTick();
// Returns true if queue is loaded and not yet complete.
bool IsFrameInputActive();
// Called from GetPadStatus (CPU/SI thread) — applies override to pad_status.
// All queue processing and held-state management happens on the CPU thread.
bool ApplyFrameInput(int pad_num, GCPadStatus& status);
u32 GetCurrentFrame();
}  // namespace Pad
