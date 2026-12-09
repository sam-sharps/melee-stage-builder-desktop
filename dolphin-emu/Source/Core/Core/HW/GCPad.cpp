// Copyright 2010 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "Core/HW/GCPad.h"

#include <array>
#include <algorithm>
#include <atomic>
#include <mutex>

#include "Common/Common.h"
#include "Common/Logging/Log.h"
#include "Core/HW/GCPadEmu.h"
#include "InputCommon/ControllerEmu/ControlGroup/ControlGroup.h"
#include "InputCommon/GCPadStatus.h"
#include "InputCommon/InputConfig.h"

namespace Pad
{
static InputConfig s_config("GCPadNew", _trans("Pad"), "GCPad", "Pad");
InputConfig* GetConfig()
{
  return &s_config;
}

void Shutdown()
{
  s_config.UnregisterHotplugCallback();

  s_config.ClearControllers();
}

void Initialize()
{
  if (s_config.ControllersNeedToBeCreated())
  {
    for (unsigned int i = 0; i < 4; ++i)
      s_config.CreateController<GCPad>(i);
  }

  s_config.RegisterHotplugCallback();

  // Load the saved controller config
  s_config.LoadConfig();
}

void LoadConfig()
{
  s_config.LoadConfig();
}

void GenerateDynamicInputTextures()
{
  s_config.GenerateControllerTextures();
}

bool IsInitialized()
{
  return !s_config.ControllersNeedToBeCreated();
}

// Frame-exact input override (Retro Melee)
// Architecture: GPU thread loads queue + ticks frame counter.
// CPU/SI thread does ALL queue processing and held-state management locally.
// Only cross-thread data: atomic frame counter + queue (immutable after load).

// Queue storage — written by the GPU thread, consumed by the SI thread.
static std::array<std::vector<FrameInputEntry>, 4> s_fi_queues;
static std::array<u32, 4> s_fi_max_frame{};
static std::atomic<bool> s_fi_loaded{false};
static std::atomic<u32> s_fi_frame{0};
static std::mutex s_fi_mutex;

// CPU-thread-local state — only touched by ApplyFrameInput on the SI/CPU thread.
static GCPadStatus s_fi_held[4];
static u32 s_fi_cpu_last_frame[4] = {};
static bool s_fi_cpu_init[4] = {};
static size_t s_fi_next_index[4] = {};

void LoadFrameInputQueue(std::vector<FrameInputEntry> queue)
{
  if (queue.empty())
    return;

  const u32 current_frame = s_fi_frame.load(std::memory_order_acquire);
  std::array<size_t, 4> appended_counts{};

  {
    std::lock_guard lock(s_fi_mutex);

    for (auto& entry : queue)
    {
      if (entry.pad >= 4)
        continue;

      s_fi_queues[entry.pad].push_back(entry);
      appended_counts[entry.pad]++;
    }

    for (int pad = 0; pad < 4; ++pad)
    {
      auto& entries = s_fi_queues[pad];
      if (entries.empty())
      {
        s_fi_max_frame[pad] = 0;
        s_fi_next_index[pad] = 0;
        s_fi_cpu_init[pad] = false;
        continue;
      }

      std::sort(entries.begin(), entries.end(),
                [](const FrameInputEntry& lhs, const FrameInputEntry& rhs) {
                  if (lhs.frame != rhs.frame)
                    return lhs.frame < rhs.frame;
                  return lhs.sequence < rhs.sequence;
                });
      s_fi_max_frame[pad] = entries.back().frame;
      s_fi_next_index[pad] = static_cast<size_t>(
          std::lower_bound(entries.begin(), entries.end(), current_frame,
                           [](const FrameInputEntry& entry, u32 frame) {
                             return entry.frame < frame;
                           }) -
          entries.begin());
    }
  }

  s_fi_loaded.store(true, std::memory_order_release);

  WARN_LOG_FMT(BOOT,
               "FrameInput: appended p1={} p2={} p3={} p4={} entries at current_frame={}",
               appended_counts[0], appended_counts[1], appended_counts[2], appended_counts[3],
               current_frame);
}

void FrameTick()
{
  s_fi_frame.fetch_add(1, std::memory_order_release);
}

bool IsFrameInputActive()
{
  return s_fi_loaded.load(std::memory_order_relaxed);
}

bool ApplyFrameInput(int pad_num, GCPadStatus& status)
{
  if (pad_num < 0 || pad_num >= 4)
    return false;
  if (!s_fi_loaded.load(std::memory_order_acquire))
    return false;

  const u32 frame = s_fi_frame.load(std::memory_order_acquire);

  // Initialize held state on first call
  if (!s_fi_cpu_init[pad_num])
  {
    s_fi_held[pad_num] = {};
    s_fi_held[pad_num].isConnected = true;
    s_fi_held[pad_num].stickX = GCPadStatus::MAIN_STICK_CENTER_X;
    s_fi_held[pad_num].stickY = GCPadStatus::MAIN_STICK_CENTER_Y;
    s_fi_held[pad_num].substickX = GCPadStatus::C_STICK_CENTER_X;
    s_fi_held[pad_num].substickY = GCPadStatus::C_STICK_CENTER_Y;
    s_fi_cpu_last_frame[pad_num] = UINT32_MAX;
    s_fi_cpu_init[pad_num] = true;
  }

  // Process queue entries when we advance to a new frame
  if (frame != s_fi_cpu_last_frame[pad_num])
  {
    s_fi_cpu_last_frame[pad_num] = frame;

    std::lock_guard lock(s_fi_mutex);
    auto& queue = s_fi_queues[pad_num];
    auto& next_index = s_fi_next_index[pad_num];

    while (next_index < queue.size())
    {
      const auto& fi = queue[next_index];
      if (fi.frame > frame)
        break;

      s_fi_held[pad_num].stickX = fi.stickX;
      s_fi_held[pad_num].stickY = fi.stickY;
      s_fi_held[pad_num].substickX = fi.substickX;
      s_fi_held[pad_num].substickY = fi.substickY;
      s_fi_held[pad_num].button = fi.buttons;
      s_fi_held[pad_num].triggerLeft = fi.triggerL;
      s_fi_held[pad_num].triggerRight = fi.triggerR;
      ++next_index;
    }
  }

  {
    std::lock_guard lock(s_fi_mutex);
    auto& queue = s_fi_queues[pad_num];
    const auto max_frame = s_fi_max_frame[pad_num];
    const auto next_index = s_fi_next_index[pad_num];

    if (!queue.empty() && next_index >= queue.size() && frame > max_frame + 15)
    {
      queue.clear();
      s_fi_max_frame[pad_num] = 0;
      s_fi_next_index[pad_num] = 0;
      s_fi_cpu_init[pad_num] = false;

      const bool any_pending = std::ranges::any_of(s_fi_queues, [](const auto& entries) {
        return !entries.empty();
      });
      s_fi_loaded.store(any_pending, std::memory_order_release);

      WARN_LOG_FMT(BOOT, "FrameInput: sequence complete for pad {} at frame {}", pad_num + 1,
                   frame);
      return false;
    }

    if (queue.empty())
    {
      const bool any_pending = std::ranges::any_of(s_fi_queues, [](const auto& entries) {
        return !entries.empty();
      });
      s_fi_loaded.store(any_pending, std::memory_order_release);
      return false;
    }
  }

  // Apply override — this runs on every SI poll, just like the hardcoded test
  status.stickX = s_fi_held[pad_num].stickX;
  status.stickY = s_fi_held[pad_num].stickY;
  status.substickX = s_fi_held[pad_num].substickX;
  status.substickY = s_fi_held[pad_num].substickY;
  status.button = s_fi_held[pad_num].button;
  status.triggerLeft = s_fi_held[pad_num].triggerLeft;
  status.triggerRight = s_fi_held[pad_num].triggerRight;

  return true;
}

u32 GetCurrentFrame()
{
  return s_fi_frame.load(std::memory_order_acquire);
}

GCPadStatus GetStatus(int pad_num)
{
  return static_cast<GCPad*>(s_config.GetController(pad_num))->GetInput();
}

ControllerEmu::ControlGroup* GetGroup(int pad_num, PadGroup group)
{
  return static_cast<GCPad*>(s_config.GetController(pad_num))->GetGroup(group);
}

void Rumble(const int pad_num, const ControlState strength)
{
  static_cast<GCPad*>(s_config.GetController(pad_num))->SetOutput(strength);
}

void ResetRumble(const int pad_num)
{
  static_cast<GCPad*>(s_config.GetController(pad_num))->SetOutput(0.0);
}

bool GetMicButton(const int pad_num)
{
  return static_cast<GCPad*>(s_config.GetController(pad_num))->GetMicButton();
}
}  // namespace Pad
