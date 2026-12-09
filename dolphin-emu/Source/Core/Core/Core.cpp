// Copyright 2008 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "Core/Core.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <functional>
#include <future>
#include <limits>
#include <mutex>
#include <optional>
#include <queue>
#include <sstream>
#include <string>
#include <tuple>
#include <utility>
#include <variant>
#include <vector>

#include <fmt/chrono.h>
#include <fmt/format.h>
#include <picojson.h>

#ifdef _WIN32
#include <windows.h>
#endif

#include "AudioCommon/AudioCommon.h"

#include "Common/Assert.h"
#include "Common/CPUDetect.h"
#include "Common/CommonPaths.h"
#include "Common/CommonTypes.h"
#include "Common/Crypto/SHA1.h"
#include "Common/FatFsUtil.h"
#include "Common/FileUtil.h"
#include "Common/IOFile.h"
#include "Common/Logging/Log.h"
#include "Common/MsgHandler.h"
#include "Common/OneShotEvent.h"
#include "Common/ScopeGuard.h"
#include "Common/StringUtil.h"
#include "Common/Thread.h"
#include "Common/TimeUtil.h"
#include "Common/Version.h"

#include "Core/AchievementManager.h"
#include "Core/HW/Memmap.h"
#include "Core/Boot/Boot.h"
#include "Core/BootManager.h"
#include "Core/CPUThreadConfigCallback.h"
#include "Core/Config/MainSettings.h"
#include "Core/Config/GraphicsSettings.h"
#include "Core/ConfigManager.h"
#include "Core/CoreTiming.h"
#include "Core/DSPEmulator.h"
#include "Core/DolphinAnalytics.h"
#include "Core/FifoPlayer/FifoPlayer.h"
#include "Core/FreeLookManager.h"
#include "Core/HLE/HLE.h"
#include "Core/HW/CPU.h"
#include "Core/HW/DSP.h"
#include "Core/HW/EXI/EXI.h"
#include "Core/HW/GBAPad.h"
#include "Core/HW/GCKeyboard.h"
#include "Core/HW/GCPad.h"
#include "Core/HW/HW.h"
#include "Core/HW/SystemTimers.h"
#include "Core/HW/VideoInterface.h"
#include "Core/HW/Wiimote.h"
#include "Core/Host.h"
#include "Core/IOS/IOS.h"
#include "Core/MemTools.h"
#include "Core/Movie.h"
#include "Core/NetPlayClient.h"
#include "Core/NetPlayProto.h"
#include "Core/PatchEngine.h"
#include "Core/PowerPC/GDBStub.h"
#include "Core/PowerPC/JitInterface.h"
#include "Core/PowerPC/PowerPC.h"
#include "Core/State.h"
#include "Core/System.h"
#include "Core/WiiRoot.h"

#ifdef USE_MEMORYWATCHER
#include "Core/MemoryWatcher.h"
#endif

#include "DiscIO/RiivolutionPatcher.h"

#include "InputCommon/ControlReference/ControlReference.h"
#include "InputCommon/ControllerInterface/ControllerInterface.h"
#include "InputCommon/GCAdapter.h"

#include "VideoCommon/AsyncRequests.h"
#include "VideoCommon/Fifo.h"
#include "VideoCommon/FrameDumper.h"
#include "VideoCommon/OnScreenDisplay.h"
#include "VideoCommon/PerformanceMetrics.h"
#include "VideoCommon/VideoBackendBase.h"
#include "VideoCommon/VideoEvents.h"

namespace Core
{
static bool s_wants_determinism;

// Declarations and definitions
static std::thread s_emu_thread;
static Common::HookableEvent<Core::State> s_state_changed_event;

static bool s_is_throttler_temp_disabled = false;
static bool s_frame_step = false;
static std::atomic<bool> s_stop_frame_step;

// Threads other than the CPU thread must hold this when taking on the role of the CPU thread.
// The CPU thread is not required to hold this when doing normal work, but must hold it if writing
// to s_state.
static std::recursive_mutex s_core_mutex;

// The value Paused is never stored in this variable. The core is considered to be in
// the Paused state if this variable is Running and the CPU reports that it's stepping.
static std::atomic<State> s_state = State::Uninitialized;

#ifdef USE_MEMORYWATCHER
static std::unique_ptr<MemoryWatcher> s_memory_watcher;
#endif

static void Callback_FramePresented(const PresentInfo& present_info);

struct HostJob
{
  std::function<void(Core::System&)> job;
  bool run_after_stop;
};
static std::mutex s_host_jobs_lock;
static std::queue<HostJob> s_host_jobs_queue;
void QueueHostJob(std::function<void(Core::System&)> job, bool run_during_stop);

static thread_local bool tls_is_cpu_thread = false;
static thread_local bool tls_is_gpu_thread = false;

struct DeferredFrameTrigger
{
  u32 target_frame = 0;
  std::string payload;
  std::string action_id;
  u64 sequence = 0;
};

struct DeferredSceneTrigger
{
  u8 major = 0;
  u8 minor = 0;
  bool any_major = false;
  bool any_minor = false;
  std::string payload;
};

struct DeferredVideoStartTrigger
{
  u32 target_frame = 0;
  std::string dump_path;
  std::string dump_format = "avi";
  bool dump_as_images = false;
  std::string action_id;
  u64 sequence = 0;
};

enum class DeferredReadyTriggerKind
{
  VsCSS,
  VsSSS,
  TrainingCSS,
  TrainingSSS,
  TournamentSSS,
};

struct DeferredReadyTrigger
{
  DeferredReadyTriggerKind kind;
  std::string payload;
};

struct AgentGuestWriteOperation
{
  u32 address = 0;
  u32 size = 4;
  u64 value = 0;
};

struct AgentFighterTeleportOperation
{
  u32 port = 1;
  float x = 0.0f;
  float y = 0.0f;
  float z = 0.0f;
  bool clear_velocity = true;
  bool set_air = true;
  std::optional<int> platform_motion_index;
  std::optional<int> platform_line_id;
  float platform_x_offset = 0.0f;
  float platform_y_offset = 0.0f;
};

struct AgentStagePlatformSnapshot
{
  bool valid = false;
  u32 frame = 0;
  u8 custom_stage_sss_slot = 0;
  u8 motion_index = 0;
  float center_x = 0.0f;
  float center_y = 0.0f;
};

static constexpr size_t kAgentMaxStagePlatformSnapshots = 4;
static std::array<AgentStagePlatformSnapshot, kAgentMaxStagePlatformSnapshots>
    s_agent_stage_platform_snapshots = {};

struct AgentCollisionLineSnapshot
{
  bool valid = false;
  u8 custom_stage_sss_slot = 0;
  u16 line_id = 0;
  u32 frame = 0;
  float center_x = 0.0f;
  float center_y = 0.0f;
};

// Physical collision storage includes a private subdivision arena per shaped piece.
// Package/prototype budgets remain 4096 vertices and 3072 lines.
static constexpr u32 kAgentMetaStageMaxCollisionVertices = 4096 + 33 * 512;
static constexpr u32 kAgentMetaStageMaxCollisionLines = 3072 + 33 * 256;

// A package line can be reordered or replaced by several shaped runtime lines.
// Resolve ownership first; disabled originals and clone copies are not contact evidence.
struct AgentMetaPlatformLine
{
  u32 id = 0;
  u16 package_line = 0xFFFF;
  u16 component = 0xFFFF;
  u16 clone = 0xFFFF;
  u16 joint = 0xFFFF;
  u16 v0 = 0;
  u16 v1 = 0;
  u32 flags = 0;
  bool in_joint = false;
};

struct AgentMetaPlatformSelection
{
  std::vector<AgentMetaPlatformLine> lines;
  u16 v0 = 0;
  u16 v1 = 0;
  bool shaped = false;
};

template <typename ReadLine>
static std::optional<AgentMetaPlatformSelection> SelectAgentMetaPlatformLines(
    u32 count, u16 component, u16 package_line, ReadLine read)
{
  if (count == 0 || count > kAgentMetaStageMaxCollisionLines)
    return std::nullopt;
  AgentMetaPlatformSelection result;
  u32 first_original = count;
  for (u32 id = 0; id < count; ++id)
  {
    const auto line = read(id);
    if (!line)
      return std::nullopt;
    if (line->component != component || line->package_line != package_line ||
        line->clone != 0xFFFF)
      continue;
    first_original = std::min(first_original, id);
    if (!(line->flags & (1u << 16)) || (line->flags & ((1u << 7) | (1u << 18))) ||
        !line->in_joint)
      continue;
    if (line->v0 == line->v1 || result.lines.size() >= 256 ||
        (!result.lines.empty() && result.lines.front().joint != line->joint))
      return std::nullopt;
    result.lines.push_back(*line);
  }
  if (result.lines.empty())
    return std::nullopt;
  result.shaped = result.lines.front().id != first_original;
  // Follow the whole source-line chain, including mirrored orientation. This
  // retains its endpoint midpoint instead of sampling only one split segment.
  const auto degree = [&](u16 vertex) {
    unsigned value = 0;
    for (const auto& line : result.lines)
      value += (line.v0 == vertex) + (line.v1 == vertex);
    return value;
  };
  std::vector<u16> ends;
  for (const auto& line : result.lines)
  {
    for (u16 vertex : {line.v0, line.v1})
    {
      const unsigned n = degree(vertex);
      if (n == 1)
        ends.push_back(vertex);
      else if (n != 2)
        return std::nullopt;
    }
  }
  if (ends.size() != 2)
    return std::nullopt;
  result.v0 = ends[0];
  result.v1 = ends[1];
  std::vector<bool> visited(result.lines.size(), false);
  u16 vertex = result.v0;
  for (size_t step = 0; step < result.lines.size(); ++step)
  {
    bool found = false;
    for (size_t i = 0; i < result.lines.size(); ++i)
    {
      const auto& line = result.lines[i];
      if (!visited[i] && (line.v0 == vertex || line.v1 == vertex))
      {
        visited[i] = true;
        vertex = line.v0 == vertex ? line.v1 : line.v0;
        found = true;
        break;
      }
    }
    if (!found)
      return std::nullopt;
  }
  return vertex == result.v1 ? std::optional{result} : std::nullopt;
}

static constexpr size_t kAgentMaxTrackedCollisionLines = 32;
static std::array<AgentCollisionLineSnapshot, kAgentMaxTrackedCollisionLines>
    s_agent_collision_line_snapshots = {};

struct AgentExternalVisualSnapshot
{
  bool valid = false;
  u8 custom_stage_sss_slot = 0;
  u16 line_id = 0;
  u32 map_id = 0;
  u32 node_index = 0;
  u32 frame = 0;
  float x = 0.0f;
  float y = 0.0f;
};

static std::array<AgentExternalVisualSnapshot, kAgentMaxTrackedCollisionLines>
    s_agent_external_visual_snapshots = {};

static constexpr std::string_view kAgentCollisionSignatureSchema =
    "melee.collision_signature/v1";
static constexpr std::string_view kAgentCollisionSignatureAlgorithm =
    "fnv1a64-mapcoll-v1-f32be";
static constexpr u64 kAgentFNV1a64Offset = 0xCBF29CE484222325ULL;
static constexpr u64 kAgentFNV1a64Prime = 0x100000001B3ULL;

static void AgentFNV1a64UpdateBytes(u64* value, const u8* data, size_t size)
{
  for (size_t index = 0; index < size; ++index)
  {
    *value ^= data[index];
    *value *= kAgentFNV1a64Prime;
  }
}

static void AgentFNV1a64UpdateString(u64* value, std::string_view text)
{
  AgentFNV1a64UpdateBytes(value, reinterpret_cast<const u8*>(text.data()), text.size());
  const u8 zero = 0;
  AgentFNV1a64UpdateBytes(value, &zero, 1);
}

static void AgentFNV1a64UpdateU8(u64* value, u8 number)
{
  AgentFNV1a64UpdateBytes(value, &number, 1);
}

static void AgentFNV1a64UpdateU16(u64* value, u16 number)
{
  const std::array<u8, 2> data{static_cast<u8>((number >> 8) & 0xFF),
                              static_cast<u8>(number & 0xFF)};
  AgentFNV1a64UpdateBytes(value, data.data(), data.size());
}

static void AgentFNV1a64UpdateS16(u64* value, s16 number)
{
  AgentFNV1a64UpdateU16(value, static_cast<u16>(number));
}

static void AgentFNV1a64UpdateU32(u64* value, u32 number)
{
  const std::array<u8, 4> data{static_cast<u8>((number >> 24) & 0xFF),
                              static_cast<u8>((number >> 16) & 0xFF),
                              static_cast<u8>((number >> 8) & 0xFF),
                              static_cast<u8>(number & 0xFF)};
  AgentFNV1a64UpdateBytes(value, data.data(), data.size());
}

enum class AgentQueuedActionKind
{
  FighterTeleport,
  GuestWrite,
  Screenshot,
  Savestate,
  LoadState,
  Stop,
  VideoStart,
  VideoStop,
};

enum class AgentQueuedTriggerKind
{
  Immediate,
  Frame,
  Scene,
  Ready,
  Event,
};

struct AgentQueuedSceneMatch
{
  u8 major = 0;
  u8 minor = 0;
  bool any_major = false;
  bool any_minor = false;
};

struct AgentQueuedTrigger
{
  AgentQueuedTriggerKind kind = AgentQueuedTriggerKind::Immediate;
  u32 target_frame = 0;
  std::optional<AgentQueuedSceneMatch> scene;
  std::optional<DeferredReadyTriggerKind> ready_kind;
  std::optional<std::string> event_kind;
  std::optional<std::string> scene_key;
  std::optional<std::string> menu_key;
  std::optional<u32> major;
  std::optional<u32> minor;
  std::optional<std::string> custom_stage_dat_path;
  std::optional<bool> stage_identity_latched;
  std::optional<u32> stage_select_load_id;
  std::optional<u32> internal_stage_id;
  std::optional<std::string> stage_key;
  std::optional<int> slot_index;
  std::optional<int> custom_stage_sss_slot;
  std::optional<int> motion_index;
  std::optional<int> line_id;
  std::optional<bool> ready;
  std::optional<int> confirm;
  std::optional<int> force;
  std::optional<int> start;
  std::optional<int> lockout;
  u32 after_frames = 0;
  u32 occurrence = 1;
  u32 match_count = 0;
  std::optional<u32> resolved_frame;
};

struct AgentQueuedAction
{
  AgentQueuedActionKind kind = AgentQueuedActionKind::GuestWrite;
  std::string action_id;
  std::string source_path;
  u64 sequence = 0;
  AgentQueuedTrigger trigger;
  std::vector<AgentGuestWriteOperation> guest_writes;
  std::string path;
  std::string format = "avi";
  bool dump_as_images = false;
  AgentFighterTeleportOperation fighter_teleport;
};

struct AgentActionQueues
{
  std::vector<AgentQueuedAction> fighter_teleports;
  std::vector<AgentQueuedAction> guest_writes;
  std::vector<AgentQueuedAction> screenshots;
  std::vector<AgentQueuedAction> savestates;
  std::vector<AgentQueuedAction> load_states;
  std::vector<AgentQueuedAction> stops;
  std::vector<AgentQueuedAction> video_starts;
  std::vector<AgentQueuedAction> video_stops;
};

struct AgentRuntimeEvent
{
  std::string_view kind;
  std::optional<std::string_view> scene_key;
  std::optional<std::string_view> menu_key;
  std::optional<u32> major;
  std::optional<u32> minor;
  std::optional<std::string_view> custom_stage_dat_path;
  std::optional<bool> stage_identity_latched;
  std::optional<u32> stage_select_load_id;
  std::optional<u32> internal_stage_id;
  std::optional<std::string_view> stage_key;
  std::optional<int> slot_index;
  std::optional<int> custom_stage_sss_slot;
  std::optional<int> motion_index;
  std::optional<int> line_id;
  std::optional<bool> ready;
  std::optional<int> confirm;
  std::optional<int> force;
  std::optional<int> start;
  std::optional<int> lockout;
};

struct ScriptedInputTrigger
{
  enum class Type
  {
    Frame,
    Event,
  };

  Type type = Type::Frame;
  u32 frame = 0;
  std::string kind;
  std::optional<std::string> scene_key;
  std::optional<std::string> menu_key;
  std::optional<u32> major;
  std::optional<u32> minor;
  std::optional<std::string> custom_stage_dat_path;
  std::optional<bool> stage_identity_latched;
  std::optional<u32> stage_select_load_id;
  std::optional<u32> internal_stage_id;
  std::optional<std::string> stage_key;
  std::optional<int> slot_index;
  std::optional<int> custom_stage_sss_slot;
  std::optional<int> motion_index;
  std::optional<int> line_id;
  std::optional<bool> ready;
  std::optional<int> confirm;
  std::optional<int> force;
  std::optional<int> start;
  std::optional<int> lockout;
  u32 after_frames = 0;
  u32 occurrence = 1;
  u32 match_count = 0;
};

struct ScriptedInputBatch
{
  std::string batch_id;
  std::string action_id;
  std::string source_path;
  ScriptedInputTrigger trigger;
  std::vector<Pad::FrameInputEntry> entries;
};

static constexpr std::string_view AGENT_CONTROL_DIR_ENV = "MELEE_DOLPHIN_CONTROL_DIR";
static constexpr std::string_view AGENT_OFFSETS_ENV = "MELEE_DOLPHIN_OFFSETS";

static const std::string& GetAgentControlDir()
{
  static const std::string path = [] {
    const char* env = std::getenv(AGENT_CONTROL_DIR_ENV.data());
    std::string dir = env && *env ? env : "/tmp/melee-dolphin";
    if (!dir.empty() && dir.back() != DIR_SEP[0])
      dir += DIR_SEP;
    File::CreateDirs(dir);
    return dir;
  }();
  return path;
}

static std::string GetAgentControlPath(std::string_view leaf)
{
  return GetAgentControlDir() + std::string(leaf);
}

static std::optional<std::string> FindAgentControlFile(const std::string& legacy_path,
                                                       std::string_view control_leaf)
{
  const std::string control_path = GetAgentControlPath(control_leaf);
  if (File::Exists(control_path))
    return control_path;
  if (File::Exists(legacy_path))
    return legacy_path;
  return std::nullopt;
}

static std::string EscapeJSONString(std::string_view value)
{
  std::string escaped;
  escaped.reserve(value.size() + 8);
  for (const char ch : value)
  {
    switch (ch)
    {
    case '\\':
      escaped += "\\\\";
      break;
    case '"':
      escaped += "\\\"";
      break;
    case '\n':
      escaped += "\\n";
      break;
    case '\r':
      escaped += "\\r";
      break;
    case '\t':
      escaped += "\\t";
      break;
    default:
      escaped += ch;
      break;
    }
  }
  return escaped;
}

static std::string AgentHex64(u64 value)
{
  return fmt::format("{:016x}", value);
}

static std::mutex s_agent_telemetry_mutex;
static std::atomic<u64> s_agent_telemetry_seq{0};
static std::atomic<u64> s_agent_input_sequence{0};
static std::atomic<u64> s_agent_action_sequence{0};
static std::atomic<u64> s_agent_runtime_reset_generation{0};
static std::atomic<u32> s_agent_last_observed_frame{0};
static std::atomic<bool> s_agent_cpu_exception_emitted{false};
static std::atomic<bool> s_agent_cpu_state_corruption_emitted{false};
static std::atomic<bool> s_agent_invalid_memory_access_emitted{false};

static void EmitAgentTelemetry(std::string_view kind, u32 frame, std::string payload_json)
{
  const std::string path = GetAgentControlPath("events.jsonl");
  File::CreateFullPath(path);

  const u64 seq = s_agent_telemetry_seq.fetch_add(1, std::memory_order_relaxed) + 1;
  const auto host_time_ns =
      std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()
                                                               .time_since_epoch())
          .count();
  const std::string line = fmt::format(
      "{{\"schema\":\"melee.dolphin.telemetry/v1\",\"seq\":{},\"source\":\"dolphin.core\","
      "\"kind\":\"{}\",\"frame\":{},\"host_time_ns\":{},\"payload\":{}}}\n",
      seq, kind, frame, host_time_ns, payload_json);

  std::lock_guard lock(s_agent_telemetry_mutex);
  File::IOFile file(path, "a");
  if (!file)
    return;
  file.WriteBytes(line.data(), line.size());
}

void EmitAgentCPUExceptionTelemetry(std::string_view exception, u32 pc, u32 npc, u32 sp, u32 lr,
                                    u32 dar, u32 dsisr, u32 srr0, u32 srr1)
{
  if (s_agent_cpu_exception_emitted.exchange(true, std::memory_order_relaxed))
    return;

  EmitAgentTelemetry(
      "cpu.exception", s_agent_last_observed_frame.load(std::memory_order_relaxed),
      fmt::format(
          "{{\"exception\":\"{}\",\"pc\":\"0x{:08x}\",\"npc\":\"0x{:08x}\","
          "\"sp\":\"0x{:08x}\",\"lr\":\"0x{:08x}\",\"dar\":\"0x{:08x}\","
          "\"dsisr\":\"0x{:08x}\",\"srr0\":\"0x{:08x}\",\"srr1\":\"0x{:08x}\"}}",
          exception, pc, npc, sp, lr, dar, dsisr, srr0, srr1));
}

void EmitAgentInvalidMemoryAccessTelemetry(std::string_view access, u32 address, u32 pc, u32 sp,
                                           u32 lr, u32 parent_sp, u32 parent_lr, u32 caller_sp,
                                           u32 caller_lr, u32 caller2_sp, u32 caller2_lr, u32 gpr3,
                                           u32 gpr4, u32 gpr5, u32 gpr6, u32 gpr12, u32 gpr27,
                                           u32 gpr30)
{
  if (s_agent_invalid_memory_access_emitted.exchange(true, std::memory_order_relaxed))
    return;

  EmitAgentTelemetry(
      "memory.invalid_access", s_agent_last_observed_frame.load(std::memory_order_relaxed),
      fmt::format(
          "{{\"access\":\"{}\",\"address\":\"0x{:08x}\",\"pc\":\"0x{:08x}\","
          "\"sp\":\"0x{:08x}\",\"lr\":\"0x{:08x}\","
          "\"parent_sp\":\"0x{:08x}\",\"parent_lr\":\"0x{:08x}\","
          "\"caller_sp\":\"0x{:08x}\",\"caller_lr\":\"0x{:08x}\","
          "\"caller2_sp\":\"0x{:08x}\",\"caller2_lr\":\"0x{:08x}\","
          "\"gpr3\":\"0x{:08x}\",\"gpr4\":\"0x{:08x}\","
          "\"gpr5\":\"0x{:08x}\",\"gpr6\":\"0x{:08x}\",\"gpr12\":\"0x{:08x}\","
          "\"gpr27\":\"0x{:08x}\",\"gpr30\":\"0x{:08x}\"}}",
          access, address, pc, sp, lr, parent_sp, parent_lr, caller_sp, caller_lr, caller2_sp,
          caller2_lr, gpr3, gpr4, gpr5, gpr6, gpr12, gpr27, gpr30));
}

void EmitAgentCPUInterruptTelemetry(std::string_view interrupt, u32 pc, u32 npc, u32 sp, u32 lr,
                                    u32 srr0, u32 srr1)
{
  const u32 frame = s_agent_last_observed_frame.load(std::memory_order_relaxed);
  if (frame < 390 || frame > 460)
    return;

  EmitAgentTelemetry(
      "cpu.interrupt", frame,
      fmt::format(
          "{{\"interrupt\":\"{}\",\"pc\":\"0x{:08x}\",\"npc\":\"0x{:08x}\","
          "\"sp\":\"0x{:08x}\",\"lr\":\"0x{:08x}\",\"srr0\":\"0x{:08x}\","
          "\"srr1\":\"0x{:08x}\"}}",
          interrupt, pc, npc, sp, lr, srr0, srr1));
}

void EmitAgentCPUStateCorruptionTelemetry(u32 instruction_pc, u32 instruction, u32 pre_sp,
                                          u32 post_sp, u32 pre_lr, u32 post_lr, u32 post_npc)
{
  const u32 frame = s_agent_last_observed_frame.load(std::memory_order_relaxed);
  if (frame < 390 || frame > 460)
    return;
  if (s_agent_cpu_state_corruption_emitted.exchange(true, std::memory_order_relaxed))
    return;

  EmitAgentTelemetry(
      "cpu.state_corruption", frame,
      fmt::format(
          "{{\"instruction_pc\":\"0x{:08x}\",\"instruction\":\"0x{:08x}\","
          "\"pre_sp\":\"0x{:08x}\",\"post_sp\":\"0x{:08x}\","
          "\"pre_lr\":\"0x{:08x}\",\"post_lr\":\"0x{:08x}\","
          "\"post_npc\":\"0x{:08x}\"}}",
          instruction_pc, instruction, pre_sp, post_sp, pre_lr, post_lr, post_npc));
}

void EmitAgentGuestMemoryWriteTelemetry(std::string_view label, u32 address, u32 size, u64 value)
{
  EmitAgentTelemetry(
      "guest_memory.write", s_agent_last_observed_frame.load(std::memory_order_relaxed),
      fmt::format(
          "{{\"label\":\"{}\",\"address\":\"0x{:08x}\",\"size\":{},"
          "\"value_u64\":{},\"value_hex\":\"0x{:x}\"}}",
          EscapeJSONString(label), address, size, value, value));
}

static void EmitSavestatePostLoadTelemetry(Core::System& system, std::string_view kind, u32 frame,
                                           const std::string& state_path,
                                           std::string_view action_id = {})
{
  const auto core_state = static_cast<int>(GetState(system));
  const auto cpu_state = static_cast<int>(system.GetCPU().GetState());
  const bool cpu_stepping = system.GetCPU().IsStepping();
  const u64 ticks = system.GetCoreTiming().GetTicks();
  const std::string scheduled_events = system.GetCoreTiming().GetScheduledEventsSummary();
  const bool has_vi_callback = scheduled_events.find("VICallback") != std::string::npos;
  const std::string action_id_json =
      action_id.empty() ? std::string{} :
                          fmt::format("\"action_id\":\"{}\",", EscapeJSONString(action_id));
  EmitAgentTelemetry(
      kind, frame,
      fmt::format(
          "{{{}\"path\":\"{}\",\"core_state\":{},\"cpu_state\":{},\"cpu_stepping\":{},"
          "\"ticks\":{},\"has_vi_callback\":{},\"scheduled_events\":\"{}\"}}",
          action_id_json, EscapeJSONString(state_path), core_state, cpu_state,
          cpu_stepping ? "true" : "false",
          ticks, has_vi_callback ? "true" : "false", EscapeJSONString(scheduled_events)));
}

static void RequestAgentRuntimeObserverReset()
{
  s_agent_runtime_reset_generation.fetch_add(1, std::memory_order_relaxed);
}

static std::string TrimASCIIWhitespace(std::string value)
{
  value.erase(std::find_if(value.rbegin(), value.rend(),
                           [](unsigned char ch) { return !std::isspace(ch); })
                  .base(),
              value.end());
  value.erase(value.begin(),
              std::find_if(value.begin(), value.end(),
                           [](unsigned char ch) { return !std::isspace(ch); }));
  return value;
}

static bool HasSuffix(std::string_view value, std::string_view suffix)
{
  return value.size() >= suffix.size() &&
         value.substr(value.size() - suffix.size(), suffix.size()) == suffix;
}

static std::vector<std::string> ListAgentControlJSONFiles(std::string_view leaf_directory)
{
  const std::string directory = GetAgentControlPath(leaf_directory);
  if (!File::IsDirectory(directory))
    return {};

  std::vector<std::string> files;
  std::error_code error;
  for (auto it = std::filesystem::directory_iterator(StringToPath(directory), error);
       !error && it != std::filesystem::directory_iterator(); it.increment(error))
  {
    const bool is_directory = it->is_directory(error);
    if (error)
      break;
    const std::string filename = PathToString(it->path().filename());
    if (!is_directory && HasSuffix(filename, ".json"))
      files.push_back(PathToString(it->path()));
  }
  if (error)
    WARN_LOG_FMT(CORE, "Agent control directory changed while scanning {}: {}", directory,
                 error.message());
  std::sort(files.begin(), files.end());
  return files;
}

static const picojson::value* FindJSONField(const picojson::object& object, std::string_view key)
{
  const auto it = object.find(std::string(key));
  return it == object.end() ? nullptr : &it->second;
}

static bool AgentU8FieldIsInRange(const std::optional<u32>& value)
{
  return !value || *value <= 0xFF;
}

static std::optional<std::string> JSONStringField(const picojson::object& object,
                                                  std::string_view key)
{
  const picojson::value* value = FindJSONField(object, key);
  if (!value || !value->is<std::string>())
    return std::nullopt;
  return value->get<std::string>();
}

static std::optional<u32> JSONU32Field(const picojson::object& object, std::string_view key)
{
  const picojson::value* value = FindJSONField(object, key);
  if (!value || !value->is<double>())
    return std::nullopt;
  const double number = value->get<double>();
  if (number < 0)
    return std::nullopt;
  return static_cast<u32>(number);
}

static std::optional<u64> JSONU64Field(const picojson::object& object, std::string_view key)
{
  const picojson::value* value = FindJSONField(object, key);
  if (!value || !value->is<double>())
    return std::nullopt;
  const double number = value->get<double>();
  if (number < 0)
    return std::nullopt;
  return static_cast<u64>(number);
}

static std::optional<int> JSONIntField(const picojson::object& object, std::string_view key)
{
  const picojson::value* value = FindJSONField(object, key);
  if (!value || !value->is<double>())
    return std::nullopt;
  return static_cast<int>(value->get<double>());
}

static std::optional<float> JSONFloatField(const picojson::object& object, std::string_view key)
{
  const picojson::value* value = FindJSONField(object, key);
  if (!value || !value->is<double>())
    return std::nullopt;
  const double number = value->get<double>();
  if (!std::isfinite(number))
    return std::nullopt;
  return static_cast<float>(number);
}

static std::string JSONFiniteFloat(float number, int precision)
{
  if (!std::isfinite(number))
    return "null";
  return fmt::format("{:.{}f}", number, precision);
}

static std::optional<bool> JSONBoolField(const picojson::object& object, std::string_view key)
{
  const picojson::value* value = FindJSONField(object, key);
  if (!value || !value->is<bool>())
    return std::nullopt;
  return value->get<bool>();
}

struct AgentSymbolRange
{
  u32 address = 0;
  u32 size = 0;
};

struct AgentMeleeOffsets
{
  bool loaded_from_file = false;
  bool source_linked = false;
  bool valid_for_guest_reads = true;
  std::string source_path;
  u32 player_slots = 0x80453080;
  u32 match_state = 0x8046B6A0;
  u32 game_state = 0x80479D30;
  u32 scene_leave_state = 0x80479D58;
  u32 gm_main_lib_state = 0;
  u32 hsd_heap_array = 0;
  u32 hsd_num_heaps = 0;
  u32 hsd_current_heap = 0;
  u32 os_current_heap = 0;
  u32 os_heap_arena_start = 0;
  u32 os_heap_arena_end = 0;
  u32 hsd_heap_next_arena_lo = 0;
  u32 hsd_heap_next_arena_hi = 0;
  u32 hsd_mem_alloc = 0;
  u32 os_alloc_from_heap = 0;
  u32 hsd_assert = 0;
  u32 hsd_debug_context = 0;
  u32 gobj_gx_link_low = 0x804D7820;
  u32 gobj_gx_link_high = 0x804D7824;
  u32 gobj_p_link_low = 0x804D7828;
  u32 gobj_entities = 0x804D782C;
  u32 stage_select_table = 0x803F06D0;
  u32 character_select_tag_table = 0x803F0DFC;
  u32 character_select_cursor_table = 0x804A0BC0;
  u32 character_select_door_state_table = 0x804A0BD0;
  u32 main_menu_flow = 0x804A04F0;
  u32 minor_scene_info_ptr = 0x804D6720;
  u32 lbcardgame_poll_scene = 0x8001CE78;
  u32 lbcardgame_state = 0x80433318;
  u32 stage_select_state_ptr = 0x804D6C90;
  u32 stage_select_trigger_word = 0x804D6CA0;
  u32 stage_select_lockout = 0x804D6CA4;
  u32 stage_select_cursor_x = 0x804D6CAC;
  u32 stage_select_cursor_y = 0x804D6CAD;
  u32 stage_select_slot = 0x804D6CAE;
  u32 stage_select_confirm = 0x804D6CAF;
  u32 character_select_state_ptr = 0x804D6CB0;
  u32 character_select_active_port_1 = 0x804D6CF0;
  u32 character_select_active_port_2 = 0x804D6CF1;
  u32 character_select_door_count = 0x804D6CF5;
  u32 character_select_transition_request = 0x804D6CF6;
  u32 character_select_start_enabled = 0x804D6CF7;
  u32 custom_trophy_unlock_enabled = 0;
  u32 custom_trophy_owned_count = 0;
  u32 custom_trophy_pending_notice_count = 0;
  u32 custom_stage_preview_flags = 0x804D5CEC;
  u32 custom_stage_auto_start_single_slot = 0x804D63AC;
  u32 custom_stage_disable_items = 0;
  u32 custom_stage_disable_rumble = 0;
  u32 custom_stage_boot_to_vs_css = 0;
  u32 custom_stage_title_on_frame_count = 0;
  u32 custom_stage_title_on_enter_count = 0;
  u32 custom_stage_title_redirect_count = 0;
  u32 custom_stage_title_last_redirect_target = 0;
  u32 custom_stage_title_last_boot_flag = 0;
  u32 custom_stage_startup_decide_count = 0;
  u32 custom_stage_startup_dispatch_count = 0;
  u32 custom_stage_startup_last_boot_flag = 0;
  u32 custom_stage_startup_scene_before = 0;
  u32 custom_stage_startup_scene_selected = 0;
  u32 custom_settings_retro_melee_enabled = 0;
  u32 custom_settings_randomized_stage_music_enabled = 0;
  u32 custom_settings_menu_open = 0;
  u32 external_stage_runtime_kind = 0;
  u32 external_stage_runtime_load_status = 0;
  u32 external_stage_runtime_failure_reason = 0;
  u32 external_stage_runtime_archive = 0;
  u32 external_stage_runtime_host_data = 0;
  u32 external_stage_runtime_host_stage_id = 0;
  u32 external_stage_runtime_configured_map_count = 0;
  u32 external_stage_runtime_ground_map_count = 0;
  u32 external_stage_runtime_ground_create_count = 0;
  u32 external_stage_runtime_last_map_id = 0;
  u32 external_stage_runtime_map_head = 0;
  u32 external_stage_runtime_last_ground_gobj = 0;
  u32 external_stage_address_remap_count = 0;
  u32 external_stage_runtime_factory_remap_count = 0;
  u32 external_stage_runtime_factory_address = 0;
  u32 external_stage_runtime_factory_patch_address = 0;
  u32 external_stage_runtime_factory_instruction = 0;
  u32 external_stage_runtime_object_attach_count = 0;
  u32 external_stage_runtime_object_existing_kind = 0;
  u32 external_stage_runtime_object_requested_kind = 0;
  u32 external_stage_runtime_object_gobj = 0;
  u32 external_stage_runtime_object_address = 0;
  u32 external_stage_runtime_lifecycle_status = 0;
  u32 external_stage_runtime_lifecycle_callback = 0;
  u32 external_stage_runtime_damage_hazard_register_count = 0;
  u32 external_stage_runtime_damage_hazard_ground = 0;
  u32 external_stage_runtime_damage_hazard_callback = 0;
  u32 external_stage_runtime_damage_hazard_call_count = 0;
  u32 external_stage_runtime_damage_hazard_active_count = 0;
  u32 external_stage_runtime_stage_sfx_call_count = 0;
  u32 external_stage_runtime_last_stage_sfx_id = 0;
  u32 external_stage_runtime_bridged_stage_sfx_count = 0;
  u32 external_stage_runtime_actor_proc_call_count = 0;
  u32 external_stage_runtime_actor_sanitize_count = 0;
  u32 external_stage_runtime_actor_quarantine_count = 0;
  u32 external_stage_runtime_actor_binding_count = 0;
  u32 external_stage_runtime_actor_binding_miss_count = 0;
  u32 external_stage_runtime_actor_binding_release_count = 0;
  u32 external_stage_runtime_last_sanitized_map_id = 0;
  u32 external_stage_runtime_last_quarantined_map_id = 0;
  u32 external_stage_runtime_quarantined_map_mask = 0;
  u32 external_stage_runtime_quarantined_map_mask_high = 0;
  u32 external_stage_runtime_mex_source_kind = 0;
  u32 external_stage_runtime_mex_internal_id = 0;
  u32 external_stage_runtime_mex_callback_family = 0;
  u32 external_stage_runtime_mex_companion_path = 0;
  u32 external_stage_runtime_mex_source_stage_filename = 0;
  u32 external_stage_runtime_mex_companion_archive = 0;
  u32 external_stage_runtime_mex_data = 0;
  u32 external_stage_runtime_mex_descriptor = 0;
  u32 external_stage_runtime_mex_map_callback_mode = 0;
  u32 external_stage_runtime_mex_map_callbacks = 0;
  u32 external_stage_runtime_mex_resolved_map_callbacks = 0;
  u32 external_stage_runtime_mex_map_callback_count = 0;
  u32 external_stage_runtime_mex_moving_collision = 0;
  u32 external_stage_runtime_mex_moving_collision_count = 0;
  u32 external_stage_runtime_mex_direct_callback_count = 0;
  u32 external_stage_runtime_mex_remapped_callback_count = 0;
  u32 external_stage_runtime_mex_unmapped_callback = 0;
  u32 fighter_damage_hazard_slot = 0;
  u32 fighter_damage_hazard_count = 0;
  u32 custom_stage_base_override_by_load_id = 0;
  u32 custom_stage_physical_override_by_load_id = 0;
  u32 custom_stage_base_override_by_sss_slot = 0;
  u32 custom_stage_physical_override_by_sss_slot = 0;
  u32 custom_stage_dat_path_by_sss_slot = 0;
  u32 custom_stage_load_id_by_package_entry = 0;
  u32 custom_stage_selected_sss_slot = 0;
  u32 custom_stage_harness_force_sss_slot = 0;
  u32 custom_stage_random_selection_count = 0;
  u32 custom_stage_random_last_selected_slot = 0;
  u32 custom_stage_random_last_had_enabled_slot = 0;
  u32 custom_stage_random_last_mask = 0;
  u32 custom_stage_sss_visible_by_slot = 0x803F1CF8;
  u32 custom_stage_sss_name_by_slot = 0;
  u32 custom_stage_sss_icon_by_slot = 0;
  u32 custom_stage_sss_icon_color_by_slot = 0;
  u32 custom_stage_sss_icon_style_by_slot = 0;
  u32 custom_stage_sss_thumbnail_present_by_slot = 0;
  u32 custom_stage_sss_thumbnail_cmpr_by_slot = 0;
  u32 custom_stage_sss_page_count = 0;
  u32 custom_stage_sss_current_page = 0;
  u32 custom_stage_sss_logical_slots_per_page = 0;
  u32 custom_stage_sss_grid_columns = 0;
  u32 custom_stage_sss_grid_world_center = 0;
  u32 custom_stage_sss_grabbed_stage_id = 0;
  u32 custom_stage_sss_grab_index = 0;
  u32 custom_stage_sss_random_pool_count = 0;
  u32 custom_stage_sss_catalog_random_enabled = 0;
  u32 custom_stage_sss_catalog_count = 0;
  u32 custom_stage_sss_catalog_status = 0;
  u32 custom_stage_sss_catalog_result = 0;
  u32 custom_stage_sss_catalog_revision = 0;
  u32 custom_stage_sss_catalog_id = 0;
  u32 custom_stage_sss_asset_stage_id = 0;
  u32 custom_stage_sss_catalog_asset = 0;
  u32 custom_stage_sss_catalog_folder = 0;
  u32 custom_stage_sss_catalog_page = 0;
  u32 custom_stage_sss_catalog_slot = 0;
  u32 custom_stage_sss_manage_state = 0;
  u32 custom_stage_sss_manage_action = 0;
  u32 custom_stage_sss_manage_controller = 0;
  u32 custom_stage_sss_manage_selection_id = 0;
  u32 custom_stage_sss_selected_logical_id = 0;
  u32 stage_music_ui_state = 0;
  u32 stage_music_ui_mode = 0;
  u32 stage_music_ui_count = 0;
  u32 stage_music_ui_cursor = 0;
  u32 stage_music_ui_stage_id = 0;
  u32 stage_music_ui_result = 0;
  u32 stage_music_ui_keys = 0;
  u32 stage_music_selected_stage_id = 0;
  u32 stage_music_selected_mode = 0;
  u32 stage_music_selected_count = 0;
  u32 stage_music_preview_key = 0;
  u32 stage_music_preview_id = 0;
  u32 stage_music_preview_starts = 0;
  u32 stage_music_preview_stops = 0;
  u32 custom_stage_random_menu_page = 0;
  u32 custom_stage_meta_stage_index_by_sss_slot = 0;
  u32 custom_stage_sss_cursor_world_x = 0;
  u32 custom_stage_sss_cursor_world_y = 0;
  u32 custom_stage_sss_selected_slot_world_x = 0;
  u32 custom_stage_sss_selected_slot_world_y = 0;
  u32 custom_stage_sss_cursor_snap_delta_x = 0;
  u32 custom_stage_sss_cursor_snap_delta_y = 0;
  u32 custom_stage_sss_cursor_snap_applied = 0;
  u32 custom_stage_sss_editor_entry_check_count = 0;
  u32 custom_stage_sss_editor_entry_y_seen_count = 0;
  u32 custom_stage_sss_editor_entry_last_y_trigger_word = 0;
  u32 custom_stage_sss_editor_entry_last_y_slot = 0;
  u32 custom_stage_sss_editor_entry_last_y_state = 0;
  u32 custom_stage_sss_editor_entry_last_y_editable = 0;
  u32 custom_stage_sss_editor_entry_last_y_active_controller = 0;
  u32 custom_stage_sss_editor_entry_attempt_count = 0;
  u32 custom_stage_sss_editor_entry_last_controller = 0;
  u32 custom_stage_sss_editor_entry_last_start_succeeded = 0;
  u32 custom_stage_sss_editor_entry_request_count = 0;
  u32 stage_select_active_controller = 0;
  u32 custom_stage_motion_count_by_sss_slot = 0;
  u32 custom_stage_motion_joint_by_sss_slot = 0;
  u32 custom_stage_motion_period_by_sss_slot = 0;
  u32 custom_stage_motion_phase_by_sss_slot = 0;
  u32 custom_stage_motion_start_x_by_sss_slot = 0;
  u32 custom_stage_motion_start_y_by_sss_slot = 0;
  u32 custom_stage_motion_end_x_by_sss_slot = 0;
  u32 custom_stage_motion_end_y_by_sss_slot = 0;
  u32 custom_stage_motion_point_count_by_sss_slot = 0;
  u32 custom_stage_motion_point_x_by_sss_slot = 0;
  u32 custom_stage_motion_point_y_by_sss_slot = 0;
  u32 custom_stage_music_last_sss_slot = 0;
  u32 custom_stage_music_last_id = 0;
  u32 custom_stage_music_last_playlist_index = 0;
  u32 custom_meta_bundle_buffer = 0;
  u32 custom_meta_bundle_size = 0;
  u32 custom_meta_selected_bundle_stage_index = 0;
  u32 custom_meta_bundle_ready = 0;
  u32 custom_meta_runtime_stage_active = 0;
  u32 custom_meta_runtime_stage_index = 0;
  u32 custom_meta_runtime_component_count = 0;
  u32 custom_meta_runtime_visual_count = 0;
  u32 custom_meta_runtime_line_count = 0;
  u32 custom_meta_runtime_motion_count = 0;
  u32 custom_meta_runtime_spawn_count = 0;
  u32 custom_meta_runtime_respawn_count = 0;
  u32 custom_meta_runtime_collision_installed = 0;
  u32 custom_meta_runtime_collision_vertex_count = 0;
  u32 custom_meta_runtime_collision_line_count = 0;
  u32 custom_meta_runtime_collision_joint_count = 0;
  u32 custom_meta_runtime_motion_frame = 0;
  u32 custom_meta_runtime_motion_applied_count = 0;
  u32 custom_meta_runtime_editable_count = 0;
  u32 custom_meta_runtime_registered_wrapper_count = 0;
  u32 custom_meta_runtime_clone_capacity = 0;
  u32 custom_meta_runtime_active_clone_count = 0;
  u32 custom_meta_runtime_visual_motion_valid = 0;
  u32 custom_meta_runtime_visual_motion_jobj = 0;
  u32 custom_meta_runtime_visual_motion_frame = 0;
  u32 custom_meta_runtime_visual_motion_x = 0;
  u32 custom_meta_runtime_visual_motion_y = 0;
  u32 custom_meta_runtime_last_clear_reason = 0;
  u32 custom_meta_runtime_line_package_index = 0;
  u32 custom_meta_runtime_line_package_index_size = 0;
  u32 custom_meta_runtime_line_component_index = 0;
  u32 custom_meta_runtime_line_component_index_size = 0;
  u32 custom_meta_runtime_line_clone_slot = 0;
  u32 custom_meta_runtime_line_clone_slot_size = 0;
  u32 custom_meta_runtime_line_joint_index = 0;
  u32 custom_meta_runtime_line_joint_index_size = 0;
  u32 custom_meta_runtime_component_surface = 0;
  u32 custom_meta_runtime_component_surface_size = 0;
  u32 custom_meta_runtime_component_surface_valid = 0;
  u32 custom_meta_runtime_component_surface_valid_size = 0;
  u32 custom_meta_runtime_clone_surface = 0;
  u32 custom_meta_runtime_clone_surface_size = 0;
  u32 custom_meta_runtime_clone_surface_valid = 0;
  u32 custom_meta_runtime_clone_surface_valid_size = 0;
  u32 custom_meta_runtime_line_ledge_endpoints = 0;
  u32 custom_meta_runtime_line_ledge_endpoints_size = 0;
  u32 custom_meta_host_physical_stage_id = 0;
  u32 custom_meta_palette_load_count = 0;
  u32 custom_meta_palette_load_failure_count = 0;
  u32 custom_meta_palette_resident_bytes = 0;
  u32 custom_meta_palette_peak_resident_bytes = 0;
  u32 custom_meta_palette_last_prototype_hash = 0;
  u32 custom_edit_ui_state = 0;
  u32 custom_edit_ui_catalog_index = 0;
  u32 custom_edit_ui_catalog_count = 0;
  u32 custom_edit_ui_catalog_category = 0;
  u32 custom_edit_ui_catalog_all = 0;
  u32 custom_edit_ui_catalog_visible_count = 0;
  u32 custom_edit_ui_favorite_count = 0;
  u32 custom_edit_ui_draft_prototype_hash = 0;
  u32 custom_edit_ui_draft_visual_live = 0;
  u32 custom_edit_ui_cursor_x = 0;
  u32 custom_edit_ui_hold_kind = 0;
  u32 custom_edit_ui_pin_x = 0;
  u32 custom_edit_ui_pin_y = 0;
  u32 custom_edit_ui_blast_left = 0;
  u32 custom_edit_ui_blast_right = 0;
  u32 custom_edit_ui_blast_top = 0;
  u32 custom_edit_ui_blast_bottom = 0;
  u32 custom_edit_ui_cursor_y = 0;
  u32 custom_edit_ui_selection_count = 0;
  u32 custom_edit_ui_prototype_mode = 0;
  u32 custom_edit_ui_spawn_kind = 0;
  u32 custom_edit_ui_spawn_index = 0;
  u32 custom_edit_ui_spawn_count = 0;
  u32 custom_edit_ui_spawn_x = 0;
  u32 custom_edit_ui_spawn_y = 0;
  u32 custom_edit_ui_help_open = 0;
  u32 custom_edit_ui_history_count = 0;
  u32 custom_edit_ui_history_position = 0;
  u32 custom_edit_ui_model_revision = 0;
  u32 custom_edit_ui_shape_point_count = 0;
  u32 custom_edit_ui_shape_triangle_count = 0;
  u32 custom_edit_ui_shape_selected_point = 0;
  u32 custom_edit_ui_shape_hash = 0;
  u32 custom_shape_render_failures = 0;
  u32 custom_shape_render_draws = 0;
  u32 custom_shape_render_triangles = 0;
  u32 custom_edit_ui_model_error = 0;
  u32 custom_edit_ui_active_base_id = 0;
  u32 custom_edit_ui_mode = 0;
  u32 custom_edit_ui_surface_property = 0;
  u32 custom_edit_ui_controller_port = 0;
  u32 custom_edit_ui_requested_sss_slot = 0;
  u32 custom_edit_ui_requested_stage_index = 0;
  u32 custom_edit_ui_selected_item = 0;
  u32 custom_edit_ui_item_count = 0;
  u32 custom_edit_ui_active_stage_id_hash = 0;
  u32 custom_edit_ui_selected_component_id_hash = 0;
  u32 custom_edit_ui_last_action = 0;
  u32 custom_edit_ui_last_card_result = 0;
  u32 custom_edit_ui_entry_failure = 0;
  u32 custom_edit_ui_normal_overrides_applied = 0;
  u32 custom_edit_ui_loaded_record_count = 0;
  u32 custom_edit_ui_selected_x = 0;
  u32 custom_edit_ui_selected_y = 0;
  u32 custom_edit_ui_selected_rotation = 0;
  u32 custom_edit_ui_selected_scale_x = 0;
  u32 custom_edit_ui_selected_scale_y = 0;
  u32 custom_edit_ui_selected_material = 0;
  u32 custom_edit_ui_selected_traction_code = 0;
  u32 custom_edit_ui_selected_drop_through = 0;
  u32 custom_edit_ui_selected_left_ledge = 0;
  u32 custom_edit_ui_selected_right_ledge = 0;
  u32 custom_edit_ui_selected_techable = 0;
  u32 custom_edit_ui_selected_hidden = 0;
  u32 custom_edit_ui_selected_deleted = 0;
  u32 custom_edit_ui_selected_is_clone = 0;
  u32 custom_edit_ui_workspace_active = 0;
  u32 custom_edit_ui_hud_live = 0;
  u32 custom_edit_ui_overlay_create_count = 0;
  u32 custom_edit_ui_entry_dwell_ticks = 0;
  u32 custom_edit_ui_entry_source = 0;
  u32 custom_edit_ui_pause_owned = 0;
  u32 custom_edit_ui_music_pause_owned = 0;
  u32 custom_edit_ui_camera_owned = 0;
  u32 custom_edit_ui_camera_control_active = 0;
  u32 custom_edit_ui_camera_pan_x = 0;
  u32 custom_edit_ui_camera_pan_y = 0;
  u32 custom_edit_ui_camera_distance = 0;
  u32 custom_edit_ui_camera_reset_count = 0;
  u32 custom_edit_ui_session_retained = 0;
  u32 custom_edit_ui_base_compatibility = 0;
  u32 custom_edit_ui_active_package_version = 0;
  u32 custom_edit_ui_active_package_sha1 = 0;
  u32 custom_edit_ui_frozen_motion_frame = 0;
  u32 custom_edit_ui_freeze_acquire_count = 0;
  u32 custom_edit_ui_resume_count = 0;
  u32 custom_edit_ui_reentry_count = 0;
  u32 custom_edit_ui_runtime_fingerprint = 0;
  u32 custom_edit_ui_reentry_expected_fingerprint = 0;
  u32 custom_edit_ui_reentry_preserved = 0;
  u32 custom_edit_ui_clone_wrapper_create_count = 0;
  u32 custom_edit_ui_clone_wrapper_destroy_count = 0;
  u32 custom_edit_ui_clone_slot_release_count = 0;
  u32 custom_edit_ui_clone_wrapper_live_count = 0;
  u32 custom_edit_ui_reset_released_clone_count = 0;
  u32 custom_edit_ui_clone_teardown_balanced = 0;
  u32 custom_edit_ui_start_intercepted_this_frame = 0;
  u32 custom_edit_ui_start_intercept_count = 0;
  u32 custom_edit_ui_stock_start_pass_through_count = 0;
  u32 custom_edit_ui_last_start_trigger_before_consume = 0;
  u32 custom_edit_ui_last_start_trigger_after_consume = 0;
  u32 custom_edit_ui_base_replace_confirm_pending = 0;
  u32 custom_edit_ui_base_replacement_count = 0;
  u32 custom_edit_ui_reset_confirm_pending = 0;
  u32 custom_edit_ui_stage_reset_count = 0;
  u32 custom_edit_card_state = 0;
  u32 custom_edit_card_operation = 0;
  u32 custom_edit_card_async_done = 0;
  u32 custom_edit_card_mount_active = 0;
  u32 custom_edit_card_shutdown_requested = 0;
  u32 custom_edit_card_async_result = 0;
  u32 custom_edit_card_raw_result = 0;
  u32 custom_edit_card_watchdog_pump_count = 0;
  u32 mp_lib_coll_data = 0;
  u32 ground_coll_vtx = 0;
  u32 ground_coll_line = 0;
  u32 ground_coll_joint = 0;
  u32 stage_info = 0;
  AgentSymbolRange training_minor_scenes{0x803DDB80, 0x60};
  AgentSymbolRange boot_minor_scenes{0x803DFDD8, 0x30};
  AgentSymbolRange memcard_minor_scenes{0x803DFE18, 0x30};
};

static std::optional<u32> JSONU32OrHexStringField(const picojson::object& object,
                                                  std::string_view key)
{
  const picojson::value* value = FindJSONField(object, key);
  if (!value)
    return std::nullopt;
  if (value->is<double>())
  {
    const double number = value->get<double>();
    if (number < 0 || number > static_cast<double>(std::numeric_limits<u32>::max()))
      return std::nullopt;
    return static_cast<u32>(number);
  }
  if (!value->is<std::string>())
    return std::nullopt;
  const std::string& text = value->get<std::string>();
  u32 parsed = 0;
  if (TryParse(text, &parsed))
    return parsed;
  if (text.size() > 2 && text[0] == '0' && (text[1] == 'x' || text[1] == 'X'))
  {
    char* end = nullptr;
    const unsigned long number = std::strtoul(text.c_str(), &end, 16);
    if (end == text.c_str() + text.size() && number <= std::numeric_limits<u32>::max())
      return static_cast<u32>(number);
  }
  return std::nullopt;
}

static bool ApplyAgentSymbolOffset(const picojson::object& symbols, std::string_view name,
                                   u32* address, u32* size = nullptr)
{
  const picojson::value* symbol_value = FindJSONField(symbols, name);
  if (!symbol_value || !symbol_value->is<picojson::object>())
    return false;
  const picojson::object& symbol = symbol_value->get<picojson::object>();
  const std::optional<u32> parsed_address = JSONU32OrHexStringField(symbol, "address");
  if (!parsed_address)
    return false;
  *address = *parsed_address;
  if (size)
    *size = JSONU32OrHexStringField(symbol, "size").value_or(*size);
  return true;
}

template <typename ReadU32, typename ValidRange>
static u32 ResolveAgentMetaArray(u32 symbol, u32 symbol_size, u32 size,
                                u32 alignment, ReadU32 read_u32, ValidRange valid_range)
{
  // The ELF size distinguishes a pointer global from the legacy inline array.
  // Never infer storage from guest contents or fall back when a pool is absent.
  if (symbol_size == sizeof(u32))
  {
    if ((symbol & 3) != 0 || !valid_range(symbol, sizeof(u32)))
      return 0;
    symbol = read_u32(symbol);
  }
  else if (symbol_size < size || !valid_range(symbol, symbol_size))
  {
    return 0;
  }
  return symbol != 0 && symbol % alignment == 0 && valid_range(symbol, size) ? symbol : 0;
}

static const AgentMeleeOffsets& GetAgentMeleeOffsets()
{
  static const AgentMeleeOffsets offsets = [] {
    AgentMeleeOffsets result;
    const char* env = std::getenv(AGENT_OFFSETS_ENV.data());
    if (!env || !*env)
      return result;

    std::string contents;
    if (!File::ReadFileToString(env, contents))
    {
      WARN_LOG_FMT(BOOT, "Could not read Melee agent offsets file '{}'", env);
      return result;
    }

    picojson::value root;
    const std::string error = picojson::parse(root, contents);
    if (!error.empty() || !root.is<picojson::object>())
    {
      WARN_LOG_FMT(BOOT, "Could not parse Melee agent offsets file '{}': {}", env, error);
      return result;
    }

    const picojson::object& object = root.get<picojson::object>();
    if (JSONStringField(object, "schema").value_or("") != "melee.agent.offsets/v1")
    {
      WARN_LOG_FMT(BOOT, "Ignoring Melee agent offsets file '{}' with unsupported schema", env);
      return result;
    }

    const picojson::value* symbols_value = FindJSONField(object, "symbols");
    if (!symbols_value || !symbols_value->is<picojson::object>())
    {
      WARN_LOG_FMT(BOOT, "Ignoring Melee agent offsets file '{}' without a symbols object", env);
      return result;
    }
    const picojson::object& symbols = symbols_value->get<picojson::object>();

    result.source_linked = JSONStringField(object, "runtime_layout").value_or("") ==
                           "source-linked";
    if (result.source_linked)
    {
      // Source-linked builds must never silently inherit retail global addresses.
      // These stable names are aliases of symbols in the exact linked ELF.
      static constexpr std::string_view required_source_symbols[] = {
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
          "grCustomStagePreviewFlags",
          "grCustomStageAutoStartSingleSlot",
          "grCustomStageSssVisibleBySlot",
      };
      for (const std::string_view name : required_source_symbols)
      {
        u32 address = 0;
        if (!ApplyAgentSymbolOffset(symbols, name, &address) || address < 0x80000000 ||
            address >= 0x81800000)
        {
          ERROR_LOG_FMT(BOOT, "Invalid source-linked offsets '{}': missing or invalid {}", env,
                        name);
          result.valid_for_guest_reads = false;
          result.source_path = env;
          return result;
        }
      }
    }

    // The generated custom-loader offsets file is the runtime contract for
    // shifted DOLs. Scene globals are consumed with additional menu/fighter
    // context below, so they should come from the same sidecar as CSS/SSS and
    // player symbols instead of the retail Rev 2 fallback addresses.
    ApplyAgentSymbolOffset(symbols, "lbl_8046B6A0", &result.match_state);
    ApplyAgentSymbolOffset(symbols, "gm_80479D30", &result.game_state);
    ApplyAgentSymbolOffset(symbols, "gm_80479D58", &result.scene_leave_state);
    ApplyAgentSymbolOffset(symbols, "gm_804D6720", &result.minor_scene_info_ptr);
    ApplyAgentSymbolOffset(symbols, "gmMainLib_804D3EE0", &result.gm_main_lib_state);
    ApplyAgentSymbolOffset(symbols, "HeapArray", &result.hsd_heap_array);
    ApplyAgentSymbolOffset(symbols, "NumHeaps", &result.hsd_num_heaps);
    ApplyAgentSymbolOffset(symbols, "current_heap", &result.hsd_current_heap);
    ApplyAgentSymbolOffset(symbols, "__OSCurrHeap", &result.os_current_heap);
    ApplyAgentSymbolOffset(symbols, "ArenaStart", &result.os_heap_arena_start);
    ApplyAgentSymbolOffset(symbols, "ArenaEnd", &result.os_heap_arena_end);
    ApplyAgentSymbolOffset(symbols, "hsd_heap_next_arena_lo", &result.hsd_heap_next_arena_lo);
    ApplyAgentSymbolOffset(symbols, "hsd_heap_next_arena_hi", &result.hsd_heap_next_arena_hi);
    ApplyAgentSymbolOffset(symbols, "HSD_MemAlloc", &result.hsd_mem_alloc);
    ApplyAgentSymbolOffset(symbols, "OSAllocFromHeap", &result.os_alloc_from_heap);
    ApplyAgentSymbolOffset(symbols, "__assert", &result.hsd_assert);
    ApplyAgentSymbolOffset(symbols, "HSD_Debug_804C2608", &result.hsd_debug_context);
    ApplyAgentSymbolOffset(symbols, "gm_803DDB80_MinorScenes",
                           &result.training_minor_scenes.address,
                           &result.training_minor_scenes.size);
    ApplyAgentSymbolOffset(symbols, "gm_803DFDD8_MinorScenes",
                           &result.boot_minor_scenes.address, &result.boot_minor_scenes.size);
    ApplyAgentSymbolOffset(symbols, "gm_803DFE18_MinorScenes",
                           &result.memcard_minor_scenes.address,
                           &result.memcard_minor_scenes.size);
    ApplyAgentSymbolOffset(symbols, "player_slots", &result.player_slots);
    ApplyAgentSymbolOffset(symbols, "HSD_GObj_804D7820", &result.gobj_gx_link_low);
    ApplyAgentSymbolOffset(symbols, "HSD_GObj_804D7824", &result.gobj_gx_link_high);
    ApplyAgentSymbolOffset(symbols, "plinklow_gobjs", &result.gobj_p_link_low);
    ApplyAgentSymbolOffset(symbols, "HSD_GObj_Entities", &result.gobj_entities);
    ApplyAgentSymbolOffset(symbols, "mnStageSel_803F06D0", &result.stage_select_table);
    ApplyAgentSymbolOffset(symbols, "mnCharSel_803F0DFC", &result.character_select_tag_table);
    ApplyAgentSymbolOffset(symbols, "mnCharSel_804A0BC0",
                           &result.character_select_cursor_table);
    ApplyAgentSymbolOffset(symbols, "mnCharSel_804A0BD0",
                           &result.character_select_door_state_table);
    ApplyAgentSymbolOffset(symbols, "mn_804A04F0", &result.main_menu_flow);
    ApplyAgentSymbolOffset(symbols, "mnStageSel_804D6C90", &result.stage_select_state_ptr);
    ApplyAgentSymbolOffset(symbols, "mnStageSel_804D6CA0", &result.stage_select_trigger_word);
    ApplyAgentSymbolOffset(symbols, "mnStageSel_804D6CA4", &result.stage_select_lockout);
    ApplyAgentSymbolOffset(symbols, "mnStageSel_804D6CAC", &result.stage_select_cursor_x);
    ApplyAgentSymbolOffset(symbols, "mnStageSel_804D6CAD", &result.stage_select_cursor_y);
    ApplyAgentSymbolOffset(symbols, "mnStageSel_804D6CAE", &result.stage_select_slot);
    ApplyAgentSymbolOffset(symbols, "mnStageSel_804D6CAF", &result.stage_select_confirm);
    ApplyAgentSymbolOffset(symbols, "mnCharSel_804D6CB0", &result.character_select_state_ptr);
    ApplyAgentSymbolOffset(symbols, "mnCharSel_804D6CF0",
                           &result.character_select_active_port_1);
    ApplyAgentSymbolOffset(symbols, "mnCharSel_804D6CF1",
                           &result.character_select_active_port_2);
    ApplyAgentSymbolOffset(symbols, "mnCharSel_804D6CF5",
                           &result.character_select_door_count);
    ApplyAgentSymbolOffset(symbols, "mnCharSel_804D6CF6",
                           &result.character_select_transition_request);
    ApplyAgentSymbolOffset(symbols, "mnCharSel_804D6CF7",
                           &result.character_select_start_enabled);
    ApplyAgentSymbolOffset(symbols, "grCustomStageUnlockAllTrophies",
                           &result.custom_trophy_unlock_enabled);
    ApplyAgentSymbolOffset(symbols, "gmCustomTrophyOwnedCount",
                           &result.custom_trophy_owned_count);
    ApplyAgentSymbolOffset(symbols, "gmCustomTrophyPendingNoticeCount",
                           &result.custom_trophy_pending_notice_count);
    ApplyAgentSymbolOffset(symbols, "lb_8001CE78", &result.lbcardgame_poll_scene);
    ApplyAgentSymbolOffset(symbols, "lb_80433318", &result.lbcardgame_state);
    ApplyAgentSymbolOffset(symbols, "grCustomStagePreviewFlags",
                           &result.custom_stage_preview_flags);
    ApplyAgentSymbolOffset(symbols, "grCustomStageAutoStartSingleSlot",
                           &result.custom_stage_auto_start_single_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageDisableItems",
                           &result.custom_stage_disable_items);
    ApplyAgentSymbolOffset(symbols, "grCustomStageDisableRumble",
                           &result.custom_stage_disable_rumble);
    ApplyAgentSymbolOffset(symbols, "grCustomStageBootToVsCss",
                           &result.custom_stage_boot_to_vs_css);
    ApplyAgentSymbolOffset(symbols, "grCustomStageTitleOnFrameCount",
                           &result.custom_stage_title_on_frame_count);
    ApplyAgentSymbolOffset(symbols, "grCustomStageTitleOnEnterCount",
                           &result.custom_stage_title_on_enter_count);
    ApplyAgentSymbolOffset(symbols, "grCustomStageTitleRedirectCount",
                           &result.custom_stage_title_redirect_count);
    ApplyAgentSymbolOffset(symbols, "grCustomStageTitleLastRedirectTarget",
                           &result.custom_stage_title_last_redirect_target);
    ApplyAgentSymbolOffset(symbols, "grCustomStageTitleLastBootFlag",
                           &result.custom_stage_title_last_boot_flag);
    ApplyAgentSymbolOffset(symbols, "grCustomStageStartupDecideCount",
                           &result.custom_stage_startup_decide_count);
    ApplyAgentSymbolOffset(symbols, "grCustomStageStartupDispatchCount",
                           &result.custom_stage_startup_dispatch_count);
    ApplyAgentSymbolOffset(symbols, "grCustomStageStartupLastBootFlag",
                           &result.custom_stage_startup_last_boot_flag);
    ApplyAgentSymbolOffset(symbols, "grCustomStageStartupSceneBefore",
                           &result.custom_stage_startup_scene_before);
    ApplyAgentSymbolOffset(symbols, "grCustomStageStartupSceneSelected",
                           &result.custom_stage_startup_scene_selected);
    ApplyAgentSymbolOffset(symbols, "gmCustomSettingsRetroMeleeEnabled",
                           &result.custom_settings_retro_melee_enabled);
    ApplyAgentSymbolOffset(symbols, "gmCustomSettingsRandomizedStageMusicEnabled",
                           &result.custom_settings_randomized_stage_music_enabled);
    ApplyAgentSymbolOffset(symbols, "mnCustomSettingsMenuOpen",
                           &result.custom_settings_menu_open);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeKind",
                           &result.external_stage_runtime_kind);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeLoadStatus",
                           &result.external_stage_runtime_load_status);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeFailureReason",
                           &result.external_stage_runtime_failure_reason);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeArchive",
                           &result.external_stage_runtime_archive);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeHostData",
                           &result.external_stage_runtime_host_data);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeHostStageId",
                           &result.external_stage_runtime_host_stage_id);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeConfiguredMapCount",
                           &result.external_stage_runtime_configured_map_count);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeGroundMapCount",
                           &result.external_stage_runtime_ground_map_count);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeGroundCreateCount",
                           &result.external_stage_runtime_ground_create_count);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeLastMapId",
                           &result.external_stage_runtime_last_map_id);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeMapHead",
                           &result.external_stage_runtime_map_head);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeLastGroundGObj",
                           &result.external_stage_runtime_last_ground_gobj);
    ApplyAgentSymbolOffset(symbols, "grExternalStageAddressRemapCount",
                           &result.external_stage_address_remap_count);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeFactoryRemapCount",
                           &result.external_stage_runtime_factory_remap_count);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeFactoryAddress",
                           &result.external_stage_runtime_factory_address);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeFactoryPatchAddress",
                           &result.external_stage_runtime_factory_patch_address);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeFactoryInstruction",
                           &result.external_stage_runtime_factory_instruction);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeObjectAttachCount",
                           &result.external_stage_runtime_object_attach_count);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeObjectExistingKind",
                           &result.external_stage_runtime_object_existing_kind);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeObjectRequestedKind",
                           &result.external_stage_runtime_object_requested_kind);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeObjectGObj",
                           &result.external_stage_runtime_object_gobj);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeObjectAddress",
                           &result.external_stage_runtime_object_address);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeLifecycleStatus",
                           &result.external_stage_runtime_lifecycle_status);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeLifecycleCallback",
                           &result.external_stage_runtime_lifecycle_callback);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeDamageHazardRegisterCount",
                           &result.external_stage_runtime_damage_hazard_register_count);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeDamageHazardGround",
                           &result.external_stage_runtime_damage_hazard_ground);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeDamageHazardCallback",
                           &result.external_stage_runtime_damage_hazard_callback);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeDamageHazardCallCount",
                           &result.external_stage_runtime_damage_hazard_call_count);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeDamageHazardActiveCount",
                           &result.external_stage_runtime_damage_hazard_active_count);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeStageSfxCallCount",
                           &result.external_stage_runtime_stage_sfx_call_count);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeLastStageSfxId",
                           &result.external_stage_runtime_last_stage_sfx_id);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeBridgedStageSfxCount",
                           &result.external_stage_runtime_bridged_stage_sfx_count);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeActorProcCallCount",
                           &result.external_stage_runtime_actor_proc_call_count);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeActorSanitizeCount",
                           &result.external_stage_runtime_actor_sanitize_count);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeActorQuarantineCount",
                           &result.external_stage_runtime_actor_quarantine_count);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeActorBindingCount",
                           &result.external_stage_runtime_actor_binding_count);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeActorBindingMissCount",
                           &result.external_stage_runtime_actor_binding_miss_count);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeActorBindingReleaseCount",
                           &result.external_stage_runtime_actor_binding_release_count);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeLastSanitizedMapId",
                           &result.external_stage_runtime_last_sanitized_map_id);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeLastQuarantinedMapId",
                           &result.external_stage_runtime_last_quarantined_map_id);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeQuarantinedMapMask",
                           &result.external_stage_runtime_quarantined_map_mask);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeQuarantinedMapMaskHigh",
                           &result.external_stage_runtime_quarantined_map_mask_high);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeMexSourceKind",
                           &result.external_stage_runtime_mex_source_kind);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeMexInternalId",
                           &result.external_stage_runtime_mex_internal_id);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeMexCallbackFamily",
                           &result.external_stage_runtime_mex_callback_family);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeMexCompanionPath",
                           &result.external_stage_runtime_mex_companion_path);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeMexSourceStageFilename",
                           &result.external_stage_runtime_mex_source_stage_filename);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeMexCompanionArchive",
                           &result.external_stage_runtime_mex_companion_archive);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeMexData",
                           &result.external_stage_runtime_mex_data);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeMexDescriptor",
                           &result.external_stage_runtime_mex_descriptor);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeMexMapCallbackMode",
                           &result.external_stage_runtime_mex_map_callback_mode);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeMexMapCallbacks",
                           &result.external_stage_runtime_mex_map_callbacks);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeMexResolvedMapCallbacks",
                           &result.external_stage_runtime_mex_resolved_map_callbacks);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeMexMapCallbackCount",
                           &result.external_stage_runtime_mex_map_callback_count);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeMexMovingCollision",
                           &result.external_stage_runtime_mex_moving_collision);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeMexMovingCollisionCount",
                           &result.external_stage_runtime_mex_moving_collision_count);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeMexDirectCallbackCount",
                           &result.external_stage_runtime_mex_direct_callback_count);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeMexRemappedCallbackCount",
                           &result.external_stage_runtime_mex_remapped_callback_count);
    ApplyAgentSymbolOffset(symbols, "grExternalStageRuntimeMexUnmappedCallback",
                           &result.external_stage_runtime_mex_unmapped_callback);
    ApplyAgentSymbolOffset(symbols, "ft_80459A8C", &result.fighter_damage_hazard_slot);
    ApplyAgentSymbolOffset(symbols, "ft_804D6570", &result.fighter_damage_hazard_count);
    ApplyAgentSymbolOffset(symbols, "grCustomStageBaseOverrideBySlot",
                           &result.custom_stage_base_override_by_load_id);
    ApplyAgentSymbolOffset(symbols, "grCustomStagePhysicalOverrideByLoadId",
                           &result.custom_stage_physical_override_by_load_id);
    ApplyAgentSymbolOffset(symbols, "grCustomStageBaseOverrideBySssSlot",
                           &result.custom_stage_base_override_by_sss_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStagePhysicalOverrideBySssSlot",
                           &result.custom_stage_physical_override_by_sss_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageDatPathBySssSlot",
                           &result.custom_stage_dat_path_by_sss_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageLoadIdByPackageEntry",
                           &result.custom_stage_load_id_by_package_entry);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSelectedSssSlot",
                           &result.custom_stage_selected_sss_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageHarnessForceSssSlot",
                           &result.custom_stage_harness_force_sss_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageRandomSelectionCount",
                           &result.custom_stage_random_selection_count);
    ApplyAgentSymbolOffset(symbols, "grCustomStageRandomLastSelectedSlot",
                           &result.custom_stage_random_last_selected_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageRandomLastHadEnabledSlot",
                           &result.custom_stage_random_last_had_enabled_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageRandomLastMask",
                           &result.custom_stage_random_last_mask);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssVisibleBySlot",
                           &result.custom_stage_sss_visible_by_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssNameBySlot",
                           &result.custom_stage_sss_name_by_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssIconBySlot",
                           &result.custom_stage_sss_icon_by_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssIconColorBySlot",
                           &result.custom_stage_sss_icon_color_by_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssIconStyleBySlot",
                           &result.custom_stage_sss_icon_style_by_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssThumbnailPresentBySlot",
                           &result.custom_stage_sss_thumbnail_present_by_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssThumbnailCmprBySlot",
                           &result.custom_stage_sss_thumbnail_cmpr_by_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssPageCount",
                           &result.custom_stage_sss_page_count);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssCurrentPage",
                           &result.custom_stage_sss_current_page);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssLogicalSlotsPerPage",
                           &result.custom_stage_sss_logical_slots_per_page);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssGridColumns",
                           &result.custom_stage_sss_grid_columns);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssGridWorldCenterBySlot",
                           &result.custom_stage_sss_grid_world_center);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssGrabbedStageId",
                           &result.custom_stage_sss_grabbed_stage_id);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssGrabIndex",
                           &result.custom_stage_sss_grab_index);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssRandomPoolCount",
                           &result.custom_stage_sss_random_pool_count);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssCatalogRandomEnabled",
                           &result.custom_stage_sss_catalog_random_enabled);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssCatalogCount",
                           &result.custom_stage_sss_catalog_count);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssCatalogStatus",
                           &result.custom_stage_sss_catalog_status);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssCatalogResult",
                           &result.custom_stage_sss_catalog_result);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssCatalogRevision",
                           &result.custom_stage_sss_catalog_revision);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssCatalogId",
                           &result.custom_stage_sss_catalog_id);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssStageIdByPackageEntry",
                           &result.custom_stage_sss_asset_stage_id);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssCatalogAsset",
                           &result.custom_stage_sss_catalog_asset);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssCatalogFolder",
                           &result.custom_stage_sss_catalog_folder);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssCatalogPage",
                           &result.custom_stage_sss_catalog_page);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssCatalogSlot",
                           &result.custom_stage_sss_catalog_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssManageState",
                           &result.custom_stage_sss_manage_state);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssManageAction",
                           &result.custom_stage_sss_manage_action);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssManageController",
                           &result.custom_stage_sss_manage_controller);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssManageSelectionId",
                           &result.custom_stage_sss_manage_selection_id);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSelectedLogicalStageId",
                           &result.custom_stage_sss_selected_logical_id);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssMusicState", &result.stage_music_ui_state);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssMusicMode", &result.stage_music_ui_mode);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssMusicCount", &result.stage_music_ui_count);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssMusicCursor", &result.stage_music_ui_cursor);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssMusicStageId", &result.stage_music_ui_stage_id);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssMusicResult", &result.stage_music_ui_result);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssMusicKeys", &result.stage_music_ui_keys);
    ApplyAgentSymbolOffset(symbols, "grCustomMusicSelectedStageId", &result.stage_music_selected_stage_id);
    ApplyAgentSymbolOffset(symbols, "grCustomMusicSelectedMode", &result.stage_music_selected_mode);
    ApplyAgentSymbolOffset(symbols, "grCustomMusicSelectedCount", &result.stage_music_selected_count);
    ApplyAgentSymbolOffset(symbols, "grCustomMusicPreviewTrackKey", &result.stage_music_preview_key);
    ApplyAgentSymbolOffset(symbols, "grCustomMusicPreviewMusicId", &result.stage_music_preview_id);
    ApplyAgentSymbolOffset(symbols, "grCustomMusicPreviewStarts", &result.stage_music_preview_starts);
    ApplyAgentSymbolOffset(symbols, "grCustomMusicPreviewStops", &result.stage_music_preview_stops);
    ApplyAgentSymbolOffset(symbols, "grCustomStageRandomMenuPage",
                           &result.custom_stage_random_menu_page);
    ApplyAgentSymbolOffset(symbols, "grCustomStageMetaStageIndexBySssSlot",
                           &result.custom_stage_meta_stage_index_by_sss_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssCursorWorldX",
                           &result.custom_stage_sss_cursor_world_x);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssCursorWorldY",
                           &result.custom_stage_sss_cursor_world_y);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssSelectedSlotWorldX",
                           &result.custom_stage_sss_selected_slot_world_x);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssSelectedSlotWorldY",
                           &result.custom_stage_sss_selected_slot_world_y);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssCursorSnapDeltaX",
                           &result.custom_stage_sss_cursor_snap_delta_x);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssCursorSnapDeltaY",
                           &result.custom_stage_sss_cursor_snap_delta_y);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssCursorSnapApplied",
                           &result.custom_stage_sss_cursor_snap_applied);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssEditorEntryCheckCount",
                           &result.custom_stage_sss_editor_entry_check_count);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssEditorEntryYSeenCount",
                           &result.custom_stage_sss_editor_entry_y_seen_count);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssEditorEntryLastYTriggerWord",
                           &result.custom_stage_sss_editor_entry_last_y_trigger_word);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssEditorEntryLastYSlot",
                           &result.custom_stage_sss_editor_entry_last_y_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssEditorEntryLastYState",
                           &result.custom_stage_sss_editor_entry_last_y_state);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssEditorEntryLastYEditable",
                           &result.custom_stage_sss_editor_entry_last_y_editable);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssEditorEntryLastYActiveController",
                           &result.custom_stage_sss_editor_entry_last_y_active_controller);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssEditorEntryAttemptCount",
                           &result.custom_stage_sss_editor_entry_attempt_count);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssEditorEntryLastController",
                           &result.custom_stage_sss_editor_entry_last_controller);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssEditorEntryLastStartSucceeded",
                           &result.custom_stage_sss_editor_entry_last_start_succeeded);
    ApplyAgentSymbolOffset(symbols, "grCustomStageSssEditorEntryRequestCount",
                           &result.custom_stage_sss_editor_entry_request_count);
    ApplyAgentSymbolOffset(symbols, "mnStageSel_804D50A0",
                           &result.stage_select_active_controller);
    ApplyAgentSymbolOffset(symbols, "grCustomStageMotionCountBySssSlot",
                           &result.custom_stage_motion_count_by_sss_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageMotionJointBySssSlot",
                           &result.custom_stage_motion_joint_by_sss_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageMotionPeriodBySssSlot",
                           &result.custom_stage_motion_period_by_sss_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageMotionPhaseBySssSlot",
                           &result.custom_stage_motion_phase_by_sss_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageMotionStartXBySssSlot",
                           &result.custom_stage_motion_start_x_by_sss_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageMotionStartYBySssSlot",
                           &result.custom_stage_motion_start_y_by_sss_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageMotionEndXBySssSlot",
                           &result.custom_stage_motion_end_x_by_sss_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageMotionEndYBySssSlot",
                           &result.custom_stage_motion_end_y_by_sss_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageMotionPointCountBySssSlot",
                           &result.custom_stage_motion_point_count_by_sss_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageMotionPointXBySssSlot",
                           &result.custom_stage_motion_point_x_by_sss_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageMotionPointYBySssSlot",
                           &result.custom_stage_motion_point_y_by_sss_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageMusicLastSssSlot",
                           &result.custom_stage_music_last_sss_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomStageMusicLastId",
                           &result.custom_stage_music_last_id);
    ApplyAgentSymbolOffset(symbols, "grCustomStageMusicLastPlaylistIndex",
                           &result.custom_stage_music_last_playlist_index);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaBundleBuffer",
                           &result.custom_meta_bundle_buffer);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaBundleSize",
                           &result.custom_meta_bundle_size);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaSelectedBundleStageIndex",
                           &result.custom_meta_selected_bundle_stage_index);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaBundleReady",
                           &result.custom_meta_bundle_ready);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeStageActive",
                           &result.custom_meta_runtime_stage_active);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeStageIndex",
                           &result.custom_meta_runtime_stage_index);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeComponentCount",
                           &result.custom_meta_runtime_component_count);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeVisualCount",
                           &result.custom_meta_runtime_visual_count);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeLineCount",
                           &result.custom_meta_runtime_line_count);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeMotionCount",
                           &result.custom_meta_runtime_motion_count);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeSpawnCount",
                           &result.custom_meta_runtime_spawn_count);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeRespawnCount",
                           &result.custom_meta_runtime_respawn_count);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeCollisionInstalled",
                           &result.custom_meta_runtime_collision_installed);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeCollisionVertexCount",
                           &result.custom_meta_runtime_collision_vertex_count);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeCollisionLineCount",
                           &result.custom_meta_runtime_collision_line_count);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeCollisionJointCount",
                           &result.custom_meta_runtime_collision_joint_count);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeMotionFrame",
                           &result.custom_meta_runtime_motion_frame);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeMotionAppliedCount",
                           &result.custom_meta_runtime_motion_applied_count);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeEditableCount",
                           &result.custom_meta_runtime_editable_count);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeRegisteredWrapperCount",
                           &result.custom_meta_runtime_registered_wrapper_count);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeCloneCapacity",
                           &result.custom_meta_runtime_clone_capacity);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeActiveCloneCount",
                           &result.custom_meta_runtime_active_clone_count);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeVisualMotionValid",
                           &result.custom_meta_runtime_visual_motion_valid);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeVisualMotionJObj",
                           &result.custom_meta_runtime_visual_motion_jobj);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeVisualMotionFrame",
                           &result.custom_meta_runtime_visual_motion_frame);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeVisualMotionX",
                           &result.custom_meta_runtime_visual_motion_x);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeVisualMotionY",
                           &result.custom_meta_runtime_visual_motion_y);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeLastClearReason",
                           &result.custom_meta_runtime_last_clear_reason);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeLinePackageIndex",
                           &result.custom_meta_runtime_line_package_index,
                           &result.custom_meta_runtime_line_package_index_size);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeLineComponentIndex",
                           &result.custom_meta_runtime_line_component_index,
                           &result.custom_meta_runtime_line_component_index_size);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeLineCloneSlot",
                           &result.custom_meta_runtime_line_clone_slot,
                           &result.custom_meta_runtime_line_clone_slot_size);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeLineJointIndex",
                           &result.custom_meta_runtime_line_joint_index,
                           &result.custom_meta_runtime_line_joint_index_size);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeComponentSurface",
                           &result.custom_meta_runtime_component_surface,
                           &result.custom_meta_runtime_component_surface_size);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeComponentSurfaceValid",
                           &result.custom_meta_runtime_component_surface_valid,
                           &result.custom_meta_runtime_component_surface_valid_size);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeCloneSurface",
                           &result.custom_meta_runtime_clone_surface,
                           &result.custom_meta_runtime_clone_surface_size);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeCloneSurfaceValid",
                           &result.custom_meta_runtime_clone_surface_valid,
                           &result.custom_meta_runtime_clone_surface_valid_size);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimeLineLedgeEndpoints",
                           &result.custom_meta_runtime_line_ledge_endpoints,
                           &result.custom_meta_runtime_line_ledge_endpoints_size);
    ApplyAgentSymbolOffset(symbols, "grCustomHostPhysicalStageId",
                           &result.custom_meta_host_physical_stage_id);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIState",
                           &result.custom_edit_ui_state);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUICatalogIndex",
                           &result.custom_edit_ui_catalog_index);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUICatalogCount",
                           &result.custom_edit_ui_catalog_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUICatalogCategory",
                           &result.custom_edit_ui_catalog_category);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUICatalogAll",
                           &result.custom_edit_ui_catalog_all);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUICatalogVisibleCount",
                           &result.custom_edit_ui_catalog_visible_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIFavoriteCount",
                           &result.custom_edit_ui_favorite_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIDraftPrototypeHash",
                           &result.custom_edit_ui_draft_prototype_hash);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIDraftVisualLive",
                           &result.custom_edit_ui_draft_visual_live);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimePaletteLoadCount",
                           &result.custom_meta_palette_load_count);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimePaletteLoadFailureCount",
                           &result.custom_meta_palette_load_failure_count);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimePaletteResidentBytes",
                           &result.custom_meta_palette_resident_bytes);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimePalettePeakResidentBytes",
                           &result.custom_meta_palette_peak_resident_bytes);
    ApplyAgentSymbolOffset(symbols, "grCustomMetaRuntimePaletteLastPrototypeHash",
                           &result.custom_meta_palette_last_prototype_hash);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIHoldKind",
                           &result.custom_edit_ui_hold_kind);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIPinX",
                           &result.custom_edit_ui_pin_x);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIPinY",
                           &result.custom_edit_ui_pin_y);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIBlastLeft",
                           &result.custom_edit_ui_blast_left);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIBlastRight",
                           &result.custom_edit_ui_blast_right);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIBlastTop",
                           &result.custom_edit_ui_blast_top);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIBlastBottom",
                           &result.custom_edit_ui_blast_bottom);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUICursorX",
                           &result.custom_edit_ui_cursor_x);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUICursorY",
                           &result.custom_edit_ui_cursor_y);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISelectionCount",
                           &result.custom_edit_ui_selection_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIPrototypeMode",
                           &result.custom_edit_ui_prototype_mode);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISpawnKind",
                           &result.custom_edit_ui_spawn_kind);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISpawnIndex",
                           &result.custom_edit_ui_spawn_index);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISpawnCount",
                           &result.custom_edit_ui_spawn_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISpawnX",
                           &result.custom_edit_ui_spawn_x);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISpawnY",
                           &result.custom_edit_ui_spawn_y);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIHelpOpen",
                           &result.custom_edit_ui_help_open);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIHistoryCount",
                           &result.custom_edit_ui_history_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIHistoryPosition",
                           &result.custom_edit_ui_history_position);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIModelRevision",
                           &result.custom_edit_ui_model_revision);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIShapePointCount",
                           &result.custom_edit_ui_shape_point_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIShapeTriangleCount",
                           &result.custom_edit_ui_shape_triangle_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIShapeSelectedPoint",
                           &result.custom_edit_ui_shape_selected_point);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIShapeHash",
                           &result.custom_edit_ui_shape_hash);
    ApplyAgentSymbolOffset(symbols, "grCustomShapeRenderFailures",
                           &result.custom_shape_render_failures);
    ApplyAgentSymbolOffset(symbols, "grCustomShapeRenderDraws",
                           &result.custom_shape_render_draws);
    ApplyAgentSymbolOffset(symbols, "grCustomShapeRenderTriangles",
                           &result.custom_shape_render_triangles);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIModelError",
                           &result.custom_edit_ui_model_error);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIActiveBaseId",
                           &result.custom_edit_ui_active_base_id);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIMode",
                           &result.custom_edit_ui_mode);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISurfaceProperty",
                           &result.custom_edit_ui_surface_property);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIControllerPort",
                           &result.custom_edit_ui_controller_port);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIRequestedSssSlot",
                           &result.custom_edit_ui_requested_sss_slot);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIRequestedStageIndex",
                           &result.custom_edit_ui_requested_stage_index);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISelectedItem",
                           &result.custom_edit_ui_selected_item);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIItemCount",
                           &result.custom_edit_ui_item_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIActiveStageIdHash",
                           &result.custom_edit_ui_active_stage_id_hash);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISelectedComponentIdHash",
                           &result.custom_edit_ui_selected_component_id_hash);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUILastAction",
                           &result.custom_edit_ui_last_action);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUILastCardResult",
                           &result.custom_edit_ui_last_card_result);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIEntryFailure",
                           &result.custom_edit_ui_entry_failure);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUINormalOverridesApplied",
                           &result.custom_edit_ui_normal_overrides_applied);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUILoadedRecordCount",
                           &result.custom_edit_ui_loaded_record_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISelectedX",
                           &result.custom_edit_ui_selected_x);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISelectedY",
                           &result.custom_edit_ui_selected_y);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISelectedRotation",
                           &result.custom_edit_ui_selected_rotation);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISelectedScaleX",
                           &result.custom_edit_ui_selected_scale_x);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISelectedScaleY",
                           &result.custom_edit_ui_selected_scale_y);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISelectedMaterial",
                           &result.custom_edit_ui_selected_material);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISelectedTractionCode",
                           &result.custom_edit_ui_selected_traction_code);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISelectedDropThrough",
                           &result.custom_edit_ui_selected_drop_through);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISelectedLeftLedge",
                           &result.custom_edit_ui_selected_left_ledge);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISelectedRightLedge",
                           &result.custom_edit_ui_selected_right_ledge);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISelectedTechable",
                           &result.custom_edit_ui_selected_techable);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISelectedHidden",
                           &result.custom_edit_ui_selected_hidden);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISelectedDeleted",
                           &result.custom_edit_ui_selected_deleted);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISelectedIsClone",
                           &result.custom_edit_ui_selected_is_clone);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIWorkspaceActive",
                           &result.custom_edit_ui_workspace_active);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIHudLive",
                           &result.custom_edit_ui_hud_live);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIOverlayCreateCount",
                           &result.custom_edit_ui_overlay_create_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIEntryDwellTicks",
                           &result.custom_edit_ui_entry_dwell_ticks);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIEntrySource",
                           &result.custom_edit_ui_entry_source);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIPauseOwned",
                           &result.custom_edit_ui_pause_owned);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIMusicPauseOwned",
                           &result.custom_edit_ui_music_pause_owned);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUICameraOwned",
                           &result.custom_edit_ui_camera_owned);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUICameraControlActive",
                           &result.custom_edit_ui_camera_control_active);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUICameraPanX",
                           &result.custom_edit_ui_camera_pan_x);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUICameraPanY",
                           &result.custom_edit_ui_camera_pan_y);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUICameraDistance",
                           &result.custom_edit_ui_camera_distance);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUICameraResetCount",
                           &result.custom_edit_ui_camera_reset_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUISessionRetained",
                           &result.custom_edit_ui_session_retained);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIBaseCompatibility",
                           &result.custom_edit_ui_base_compatibility);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIActivePackageVersion",
                           &result.custom_edit_ui_active_package_version);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIActivePackageSha1",
                           &result.custom_edit_ui_active_package_sha1);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIFrozenMotionFrame",
                           &result.custom_edit_ui_frozen_motion_frame);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIFreezeAcquireCount",
                           &result.custom_edit_ui_freeze_acquire_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIResumeCount",
                           &result.custom_edit_ui_resume_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIReentryCount",
                           &result.custom_edit_ui_reentry_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIRuntimeFingerprint",
                           &result.custom_edit_ui_runtime_fingerprint);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIReentryExpectedFingerprint",
                           &result.custom_edit_ui_reentry_expected_fingerprint);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIReentryPreserved",
                           &result.custom_edit_ui_reentry_preserved);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUICloneWrapperCreateCount",
                           &result.custom_edit_ui_clone_wrapper_create_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUICloneWrapperDestroyCount",
                           &result.custom_edit_ui_clone_wrapper_destroy_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUICloneSlotReleaseCount",
                           &result.custom_edit_ui_clone_slot_release_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUICloneWrapperLiveCount",
                           &result.custom_edit_ui_clone_wrapper_live_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIResetReleasedCloneCount",
                           &result.custom_edit_ui_reset_released_clone_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUICloneTeardownBalanced",
                           &result.custom_edit_ui_clone_teardown_balanced);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIStartInterceptedThisFrame",
                           &result.custom_edit_ui_start_intercepted_this_frame);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIStartInterceptCount",
                           &result.custom_edit_ui_start_intercept_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIStockStartPassThroughCount",
                           &result.custom_edit_ui_stock_start_pass_through_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUILastStartTriggerBeforeConsume",
                           &result.custom_edit_ui_last_start_trigger_before_consume);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUILastStartTriggerAfterConsume",
                           &result.custom_edit_ui_last_start_trigger_after_consume);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIBaseReplaceConfirmPending",
                           &result.custom_edit_ui_base_replace_confirm_pending);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIBaseReplacementCount",
                           &result.custom_edit_ui_base_replacement_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIResetConfirmPending",
                           &result.custom_edit_ui_reset_confirm_pending);
    ApplyAgentSymbolOffset(symbols, "grCustomEditUIStageResetCount",
                           &result.custom_edit_ui_stage_reset_count);
    ApplyAgentSymbolOffset(symbols, "grCustomEditCardTelemetryState",
                           &result.custom_edit_card_state);
    ApplyAgentSymbolOffset(symbols, "grCustomEditCardTelemetryOperation",
                           &result.custom_edit_card_operation);
    ApplyAgentSymbolOffset(symbols, "grCustomEditCardTelemetryAsyncDone",
                           &result.custom_edit_card_async_done);
    ApplyAgentSymbolOffset(symbols, "grCustomEditCardTelemetryMountActive",
                           &result.custom_edit_card_mount_active);
    ApplyAgentSymbolOffset(symbols, "grCustomEditCardTelemetryShutdownRequested",
                           &result.custom_edit_card_shutdown_requested);
    ApplyAgentSymbolOffset(symbols, "grCustomEditCardTelemetryAsyncResult",
                           &result.custom_edit_card_async_result);
    ApplyAgentSymbolOffset(symbols, "grCustomEditCardTelemetryRawResult",
                           &result.custom_edit_card_raw_result);
    ApplyAgentSymbolOffset(symbols, "grCustomEditCardTelemetryWatchdogPumpCount",
                           &result.custom_edit_card_watchdog_pump_count);
    ApplyAgentSymbolOffset(symbols, "mpLib_804D64B4", &result.mp_lib_coll_data);
    ApplyAgentSymbolOffset(symbols, "groundCollVtx", &result.ground_coll_vtx);
    ApplyAgentSymbolOffset(symbols, "groundCollLine", &result.ground_coll_line);
    ApplyAgentSymbolOffset(symbols, "groundCollJoint", &result.ground_coll_joint);
    ApplyAgentSymbolOffset(symbols, "stage_info", &result.stage_info);

    result.loaded_from_file = true;
    result.source_path = env;
    WARN_LOG_FMT(BOOT, "Loaded Melee agent offsets from '{}'", env);
    return result;
  }();
  return offsets;
}

static void EmitAgentLaunchContextTelemetry(u32 frame, const AgentMeleeOffsets& offsets)
{
  const char* control_env = std::getenv(AGENT_CONTROL_DIR_ENV.data());
  const char* offsets_env = std::getenv(AGENT_OFFSETS_ENV.data());
  EmitAgentTelemetry(
      "agent.launch.context", frame,
      fmt::format(
          "{{\"control_dir\":\"{}\",\"control_env_present\":{},"
          "\"offsets_env\":\"{}\",\"offsets_env_present\":{},\"offsets_loaded\":{},"
          "\"offsets_source_path\":\"{}\",\"runtime_layout\":\"{}\","
          "\"offsets_valid_for_guest_reads\":{},\"symbols\":{{"
          "\"player_slots\":\"0x{:08x}\",\"match_state\":\"0x{:08x}\","
          "\"game_state\":\"0x{:08x}\",\"minor_scene_info_ptr\":\"0x{:08x}\","
          "\"gm_main_lib_state\":\"0x{:08x}\","
          "\"stage_select_slot\":\"0x{:08x}\","
          "\"custom_stage_base_override_by_sss_slot\":\"0x{:08x}\","
          "\"custom_stage_physical_override_by_sss_slot\":\"0x{:08x}\","
          "\"custom_stage_dat_path_by_sss_slot\":\"0x{:08x}\","
          "\"custom_stage_load_id_by_package_entry\":\"0x{:08x}\","
          "\"custom_stage_sss_visible_by_slot\":\"0x{:08x}\","
          "\"custom_stage_sss_name_by_slot\":\"0x{:08x}\","
          "\"custom_stage_sss_icon_by_slot\":\"0x{:08x}\","
          "\"custom_stage_sss_icon_color_by_slot\":\"0x{:08x}\","
          "\"custom_stage_sss_icon_style_by_slot\":\"0x{:08x}\","
          "\"custom_stage_sss_thumbnail_present_by_slot\":\"0x{:08x}\","
          "\"custom_stage_sss_thumbnail_cmpr_by_slot\":\"0x{:08x}\","
          "\"custom_stage_sss_page_count\":\"0x{:08x}\","
          "\"custom_stage_sss_current_page\":\"0x{:08x}\","
          "\"custom_stage_random_menu_page\":\"0x{:08x}\","
          "\"custom_stage_meta_stage_index_by_sss_slot\":\"0x{:08x}\","
          "\"custom_meta_bundle_buffer\":\"0x{:08x}\","
          "\"custom_meta_bundle_size\":\"0x{:08x}\","
          "\"custom_meta_selected_bundle_stage_index\":\"0x{:08x}\","
          "\"custom_meta_bundle_ready\":\"0x{:08x}\","
          "\"custom_meta_runtime_stage_active\":\"0x{:08x}\","
          "\"custom_meta_runtime_stage_index\":\"0x{:08x}\","
          "\"custom_meta_runtime_component_count\":\"0x{:08x}\","
          "\"custom_meta_runtime_visual_count\":\"0x{:08x}\","
          "\"custom_meta_runtime_line_count\":\"0x{:08x}\","
          "\"custom_meta_runtime_motion_count\":\"0x{:08x}\","
          "\"custom_meta_runtime_spawn_count\":\"0x{:08x}\","
          "\"custom_meta_runtime_respawn_count\":\"0x{:08x}\","
          "\"custom_meta_runtime_collision_installed\":\"0x{:08x}\","
          "\"custom_meta_runtime_collision_vertex_count\":\"0x{:08x}\","
          "\"custom_meta_runtime_collision_line_count\":\"0x{:08x}\","
          "\"custom_meta_runtime_collision_joint_count\":\"0x{:08x}\","
          "\"custom_meta_runtime_motion_frame\":\"0x{:08x}\","
          "\"custom_meta_runtime_motion_applied_count\":\"0x{:08x}\","
          "\"custom_meta_runtime_editable_count\":\"0x{:08x}\","
          "\"custom_meta_runtime_registered_wrapper_count\":\"0x{:08x}\","
          "\"custom_meta_runtime_clone_capacity\":\"0x{:08x}\","
          "\"custom_meta_runtime_active_clone_count\":\"0x{:08x}\","
          "\"custom_meta_runtime_visual_motion_valid\":\"0x{:08x}\","
          "\"custom_meta_runtime_visual_motion_jobj\":\"0x{:08x}\","
          "\"custom_meta_runtime_visual_motion_frame\":\"0x{:08x}\","
          "\"custom_meta_runtime_visual_motion_x\":\"0x{:08x}\","
          "\"custom_meta_runtime_visual_motion_y\":\"0x{:08x}\","
          "\"custom_meta_runtime_line_package_index\":\"0x{:08x}\","
          "\"custom_meta_runtime_line_component_index\":\"0x{:08x}\","
          "\"custom_meta_runtime_line_clone_slot\":\"0x{:08x}\","
          "\"custom_meta_runtime_line_joint_index\":\"0x{:08x}\","
          "\"custom_meta_runtime_component_surface\":\"0x{:08x}\","
          "\"custom_meta_runtime_component_surface_valid\":\"0x{:08x}\","
          "\"custom_meta_runtime_clone_surface\":\"0x{:08x}\","
          "\"custom_meta_runtime_clone_surface_valid\":\"0x{:08x}\","
          "\"custom_meta_runtime_line_ledge_endpoints\":\"0x{:08x}\","
          "\"stage_info\":\"0x{:08x}\","
          "\"mp_lib_coll_data\":\"0x{:08x}\"}}}}",
          EscapeJSONString(GetAgentControlDir()), control_env && *control_env ? "true" : "false",
          EscapeJSONString(offsets_env && *offsets_env ? offsets_env : ""),
          offsets_env && *offsets_env ? "true" : "false",
          offsets.loaded_from_file ? "true" : "false", EscapeJSONString(offsets.source_path),
          offsets.source_linked ? "source-linked" : "legacy",
          offsets.valid_for_guest_reads ? "true" : "false",
          offsets.player_slots, offsets.match_state, offsets.game_state,
          offsets.minor_scene_info_ptr, offsets.gm_main_lib_state, offsets.stage_select_slot,
          offsets.custom_stage_base_override_by_sss_slot,
          offsets.custom_stage_physical_override_by_sss_slot,
          offsets.custom_stage_dat_path_by_sss_slot,
          offsets.custom_stage_load_id_by_package_entry,
          offsets.custom_stage_sss_visible_by_slot,
          offsets.custom_stage_sss_name_by_slot, offsets.custom_stage_sss_icon_by_slot,
          offsets.custom_stage_sss_icon_color_by_slot, offsets.custom_stage_sss_icon_style_by_slot,
          offsets.custom_stage_sss_thumbnail_present_by_slot,
          offsets.custom_stage_sss_thumbnail_cmpr_by_slot,
          offsets.custom_stage_sss_page_count, offsets.custom_stage_sss_current_page,
          offsets.custom_stage_random_menu_page,
          offsets.custom_stage_meta_stage_index_by_sss_slot, offsets.custom_meta_bundle_buffer,
          offsets.custom_meta_bundle_size, offsets.custom_meta_selected_bundle_stage_index,
          offsets.custom_meta_bundle_ready, offsets.custom_meta_runtime_stage_active,
          offsets.custom_meta_runtime_stage_index, offsets.custom_meta_runtime_component_count,
          offsets.custom_meta_runtime_visual_count, offsets.custom_meta_runtime_line_count,
          offsets.custom_meta_runtime_motion_count, offsets.custom_meta_runtime_spawn_count,
          offsets.custom_meta_runtime_respawn_count,
          offsets.custom_meta_runtime_collision_installed,
          offsets.custom_meta_runtime_collision_vertex_count,
          offsets.custom_meta_runtime_collision_line_count,
          offsets.custom_meta_runtime_collision_joint_count,
          offsets.custom_meta_runtime_motion_frame,
          offsets.custom_meta_runtime_motion_applied_count,
          offsets.custom_meta_runtime_editable_count,
          offsets.custom_meta_runtime_registered_wrapper_count,
          offsets.custom_meta_runtime_clone_capacity,
          offsets.custom_meta_runtime_active_clone_count,
          offsets.custom_meta_runtime_visual_motion_valid,
          offsets.custom_meta_runtime_visual_motion_jobj,
          offsets.custom_meta_runtime_visual_motion_frame,
          offsets.custom_meta_runtime_visual_motion_x, offsets.custom_meta_runtime_visual_motion_y,
          offsets.custom_meta_runtime_line_package_index,
          offsets.custom_meta_runtime_line_component_index,
          offsets.custom_meta_runtime_line_clone_slot, offsets.custom_meta_runtime_line_joint_index,
          offsets.custom_meta_runtime_component_surface,
          offsets.custom_meta_runtime_component_surface_valid,
          offsets.custom_meta_runtime_clone_surface,
          offsets.custom_meta_runtime_clone_surface_valid,
          offsets.custom_meta_runtime_line_ledge_endpoints, offsets.stage_info,
          offsets.mp_lib_coll_data));
}

static std::optional<float> AgentCustomTractionForMaterial(u32 material)
{
  switch (material & 0xFF)
  {
  case 20:
    return 0.05f;
  case 21:
    return 0.10f;
  case 22:
    return 0.20f;
  case 23:
    return 0.35f;
  case 24:
    return 0.50f;
  case 25:
    return 0.70f;
  case 26:
    return 0.90f;
  case 27:
    return 1.00f;
  case 28:
    return 1.15f;
  case 29:
    return 1.30f;
  case 30:
    return 1.50f;
  case 31:
    return 1.75f;
  default:
    return std::nullopt;
  }
}

static std::optional<float> AgentCustomTractionForCode(u16 traction_code)
{
  switch (traction_code)
  {
  case 1:
    return 0.05f;
  case 2:
    return 0.10f;
  case 3:
    return 0.20f;
  case 4:
    return 0.35f;
  case 5:
    return 0.50f;
  case 6:
    return 0.70f;
  case 7:
    return 0.90f;
  case 8:
    return 1.00f;
  case 9:
    return 1.15f;
  case 10:
    return 1.30f;
  case 11:
    return 1.50f;
  case 12:
    return 1.75f;
  default:
    return std::nullopt;
  }
}

// Keep telemetry's read ceiling aligned with the compiler/linker's pack limit.
// The guest buffer is still sized to the selected pack, not this upper bound.
static constexpr u32 kAgentMetaStageBundleMaxSize = 0x200000;

struct AgentMetaStageLineTraction
{
  u16 component_index = 0xFFFF;
  u16 package_line_index = 0xFFFF;
  u16 clone_slot = 0xFFFF;
  u16 joint_index = 0xFFFF;
  u16 material = 0;
  u16 traction_code = 0;
  bool drop_through = false;
  bool left_ledge = false;
  bool right_ledge = false;
  bool techable = true;
  u8 ledge_endpoints = 0;
  std::optional<float> traction;
};

static u16 ParsePadButtons(const picojson::value& value)
{
  if (!value.is<picojson::array>())
    return 0;

  auto button_bit = [](const std::string& name) -> u16 {
    if (name == "A")
      return PAD_BUTTON_A;
    if (name == "B")
      return PAD_BUTTON_B;
    if (name == "X")
      return PAD_BUTTON_X;
    if (name == "Y")
      return PAD_BUTTON_Y;
    if (name == "Z")
      return PAD_TRIGGER_Z;
    if (name == "L")
      return PAD_TRIGGER_L;
    if (name == "R")
      return PAD_TRIGGER_R;
    if (name == "START")
      return PAD_BUTTON_START;
    if (name == "D_UP")
      return PAD_BUTTON_UP;
    if (name == "D_DOWN")
      return PAD_BUTTON_DOWN;
    if (name == "D_LEFT")
      return PAD_BUTTON_LEFT;
    if (name == "D_RIGHT")
      return PAD_BUTTON_RIGHT;
    return 0;
  };

  u16 buttons = 0;
  for (const auto& button_value : value.get<picojson::array>())
  {
    if (button_value.is<std::string>())
      buttons |= button_bit(button_value.get<std::string>());
  }
  return buttons;
}

static u8 FloatToPadAxis(double value)
{
  return static_cast<u8>(std::round(std::clamp(value * 255.0, 0.0, 255.0)));
}

static std::optional<Pad::FrameInputEntry> ParseFrameInputEntry(const picojson::value& value)
{
  if (!value.is<picojson::object>())
    return std::nullopt;

  const picojson::object& object = value.get<picojson::object>();
  const std::optional<u32> frame = JSONU32Field(object, "frame");
  const std::optional<u32> pad = JSONU32Field(object, "pad");
  if (!frame || !pad)
    return std::nullopt;

  Pad::FrameInputEntry entry = {};
  entry.frame = *frame;
  entry.pad = static_cast<u8>(*pad);
  entry.stickX = GCPadStatus::MAIN_STICK_CENTER_X;
  entry.stickY = GCPadStatus::MAIN_STICK_CENTER_Y;
  entry.substickX = GCPadStatus::C_STICK_CENTER_X;
  entry.substickY = GCPadStatus::C_STICK_CENTER_Y;

  if (const auto sx = FindJSONField(object, "sx"); sx && sx->is<double>())
    entry.stickX = FloatToPadAxis(sx->get<double>());
  if (const auto sy = FindJSONField(object, "sy"); sy && sy->is<double>())
    entry.stickY = FloatToPadAxis(sy->get<double>());
  if (const auto cx = FindJSONField(object, "cx"); cx && cx->is<double>())
    entry.substickX = FloatToPadAxis(cx->get<double>());
  if (const auto cy = FindJSONField(object, "cy"); cy && cy->is<double>())
    entry.substickY = FloatToPadAxis(cy->get<double>());
  if (const auto lt = FindJSONField(object, "lt"); lt && lt->is<double>())
    entry.triggerL = FloatToPadAxis(lt->get<double>());
  if (const auto rt = FindJSONField(object, "rt"); rt && rt->is<double>())
    entry.triggerR = FloatToPadAxis(rt->get<double>());
  if (const auto buttons = FindJSONField(object, "buttons"))
    entry.buttons = ParsePadButtons(*buttons);

  return entry;
}

static std::optional<ScriptedInputTrigger> ParseScriptedInputTrigger(const picojson::value& value)
{
  if (!value.is<picojson::object>())
    return std::nullopt;

  const picojson::object& object = value.get<picojson::object>();
  const std::string type = JSONStringField(object, "type").value_or("frame");

  ScriptedInputTrigger trigger;
  if (type == "frame")
  {
    const std::optional<u32> frame = JSONU32Field(object, "frame");
    if (!frame)
      return std::nullopt;
    trigger.type = ScriptedInputTrigger::Type::Frame;
    trigger.frame = *frame;
    return trigger;
  }

  if (type != "event")
    return std::nullopt;

  const std::optional<std::string> kind = JSONStringField(object, "kind");
  if (!kind)
    return std::nullopt;

  trigger.type = ScriptedInputTrigger::Type::Event;
  trigger.kind = *kind;
  trigger.after_frames = JSONU32Field(object, "after_frames").value_or(0);
  trigger.occurrence = std::max<u32>(1, JSONU32Field(object, "occurrence").value_or(1));

  const picojson::value* where_value = FindJSONField(object, "where");
  if (where_value)
  {
    if (!where_value->is<picojson::object>())
      return std::nullopt;
    const picojson::object& where = where_value->get<picojson::object>();
    trigger.scene_key = JSONStringField(where, "scene_key");
    trigger.menu_key = JSONStringField(where, "menu_key");
    trigger.major = JSONU32Field(where, "major");
    trigger.minor = JSONU32Field(where, "minor");
    if (!AgentU8FieldIsInRange(trigger.major) || !AgentU8FieldIsInRange(trigger.minor))
      return std::nullopt;
    trigger.custom_stage_dat_path = JSONStringField(where, "custom_stage_dat_path");
    trigger.stage_identity_latched = JSONBoolField(where, "stage_identity_latched");
    trigger.stage_select_load_id = JSONU32Field(where, "stage_select_load_id");
    trigger.internal_stage_id = JSONU32Field(where, "internal_stage_id");
    if (!AgentU8FieldIsInRange(trigger.stage_select_load_id) ||
        !AgentU8FieldIsInRange(trigger.internal_stage_id))
      return std::nullopt;
    trigger.stage_key = JSONStringField(where, "stage_key");
    trigger.slot_index = JSONIntField(where, "slot_index");
    trigger.custom_stage_sss_slot = JSONIntField(where, "custom_stage_sss_slot");
    trigger.motion_index = JSONIntField(where, "motion_index");
    trigger.line_id = JSONIntField(where, "line_id");
    trigger.ready = JSONBoolField(where, "ready");
    trigger.confirm = JSONIntField(where, "confirm");
    trigger.force = JSONIntField(where, "force");
    trigger.start = JSONIntField(where, "start");
    trigger.lockout = JSONIntField(where, "lockout");
  }

  return trigger;
}

static std::optional<ScriptedInputBatch> LoadScriptedInputBatch(const std::string& path)
{
  std::string contents;
  if (!File::ReadFileToString(path, contents))
    return std::nullopt;

  picojson::value root;
  const std::string error = picojson::parse(root, contents);
  if (!error.empty() || !root.is<picojson::object>())
    return std::nullopt;

  const picojson::object& object = root.get<picojson::object>();
  const std::string schema = JSONStringField(object, "schema").value_or("");
  if (!schema.empty() && schema != "melee.dolphin.inputs/v2")
    return std::nullopt;

  const picojson::value* entries_value = FindJSONField(object, "entries");
  const picojson::value* trigger_value = FindJSONField(object, "trigger");
  if (!entries_value || !entries_value->is<picojson::array>() || !trigger_value)
    return std::nullopt;

  const std::optional<ScriptedInputTrigger> trigger = ParseScriptedInputTrigger(*trigger_value);
  if (!trigger)
    return std::nullopt;

  ScriptedInputBatch batch;
  batch.batch_id = JSONStringField(object, "batch_id").value_or(path);
  batch.action_id = JSONStringField(object, "action_id").value_or("");
  batch.source_path = path;
  batch.trigger = *trigger;

  for (const picojson::value& entry_value : entries_value->get<picojson::array>())
  {
    const std::optional<Pad::FrameInputEntry> entry = ParseFrameInputEntry(entry_value);
    if (entry)
      batch.entries.push_back(*entry);
  }

  if (batch.entries.empty())
    return std::nullopt;
  return batch;
}

static std::vector<Pad::FrameInputEntry> ParseLegacyFrameInputEntries(const std::string& path)
{
  std::string contents;
  if (!File::ReadFileToString(path, contents))
    return {};

  picojson::value root;
  const std::string error = picojson::parse(root, contents);
  if (!error.empty() || !root.is<picojson::array>())
    return {};

  std::vector<Pad::FrameInputEntry> entries;
  for (const picojson::value& value : root.get<picojson::array>())
  {
    const std::optional<Pad::FrameInputEntry> entry = ParseFrameInputEntry(value);
    if (entry)
      entries.push_back(*entry);
  }
  return entries;
}

static std::optional<DeferredFrameTrigger> LoadDeferredFrameTrigger(
    const std::string& control_path, const std::string& default_payload)
{
  if (!File::Exists(control_path))
    return std::nullopt;

  std::string contents;
  {
    File::IOFile file(control_path, "r");
    if (file)
    {
      const auto size = file.GetSize();
      if (size > 0)
      {
        contents.resize(size);
        file.ReadBytes(contents.data(), size);
      }
    }
  }
  File::Delete(control_path);

  contents = TrimASCIIWhitespace(std::move(contents));
  if (contents.empty())
    return std::nullopt;

  const size_t split = contents.find_first_of(" \t\r\n");
  const std::string frame_text = split == std::string::npos ? contents : contents.substr(0, split);

  u32 target_frame = 0;
  if (!TryParse(frame_text, &target_frame))
    return std::nullopt;

  std::string payload = split == std::string::npos ? std::string{} : contents.substr(split + 1);
  payload = TrimASCIIWhitespace(std::move(payload));
  if (payload.empty())
    payload = default_payload;

  return DeferredFrameTrigger{target_frame, std::move(payload)};
}

static std::optional<DeferredSceneTrigger> LoadDeferredSceneTrigger(
    const std::string& control_path, const std::string& default_payload)
{
  if (!File::Exists(control_path))
    return std::nullopt;

  std::string contents;
  {
    File::IOFile file(control_path, "r");
    if (file)
    {
      const auto size = file.GetSize();
      if (size > 0)
      {
        contents.resize(size);
        file.ReadBytes(contents.data(), size);
      }
    }
  }
  File::Delete(control_path);

  contents = TrimASCIIWhitespace(std::move(contents));
  if (contents.empty())
    return std::nullopt;

  std::istringstream stream(contents);
  std::string major_text;
  std::string minor_text;
  if (!(stream >> major_text >> minor_text))
    return std::nullopt;

  const bool any_major = major_text == "*" || major_text == "x" || major_text == "X";
  const bool any_minor = minor_text == "*" || minor_text == "x" || minor_text == "X";

  unsigned int major = 0;
  unsigned int minor = 0;
  if (!any_major && !TryParse(major_text, &major))
    return std::nullopt;
  if (!any_minor && !TryParse(minor_text, &minor))
    return std::nullopt;
  if ((!any_major && major > 0xFF) || (!any_minor && minor > 0xFF))
    return std::nullopt;

  std::string payload;
  std::getline(stream, payload);
  payload = TrimASCIIWhitespace(std::move(payload));
  if (payload.empty())
    payload = default_payload;

  DeferredSceneTrigger trigger;
  trigger.major = static_cast<u8>(major);
  trigger.minor = static_cast<u8>(minor);
  trigger.any_major = any_major;
  trigger.any_minor = any_minor;
  trigger.payload = std::move(payload);
  return trigger;
}

static std::optional<DeferredVideoStartTrigger> LoadDeferredVideoStartTrigger(
    const std::string& control_path, const std::string& default_path)
{
  if (!File::Exists(control_path))
    return std::nullopt;

  std::string contents;
  {
    File::IOFile file(control_path, "r");
    if (file)
    {
      const auto size = file.GetSize();
      if (size > 0)
      {
        contents.resize(size);
        file.ReadBytes(contents.data(), size);
      }
    }
  }
  File::Delete(control_path);

  contents = TrimASCIIWhitespace(std::move(contents));
  if (contents.empty())
    return std::nullopt;

  std::istringstream stream(contents);
  std::string line;
  if (!std::getline(stream, line))
    return std::nullopt;

  line = TrimASCIIWhitespace(std::move(line));
  u32 target_frame = 0;
  if (!TryParse(line, &target_frame))
    return std::nullopt;

  std::string dump_path = default_path;
  if (std::getline(stream, line))
  {
    line = TrimASCIIWhitespace(std::move(line));
    if (!line.empty())
      dump_path = line;
  }

  std::string dump_format = "avi";
  if (std::getline(stream, line))
  {
    line = TrimASCIIWhitespace(std::move(line));
    if (!line.empty())
      dump_format = line;
  }

  bool dump_as_images = false;
  if (std::getline(stream, line))
  {
    line = TrimASCIIWhitespace(std::move(line));
    dump_as_images = line == "images";
  }

  return DeferredVideoStartTrigger{
      target_frame, std::move(dump_path), std::move(dump_format), dump_as_images};
}

static std::optional<DeferredReadyTriggerKind> ParseDeferredReadyTriggerKind(
    std::string_view kind_text)
{
  if (kind_text == "vs_css")
    return DeferredReadyTriggerKind::VsCSS;
  if (kind_text == "vs_sss")
    return DeferredReadyTriggerKind::VsSSS;
  if (kind_text == "training_css")
    return DeferredReadyTriggerKind::TrainingCSS;
  if (kind_text == "training_sss")
    return DeferredReadyTriggerKind::TrainingSSS;
  if (kind_text == "tournament_sss")
    return DeferredReadyTriggerKind::TournamentSSS;
  return std::nullopt;
}

static const char* DeferredReadyTriggerName(DeferredReadyTriggerKind kind)
{
  switch (kind)
  {
  case DeferredReadyTriggerKind::VsCSS:
    return "vs_css";
  case DeferredReadyTriggerKind::VsSSS:
    return "vs_sss";
  case DeferredReadyTriggerKind::TrainingCSS:
    return "training_css";
  case DeferredReadyTriggerKind::TrainingSSS:
    return "training_sss";
  case DeferredReadyTriggerKind::TournamentSSS:
    return "tournament_sss";
  }
  return "unknown";
}

static std::optional<DeferredReadyTrigger> LoadDeferredReadyTrigger(
    const std::string& control_path, const std::string& default_payload)
{
  if (!File::Exists(control_path))
    return std::nullopt;

  std::string contents;
  {
    File::IOFile file(control_path, "r");
    if (file)
    {
      const auto size = file.GetSize();
      if (size > 0)
      {
        contents.resize(size);
        file.ReadBytes(contents.data(), size);
      }
    }
  }
  File::Delete(control_path);

  contents = TrimASCIIWhitespace(std::move(contents));
  if (contents.empty())
    return std::nullopt;

  std::istringstream stream(contents);
  std::string kind_text;
  if (!(stream >> kind_text))
    return std::nullopt;

  const std::optional<DeferredReadyTriggerKind> kind = ParseDeferredReadyTriggerKind(kind_text);
  if (!kind)
    return std::nullopt;

  std::string payload;
  std::getline(stream, payload);
  payload = TrimASCIIWhitespace(std::move(payload));
  if (payload.empty())
    payload = default_payload;

  return DeferredReadyTrigger{*kind, std::move(payload)};
}

static const char* MajorSceneName(u8 major)
{
  static constexpr const char* names[] = {
      "MJ_TITLE",          "MJ_MENU",          "MJ_VS",             "MJ_CLASSIC",
      "MJ_ADVENTURE",      "MJ_ALLSTAR",       "MJ_DEBUG",          "MJ_DEBUG_SOUND_TEST",
      "MJ_HANYU_CSS",      "MJ_HANYU_SSS",     "MJ_CAMERA_MODE",    "MJ_TOY_GALLERY",
      "MJ_TOY_LOTTERY",    "MJ_TOY_COLLECTION","MJ_DEBUG_VS",       "MJ_TARGET_TEST",
      "MJ_SUPER_SUDDEN_DEATH_VS",              "MJ_INVISIBLE_VS",   "MJ_SLOMO_VS",
      "MJ_LIGHTNING_VS",   "MJ_CHALLENGER_APPROACH",                "MJ_CLASSIC_GOVER",
      "MJ_ADVENTURE_GOVER","MJ_ALLSTAR_GOVER", "MJ_OPENING_MV",     "MJ_DEBUG_CUTSCENE",
      "MJ_DEBUG_GOVER",    "MJ_TOURNAMENT",    "MJ_TRAINING",       "MJ_TINY_VS",
      "MJ_GIANT_VS",       "MJ_STAMINA_VS",    "MJ_HOME_RUN_CONTEST","MJ_10MAN_VS",
      "MJ_100MAN_VS",      "MJ_3MIN_VS",       "MJ_15MIN_VS",       "MJ_ENDLESS_VS",
      "MJ_CRUEL_VS",       "MJ_PROGRESSIVE_SCAN","MJ_BOOT",         "MJ_MEMCARD",
      "MJ_FIXED_CAMERA_VS","MJ_EVENT",         "MJ_SINGLE_BUTTON_VS","MJ_COUNT",
  };
  return major < std::size(names) ? names[major] : "MJ_UNKNOWN";
}

static const char* MinorSceneName(u8 minor)
{
  static constexpr const char* names[] = {
      "MN_TITLE",          "MN_MENU",          "MN_VS",             "MN_SUDDEN_DEATH",
      "MN_TRAINING_MODE",  "MN_RESULTS",       "MN_0x6",            "MN_DEBUG_MENU",
      "MN_CSS",            "MN_SSS",           "MN_0xA",            "MN_TOY_GALLERY",
      "MN_TOY_LOTTERY",    "MN_TOY_COLLECTION","MN_INTRO_NORMAL",   "MN_REGEND_TOYFALL",
      "MN_REGEND_CONGRATS","MN_CUTSCENE_LUIGI","MN_CUTSCENE_BRINSTAR","MN_CUTSCENE_EXPLOSION",
      "MN_CUTSCENE_3KIRBYS","MN_CUTSCENE_GIANTKIRBY","MN_CUTSCENE_STARFOX","MN_CUTSCENE_FZERO",
      "MN_CUTSCENE_METAL", "MN_CUTSCENE_BOWSERTOY","MN_CUTSCENE_GIGATRANSFORM","MN_CUTSCENE_GIGADEFEATED",
      "MN_MOVIE_OPENING",  "MN_MOVIE_END",     "MN_MOVIE_HOWTO",    "MN_MOVIE_OMAKE15",
      "MN_INTRO_EASY",     "MN_INTRO_ALLSTAR", "MN_GAMEOVER",       "MN_COMING_SOON",
      "MN_TOU_SETUP",      "MN_TOU_BRACKET",   "MN_TOU_ALT",        "MN_PRIZE_INTERFACE",
      "MN_PROG_SCAN",      "MN_APPROACH",      "MN_MEMCARD",        "MN_STAFFROLL",
      "MN_CAMERA_VS",      "MN_COUNT",
  };
  return minor < std::size(names) ? names[minor] : "MN_UNKNOWN";
}

static const char* SceneKey(u8 major, u8 minor)
{
  switch (major)
  {
  case 0x00:
    return minor == 0x00 ? "title" : nullptr;
  case 0x01:
    return minor == 0x00 ? "menu" : nullptr;
  case 0x02:
    if (minor == 0x00)
      return "vs_css";
    if (minor == 0x01)
      return "vs_sss";
    if (minor == 0x02)
      return "vs_match";
    return nullptr;
  case 0x1B:
    if (minor == 0x03)
      return "tournament_sss";
    if (minor == 0x04)
      return "tournament_match";
    return nullptr;
  case 0x1C:
    if (minor == 0x00)
      return "training_css";
    if (minor == 0x01)
      return "training_sss";
    if (minor == 0x02)
      return "training_match";
    return nullptr;
  default:
    return nullptr;
  }
}

static const char* MainMenuKindKey(u8 menu_kind)
{
  switch (menu_kind)
  {
  case 0:
    return "main";
  case 1:
    return "1p";
  case 2:
    return "vs";
  case 3:
    return "trophy";
  case 4:
    return "settings";
  case 5:
    return "data";
  case 6:
    return "regular_match";
  case 7:
    return "event_match";
  case 9:
    return "stadium";
  case 12:
    return "special_melee";
  case 13:
    return "rules";
  case 18:
    return "name_entry";
  default:
    return nullptr;
  }
}

static const char* MainMenuMenuKey(u8 menu_kind)
{
  switch (menu_kind)
  {
  case 0:
    return "title_main";
  case 1:
    return "title_1p";
  case 2:
    return "title_vs";
  case 3:
    return "title_trophy";
  case 4:
    return "title_settings";
  case 5:
    return "title_data";
  case 6:
    return "title_regular_match";
  case 7:
    return "title_event_match";
  case 9:
    return "title_stadium";
  case 12:
    return "title_special_melee";
  case 13:
    return "title_rules";
  case 18:
    return "name_entry";
  default:
    return nullptr;
  }
}

static const char* MainMenuSelectionKey(u8 menu_kind, u16 selection)
{
  switch (menu_kind)
  {
  case 0:
    switch (selection)
    {
    case 0:
      return "1p";
    case 1:
      return "vs";
    case 2:
      return "trophy";
    case 3:
      return "settings";
    case 4:
      return "data";
    default:
      return nullptr;
    }
  case 1:
    switch (selection)
    {
    case 0:
      return "regular_match";
    case 1:
      return "event_match";
    case 2:
      return "hidden";
    case 3:
      return "stadium";
    case 4:
      return "training";
    default:
      return nullptr;
    }
  case 2:
    switch (selection)
    {
    case 0:
      return "melee";
    case 1:
      return "tournament";
    case 2:
      return "special_melee";
    case 3:
      return "rules";
    case 4:
      return "name_entry";
    default:
      return nullptr;
    }
  case 9:
    switch (selection)
    {
    case 0:
      return "target_test";
    case 1:
      return "home_run_contest";
    case 2:
      return "multi_man_melee";
    default:
      return nullptr;
    }
  default:
    return nullptr;
  }
}

static bool IsCharacterSelectSceneKey(std::string_view scene_key)
{
  return scene_key == "vs_css" || scene_key == "training_css";
}

static const char* CharacterSelectMenuKey(const char* scene_key, u8 match_type)
{
  if (scene_key != nullptr && IsCharacterSelectSceneKey(scene_key))
    return scene_key;
  if (match_type == 0x17)
    return "training_css";
  return nullptr;
}

static bool IsMatchSceneKey(std::string_view scene_key)
{
  return scene_key == "vs_match" || scene_key == "training_match" ||
         scene_key == "tournament_match";
}

static const char* MenuTransitionState(bool has_menu_ptr, bool scene_pending, bool ready,
                                       u32 blocker_count)
{
  if (!has_menu_ptr)
    return "inactive";
  if (scene_pending)
    return "loading";
  if (ready)
    return "interactive";
  if (blocker_count != 0)
    return "locked";
  return "opening";
}

static const char* InternalStageIDKey(u8 stage_id)
{
  switch (stage_id)
  {
  case 0x02:
    return "princess_peachs_castle";
  case 0x03:
    return "rainbow_cruise";
  case 0x04:
    return "kongo_jungle";
  case 0x05:
    return "jungle_japes";
  case 0x06:
    return "great_bay";
  case 0x07:
    return "hyrule_temple";
  case 0x08:
    return "brinstar";
  case 0x09:
    return "brinstar_depths";
  case 0x24:
    return "battlefield";
  case 0x25:
    return "final_destination";
  case 0x0A:
    return "yoshis_story";
  case 0x0B:
    return "yoshis_island";
  case 0x0C:
    return "fountain_of_dreams";
  case 0x0D:
    return "green_greens";
  case 0x0E:
    return "corneria";
  case 0x0F:
    return "venom";
  case 0x10:
    return "pokemon_stadium";
  case 0x11:
    return "poke_floats";
  case 0x12:
    return "mute_city";
  case 0x13:
    return "big_blue";
  case 0x14:
    return "onett";
  case 0x15:
    return "fourside";
  case 0x16:
    return "icicle_mountain";
  case 0x18:
    return "mushroom_kingdom";
  case 0x19:
    return "mushroom_kingdom_ii";
  case 0x1B:
    return "flat_zone";
  case 0x1C:
    return "dream_land";
  case 0x1D:
    return "yoshis_island_64";
  case 0x1E:
    return "kongo_jungle_64";
  default:
    return nullptr;
  }
}

static const char* InternalStageIDName(u8 stage_id)
{
  switch (stage_id)
  {
  case 0x02:
    return "Princess Peach's Castle";
  case 0x03:
    return "Rainbow Cruise";
  case 0x04:
    return "Kongo Jungle";
  case 0x05:
    return "Jungle Japes";
  case 0x06:
    return "Great Bay";
  case 0x07:
    return "Hyrule Temple";
  case 0x08:
    return "Brinstar";
  case 0x09:
    return "Brinstar Depths";
  case 0x24:
    return "Battlefield";
  case 0x25:
    return "Final Destination";
  case 0x0A:
    return "Yoshi's Story";
  case 0x0B:
    return "Yoshi's Island";
  case 0x0C:
    return "Fountain of Dreams";
  case 0x0D:
    return "Green Greens";
  case 0x0E:
    return "Corneria";
  case 0x0F:
    return "Venom";
  case 0x10:
    return "Pokemon Stadium";
  case 0x11:
    return "Poke Floats";
  case 0x12:
    return "Mute City";
  case 0x13:
    return "Big Blue";
  case 0x14:
    return "Onett";
  case 0x15:
    return "Fourside";
  case 0x16:
    return "Icicle Mountain";
  case 0x18:
    return "Mushroom Kingdom";
  case 0x19:
    return "Mushroom Kingdom II";
  case 0x1B:
    return "Flat Zone";
  case 0x1C:
    return "Dream Land";
  case 0x1D:
    return "Yoshi's Island 64";
  case 0x1E:
    return "Kongo Jungle 64";
  default:
    return nullptr;
  }
}

static const char* StageSelectSlotKind(u8 slot_index)
{
  if (slot_index <= 28)
    return "stage";
  if (slot_index == 29)
    return "random";
  if (slot_index == 30)
    return "none";
  return "unknown";
}

static std::optional<u8> StageSelectLoadIDToInternalStageID(u8 load_id)
{
  static constexpr u8 kStageSelectLoadIDToInternalStageID[] = {
      0,  1,  12, 16, 2, 4, 8, 14, 10, 20, 18, 3, 5, 6,  7,  9, 11,
      13, 21, 24, 25, 26, 15, 17, 19, 22, 22, 27, 28, 29, 30, 36, 37,
  };
  if (load_id >= std::size(kStageSelectLoadIDToInternalStageID))
    return std::nullopt;
  return kStageSelectLoadIDToInternalStageID[load_id];
}

static const char* CSSMatchTypeKey(u8 match_type)
{
  switch (match_type)
  {
  case 0x00:
    return "vs_melee";
  case 0x01:
    return "vs_camera";
  case 0x02:
    return "vs_stamina";
  case 0x03:
    return "vs_sudden_death";
  case 0x04:
    return "vs_giant";
  case 0x05:
    return "vs_tiny";
  case 0x06:
    return "vs_invisible";
  case 0x07:
    return "vs_fixed_camera";
  case 0x08:
    return "vs_single_button";
  case 0x09:
    return "vs_lightning";
  case 0x0A:
    return "vs_slowmo";
  case 0x0B:
    return "classic";
  case 0x0C:
    return "adventure";
  case 0x0D:
    return "all_star";
  case 0x0E:
    return "event_match";
  case 0x0F:
    return "target_test";
  case 0x10:
    return "home_run_contest";
  case 0x11:
    return "multiman_10";
  case 0x12:
    return "multiman_100";
  case 0x13:
    return "multiman_3_min";
  case 0x14:
    return "multiman_15_min";
  case 0x15:
    return "multiman_endless";
  case 0x16:
    return "multiman_cruel";
  case 0x17:
    return "training_mode";
  default:
    return nullptr;
  }
}

static const char* PlayerSlotTypeKey(u8 slot_type)
{
  switch (slot_type)
  {
  case 0:
    return "human";
  case 1:
    return "cpu";
  case 2:
    return "demo";
  case 3:
    return "closed";
  case 4:
    return "boss";
  default:
    return nullptr;
  }
}

static const char* CharacterKindKey(s8 character_kind)
{
  switch (character_kind)
  {
  case 0x00:
    return "captain_falcon";
  case 0x01:
    return "donkey_kong";
  case 0x02:
    return "fox";
  case 0x03:
    return "mr_game_and_watch";
  case 0x04:
    return "kirby";
  case 0x05:
    return "bowser";
  case 0x06:
    return "link";
  case 0x07:
    return "luigi";
  case 0x08:
    return "mario";
  case 0x09:
    return "marth";
  case 0x0A:
    return "mewtwo";
  case 0x0B:
    return "ness";
  case 0x0C:
    return "peach";
  case 0x0D:
    return "pikachu";
  case 0x0E:
    return "ice_climbers";
  case 0x0F:
    return "jigglypuff";
  case 0x10:
    return "samus";
  case 0x11:
    return "yoshi";
  case 0x12:
    return "zelda";
  case 0x13:
    return "sheik";
  case 0x14:
    return "falco";
  case 0x15:
    return "young_link";
  case 0x16:
    return "dr_mario";
  case 0x17:
    return "roy";
  case 0x18:
    return "pichu";
  case 0x19:
    return "ganondorf";
  default:
    return nullptr;
  }
}

static const char* CharacterKindName(s8 character_kind)
{
  switch (character_kind)
  {
  case 0x00:
    return "Captain Falcon";
  case 0x01:
    return "Donkey Kong";
  case 0x02:
    return "Fox";
  case 0x03:
    return "Mr. Game & Watch";
  case 0x04:
    return "Kirby";
  case 0x05:
    return "Bowser";
  case 0x06:
    return "Link";
  case 0x07:
    return "Luigi";
  case 0x08:
    return "Mario";
  case 0x09:
    return "Marth";
  case 0x0A:
    return "Mewtwo";
  case 0x0B:
    return "Ness";
  case 0x0C:
    return "Peach";
  case 0x0D:
    return "Pikachu";
  case 0x0E:
    return "Ice Climbers";
  case 0x0F:
    return "Jigglypuff";
  case 0x10:
    return "Samus";
  case 0x11:
    return "Yoshi";
  case 0x12:
    return "Zelda";
  case 0x13:
    return "Sheik";
  case 0x14:
    return "Falco";
  case 0x15:
    return "Young Link";
  case 0x16:
    return "Dr. Mario";
  case 0x17:
    return "Roy";
  case 0x18:
    return "Pichu";
  case 0x19:
    return "Ganondorf";
  default:
    return nullptr;
  }
}

static const char* CSSCursorStateKey(u8 cursor_state)
{
  switch (cursor_state)
  {
  case 0:
    return "off_roster";
  case 1:
    return "holding";
  case 2:
    return "roster";
  case 3:
    return "hidden";
  default:
    return nullptr;
  }
}

static const char* CSSCursorGrabKind(u8 grab_raw)
{
  if (grab_raw <= 3)
    return "door";
  if (grab_raw <= 7)
    return "cpu_slider";
  if (grab_raw <= 11)
    return "handicap_slider";
  return nullptr;
}

static std::optional<u8> CSSCursorGrabPort(u8 grab_raw)
{
  if (grab_raw <= 11)
    return static_cast<u8>((grab_raw % 4) + 1);
  return std::nullopt;
}

static const char* CSSTagStateKey(u8 tag_state)
{
  switch (tag_state)
  {
  case 0:
    return "closed";
  case 1:
    return "opening_start";
  case 2:
    return "opening";
  case 3:
    return "interactive";
  case 4:
    return "closing_start";
  case 5:
    return "closing";
  default:
    return nullptr;
  }
}

static std::optional<std::pair<u8, u8>> ParseSceneKeyToMajorMinor(std::string_view scene_key)
{
  if (scene_key == "title")
    return std::pair<u8, u8>{0x00, 0x00};
  if (scene_key == "menu")
    return std::pair<u8, u8>{0x01, 0x00};
  if (scene_key == "vs_css")
    return std::pair<u8, u8>{0x02, 0x00};
  if (scene_key == "vs_sss")
    return std::pair<u8, u8>{0x02, 0x01};
  if (scene_key == "vs_match")
    return std::pair<u8, u8>{0x02, 0x02};
  if (scene_key == "tournament_sss")
    return std::pair<u8, u8>{0x1B, 0x03};
  if (scene_key == "tournament_match")
    return std::pair<u8, u8>{0x1B, 0x04};
  if (scene_key == "training_css")
    return std::pair<u8, u8>{0x1C, 0x00};
  if (scene_key == "training_sss")
    return std::pair<u8, u8>{0x1C, 0x01};
  if (scene_key == "training_match")
    return std::pair<u8, u8>{0x1C, 0x02};
  return std::nullopt;
}

static std::string DefaultVideoDumpPath(bool dump_as_images, std::string_view dump_format)
{
  if (dump_as_images)
    return GetAgentControlPath("video");
  const std::string format = dump_format.empty() ? "avi" : std::string(dump_format);
  return GetAgentControlPath(fmt::format("video.{}", format));
}

static bool AgentQueuedTriggerAllowed(AgentQueuedActionKind action_kind,
                                      AgentQueuedTriggerKind trigger_kind)
{
  switch (action_kind)
  {
  case AgentQueuedActionKind::FighterTeleport:
  case AgentQueuedActionKind::GuestWrite:
  case AgentQueuedActionKind::Screenshot:
  case AgentQueuedActionKind::Savestate:
  case AgentQueuedActionKind::Stop:
  case AgentQueuedActionKind::VideoStart:
  case AgentQueuedActionKind::VideoStop:
    return true;
  case AgentQueuedActionKind::LoadState:
    return trigger_kind == AgentQueuedTriggerKind::Immediate ||
           trigger_kind == AgentQueuedTriggerKind::Frame;
  }
  return false;
}

static std::optional<std::vector<AgentGuestWriteOperation>> ParseAgentGuestWriteOperations(
    const picojson::object& object)
{
  std::vector<AgentGuestWriteOperation> writes;

  const auto parse_write_object = [&](const picojson::object& write_object) -> bool {
    const std::optional<u32> address = JSONU32Field(write_object, "address");
    const std::optional<u64> value = JSONU64Field(write_object, "value");
    const u32 size = JSONU32Field(write_object, "size").value_or(4);
    if (!address || !value)
      return false;
    if (size != 1 && size != 4)
      return false;
    writes.push_back({*address, size, *value});
    return true;
  };

  if (const picojson::value* writes_value = FindJSONField(object, "writes"))
  {
    if (!writes_value->is<picojson::array>())
      return std::nullopt;
    for (const picojson::value& write_value : writes_value->get<picojson::array>())
    {
      if (!write_value.is<picojson::object>() || !parse_write_object(write_value.get<picojson::object>()))
        return std::nullopt;
    }
  }
  else if (!parse_write_object(object))
  {
    return std::nullopt;
  }

  if (writes.empty())
    return std::nullopt;
  return writes;
}

static std::optional<AgentQueuedTrigger> ParseAgentQueuedTrigger(const picojson::object& object)
{
  AgentQueuedTrigger trigger;

  const picojson::value* trigger_value = FindJSONField(object, "trigger");
  if (!trigger_value)
  {
    if (const std::optional<u32> frame = JSONU32Field(object, "frame"))
    {
      trigger.kind = AgentQueuedTriggerKind::Frame;
      trigger.target_frame = *frame;
    }
    return trigger;
  }
  if (!trigger_value->is<picojson::object>())
    return std::nullopt;

  const picojson::object& trigger_object = trigger_value->get<picojson::object>();
  const std::string type = JSONStringField(trigger_object, "type").value_or("now");

  if (type == "now" || type == "immediate")
    return trigger;

  if (type == "frame")
  {
    const std::optional<u32> frame = JSONU32Field(trigger_object, "frame");
    if (!frame)
      return std::nullopt;
    trigger.kind = AgentQueuedTriggerKind::Frame;
    trigger.target_frame = *frame;
    return trigger;
  }

  if (type == "scene")
  {
    AgentQueuedSceneMatch scene_match;
    scene_match.any_major = JSONBoolField(trigger_object, "any_major").value_or(false);
    scene_match.any_minor = JSONBoolField(trigger_object, "any_minor").value_or(false);
    if (const std::optional<std::string> scene_key = JSONStringField(trigger_object, "scene_key"))
    {
      const std::optional<std::pair<u8, u8>> parsed = ParseSceneKeyToMajorMinor(*scene_key);
      if (!parsed)
        return std::nullopt;
      scene_match.major = parsed->first;
      scene_match.minor = parsed->second;
    }
    else
    {
      const std::optional<u32> major = JSONU32Field(trigger_object, "major");
      const std::optional<u32> minor = JSONU32Field(trigger_object, "minor");
      if (!major && !scene_match.any_major)
        return std::nullopt;
      if (!minor && !scene_match.any_minor)
        return std::nullopt;
      if (!AgentU8FieldIsInRange(major) || !AgentU8FieldIsInRange(minor))
        return std::nullopt;
      scene_match.major = static_cast<u8>(major.value_or(0));
      scene_match.minor = static_cast<u8>(minor.value_or(0));
    }
    trigger.kind = AgentQueuedTriggerKind::Scene;
    trigger.scene = scene_match;
    trigger.after_frames = JSONU32Field(trigger_object, "after_frames").value_or(0);
    trigger.occurrence = std::max<u32>(1, JSONU32Field(trigger_object, "occurrence").value_or(1));
    return trigger;
  }

  if (type == "ready")
  {
    std::optional<std::string> menu_key = JSONStringField(trigger_object, "menu_key");
    if (!menu_key)
      menu_key = JSONStringField(trigger_object, "kind");
    if (!menu_key)
      return std::nullopt;

    const std::optional<DeferredReadyTriggerKind> ready_kind =
        ParseDeferredReadyTriggerKind(*menu_key);
    if (!ready_kind)
      return std::nullopt;

    trigger.kind = AgentQueuedTriggerKind::Ready;
    trigger.ready_kind = *ready_kind;
    trigger.after_frames = JSONU32Field(trigger_object, "after_frames").value_or(0);
    trigger.occurrence = std::max<u32>(1, JSONU32Field(trigger_object, "occurrence").value_or(1));
    return trigger;
  }

  if (type == "event")
  {
    const std::optional<std::string> event_kind = JSONStringField(trigger_object, "kind");
    if (!event_kind)
      return std::nullopt;
    trigger.kind = AgentQueuedTriggerKind::Event;
    trigger.event_kind = *event_kind;
    if (const picojson::value* where_value = FindJSONField(trigger_object, "where"))
    {
      if (!where_value->is<picojson::object>())
        return std::nullopt;
      const picojson::object& where = where_value->get<picojson::object>();
      trigger.scene_key = JSONStringField(where, "scene_key");
      trigger.menu_key = JSONStringField(where, "menu_key");
      trigger.major = JSONU32Field(where, "major");
      trigger.minor = JSONU32Field(where, "minor");
      if (!AgentU8FieldIsInRange(trigger.major) || !AgentU8FieldIsInRange(trigger.minor))
        return std::nullopt;
      trigger.custom_stage_dat_path = JSONStringField(where, "custom_stage_dat_path");
      trigger.stage_identity_latched = JSONBoolField(where, "stage_identity_latched");
      trigger.stage_select_load_id = JSONU32Field(where, "stage_select_load_id");
      trigger.internal_stage_id = JSONU32Field(where, "internal_stage_id");
      if (!AgentU8FieldIsInRange(trigger.stage_select_load_id) ||
          !AgentU8FieldIsInRange(trigger.internal_stage_id))
        return std::nullopt;
      trigger.stage_key = JSONStringField(where, "stage_key");
      trigger.slot_index = JSONIntField(where, "slot_index");
      trigger.custom_stage_sss_slot = JSONIntField(where, "custom_stage_sss_slot");
      trigger.motion_index = JSONIntField(where, "motion_index");
      trigger.line_id = JSONIntField(where, "line_id");
      trigger.ready = JSONBoolField(where, "ready");
      trigger.confirm = JSONIntField(where, "confirm");
      trigger.force = JSONIntField(where, "force");
      trigger.start = JSONIntField(where, "start");
      trigger.lockout = JSONIntField(where, "lockout");
    }
    trigger.after_frames = JSONU32Field(trigger_object, "after_frames").value_or(0);
    trigger.occurrence = std::max<u32>(1, JSONU32Field(trigger_object, "occurrence").value_or(1));
    return trigger;
  }

  return std::nullopt;
}

static std::optional<AgentQueuedAction> LoadQueuedActionRequest(const std::string& path)
{
  std::string contents;
  if (!File::ReadFileToString(path, contents))
    return std::nullopt;

  picojson::value root;
  const std::string error = picojson::parse(root, contents);
  if (!error.empty() || !root.is<picojson::object>())
    return std::nullopt;

  const picojson::object& object = root.get<picojson::object>();
  const std::string schema = JSONStringField(object, "schema").value_or("");
  if (!schema.empty() && schema != "melee.dolphin.action/v1")
    return std::nullopt;

  const std::optional<std::string> kind_text = JSONStringField(object, "kind");
  if (!kind_text)
    return std::nullopt;

  AgentQueuedAction action;
  action.action_id = JSONStringField(object, "action_id").value_or(path);
  action.source_path = path;
  action.sequence =
      JSONU64Field(object, "sequence")
          .value_or(s_agent_action_sequence.fetch_add(1, std::memory_order_relaxed) + 1);

  if (*kind_text == "fighter_teleport")
  {
    action.kind = AgentQueuedActionKind::FighterTeleport;
    const u32 port = JSONU32Field(object, "port").value_or(1);
    const std::optional<float> x = JSONFloatField(object, "x");
    const std::optional<float> y = JSONFloatField(object, "y");
    const float z = JSONFloatField(object, "z").value_or(0.0f);
    if (port < 1 || port > 4 || !x || !y)
      return std::nullopt;
    action.fighter_teleport.port = port;
    action.fighter_teleport.x = *x;
    action.fighter_teleport.y = *y;
    action.fighter_teleport.z = z;
    action.fighter_teleport.clear_velocity = JSONBoolField(object, "clear_velocity").value_or(true);
    action.fighter_teleport.set_air = JSONBoolField(object, "set_air").value_or(true);
    action.fighter_teleport.platform_motion_index =
        JSONIntField(object, "platform_motion_index");
    if (action.fighter_teleport.platform_motion_index &&
        (*action.fighter_teleport.platform_motion_index < 0 ||
         *action.fighter_teleport.platform_motion_index >=
             static_cast<int>(kAgentMaxStagePlatformSnapshots)))
    {
      return std::nullopt;
    }
    action.fighter_teleport.platform_line_id = JSONIntField(object, "platform_line_id");
    if (action.fighter_teleport.platform_line_id &&
        (*action.fighter_teleport.platform_line_id < 0 ||
         *action.fighter_teleport.platform_line_id >=
             static_cast<int>(kAgentMetaStageMaxCollisionLines)))
    {
      return std::nullopt;
    }
    if (action.fighter_teleport.platform_motion_index && action.fighter_teleport.platform_line_id)
    {
      return std::nullopt;
    }
    action.fighter_teleport.platform_x_offset =
        JSONFloatField(object, "platform_x_offset").value_or(0.0f);
    action.fighter_teleport.platform_y_offset =
        JSONFloatField(object, "platform_y_offset").value_or(0.0f);
  }
  else if (*kind_text == "guest_write")
  {
    action.kind = AgentQueuedActionKind::GuestWrite;
    const auto writes = ParseAgentGuestWriteOperations(object);
    if (!writes)
      return std::nullopt;
    action.guest_writes = *writes;
  }
  else if (*kind_text == "screenshot")
  {
    action.kind = AgentQueuedActionKind::Screenshot;
    action.path = JSONStringField(object, "path").value_or(GetAgentControlPath("screen.png"));
  }
  else if (*kind_text == "savestate")
  {
    action.kind = AgentQueuedActionKind::Savestate;
    action.path = JSONStringField(object, "path").value_or(GetAgentControlPath("state.sav"));
  }
  else if (*kind_text == "load_state")
  {
    action.kind = AgentQueuedActionKind::LoadState;
    action.path = JSONStringField(object, "path").value_or(GetAgentControlPath("state.sav"));
  }
  else if (*kind_text == "stop")
  {
    action.kind = AgentQueuedActionKind::Stop;
  }
  else if (*kind_text == "video_start")
  {
    action.kind = AgentQueuedActionKind::VideoStart;
    action.format = JSONStringField(object, "format").value_or("avi");
    action.dump_as_images = JSONBoolField(object, "frames_as_images")
                                .value_or(JSONStringField(object, "mode").value_or("") == "images");
    action.path = JSONStringField(object, "path")
                      .value_or(DefaultVideoDumpPath(action.dump_as_images, action.format));
  }
  else if (*kind_text == "video_stop")
  {
    action.kind = AgentQueuedActionKind::VideoStop;
  }
  else
  {
    return std::nullopt;
  }

  std::optional<AgentQueuedTrigger> trigger;
  if (FindJSONField(object, "trigger"))
  {
    trigger = ParseAgentQueuedTrigger(object);
  }
  else if (const std::optional<u32> frame = JSONU32Field(object, "frame"))
  {
    AgentQueuedTrigger frame_trigger;
    frame_trigger.kind = AgentQueuedTriggerKind::Frame;
    frame_trigger.target_frame = *frame;
    trigger = frame_trigger;
  }
  else
  {
    trigger = AgentQueuedTrigger{};
  }

  if (!trigger || !AgentQueuedTriggerAllowed(action.kind, trigger->kind))
    return std::nullopt;

  action.trigger = *trigger;
  return action;
}

static std::optional<std::string> ReadOptionalActionPathPayload(const std::string& control_path,
                                                                const std::string& default_path)
{
  if (!File::Exists(control_path))
    return std::nullopt;

  std::string contents;
  {
    File::IOFile file(control_path, "r");
    if (file)
    {
      const auto size = file.GetSize();
      if (size > 0)
      {
        contents.resize(size);
        file.ReadBytes(contents.data(), size);
      }
    }
  }
  File::Delete(control_path);

  contents = TrimASCIIWhitespace(std::move(contents));
  if (contents.empty())
    return default_path;
  return contents;
}

static std::optional<AgentQueuedAction> ReadImmediateVideoStartAction(const std::string& control_path)
{
  if (!File::Exists(control_path))
    return std::nullopt;

  std::string contents;
  {
    File::IOFile file(control_path, "r");
    if (file)
    {
      const auto size = file.GetSize();
      if (size > 0)
      {
        contents.resize(size);
        file.ReadBytes(contents.data(), size);
      }
    }
  }
  File::Delete(control_path);

  std::istringstream stream(contents);
  std::string line;
  std::string dump_path = GetAgentControlPath("video");
  std::string dump_format = "avi";
  bool dump_as_images = false;

  if (std::getline(stream, line))
  {
    line = TrimASCIIWhitespace(std::move(line));
    if (!line.empty())
      dump_path = line;
  }
  if (std::getline(stream, line))
  {
    line = TrimASCIIWhitespace(std::move(line));
    if (!line.empty())
      dump_format = line;
  }
  if (std::getline(stream, line))
  {
    line = TrimASCIIWhitespace(std::move(line));
    dump_as_images = line == "images";
  }
  if (dump_path.empty())
    dump_path = DefaultVideoDumpPath(dump_as_images, dump_format);

  AgentQueuedAction action;
  action.kind = AgentQueuedActionKind::VideoStart;
  action.action_id = control_path;
  action.source_path = control_path;
  action.sequence = s_agent_action_sequence.fetch_add(1, std::memory_order_relaxed) + 1;
  action.path = std::move(dump_path);
  action.format = std::move(dump_format);
  action.dump_as_images = dump_as_images;
  return action;
}

static std::tuple<int, u32, u64, std::string_view> AgentQueuedActionSortKey(
    const AgentQueuedAction& action)
{
  const int trigger_rank = static_cast<int>(action.trigger.kind);
  const u32 target_frame =
      action.trigger.kind == AgentQueuedTriggerKind::Frame ? action.trigger.target_frame : 0;
  const std::string_view action_key =
      action.action_id.empty() ? std::string_view(action.source_path) : std::string_view(action.action_id);
  return {trigger_rank, target_frame, action.sequence, action_key};
}

static void SortAgentQueuedActionQueue(std::vector<AgentQueuedAction>& queue)
{
  std::stable_sort(queue.begin(), queue.end(),
                   [](const AgentQueuedAction& lhs, const AgentQueuedAction& rhs) {
                     return AgentQueuedActionSortKey(lhs) < AgentQueuedActionSortKey(rhs);
                   });
}

static void EnqueueAgentQueuedAction(AgentActionQueues& queues, AgentQueuedAction action)
{
  switch (action.kind)
  {
  case AgentQueuedActionKind::FighterTeleport:
    queues.fighter_teleports.push_back(std::move(action));
    SortAgentQueuedActionQueue(queues.fighter_teleports);
    break;
  case AgentQueuedActionKind::GuestWrite:
    queues.guest_writes.push_back(std::move(action));
    SortAgentQueuedActionQueue(queues.guest_writes);
    break;
  case AgentQueuedActionKind::Screenshot:
    queues.screenshots.push_back(std::move(action));
    SortAgentQueuedActionQueue(queues.screenshots);
    break;
  case AgentQueuedActionKind::Savestate:
    queues.savestates.push_back(std::move(action));
    SortAgentQueuedActionQueue(queues.savestates);
    break;
  case AgentQueuedActionKind::LoadState:
    queues.load_states.push_back(std::move(action));
    SortAgentQueuedActionQueue(queues.load_states);
    break;
  case AgentQueuedActionKind::Stop:
    queues.stops.push_back(std::move(action));
    SortAgentQueuedActionQueue(queues.stops);
    break;
  case AgentQueuedActionKind::VideoStart:
    queues.video_starts.push_back(std::move(action));
    SortAgentQueuedActionQueue(queues.video_starts);
    break;
  case AgentQueuedActionKind::VideoStop:
    queues.video_stops.push_back(std::move(action));
    SortAgentQueuedActionQueue(queues.video_stops);
    break;
  }
}

static void LoadQueuedAgentActions(AgentActionQueues& queues)
{
  for (const std::string& action_path : ListAgentControlJSONFiles("actions.d"))
  {
    const std::optional<AgentQueuedAction> action = LoadQueuedActionRequest(action_path);
    File::Delete(action_path, File::IfAbsentBehavior::NoConsoleWarning);
    if (!action)
      continue;
    EnqueueAgentQueuedAction(queues, *action);
  }

  if (const auto screenshot_request =
          FindAgentControlFile("/tmp/dolphin_screenshot", "screenshot_now"))
  {
    const bool legacy_request = *screenshot_request == "/tmp/dolphin_screenshot";
    const std::string default_path =
        legacy_request ? "/tmp/dolphin_screen.png" : GetAgentControlPath("screen.png");
    if (const std::optional<std::string> path =
            ReadOptionalActionPathPayload(*screenshot_request, default_path))
    {
      AgentQueuedAction action;
      action.kind = AgentQueuedActionKind::Screenshot;
      action.action_id = *screenshot_request;
      action.source_path = *screenshot_request;
      action.sequence = s_agent_action_sequence.fetch_add(1, std::memory_order_relaxed) + 1;
      action.path = *path;
      EnqueueAgentQueuedAction(queues, std::move(action));
    }
  }

  if (const auto screenshot_request =
          FindAgentControlFile("/tmp/dolphin_screenshot_at_frame", "screenshot_at_frame"))
  {
    if (const std::optional<DeferredFrameTrigger> trigger =
            LoadDeferredFrameTrigger(*screenshot_request, GetAgentControlPath("screen.png")))
    {
      AgentQueuedAction action;
      action.kind = AgentQueuedActionKind::Screenshot;
      action.action_id = *screenshot_request;
      action.source_path = *screenshot_request;
      action.sequence = s_agent_action_sequence.fetch_add(1, std::memory_order_relaxed) + 1;
      action.trigger.kind = AgentQueuedTriggerKind::Frame;
      action.trigger.target_frame = trigger->target_frame;
      action.path = trigger->payload;
      EnqueueAgentQueuedAction(queues, std::move(action));
    }
  }

  if (const auto save_state_request =
          FindAgentControlFile("/tmp/dolphin_save_state", "save_state_now"))
  {
    const bool legacy_request = *save_state_request == "/tmp/dolphin_save_state";
    const std::string default_path =
        legacy_request ? "/tmp/dolphin_state.sav" : GetAgentControlPath("state.sav");
    if (const std::optional<std::string> path =
            ReadOptionalActionPathPayload(*save_state_request, default_path))
    {
      AgentQueuedAction action;
      action.kind = AgentQueuedActionKind::Savestate;
      action.action_id = *save_state_request;
      action.source_path = *save_state_request;
      action.sequence = s_agent_action_sequence.fetch_add(1, std::memory_order_relaxed) + 1;
      action.path = *path;
      EnqueueAgentQueuedAction(queues, std::move(action));
    }
  }

  if (const auto save_state_request =
          FindAgentControlFile("/tmp/dolphin_save_state_at_frame", "save_state_at_frame"))
  {
    if (const std::optional<DeferredFrameTrigger> trigger =
            LoadDeferredFrameTrigger(*save_state_request, GetAgentControlPath("state.sav")))
    {
      AgentQueuedAction action;
      action.kind = AgentQueuedActionKind::Savestate;
      action.action_id = *save_state_request;
      action.source_path = *save_state_request;
      action.sequence = s_agent_action_sequence.fetch_add(1, std::memory_order_relaxed) + 1;
      action.trigger.kind = AgentQueuedTriggerKind::Frame;
      action.trigger.target_frame = trigger->target_frame;
      action.path = trigger->payload;
      EnqueueAgentQueuedAction(queues, std::move(action));
    }
  }

  if (const auto save_state_request =
          FindAgentControlFile("/tmp/dolphin_save_state_on_scene", "save_state_on_scene"))
  {
    if (const std::optional<DeferredSceneTrigger> trigger =
            LoadDeferredSceneTrigger(*save_state_request, GetAgentControlPath("scene.sav")))
    {
      AgentQueuedAction action;
      action.kind = AgentQueuedActionKind::Savestate;
      action.action_id = *save_state_request;
      action.source_path = *save_state_request;
      action.sequence = s_agent_action_sequence.fetch_add(1, std::memory_order_relaxed) + 1;
      action.trigger.kind = AgentQueuedTriggerKind::Scene;
      action.trigger.scene =
          AgentQueuedSceneMatch{trigger->major, trigger->minor, trigger->any_major,
                                trigger->any_minor};
      action.path = trigger->payload;
      EnqueueAgentQueuedAction(queues, std::move(action));
    }
  }

  if (const auto save_state_request =
          FindAgentControlFile("/tmp/dolphin_save_state_on_ready", "save_state_on_ready"))
  {
    if (const std::optional<DeferredReadyTrigger> trigger =
            LoadDeferredReadyTrigger(*save_state_request, GetAgentControlPath("ready.sav")))
    {
      AgentQueuedAction action;
      action.kind = AgentQueuedActionKind::Savestate;
      action.action_id = *save_state_request;
      action.source_path = *save_state_request;
      action.sequence = s_agent_action_sequence.fetch_add(1, std::memory_order_relaxed) + 1;
      action.trigger.kind = AgentQueuedTriggerKind::Ready;
      action.trigger.ready_kind = trigger->kind;
      action.path = trigger->payload;
      EnqueueAgentQueuedAction(queues, std::move(action));
    }
  }

  if (const auto load_state_request =
          FindAgentControlFile("/tmp/dolphin_load_state_at_frame", "load_state_at_frame"))
  {
    if (const std::optional<DeferredFrameTrigger> trigger =
            LoadDeferredFrameTrigger(*load_state_request, GetAgentControlPath("state.sav")))
    {
      AgentQueuedAction action;
      action.kind = AgentQueuedActionKind::LoadState;
      action.action_id = *load_state_request;
      action.source_path = *load_state_request;
      action.sequence = s_agent_action_sequence.fetch_add(1, std::memory_order_relaxed) + 1;
      action.trigger.kind = AgentQueuedTriggerKind::Frame;
      action.trigger.target_frame = trigger->target_frame;
      action.path = trigger->payload;
      EnqueueAgentQueuedAction(queues, std::move(action));
    }
  }

  if (const auto stop_request = FindAgentControlFile("/tmp/dolphin_stop", "stop_now"))
  {
    if (ReadOptionalActionPathPayload(*stop_request, std::string{}))
    {
      AgentQueuedAction action;
      action.kind = AgentQueuedActionKind::Stop;
      action.action_id = *stop_request;
      action.source_path = *stop_request;
      action.sequence = s_agent_action_sequence.fetch_add(1, std::memory_order_relaxed) + 1;
      EnqueueAgentQueuedAction(queues, std::move(action));
    }
  }

  if (const auto stop_request = FindAgentControlFile("/tmp/dolphin_stop_at_frame", "stop_at_frame"))
  {
    if (const std::optional<DeferredFrameTrigger> trigger =
            LoadDeferredFrameTrigger(*stop_request, std::string{}))
    {
      AgentQueuedAction action;
      action.kind = AgentQueuedActionKind::Stop;
      action.action_id = *stop_request;
      action.source_path = *stop_request;
      action.sequence = s_agent_action_sequence.fetch_add(1, std::memory_order_relaxed) + 1;
      action.trigger.kind = AgentQueuedTriggerKind::Frame;
      action.trigger.target_frame = trigger->target_frame;
      EnqueueAgentQueuedAction(queues, std::move(action));
    }
  }

  if (const auto video_request = FindAgentControlFile("/tmp/dolphin_video_start", "video_start"))
  {
    if (const std::optional<AgentQueuedAction> action = ReadImmediateVideoStartAction(*video_request))
      EnqueueAgentQueuedAction(queues, *action);
  }

  if (const auto video_request =
          FindAgentControlFile("/tmp/dolphin_video_start_at_frame", "video_start_at_frame"))
  {
    if (const std::optional<DeferredVideoStartTrigger> trigger =
            LoadDeferredVideoStartTrigger(*video_request, GetAgentControlPath("video.avi")))
    {
      AgentQueuedAction action;
      action.kind = AgentQueuedActionKind::VideoStart;
      action.action_id = *video_request;
      action.source_path = *video_request;
      action.sequence = s_agent_action_sequence.fetch_add(1, std::memory_order_relaxed) + 1;
      action.trigger.kind = AgentQueuedTriggerKind::Frame;
      action.trigger.target_frame = trigger->target_frame;
      action.path = trigger->dump_path;
      action.format = trigger->dump_format;
      action.dump_as_images = trigger->dump_as_images;
      EnqueueAgentQueuedAction(queues, std::move(action));
    }
  }

  if (const auto video_request = FindAgentControlFile("/tmp/dolphin_video_stop", "video_stop"))
  {
    if (ReadOptionalActionPathPayload(*video_request, std::string{}))
    {
      AgentQueuedAction action;
      action.kind = AgentQueuedActionKind::VideoStop;
      action.action_id = *video_request;
      action.source_path = *video_request;
      action.sequence = s_agent_action_sequence.fetch_add(1, std::memory_order_relaxed) + 1;
      EnqueueAgentQueuedAction(queues, std::move(action));
    }
  }

  if (const auto video_request =
          FindAgentControlFile("/tmp/dolphin_video_stop_at_frame", "video_stop_at_frame"))
  {
    if (const std::optional<DeferredFrameTrigger> trigger =
            LoadDeferredFrameTrigger(*video_request, std::string{}))
    {
      AgentQueuedAction action;
      action.kind = AgentQueuedActionKind::VideoStop;
      action.action_id = *video_request;
      action.source_path = *video_request;
      action.sequence = s_agent_action_sequence.fetch_add(1, std::memory_order_relaxed) + 1;
      action.trigger.kind = AgentQueuedTriggerKind::Frame;
      action.trigger.target_frame = trigger->target_frame;
      EnqueueAgentQueuedAction(queues, std::move(action));
    }
  }
}

static bool ReadyTriggerMatchesState(DeferredReadyTriggerKind kind, u8 curr_major, u8 curr_minor,
                                     bool css_ready, bool sss_ready)
{
  switch (kind)
  {
  case DeferredReadyTriggerKind::VsCSS:
    return curr_major == 0x02 && curr_minor == 0x00 && css_ready;
  case DeferredReadyTriggerKind::VsSSS:
    return curr_major == 0x02 && curr_minor == 0x01 && sss_ready;
  case DeferredReadyTriggerKind::TrainingCSS:
    return curr_major == 0x1C && curr_minor == 0x00 && css_ready;
  case DeferredReadyTriggerKind::TrainingSSS:
    return curr_major == 0x1C && curr_minor == 0x01 && sss_ready;
  case DeferredReadyTriggerKind::TournamentSSS:
    return curr_major == 0x1B && curr_minor == 0x03 && sss_ready;
  }
  return false;
}

static bool AgentQueuedTriggerMatchesState(const AgentQueuedTrigger& trigger, u32 frame,
                                           u8 curr_major, u8 curr_minor, bool css_ready,
                                           bool sss_ready)
{
  switch (trigger.kind)
  {
  case AgentQueuedTriggerKind::Immediate:
    return true;
  case AgentQueuedTriggerKind::Frame:
    return frame >= trigger.target_frame;
  case AgentQueuedTriggerKind::Scene:
    if (trigger.after_frames == 0 && trigger.occurrence == 1)
    {
      if (!trigger.scene)
        return false;
      return (trigger.scene->any_major || curr_major == trigger.scene->major) &&
             (trigger.scene->any_minor || curr_minor == trigger.scene->minor);
    }
  case AgentQueuedTriggerKind::Ready:
    if (trigger.after_frames == 0 && trigger.occurrence == 1)
      return trigger.ready_kind &&
             ReadyTriggerMatchesState(*trigger.ready_kind, curr_major, curr_minor, css_ready,
                                      sss_ready);
    return trigger.resolved_frame && frame >= *trigger.resolved_frame;
  case AgentQueuedTriggerKind::Event:
    return trigger.resolved_frame && frame >= *trigger.resolved_frame;
  }
  return false;
}

static bool AgentQueuedTriggerMatchesEvent(const AgentQueuedTrigger& trigger,
                                           const AgentRuntimeEvent& event)
{
  switch (trigger.kind)
  {
  case AgentQueuedTriggerKind::Scene:
    if (event.kind != "scene.changed" || !trigger.scene)
      return false;
    return (trigger.scene->any_major || (event.major && *event.major == trigger.scene->major)) &&
           (trigger.scene->any_minor || (event.minor && *event.minor == trigger.scene->minor));
  case AgentQueuedTriggerKind::Ready:
    return event.kind == "menu.ready" && trigger.ready_kind && event.menu_key &&
           *event.menu_key == DeferredReadyTriggerName(*trigger.ready_kind);
  case AgentQueuedTriggerKind::Event:
    if (!trigger.event_kind || event.kind != *trigger.event_kind)
      return false;
    if (trigger.scene_key && (!event.scene_key || *trigger.scene_key != *event.scene_key))
      return false;
    if (trigger.menu_key && (!event.menu_key || *trigger.menu_key != *event.menu_key))
      return false;
    if (trigger.major && (!event.major || *trigger.major != *event.major))
      return false;
    if (trigger.minor && (!event.minor || *trigger.minor != *event.minor))
      return false;
    if (trigger.custom_stage_dat_path &&
        (!event.custom_stage_dat_path ||
         *trigger.custom_stage_dat_path != *event.custom_stage_dat_path))
      return false;
    if (trigger.stage_identity_latched &&
        (!event.stage_identity_latched ||
         *trigger.stage_identity_latched != *event.stage_identity_latched))
      return false;
    if (trigger.stage_select_load_id &&
        (!event.stage_select_load_id || *trigger.stage_select_load_id != *event.stage_select_load_id))
      return false;
    if (trigger.internal_stage_id &&
        (!event.internal_stage_id || *trigger.internal_stage_id != *event.internal_stage_id))
      return false;
    if (trigger.stage_key && (!event.stage_key || *trigger.stage_key != *event.stage_key))
      return false;
    if (trigger.slot_index && (!event.slot_index || *trigger.slot_index != *event.slot_index))
      return false;
    if (trigger.custom_stage_sss_slot &&
        (!event.custom_stage_sss_slot ||
         *trigger.custom_stage_sss_slot != *event.custom_stage_sss_slot))
      return false;
    if (trigger.motion_index &&
        (!event.motion_index || *trigger.motion_index != *event.motion_index))
      return false;
    if (trigger.line_id && (!event.line_id || *trigger.line_id != *event.line_id))
      return false;
    if (trigger.ready && (!event.ready || *trigger.ready != *event.ready))
      return false;
    if (trigger.confirm && (!event.confirm || *trigger.confirm != *event.confirm))
      return false;
    if (trigger.force && (!event.force || *trigger.force != *event.force))
      return false;
    if (trigger.start && (!event.start || *trigger.start != *event.start))
      return false;
    if (trigger.lockout && (!event.lockout || *trigger.lockout != *event.lockout))
      return false;
    return true;
  case AgentQueuedTriggerKind::Immediate:
  case AgentQueuedTriggerKind::Frame:
    return false;
  }
  return false;
}

static void ObserveAgentQueuedTriggerEvent(AgentQueuedTrigger& trigger, const AgentRuntimeEvent& event,
                                           u32 current_frame)
{
  if ((trigger.kind == AgentQueuedTriggerKind::Scene || trigger.kind == AgentQueuedTriggerKind::Ready) &&
      trigger.after_frames == 0 && trigger.occurrence == 1)
    return;
  if (trigger.resolved_frame)
    return;
  if (!AgentQueuedTriggerMatchesEvent(trigger, event))
    return;
  trigger.match_count++;
  if (trigger.match_count < trigger.occurrence)
    return;
  trigger.resolved_frame = current_frame + trigger.after_frames;
}

static std::string AgentQueuedTriggerToJSON(const AgentQueuedTrigger& trigger)
{
  const auto append_event_fields = [&](std::string json) {
    if (trigger.after_frames != 0)
      json += fmt::format(",\"after_frames\":{}", trigger.after_frames);
    if (trigger.occurrence != 1)
      json += fmt::format(",\"occurrence\":{}", trigger.occurrence);
    json += "}";
    return json;
  };

  switch (trigger.kind)
  {
  case AgentQueuedTriggerKind::Immediate:
    return "{\"type\":\"now\"}";
  case AgentQueuedTriggerKind::Frame:
    return fmt::format("{{\"type\":\"frame\",\"frame\":{}}}", trigger.target_frame);
  case AgentQueuedTriggerKind::Scene:
  {
    if (!trigger.scene)
      return "{\"type\":\"scene\"}";

    std::string fields;
    if (!trigger.scene->any_major && !trigger.scene->any_minor)
    {
      if (const char* scene_key = SceneKey(trigger.scene->major, trigger.scene->minor))
      {
        fields += fmt::format("\"scene_key\":\"{}\",", EscapeJSONString(scene_key));
      }
    }
    fields += trigger.scene->any_major ? "\"major\":\"*\"" :
                                         fmt::format("\"major\":{}", trigger.scene->major);
    fields += ",";
    fields += trigger.scene->any_minor ? "\"minor\":\"*\"" :
                                         fmt::format("\"minor\":{}", trigger.scene->minor);
    return append_event_fields(fmt::format("{{\"type\":\"scene\",{}", fields));
  }
  case AgentQueuedTriggerKind::Ready:
    return append_event_fields(fmt::format("{{\"type\":\"ready\",\"menu_key\":\"{}\"",
                                           trigger.ready_kind ?
                                               DeferredReadyTriggerName(*trigger.ready_kind) :
                                               ""));
  case AgentQueuedTriggerKind::Event:
  {
    std::string json = fmt::format("{{\"type\":\"event\",\"kind\":\"{}\"",
                                   EscapeJSONString(trigger.event_kind.value_or("")));
    const bool has_where = trigger.scene_key || trigger.menu_key || trigger.major ||
                           trigger.minor || trigger.custom_stage_dat_path ||
                           trigger.stage_identity_latched || trigger.stage_select_load_id ||
                           trigger.internal_stage_id || trigger.stage_key || trigger.slot_index ||
                           trigger.custom_stage_sss_slot || trigger.motion_index ||
                           trigger.line_id || trigger.ready || trigger.confirm || trigger.force ||
                           trigger.start || trigger.lockout;
    if (has_where)
    {
      json += ",\"where\":{";
      bool first = true;
      auto append_field = [&](const std::string& field) {
        if (!first)
          json += ",";
        json += field;
        first = false;
      };
      if (trigger.scene_key)
        append_field(fmt::format("\"scene_key\":\"{}\"", EscapeJSONString(*trigger.scene_key)));
      if (trigger.menu_key)
        append_field(fmt::format("\"menu_key\":\"{}\"", EscapeJSONString(*trigger.menu_key)));
      if (trigger.major)
        append_field(fmt::format("\"major\":{}", *trigger.major));
      if (trigger.minor)
        append_field(fmt::format("\"minor\":{}", *trigger.minor));
      if (trigger.custom_stage_dat_path)
        append_field(fmt::format("\"custom_stage_dat_path\":\"{}\"",
                                 EscapeJSONString(*trigger.custom_stage_dat_path)));
      if (trigger.stage_identity_latched)
        append_field(fmt::format("\"stage_identity_latched\":{}",
                                 *trigger.stage_identity_latched ? "true" : "false"));
      if (trigger.stage_select_load_id)
        append_field(fmt::format("\"stage_select_load_id\":{}", *trigger.stage_select_load_id));
      if (trigger.internal_stage_id)
        append_field(fmt::format("\"internal_stage_id\":{}", *trigger.internal_stage_id));
      if (trigger.stage_key)
        append_field(fmt::format("\"stage_key\":\"{}\"", EscapeJSONString(*trigger.stage_key)));
      if (trigger.slot_index)
        append_field(fmt::format("\"slot_index\":{}", *trigger.slot_index));
      if (trigger.custom_stage_sss_slot)
        append_field(fmt::format("\"custom_stage_sss_slot\":{}", *trigger.custom_stage_sss_slot));
      if (trigger.motion_index)
        append_field(fmt::format("\"motion_index\":{}", *trigger.motion_index));
      if (trigger.line_id)
        append_field(fmt::format("\"line_id\":{}", *trigger.line_id));
      if (trigger.ready)
        append_field(fmt::format("\"ready\":{}", *trigger.ready ? "true" : "false"));
      if (trigger.confirm)
        append_field(fmt::format("\"confirm\":{}", *trigger.confirm));
      if (trigger.force)
        append_field(fmt::format("\"force\":{}", *trigger.force));
      if (trigger.start)
        append_field(fmt::format("\"start\":{}", *trigger.start));
      if (trigger.lockout)
        append_field(fmt::format("\"lockout\":{}", *trigger.lockout));
      json += "}";
    }
    return append_event_fields(std::move(json));
  }
  }
  return "{}";
}

static std::string MaybeActionIDJSONField(std::string_view action_id)
{
  if (action_id.empty())
    return {};
  return fmt::format("\"action_id\":\"{}\",", EscapeJSONString(action_id));
}

template <typename Predicate, typename Executor>
static void ConsumeDueQueuedActions(std::vector<AgentQueuedAction>& queue, Predicate&& predicate,
                                    Executor&& executor)
{
  std::vector<AgentQueuedAction> remaining;
  remaining.reserve(queue.size());
  for (AgentQueuedAction& action : queue)
  {
    if (predicate(action))
      executor(action);
    else
      remaining.push_back(std::move(action));
  }
  queue = std::move(remaining);
}

static bool TriggerMatchesEvent(const ScriptedInputTrigger& trigger, const AgentRuntimeEvent& event)
{
  if (trigger.type != ScriptedInputTrigger::Type::Event || trigger.kind != event.kind)
    return false;
  if (trigger.scene_key && (!event.scene_key || *trigger.scene_key != *event.scene_key))
    return false;
  if (trigger.menu_key && (!event.menu_key || *trigger.menu_key != *event.menu_key))
    return false;
  if (trigger.major && (!event.major || *trigger.major != *event.major))
    return false;
  if (trigger.minor && (!event.minor || *trigger.minor != *event.minor))
    return false;
  if (trigger.custom_stage_dat_path &&
      (!event.custom_stage_dat_path ||
       *trigger.custom_stage_dat_path != *event.custom_stage_dat_path))
    return false;
  if (trigger.stage_identity_latched &&
      (!event.stage_identity_latched ||
       *trigger.stage_identity_latched != *event.stage_identity_latched))
    return false;
  if (trigger.stage_select_load_id &&
      (!event.stage_select_load_id || *trigger.stage_select_load_id != *event.stage_select_load_id))
    return false;
  if (trigger.internal_stage_id &&
      (!event.internal_stage_id || *trigger.internal_stage_id != *event.internal_stage_id))
    return false;
  if (trigger.stage_key && (!event.stage_key || *trigger.stage_key != *event.stage_key))
    return false;
  if (trigger.slot_index && (!event.slot_index || *trigger.slot_index != *event.slot_index))
    return false;
  if (trigger.custom_stage_sss_slot &&
      (!event.custom_stage_sss_slot ||
       *trigger.custom_stage_sss_slot != *event.custom_stage_sss_slot))
    return false;
  if (trigger.motion_index && (!event.motion_index || *trigger.motion_index != *event.motion_index))
    return false;
  if (trigger.line_id && (!event.line_id || *trigger.line_id != *event.line_id))
    return false;
  if (trigger.ready && (!event.ready || *trigger.ready != *event.ready))
    return false;
  if (trigger.confirm && (!event.confirm || *trigger.confirm != *event.confirm))
    return false;
  if (trigger.force && (!event.force || *trigger.force != *event.force))
    return false;
  if (trigger.start && (!event.start || *trigger.start != *event.start))
    return false;
  if (trigger.lockout && (!event.lockout || *trigger.lockout != *event.lockout))
    return false;
  return true;
}

static void ResolveScriptedInputBatch(const ScriptedInputBatch& batch, u32 current_frame,
                                      u32 base_frame)
{
  std::vector<Pad::FrameInputEntry> absolute_entries;
  absolute_entries.reserve(batch.entries.size());
  std::array<size_t, 4> entries_per_pad{};
  for (Pad::FrameInputEntry entry : batch.entries)
  {
    entry.frame = base_frame + entry.frame;
    entry.sequence = s_agent_input_sequence.fetch_add(1, std::memory_order_relaxed) + 1;
    if (entry.pad < entries_per_pad.size())
      entries_per_pad[entry.pad]++;
    absolute_entries.push_back(entry);
  }

  Pad::LoadFrameInputQueue(std::move(absolute_entries));
  EmitAgentTelemetry(
      "input.script.loaded", current_frame,
      fmt::format(
          "{{\"action_id\":\"{}\",\"batch_id\":\"{}\",\"path\":\"{}\",\"base_frame\":{},"
          "\"entries\":{{\"p1\":{},\"p2\":{},\"p3\":{},\"p4\":{}}}}}",
          EscapeJSONString(batch.action_id), EscapeJSONString(batch.batch_id),
          EscapeJSONString(batch.source_path), base_frame, entries_per_pad[0], entries_per_pad[1],
          entries_per_pad[2], entries_per_pad[3]));
}

static void EmuThread(Core::System& system, std::unique_ptr<BootParameters> boot,
                      WindowSystemInfo wsi);

bool GetIsThrottlerTempDisabled()
{
  return s_is_throttler_temp_disabled;
}

void SetIsThrottlerTempDisabled(bool disable)
{
  s_is_throttler_temp_disabled = disable;
}

void FrameUpdateOnCPUThread()
{
  if (NetPlay::IsNetPlayRunning())
    NetPlay::NetPlayClient::SendTimeBase();
}

void OnFrameEnd(Core::System& system)
{
#ifdef USE_MEMORYWATCHER
  if (s_memory_watcher)
  {
    ASSERT(IsCPUThread());
    const CPUThreadGuard guard(system);

    s_memory_watcher->Step(guard);
  }
#endif
}

// Display messages and return values

// Formatted stop message
std::string StopMessage(bool main_thread, std::string_view message)
{
  return fmt::format("Stop [{} {}]\t{}", main_thread ? "Main Thread" : "Video Thread",
                     Common::CurrentThreadId(), message);
}

void DisplayMessage(std::string message, int time_in_ms)
{
  if (!IsRunningOrStarting(Core::System::GetInstance()))
    return;

  // Actually displaying non-ASCII could cause things to go pear-shaped
  if (!std::ranges::all_of(message, Common::IsPrintableCharacter))
    return;

  OSD::AddMessage(std::move(message), time_in_ms);
}

bool IsRunning(Core::System& system)
{
  return s_state.load() == State::Running;
}

bool IsRunningOrStarting(Core::System& system)
{
  const State state = s_state.load();
  return state == State::Running || state == State::Starting;
}

bool IsUninitialized(Core::System& system)
{
  return s_state.load() == State::Uninitialized;
}

bool IsCPUThread()
{
  return tls_is_cpu_thread;
}

bool IsGPUThread()
{
  return tls_is_gpu_thread;
}

bool WantsDeterminism()
{
  return s_wants_determinism;
}

// This is called from the GUI thread. See the booting call schedule in
// BootManager.cpp
bool Init(Core::System& system, std::unique_ptr<BootParameters> boot, const WindowSystemInfo& wsi)
{
  std::lock_guard lock(s_core_mutex);

  if (s_emu_thread.joinable())
  {
    if (!IsUninitialized(system))
    {
      PanicAlertFmtT("Emu Thread already running");
      return false;
    }

    // The Emu Thread was stopped, synchronize with it.
    s_emu_thread.join();
  }

  // Drain any left over jobs
  HostDispatchJobs(system);

  INFO_LOG_FMT(BOOT, "Starting core = {} mode", system.IsWii() ? "Wii" : "GameCube");
  INFO_LOG_FMT(BOOT, "CPU Thread separate = {}", system.IsDualCoreMode() ? "Yes" : "No");

  // Manually reactivate the video backend in case a GameINI overrides the video backend setting.
  VideoBackendBase::PopulateBackendInfo(wsi);

  // Issue any API calls which must occur on the main thread for the graphics backend.
  WindowSystemInfo prepared_wsi(wsi);
  g_video_backend->PrepareWindow(prepared_wsi);

  // Start the emu thread
  s_state.store(State::Starting);
  s_emu_thread = std::thread(EmuThread, std::ref(system), std::move(boot), prepared_wsi);
  return true;
}

static void ResetRumble()
{
#if defined(__LIBUSB__)
  GCAdapter::ResetRumble();
#endif
  if (!Pad::IsInitialized())
    return;
  for (int i = 0; i < 4; ++i)
    Pad::ResetRumble(i);
}

// Called from GUI thread
void Stop(Core::System& system)  // - Hammertime!
{
  {
    std::lock_guard lock(s_core_mutex);

    const State state = s_state.load();
    if (state == State::Stopping || state == State::Uninitialized)
      return;

    s_state.store(State::Stopping);
  }

  NotifyStateChanged(State::Stopping);

  AchievementManager::GetInstance().CloseGame();

  // Dump left over jobs
  HostDispatchJobs(system);

  system.GetFifo().EmulatorState(false);

  INFO_LOG_FMT(CONSOLE, "Stop [Main Thread]\t\t---- Shutting down ----");

  // Stop the CPU
  INFO_LOG_FMT(CONSOLE, "{}", StopMessage(true, "Stop CPU"));
  system.GetCPU().Stop();
}

void DeclareAsCPUThread()
{
  tls_is_cpu_thread = true;
}

void UndeclareAsCPUThread()
{
  tls_is_cpu_thread = false;
}

void DeclareAsGPUThread()
{
  tls_is_gpu_thread = true;
}

void UndeclareAsGPUThread()
{
  tls_is_gpu_thread = false;
}

// For the CPU Thread only.
static void CPUSetInitialExecutionState(Core::System& system, bool force_paused = false)
{
  // The CPU starts in stepping state, and will wait until a new state is set before executing.
  const bool paused = SConfig::GetInstance().bBootToPause || force_paused;
  SetState(system, paused ? State::Paused : State::Running, true, true);
  Host_UpdateDisasmDialog();
}

static void QueueInitialSavestateLoad(Core::System& system, std::string savestate_path,
                                      bool delete_savestate)
{
  QueueHostJob(
      [savestate_path = std::move(savestate_path), delete_savestate](Core::System& host_system) {
        WARN_LOG_FMT(BOOT, "Startup savestate: loading {}", savestate_path);
        ::State::LoadAsPaused(host_system, savestate_path);
        RequestAgentRuntimeObserverReset();
        Core::SetState(host_system, Core::State::Running, false, true);
        if (delete_savestate)
          File::Delete(savestate_path);
      },
      false);
}

// Create the CPU thread, which is a CPU + Video thread in Single Core mode.
static void CpuThread(Core::System& system, const std::optional<std::string>& savestate_path,
                      bool delete_savestate)
{
  if (system.IsDualCoreMode())
    Common::SetCurrentThreadName("CPU thread");
  else
    Common::SetCurrentThreadName("CPU-GPU thread");

  // This needs to be delayed until after the video backend is ready.
  DolphinAnalytics::Instance().ReportGameStart();

  // Clear performance data collected from previous threads.
  g_perf_metrics.Reset();

  // The JIT need to be able to intercept faults, both for fastmem and for the BLR optimization.
  const bool exception_handler = EMM::IsExceptionHandlerSupported();
  if (exception_handler)
    EMM::InstallExceptionHandler();

#ifdef USE_MEMORYWATCHER
  s_memory_watcher = std::make_unique<MemoryWatcher>();
#endif

  {
    std::unique_lock core_lock(s_core_mutex);

    // If s_state is Starting, change it to Running. But if it's already been set to Stopping
    // because another thread called Stop, don't change it.
    State expected = State::Starting;
    s_state.compare_exchange_strong(expected, State::Running);
  }

  {
#ifndef _WIN32
    std::string gdb_socket = Config::Get(Config::MAIN_GDB_SOCKET);
    if (!gdb_socket.empty() && !AchievementManager::GetInstance().IsHardcoreModeActive())
    {
      GDBStub::InitLocal(gdb_socket.data());
      CPUSetInitialExecutionState(system, true);
    }
    else
#endif
    {
      int gdb_port = Config::Get(Config::MAIN_GDB_PORT);
      if (gdb_port > 0 && !AchievementManager::GetInstance().IsHardcoreModeActive())
      {
        GDBStub::Init(gdb_port);
        CPUSetInitialExecutionState(system, true);
      }
      else
      {
        CPUSetInitialExecutionState(system);
      }
    }
  }

  if (savestate_path)
    QueueInitialSavestateLoad(system, *savestate_path, delete_savestate);

  // Enter CPU run loop. When we leave it - we are done.
  system.GetCPU().Run();

#ifdef USE_MEMORYWATCHER
  s_memory_watcher.reset();
#endif

  if (exception_handler)
    EMM::UninstallExceptionHandler();

  if (GDBStub::IsActive())
  {
    INFO_LOG_FMT(CONSOLE, "{}", StopMessage(true, "Stopping GDB ..."));
    GDBStub::Deinit();
    INFO_LOG_FMT(CONSOLE, "{}", StopMessage(true, "GDB stopped."));
    INFO_LOG_FMT(GDB_STUB, "Killed by CPU shutdown");
  }
}

static void FifoPlayerThread(Core::System& system, const std::optional<std::string>& savestate_path,
                             bool delete_savestate)
{
  if (system.IsDualCoreMode())
    Common::SetCurrentThreadName("FIFO player thread");
  else
    Common::SetCurrentThreadName("FIFO-GPU thread");

  // Enter CPU run loop. When we leave it - we are done.
  if (auto cpu_core = system.GetFifoPlayer().GetCPUCore())
  {
    system.GetPowerPC().InjectExternalCPUCore(cpu_core.get());

    {
      std::lock_guard core_lock(s_core_mutex);

      // If s_state is Starting, change it to Running. But if it's already been set to Stopping
      // because another thread called Stop, don't change it.
      State expected = State::Starting;
      s_state.compare_exchange_strong(expected, State::Running);
    }

    CPUSetInitialExecutionState(system);

    system.GetCPU().Run();

    system.GetPowerPC().InjectExternalCPUCore(nullptr);
    system.GetFifoPlayer().Close();
  }
  else
  {
    // FIFO log does not contain any frames, cannot continue.
    PanicAlertFmt("FIFO file is invalid, cannot playback.");
    system.GetFifoPlayer().Close();
    return;
  }
}

// Returns a RAII object for video backend initialization and deinitialization.
// Returns nullptr on failure.
[[nodiscard]] static auto GetInitializedVideoGuard(Core::System& system,
                                                   const WindowSystemInfo& wsi)
{
  using GuardType = Common::ScopeGuard<Common::MoveOnlyFunction<void()>>;
  using ReturnType = std::unique_ptr<GuardType>;

  const auto init_video = [&] {
    DeclareAsGPUThread();

    AsyncRequests::GetInstance()->SetPassthrough(!system.IsDualCoreMode());

    // Must happen on the proper thread for some video backends, e.g. OpenGL.
    return g_video_backend->Initialize(wsi);
  };

  const auto deinit_video = [] {
    // Clear on screen messages that haven't expired
    OSD::ClearMessages();

    g_video_backend->Shutdown();
  };

  if (system.IsDualCoreMode())
  {
    std::promise<bool> init_from_thread;

    // Spawn the GPU thread.
    std::thread gpu_thread{[&] {
      Common::SetCurrentThreadName("Video thread");

      const bool is_init = init_video();
      init_from_thread.set_value(is_init);

      if (!is_init)
        return;

      system.GetFifo().RunGpuLoop();
      INFO_LOG_FMT(CONSOLE, "{}", StopMessage(false, "Video Loop Ended"));

      deinit_video();
    }};

    if (init_from_thread.get_future().get())
    {
      // Return a scope guard that signals the GPU thread to stop then joins it.
      return std::make_unique<GuardType>([&, gpu_thread = std::move(gpu_thread)]() mutable {
        INFO_LOG_FMT(CONSOLE, "{}", StopMessage(true, "Wait for Video Loop to exit ..."));
        system.GetFifo().ExitGpuLoop();
        gpu_thread.join();
        INFO_LOG_FMT(CONSOLE, "{}", StopMessage(true, "GPU thread stopped."));
      });
    }

    gpu_thread.join();
  }
  else  // SingleCore mode
  {
    if (init_video())
      return std::make_unique<GuardType>(deinit_video);
  }

  return ReturnType{};
}

// Initialize and create emulation thread
// Call browser: Init():s_emu_thread().
// See the BootManager.cpp file description for a complete call schedule.
static void EmuThread(Core::System& system, std::unique_ptr<BootParameters> boot,
                      WindowSystemInfo wsi)
{
  NotifyStateChanged(State::Starting);
  Common::ScopeGuard flag_guard{[] {
    {
      std::lock_guard lock(s_core_mutex);
      s_state.store(State::Uninitialized);
    }

    NotifyStateChanged(State::Uninitialized);

    INFO_LOG_FMT(CONSOLE, "Stop\t\t---- Shutdown complete ----");
  }};

  Common::SetCurrentThreadName("Emuthread - Starting");

  // This will become the CPU thread.
  DeclareAsCPUThread();

  s_frame_step = false;

  // If settings have changed since the previous run, notify callbacks.
  CPUThreadConfigCallback::CheckForConfigChanges();

  // Switch the window used for inputs to the render window. This way, the cursor position
  // is relative to the render window, instead of the main window.
  ASSERT(g_controller_interface.IsInit());
  g_controller_interface.ChangeWindow(wsi.render_window);

  Pad::LoadConfig();
  Pad::LoadGBAConfig();
  Keyboard::LoadConfig();

  BootSessionData boot_session_data = std::move(boot->boot_session_data);
  const std::optional<std::string>& savestate_path = boot_session_data.GetSavestatePath();
  const bool delete_savestate =
      boot_session_data.GetDeleteSavestate() == DeleteSavestateAfterBoot::Yes;

  bool sync_sd_folder = system.IsWii() && Config::Get(Config::MAIN_WII_SD_CARD) &&
                        Config::Get(Config::MAIN_WII_SD_CARD_ENABLE_FOLDER_SYNC);
  if (sync_sd_folder)
  {
    sync_sd_folder = Common::SyncSDFolderToSDImage([] { return false; }, Core::WantsDeterminism());
  }

  Common::ScopeGuard sd_folder_sync_guard{[sync_sd_folder] {
    if (sync_sd_folder && Config::Get(Config::MAIN_ALLOW_SD_WRITES))
    {
      const bool sync_ok = Common::SyncSDImageToSDFolder([] { return false; });
      if (!sync_ok)
      {
        PanicAlertFmtT(
            "Failed to sync SD card with folder. All changes made this session will be "
            "discarded on next boot if you do not manually re-issue a resync in Config > "
            "Wii > SD Card Settings > {0}!",
            Common::GetStringT(Common::SD_UNPACK_TEXT));
      }
    }
  }};

  // Wiimote input config is loaded in OnESTitleChanged

  FreeLook::LoadInputConfig();

  system.GetMovie().Init(*boot);
  Common::ScopeGuard movie_guard([&system] { system.GetMovie().Shutdown(); });

  AudioCommon::InitSoundStream(system);
  Common::ScopeGuard audio_guard([&system] { AudioCommon::ShutdownSoundStream(system); });

  HW::Init(system,
           NetPlay::IsNetPlayRunning() ? &(boot_session_data.GetNetplaySettings()->sram) : nullptr);

  Common::ScopeGuard hw_guard{[&system] {
    INFO_LOG_FMT(CONSOLE, "{}", StopMessage(false, "Shutting down HW"));
    HW::Shutdown(system);
    INFO_LOG_FMT(CONSOLE, "{}", StopMessage(false, "HW shutdown"));

    // The config must be restored only after the whole HW has shut down,
    // not when it is still running.
    BootManager::RestoreConfig();

    PatchEngine::Shutdown();
    HLE::Clear();

    CPUThreadGuard guard(system);
    system.GetPowerPC().GetDebugInterface().Clear(guard);
  }};

  // In single-core mode: This holds a video backend shutdown function.
  // In dual-core mode: This holds a GPU thread stopping function (which does the backend shutdown).
  const auto video_guard = GetInitializedVideoGuard(system, wsi);
  if (!video_guard)
  {
    PanicAlertFmt("Failed to initialize video backend!");
    return;
  }

  if (cpu_info.HTT)
    Config::SetBaseOrCurrent(Config::MAIN_DSP_THREAD, cpu_info.num_cores > 4);
  else
    Config::SetBaseOrCurrent(Config::MAIN_DSP_THREAD, cpu_info.num_cores > 2);

  if (!system.GetDSP().GetDSPEmulator()->Initialize(system.IsWii(),
                                                    Config::Get(Config::MAIN_DSP_THREAD)))
  {
    PanicAlertFmt("Failed to initialize DSP emulation!");
    return;
  }

  AudioCommon::PostInitSoundStream(system);

  // Set execution state to known values (CPU/FIFO/Audio Paused)
  system.GetCPU().Break();

  // Load GCM/DOL/ELF whatever ... we boot with the interpreter core
  system.GetPowerPC().SetMode(PowerPC::CoreMode::Interpreter);

  // Determine the CPU thread function
  const auto cpu_thread_func =
      std::holds_alternative<BootParameters::DFF>(boot->parameters) ? FifoPlayerThread : CpuThread;

  std::optional<DiscIO::Riivolution::SavegameRedirect> savegame_redirect = std::nullopt;
  if (system.IsWii())
    savegame_redirect = DiscIO::Riivolution::ExtractSavegameRedirect(boot->riivolution_patches);

  {
    ASSERT(IsCPUThread());
    CPUThreadGuard guard(system);
    if (!CBoot::BootUp(system, guard, std::move(boot)))
      return;
  }

  // Initialise Wii filesystem contents.
  // This is done here after Boot and not in BootManager to ensure that we operate
  // with the correct title context since save copying requires title directories to exist.
  Common::ScopeGuard wiifs_guard{[&boot_session_data] {
    Core::CleanUpWiiFileSystemContents(boot_session_data);
    boot_session_data.InvokeWiiSyncCleanup();
  }};
  if (system.IsWii())
    Core::InitializeWiiFileSystemContents(savegame_redirect, boot_session_data);
  else
    wiifs_guard.Dismiss();

  // This adds the SyncGPU handler to CoreTiming, so now CoreTiming::Advance might block.
  system.GetFifo().Prepare();

  const Common::EventHook frame_presented =
      GetVideoEvents().after_present_event.Register(&Core::Callback_FramePresented);

  // Setup our core
  if (Config::Get(Config::MAIN_CPU_CORE) != PowerPC::CPUCore::Interpreter)
  {
    system.GetPowerPC().SetMode(PowerPC::CoreMode::JIT);
  }
  else
  {
    system.GetPowerPC().SetMode(PowerPC::CoreMode::Interpreter);
  }

  UpdateTitle(system);

  // Become the CPU thread.
  cpu_thread_func(system, savestate_path, delete_savestate);
}

// Set or get the running state

void SetState(Core::System& system, State state, bool report_state_change,
              bool override_achievement_restrictions)
{
  {
    std::lock_guard lock(s_core_mutex);

    // State cannot be controlled until the CPU Thread is operational
    if (s_state.load() != State::Running)
      return;

    switch (state)
    {
    case State::Paused:
#ifdef USE_RETRO_ACHIEVEMENTS
      if (!override_achievement_restrictions && !AchievementManager::GetInstance().CanPause())
        return;
#endif  // USE_RETRO_ACHIEVEMENTS
      // NOTE: GetState() will return State::Paused immediately, even before anything has
      //   stopped (including the CPU).
      system.GetCPU().SetStepping(true);  // Break
      Wiimote::Pause();
      ResetRumble();
#ifdef USE_RETRO_ACHIEVEMENTS
      AchievementManager::GetInstance().DoIdle();
#endif  // USE_RETRO_ACHIEVEMENTS
      break;
    case State::Running:
    {
      system.GetCPU().SetStepping(false);
      Wiimote::Resume();
      break;
    }
    default:
      PanicAlertFmt("Invalid state");
      break;
    }
  }

  // Certain callers only change the state momentarily. Sending a callback for them causes
  // unwanted updates, such as the Pause/Play button flickering between states on frame advance.
  if (report_state_change)
    NotifyStateChanged(GetState(system));
}

State GetState(Core::System& system)
{
  const State state = s_state.load();
  if (state == State::Running && system.GetCPU().IsStepping())
    return State::Paused;
  else
    return state;
}

static std::string GenerateScreenshotFolderPath()
{
  const std::string& gameId = SConfig::GetInstance().GetGameID();
  std::string path = File::GetUserPath(D_SCREENSHOTS_IDX) + gameId + DIR_SEP_CHR;

  if (!File::CreateFullPath(path))
  {
    // fallback to old-style screenshots, without folder.
    path = File::GetUserPath(D_SCREENSHOTS_IDX);
  }

  return path;
}

static std::optional<std::string> GenerateScreenshotName()
{
  // append gameId, path only contains the folder here.
  const std::string path_prefix =
      GenerateScreenshotFolderPath() + SConfig::GetInstance().GetGameID();

  const std::time_t cur_time = std::time(nullptr);
  const auto local_time = Common::LocalTime(cur_time);
  if (!local_time)
    return std::nullopt;
  const std::string base_name = fmt::format("{}_{:%Y-%m-%d_%H-%M-%S}", path_prefix, *local_time);

  // First try a filename without any suffixes, if already exists then append increasing numbers
  std::string name = fmt::format("{}.png", base_name);
  if (File::Exists(name))
  {
    for (u32 i = 1; File::Exists(name = fmt::format("{}_{}.png", base_name, i)); ++i)
      ;
  }

  return name;
}

void SaveScreenShot()
{
  const Core::CPUThreadGuard guard(Core::System::GetInstance());
  std::optional<std::string> name = GenerateScreenshotName();
  if (name)
    g_frame_dumper->SaveScreenshot(*name);
}

void SaveScreenShot(std::string_view name)
{
  const Core::CPUThreadGuard guard(Core::System::GetInstance());
  g_frame_dumper->SaveScreenshot(fmt::format("{}{}.png", GenerateScreenshotFolderPath(), name));
}

static bool PauseAndLock(Core::System& system)
{
  s_core_mutex.lock();

  if (!IsRunning(system))
    return true;

  // First pause the CPU.  This acquires a wrapper mutex and converts the current thread into
  // a temporary replacement CPU Thread.
  const bool was_unpaused = system.GetCPU().PauseAndLock();

  // audio has to come after CPU, because CPU thread can wait for audio thread (m_throttle).
  system.GetDSP().GetDSPEmulator()->PauseAndLock();

  // video has to come after CPU, because CPU thread can wait for video thread
  // (s_efbAccessRequested).
  system.GetFifo().PauseAndLock();

  ResetRumble();

  return was_unpaused;
}

static void RestoreStateAndUnlock(Core::System& system, const bool unpause_on_unlock)
{
  Common::ScopeGuard scope_guard([] { s_core_mutex.unlock(); });

  if (!IsRunning(system))
    return;

  system.GetDSP().GetDSPEmulator()->UnpauseAndUnlock();
  ResetRumble();

  // CPU is unlocked last because CPU::RestoreStateAndUnlock contains the synchronization mechanism
  // that prevents CPU::Break from racing.
  //
  // The CPU is responsible for managing the Audio and FIFO state so we use its mechanism to unpause
  // them. If we unpaused the systems above when releasing the locks then they could call CPU::Break
  // which would require detecting it and re-pausing with CPU::SetStepping.
  system.GetCPU().RestoreStateAndUnlock(unpause_on_unlock);
}

void RunOnCPUThread(Core::System& system, Common::MoveOnlyFunction<void()> function)
{
  if (IsCPUThread())
  {
    function();
    return;
  }

  // Pause the CPU (set it to stepping mode).
  const bool was_running = PauseAndLock(system);

  if (!IsRunning(system))
  {
    // If the core hasn't been started, there is no active CPU thread we can race against.
    function();
  }
  else
  {
    // Queue the job function.
    system.GetCPU().AddCPUThreadJob(std::move(function));
  }

  // Release the CPU thread, and let it execute the callback.
  RestoreStateAndUnlock(system, was_running);
}

// --- Callbacks for backends / engine ---

// Called from Renderer::Swap (GPU thread) when a frame is presented to the host screen.
void Callback_FramePresented(const PresentInfo& present_info)
{
  g_perf_metrics.CountFrame();

  const auto presentation_offset =
      present_info.actual_present_time - present_info.intended_present_time;
  g_perf_metrics.SetLatestFramePresentationOffset(presentation_offset);

  if (present_info.reason == PresentInfo::PresentReason::VideoInterfaceDuplicate)
    return;

  s_stop_frame_step.store(true);
}

// Called from VideoInterface::Update (CPU thread) at emulated field boundaries
void Callback_NewField(Core::System& system)
{
  if (s_frame_step)
  {
    // To ensure that s_stop_frame_step is up to date, wait for the GPU thread queue to empty,
    // since it is may contain a swap event (which will call Callback_FramePresented). This hurts
    // the performance a little, but luckily, performance matters less when using frame stepping.
    AsyncRequests::GetInstance()->WaitForEmptyQueue();

    // Only stop the frame stepping if a new frame was displayed
    // (as opposed to the previous frame being displayed for another frame).
    if (s_stop_frame_step.load())
    {
      s_frame_step = false;
      system.GetCPU().Break();
      NotifyStateChanged(Core::GetState(system));
    }
  }

  AchievementManager::GetInstance().DoFrame();

  // --- Retro Melee: per-frame introspection ---
	{
	    static u32 frame = 0;
	    static u32 last_db = 0, last_sd = 0;
	    static u64 observed_runtime_reset_generation = 0;
	    static AgentActionQueues action_queues;
	    static std::vector<ScriptedInputBatch> pending_input_batches;
	    static bool video_dump_active = false;
	    static bool pending_agent_stop = false;
	    static std::atomic<bool> load_state_host_job_pending{false};
    static bool ready_edge_seen[5] = {};
    static u32 prev_heart = 0xFFFFFFFF;
    static u32 prev_heart2 = 0xFFFFFFFF;
    static u32 prev_css = 0xFFFFFFFF;
    static u32 prev_css_event_state = 0xFFFFFFFF;
    static u32 prev_css_event_ptr = 0xFFFFFFFF;
    static u8 prev_css_event_door_count = 0xFF;
    static u8 prev_css_match_type = 0xFF;
    static u8 prev_css_pending_scene_change = 0xFF;
    static u8 prev_css_transition_request = 0xFF;
    static u8 prev_css_start_enabled = 0xFF;
    static s8 prev_css_active_port_1 = -1;
    static s8 prev_css_active_port_2 = -1;
    static s8 prev_css_port_character_kind[4] = {-1, -1, -1, -1};
    static u8 prev_css_port_slot_type[4] = {0xFF, 0xFF, 0xFF, 0xFF};
    static u8 prev_css_port_color[4] = {0xFF, 0xFF, 0xFF, 0xFF};
    static u8 prev_css_port_slot[4] = {0xFF, 0xFF, 0xFF, 0xFF};
    static u8 prev_css_door_state[4] = {0xFF, 0xFF, 0xFF, 0xFF};
    static u32 prev_css_cursor_ptr[4] = {0, 0, 0, 0};
    static u8 prev_css_cursor_state[4] = {0xFF, 0xFF, 0xFF, 0xFF};
    static u8 prev_css_cursor_grab[4] = {0xFF, 0xFF, 0xFF, 0xFF};
    static u32 prev_css_cursor_x_bits[4] = {0, 0, 0, 0};
    static u32 prev_css_cursor_y_bits[4] = {0, 0, 0, 0};
    static u32 prev_css_tag_data_ptr[4] = {0, 0, 0, 0};
    static u8 prev_css_tag_state[4] = {0xFF, 0xFF, 0xFF, 0xFF};
    static u32 prev_sss_ptr = 0xFFFFFFFF;
    static u8 prev_sss_slot = 0xFF;
    static u8 prev_sss_confirm = 0xFF;
    static u8 prev_sss_force = 0xFF;
    static u8 prev_sss_start = 0xFF;
    static u8 prev_sss_page = 0xFF;
    static u8 prev_sss_random_menu_page = 0xFF;
    static u32 prev_sss_lockout = 0xFFFFFFFF;
    static std::optional<u8> prev_sss_stage_select_load_id;
    static std::optional<s8> prev_sss_cursor_x;
    static std::optional<s8> prev_sss_cursor_y;
    static std::optional<u32> prev_sss_cursor_world_x_bits;
    static std::optional<u32> prev_sss_cursor_world_y_bits;
    static std::optional<u32> prev_sss_selected_slot_world_x_bits;
    static std::optional<u32> prev_sss_selected_slot_world_y_bits;
    static std::optional<u32> prev_sss_cursor_snap_delta_x_bits;
    static std::optional<u32> prev_sss_cursor_snap_delta_y_bits;
    static std::optional<u8> prev_sss_cursor_snap_applied;
    static std::optional<u8> prev_sss_object_state_0;
    static std::optional<u8> prev_sss_object_state_1;
    static std::optional<u8> prev_sss_object_state_2;
    static std::optional<std::string> prev_sss_object_window_hex;
    static u32 prev_sss_trigger_word = 0xFFFFFFFF;
    static u8 prev_sss_move_latch = 0xFF;
    static u8 prev_sss_confirm_latch = 0xFF;
    static std::optional<u8> prev_sss_slot_visibility_raw;
    static u8 prev_sss_accept_gate = 0xFF;
    static u8 prev_sss_scene_pending_raw = 0xFF;
    static u8 prev_sss_pending_major_raw = 0xFF;
    static u8 prev_sss_pending_minor_raw = 0xFF;
    static u64 prev_custom_stage_metadata_hash = 0;
    static u64 prev_meta_stage_bundle_hash = 0;
    static u64 prev_meta_stage_runtime_hash = 0;
    static u64 prev_startup_redirect_state_hash = 0;
    static u64 prev_sss_editor_entry_state_hash = 0;
    static u64 prev_stage_editor_state_hash = 0;
    static bool stage_editor_pending_freeze_tracking = false;
    static bool stage_editor_pending_freeze_timer_captured = false;
    static bool stage_editor_pending_freeze_motion_captured = false;
    static bool stage_editor_pending_freeze_timer_stable = true;
    static bool stage_editor_pending_freeze_motion_stable = true;
    static bool stage_editor_pending_freeze_fighters_stable = true;
    static u32 stage_editor_pending_freeze_request_frame = 0;
    static u32 stage_editor_pending_freeze_probe_start_frame = 0;
    static u32 stage_editor_pending_freeze_observed_frames = 0;
    static u32 stage_editor_pending_freeze_timer_seconds = 0;
    static u16 stage_editor_pending_freeze_timer_frames = 0;
    static u16 stage_editor_pending_freeze_motion_frame = 0;
    static u8 stage_editor_pending_freeze_fighter_count = 0;
    static std::array<u32, 4> stage_editor_pending_freeze_fighter_ptrs{};
    static std::array<u32, 4> stage_editor_pending_freeze_fighter_x_bits{};
    static std::array<u32, 4> stage_editor_pending_freeze_fighter_y_bits{};
    static std::array<u32, 4> stage_editor_pending_freeze_fighter_velocity_x_bits{};
    static std::array<u32, 4> stage_editor_pending_freeze_fighter_velocity_y_bits{};
    static std::array<u32, 4> stage_editor_pending_freeze_fighter_action_states{};
    static bool stage_editor_freeze_tracking = false;
    static bool stage_editor_freeze_invariant_holds = true;
    static bool stage_editor_freeze_timer_captured = false;
    static bool stage_editor_freeze_motion_captured = false;
    static bool stage_editor_freeze_probes_ready_from_start = false;
    static bool stage_editor_freeze_proof_ready = false;
    static u32 stage_editor_freeze_start_frame = 0;
    static u32 stage_editor_freeze_last_emit_frame = 0;
    static u32 stage_editor_freeze_verified_frames = 0;
    static u32 stage_editor_freeze_timer_seconds = 0;
    static u16 stage_editor_freeze_timer_frames = 0;
    static u16 stage_editor_freeze_motion_frame = 0;
    static u8 stage_editor_freeze_fighter_count = 0;
    static std::array<u32, 4> stage_editor_freeze_fighter_ptrs{};
    static std::array<u32, 4> stage_editor_freeze_fighter_x_bits{};
    static std::array<u32, 4> stage_editor_freeze_fighter_y_bits{};
    static u64 prev_external_stage_runtime_hash = 0;
    static u32 prev_minor_scene_leave_latch = 0xFFFFFFFF;
    static u32 prev_main_menu_source_address = 0;
    static u8 prev_main_menu_kind = 0xFF;
    static u8 prev_main_menu_prev_kind = 0xFF;
    static u16 prev_main_menu_hovered_selection = 0xFFFF;
    static u8 prev_main_menu_confirmed_selection = 0xFF;
    static u8 prev_main_menu_entering = 0xFF;
    static u8 prev_main_menu_scene_pending = 0xFF;
    static u64 prev_main_menu_buttons = 0;
    static u8 prev_custom_settings_menu_open = 0xFF;
    static u8 prev_retro_melee_enabled = 0xFF;
    static u8 prev_randomized_stage_music_enabled = 0xFF;
    static std::optional<u32> prev_rumble_settings_word;
    static std::optional<u32> prev_random_stage_mask;
    static std::optional<u32> prev_random_stage_selection_count;
    static std::optional<u8> latched_match_stage_select_load_id;
    static std::optional<u8> latched_match_internal_stage_id;
    static std::optional<u8> latched_match_custom_stage_sss_slot;
    static std::optional<std::string> latched_match_custom_stage_dat_path;
    static const char* active_match_scene_key = nullptr;
    static u32 match_start_frame = 0;
    static std::optional<u64> active_stage_runtime_signature;
    static std::optional<u64> active_stage_runtime_live_state_hash;
    static std::optional<bool> active_stage_runtime_live_state_valid;
    static u32 active_stage_runtime_emit_frame = 0;
    static u32 prev_p1 = 0;
    static u32 prev_p2 = 0;
    static bool launch_context_emitted = false;

    const u64 requested_runtime_reset_generation =
        s_agent_runtime_reset_generation.load(std::memory_order_relaxed);
    if (observed_runtime_reset_generation != requested_runtime_reset_generation)
    {
      observed_runtime_reset_generation = requested_runtime_reset_generation;
      prev_heart = 0xFFFFFFFF;
      prev_heart2 = 0xFFFFFFFF;
      prev_css = 0xFFFFFFFF;
      prev_css_event_state = 0xFFFFFFFF;
      prev_css_event_ptr = 0xFFFFFFFF;
      prev_css_event_door_count = 0xFF;
      prev_css_match_type = 0xFF;
      prev_css_pending_scene_change = 0xFF;
      prev_css_transition_request = 0xFF;
      prev_css_start_enabled = 0xFF;
      prev_css_active_port_1 = -1;
      prev_css_active_port_2 = -1;
      std::fill(std::begin(prev_css_port_character_kind), std::end(prev_css_port_character_kind),
                static_cast<s8>(-1));
      std::fill(std::begin(prev_css_port_slot_type), std::end(prev_css_port_slot_type), 0xFF);
      std::fill(std::begin(prev_css_port_color), std::end(prev_css_port_color), 0xFF);
      std::fill(std::begin(prev_css_port_slot), std::end(prev_css_port_slot), 0xFF);
      std::fill(std::begin(prev_css_door_state), std::end(prev_css_door_state), 0xFF);
      std::fill(std::begin(prev_css_cursor_ptr), std::end(prev_css_cursor_ptr), 0U);
      std::fill(std::begin(prev_css_cursor_state), std::end(prev_css_cursor_state), 0xFF);
      std::fill(std::begin(prev_css_cursor_grab), std::end(prev_css_cursor_grab), 0xFF);
      std::fill(std::begin(prev_css_cursor_x_bits), std::end(prev_css_cursor_x_bits), 0U);
      std::fill(std::begin(prev_css_cursor_y_bits), std::end(prev_css_cursor_y_bits), 0U);
      std::fill(std::begin(prev_css_tag_data_ptr), std::end(prev_css_tag_data_ptr), 0U);
      std::fill(std::begin(prev_css_tag_state), std::end(prev_css_tag_state), 0xFF);
      prev_sss_ptr = 0xFFFFFFFF;
      prev_sss_slot = 0xFF;
      prev_sss_confirm = 0xFF;
      prev_sss_force = 0xFF;
      prev_sss_start = 0xFF;
      prev_sss_page = 0xFF;
      prev_sss_random_menu_page = 0xFF;
      prev_sss_lockout = 0xFFFFFFFF;
      prev_sss_stage_select_load_id.reset();
      prev_sss_cursor_x.reset();
      prev_sss_cursor_y.reset();
      prev_sss_cursor_world_x_bits.reset();
      prev_sss_cursor_world_y_bits.reset();
      prev_sss_selected_slot_world_x_bits.reset();
      prev_sss_selected_slot_world_y_bits.reset();
      prev_sss_cursor_snap_delta_x_bits.reset();
      prev_sss_cursor_snap_delta_y_bits.reset();
      prev_sss_cursor_snap_applied.reset();
      prev_sss_object_state_0.reset();
      prev_sss_object_state_1.reset();
      prev_sss_object_state_2.reset();
      prev_sss_object_window_hex.reset();
      prev_sss_trigger_word = 0xFFFFFFFF;
      prev_sss_move_latch = 0xFF;
      prev_sss_confirm_latch = 0xFF;
      prev_sss_slot_visibility_raw.reset();
      prev_sss_accept_gate = 0xFF;
      prev_sss_scene_pending_raw = 0xFF;
      prev_sss_pending_major_raw = 0xFF;
      prev_sss_pending_minor_raw = 0xFF;
      prev_custom_stage_metadata_hash = 0;
      prev_meta_stage_bundle_hash = 0;
      prev_meta_stage_runtime_hash = 0;
      prev_startup_redirect_state_hash = 0;
      prev_sss_editor_entry_state_hash = 0;
      prev_stage_editor_state_hash = 0;
      stage_editor_pending_freeze_tracking = false;
      stage_editor_pending_freeze_timer_captured = false;
      stage_editor_pending_freeze_motion_captured = false;
      stage_editor_pending_freeze_timer_stable = true;
      stage_editor_pending_freeze_motion_stable = true;
      stage_editor_pending_freeze_fighters_stable = true;
      stage_editor_pending_freeze_request_frame = 0;
      stage_editor_pending_freeze_probe_start_frame = 0;
      stage_editor_pending_freeze_observed_frames = 0;
      stage_editor_pending_freeze_timer_seconds = 0;
      stage_editor_pending_freeze_timer_frames = 0;
      stage_editor_pending_freeze_motion_frame = 0;
      stage_editor_pending_freeze_fighter_count = 0;
      stage_editor_pending_freeze_fighter_ptrs.fill(0);
      stage_editor_pending_freeze_fighter_x_bits.fill(0);
      stage_editor_pending_freeze_fighter_y_bits.fill(0);
      stage_editor_pending_freeze_fighter_velocity_x_bits.fill(0);
      stage_editor_pending_freeze_fighter_velocity_y_bits.fill(0);
      stage_editor_pending_freeze_fighter_action_states.fill(0);
      stage_editor_freeze_tracking = false;
      stage_editor_freeze_invariant_holds = true;
      stage_editor_freeze_timer_captured = false;
      stage_editor_freeze_motion_captured = false;
      stage_editor_freeze_probes_ready_from_start = false;
      stage_editor_freeze_proof_ready = false;
      stage_editor_freeze_start_frame = 0;
      stage_editor_freeze_last_emit_frame = 0;
      stage_editor_freeze_verified_frames = 0;
      stage_editor_freeze_timer_seconds = 0;
      stage_editor_freeze_timer_frames = 0;
      stage_editor_freeze_motion_frame = 0;
      stage_editor_freeze_fighter_count = 0;
      stage_editor_freeze_fighter_ptrs.fill(0);
      stage_editor_freeze_fighter_x_bits.fill(0);
      stage_editor_freeze_fighter_y_bits.fill(0);
      prev_external_stage_runtime_hash = 0;
      prev_minor_scene_leave_latch = 0xFFFFFFFF;
      prev_main_menu_source_address = 0;
      prev_main_menu_kind = 0xFF;
      prev_main_menu_prev_kind = 0xFF;
      prev_main_menu_hovered_selection = 0xFFFF;
      prev_main_menu_confirmed_selection = 0xFF;
      prev_main_menu_entering = 0xFF;
      prev_main_menu_scene_pending = 0xFF;
      prev_main_menu_buttons = 0;
      prev_custom_settings_menu_open = 0xFF;
      prev_retro_melee_enabled = 0xFF;
      prev_randomized_stage_music_enabled = 0xFF;
      prev_rumble_settings_word.reset();
      prev_random_stage_mask.reset();
      prev_random_stage_selection_count.reset();
      latched_match_stage_select_load_id.reset();
      latched_match_internal_stage_id.reset();
      latched_match_custom_stage_sss_slot.reset();
      latched_match_custom_stage_dat_path.reset();
      active_match_scene_key = nullptr;
      match_start_frame = 0;
      active_stage_runtime_signature.reset();
      active_stage_runtime_live_state_hash.reset();
      active_stage_runtime_live_state_valid.reset();
      active_stage_runtime_emit_frame = 0;
      prev_p1 = 0;
      prev_p2 = 0;
      std::fill(std::begin(ready_edge_seen), std::end(ready_edge_seen), false);
    }
	    frame++;
    s_agent_last_observed_frame.store(frame, std::memory_order_relaxed);
	    Pad::FrameTick();
	    auto& mem = system.GetMemory();
    const AgentMeleeOffsets& symbol_offsets = GetAgentMeleeOffsets();
    AgentMeleeOffsets melee_offsets = symbol_offsets;
    if (!launch_context_emitted)
    {
      EmitAgentLaunchContextTelemetry(frame, symbol_offsets);
      launch_context_emitted = true;
    }
    if (!melee_offsets.valid_for_guest_reads)
      return;
    // Resolve afresh: scene-pool teardown clears these pointers and reentry may move them.
    const auto resolve_meta_array = [&](u32 symbol, u32 symbol_size, u32 size, u32 alignment) {
      return ResolveAgentMetaArray(
          symbol, symbol_size, size, alignment, [&](u32 ptr) { return mem.Read_U32(ptr); },
          [](u32 ptr, u32 size) {
            return ptr >= 0x80000000 && ptr < 0x81800000 && size <= 0x81800000 - ptr;
          });
    };

    // Read only the active span: old inline arrays and old pointer pools retain
    // their smaller allocation, while shaped packages grow into a separate arena.
    u32 runtime_line_span = 3072;
    if (symbol_offsets.custom_meta_runtime_collision_line_count != 0)
    {
      const u32 address = symbol_offsets.custom_meta_runtime_collision_line_count;
      runtime_line_span = address >= 0x80000000 && address <= 0x81800000 - sizeof(u16) ?
                              mem.Read_U16(address) : 0;
      if (runtime_line_span > kAgentMetaStageMaxCollisionLines)
        runtime_line_span = 0;
    }
    const auto resolve_meta_line_array = [&](u32 symbol, u32 symbol_size, u32 width) {
      return runtime_line_span == 0 ? 0 :
          resolve_meta_array(symbol, symbol_size, runtime_line_span * width, width);
    };

    melee_offsets.custom_meta_runtime_line_package_index = resolve_meta_line_array(
        symbol_offsets.custom_meta_runtime_line_package_index,
        symbol_offsets.custom_meta_runtime_line_package_index_size, 2);
    melee_offsets.custom_meta_runtime_line_component_index = resolve_meta_line_array(
        symbol_offsets.custom_meta_runtime_line_component_index,
        symbol_offsets.custom_meta_runtime_line_component_index_size, 2);
    melee_offsets.custom_meta_runtime_line_clone_slot = resolve_meta_line_array(
        symbol_offsets.custom_meta_runtime_line_clone_slot,
        symbol_offsets.custom_meta_runtime_line_clone_slot_size, 2);
    melee_offsets.custom_meta_runtime_line_joint_index = resolve_meta_line_array(
        symbol_offsets.custom_meta_runtime_line_joint_index,
        symbol_offsets.custom_meta_runtime_line_joint_index_size, 2);
    melee_offsets.custom_meta_runtime_component_surface = resolve_meta_array(
        symbol_offsets.custom_meta_runtime_component_surface,
        symbol_offsets.custom_meta_runtime_component_surface_size, 1024, 2);
    melee_offsets.custom_meta_runtime_component_surface_valid = resolve_meta_array(
        symbol_offsets.custom_meta_runtime_component_surface_valid,
        symbol_offsets.custom_meta_runtime_component_surface_valid_size, 128, 1);
    melee_offsets.custom_meta_runtime_clone_surface = resolve_meta_array(
        symbol_offsets.custom_meta_runtime_clone_surface,
        symbol_offsets.custom_meta_runtime_clone_surface_size, 264, 2);
    melee_offsets.custom_meta_runtime_clone_surface_valid = resolve_meta_array(
        symbol_offsets.custom_meta_runtime_clone_surface_valid,
        symbol_offsets.custom_meta_runtime_clone_surface_valid_size, 33, 1);
    melee_offsets.custom_meta_runtime_line_ledge_endpoints = resolve_meta_line_array(
        symbol_offsets.custom_meta_runtime_line_ledge_endpoints,
        symbol_offsets.custom_meta_runtime_line_ledge_endpoints_size, 1);

	    LoadQueuedAgentActions(action_queues);

    const u32 db_count = melee_offsets.source_linked ? 0 : mem.Read_U32(0x80004B20);
    const u32 db_r31 = melee_offsets.source_linked ? 0 : mem.Read_U32(0x80004B24);
    const u32 sd_count = melee_offsets.source_linked ? 0 : mem.Read_U32(0x80004B28);
    const u32 resolver_heart = mem.Read_U32(melee_offsets.game_state);
    const u8 resolver_major = static_cast<u8>((resolver_heart >> 24) & 0xFF);
    const u8 resolver_minor = static_cast<u8>(resolver_heart & 0xFF);
    const bool resolver_in_training_match = resolver_major == 0x1C && resolver_minor == 0x02;
    static u32 cached_fighter_data[4] = {0, 0, 0, 0};
    static u64 last_direct_fighter_scan_frame = 0;
    static u64 observed_fighter_resolver_reset_generation = 0;
    static bool fighter_resolver_probe_emitted = false;
    if (observed_fighter_resolver_reset_generation != requested_runtime_reset_generation)
    {
      observed_fighter_resolver_reset_generation = requested_runtime_reset_generation;
      std::fill(std::begin(cached_fighter_data), std::end(cached_fighter_data), 0U);
      last_direct_fighter_scan_frame = 0;
      fighter_resolver_probe_emitted = false;
    }
    const auto read_resolver_f32 = [&](u32 address) -> float {
      const u32 raw = mem.Read_U32(address);
      float value;
      std::memcpy(&value, &raw, sizeof(value));
      return value;
    };
    const auto looks_like_fighter_data = [&](u32 fighter_data) -> bool {
      if (fighter_data < 0x80000000 || fighter_data >= 0x81800000)
        return false;
      const u32 fighter_gobj = mem.Read_U32(fighter_data + 0x00);
      if (fighter_gobj < 0x80000000 || fighter_gobj >= 0x81800000)
        return false;
      if (mem.Read_U16(fighter_gobj + 0x00) != 4)
        return false;
      if (mem.Read_U32(fighter_gobj + 0x2C) != fighter_data)
        return false;
      const u32 fighter_kind = mem.Read_U32(fighter_data + 0x04);
      const u8 fighter_player_id = mem.Read_U8(fighter_data + 0x0C);
      const u32 motion_id = mem.Read_U32(fighter_data + 0x10);
      const float vel_x = read_resolver_f32(fighter_data + 0x80);
      const float vel_y = read_resolver_f32(fighter_data + 0x84);
      const float pos_x = read_resolver_f32(fighter_data + 0xB0);
      const float pos_y = read_resolver_f32(fighter_data + 0xB4);
      const u32 ground_or_air = mem.Read_U32(fighter_data + 0xE0);
      return fighter_kind <= 33 && fighter_player_id < 4 && motion_id <= 0x1000 &&
             ground_or_air <= 1 &&
             std::isfinite(vel_x) && std::isfinite(vel_y) && std::abs(vel_x) < 10000.0f &&
             std::abs(vel_y) < 10000.0f &&
             std::isfinite(pos_x) && std::isfinite(pos_y) && std::abs(pos_x) < 10000.0f &&
             std::abs(pos_y) < 10000.0f;
    };
    const auto valid_fighter_data = [&](u32 fighter_data) -> bool {
      return looks_like_fighter_data(fighter_data);
    };
    const auto fighter_data_from_gobj = [&](u32 player_gobj) -> u32 {
      if (player_gobj < 0x80000000 || player_gobj >= 0x81800000)
        return 0;
      const u32 fighter_data = mem.Read_U32(player_gobj + 0x2C);
      return looks_like_fighter_data(fighter_data) ? fighter_data : 0;
    };
    const auto fighter_data_from_gobj_array = [&](u32 array_symbol, int player_index) -> u32 {
      const u32 gobj_array = mem.Read_U32(array_symbol);
      if (gobj_array < 0x80000000 || gobj_array >= 0x81800000)
        return 0;
      for (int slot = 0; slot < 32; ++slot)
      {
        u32 fighter_gobj = mem.Read_U32(gobj_array + static_cast<u32>(slot) * 4);
        for (int count = 0; count < 64; ++count)
        {
          if (fighter_gobj < 0x80000000 || fighter_gobj >= 0x81800000)
            break;
          const u32 fighter_data = fighter_data_from_gobj(fighter_gobj);
          if (fighter_data != 0 && mem.Read_U8(fighter_data + 0x0C) == player_index)
            return fighter_data;
          fighter_gobj = mem.Read_U32(fighter_gobj + 0x08);
        }
      }
      return 0;
    };
    const auto fighter_data_from_static_player = [&](u32 static_player) -> u32 {
      for (const u32 player_gobj_addr : {static_player + 0xB0, static_player + 0xB4})
      {
        const u32 fighter_data = fighter_data_from_gobj(mem.Read_U32(player_gobj_addr));
        if (fighter_data != 0)
          return fighter_data;
      }
      return 0;
    };
    const auto resolve_fighter_data = [&](int player_index) -> u32 {
      if (player_index < 0 || player_index >= 4)
        return 0;
      if (resolver_in_training_match && prev_css_port_slot_type[player_index] == 3)
        return 0;
      if (valid_fighter_data(cached_fighter_data[player_index]))
        return cached_fighter_data[player_index];

      for (const u32 gobj_array_symbol :
           {melee_offsets.gobj_entities, melee_offsets.gobj_p_link_low,
            melee_offsets.gobj_gx_link_high, melee_offsets.gobj_gx_link_low})
      {
        const u32 gobj_list_fighter_data =
            fighter_data_from_gobj_array(gobj_array_symbol, player_index);
        if (gobj_list_fighter_data != 0)
        {
          cached_fighter_data[player_index] = gobj_list_fighter_data;
          return gobj_list_fighter_data;
        }
      }

      if (player_index == 0 && db_r31 >= 0x80000000 && db_r31 < 0x81800000)
      {
        if (valid_fighter_data(db_r31))
        {
          cached_fighter_data[player_index] = db_r31;
          return db_r31;
        }
      }

      const u32 static_player =
          melee_offsets.player_slots + static_cast<u32>(player_index) * 0xE90;
      for (const u32 player_gobj_addr : {static_player + 0xB0, static_player + 0xB4})
      {
        const u32 fighter_data = fighter_data_from_gobj(mem.Read_U32(player_gobj_addr));
        if (fighter_data != 0)
        {
          cached_fighter_data[player_index] = fighter_data;
          return fighter_data;
        }
      }

      if (!resolver_in_training_match)
        return 0;

      if (last_direct_fighter_scan_frame == 0)
      {
        last_direct_fighter_scan_frame = frame;
        for (u32 fighter_data = 0x80000000; fighter_data < 0x81800000; fighter_data += 4)
        {
          if (!looks_like_fighter_data(fighter_data))
            continue;
          const u8 fighter_player_id = mem.Read_U8(fighter_data + 0x0C);
          if (prev_css_port_slot_type[fighter_player_id] == 3)
            continue;
          cached_fighter_data[fighter_player_id] = fighter_data;
        }
        if (valid_fighter_data(cached_fighter_data[player_index]))
          return cached_fighter_data[player_index];

        const s8 expected_character = prev_css_port_character_kind[player_index];
        const u8 expected_slot_type = prev_css_port_slot_type[player_index];
        for (u32 static_player_candidate = 0x80000000; static_player_candidate < 0x81800000;
             static_player_candidate += 4)
        {
          if (expected_character >= 0 &&
              mem.Read_U32(static_player_candidate + 0x04) != static_cast<u32>(expected_character))
            continue;
          if (expected_slot_type != 0xFF &&
              mem.Read_U32(static_player_candidate + 0x08) != expected_slot_type)
            continue;
          const u32 fighter_data = fighter_data_from_static_player(static_player_candidate);
          if (fighter_data != 0)
          {
            cached_fighter_data[player_index] = fighter_data;
            return fighter_data;
          }
        }
      }
      if (resolver_in_training_match && player_index == 1 && !fighter_resolver_probe_emitted &&
          match_start_frame != 0 && frame - match_start_frame >= 120)
      {
        fighter_resolver_probe_emitted = true;
        const u32 entities = mem.Read_U32(melee_offsets.gobj_entities);
        const auto probe_pointer_or_null = [](u32 ptr) {
          return ptr >= 0x80000000 && ptr < 0x81800000 ? fmt::format("\"0x{:08x}\"", ptr) :
                                                         std::string("null");
        };
        const auto gobj_summary = [&](u32 gobj) {
          if (gobj < 0x80000000 || gobj >= 0x81800000)
          {
            return fmt::format(
                "{{\"gobj\":{},\"classifier\":null,\"p_link\":null,\"next\":null,"
                "\"hsd_obj\":null,\"user_data\":null,\"user_data_valid\":false}}",
                probe_pointer_or_null(gobj));
          }
          const u32 user_data = mem.Read_U32(gobj + 0x2C);
          return fmt::format(
              "{{\"gobj\":{},\"classifier\":{},\"p_link\":{},\"next\":{},"
              "\"hsd_obj\":{},\"user_data\":{},\"user_data_valid\":{}}}",
              probe_pointer_or_null(gobj), mem.Read_U16(gobj + 0x00), mem.Read_U8(gobj + 0x02),
              probe_pointer_or_null(mem.Read_U32(gobj + 0x08)),
              probe_pointer_or_null(mem.Read_U32(gobj + 0x28)), probe_pointer_or_null(user_data),
              looks_like_fighter_data(user_data) ? "true" : "false");
        };
        std::string list_json = "[";
        if (entities >= 0x80000000 && entities < 0x81800000)
        {
          for (int slot = 0; slot < 24; ++slot)
          {
            if (slot != 0)
              list_json += ",";
            const u32 gobj = mem.Read_U32(entities + static_cast<u32>(slot) * 4);
            list_json += fmt::format("{{\"slot\":{},\"head\":{},\"summary\":{}}}", slot,
                                     probe_pointer_or_null(gobj), gobj_summary(gobj));
          }
        }
        list_json += "]";
        EmitAgentTelemetry(
            "fighter.resolver_probe", frame,
            fmt::format(
                "{{\"player_index\":{},\"gobj_entities_symbol\":{},\"gobj_entities_ptr\":{},"
                "\"list_heads\":{}}}",
                player_index, probe_pointer_or_null(melee_offsets.gobj_entities),
                probe_pointer_or_null(entities), list_json));
      }
      return 0;
    };
    const auto read_f32 = [&](u32 address) -> float {
      const u32 raw = mem.Read_U32(address);
      float value;
      std::memcpy(&value, &raw, sizeof(value));
      return value;
    };
    const auto read_s16 = [&](u32 address) {
      return static_cast<s16>(mem.Read_U16(address));
    };
    const auto resolve_meta_stage_floor_traction =
        [&](int floor_line_id) -> std::optional<AgentMetaStageLineTraction> {
      static constexpr u32 kAgentMetaStageBundleMagicGRCB = 0x47524342;
      static constexpr u32 kAgentMetaStagePackageMagicGRCS = 0x47524353;
      static constexpr u32 kAgentMetaStageBundleHeaderSize = 36;
      static constexpr u32 kAgentMetaStagePackageHeaderSize = 84;
      static constexpr u32 kAgentMetaStageBundleStageRecordSize = 48;
      static constexpr u32 kAgentMetaStageComponentRecordSize = 64;
      static constexpr u32 kAgentMetaStageLineRecordSize = 16;
      static constexpr u16 kAgentMetaStageNoIndex = 0xFFFF;
      static constexpr u16 kAgentMetaStageMaxRuntimeComponents = 128;
      static constexpr u16 kAgentMetaStageMaxRuntimeClones = 33;
      static constexpr u32 kAgentMetaStageSurfaceStateSize = 8;
      const auto agent_is_valid_ptr = [](u32 ptr) {
        return ptr >= 0x80000000 && ptr < 0x81800000;
      };
      const auto agent_is_valid_range = [&](u32 ptr, u32 size) {
        return agent_is_valid_ptr(ptr) && size <= 0x81800000 - ptr;
      };
      if (floor_line_id < 0 || floor_line_id > 0xFFFF)
        return std::nullopt;
      if (melee_offsets.custom_meta_runtime_stage_active == 0 ||
          melee_offsets.custom_meta_bundle_buffer == 0 ||
          melee_offsets.custom_meta_bundle_size == 0 ||
          melee_offsets.custom_meta_selected_bundle_stage_index == 0 ||
          melee_offsets.custom_meta_bundle_ready == 0)
      {
        return std::nullopt;
      }
      if (!agent_is_valid_range(melee_offsets.custom_meta_runtime_stage_active, sizeof(u8)) ||
          !agent_is_valid_range(melee_offsets.custom_meta_bundle_ready, sizeof(u8)) ||
          !agent_is_valid_range(melee_offsets.custom_meta_bundle_size, sizeof(u32)) ||
          !agent_is_valid_range(melee_offsets.custom_meta_selected_bundle_stage_index,
                                sizeof(u16)))
      {
        return std::nullopt;
      }
      if (mem.Read_U8(melee_offsets.custom_meta_runtime_stage_active) == 0 ||
          mem.Read_U8(melee_offsets.custom_meta_bundle_ready) == 0)
      {
        return std::nullopt;
      }

      const u32 buffer = melee_offsets.custom_meta_bundle_buffer;
      const u32 bundle_size = mem.Read_U32(melee_offsets.custom_meta_bundle_size);
      const u16 bundle_stage_index =
          mem.Read_U16(melee_offsets.custom_meta_selected_bundle_stage_index);
      if (bundle_size < kAgentMetaStageBundleHeaderSize ||
          bundle_size > kAgentMetaStageBundleMaxSize ||
          !agent_is_valid_range(buffer, kAgentMetaStageBundleHeaderSize))
      {
        return std::nullopt;
      }
      const u32 bundle_magic = mem.Read_U32(buffer + 0x00);
      const u16 bundle_version = mem.Read_U16(buffer + 0x04);
      const u16 bundle_header_size = mem.Read_U16(buffer + 0x06);
      const u32 bundle_total_size = mem.Read_U32(buffer + 0x08);
      const u16 bundle_stage_count = mem.Read_U16(buffer + 0x0C);
      const u32 bundle_records_offset = mem.Read_U32(buffer + 0x14);
      const u32 bundle_packages_offset = mem.Read_U32(buffer + 0x20);
      if (bundle_magic != kAgentMetaStageBundleMagicGRCB || bundle_version != 1 ||
          bundle_header_size != kAgentMetaStageBundleHeaderSize ||
          bundle_total_size != bundle_size || bundle_stage_count == 0 ||
          bundle_stage_index >= bundle_stage_count ||
          bundle_records_offset < kAgentMetaStageBundleHeaderSize ||
          bundle_records_offset > bundle_size ||
          bundle_packages_offset > bundle_size)
      {
        return std::nullopt;
      }
      const u32 stage_record_span =
          static_cast<u32>(bundle_stage_index) * kAgentMetaStageBundleStageRecordSize;
      if (stage_record_span > bundle_size - bundle_records_offset)
        return std::nullopt;
      const u32 stage_record_offset = bundle_records_offset + stage_record_span;
      if (kAgentMetaStageBundleStageRecordSize > bundle_size - stage_record_offset ||
          !agent_is_valid_range(buffer + stage_record_offset,
                                kAgentMetaStageBundleStageRecordSize))
      {
        return std::nullopt;
      }
      const u32 package_offset = mem.Read_U32(buffer + stage_record_offset + 0x10);
      const u32 package_size = mem.Read_U32(buffer + stage_record_offset + 0x14);
      if (package_offset < bundle_packages_offset ||
          package_size < kAgentMetaStagePackageHeaderSize ||
          package_offset > bundle_size ||
          package_size > bundle_size - package_offset ||
          !agent_is_valid_range(buffer + package_offset, kAgentMetaStagePackageHeaderSize))
      {
        return std::nullopt;
      }

      const u32 package_address = buffer + package_offset;
      const u32 package_magic = mem.Read_U32(package_address + 0x00);
      const u16 package_version = mem.Read_U16(package_address + 0x04);
      const u16 package_header_size = mem.Read_U16(package_address + 0x06);
      const u32 package_total_size = mem.Read_U32(package_address + 0x08);
      const u16 package_component_count = mem.Read_U16(package_address + 0x0C);
      const u16 package_line_count = mem.Read_U16(package_address + 0x12);
      const u32 package_components_offset = mem.Read_U32(package_address + 0x28);
      const u32 package_lines_offset = mem.Read_U32(package_address + 0x34);
      if (package_magic != kAgentMetaStagePackageMagicGRCS ||
          (package_version != 5 && package_version != 6 && package_version != 7) ||
          package_header_size != kAgentMetaStagePackageHeaderSize ||
          package_total_size != package_size ||
          package_total_size < kAgentMetaStagePackageHeaderSize ||
          package_components_offset < kAgentMetaStagePackageHeaderSize ||
          package_lines_offset < kAgentMetaStagePackageHeaderSize ||
          package_components_offset > package_total_size ||
          package_lines_offset > package_total_size ||
          package_component_count >
              (package_total_size - package_components_offset) /
                  kAgentMetaStageComponentRecordSize ||
          package_line_count >
              (package_total_size - package_lines_offset) / kAgentMetaStageLineRecordSize)
      {
        return std::nullopt;
      }
      const u16 runtime_line_index = static_cast<u16>(floor_line_id);
      u16 package_line_index = runtime_line_index;
      u16 component_index = kAgentMetaStageNoIndex;
      u16 clone_slot = kAgentMetaStageNoIndex;
      u16 joint_index = kAgentMetaStageNoIndex;
      const bool has_runtime_line_mapping =
          melee_offsets.custom_meta_runtime_collision_line_count != 0 &&
          melee_offsets.custom_meta_runtime_line_package_index != 0 &&
          melee_offsets.custom_meta_runtime_line_component_index != 0 &&
          melee_offsets.custom_meta_runtime_line_clone_slot != 0 &&
          melee_offsets.custom_meta_runtime_line_joint_index != 0;
      if (symbol_offsets.custom_meta_runtime_line_package_index != 0 && !has_runtime_line_mapping)
        return std::nullopt;
      if (has_runtime_line_mapping)
      {
        const u16 runtime_line_count =
            mem.Read_U16(melee_offsets.custom_meta_runtime_collision_line_count);
        if (runtime_line_count > kAgentMetaStageMaxCollisionLines ||
            runtime_line_index >= runtime_line_count ||
            !agent_is_valid_range(
                melee_offsets.custom_meta_runtime_line_package_index,
                static_cast<u32>(runtime_line_count) * sizeof(u16)) ||
            !agent_is_valid_range(
                melee_offsets.custom_meta_runtime_line_component_index,
                static_cast<u32>(runtime_line_count) * sizeof(u16)) ||
            !agent_is_valid_range(
                melee_offsets.custom_meta_runtime_line_clone_slot,
                static_cast<u32>(runtime_line_count) * sizeof(u16)) ||
            !agent_is_valid_range(
                melee_offsets.custom_meta_runtime_line_joint_index,
                static_cast<u32>(runtime_line_count) * sizeof(u16)))
          return std::nullopt;
        package_line_index = mem.Read_U16(
            melee_offsets.custom_meta_runtime_line_package_index +
            static_cast<u32>(runtime_line_index) * sizeof(u16));
        component_index = mem.Read_U16(
            melee_offsets.custom_meta_runtime_line_component_index +
            static_cast<u32>(runtime_line_index) * sizeof(u16));
        clone_slot = mem.Read_U16(melee_offsets.custom_meta_runtime_line_clone_slot +
                                  static_cast<u32>(runtime_line_index) * sizeof(u16));
        joint_index = mem.Read_U16(melee_offsets.custom_meta_runtime_line_joint_index +
                                   static_cast<u32>(runtime_line_index) * sizeof(u16));
      }
      if (package_line_index >= package_line_count)
        return std::nullopt;
      const u32 line_offset =
          package_lines_offset +
          static_cast<u32>(package_line_index) * kAgentMetaStageLineRecordSize;
      if (kAgentMetaStageLineRecordSize > package_total_size - line_offset ||
          !agent_is_valid_range(package_address + line_offset, kAgentMetaStageLineRecordSize))
      {
        return std::nullopt;
      }
      const u16 package_component_index =
          mem.Read_U16(package_address + line_offset + 0x0C);
      if (!has_runtime_line_mapping)
        component_index = package_component_index;
      if (component_index == kAgentMetaStageNoIndex ||
          component_index >= package_component_count)
      {
        return std::nullopt;
      }
      const u32 component_offset =
          package_components_offset +
          static_cast<u32>(component_index) * kAgentMetaStageComponentRecordSize;
      if (kAgentMetaStageComponentRecordSize > package_total_size - component_offset ||
          !agent_is_valid_range(package_address + component_offset,
                                kAgentMetaStageComponentRecordSize))
      {
        return std::nullopt;
      }
      if (melee_offsets.custom_meta_runtime_component_surface == 0 ||
          melee_offsets.custom_meta_runtime_component_surface_valid == 0 ||
          melee_offsets.custom_meta_runtime_clone_surface == 0 ||
          melee_offsets.custom_meta_runtime_clone_surface_valid == 0 ||
          melee_offsets.custom_meta_runtime_line_ledge_endpoints == 0)
      {
        return std::nullopt;
      }
      u32 surface_address = 0;
      u32 surface_valid_address = 0;
      if (clone_slot != kAgentMetaStageNoIndex)
      {
        if (clone_slot >= kAgentMetaStageMaxRuntimeClones)
          return std::nullopt;
        surface_address =
            melee_offsets.custom_meta_runtime_clone_surface +
            static_cast<u32>(clone_slot) * kAgentMetaStageSurfaceStateSize;
        surface_valid_address =
            melee_offsets.custom_meta_runtime_clone_surface_valid + clone_slot;
      }
      else
      {
        if (component_index >= kAgentMetaStageMaxRuntimeComponents)
          return std::nullopt;
        surface_address =
            melee_offsets.custom_meta_runtime_component_surface +
            static_cast<u32>(component_index) * kAgentMetaStageSurfaceStateSize;
        surface_valid_address =
            melee_offsets.custom_meta_runtime_component_surface_valid + component_index;
      }
      const u32 ledge_endpoints_address =
          melee_offsets.custom_meta_runtime_line_ledge_endpoints + runtime_line_index;
      if (!agent_is_valid_range(surface_address, kAgentMetaStageSurfaceStateSize) ||
          !agent_is_valid_range(surface_valid_address, sizeof(u8)) ||
          !agent_is_valid_range(ledge_endpoints_address, sizeof(u8)) ||
          mem.Read_U8(surface_valid_address) == 0)
      {
        return std::nullopt;
      }
      const u16 material = mem.Read_U16(surface_address + 0x00);
      const u16 traction_code = mem.Read_U16(surface_address + 0x02);
      const u8 drop_through = mem.Read_U8(surface_address + 0x04);
      const u8 left_ledge = mem.Read_U8(surface_address + 0x05);
      const u8 right_ledge = mem.Read_U8(surface_address + 0x06);
      const u8 techable = mem.Read_U8(surface_address + 0x07);
      const u8 ledge_endpoints = mem.Read_U8(ledge_endpoints_address);
      if (material > 0xFF || traction_code > 12 || drop_through > 1 ||
          left_ledge > 1 || right_ledge > 1 || techable > 1 ||
          (ledge_endpoints & ~0x03) != 0)
      {
        return std::nullopt;
      }
      return AgentMetaStageLineTraction{
          component_index,
          package_line_index,
          clone_slot,
          joint_index,
          material,
          traction_code,
          drop_through != 0,
          left_ledge != 0,
          right_ledge != 0,
          techable != 0,
          ledge_endpoints,
          AgentCustomTractionForCode(traction_code),
      };
    };
    const bool db_changed = (db_count != last_db);
    const bool sd_changed = (sd_count != last_sd);
    // Verify hook integrity at F300, F3000, and F6000
    if (!melee_offsets.source_linked && (frame == 300 || frame == 3000 || frame == 6000))
    {
      const u32 sd_hook_instr = mem.Read_U32(0x8009A0F8);
      const u32 sd_cave_instr = mem.Read_U32(0x80004A0C);
      const u32 sd2_instr = mem.Read_U32(0x800D6214);
      const u32 db_hook_instr = mem.Read_U32(0x800C9A14);
      const u32 db_cave_instr = mem.Read_U32(0x800049D0);
      WARN_LOG_FMT(BOOT, "Integrity@F{}: SD hook={:08x} cave={:08x} sd2={:08x} | DB hook={:08x} cave={:08x}",
                   frame, sd_hook_instr, sd_cave_instr, sd2_instr, db_hook_instr, db_cave_instr);
    }
    // Log when counters change, or every 120 frames (~2 sec)
    if (!melee_offsets.source_linked && (db_changed || sd_changed || frame % 120 == 0))
    {
      // Read smash-turn flags if we have a valid player pointer
      u32 flag1 = 0, flag2 = 0;
      if (db_r31 >= 0x80000000 && db_r31 < 0x81800000)
      {
        flag1 = mem.Read_U32(db_r31 + 0x2358);
        flag2 = mem.Read_U32(db_r31 + 0x2340);
      }
      WARN_LOG_FMT(BOOT, "[F{:>5}] DB:{:<6} SD:{:<6} r31:{:08x} smash_turn:{:08x}/{:08x}{}",
                   frame, db_count, sd_count, db_r31, flag1, flag2,
                   db_changed ? " *DB" : (sd_changed ? " *SD" : ""));
    }
    last_db = db_count;
    last_sd = sd_count;

    // Player action state tracking
    // player_slots[0] (0xE90 bytes per player)
    // StaticPlayer+0xB0 = HSD_GObj* player (the fighter GObj pointer)
    // GObj+0x2C = void* data (points to Player/fighter data struct)
    // Player+0x10 = action_state, Player+0x2C = facedir, Player+0x6F0 = CollData.
    static u32 prev_action_state[4] = {0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF};
    static float prev_facing[4] = {0.0f, 0.0f, 0.0f, 0.0f};
    static u32 prev_ground_or_air[4] = {0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF};
    static u32 prev_floor_index[4] = {0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF};
    static u32 prev_floor_flags[4] = {0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF};
    static float prev_damage_percent[4] = {-1.0f, -1.0f, -1.0f, -1.0f};
    static u64 prev_player_emit_frame[4] = {0, 0, 0, 0};
    int resolved_fighter_count = 0;
    for (int player_index = 0; player_index < 4; ++player_index)
    {
      const u32 fighter_data = resolve_fighter_data(player_index);
      if (fighter_data == 0)
        continue;
      ++resolved_fighter_count;

      const u32 action_state = mem.Read_U32(fighter_data + 0x10);
      const float facing = read_f32(fighter_data + 0x2C);
      const float pos_x = read_f32(fighter_data + 0xB0);
      const float pos_y = read_f32(fighter_data + 0xB4);
      const float vel_x = read_f32(fighter_data + 0x80);
      const float vel_y = read_f32(fighter_data + 0x84);
      const float delta_x = read_f32(fighter_data + 0xC8);
      const float delta_y = read_f32(fighter_data + 0xCC);
      const float damage_percent = read_f32(fighter_data + 0x1830);
      const u32 ground_or_air = mem.Read_U32(fighter_data + 0xE0);
      const char* ground_or_air_key =
          ground_or_air == 0 ? "ground" : (ground_or_air == 1 ? "air" : "unknown");
      const u32 env_flags = mem.Read_U32(fighter_data + 0x824);
      const float contact_x = read_f32(fighter_data + 0x830);
      const float contact_y = read_f32(fighter_data + 0x834);
      const std::string contact_x_json =
          std::isfinite(contact_x) ? fmt::format("{:.2f}", contact_x) : "null";
      const std::string contact_y_json =
          std::isfinite(contact_y) ? fmt::format("{:.2f}", contact_y) : "null";
      const u32 floor_index_raw = mem.Read_U32(fighter_data + 0x83C);
      const int floor_index = static_cast<int>(floor_index_raw);
      const u32 floor_flags = mem.Read_U32(fighter_data + 0x840);
      const u32 floor_material = floor_flags & 0xFF;
      const std::optional<AgentMetaStageLineTraction> floor_grcs_traction =
          resolve_meta_stage_floor_traction(floor_index);
      const std::optional<float> floor_custom_traction =
          floor_grcs_traction ? floor_grcs_traction->traction :
                                AgentCustomTractionForMaterial(floor_material);
      const std::string floor_custom_traction_json =
          floor_custom_traction ? fmt::format("{:.2f}", *floor_custom_traction) : "null";
      const std::string floor_traction_code_json =
          floor_grcs_traction ? fmt::format("{}", floor_grcs_traction->traction_code) : "null";
      const std::string floor_traction_source_json =
          floor_grcs_traction ?
              "\"grcs_runtime_effective\"" :
              (floor_custom_traction ? "\"legacy_material\"" : "null");
      const std::string floor_component_index_json =
          floor_grcs_traction ? fmt::format("{}", floor_grcs_traction->component_index) : "null";
      const std::string floor_package_line_index_json =
          floor_grcs_traction ? fmt::format("{}", floor_grcs_traction->package_line_index) :
                                "null";
      const std::string floor_clone_slot_json =
          floor_grcs_traction && floor_grcs_traction->clone_slot != 0xFFFF ?
              fmt::format("{}", floor_grcs_traction->clone_slot) :
              "null";
      const std::string floor_joint_index_json =
          floor_grcs_traction && floor_grcs_traction->joint_index != 0xFFFF ?
              fmt::format("{}", floor_grcs_traction->joint_index) :
              "null";
      const std::string floor_effective_surface_json =
          floor_grcs_traction ?
              fmt::format(
                  "{{\"material\":{},\"traction_code\":{},"
                  "\"drop_through\":{},\"left_ledge\":{},"
                  "\"right_ledge\":{},\"techable\":{},"
                  "\"ledge_endpoints\":{}}}",
                  floor_grcs_traction->material,
                  floor_grcs_traction->traction_code,
                  floor_grcs_traction->drop_through ? "true" : "false",
                  floor_grcs_traction->left_ledge ? "true" : "false",
                  floor_grcs_traction->right_ledge ? "true" : "false",
                  floor_grcs_traction->techable ? "true" : "false",
                  floor_grcs_traction->ledge_endpoints) :
              "null";
      const float floor_normal_x = read_f32(fighter_data + 0x844);
      const float floor_normal_y = read_f32(fighter_data + 0x848);
      const float coll_prev_x = read_f32(fighter_data + 0x700);
      const float coll_prev_y = read_f32(fighter_data + 0x704);
      const s16 coll_facing_dir = read_s16(fighter_data + 0x726);
      const s32 floor_skip = static_cast<s32>(mem.Read_U32(fighter_data + 0x72C));
      const s32 ledge_id_right = static_cast<s32>(mem.Read_U32(fighter_data + 0x730));
      const s32 ledge_id_left = static_cast<s32>(mem.Read_U32(fighter_data + 0x734));
      const s32 joint_id_skip = static_cast<s32>(mem.Read_U32(fighter_data + 0x738));
      const s32 joint_id_only = static_cast<s32>(mem.Read_U32(fighter_data + 0x73C));
      const float ledge_snap_x = read_f32(fighter_data + 0x744);
      const float ledge_snap_y = read_f32(fighter_data + 0x748);
      const float ledge_snap_height = read_f32(fighter_data + 0x74C);
      const float ecb_bottom_x = read_f32(fighter_data + 0x79C);
      const float ecb_bottom_y = read_f32(fighter_data + 0x7A0);
      const u32 prev_env_flags = mem.Read_U32(fighter_data + 0x828);
      const u32 ledge_cooldown = mem.Read_U32(fighter_data + 0x2064);
      const u32 collision_callback = mem.Read_U32(fighter_data + 0x21A8);
      const bool player_state_floats_finite =
          std::isfinite(facing) && std::isfinite(pos_x) && std::isfinite(pos_y) &&
          std::isfinite(vel_x) && std::isfinite(vel_y) && std::isfinite(delta_x) &&
          std::isfinite(delta_y) && std::isfinite(damage_percent) &&
          std::isfinite(coll_prev_x) &&
          std::isfinite(coll_prev_y) && std::isfinite(ledge_snap_x) &&
          std::isfinite(ledge_snap_y) && std::isfinite(ledge_snap_height) &&
          std::isfinite(ecb_bottom_x) && std::isfinite(ecb_bottom_y) &&
          std::isfinite(floor_normal_x) && std::isfinite(floor_normal_y);

      const bool player_state_changed =
          action_state != prev_action_state[player_index] || facing != prev_facing[player_index] ||
          damage_percent != prev_damage_percent[player_index] ||
          ground_or_air != prev_ground_or_air[player_index] ||
          floor_index_raw != prev_floor_index[player_index] ||
          floor_flags != prev_floor_flags[player_index];
      const bool player_state_periodic =
          (resolver_in_training_match || latched_match_custom_stage_sss_slot.has_value()) &&
          frame - prev_player_emit_frame[player_index] >= 15;
      if ((player_state_changed || player_state_periodic) && player_state_floats_finite)
      {
        WARN_LOG_FMT(BOOT,
                     "[F{:>5}] P{}_STATE: action=0x{:04x} damage={:.1f} facing={:.1f} "
                     "pos=({:.1f},{:.1f}) ga={} floor={} flags=0x{:08x}",
                     frame, player_index + 1, action_state, damage_percent, facing, pos_x, pos_y,
                     ground_or_air_key, floor_index, floor_flags);
        EmitAgentTelemetry(
            "player.state", frame,
            fmt::format(
                "{{\"port\":{},\"fighter_data_ptr\":\"0x{:08x}\",\"action_state\":{},"
                "\"damage_percent\":{:.2f},"
                "\"facing\":{:.1f},\"ground_or_air\":{},\"ground_or_air_key\":\"{}\","
                "\"position\":{{\"x\":{:.2f},\"y\":{:.2f}}},"
                "\"velocity\":{{\"x\":{:.4f},\"y\":{:.4f}}},"
                "\"pos_delta\":{{\"x\":{:.4f},\"y\":{:.4f}}},"
                "\"collision_prev_position\":{{\"x\":{:.2f},\"y\":{:.2f}}},"
                "\"collision_facing_dir\":{},\"floor_skip\":{},"
                "\"ledge_id_right\":{},\"ledge_id_left\":{},"
                "\"joint_id_skip\":{},\"joint_id_only\":{},"
                "\"ledge_snap\":{{\"x\":{:.2f},\"y\":{:.2f},\"height\":{:.2f}}},"
                "\"ecb_bottom\":{{\"x\":{:.2f},\"y\":{:.2f}}},"
                "\"env_flags\":{},\"prev_env_flags\":{},"
                "\"ledge_cooldown\":{},\"collision_callback_ptr\":\"0x{:08x}\","
                "\"contact\":{{\"x\":{},\"y\":{}}},"
                "\"floor_index\":{},\"floor_flags\":{},\"floor_material\":{},"
                "\"floor_custom_traction\":{},\"floor_traction_code\":{},"
                "\"floor_traction\":{},\"floor_traction_source\":{},"
                "\"floor_component_index\":{},\"floor_package_line_index\":{},"
                "\"floor_clone_slot\":{},\"floor_joint_index\":{},"
                "\"floor_effective_surface\":{},"
                "\"floor_normal\":{{\"x\":{:.5f},\"y\":{:.5f}}},"
                "\"floor\":{{\"index\":{},\"flags\":{},\"material\":{},"
                "\"component_index\":{},\"package_line_index\":{},"
                "\"clone_slot\":{},\"joint_index\":{},"
                "\"traction_code\":{},\"traction\":{},"
                "\"custom_traction\":{},\"traction_source\":{},"
                "\"effective_surface\":{},"
                "\"normal\":{{\"x\":{:.5f},\"y\":{:.5f}}}}}}}",
                player_index + 1, fighter_data, action_state, damage_percent, facing, ground_or_air,
                ground_or_air_key, pos_x, pos_y, vel_x, vel_y, delta_x, delta_y,
                coll_prev_x, coll_prev_y, coll_facing_dir, floor_skip, ledge_id_right,
                ledge_id_left, joint_id_skip, joint_id_only, ledge_snap_x, ledge_snap_y,
                ledge_snap_height, ecb_bottom_x, ecb_bottom_y, env_flags, prev_env_flags,
                ledge_cooldown, collision_callback, contact_x_json, contact_y_json, floor_index,
                floor_flags, floor_material,
                floor_custom_traction_json, floor_traction_code_json,
                floor_custom_traction_json, floor_traction_source_json,
                floor_component_index_json, floor_package_line_index_json,
                floor_clone_slot_json, floor_joint_index_json,
                floor_effective_surface_json,
                floor_normal_x, floor_normal_y, floor_index,
                floor_flags, floor_material, floor_component_index_json,
                floor_package_line_index_json, floor_clone_slot_json,
                floor_joint_index_json,
                floor_traction_code_json, floor_custom_traction_json,
                floor_custom_traction_json, floor_traction_source_json,
                floor_effective_surface_json,
                floor_normal_x, floor_normal_y));
        prev_action_state[player_index] = action_state;
        prev_damage_percent[player_index] = damage_percent;
        prev_facing[player_index] = facing;
        prev_ground_or_air[player_index] = ground_or_air;
        prev_floor_index[player_index] = floor_index_raw;
        prev_floor_flags[player_index] = floor_flags;
        prev_player_emit_frame[player_index] = frame;
      }
    }

    // Scene/game state tracking — read individual bytes for clarity
    // gm_80479D30 = "master heart" struct: major state, pending, previous, minor.
    // lbl_8046B6A0 is the match-state block used by Slippi-era CSS/match probes.
    const u32 heart = mem.Read_U32(melee_offsets.game_state);
    const u32 heart2 = mem.Read_U32(melee_offsets.game_state + 0x04);
    const u32 css_state = mem.Read_U32(melee_offsets.match_state);
    // Read additional game state: fighter entity pointers, match state
    const u32 p1_entity = mem.Read_U32(melee_offsets.player_slots);
    const u32 p2_entity = mem.Read_U32(melee_offsets.player_slots + 0x04);
    const u32 css_ptr = mem.Read_U32(melee_offsets.character_select_state_ptr);
    const u8 css_door_count = mem.Read_U8(melee_offsets.character_select_door_count);
    const s8 css_active_port_1 =
        static_cast<s8>(mem.Read_U8(melee_offsets.character_select_active_port_1));
    const s8 css_active_port_2 =
        static_cast<s8>(mem.Read_U8(melee_offsets.character_select_active_port_2));
    const u32 sss_ptr = mem.Read_U32(melee_offsets.stage_select_state_ptr);
    const u32 sss_lockout = mem.Read_U32(melee_offsets.stage_select_lockout);
    const s8 sss_cursor_x = static_cast<s8>(mem.Read_U8(melee_offsets.stage_select_cursor_x));
    const s8 sss_cursor_y = static_cast<s8>(mem.Read_U8(melee_offsets.stage_select_cursor_y));
    const u8 curr_major = (heart >> 24) & 0xFF;
    const u8 pending_major = (heart >> 16) & 0xFF;
    const u8 prev_major = (heart >> 8) & 0xFF;
    const u8 curr_minor = heart & 0xFF;
    const u8 prev_minor = (heart2 >> 24) & 0xFF;
    const u8 pending_minor = (heart2 >> 16) & 0xFF;
    const u8 scene_pending = mem.Read_U8(melee_offsets.game_state + 0x0C);
    const u32 minor_scene_leave_latch = mem.Read_U32(melee_offsets.scene_leave_state + 0x0C);
    const u8 custom_stage_preview_flag_0 = mem.Read_U8(melee_offsets.custom_stage_preview_flags);
    const u8 custom_stage_auto_start_request =
        mem.Read_U8(melee_offsets.custom_stage_auto_start_single_slot);
    const u8 custom_stage_auto_start_reason =
        mem.Read_U8(melee_offsets.custom_stage_auto_start_single_slot + 0x01);
    const u8 custom_stage_visibility_sentinel =
        mem.Read_U8(melee_offsets.custom_stage_sss_visible_by_slot);
    const u8 custom_stage_sss_page_count_raw =
        melee_offsets.custom_stage_sss_page_count != 0 ?
            mem.Read_U8(melee_offsets.custom_stage_sss_page_count) :
            1;
    const u8 custom_stage_sss_page_count =
        custom_stage_sss_page_count_raw >= 1 && custom_stage_sss_page_count_raw <= 135 ?
            custom_stage_sss_page_count_raw :
            1;
    const u8 custom_stage_sss_current_page_raw =
        melee_offsets.custom_stage_sss_current_page != 0 ?
            mem.Read_U8(melee_offsets.custom_stage_sss_current_page) :
            0;
    const u8 custom_stage_sss_current_page =
        custom_stage_sss_current_page_raw < custom_stage_sss_page_count ?
            custom_stage_sss_current_page_raw :
            0;
    const u8 custom_stage_random_menu_page_raw =
        melee_offsets.custom_stage_random_menu_page != 0 ?
            mem.Read_U8(melee_offsets.custom_stage_random_menu_page) :
            0;
    const u8 custom_stage_random_menu_page =
        custom_stage_random_menu_page_raw < custom_stage_sss_page_count ?
            custom_stage_random_menu_page_raw :
            0;
    constexpr u32 kCustomStageDisplaySlotsPerPage = 30;
    constexpr u32 kCustomStagePackageSlotsPerPage = 29;
    constexpr u16 kCustomStageCatalogCapacity = 128;
    const bool sss_catalog_available = melee_offsets.custom_stage_sss_catalog_count != 0 &&
        melee_offsets.custom_stage_sss_catalog_asset != 0 &&
        melee_offsets.custom_stage_sss_catalog_id != 0;
    const bool sss_catalog_grid = sss_catalog_available &&
        melee_offsets.custom_stage_sss_logical_slots_per_page != 0;
    const u16 sss_catalog_count = sss_catalog_available ?
        std::min<u16>(kCustomStageCatalogCapacity, mem.Read_U16(melee_offsets.custom_stage_sss_catalog_count)) : 0;
    // Logical grid pages are independent of the immutable 29-entry asset banks.
    const u8 sss_logical_slots_raw = melee_offsets.custom_stage_sss_logical_slots_per_page != 0 ?
        mem.Read_U8(melee_offsets.custom_stage_sss_logical_slots_per_page) : 29;
    const u8 sss_logical_slots_per_page = sss_catalog_available &&
        sss_logical_slots_raw >= 1 && sss_logical_slots_raw <= kCustomStageCatalogCapacity ? sss_logical_slots_raw : 29;
    // Dense catalog slots 29 and 30 are ordinary stages. The current source
    // reserves 254/255; historical small grids retain their retail sentinels.
    const bool sss_catalog_dense_grid = sss_catalog_grid && sss_logical_slots_per_page > 29;
    const u8 sss_random_slot = sss_catalog_dense_grid ? 254 : 29;
    const u8 sss_no_hover_slot = sss_catalog_dense_grid ? 255 : 30;
    const bool sss_folder_mapping_available = sss_catalog_available &&
        melee_offsets.custom_stage_sss_catalog_folder != 0 &&
        melee_offsets.custom_stage_sss_catalog_page != 0 &&
        melee_offsets.custom_stage_sss_catalog_slot != 0;
    // Folder pages filter logical order; their visible slots need not be
    // consecutive logical indices. Build the inverse once per sample.
    std::array<u16, kCustomStageCatalogCapacity> sss_logical_by_slot;
    sss_logical_by_slot.fill(sss_catalog_count);
    if (sss_folder_mapping_available)
    {
      for (u16 index = 0; index < sss_catalog_count; ++index)
      {
        const u8 page = mem.Read_U8(melee_offsets.custom_stage_sss_catalog_page + index);
        const u8 slot = mem.Read_U8(melee_offsets.custom_stage_sss_catalog_slot + index);
        if (page == custom_stage_sss_current_page && slot < sss_logical_slots_per_page)
          sss_logical_by_slot[slot] = index;
      }
    }
    const auto sss_logical_index = [&](u8 slot) -> u32 {
      if (sss_folder_mapping_available)
        return slot < sss_logical_by_slot.size() ? sss_logical_by_slot[slot] : sss_catalog_count;
      // Standalone source mods and older exact-build fixtures have no folder ABI.
      return static_cast<u32>(custom_stage_sss_current_page) * sss_logical_slots_per_page + slot;
    };
    const auto sss_asset_for_slot = [&](u8 slot) -> u32 {
      const u32 logical = sss_logical_index(slot);
      if (!sss_catalog_available) return logical;
      if (slot >= sss_logical_slots_per_page || logical >= sss_catalog_count) return 0;
      const u16 asset = mem.Read_U16(melee_offsets.custom_stage_sss_catalog_asset + logical * 2);
      return asset < 87 ? asset : 0;
    };
    const auto sss_slot_has_asset = [&](u8 slot) -> bool {
      return slot < sss_logical_slots_per_page && (!sss_catalog_available || sss_logical_index(slot) < sss_catalog_count);
    };
    const auto sss_display_for_slot = [&](u8 slot) -> u32 {
      if (!sss_catalog_available && slot == 29) return 29;
      const u32 asset = sss_asset_for_slot(slot);
      return (asset / kCustomStagePackageSlotsPerPage) * kCustomStageDisplaySlotsPerPage +
          asset % kCustomStagePackageSlotsPerPage;
    };
    const auto sss_visibility_for_slot = [&](u8 slot) -> u8 {
      if (!sss_slot_has_asset(slot)) return 0;
      // A logical copy is visible even when its reusable backing asset is hidden.
      if (sss_catalog_available) return 2;
      return mem.Read_U8(melee_offsets.custom_stage_sss_visible_by_slot + sss_display_for_slot(slot));
    };
    const u8 custom_settings_menu_open =
        melee_offsets.custom_settings_menu_open != 0 ?
            mem.Read_U8(melee_offsets.custom_settings_menu_open) :
            0;
    const u8 retro_melee_enabled =
        melee_offsets.custom_settings_retro_melee_enabled != 0 ?
            mem.Read_U8(melee_offsets.custom_settings_retro_melee_enabled) :
            0;
    const u8 randomized_stage_music_enabled =
        melee_offsets.custom_settings_randomized_stage_music_enabled != 0 ?
            mem.Read_U8(melee_offsets.custom_settings_randomized_stage_music_enabled) :
            0;
    const std::optional<u32> sss_cursor_world_x_bits =
        melee_offsets.custom_stage_sss_cursor_world_x != 0 ?
            std::make_optional(mem.Read_U32(melee_offsets.custom_stage_sss_cursor_world_x)) :
            std::nullopt;
    const std::optional<u32> sss_cursor_world_y_bits =
        melee_offsets.custom_stage_sss_cursor_world_y != 0 ?
            std::make_optional(mem.Read_U32(melee_offsets.custom_stage_sss_cursor_world_y)) :
            std::nullopt;
    const std::optional<u32> sss_selected_slot_world_x_bits =
        melee_offsets.custom_stage_sss_selected_slot_world_x != 0 ?
            std::make_optional(mem.Read_U32(melee_offsets.custom_stage_sss_selected_slot_world_x)) :
            std::nullopt;
    const std::optional<u32> sss_selected_slot_world_y_bits =
        melee_offsets.custom_stage_sss_selected_slot_world_y != 0 ?
            std::make_optional(mem.Read_U32(melee_offsets.custom_stage_sss_selected_slot_world_y)) :
            std::nullopt;
    const std::optional<u32> sss_cursor_snap_delta_x_bits =
        melee_offsets.custom_stage_sss_cursor_snap_delta_x != 0 ?
            std::make_optional(mem.Read_U32(melee_offsets.custom_stage_sss_cursor_snap_delta_x)) :
            std::nullopt;
    const std::optional<u32> sss_cursor_snap_delta_y_bits =
        melee_offsets.custom_stage_sss_cursor_snap_delta_y != 0 ?
            std::make_optional(mem.Read_U32(melee_offsets.custom_stage_sss_cursor_snap_delta_y)) :
            std::nullopt;
    const std::optional<u8> sss_cursor_snap_applied =
        melee_offsets.custom_stage_sss_cursor_snap_applied != 0 ?
            std::make_optional(mem.Read_U8(melee_offsets.custom_stage_sss_cursor_snap_applied)) :
            std::nullopt;
    std::optional<int> custom_stage_selected_sss_slot;
    if (melee_offsets.custom_stage_selected_sss_slot != 0)
    {
      const s8 selected_slot =
          static_cast<s8>(mem.Read_U8(melee_offsets.custom_stage_selected_sss_slot));
      custom_stage_selected_sss_slot = static_cast<int>(selected_slot);
    }
    std::optional<int> custom_stage_harness_force_sss_slot;
    if (melee_offsets.custom_stage_harness_force_sss_slot != 0)
    {
      const s8 force_slot =
          static_cast<s8>(mem.Read_U8(melee_offsets.custom_stage_harness_force_sss_slot));
      custom_stage_harness_force_sss_slot = static_cast<int>(force_slot);
    }
    const u32 kLegacyMinorSceneInfoPtrAddr = melee_offsets.minor_scene_info_ptr;
    const u32 kMapMinorSceneInfoPtrAddr = melee_offsets.source_linked ? 0 : 0x804D7A48;
    const u32 kGameStateDataCallbackAddr = melee_offsets.game_state + 0x10;
    const u32 kLbCardGameStateAddr = melee_offsets.lbcardgame_state;
    const auto is_valid_ptr = [](u32 ptr) { return ptr >= 0x80000000 && ptr < 0x81800000; };
    const auto is_valid_range = [&](u32 ptr, u32 size) {
      return is_valid_ptr(ptr) && size <= 0x81800000 - ptr;
    };
    if (frame <= 32 || frame % 120 == 0)
    {
      // Capture early boot failures before the steady-state sampling interval.
      // Release OSAlloc.c ABI: HeapDesc {size, free, allocated}; Cell {prev, next, size}.
      // Cell.size includes its 32-byte header. Bounds are guest symbols, never build addresses.
      constexpr u32 kHeapDescriptorSize = 12;
      constexpr u32 kHeapCellHeaderSize = 32;
      constexpr u32 kMaxHeapDescriptors = 32;
      constexpr u32 kMaxHeapListNodes = 8192;
      const auto number = [](auto value) { return picojson::value(static_cast<double>(value)); };
      const auto address = [](u32 value) { return picojson::value(fmt::format("0x{:08x}", value)); };
      const auto heap_globals = std::to_array<u32>({
          melee_offsets.hsd_heap_array, melee_offsets.hsd_num_heaps,
          melee_offsets.hsd_current_heap, melee_offsets.hsd_heap_next_arena_lo,
          melee_offsets.hsd_heap_next_arena_hi, melee_offsets.os_heap_arena_start,
          melee_offsets.os_heap_arena_end,
      });
      const bool offsets_present = std::all_of(heap_globals.begin(), heap_globals.end(),
          [&](u32 ptr) { return is_valid_range(ptr, sizeof(u32)); });
      picojson::object heap_state;
      heap_state["schema"] = picojson::value(std::string("melee.hsd_heap.state/v1"));
      heap_state["offsets_present"] = picojson::value(offsets_present);
      heap_state["descriptor_size"] = number(kHeapDescriptorSize);
      heap_state["block_header_size"] = number(kHeapCellHeaderSize);
      heap_state["max_list_nodes"] = number(kMaxHeapListNodes);
      if (offsets_present)
      {
        const u32 heap_array = mem.Read_U32(melee_offsets.hsd_heap_array);
        const s32 num_heaps = static_cast<s32>(mem.Read_U32(melee_offsets.hsd_num_heaps));
        const s32 current_heap = static_cast<s32>(mem.Read_U32(melee_offsets.hsd_current_heap));
        const u32 arena_start = mem.Read_U32(melee_offsets.os_heap_arena_start);
        const u32 arena_end = mem.Read_U32(melee_offsets.os_heap_arena_end);
        const bool descriptors_valid = num_heaps > 0 && num_heaps <= kMaxHeapDescriptors &&
            is_valid_range(heap_array, static_cast<u32>(num_heaps) * kHeapDescriptorSize);
        const bool arena_valid = arena_end > arena_start &&
            is_valid_range(arena_start, arena_end - arena_start);
        heap_state["heap_array"] = address(heap_array);
        heap_state["num_heaps"] = number(num_heaps);
        heap_state["current_heap"] = number(current_heap);
        heap_state["current_heap_valid"] = picojson::value(
            descriptors_valid && current_heap >= 0 && current_heap < num_heaps);
        heap_state["descriptors_valid"] = picojson::value(descriptors_valid);
        heap_state["arena_valid"] = picojson::value(arena_valid);
        heap_state["arena_start"] = address(arena_start);
        heap_state["arena_end"] = address(arena_end);
        heap_state["next_arena_lo"] = address(mem.Read_U32(melee_offsets.hsd_heap_next_arena_lo));
        heap_state["next_arena_hi"] = address(mem.Read_U32(melee_offsets.hsd_heap_next_arena_hi));
        if (is_valid_range(melee_offsets.os_current_heap, sizeof(u32)))
          heap_state["os_current_heap"] = number(static_cast<s32>(mem.Read_U32(melee_offsets.os_current_heap)));
        picojson::array heaps;
        if (descriptors_valid)
        {
          for (s32 index = 0; index < num_heaps; ++index)
          {
            const u32 descriptor = heap_array + index * kHeapDescriptorSize;
            const s32 size = static_cast<s32>(mem.Read_U32(descriptor));
            picojson::object heap;
            heap["index"] = number(index);
            heap["current"] = picojson::value(index == current_heap);
            heap["size_bytes"] = number(size);
            heap["active"] = picojson::value(size >= 0);
            bool totals_valid = size >= 0 && arena_valid;
            u64 accounted_bytes = 0;
            if (size >= 0)
            {
              for (u32 list = 0; list < 2; ++list)
              {
                const u32 head = mem.Read_U32(descriptor + 4 + list * 4);
                u32 cell = head, previous = 0, count = 0, largest = 0;
                u64 total = 0;
                bool valid = arena_valid;
                while (valid && cell != 0 && count < kMaxHeapListNodes)
                {
                  if ((cell & 31) != 0 || cell < arena_start || cell >= arena_end ||
                      arena_end - cell < kHeapCellHeaderSize ||
                      !is_valid_range(cell, kHeapCellHeaderSize))
                  {
                    valid = false;
                    break;
                  }
                  const u32 block_size = mem.Read_U32(cell + 8);
                  if (mem.Read_U32(cell) != previous || block_size < kHeapCellHeaderSize ||
                      (block_size & 31) != 0 || block_size > arena_end - cell ||
                      total + block_size > static_cast<u32>(size))
                  {
                    valid = false;
                    break;
                  }
                  total += block_size;
                  largest = std::max(largest, block_size);
                  ++count;
                  previous = cell;
                  cell = mem.Read_U32(cell + 4);
                }
                const bool complete = valid && cell == 0;
                const std::string key = list == 0 ? "free" : "allocated";
                picojson::object chain;
                chain["head"] = address(head);
                chain["complete"] = picojson::value(complete);
                chain["corrupt_or_unreadable"] = picojson::value(!valid);
                chain["truncated"] = picojson::value(valid && cell != 0);
                chain["blocks_observed"] = number(count);
                chain["bytes_observed"] = number(total);
                chain["block_bytes"] = complete ? number(total) : picojson::value();
                chain["payload_capacity_bytes"] = complete ?
                    number(total - static_cast<u64>(count) * kHeapCellHeaderSize) : picojson::value();
                chain["largest_block_bytes"] = complete ? number(largest) : picojson::value();
                chain["largest_payload_bytes"] = complete ?
                    number(largest ? largest - kHeapCellHeaderSize : 0) : picojson::value();
                heap[key] = picojson::value(chain);
                totals_valid &= complete;
                accounted_bytes += total;
              }
            }
            heap["accounting_complete"] = picojson::value(totals_valid);
            heap["accounting_matches_size"] = picojson::value(
                totals_valid && accounted_bytes == static_cast<u32>(size));
            heaps.emplace_back(heap);
          }
        }
        heap_state["heaps"] = picojson::value(heaps);
      }
      const auto& heap_ppc = system.GetPPCState();
      heap_state["pc"] = address(heap_ppc.pc);
      heap_state["lr"] = address(LR(heap_ppc));
      heap_state["sp"] = address(heap_ppc.gpr[1]);
      heap_state["r3"] = address(heap_ppc.gpr[3]);
      heap_state["r4"] = address(heap_ppc.gpr[4]);
      heap_state["mem_alloc_symbol"] = address(melee_offsets.hsd_mem_alloc);
      heap_state["os_alloc_symbol"] = address(melee_offsets.os_alloc_from_heap);
      heap_state["assert_symbol"] = address(melee_offsets.hsd_assert);
      // HSD_Panic saves this OSContext only with a panic callback; it may be stale.
      const u32 context = melee_offsets.hsd_debug_context;
      const bool context_readable = is_valid_range(context, 0x1A0);
      heap_state["panic_context_readable"] = picojson::value(context_readable);
      if (context_readable)
      {
        picojson::object saved;
        saved["pc"] = address(mem.Read_U32(context + 0x198));
        saved["lr"] = address(mem.Read_U32(context + 0x84));
        saved["sp"] = address(mem.Read_U32(context + 4));
        for (u32 reg = 28; reg <= 31; ++reg)
          saved[fmt::format("r{}", reg)] = address(mem.Read_U32(context + reg * 4));
        picojson::array backtrace;
        u32 stack = mem.Read_U32(context + 4);
        for (u32 depth = 0; depth < 12 && is_valid_range(stack, 8) && (stack & 3) == 0; ++depth)
        {
          const u32 caller = mem.Read_U32(stack);
          if (caller <= stack || !is_valid_range(caller, 8) || (caller & 3) != 0)
            break;
          backtrace.push_back(address(mem.Read_U32(caller + 4)));
          stack = caller;
        }
        saved["backtrace"] = picojson::value(backtrace);
        heap_state["saved_panic_context"] = picojson::value(saved);
      }
      EmitAgentTelemetry("hsd_heap.state", frame, picojson::value(heap_state).serialize());
    }
    const auto read_window_hex = [&](u32 ptr, u32 size) -> std::string {
      static constexpr char kHexDigits[] = "0123456789abcdef";
      std::string hex;
      hex.reserve(size * 2);
      for (u32 offset = 0; offset < size; ++offset)
      {
        const u8 value = mem.Read_U8(ptr + offset);
        hex.push_back(kHexDigits[(value >> 4) & 0x0F]);
        hex.push_back(kHexDigits[value & 0x0F]);
      }
      return hex;
    };
    const auto read_c_string = [&](u32 ptr, u32 size) -> std::optional<std::string> {
      if (!is_valid_ptr(ptr) || size == 0)
        return std::nullopt;
      std::string value;
      value.reserve(size);
      for (u32 offset = 0; offset < size; ++offset)
      {
        const u8 byte = mem.Read_U8(ptr + offset);
        if (byte == 0)
          break;
        value.push_back(byte >= 0x20 && byte <= 0x7E ? static_cast<char>(byte) : '?');
      }
      if (value.empty())
        return std::nullopt;
      return value;
    };
    struct MainMenuFlowCandidate
    {
      u32 base_address = 0;
      const char* source_key = nullptr;
      u8 cur_menu = 0xFF;
      u8 prev_menu = 0xFF;
      u16 hovered_selection = 0xFFFF;
      u8 confirmed_selection = 0xFF;
      u64 buttons = 0;
      u8 x10 = 0xFF;
      u8 entering_menu = 0xFF;
      u8 light_lerp_frames = 0xFF;
      u32 light_color_ptr = 0;
      int score = 0;
      bool plausible = false;
    };
    const u32 kLegacyMainMenuFlowAddr = melee_offsets.main_menu_flow;
    const u32 kMapMainMenuFlowAddr = melee_offsets.source_linked ? 0 : 0x804A17F0;
    const auto read_main_menu_flow_candidate =
        [&](u32 base_address, const char* source_key) -> MainMenuFlowCandidate {
      MainMenuFlowCandidate candidate = {};
      candidate.base_address = base_address;
      candidate.source_key = source_key;
      if (!is_valid_range(base_address, 0x18))
        return candidate;
      candidate.cur_menu = mem.Read_U8(base_address + 0x00);
      candidate.prev_menu = mem.Read_U8(base_address + 0x01);
      candidate.hovered_selection = mem.Read_U16(base_address + 0x02);
      candidate.confirmed_selection = mem.Read_U8(base_address + 0x04);
      candidate.buttons = mem.Read_U64(base_address + 0x08);
      candidate.x10 = mem.Read_U8(base_address + 0x10);
      candidate.entering_menu = mem.Read_U8(base_address + 0x11);
      candidate.light_lerp_frames = mem.Read_U8(base_address + 0x12);
      candidate.light_color_ptr = mem.Read_U32(base_address + 0x14);
      if (candidate.cur_menu <= 0x22)
        candidate.score += 3;
      if (candidate.prev_menu <= 0x22)
        candidate.score += 2;
      if (candidate.entering_menu <= 1)
        candidate.score += 2;
      if (candidate.light_lerp_frames <= 0x10)
        candidate.score += 1;
      if ((candidate.buttons & ~0x0FFFULL) == 0)
        candidate.score += 2;
      if (candidate.hovered_selection <= 0x40)
        candidate.score += 1;
      if (candidate.confirmed_selection <= 0x40)
        candidate.score += 1;
      if (candidate.light_color_ptr == 0 || is_valid_ptr(candidate.light_color_ptr))
        candidate.score += 1;
      candidate.plausible = candidate.score >= 10;
      return candidate;
    };
    const bool main_menu_scene = (curr_major == 0x00 || curr_major == 0x01) && curr_minor == 0x00;
    const MainMenuFlowCandidate legacy_main_menu_flow =
        read_main_menu_flow_candidate(kLegacyMainMenuFlowAddr,
                                      melee_offsets.loaded_from_file ? "offsets_file" :
                                                                       "legacy_symbol");
    const MainMenuFlowCandidate map_main_menu_flow =
        read_main_menu_flow_candidate(kMapMainMenuFlowAddr, "custom_map");
    const MainMenuFlowCandidate* active_main_menu_flow = nullptr;
    if (custom_stage_visibility_sentinel != 0xFF)
    {
      if (legacy_main_menu_flow.plausible)
        active_main_menu_flow = &legacy_main_menu_flow;
      else if (map_main_menu_flow.plausible)
        active_main_menu_flow = &map_main_menu_flow;
    }
    else if (legacy_main_menu_flow.plausible || map_main_menu_flow.plausible)
    {
      if (legacy_main_menu_flow.score >= map_main_menu_flow.score)
        active_main_menu_flow = &legacy_main_menu_flow;
      else
        active_main_menu_flow = &map_main_menu_flow;
    }
    if (!main_menu_scene)
      active_main_menu_flow = nullptr;
    const char* main_menu_kind_key =
        active_main_menu_flow ? MainMenuKindKey(active_main_menu_flow->cur_menu) : nullptr;
    const char* main_menu_key =
        active_main_menu_flow ? MainMenuMenuKey(active_main_menu_flow->cur_menu) : nullptr;
    const char* main_menu_prev_key =
        active_main_menu_flow ? MainMenuKindKey(active_main_menu_flow->prev_menu) : nullptr;
    const char* main_menu_hovered_selection_key =
        active_main_menu_flow ? MainMenuSelectionKey(active_main_menu_flow->cur_menu,
                                                     active_main_menu_flow->hovered_selection) :
                                nullptr;
    const char* main_menu_confirmed_selection_key =
        active_main_menu_flow ? MainMenuSelectionKey(active_main_menu_flow->cur_menu,
                                                     active_main_menu_flow->confirmed_selection) :
                                nullptr;
    const bool main_menu_ready =
        active_main_menu_flow && scene_pending == 0 && active_main_menu_flow->entering_menu == 0;
    const char* main_menu_transition_state =
        !active_main_menu_flow                       ? "inactive" :
        scene_pending != 0                          ? "loading" :
        active_main_menu_flow->entering_menu != 0   ? "entering" :
                                                      "interactive";
    const bool css_ready = is_valid_ptr(css_ptr) && css_door_count != 0 && scene_pending == 0;
    const bool sss_ready = is_valid_ptr(sss_ptr) && sss_lockout == 0 && scene_pending == 0;
    const u8 sss_slot = mem.Read_U8(melee_offsets.stage_select_slot);
    const u8 sss_confirm = mem.Read_U8(melee_offsets.stage_select_confirm);
    const char* sss_slot_kind = sss_catalog_grid ?
        (sss_slot_has_asset(sss_slot) ? "stage" : sss_slot == sss_random_slot ? "random" :
         sss_slot == sss_no_hover_slot ? "none" : "unknown") : StageSelectSlotKind(sss_slot);
    const std::optional<u8> sss_stage_select_load_id =
        custom_stage_visibility_sentinel != 0xFF && sss_slot_has_asset(sss_slot) &&
                melee_offsets.custom_stage_load_id_by_package_entry != 0 ?
            std::make_optional(mem.Read_U8(
                melee_offsets.custom_stage_load_id_by_package_entry +
                sss_asset_for_slot(sss_slot))) :
        !sss_catalog_grid && sss_slot < 0x1E ?
            std::make_optional(mem.Read_U8(melee_offsets.stage_select_table +
                                           static_cast<u32>(sss_slot) * 0x1C + 0x0B)) :
            std::nullopt;
    std::optional<u8> sss_internal_stage_id;
    if (custom_stage_visibility_sentinel != 0xFF && sss_slot_has_asset(sss_slot))
    {
      const u32 package_entry = sss_asset_for_slot(sss_slot);
      if (melee_offsets.custom_stage_base_override_by_sss_slot != 0)
      {
        const u8 runtime_override =
            mem.Read_U8(melee_offsets.custom_stage_base_override_by_sss_slot +
                        package_entry);
        if (runtime_override != 0)
          sss_internal_stage_id = runtime_override;
      }
      if (!sss_internal_stage_id && melee_offsets.custom_stage_physical_override_by_sss_slot != 0)
      {
        const u8 physical_override =
            mem.Read_U8(melee_offsets.custom_stage_physical_override_by_sss_slot +
                        package_entry);
        if (physical_override != 0)
          sss_internal_stage_id = physical_override;
      }
    }
    if (sss_stage_select_load_id)
    {
      constexpr u8 kCustomStageOverrideCount = 60;
      const u8 load_id = *sss_stage_select_load_id;
      if (!sss_internal_stage_id && load_id < kCustomStageOverrideCount &&
          melee_offsets.custom_stage_base_override_by_load_id != 0)
      {
        const u8 runtime_override =
            mem.Read_U8(melee_offsets.custom_stage_base_override_by_load_id + load_id);
        if (runtime_override != 0)
          sss_internal_stage_id = runtime_override;
      }
      if (!sss_internal_stage_id && load_id < kCustomStageOverrideCount &&
          melee_offsets.custom_stage_physical_override_by_load_id != 0)
      {
        const u8 physical_override =
            mem.Read_U8(melee_offsets.custom_stage_physical_override_by_load_id + load_id);
        if (physical_override != 0)
          sss_internal_stage_id = physical_override;
      }
      if (!sss_internal_stage_id)
        sss_internal_stage_id = StageSelectLoadIDToInternalStageID(load_id);
    }
    const std::optional<u8> sss_object_state_0 =
        is_valid_ptr(sss_ptr) ? std::make_optional(mem.Read_U8(sss_ptr + 0x00)) : std::nullopt;
    const std::optional<u8> sss_object_state_1 =
        is_valid_ptr(sss_ptr) ? std::make_optional(mem.Read_U8(sss_ptr + 0x01)) : std::nullopt;
    const std::optional<u8> sss_object_state_2 =
        is_valid_ptr(sss_ptr) ? std::make_optional(mem.Read_U8(sss_ptr + 0x02)) : std::nullopt;
    const std::optional<std::string> sss_object_window_hex =
        is_valid_ptr(sss_ptr) ? std::make_optional(read_window_hex(sss_ptr, 0x10)) : std::nullopt;
    const u32 sss_trigger_word = mem.Read_U32(melee_offsets.stage_select_trigger_word);
    const u8 sss_move_latch = mem.Read_U8(melee_offsets.stage_select_trigger_word + 0x01);
    const u8 sss_confirm_latch = mem.Read_U8(melee_offsets.stage_select_trigger_word + 0x02);
    const u8 sss_force = (sss_ptr >= 0x80000000 && sss_ptr < 0x81800000) ?
                             mem.Read_U8(sss_ptr + 0x03) :
                             0xFF;
    const u8 sss_start = (sss_ptr >= 0x80000000 && sss_ptr < 0x81800000) ?
                             mem.Read_U8(sss_ptr + 0x04) :
                             0xFF;
    const char* curr_scene_key = SceneKey(curr_major, curr_minor);
    const char* prev_scene_key = SceneKey(prev_major, prev_minor);
    const char* current_major_previous_minor_scene_key = SceneKey(curr_major, prev_minor);
    const u8 css_match_type = is_valid_ptr(css_ptr) ? mem.Read_U8(css_ptr + 0x02) : 0xFF;
    const char* css_menu_key = CharacterSelectMenuKey(curr_scene_key, css_match_type);
    const bool is_css_scene = css_menu_key != nullptr;
    const bool is_match_scene = curr_scene_key && IsMatchSceneKey(curr_scene_key);
    const u8 css_pending_scene_change = is_valid_ptr(css_ptr) ? mem.Read_U8(css_ptr + 0x03) : 0xFF;
    const u8 css_transition_request =
        mem.Read_U8(melee_offsets.character_select_transition_request);
    const bool css_start_enabled = mem.Read_U8(melee_offsets.character_select_start_enabled) != 0;
    std::array<s8, 4> css_port_character_kind = {-1, -1, -1, -1};
    std::array<u8, 4> css_port_slot_type = {0xFF, 0xFF, 0xFF, 0xFF};
    std::array<u8, 4> css_port_color = {0xFF, 0xFF, 0xFF, 0xFF};
    std::array<u8, 4> css_port_slot = {0xFF, 0xFF, 0xFF, 0xFF};
    std::array<u8, 4> css_door_state = {0xFF, 0xFF, 0xFF, 0xFF};
    std::array<u32, 4> css_cursor_ptr = {0, 0, 0, 0};
    std::array<u8, 4> css_cursor_state = {0xFF, 0xFF, 0xFF, 0xFF};
    std::array<u8, 4> css_cursor_grab = {0xFF, 0xFF, 0xFF, 0xFF};
    std::array<u32, 4> css_cursor_x_bits = {0, 0, 0, 0};
    std::array<u32, 4> css_cursor_y_bits = {0, 0, 0, 0};
    std::array<u32, 4> css_tag_data_ptr = {0, 0, 0, 0};
    std::array<u8, 4> css_tag_state = {0xFF, 0xFF, 0xFF, 0xFF};
    if (is_valid_ptr(css_ptr))
    {
      const u32 css_players_base = css_ptr + 0x70;
      for (size_t port_index = 0; port_index < css_port_character_kind.size(); ++port_index)
      {
        const u32 player_ptr = css_players_base + static_cast<u32>(port_index) * 0x24;
        css_port_character_kind[port_index] = static_cast<s8>(mem.Read_U8(player_ptr + 0x00));
        css_port_slot_type[port_index] = mem.Read_U8(player_ptr + 0x01);
        css_port_color[port_index] = mem.Read_U8(player_ptr + 0x03);
        css_port_slot[port_index] = mem.Read_U8(player_ptr + 0x04);
      }
    }
    if (is_css_scene)
    {
      const u32 css_cursor_table = melee_offsets.character_select_cursor_table;
      const u32 css_door_state_table = melee_offsets.character_select_door_state_table;
      const u32 css_tag_base = melee_offsets.character_select_tag_table + 0x90;
      for (size_t port_index = 0; port_index < css_cursor_ptr.size(); ++port_index)
      {
        const u32 door_state_ptr = mem.Read_U32(css_door_state_table + static_cast<u32>(port_index) * 4);
        if (is_valid_ptr(door_state_ptr))
          css_door_state[port_index] = mem.Read_U8(door_state_ptr + 0x05);
        const u32 cursor_ptr = mem.Read_U32(css_cursor_table + static_cast<u32>(port_index) * 4);
        css_cursor_ptr[port_index] = cursor_ptr;
        if (is_valid_ptr(cursor_ptr))
        {
          css_cursor_state[port_index] = mem.Read_U8(cursor_ptr + 0x05);
          css_cursor_grab[port_index] = mem.Read_U8(cursor_ptr + 0x06);
          css_cursor_x_bits[port_index] = mem.Read_U32(cursor_ptr + 0x0C);
          css_cursor_y_bits[port_index] = mem.Read_U32(cursor_ptr + 0x10);
        }

        const u32 tag_data_ptr = mem.Read_U32(css_tag_base + static_cast<u32>(port_index) * 0x0C);
        css_tag_data_ptr[port_index] = tag_data_ptr;
        if (is_valid_ptr(tag_data_ptr))
          css_tag_state[port_index] = mem.Read_U8(tag_data_ptr + 0x1A);
      }
    }
    const bool character_select_changed =
        css_state != prev_css_event_state || css_ptr != prev_css_event_ptr ||
        css_door_count != prev_css_event_door_count ||
        css_match_type != prev_css_match_type ||
        css_pending_scene_change != prev_css_pending_scene_change ||
        css_transition_request != prev_css_transition_request ||
        css_start_enabled != (prev_css_start_enabled != 0) ||
        css_active_port_1 != prev_css_active_port_1 ||
        css_active_port_2 != prev_css_active_port_2 ||
        css_port_character_kind[0] != prev_css_port_character_kind[0] ||
        css_port_character_kind[1] != prev_css_port_character_kind[1] ||
        css_port_character_kind[2] != prev_css_port_character_kind[2] ||
        css_port_character_kind[3] != prev_css_port_character_kind[3] ||
        css_port_slot_type[0] != prev_css_port_slot_type[0] ||
        css_port_slot_type[1] != prev_css_port_slot_type[1] ||
        css_port_slot_type[2] != prev_css_port_slot_type[2] ||
        css_port_slot_type[3] != prev_css_port_slot_type[3] ||
        css_port_color[0] != prev_css_port_color[0] ||
        css_port_color[1] != prev_css_port_color[1] ||
        css_port_color[2] != prev_css_port_color[2] ||
        css_port_color[3] != prev_css_port_color[3] ||
        css_port_slot[0] != prev_css_port_slot[0] ||
        css_port_slot[1] != prev_css_port_slot[1] ||
        css_port_slot[2] != prev_css_port_slot[2] ||
        css_port_slot[3] != prev_css_port_slot[3] ||
        css_door_state[0] != prev_css_door_state[0] ||
        css_door_state[1] != prev_css_door_state[1] ||
        css_door_state[2] != prev_css_door_state[2] ||
        css_door_state[3] != prev_css_door_state[3] ||
        css_cursor_ptr[0] != prev_css_cursor_ptr[0] ||
        css_cursor_ptr[1] != prev_css_cursor_ptr[1] ||
        css_cursor_ptr[2] != prev_css_cursor_ptr[2] ||
        css_cursor_ptr[3] != prev_css_cursor_ptr[3] ||
        css_cursor_state[0] != prev_css_cursor_state[0] ||
        css_cursor_state[1] != prev_css_cursor_state[1] ||
        css_cursor_state[2] != prev_css_cursor_state[2] ||
        css_cursor_state[3] != prev_css_cursor_state[3] ||
        css_cursor_grab[0] != prev_css_cursor_grab[0] ||
        css_cursor_grab[1] != prev_css_cursor_grab[1] ||
        css_cursor_grab[2] != prev_css_cursor_grab[2] ||
        css_cursor_grab[3] != prev_css_cursor_grab[3] ||
        css_cursor_x_bits[0] != prev_css_cursor_x_bits[0] ||
        css_cursor_x_bits[1] != prev_css_cursor_x_bits[1] ||
        css_cursor_x_bits[2] != prev_css_cursor_x_bits[2] ||
        css_cursor_x_bits[3] != prev_css_cursor_x_bits[3] ||
        css_cursor_y_bits[0] != prev_css_cursor_y_bits[0] ||
        css_cursor_y_bits[1] != prev_css_cursor_y_bits[1] ||
        css_cursor_y_bits[2] != prev_css_cursor_y_bits[2] ||
        css_cursor_y_bits[3] != prev_css_cursor_y_bits[3] ||
        css_tag_data_ptr[0] != prev_css_tag_data_ptr[0] ||
        css_tag_data_ptr[1] != prev_css_tag_data_ptr[1] ||
        css_tag_data_ptr[2] != prev_css_tag_data_ptr[2] ||
        css_tag_data_ptr[3] != prev_css_tag_data_ptr[3] ||
        css_tag_state[0] != prev_css_tag_state[0] ||
        css_tag_state[1] != prev_css_tag_state[1] ||
        css_tag_state[2] != prev_css_tag_state[2] ||
        css_tag_state[3] != prev_css_tag_state[3];
    const bool main_menu_changed =
        active_main_menu_flow &&
        (active_main_menu_flow->base_address != prev_main_menu_source_address ||
         active_main_menu_flow->cur_menu != prev_main_menu_kind ||
         active_main_menu_flow->prev_menu != prev_main_menu_prev_kind ||
         active_main_menu_flow->hovered_selection != prev_main_menu_hovered_selection ||
         active_main_menu_flow->confirmed_selection != prev_main_menu_confirmed_selection ||
         active_main_menu_flow->entering_menu != prev_main_menu_entering ||
         active_main_menu_flow->buttons != prev_main_menu_buttons ||
         custom_settings_menu_open != prev_custom_settings_menu_open ||
         retro_melee_enabled != prev_retro_melee_enabled ||
         randomized_stage_music_enabled != prev_randomized_stage_music_enabled ||
         scene_pending != prev_main_menu_scene_pending);
    const char* css_transition_state =
        MenuTransitionState(is_valid_ptr(css_ptr), scene_pending != 0, css_ready, css_door_count);
    const char* sss_transition_state =
        MenuTransitionState(is_valid_ptr(sss_ptr), scene_pending != 0, sss_ready, sss_lockout);
    const bool sss_selection_committed =
        (sss_confirm != 0 && sss_confirm != 0xFF) ||
        (sss_force != 0 && sss_force != 0xFF) ||
        (sss_start != 0 && sss_start != 0xFF);
    if (sss_selection_committed && sss_stage_select_load_id && sss_internal_stage_id)
    {
      latched_match_stage_select_load_id = sss_stage_select_load_id;
      latched_match_internal_stage_id = sss_internal_stage_id;
    }
    const char* stage_key =
        sss_internal_stage_id ? InternalStageIDKey(*sss_internal_stage_id) : nullptr;
    const char* stage_name =
        sss_internal_stage_id ? InternalStageIDName(*sss_internal_stage_id) : nullptr;
    const std::optional<u8> sss_slot_visibility_raw =
        sss_catalog_grid ? std::make_optional(sss_visibility_for_slot(sss_slot)) :
        sss_slot < 0x1E ? std::make_optional(mem.Read_U8(melee_offsets.stage_select_table + static_cast<u32>(sss_slot) * 0x1C + 0x08)) :
                          std::nullopt;
    const std::optional<u8> sss_custom_stage_hover_sss_slot =
        custom_stage_visibility_sentinel != 0xFF && sss_slot_has_asset(sss_slot) &&
                sss_slot_visibility_raw.has_value() && *sss_slot_visibility_raw >= 2 ?
            std::make_optional(sss_slot) :
            std::nullopt;
    std::optional<std::string> sss_custom_stage_dat_path;
    if (sss_custom_stage_hover_sss_slot && melee_offsets.custom_stage_dat_path_by_sss_slot != 0)
    {
      sss_custom_stage_dat_path = read_c_string(
          melee_offsets.custom_stage_dat_path_by_sss_slot +
              sss_asset_for_slot(*sss_custom_stage_hover_sss_slot) * 32,
          32);
    }
    if (sss_selection_committed)
    {
      if (sss_custom_stage_hover_sss_slot)
      {
        if (custom_stage_selected_sss_slot && *custom_stage_selected_sss_slot >= 0)
        {
          latched_match_custom_stage_sss_slot =
              static_cast<u8>(*custom_stage_selected_sss_slot);
        }
        else
        {
          latched_match_custom_stage_sss_slot = static_cast<u8>(
              sss_asset_for_slot(*sss_custom_stage_hover_sss_slot));
        }
        latched_match_custom_stage_dat_path = sss_custom_stage_dat_path;
      }
      else
      {
        latched_match_custom_stage_sss_slot.reset();
        latched_match_custom_stage_dat_path.reset();
      }
    }
    const std::optional<u8> decoded_pending_minor =
        pending_minor == 0 ? std::nullopt : std::make_optional<u8>(pending_minor - 1);
    u8 custom_stage_visible_slot_count = 0;
    std::optional<u8> custom_stage_single_visible_slot;
    if (custom_stage_visibility_sentinel != 0xFF)
    {
      // Logical catalog capacity is independent of the 29-entry asset banks.
      for (u8 custom_slot_index = 0; custom_slot_index < sss_logical_slots_per_page; ++custom_slot_index)
      {
        const u8 visibility = sss_visibility_for_slot(custom_slot_index);
        if (visibility >= 2)
        {
          ++custom_stage_visible_slot_count;
          if (custom_stage_visible_slot_count == 1)
            custom_stage_single_visible_slot = custom_slot_index;
          else
            custom_stage_single_visible_slot.reset();
        }
      }
    }
    const bool custom_stage_auto_start_enabled =
        custom_stage_preview_flag_0 != 0 || custom_stage_auto_start_request != 0;
    const bool sss_trigger_has_a = (sss_trigger_word & 0x0100) != 0;
    const bool sss_trigger_has_start = (sss_trigger_word & 0x1000) != 0;
    const bool sss_catalog_input_busy = sss_catalog_grid &&
        (mem.Read_U8(melee_offsets.custom_stage_sss_manage_state) != 0 ||
         mem.Read_U8(melee_offsets.custom_stage_sss_catalog_status) == 1 ||
         mem.Read_U8(melee_offsets.custom_stage_sss_catalog_status) == 3);
    const bool sss_random_available = !sss_catalog_grid ||
        (melee_offsets.custom_stage_sss_random_pool_count != 0 &&
         mem.Read_U16(melee_offsets.custom_stage_sss_random_pool_count) != 0);
    const bool sss_accept_gate_satisfied = sss_lockout == 0 && !sss_catalog_input_busy &&
        (sss_catalog_grid ?
            ((sss_trigger_has_start &&
              ((sss_catalog_dense_grid && sss_slot_has_asset(sss_slot)) || sss_random_available)) ||
             (sss_trigger_has_a && ((sss_slot == sss_random_slot && sss_random_available) ||
                                   (sss_slot_has_asset(sss_slot) &&
                                    sss_slot_visibility_raw.value_or(0) >= 2)))) :
            ((sss_slot == 30 && sss_trigger_has_start) ||
             (sss_slot == 29 && (sss_trigger_has_a || sss_trigger_has_start)) ||
             (sss_slot < 0x1E && (sss_trigger_has_a || sss_trigger_has_start) &&
              sss_slot_visibility_raw.value_or(0) >= 2)));
    const char* sss_selection_state = !is_valid_ptr(sss_ptr)     ? "inactive" :
                                      scene_pending != 0         ? "loading" :
                                      sss_start != 0 &&
                                              sss_start != 0xFF ? "start_pending" :
                                      sss_force != 0 &&
                                              sss_force != 0xFF ? "forced" :
                                      sss_confirm != 0 &&
                                              sss_confirm != 0xFF ? "confirmed" :
                                      sss_lockout != 0          ? "locked" :
                                      sss_slot == sss_random_slot ? "random_hover" :
                                      sss_slot == sss_no_hover_slot ? "no_hover" :
                                                                  "stage_hover";
    const char* sss_menu_key =
        curr_scene_key && (std::string_view(curr_scene_key) == "vs_sss" ||
                           std::string_view(curr_scene_key) == "training_sss" ||
                           std::string_view(curr_scene_key) == "tournament_sss") ?
            curr_scene_key :
        sss_ready && custom_stage_visibility_sentinel != 0xFF ? "training_sss" :
                                                                nullptr;
    const std::array<std::pair<const char*, bool>, 5> ready_states = {{
        {"vs_css", css_menu_key != nullptr && std::string_view(css_menu_key) == "vs_css" && css_ready},
        {"vs_sss",
         sss_menu_key != nullptr && std::string_view(sss_menu_key) == "vs_sss" && sss_ready},
        {"training_css",
         css_menu_key != nullptr && std::string_view(css_menu_key) == "training_css" && css_ready},
        {"training_sss",
         sss_menu_key != nullptr && std::string_view(sss_menu_key) == "training_sss" &&
             sss_ready},
        {"tournament_sss",
         sss_menu_key != nullptr && std::string_view(sss_menu_key) == "tournament_sss" &&
             sss_ready},
    }};
    const auto json_string_or_null = [](const char* value) {
      return value ? fmt::format("\"{}\"", EscapeJSONString(value)) : std::string("null");
    };
    const auto json_optional_string_or_null = [](const std::optional<std::string>& value) {
      return value ? fmt::format("\"{}\"", EscapeJSONString(*value)) : std::string("null");
    };
    const auto json_int_or_null = [](const std::optional<int>& value) {
      return value ? fmt::format("{}", *value) : std::string("null");
    };
    const auto json_u8_or_null = [](const std::optional<u8>& value) {
      return value ? fmt::format("{}", *value) : std::string("null");
    };
    const auto json_pointer_or_null = [&](u32 ptr) {
      return is_valid_ptr(ptr) ? fmt::format("\"0x{:08x}\"", ptr) : std::string("null");
    };
    struct StageVisualTreeSnapshot
    {
      std::string nodes_json = "[]";
      u32 node_count = 0;
      u32 hidden_node_count = 0;
      u32 dobj_node_count = 0;
      u32 dobj_count = 0;
      u32 pobj_count = 0;
      u32 visible_pobj_count = 0;
      u32 nonfinite_world_node_count = 0;
    };
    const auto snapshot_stage_visual_tree =
        [&](u32 root, u32 max_nodes, u32 max_dobjs_per_node,
            bool include_meta_details) -> StageVisualTreeSnapshot {
      StageVisualTreeSnapshot snapshot;
      std::string nodes_json = "[";
      std::function<void(u32, bool)> visit_jobj;
      visit_jobj = [&](u32 node, bool parent_hidden) {
        if (!is_valid_range(node, 0x88) || snapshot.node_count >= max_nodes)
          return;

        const u32 node_index = snapshot.node_count++;
        const u32 flags = mem.Read_U32(node + 0x14);
        const bool hidden = parent_hidden || (flags & 0x10) != 0;
        const u32 dobj = mem.Read_U32(node + 0x18);
        const float world_x = read_f32(node + 0x50);
        const float world_y = read_f32(node + 0x60);
        const float world_z = read_f32(node + 0x70);
        if (hidden)
          ++snapshot.hidden_node_count;
        if (!std::isfinite(world_x) || !std::isfinite(world_y) || !std::isfinite(world_z))
          ++snapshot.nonfinite_world_node_count;
        if (is_valid_range(dobj, 0x18))
          ++snapshot.dobj_node_count;

        u32 current_dobj = dobj;
        u32 node_dobj_count = 0;
        u32 hidden_dobj_count = 0;
        while (is_valid_range(current_dobj, 0x18) &&
               node_dobj_count < max_dobjs_per_node)
        {
          ++node_dobj_count;
          ++snapshot.dobj_count;
          const bool dobj_hidden = hidden || (mem.Read_U32(current_dobj + 0x14) & 1) != 0;
          if (dobj_hidden)
            ++hidden_dobj_count;
          u32 pobj = mem.Read_U32(current_dobj + 0x0C);
          for (u32 pobj_guard = 0; is_valid_range(pobj, 0x1C) && pobj_guard < 128;
               ++pobj_guard)
          {
            ++snapshot.pobj_count;
            if (!dobj_hidden)
              ++snapshot.visible_pobj_count;
            pobj = mem.Read_U32(pobj + 0x04);
          }
          current_dobj = mem.Read_U32(current_dobj + 0x04);
        }

        if (node_index != 0)
          nodes_json += ",";
        if (include_meta_details)
        {
          nodes_json += fmt::format(
              "{{\"index\":{},\"address\":\"0x{:08x}\",\"flags\":\"0x{:08x}\","
              "\"effective_hidden\":{},\"dobj\":{},\"dobj_count\":{},"
              "\"hidden_dobj_count\":{},\"translate\":[{:.3f},{:.3f},{:.3f}],"
              "\"scale\":[{:.3f},{:.3f},{:.3f}],"
              "\"world_origin\":{{\"x\":{},\"y\":{},\"z\":{}}},"
              "\"world_matrix\":[[{},{},{},{}],[{},{},{},{}],[{},{},{},{}]]}}",
              node_index, node, flags, hidden ? "true" : "false", json_pointer_or_null(dobj),
              node_dobj_count, hidden_dobj_count, read_f32(node + 0x38),
              read_f32(node + 0x3C), read_f32(node + 0x40), read_f32(node + 0x2C),
              read_f32(node + 0x30), read_f32(node + 0x34), JSONFiniteFloat(world_x, 4),
              JSONFiniteFloat(world_y, 4), JSONFiniteFloat(world_z, 4),
              JSONFiniteFloat(read_f32(node + 0x44), 5),
              JSONFiniteFloat(read_f32(node + 0x48), 5),
              JSONFiniteFloat(read_f32(node + 0x4C), 5), JSONFiniteFloat(world_x, 5),
              JSONFiniteFloat(read_f32(node + 0x54), 5),
              JSONFiniteFloat(read_f32(node + 0x58), 5),
              JSONFiniteFloat(read_f32(node + 0x5C), 5), JSONFiniteFloat(world_y, 5),
              JSONFiniteFloat(read_f32(node + 0x64), 5),
              JSONFiniteFloat(read_f32(node + 0x68), 5),
              JSONFiniteFloat(read_f32(node + 0x6C), 5), JSONFiniteFloat(world_z, 5));
        }
        else
        {
          nodes_json += fmt::format(
              "{{\"index\":{},\"address\":\"0x{:08x}\",\"flags\":\"0x{:08x}\","
              "\"effective_hidden\":{},\"dobj\":{},\"translate\":[{},{},{}],"
              "\"world_origin\":{{\"x\":{},\"y\":{},\"z\":{}}},"
              "\"world_matrix\":[[{},{},{},{}],[{},{},{},{}],[{},{},{},{}]]}}",
              node_index, node, flags, hidden ? "true" : "false", json_pointer_or_null(dobj),
              JSONFiniteFloat(read_f32(node + 0x38), 4),
              JSONFiniteFloat(read_f32(node + 0x3C), 4),
              JSONFiniteFloat(read_f32(node + 0x40), 4), JSONFiniteFloat(world_x, 4),
              JSONFiniteFloat(world_y, 4), JSONFiniteFloat(world_z, 4),
              JSONFiniteFloat(read_f32(node + 0x44), 5),
              JSONFiniteFloat(read_f32(node + 0x48), 5),
              JSONFiniteFloat(read_f32(node + 0x4C), 5), JSONFiniteFloat(world_x, 5),
              JSONFiniteFloat(read_f32(node + 0x54), 5),
              JSONFiniteFloat(read_f32(node + 0x58), 5),
              JSONFiniteFloat(read_f32(node + 0x5C), 5), JSONFiniteFloat(world_y, 5),
              JSONFiniteFloat(read_f32(node + 0x64), 5),
              JSONFiniteFloat(read_f32(node + 0x68), 5),
              JSONFiniteFloat(read_f32(node + 0x6C), 5), JSONFiniteFloat(world_z, 5));
        }

        const u32 child = mem.Read_U32(node + 0x10);
        const u32 next = mem.Read_U32(node + 0x08);
        visit_jobj(child, hidden);
        visit_jobj(next, parent_hidden);
      };
      visit_jobj(root, false);
      nodes_json += "]";
      snapshot.nodes_json = std::move(nodes_json);
      return snapshot;
    };
    static constexpr std::string_view kExternalStageRuntimeSchema =
        "melee.external_stage.runtime/v1";
    const bool external_stage_runtime_offsets_present =
        melee_offsets.external_stage_runtime_kind != 0 &&
        melee_offsets.external_stage_runtime_load_status != 0 &&
        melee_offsets.external_stage_runtime_failure_reason != 0 &&
        melee_offsets.external_stage_runtime_archive != 0 &&
        melee_offsets.external_stage_runtime_host_data != 0 &&
        melee_offsets.external_stage_runtime_host_stage_id != 0 &&
        melee_offsets.external_stage_runtime_configured_map_count != 0 &&
        melee_offsets.external_stage_runtime_ground_map_count != 0 &&
        melee_offsets.external_stage_runtime_ground_create_count != 0 &&
        melee_offsets.external_stage_runtime_last_map_id != 0 &&
        melee_offsets.external_stage_runtime_map_head != 0 &&
        melee_offsets.external_stage_runtime_last_ground_gobj != 0 &&
        melee_offsets.external_stage_address_remap_count != 0 &&
        melee_offsets.external_stage_runtime_factory_remap_count != 0 &&
        melee_offsets.external_stage_runtime_factory_address != 0 &&
        melee_offsets.external_stage_runtime_factory_patch_address != 0 &&
        melee_offsets.external_stage_runtime_factory_instruction != 0 &&
        melee_offsets.external_stage_runtime_object_attach_count != 0 &&
        melee_offsets.external_stage_runtime_object_existing_kind != 0 &&
        melee_offsets.external_stage_runtime_object_requested_kind != 0 &&
        melee_offsets.external_stage_runtime_object_gobj != 0 &&
        melee_offsets.external_stage_runtime_object_address != 0 &&
        melee_offsets.external_stage_runtime_lifecycle_status != 0 &&
        melee_offsets.external_stage_runtime_lifecycle_callback != 0 &&
        melee_offsets.external_stage_runtime_damage_hazard_register_count != 0 &&
        melee_offsets.external_stage_runtime_damage_hazard_ground != 0 &&
        melee_offsets.external_stage_runtime_damage_hazard_callback != 0 &&
        melee_offsets.external_stage_runtime_damage_hazard_call_count != 0 &&
        melee_offsets.external_stage_runtime_damage_hazard_active_count != 0 &&
        melee_offsets.external_stage_runtime_stage_sfx_call_count != 0 &&
        melee_offsets.external_stage_runtime_last_stage_sfx_id != 0 &&
        melee_offsets.external_stage_runtime_bridged_stage_sfx_count != 0 &&
        melee_offsets.external_stage_runtime_actor_proc_call_count != 0 &&
        melee_offsets.external_stage_runtime_actor_sanitize_count != 0 &&
        melee_offsets.external_stage_runtime_actor_quarantine_count != 0 &&
        melee_offsets.external_stage_runtime_actor_binding_count != 0 &&
        melee_offsets.external_stage_runtime_actor_binding_miss_count != 0 &&
        melee_offsets.external_stage_runtime_actor_binding_release_count != 0 &&
        melee_offsets.external_stage_runtime_last_sanitized_map_id != 0 &&
        melee_offsets.external_stage_runtime_last_quarantined_map_id != 0 &&
        melee_offsets.external_stage_runtime_quarantined_map_mask != 0 &&
        melee_offsets.external_stage_runtime_quarantined_map_mask_high != 0 &&
        melee_offsets.fighter_damage_hazard_slot != 0 &&
        melee_offsets.fighter_damage_hazard_count != 0;
    const bool external_stage_mex_offsets_present =
        melee_offsets.external_stage_runtime_mex_source_kind != 0 &&
        melee_offsets.external_stage_runtime_mex_internal_id != 0 &&
        melee_offsets.external_stage_runtime_mex_callback_family != 0 &&
        melee_offsets.external_stage_runtime_mex_companion_path != 0 &&
        melee_offsets.external_stage_runtime_mex_source_stage_filename != 0 &&
        melee_offsets.external_stage_runtime_mex_companion_archive != 0 &&
        melee_offsets.external_stage_runtime_mex_data != 0 &&
        melee_offsets.external_stage_runtime_mex_descriptor != 0 &&
        melee_offsets.external_stage_runtime_mex_map_callback_mode != 0 &&
        melee_offsets.external_stage_runtime_mex_map_callbacks != 0 &&
        melee_offsets.external_stage_runtime_mex_resolved_map_callbacks != 0 &&
        melee_offsets.external_stage_runtime_mex_map_callback_count != 0 &&
        melee_offsets.external_stage_runtime_mex_moving_collision != 0 &&
        melee_offsets.external_stage_runtime_mex_moving_collision_count != 0 &&
        melee_offsets.external_stage_runtime_mex_direct_callback_count != 0 &&
        melee_offsets.external_stage_runtime_mex_remapped_callback_count != 0 &&
        melee_offsets.external_stage_runtime_mex_unmapped_callback != 0;
    if (external_stage_runtime_offsets_present)
    {
      const bool ranges_valid =
          is_valid_range(melee_offsets.external_stage_runtime_kind, sizeof(u8)) &&
          is_valid_range(melee_offsets.external_stage_runtime_load_status, sizeof(u8)) &&
          is_valid_range(melee_offsets.external_stage_runtime_failure_reason, sizeof(u8)) &&
          is_valid_range(melee_offsets.external_stage_runtime_archive, sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_host_data, sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_host_stage_id, sizeof(u16)) &&
          is_valid_range(melee_offsets.external_stage_runtime_configured_map_count, sizeof(u16)) &&
          is_valid_range(melee_offsets.external_stage_runtime_ground_map_count, sizeof(u16)) &&
          is_valid_range(melee_offsets.external_stage_runtime_ground_create_count, sizeof(u16)) &&
          is_valid_range(melee_offsets.external_stage_runtime_last_map_id, sizeof(u16)) &&
          is_valid_range(melee_offsets.external_stage_runtime_map_head, sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_last_ground_gobj, sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_address_remap_count, sizeof(u16)) &&
          is_valid_range(melee_offsets.external_stage_runtime_factory_remap_count, sizeof(u16)) &&
          is_valid_range(melee_offsets.external_stage_runtime_factory_address, sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_factory_patch_address, sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_factory_instruction, sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_object_attach_count, sizeof(u16)) &&
          is_valid_range(melee_offsets.external_stage_runtime_object_existing_kind, sizeof(u8)) &&
          is_valid_range(melee_offsets.external_stage_runtime_object_requested_kind, sizeof(u8)) &&
          is_valid_range(melee_offsets.external_stage_runtime_object_gobj, sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_object_address, sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_lifecycle_status, sizeof(u8)) &&
          is_valid_range(melee_offsets.external_stage_runtime_lifecycle_callback, sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_damage_hazard_register_count,
                         sizeof(u16)) &&
          is_valid_range(melee_offsets.external_stage_runtime_damage_hazard_ground,
                         sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_damage_hazard_callback,
                         sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_damage_hazard_call_count,
                         sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_damage_hazard_active_count,
                         sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_stage_sfx_call_count,
                         sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_last_stage_sfx_id,
                         sizeof(s32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_bridged_stage_sfx_count,
                         sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_actor_proc_call_count,
                         sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_actor_sanitize_count,
                         sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_actor_quarantine_count,
                         sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_actor_binding_count,
                         sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_actor_binding_miss_count,
                         sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_actor_binding_release_count,
                         sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_last_sanitized_map_id,
                         sizeof(u16)) &&
          is_valid_range(melee_offsets.external_stage_runtime_last_quarantined_map_id,
                         sizeof(u16)) &&
          is_valid_range(melee_offsets.external_stage_runtime_quarantined_map_mask,
                         sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_quarantined_map_mask_high,
                         sizeof(u32)) &&
          is_valid_range(melee_offsets.fighter_damage_hazard_slot, 3 * sizeof(u32)) &&
          is_valid_range(melee_offsets.fighter_damage_hazard_count, sizeof(u32));
      const bool mex_ranges_valid =
          external_stage_mex_offsets_present &&
          is_valid_range(melee_offsets.external_stage_runtime_mex_source_kind, sizeof(u8)) &&
          is_valid_range(melee_offsets.external_stage_runtime_mex_internal_id, sizeof(u16)) &&
          is_valid_range(melee_offsets.external_stage_runtime_mex_callback_family, sizeof(u8)) &&
          is_valid_range(melee_offsets.external_stage_runtime_mex_companion_path, sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_mex_source_stage_filename,
                         sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_mex_companion_archive,
                         sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_mex_data, sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_mex_descriptor, sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_mex_map_callback_mode,
                         sizeof(u8)) &&
          is_valid_range(melee_offsets.external_stage_runtime_mex_map_callbacks, sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_mex_resolved_map_callbacks,
                         sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_mex_map_callback_count,
                         sizeof(u16)) &&
          is_valid_range(melee_offsets.external_stage_runtime_mex_moving_collision,
                         sizeof(u32)) &&
          is_valid_range(melee_offsets.external_stage_runtime_mex_moving_collision_count,
                         sizeof(u16)) &&
          is_valid_range(melee_offsets.external_stage_runtime_mex_direct_callback_count,
                         sizeof(u16)) &&
          is_valid_range(melee_offsets.external_stage_runtime_mex_remapped_callback_count,
                         sizeof(u16)) &&
          is_valid_range(melee_offsets.external_stage_runtime_mex_unmapped_callback,
                         sizeof(u32));
      u8 kind = 0;
      u8 load_status = 0;
      u8 failure_reason = 0;
      u32 archive = 0;
      u32 host_data = 0;
      s16 host_stage_id = -1;
      s16 configured_map_count = -1;
      s16 ground_map_count = -1;
      s16 ground_create_count = 0;
      s16 last_map_id = -1;
      u32 map_head = 0;
      u32 last_ground_gobj = 0;
      u16 address_remap_count = 0;
      u16 factory_remap_count = 0;
      u32 factory_address = 0;
      u32 factory_patch_address = 0;
      u32 factory_instruction = 0;
      u16 object_attach_count = 0;
      u8 object_existing_kind = 0xFF;
      u8 object_requested_kind = 0xFF;
      u32 object_gobj = 0;
      u32 object_address = 0;
      u8 lifecycle_status = 0;
      u32 lifecycle_callback = 0;
      u16 damage_hazard_register_count = 0;
      u32 damage_hazard_ground = 0;
      u32 damage_hazard_callback = 0;
      u32 damage_hazard_call_count = 0;
      u32 damage_hazard_active_count = 0;
      u32 stage_sfx_call_count = 0;
      s32 last_stage_sfx_id = -1;
      u32 bridged_stage_sfx_count = 0;
      u32 actor_proc_call_count = 0;
      u32 actor_sanitize_count = 0;
      u32 actor_quarantine_count = 0;
      u32 actor_binding_count = 0;
      u32 actor_binding_miss_count = 0;
      u32 actor_binding_release_count = 0;
      s16 last_sanitized_map_id = -1;
      s16 last_quarantined_map_id = -1;
      u32 quarantined_map_mask = 0;
      u32 quarantined_map_mask_high = 0;
      u8 mex_source_kind = 0;
      u16 mex_internal_id = 0;
      u8 mex_callback_family = 0;
      u32 mex_companion_path = 0;
      u32 mex_source_stage_filename = 0;
      u32 mex_companion_archive = 0;
      u32 mex_data = 0;
      u32 mex_descriptor = 0;
      u8 mex_map_callback_mode = 0;
      u32 mex_map_callbacks = 0;
      u32 mex_resolved_map_callbacks = 0;
      s16 mex_map_callback_count = 0;
      u32 mex_moving_collision = 0;
      s16 mex_moving_collision_count = 0;
      u16 mex_direct_callback_count = 0;
      u16 mex_remapped_callback_count = 0;
      u32 mex_unmapped_callback = 0;
      u32 registered_damage_hazard_count = 0;
      u32 registered_damage_hazard_ground = 0;
      u32 registered_damage_hazard_type = 0;
      u32 registered_damage_hazard_callback = 0;
      bool no_damage_rule = false;
      if (ranges_valid)
      {
        kind = mem.Read_U8(melee_offsets.external_stage_runtime_kind);
        load_status = mem.Read_U8(melee_offsets.external_stage_runtime_load_status);
        failure_reason = mem.Read_U8(melee_offsets.external_stage_runtime_failure_reason);
        archive = mem.Read_U32(melee_offsets.external_stage_runtime_archive);
        host_data = mem.Read_U32(melee_offsets.external_stage_runtime_host_data);
        host_stage_id = static_cast<s16>(
            mem.Read_U16(melee_offsets.external_stage_runtime_host_stage_id));
        configured_map_count = static_cast<s16>(
            mem.Read_U16(melee_offsets.external_stage_runtime_configured_map_count));
        ground_map_count = static_cast<s16>(
            mem.Read_U16(melee_offsets.external_stage_runtime_ground_map_count));
        ground_create_count = static_cast<s16>(
            mem.Read_U16(melee_offsets.external_stage_runtime_ground_create_count));
        last_map_id =
            static_cast<s16>(mem.Read_U16(melee_offsets.external_stage_runtime_last_map_id));
        map_head = mem.Read_U32(melee_offsets.external_stage_runtime_map_head);
        last_ground_gobj = mem.Read_U32(melee_offsets.external_stage_runtime_last_ground_gobj);
        address_remap_count = mem.Read_U16(melee_offsets.external_stage_address_remap_count);
        factory_remap_count =
            mem.Read_U16(melee_offsets.external_stage_runtime_factory_remap_count);
        factory_address = mem.Read_U32(melee_offsets.external_stage_runtime_factory_address);
        factory_patch_address =
            mem.Read_U32(melee_offsets.external_stage_runtime_factory_patch_address);
        factory_instruction =
            mem.Read_U32(melee_offsets.external_stage_runtime_factory_instruction);
        object_attach_count =
            mem.Read_U16(melee_offsets.external_stage_runtime_object_attach_count);
        object_existing_kind =
            mem.Read_U8(melee_offsets.external_stage_runtime_object_existing_kind);
        object_requested_kind =
            mem.Read_U8(melee_offsets.external_stage_runtime_object_requested_kind);
        object_gobj = mem.Read_U32(melee_offsets.external_stage_runtime_object_gobj);
        object_address = mem.Read_U32(melee_offsets.external_stage_runtime_object_address);
        lifecycle_status =
            mem.Read_U8(melee_offsets.external_stage_runtime_lifecycle_status);
        lifecycle_callback =
            mem.Read_U32(melee_offsets.external_stage_runtime_lifecycle_callback);
        damage_hazard_register_count = mem.Read_U16(
            melee_offsets.external_stage_runtime_damage_hazard_register_count);
        damage_hazard_ground =
            mem.Read_U32(melee_offsets.external_stage_runtime_damage_hazard_ground);
        damage_hazard_callback =
            mem.Read_U32(melee_offsets.external_stage_runtime_damage_hazard_callback);
        damage_hazard_call_count =
            mem.Read_U32(melee_offsets.external_stage_runtime_damage_hazard_call_count);
        damage_hazard_active_count =
            mem.Read_U32(melee_offsets.external_stage_runtime_damage_hazard_active_count);
        stage_sfx_call_count =
            mem.Read_U32(melee_offsets.external_stage_runtime_stage_sfx_call_count);
        last_stage_sfx_id = static_cast<s32>(
            mem.Read_U32(melee_offsets.external_stage_runtime_last_stage_sfx_id));
        bridged_stage_sfx_count =
            mem.Read_U32(melee_offsets.external_stage_runtime_bridged_stage_sfx_count);
        actor_proc_call_count =
            mem.Read_U32(melee_offsets.external_stage_runtime_actor_proc_call_count);
        actor_sanitize_count =
            mem.Read_U32(melee_offsets.external_stage_runtime_actor_sanitize_count);
        actor_quarantine_count =
            mem.Read_U32(melee_offsets.external_stage_runtime_actor_quarantine_count);
        actor_binding_count =
            mem.Read_U32(melee_offsets.external_stage_runtime_actor_binding_count);
        actor_binding_miss_count =
            mem.Read_U32(melee_offsets.external_stage_runtime_actor_binding_miss_count);
        actor_binding_release_count =
            mem.Read_U32(melee_offsets.external_stage_runtime_actor_binding_release_count);
        last_sanitized_map_id = static_cast<s16>(
            mem.Read_U16(melee_offsets.external_stage_runtime_last_sanitized_map_id));
        last_quarantined_map_id = static_cast<s16>(
            mem.Read_U16(melee_offsets.external_stage_runtime_last_quarantined_map_id));
        quarantined_map_mask =
            mem.Read_U32(melee_offsets.external_stage_runtime_quarantined_map_mask);
        quarantined_map_mask_high =
            mem.Read_U32(melee_offsets.external_stage_runtime_quarantined_map_mask_high);
        registered_damage_hazard_count = mem.Read_U32(melee_offsets.fighter_damage_hazard_count);
        registered_damage_hazard_ground = mem.Read_U32(melee_offsets.fighter_damage_hazard_slot);
        registered_damage_hazard_type =
            mem.Read_U32(melee_offsets.fighter_damage_hazard_slot + sizeof(u32));
        registered_damage_hazard_callback =
            mem.Read_U32(melee_offsets.fighter_damage_hazard_slot + 2 * sizeof(u32));
        if (is_valid_range(melee_offsets.match_state + 0x24CD, sizeof(u8)))
          no_damage_rule = (mem.Read_U8(melee_offsets.match_state + 0x24CD) & 0x20) != 0;
      }
      if (mex_ranges_valid)
      {
        mex_source_kind = mem.Read_U8(melee_offsets.external_stage_runtime_mex_source_kind);
        mex_internal_id = mem.Read_U16(melee_offsets.external_stage_runtime_mex_internal_id);
        mex_callback_family =
            mem.Read_U8(melee_offsets.external_stage_runtime_mex_callback_family);
        mex_companion_path =
            mem.Read_U32(melee_offsets.external_stage_runtime_mex_companion_path);
        mex_source_stage_filename =
            mem.Read_U32(melee_offsets.external_stage_runtime_mex_source_stage_filename);
        mex_companion_archive =
            mem.Read_U32(melee_offsets.external_stage_runtime_mex_companion_archive);
        mex_data = mem.Read_U32(melee_offsets.external_stage_runtime_mex_data);
        mex_descriptor = mem.Read_U32(melee_offsets.external_stage_runtime_mex_descriptor);
        mex_map_callback_mode =
            mem.Read_U8(melee_offsets.external_stage_runtime_mex_map_callback_mode);
        mex_map_callbacks =
            mem.Read_U32(melee_offsets.external_stage_runtime_mex_map_callbacks);
        mex_resolved_map_callbacks =
            mem.Read_U32(melee_offsets.external_stage_runtime_mex_resolved_map_callbacks);
        mex_map_callback_count = static_cast<s16>(
            mem.Read_U16(melee_offsets.external_stage_runtime_mex_map_callback_count));
        mex_moving_collision =
            mem.Read_U32(melee_offsets.external_stage_runtime_mex_moving_collision);
        mex_moving_collision_count = static_cast<s16>(
            mem.Read_U16(melee_offsets.external_stage_runtime_mex_moving_collision_count));
        mex_direct_callback_count =
            mem.Read_U16(melee_offsets.external_stage_runtime_mex_direct_callback_count);
        mex_remapped_callback_count =
            mem.Read_U16(melee_offsets.external_stage_runtime_mex_remapped_callback_count);
        mex_unmapped_callback =
            mem.Read_U32(melee_offsets.external_stage_runtime_mex_unmapped_callback);
      }
      const std::optional<std::string> mex_companion_path_text =
          mex_ranges_valid ? read_c_string(mex_companion_path, 32) : std::nullopt;
      const std::optional<std::string> mex_source_stage_filename_text =
          mex_ranges_valid ? read_c_string(mex_source_stage_filename, 32) : std::nullopt;

      u64 runtime_hash = kAgentFNV1a64Offset;
      AgentFNV1a64UpdateString(&runtime_hash, kExternalStageRuntimeSchema);
      AgentFNV1a64UpdateU8(&runtime_hash, ranges_valid ? 1 : 0);
      AgentFNV1a64UpdateU8(&runtime_hash, kind);
      AgentFNV1a64UpdateU8(&runtime_hash, load_status);
      AgentFNV1a64UpdateU8(&runtime_hash, failure_reason);
      AgentFNV1a64UpdateU32(&runtime_hash, archive);
      AgentFNV1a64UpdateU32(&runtime_hash, host_data);
      AgentFNV1a64UpdateU16(&runtime_hash, static_cast<u16>(host_stage_id));
      AgentFNV1a64UpdateU16(&runtime_hash, static_cast<u16>(configured_map_count));
      AgentFNV1a64UpdateU16(&runtime_hash, static_cast<u16>(ground_map_count));
      AgentFNV1a64UpdateU16(&runtime_hash, static_cast<u16>(ground_create_count));
      AgentFNV1a64UpdateU16(&runtime_hash, static_cast<u16>(last_map_id));
      AgentFNV1a64UpdateU32(&runtime_hash, map_head);
      AgentFNV1a64UpdateU32(&runtime_hash, last_ground_gobj);
      AgentFNV1a64UpdateU16(&runtime_hash, address_remap_count);
      AgentFNV1a64UpdateU16(&runtime_hash, factory_remap_count);
      AgentFNV1a64UpdateU32(&runtime_hash, factory_address);
      AgentFNV1a64UpdateU32(&runtime_hash, factory_patch_address);
      AgentFNV1a64UpdateU32(&runtime_hash, factory_instruction);
      AgentFNV1a64UpdateU16(&runtime_hash, object_attach_count);
      AgentFNV1a64UpdateU8(&runtime_hash, object_existing_kind);
      AgentFNV1a64UpdateU8(&runtime_hash, object_requested_kind);
      AgentFNV1a64UpdateU32(&runtime_hash, object_gobj);
      AgentFNV1a64UpdateU32(&runtime_hash, object_address);
      AgentFNV1a64UpdateU8(&runtime_hash, lifecycle_status);
      AgentFNV1a64UpdateU32(&runtime_hash, lifecycle_callback);
      AgentFNV1a64UpdateU16(&runtime_hash, damage_hazard_register_count);
      AgentFNV1a64UpdateU32(&runtime_hash, damage_hazard_ground);
      AgentFNV1a64UpdateU32(&runtime_hash, damage_hazard_callback);
      AgentFNV1a64UpdateU32(&runtime_hash, damage_hazard_call_count / 60);
      AgentFNV1a64UpdateU32(&runtime_hash, damage_hazard_active_count);
      AgentFNV1a64UpdateU32(&runtime_hash, stage_sfx_call_count);
      AgentFNV1a64UpdateU32(&runtime_hash, static_cast<u32>(last_stage_sfx_id));
      AgentFNV1a64UpdateU32(&runtime_hash, bridged_stage_sfx_count);
      AgentFNV1a64UpdateU32(&runtime_hash, actor_proc_call_count / 60);
      AgentFNV1a64UpdateU32(&runtime_hash, actor_sanitize_count);
      AgentFNV1a64UpdateU32(&runtime_hash, actor_quarantine_count);
      AgentFNV1a64UpdateU32(&runtime_hash, actor_binding_count);
      AgentFNV1a64UpdateU32(&runtime_hash, actor_binding_miss_count);
      AgentFNV1a64UpdateU32(&runtime_hash, actor_binding_release_count);
      AgentFNV1a64UpdateU16(&runtime_hash, static_cast<u16>(last_sanitized_map_id));
      AgentFNV1a64UpdateU16(&runtime_hash, static_cast<u16>(last_quarantined_map_id));
      AgentFNV1a64UpdateU32(&runtime_hash, quarantined_map_mask);
      AgentFNV1a64UpdateU32(&runtime_hash, quarantined_map_mask_high);
      AgentFNV1a64UpdateU32(&runtime_hash, registered_damage_hazard_count);
      AgentFNV1a64UpdateU32(&runtime_hash, registered_damage_hazard_ground);
      AgentFNV1a64UpdateU32(&runtime_hash, registered_damage_hazard_type);
      AgentFNV1a64UpdateU32(&runtime_hash, registered_damage_hazard_callback);
      AgentFNV1a64UpdateU8(&runtime_hash, no_damage_rule ? 1 : 0);
      AgentFNV1a64UpdateU8(&runtime_hash, external_stage_mex_offsets_present ? 1 : 0);
      AgentFNV1a64UpdateU8(&runtime_hash, mex_ranges_valid ? 1 : 0);
      AgentFNV1a64UpdateU8(&runtime_hash, mex_source_kind);
      AgentFNV1a64UpdateU16(&runtime_hash, mex_internal_id);
      AgentFNV1a64UpdateU8(&runtime_hash, mex_callback_family);
      AgentFNV1a64UpdateU32(&runtime_hash, mex_companion_path);
      AgentFNV1a64UpdateU32(&runtime_hash, mex_source_stage_filename);
      AgentFNV1a64UpdateU32(&runtime_hash, mex_companion_archive);
      AgentFNV1a64UpdateU32(&runtime_hash, mex_data);
      AgentFNV1a64UpdateU32(&runtime_hash, mex_descriptor);
      AgentFNV1a64UpdateU8(&runtime_hash, mex_map_callback_mode);
      AgentFNV1a64UpdateU32(&runtime_hash, mex_map_callbacks);
      AgentFNV1a64UpdateU32(&runtime_hash, mex_resolved_map_callbacks);
      AgentFNV1a64UpdateU16(&runtime_hash, static_cast<u16>(mex_map_callback_count));
      AgentFNV1a64UpdateU32(&runtime_hash, mex_moving_collision);
      AgentFNV1a64UpdateU16(&runtime_hash, static_cast<u16>(mex_moving_collision_count));
      AgentFNV1a64UpdateU16(&runtime_hash, mex_direct_callback_count);
      AgentFNV1a64UpdateU16(&runtime_hash, mex_remapped_callback_count);
      AgentFNV1a64UpdateU32(&runtime_hash, mex_unmapped_callback);
      if (runtime_hash != prev_external_stage_runtime_hash)
      {
        prev_external_stage_runtime_hash = runtime_hash;
        const std::string mex_json = fmt::format(
            "{{\"offsets_present\":{},\"ranges_valid\":{},\"active\":{},"
            "\"source_kind\":{},\"internal_id\":{},\"callback_family\":{},"
            "\"companion_path\":{},\"source_stage_filename\":{},"
            "\"companion_archive\":{},\"mex_data\":{},\"descriptor\":{},"
            "\"map_callback_mode\":{},\"map_callbacks\":{},"
            "\"resolved_map_callbacks\":{},\"map_callback_count\":{},"
            "\"moving_collision\":{},\"moving_collision_count\":{},"
            "\"direct_callback_count\":{},\"remapped_callback_count\":{},"
            "\"unmapped_callback\":{}}}",
            external_stage_mex_offsets_present ? "true" : "false",
            mex_ranges_valid ? "true" : "false", kind == 10 ? "true" : "false",
            mex_source_kind, mex_internal_id, mex_callback_family,
            json_optional_string_or_null(mex_companion_path_text),
            json_optional_string_or_null(mex_source_stage_filename_text),
            json_pointer_or_null(mex_companion_archive), json_pointer_or_null(mex_data),
            json_pointer_or_null(mex_descriptor), mex_map_callback_mode,
            json_pointer_or_null(mex_map_callbacks),
            json_pointer_or_null(mex_resolved_map_callbacks), mex_map_callback_count,
            json_pointer_or_null(mex_moving_collision), mex_moving_collision_count,
            mex_direct_callback_count, mex_remapped_callback_count,
            json_pointer_or_null(mex_unmapped_callback));
        EmitAgentTelemetry(
            "external_stage.runtime", frame,
            fmt::format(
                "{{\"schema\":\"{}\",\"state_hash\":\"{:016x}\","
                "\"offsets_present\":true,\"ranges_valid\":{},\"kind\":{},"
                "\"load_status\":{},\"failure_reason\":{},\"archive\":{},"
                "\"host_data\":{},\"host_stage_id\":{},"
                "\"configured_map_count\":{},"
                "\"ground_map_count\":{},\"ground_create_count\":{},"
                "\"last_map_id\":{},\"map_head\":{},\"last_ground_gobj\":{},"
                "\"address_remap_count\":{},\"factory_remap_count\":{},"
                "\"factory_address\":{},\"factory_patch_address\":{},"
                "\"factory_instruction\":\"0x{:08x}\","
                "\"object_attach_count\":{},\"object_existing_kind\":{},"
                "\"object_requested_kind\":{},\"object_gobj\":{},"
                "\"object_address\":{},\"lifecycle_status\":{},"
                "\"lifecycle_callback\":{},"
                "\"damage_hazard_register_count\":{},"
                "\"damage_hazard_ground\":{},"
                "\"damage_hazard_callback\":{},"
                "\"damage_hazard_call_count\":{},"
                "\"damage_hazard_active_count\":{},"
                "\"stage_sfx_call_count\":{},\"last_stage_sfx_id\":{},"
                "\"bridged_stage_sfx_count\":{},"
                "\"actor_proc_call_count\":{},"
                "\"actor_sanitize_count\":{},"
                "\"actor_quarantine_count\":{},"
                "\"actor_binding_count\":{},"
                "\"actor_binding_miss_count\":{},"
                "\"actor_binding_release_count\":{},"
                "\"last_sanitized_map_id\":{},"
                "\"last_quarantined_map_id\":{},"
                "\"quarantined_map_mask\":\"0x{:08x}\","
                "\"quarantined_map_mask_high\":\"0x{:08x}\","
                "\"registered_damage_hazard_count\":{},"
                "\"registered_damage_hazard_ground\":{},"
                "\"registered_damage_hazard_type\":{},"
                "\"registered_damage_hazard_callback\":{},"
                "\"no_damage_rule\":{},\"mex\":{}}}",
                kExternalStageRuntimeSchema, runtime_hash,
                ranges_valid ? "true" : "false", kind, load_status,
                failure_reason, json_pointer_or_null(archive),
                json_pointer_or_null(host_data), host_stage_id,
                configured_map_count, ground_map_count, ground_create_count, last_map_id,
                json_pointer_or_null(map_head), json_pointer_or_null(last_ground_gobj),
                address_remap_count, factory_remap_count,
                json_pointer_or_null(factory_address), json_pointer_or_null(factory_patch_address),
                factory_instruction, object_attach_count, object_existing_kind,
                object_requested_kind, json_pointer_or_null(object_gobj),
                json_pointer_or_null(object_address), lifecycle_status,
                json_pointer_or_null(lifecycle_callback), damage_hazard_register_count,
                json_pointer_or_null(damage_hazard_ground),
                json_pointer_or_null(damage_hazard_callback), damage_hazard_call_count,
                damage_hazard_active_count, stage_sfx_call_count, last_stage_sfx_id,
                bridged_stage_sfx_count, actor_proc_call_count, actor_sanitize_count,
                actor_quarantine_count, actor_binding_count, actor_binding_miss_count,
                actor_binding_release_count, last_sanitized_map_id,
                last_quarantined_map_id, quarantined_map_mask,
                quarantined_map_mask_high,
                registered_damage_hazard_count,
                json_pointer_or_null(registered_damage_hazard_ground),
                registered_damage_hazard_type,
                json_pointer_or_null(registered_damage_hazard_callback),
                no_damage_rule ? "true" : "false", mex_json));
      }
    }
    static constexpr std::string_view kMetaStageBundleSchema = "melee.meta_stage.bundle/v1";
    static constexpr std::string_view kMetaStageBundleHashAlgorithm = "fnv1a64-grcb-header-v1";
    static constexpr u32 kMetaStageBundleMagicGRCB = 0x47524342;
    static constexpr u32 kMetaStageBundleHeaderSize = 36;
    const bool meta_stage_bundle_offsets_present =
        melee_offsets.custom_meta_bundle_buffer != 0 && melee_offsets.custom_meta_bundle_size != 0 &&
        melee_offsets.custom_meta_selected_bundle_stage_index != 0 &&
        melee_offsets.custom_meta_bundle_ready != 0;
    if (meta_stage_bundle_offsets_present)
    {
      const bool control_ranges_valid =
          is_valid_range(melee_offsets.custom_meta_bundle_size, sizeof(u32)) &&
          is_valid_range(melee_offsets.custom_meta_selected_bundle_stage_index, sizeof(u16)) &&
          is_valid_range(melee_offsets.custom_meta_bundle_ready, sizeof(u8));
      u8 bundle_ready = 0;
      u32 bundle_size = 0;
      u16 selected_stage_index = 0;
      bool header_readable = false;
      u32 magic = 0;
      u16 version = 0;
      u16 header_size = 0;
      u32 total_size = 0;
      u16 stage_count = 0;
      u16 string_count = 0;
      u32 packages_offset = 0;
      bool valid_header = false;
      bool selected_stage_index_valid = false;
      if (control_ranges_valid)
      {
        bundle_ready = mem.Read_U8(melee_offsets.custom_meta_bundle_ready);
        bundle_size = mem.Read_U32(melee_offsets.custom_meta_bundle_size);
        selected_stage_index = mem.Read_U16(melee_offsets.custom_meta_selected_bundle_stage_index);
        header_readable =
            bundle_ready != 0 && bundle_size >= kMetaStageBundleHeaderSize &&
            bundle_size <= kAgentMetaStageBundleMaxSize &&
            is_valid_range(melee_offsets.custom_meta_bundle_buffer, kMetaStageBundleHeaderSize);
        if (header_readable)
        {
          const u32 buffer = melee_offsets.custom_meta_bundle_buffer;
          magic = mem.Read_U32(buffer + 0x00);
          version = mem.Read_U16(buffer + 0x04);
          header_size = mem.Read_U16(buffer + 0x06);
          total_size = mem.Read_U32(buffer + 0x08);
          stage_count = mem.Read_U16(buffer + 0x0C);
          string_count = mem.Read_U16(buffer + 0x0E);
          packages_offset = mem.Read_U32(buffer + 0x20);
          valid_header = magic == kMetaStageBundleMagicGRCB && version == 1 &&
                         header_size == kMetaStageBundleHeaderSize &&
                         total_size == bundle_size &&
                         packages_offset <= total_size;
          selected_stage_index_valid =
              valid_header && selected_stage_index < static_cast<u16>(stage_count);
        }
      }

      u64 meta_stage_bundle_hash = kAgentFNV1a64Offset;
      AgentFNV1a64UpdateString(&meta_stage_bundle_hash, kMetaStageBundleSchema);
      AgentFNV1a64UpdateString(&meta_stage_bundle_hash, kMetaStageBundleHashAlgorithm);
      AgentFNV1a64UpdateU8(&meta_stage_bundle_hash, control_ranges_valid ? 1 : 0);
      AgentFNV1a64UpdateU8(&meta_stage_bundle_hash, bundle_ready);
      AgentFNV1a64UpdateU32(&meta_stage_bundle_hash, bundle_size);
      AgentFNV1a64UpdateU16(&meta_stage_bundle_hash, selected_stage_index);
      AgentFNV1a64UpdateU8(&meta_stage_bundle_hash, header_readable ? 1 : 0);
      AgentFNV1a64UpdateU32(&meta_stage_bundle_hash, magic);
      AgentFNV1a64UpdateU16(&meta_stage_bundle_hash, version);
      AgentFNV1a64UpdateU16(&meta_stage_bundle_hash, header_size);
      AgentFNV1a64UpdateU32(&meta_stage_bundle_hash, total_size);
      AgentFNV1a64UpdateU16(&meta_stage_bundle_hash, stage_count);
      AgentFNV1a64UpdateU16(&meta_stage_bundle_hash, string_count);
      AgentFNV1a64UpdateU32(&meta_stage_bundle_hash, packages_offset);
      AgentFNV1a64UpdateU8(&meta_stage_bundle_hash, valid_header ? 1 : 0);
      AgentFNV1a64UpdateU8(&meta_stage_bundle_hash, selected_stage_index_valid ? 1 : 0);
      if (meta_stage_bundle_hash != prev_meta_stage_bundle_hash)
      {
        prev_meta_stage_bundle_hash = meta_stage_bundle_hash;
        EmitAgentTelemetry(
            "meta_stage.bundle", frame,
            fmt::format(
                "{{\"schema\":\"{}\",\"hash_algorithm\":\"{}\",\"state_hash\":\"{:016x}\","
                "\"offsets_present\":true,\"control_ranges_valid\":{},"
                "\"ready\":{},\"ready_raw\":{},\"buffer_address\":\"0x{:08x}\",\"size\":{},"
                "\"selected_stage_index\":{},\"header_readable\":{},\"magic\":{},"
                "\"magic_u32\":\"0x{:08x}\",\"version\":{},\"header_size\":{},"
                "\"total_size\":{},\"stage_count\":{},\"string_count\":{},"
                "\"packages_offset\":{},\"valid_header\":{},"
                "\"selected_stage_index_valid\":{}}}",
                kMetaStageBundleSchema, kMetaStageBundleHashAlgorithm, meta_stage_bundle_hash,
                control_ranges_valid ? "true" : "false", bundle_ready != 0 ? "true" : "false",
                bundle_ready,
                melee_offsets.custom_meta_bundle_buffer, bundle_size, selected_stage_index,
                header_readable ? "true" : "false",
                magic == kMetaStageBundleMagicGRCB ? "\"GRCB\"" : "null", magic, version,
                header_size, total_size, stage_count, string_count, packages_offset,
                valid_header ? "true" : "false",
                selected_stage_index_valid ? "true" : "false"));
      }
    }
    static constexpr std::string_view kMetaStageRuntimeSchema = "melee.meta_stage.runtime/v1";
    static constexpr std::string_view kMetaStageRuntimeHashAlgorithm =
        "fnv1a64-runtime-state-v10";
    static constexpr u32 kMetaStagePackageMagicGRCS = 0x47524353;
    static constexpr u16 kMetaStagePackageVersion = 5;
    static constexpr u16 kMetaStageShapePackageVersion = 6;
    static constexpr u16 kMetaStageKindsPackageVersion = 7;
    static constexpr u32 kMetaStagePackageHeaderSize = 84;
    static constexpr u32 kMetaStageMetadataRecordSize = 52;
    static constexpr u32 kMetaStageComponentRecordSize = 64;
    static constexpr u32 kMetaStageVisualRecordSize = 32;
    static constexpr u32 kMetaStageVertexRecordSize = 8;
    static constexpr u32 kMetaStageLineRecordSize = 16;
    static constexpr u32 kMetaStageMotionRecordSize = 32;
    static constexpr u32 kMetaStageStringRecordSize = 8;
    static constexpr u32 kMetaStageBundleStageRecordSize = 48;
    static constexpr u16 kMetaStageNoIndex = 0xFFFF;
    static constexpr u16 kMetaStageComponentFlagNonTechable = 0x0020;
    static constexpr u16 kMetaStageComponentFlagEditorWrapper = 0x0040;
    static constexpr u16 kMetaStageMaxRuntimeComponents = 128;
    static constexpr u32 kMetaStageSurfaceStateSize = 8;
    // Observe every component the source runtime accepts, including palette
    // motion bindings beyond the original 32-record telemetry prefix.
    static constexpr u16 kMetaStageRuntimeBindingSampleLimit = kMetaStageMaxRuntimeComponents;
    static constexpr u16 kMetaStageRuntimeLineSampleLimit = 32;
    static constexpr u16 kMetaStageRuntimeVisualMotionLimit = 4;
    static constexpr u32 kJObjMatrixDirty = 1U << 6;
    static constexpr u32 kJObjUserDefinedMatrix = 1U << 23;
    static constexpr u32 kJObjMatrixIndependentSrt = 1U << 25;
    static constexpr u32 kStageInfoCameraBoundsOffset = 0x00;
    static constexpr u32 kStageInfoCameraXOffset = 0x10;
    static constexpr u32 kStageInfoCameraYOffset = 0x14;
    static constexpr u32 kStageInfoBlastZoneOffset = 0x74;
    static constexpr u32 kStageInfoBlastZoneEnd = 0x84;
    const bool meta_stage_runtime_offsets_present =
        melee_offsets.custom_meta_runtime_stage_active != 0 &&
        melee_offsets.custom_meta_runtime_stage_index != 0 &&
        melee_offsets.custom_meta_runtime_component_count != 0 &&
        melee_offsets.custom_meta_runtime_visual_count != 0 &&
        melee_offsets.custom_meta_runtime_line_count != 0 &&
        melee_offsets.custom_meta_runtime_motion_count != 0 &&
        melee_offsets.custom_meta_runtime_spawn_count != 0 &&
        melee_offsets.custom_meta_runtime_respawn_count != 0 &&
        melee_offsets.custom_meta_runtime_collision_installed != 0 &&
        melee_offsets.custom_meta_runtime_collision_vertex_count != 0 &&
        melee_offsets.custom_meta_runtime_collision_line_count != 0 &&
        melee_offsets.custom_meta_runtime_collision_joint_count != 0 &&
        melee_offsets.custom_meta_runtime_motion_frame != 0 &&
        melee_offsets.custom_meta_runtime_motion_applied_count != 0 &&
        melee_offsets.custom_meta_runtime_editable_count != 0 &&
        melee_offsets.custom_meta_runtime_registered_wrapper_count != 0 &&
        melee_offsets.custom_meta_runtime_clone_capacity != 0 &&
        melee_offsets.custom_meta_runtime_active_clone_count != 0 &&
        melee_offsets.custom_meta_runtime_last_clear_reason != 0;
    if (meta_stage_runtime_offsets_present)
    {
      const bool control_ranges_valid =
          is_valid_range(melee_offsets.custom_meta_runtime_stage_active, sizeof(u8)) &&
          is_valid_range(melee_offsets.custom_meta_runtime_stage_index, sizeof(u16)) &&
          is_valid_range(melee_offsets.custom_meta_runtime_component_count, sizeof(u16)) &&
          is_valid_range(melee_offsets.custom_meta_runtime_visual_count, sizeof(u16)) &&
          is_valid_range(melee_offsets.custom_meta_runtime_line_count, sizeof(u16)) &&
          is_valid_range(melee_offsets.custom_meta_runtime_motion_count, sizeof(u16)) &&
          is_valid_range(melee_offsets.custom_meta_runtime_spawn_count, sizeof(u16)) &&
          is_valid_range(melee_offsets.custom_meta_runtime_respawn_count, sizeof(u16)) &&
          is_valid_range(melee_offsets.custom_meta_runtime_collision_installed, sizeof(u8)) &&
          is_valid_range(melee_offsets.custom_meta_runtime_collision_vertex_count, sizeof(u16)) &&
          is_valid_range(melee_offsets.custom_meta_runtime_collision_line_count, sizeof(u16)) &&
          is_valid_range(melee_offsets.custom_meta_runtime_collision_joint_count, sizeof(u16)) &&
          is_valid_range(melee_offsets.custom_meta_runtime_motion_frame, sizeof(u16)) &&
          is_valid_range(melee_offsets.custom_meta_runtime_motion_applied_count, sizeof(u16)) &&
          is_valid_range(melee_offsets.custom_meta_runtime_editable_count, sizeof(u16)) &&
          is_valid_range(melee_offsets.custom_meta_runtime_registered_wrapper_count, sizeof(u16)) &&
          is_valid_range(melee_offsets.custom_meta_runtime_clone_capacity, sizeof(u16)) &&
          is_valid_range(melee_offsets.custom_meta_runtime_active_clone_count, sizeof(u16)) &&
          is_valid_range(melee_offsets.custom_meta_runtime_last_clear_reason, sizeof(u8));
      u8 active = 0;
      u16 selected_stage_index = 0;
      u16 component_count = 0;
      u16 visual_count = 0;
      u16 line_count = 0;
      u16 motion_count = 0;
      u16 spawn_count = 0;
      u16 respawn_count = 0;
      u8 collision_installed = 0;
      u16 collision_vertex_count = 0;
      u16 collision_line_count = 0;
      u16 collision_joint_count = 0;
      u16 runtime_motion_frame = 0;
      u16 runtime_motion_applied_count = 0;
      u16 editable_count = 0;
      u16 registered_wrapper_count = 0;
      u16 clone_capacity = 0;
      u16 active_clone_count = 0;
      u8 last_clear_reason = 0;
      bool package_header_readable = false;
      bool package_header_valid = false;
      u32 active_package_offset = 0;
      u32 active_package_size = 0;
      u32 active_package_address = 0;
      u32 package_magic = 0;
      u16 package_version = 0;
      u16 package_header_size = 0;
      u32 package_total_size = 0;
      u16 package_component_count = 0;
      u16 package_visual_count = 0;
      u16 package_vertex_count = 0;
      u16 package_line_count = 0;
      u16 package_motion_count = 0;
      u16 package_motion_point_count = 0;
      u16 package_string_count = 0;
      u32 package_metadata_offset = 0;
      u32 package_components_offset = 0;
      u32 package_visuals_offset = 0;
      u32 package_vertices_offset = 0;
      u32 package_lines_offset = 0;
      u32 package_motions_offset = 0;
      u32 package_motion_points_offset = 0;
      u32 package_strings_offset = 0;
      u32 package_string_data_offset = 0;
      bool package_metadata_readable = false;
      bool stage_info_readable = false;
      u16 binding_sample_count = 0;
      u16 visual_sample_count = 0;
      u16 line_binding_sample_count = 0;
      u16 non_techable_line_count = 0;
      std::string component_bindings_json = "[]";
      std::string visual_bindings_json = "[]";
      std::string line_bindings_json = "[]";
      std::string package_camera_bounds_json = "null";
      std::string package_blast_zone_json = "null";
      std::string applied_camera_bounds_json = "null";
      std::string applied_blast_zone_json = "null";
      const auto bounds_json = [](float left, float right, float top, float bottom) {
        return fmt::format("{{\"left\":{:.4f},\"right\":{:.4f},\"top\":{:.4f},"
                           "\"bottom\":{:.4f}}}",
                           left, right, top, bottom);
      };
      const auto json_u16_index_or_null = [](u16 value) {
        return value == kMetaStageNoIndex ? std::string("null") : fmt::format("{}", value);
      };
      const auto read_meta_stage_package_string =
          [&](u32 package_address, u32 package_size, u32 string_data_offset,
              u32 string_offset) -> std::optional<std::string> {
        if (string_data_offset >= package_size || string_offset > package_size - string_data_offset)
          return std::nullopt;
        const u32 string_address = package_address + string_data_offset + string_offset;
        const u32 package_end = package_address + package_size;
        if (string_address < package_address || string_address >= package_end ||
            !is_valid_range(string_address, sizeof(u8)))
        {
          return std::nullopt;
        }
        std::string value;
        for (u32 address = string_address; address < package_end; address++)
        {
          if (!is_valid_range(address, sizeof(u8)))
            return std::nullopt;
          const u8 byte = mem.Read_U8(address);
          if (byte == 0)
            return value;
          if (value.size() >= 256)
            return std::nullopt;
          value.push_back(static_cast<char>(byte));
        }
        return std::nullopt;
      };
      const auto read_meta_stage_component_surface =
          [&](u16 component_index) -> std::optional<AgentMetaStageLineTraction> {
        if (component_index >= kMetaStageMaxRuntimeComponents ||
            melee_offsets.custom_meta_runtime_component_surface == 0 ||
            melee_offsets.custom_meta_runtime_component_surface_valid == 0)
        {
          return std::nullopt;
        }
        const u32 surface_address =
            melee_offsets.custom_meta_runtime_component_surface +
            static_cast<u32>(component_index) * kMetaStageSurfaceStateSize;
        const u32 valid_address =
            melee_offsets.custom_meta_runtime_component_surface_valid + component_index;
        if (!is_valid_range(surface_address, kMetaStageSurfaceStateSize) ||
            !is_valid_range(valid_address, sizeof(u8)) || mem.Read_U8(valid_address) == 0)
        {
          return std::nullopt;
        }
        const u16 material = mem.Read_U16(surface_address + 0x00);
        const u16 traction_code = mem.Read_U16(surface_address + 0x02);
        const u8 drop_through = mem.Read_U8(surface_address + 0x04);
        const u8 left_ledge = mem.Read_U8(surface_address + 0x05);
        const u8 right_ledge = mem.Read_U8(surface_address + 0x06);
        const u8 techable = mem.Read_U8(surface_address + 0x07);
        if (material > 0xFF || traction_code > 12 || drop_through > 1 ||
            left_ledge > 1 || right_ledge > 1 || techable > 1)
        {
          return std::nullopt;
        }
        return AgentMetaStageLineTraction{
            component_index,
            kMetaStageNoIndex,
            kMetaStageNoIndex,
            kMetaStageNoIndex,
            material,
            traction_code,
            drop_through != 0,
            left_ledge != 0,
            right_ledge != 0,
            techable != 0,
            0,
            AgentCustomTractionForCode(traction_code),
        };
      };
      const auto meta_stage_surface_json =
          [](const AgentMetaStageLineTraction& surface) {
            return fmt::format(
                "{{\"material\":{},\"traction_code\":{},\"traction\":{},"
                "\"drop_through\":{},\"left_ledge\":{},\"right_ledge\":{},"
                "\"techable\":{}}}",
                surface.material, surface.traction_code,
                surface.traction ? fmt::format("{:.2f}", *surface.traction) : "null",
                surface.drop_through ? "true" : "false",
                surface.left_ledge ? "true" : "false",
                surface.right_ledge ? "true" : "false",
                surface.techable ? "true" : "false");
          };
      if (control_ranges_valid)
      {
        active = mem.Read_U8(melee_offsets.custom_meta_runtime_stage_active);
        selected_stage_index = mem.Read_U16(melee_offsets.custom_meta_runtime_stage_index);
        component_count = mem.Read_U16(melee_offsets.custom_meta_runtime_component_count);
        visual_count = mem.Read_U16(melee_offsets.custom_meta_runtime_visual_count);
        line_count = mem.Read_U16(melee_offsets.custom_meta_runtime_line_count);
        motion_count = mem.Read_U16(melee_offsets.custom_meta_runtime_motion_count);
        spawn_count = mem.Read_U16(melee_offsets.custom_meta_runtime_spawn_count);
        respawn_count = mem.Read_U16(melee_offsets.custom_meta_runtime_respawn_count);
        collision_installed =
            mem.Read_U8(melee_offsets.custom_meta_runtime_collision_installed);
        collision_vertex_count =
            mem.Read_U16(melee_offsets.custom_meta_runtime_collision_vertex_count);
        collision_line_count =
            mem.Read_U16(melee_offsets.custom_meta_runtime_collision_line_count);
        collision_joint_count =
            mem.Read_U16(melee_offsets.custom_meta_runtime_collision_joint_count);
        runtime_motion_frame = mem.Read_U16(melee_offsets.custom_meta_runtime_motion_frame);
        runtime_motion_applied_count =
            mem.Read_U16(melee_offsets.custom_meta_runtime_motion_applied_count);
        editable_count = mem.Read_U16(melee_offsets.custom_meta_runtime_editable_count);
        registered_wrapper_count =
            mem.Read_U16(melee_offsets.custom_meta_runtime_registered_wrapper_count);
        clone_capacity = mem.Read_U16(melee_offsets.custom_meta_runtime_clone_capacity);
        active_clone_count = mem.Read_U16(melee_offsets.custom_meta_runtime_active_clone_count);
        last_clear_reason =
            mem.Read_U8(melee_offsets.custom_meta_runtime_last_clear_reason);
      }
      if (active != 0 && meta_stage_bundle_offsets_present)
      {
        const bool bundle_control_ranges_valid =
            is_valid_range(melee_offsets.custom_meta_bundle_size, sizeof(u32)) &&
            is_valid_range(melee_offsets.custom_meta_selected_bundle_stage_index, sizeof(u16)) &&
            is_valid_range(melee_offsets.custom_meta_bundle_ready, sizeof(u8));
        if (bundle_control_ranges_valid)
        {
          const u8 bundle_ready = mem.Read_U8(melee_offsets.custom_meta_bundle_ready);
          const u32 bundle_size = mem.Read_U32(melee_offsets.custom_meta_bundle_size);
          const u16 bundle_stage_index =
              mem.Read_U16(melee_offsets.custom_meta_selected_bundle_stage_index);
          const u32 buffer = melee_offsets.custom_meta_bundle_buffer;
          if (bundle_ready != 0 && bundle_size >= kMetaStageBundleHeaderSize &&
              bundle_size <= kAgentMetaStageBundleMaxSize &&
              is_valid_range(buffer, kMetaStageBundleHeaderSize))
          {
            const u32 bundle_magic = mem.Read_U32(buffer + 0x00);
            const u16 bundle_version = mem.Read_U16(buffer + 0x04);
            const u16 bundle_header_size = mem.Read_U16(buffer + 0x06);
            const u32 bundle_total_size = mem.Read_U32(buffer + 0x08);
            const u16 bundle_stage_count = mem.Read_U16(buffer + 0x0C);
            const u32 bundle_records_offset = mem.Read_U32(buffer + 0x14);
            const u32 bundle_packages_offset = mem.Read_U32(buffer + 0x20);
            const bool bundle_valid =
                bundle_magic == kMetaStageBundleMagicGRCB && bundle_version == 1 &&
                bundle_header_size == kMetaStageBundleHeaderSize &&
                bundle_total_size == bundle_size && bundle_stage_count > 0 &&
                bundle_records_offset >= kMetaStageBundleHeaderSize &&
                bundle_packages_offset <= bundle_total_size &&
                bundle_stage_index < bundle_stage_count;
            const u32 stage_record_offset =
                bundle_records_offset +
                static_cast<u32>(bundle_stage_index) * kMetaStageBundleStageRecordSize;
            if (bundle_valid && stage_record_offset >= bundle_records_offset &&
                stage_record_offset + kMetaStageBundleStageRecordSize <= bundle_size &&
                is_valid_range(buffer + stage_record_offset, kMetaStageBundleStageRecordSize))
            {
              active_package_offset = mem.Read_U32(buffer + stage_record_offset + 0x10);
              active_package_size = mem.Read_U32(buffer + stage_record_offset + 0x14);
              package_header_readable =
                  active_package_offset >= bundle_packages_offset &&
                  active_package_size >= kMetaStagePackageHeaderSize &&
                  active_package_offset + active_package_size <= bundle_size &&
                  is_valid_range(buffer + active_package_offset, kMetaStagePackageHeaderSize);
              if (package_header_readable)
              {
                active_package_address = buffer + active_package_offset;
                const u32 package_address = active_package_address;
                package_magic = mem.Read_U32(package_address + 0x00);
                package_version = mem.Read_U16(package_address + 0x04);
                package_header_size = mem.Read_U16(package_address + 0x06);
                package_total_size = mem.Read_U32(package_address + 0x08);
                package_component_count = mem.Read_U16(package_address + 0x0C);
                package_visual_count = mem.Read_U16(package_address + 0x0E);
                package_vertex_count = mem.Read_U16(package_address + 0x10);
                package_line_count = mem.Read_U16(package_address + 0x12);
                package_motion_count = mem.Read_U16(package_address + 0x14);
                package_motion_point_count = mem.Read_U16(package_address + 0x16);
                package_string_count = mem.Read_U16(package_address + 0x1C);
                package_metadata_offset = mem.Read_U32(package_address + 0x24);
                package_components_offset = mem.Read_U32(package_address + 0x28);
                package_visuals_offset = mem.Read_U32(package_address + 0x2C);
                package_vertices_offset = mem.Read_U32(package_address + 0x30);
                package_lines_offset = mem.Read_U32(package_address + 0x34);
                package_motions_offset = mem.Read_U32(package_address + 0x38);
                package_motion_points_offset = mem.Read_U32(package_address + 0x3C);
                package_strings_offset = mem.Read_U32(package_address + 0x48);
                package_string_data_offset = mem.Read_U32(package_address + 0x4C);
                const u32 package_metadata_end =
                    package_metadata_offset + kMetaStageMetadataRecordSize;
                const u32 package_components_end =
                    package_components_offset +
                    static_cast<u32>(package_component_count) * kMetaStageComponentRecordSize;
                const u32 package_visuals_end =
                    package_visuals_offset +
                    static_cast<u32>(package_visual_count) * kMetaStageVisualRecordSize;
                const u32 package_vertices_end =
                    package_vertices_offset +
                    static_cast<u32>(package_vertex_count) * kMetaStageVertexRecordSize;
                const u32 package_lines_end =
                    package_lines_offset +
                    static_cast<u32>(package_line_count) * kMetaStageLineRecordSize;
                const u32 package_motions_end =
                    package_motions_offset +
                    static_cast<u32>(package_motion_count) * kMetaStageMotionRecordSize;
                const u32 package_motion_points_end =
                    package_motion_points_offset +
                    static_cast<u32>(package_motion_point_count) * 8;
                const u32 package_strings_end =
                    package_strings_offset +
                    static_cast<u32>(package_string_count) * kMetaStageStringRecordSize;
                package_header_valid =
                    package_magic == kMetaStagePackageMagicGRCS &&
                    (package_version == kMetaStagePackageVersion ||
                     package_version == kMetaStageShapePackageVersion ||
                     package_version == kMetaStageKindsPackageVersion) &&
                    package_header_size == kMetaStagePackageHeaderSize &&
                    package_total_size == active_package_size &&
                    package_metadata_offset >= kMetaStagePackageHeaderSize &&
                    package_metadata_end >= package_metadata_offset &&
                    package_metadata_end <= package_total_size &&
                    package_components_offset >= kMetaStagePackageHeaderSize &&
                    package_components_end >= package_components_offset &&
                    package_components_end <= package_total_size &&
                    package_visuals_offset >= kMetaStagePackageHeaderSize &&
                    package_visuals_end >= package_visuals_offset &&
                    package_visuals_end <= package_total_size &&
                    package_vertices_offset >= kMetaStagePackageHeaderSize &&
                    package_vertices_end >= package_vertices_offset &&
                    package_vertices_end <= package_total_size &&
                    package_lines_end >= package_lines_offset &&
                    package_lines_end <= package_total_size &&
                    package_motions_end >= package_motions_offset &&
                    package_motions_end <= package_total_size &&
                    package_motion_points_end >= package_motion_points_offset &&
                    package_motion_points_end <= package_total_size &&
                    package_strings_offset >= kMetaStagePackageHeaderSize &&
                    package_strings_end >= package_strings_offset &&
                    package_strings_end <= package_total_size &&
                    package_string_data_offset >= package_strings_end &&
                    package_string_data_offset <= package_total_size;
                if (package_header_valid)
                {
                  const u32 metadata_address = package_address + package_metadata_offset;
                  package_metadata_readable =
                      is_valid_range(metadata_address, kMetaStageMetadataRecordSize);
                  if (package_metadata_readable)
                  {
                    package_camera_bounds_json =
                        bounds_json(read_f32(metadata_address + 0x10),
                                    read_f32(metadata_address + 0x14),
                                    read_f32(metadata_address + 0x18),
                                    read_f32(metadata_address + 0x1C));
                    package_blast_zone_json =
                        bounds_json(read_f32(metadata_address + 0x20),
                                    read_f32(metadata_address + 0x24),
                                    read_f32(metadata_address + 0x28),
                                    read_f32(metadata_address + 0x2C));
                  }
                  binding_sample_count = std::min<u16>(
                      package_component_count, kMetaStageRuntimeBindingSampleLimit);
                  component_bindings_json = "[";
                  for (u16 component_index = 0; component_index < binding_sample_count;
                       component_index++)
                  {
                    if (component_index != 0)
                      component_bindings_json += ",";
                    const u32 component_address =
                        package_address + package_components_offset +
                        static_cast<u32>(component_index) * kMetaStageComponentRecordSize;
                    if (!is_valid_range(component_address, kMetaStageComponentRecordSize))
                    {
                      component_bindings_json +=
                          fmt::format("{{\"index\":{},\"readable\":false}}", component_index);
                      continue;
                    }
                    const u32 id_hash = mem.Read_U32(component_address + 0x00);
                    const u32 id_string_offset = mem.Read_U32(component_address + 0x04);
                    const u16 kind = mem.Read_U16(component_address + 0x0C);
                    const u16 flags = mem.Read_U16(component_address + 0x0E);
                    const u16 visual_binding_index = mem.Read_U16(component_address + 0x10);
                    const u16 collision_start = mem.Read_U16(component_address + 0x12);
                    const u16 collision_count = mem.Read_U16(component_address + 0x14);
                    const u16 motion_index = mem.Read_U16(component_address + 0x16);
                    const float x = read_f32(component_address + 0x18);
                    const float y = read_f32(component_address + 0x1C);
                    const float rotation = read_f32(component_address + 0x20);
                    const u16 authored_material = mem.Read_U16(component_address + 0x28);
                    const u16 authored_traction_code =
                        mem.Read_U16(component_address + 0x2A);
                    const auto effective_surface =
                        read_meta_stage_component_surface(component_index);
                    const u16 material =
                        effective_surface ? effective_surface->material : authored_material;
                    const u16 traction_code =
                        effective_surface ? effective_surface->traction_code :
                                            authored_traction_code;
                    const u32 prototype_hash = mem.Read_U32(component_address + 0x2C);
                    const u32 prototype_string_offset =
                        mem.Read_U32(component_address + 0x30);
                    const float scale_x = read_f32(component_address + 0x34);
                    const float scale_y = read_f32(component_address + 0x38);
                    const u16 wrapper_map_id = mem.Read_U16(component_address + 0x3C);
                    const u16 wrapper_child_index =
                        mem.Read_U16(component_address + 0x3E);
                    const std::string traction_code_json =
                        traction_code <= 12 ? fmt::format("{}", traction_code) : "null";
                    const std::optional<float> traction =
                        traction_code <= 12 ? AgentCustomTractionForCode(traction_code) :
                                              std::nullopt;
                    const std::string traction_json =
                        traction ? fmt::format("{:.2f}", *traction) : "null";
                    const std::string authored_traction_code_json =
                        authored_traction_code <= 12 ?
                            fmt::format("{}", authored_traction_code) :
                            "null";
                    const std::optional<float> authored_traction =
                        authored_traction_code <= 12 ?
                            AgentCustomTractionForCode(authored_traction_code) :
                            std::nullopt;
                    const std::string authored_traction_json =
                        authored_traction ? fmt::format("{:.2f}", *authored_traction) :
                                           "null";
                    const std::string effective_surface_json =
                        effective_surface ? meta_stage_surface_json(*effective_surface) :
                                            "null";
                    const auto component_id = read_meta_stage_package_string(
                        package_address, package_total_size, package_string_data_offset,
                        id_string_offset);
                    const auto prototype_id = read_meta_stage_package_string(
                        package_address, package_total_size, package_string_data_offset,
                        prototype_string_offset);
                    const std::string visual_wrapper_locator_json =
                        (flags & kMetaStageComponentFlagEditorWrapper) != 0 &&
                                wrapper_map_id != kMetaStageNoIndex &&
                                wrapper_child_index != kMetaStageNoIndex ?
                            fmt::format("{{\"map_id\":{},\"child_index\":{}}}",
                                        wrapper_map_id, wrapper_child_index) :
                            "null";
                    component_bindings_json += fmt::format(
                        "{{\"index\":{},\"readable\":true,\"id_hash\":\"0x{:08x}\","
                        "\"component_id\":{},\"prototype_hash\":\"0x{:08x}\","
                        "\"prototype_id\":{},\"kind\":{},\"flags\":{},"
                        "\"visual_binding_index\":{},"
                        "\"collision_start\":{},\"collision_count\":{},\"motion_index\":{},"
                        "\"material\":{},\"traction_code\":{},\"traction\":{},"
                        "\"surface_source\":\"{}\",\"effective_surface\":{},"
                        "\"authored_surface\":{{\"material\":{},\"traction_code\":{},"
                        "\"traction\":{}}},"
                        "\"x\":{:.4f},\"y\":{:.4f},\"rotation\":{:.4f},"
                        "\"scale_x\":{:.4f},\"scale_y\":{:.4f},"
                        "\"visual_wrapper_locator\":{}}}",
                        component_index, id_hash, json_optional_string_or_null(component_id),
                        prototype_hash, json_optional_string_or_null(prototype_id), kind, flags,
                        json_u16_index_or_null(visual_binding_index),
                        json_u16_index_or_null(collision_start), collision_count,
                        json_u16_index_or_null(motion_index), material, traction_code_json,
                        traction_json,
                        effective_surface ? "runtime_effective" : "package_authored",
                        effective_surface_json, authored_material,
                        authored_traction_code_json, authored_traction_json,
                        x, y, rotation, scale_x, scale_y,
                        visual_wrapper_locator_json);
                  }
                  component_bindings_json += "]";

                  line_binding_sample_count = std::min<u16>(
                      package_line_count, kMetaStageRuntimeLineSampleLimit);
                  line_bindings_json = "[";
                  for (u16 line_index = 0; line_index < package_line_count; line_index++)
                  {
                    const u32 line_address =
                        package_address + package_lines_offset +
                        static_cast<u32>(line_index) * kMetaStageLineRecordSize;
                    if (!is_valid_range(line_address, kMetaStageLineRecordSize))
                    {
                      if (line_index < line_binding_sample_count)
                      {
                        if (line_index != 0)
                          line_bindings_json += ",";
                        line_bindings_json +=
                            fmt::format("{{\"index\":{},\"readable\":false}}", line_index);
                      }
                      continue;
                    }

                    const u16 hi_flags = mem.Read_U16(line_address + 0x04);
                    const u16 lo_flags = mem.Read_U16(line_address + 0x06);
                    const u16 component_index = mem.Read_U16(line_address + 0x0C);
                    bool component_readable = false;
                    u16 component_flags = 0;
                    std::string component_id_json = "null";
                    std::string component_traction_code_json = "null";
                    std::string component_traction_json = "null";
                    std::string component_surface_json = "null";
                    std::string component_surface_source = "package_authored";
                    u16 component_material = 0;
                    bool component_material_valid = false;
                    bool drop_through = false;
                    bool left_ledge = false;
                    bool right_ledge = false;
                    if (component_index != kMetaStageNoIndex &&
                        component_index < package_component_count)
                    {
                      const u32 component_address =
                          package_address + package_components_offset +
                          static_cast<u32>(component_index) * kMetaStageComponentRecordSize;
                      component_readable =
                          is_valid_range(component_address, kMetaStageComponentRecordSize);
                      if (component_readable)
                      {
                        const u32 id_string_offset = mem.Read_U32(component_address + 0x04);
                        component_flags = mem.Read_U16(component_address + 0x0E);
                        component_material = mem.Read_U16(component_address + 0x28);
                        component_material_valid = component_material <= 0xFF;
                        u16 component_traction_code = mem.Read_U16(component_address + 0x2A);
                        const auto effective_surface =
                            read_meta_stage_component_surface(component_index);
                        if (effective_surface)
                        {
                          component_surface_json =
                              meta_stage_surface_json(*effective_surface);
                          component_surface_source = "runtime_effective";
                          component_material = effective_surface->material;
                          component_material_valid = true;
                          component_traction_code = effective_surface->traction_code;
                          drop_through = effective_surface->drop_through;
                          left_ledge = effective_surface->left_ledge;
                          right_ledge = effective_surface->right_ledge;
                        }
                        if (component_traction_code <= 12)
                        {
                          component_traction_code_json =
                              fmt::format("{}", component_traction_code);
                          const std::optional<float> component_traction =
                              AgentCustomTractionForCode(component_traction_code);
                          component_traction_json =
                              component_traction ? fmt::format("{:.2f}", *component_traction) :
                                                   "null";
                        }
                        const auto component_id = read_meta_stage_package_string(
                            package_address, package_total_size, package_string_data_offset,
                            id_string_offset);
                        component_id_json = json_optional_string_or_null(component_id);
                      }
                    }
                    const auto effective_surface =
                        read_meta_stage_component_surface(component_index);
                    const bool techable =
                        effective_surface ?
                            effective_surface->techable :
                            (component_flags & kMetaStageComponentFlagNonTechable) == 0;
                    if (!techable)
                      ++non_techable_line_count;

                    if (line_index < line_binding_sample_count)
                    {
                      if (line_index != 0)
                        line_bindings_json += ",";
                      line_bindings_json += fmt::format(
                          "{{\"index\":{},\"readable\":true,\"hi_flags\":{},"
                          "\"lo_flags\":{},\"component_index\":{},"
                          "\"component_readable\":{},\"component_id\":{},"
                          "\"component_flags\":{},\"techable\":{},"
                          "\"material\":{},\"traction_code\":{},\"traction\":{},"
                          "\"drop_through\":{},\"left_ledge\":{},\"right_ledge\":{},"
                          "\"surface_source\":\"{}\",\"effective_surface\":{}}}",
                          line_index, hi_flags, lo_flags,
                          json_u16_index_or_null(component_index),
                          component_readable ? "true" : "false", component_id_json,
                          component_flags, techable ? "true" : "false",
                          component_material_valid ? fmt::format("{}", component_material) :
                                                     "null",
                          component_traction_code_json, component_traction_json,
                          drop_through ? "true" : "false",
                          left_ledge ? "true" : "false",
                          right_ledge ? "true" : "false",
                          component_surface_source, component_surface_json);
                    }
                  }
                  line_bindings_json += "]";

                  visual_sample_count = std::min<u16>(
                      package_visual_count, kMetaStageRuntimeBindingSampleLimit);
                  visual_bindings_json = "[";
                  for (u16 visual_index = 0; visual_index < visual_sample_count; visual_index++)
                  {
                    if (visual_index != 0)
                      visual_bindings_json += ",";
                    const u32 visual_address =
                        package_address + package_visuals_offset +
                        static_cast<u32>(visual_index) * kMetaStageVisualRecordSize;
                    if (!is_valid_range(visual_address, kMetaStageVisualRecordSize))
                    {
                      visual_bindings_json +=
                          fmt::format("{{\"index\":{},\"readable\":false}}", visual_index);
                      continue;
                    }
                    const u16 visual_component_index = mem.Read_U16(visual_address + 0x00);
                    const u16 visual_kind = mem.Read_U16(visual_address + 0x02);
                    const u32 asset_string_offset = mem.Read_U32(visual_address + 0x04);
                    const u32 role_string_offset = mem.Read_U32(visual_address + 0x08);
                    const float width = read_f32(visual_address + 0x0C);
                    const float height = read_f32(visual_address + 0x10);
                    const float depth = read_f32(visual_address + 0x14);
                    const u32 color_rgba = mem.Read_U32(visual_address + 0x18);
                    const u16 visual_flags = mem.Read_U16(visual_address + 0x1C);
                    const auto asset = read_meta_stage_package_string(
                        package_address, package_total_size, package_string_data_offset,
                        asset_string_offset);
                    const auto role = read_meta_stage_package_string(
                        package_address, package_total_size, package_string_data_offset,
                        role_string_offset);
                    visual_bindings_json += fmt::format(
                        "{{\"index\":{},\"readable\":true,\"component_index\":{},"
                        "\"kind\":{},\"asset\":{},\"role\":{},"
                        "\"width\":{:.4f},\"height\":{:.4f},\"depth\":{:.4f},"
                        "\"color_rgba\":\"0x{:08x}\",\"flags\":{}}}",
                        visual_index, visual_component_index, visual_kind,
                        json_optional_string_or_null(asset), json_optional_string_or_null(role),
                        width, height, depth, color_rgba, visual_flags);
                  }
                  visual_bindings_json += "]";
                }
              }
            }
          }
        }
      }
      if (active != 0 && melee_offsets.stage_info != 0 &&
          is_valid_range(melee_offsets.stage_info, kStageInfoBlastZoneEnd))
      {
        stage_info_readable = true;
        const float camera_x_offset =
            read_f32(melee_offsets.stage_info + kStageInfoCameraXOffset);
        const float camera_y_offset =
            read_f32(melee_offsets.stage_info + kStageInfoCameraYOffset);
        applied_camera_bounds_json =
            bounds_json(
                read_f32(melee_offsets.stage_info + kStageInfoCameraBoundsOffset + 0x00) +
                    camera_x_offset,
                read_f32(melee_offsets.stage_info + kStageInfoCameraBoundsOffset + 0x04) +
                    camera_x_offset,
                read_f32(melee_offsets.stage_info + kStageInfoCameraBoundsOffset + 0x08) +
                    camera_y_offset,
                read_f32(melee_offsets.stage_info + kStageInfoCameraBoundsOffset + 0x0C) +
                    camera_y_offset);
        applied_blast_zone_json =
            bounds_json(
                read_f32(melee_offsets.stage_info + kStageInfoBlastZoneOffset + 0x00) +
                    camera_x_offset,
                read_f32(melee_offsets.stage_info + kStageInfoBlastZoneOffset + 0x04) +
                    camera_x_offset,
                read_f32(melee_offsets.stage_info + kStageInfoBlastZoneOffset + 0x08) +
                    camera_y_offset,
                read_f32(melee_offsets.stage_info + kStageInfoBlastZoneOffset + 0x0C) +
                    camera_y_offset);
      }

      u64 meta_stage_runtime_hash = kAgentFNV1a64Offset;
      AgentFNV1a64UpdateString(&meta_stage_runtime_hash, kMetaStageRuntimeSchema);
      AgentFNV1a64UpdateString(&meta_stage_runtime_hash, kMetaStageRuntimeHashAlgorithm);
      AgentFNV1a64UpdateU8(&meta_stage_runtime_hash, control_ranges_valid ? 1 : 0);
      AgentFNV1a64UpdateU8(&meta_stage_runtime_hash, active);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, selected_stage_index);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, component_count);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, visual_count);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, line_count);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, motion_count);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, spawn_count);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, respawn_count);
      AgentFNV1a64UpdateU8(&meta_stage_runtime_hash, collision_installed);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, collision_vertex_count);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, collision_line_count);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, collision_joint_count);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, runtime_motion_frame);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, runtime_motion_applied_count);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, editable_count);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, registered_wrapper_count);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, clone_capacity);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, active_clone_count);
      AgentFNV1a64UpdateU8(&meta_stage_runtime_hash, last_clear_reason);
      AgentFNV1a64UpdateU8(&meta_stage_runtime_hash, package_header_readable ? 1 : 0);
      AgentFNV1a64UpdateU8(&meta_stage_runtime_hash, package_header_valid ? 1 : 0);
      AgentFNV1a64UpdateU32(&meta_stage_runtime_hash, active_package_offset);
      AgentFNV1a64UpdateU32(&meta_stage_runtime_hash, active_package_size);
      AgentFNV1a64UpdateU32(&meta_stage_runtime_hash, package_magic);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, package_version);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, package_header_size);
      AgentFNV1a64UpdateU32(&meta_stage_runtime_hash, package_total_size);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, package_component_count);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, package_visual_count);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, package_line_count);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, package_motion_count);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, package_motion_point_count);
      AgentFNV1a64UpdateU32(&meta_stage_runtime_hash, package_metadata_offset);
      AgentFNV1a64UpdateU8(&meta_stage_runtime_hash, package_metadata_readable ? 1 : 0);
      AgentFNV1a64UpdateU8(&meta_stage_runtime_hash, stage_info_readable ? 1 : 0);
      AgentFNV1a64UpdateString(&meta_stage_runtime_hash, package_camera_bounds_json);
      AgentFNV1a64UpdateString(&meta_stage_runtime_hash, package_blast_zone_json);
      AgentFNV1a64UpdateString(&meta_stage_runtime_hash, applied_camera_bounds_json);
      AgentFNV1a64UpdateString(&meta_stage_runtime_hash, applied_blast_zone_json);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, binding_sample_count);
      AgentFNV1a64UpdateString(&meta_stage_runtime_hash, component_bindings_json);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, line_binding_sample_count);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, non_techable_line_count);
      AgentFNV1a64UpdateString(&meta_stage_runtime_hash, line_bindings_json);
      AgentFNV1a64UpdateU16(&meta_stage_runtime_hash, visual_sample_count);
      AgentFNV1a64UpdateString(&meta_stage_runtime_hash, visual_bindings_json);
      if (meta_stage_runtime_hash != prev_meta_stage_runtime_hash)
      {
        prev_meta_stage_runtime_hash = meta_stage_runtime_hash;
        EmitAgentTelemetry(
            "meta_stage.runtime", frame,
            fmt::format(
                "{{\"schema\":\"{}\",\"hash_algorithm\":\"{}\",\"state_hash\":\"{:016x}\","
                "\"offsets_present\":true,\"control_ranges_valid\":{},"
                "\"active\":{},\"active_raw\":{},\"selected_stage_index\":{},"
                "\"component_count\":{},\"visual_count\":{},"
                "\"line_count\":{},\"motion_count\":{},"
                "\"spawn_count\":{},\"respawn_count\":{},"
                "\"collision_installed\":{},\"collision_installed_raw\":{},"
                "\"collision_vertex_count\":{},\"collision_line_count\":{},"
                "\"collision_joint_count\":{},"
                "\"motion_frame\":{},\"motion_applied_count\":{},"
                "\"editable_count\":{},\"registered_wrapper_count\":{},"
                "\"clone_capacity\":{},\"active_clone_count\":{},"
                "\"last_clear_reason\":{},"
                "\"package_header_readable\":{},\"package_header_valid\":{},"
                "\"active_package_offset\":{},\"active_package_size\":{},"
                "\"package_magic\":{},\"package_magic_u32\":\"0x{:08x}\","
                "\"package_version\":{},\"package_header_size\":{},"
                "\"package_total_size\":{},\"package_component_count\":{},"
                "\"package_visual_count\":{},"
                "\"package_line_count\":{},\"package_motion_count\":{},"
                "\"package_motion_point_count\":{},"
                "\"package_metadata_offset\":{},\"package_metadata_readable\":{},"
                "\"stage_info_readable\":{},\"package_camera_bounds\":{},"
                "\"package_blast_zone\":{},\"applied_camera_bounds\":{},"
                "\"applied_blast_zone\":{},"
                "\"binding_sample_count\":{},\"component_bindings\":{},"
                "\"line_binding_sample_count\":{},"
                "\"non_techable_line_count\":{},\"line_bindings\":{},"
                "\"visual_sample_count\":{},\"visual_bindings\":{}}}",
                kMetaStageRuntimeSchema, kMetaStageRuntimeHashAlgorithm, meta_stage_runtime_hash,
                control_ranges_valid ? "true" : "false", active != 0 ? "true" : "false", active,
                selected_stage_index, component_count, visual_count, line_count, motion_count,
                spawn_count, respawn_count, collision_installed == 1 ? "true" : "false",
                collision_installed, collision_vertex_count, collision_line_count,
                collision_joint_count, runtime_motion_frame, runtime_motion_applied_count,
                editable_count, registered_wrapper_count, clone_capacity, active_clone_count,
                last_clear_reason, package_header_readable ? "true" : "false",
                package_header_valid ? "true" : "false", active_package_offset, active_package_size,
                package_magic == kMetaStagePackageMagicGRCS ? "\"GRCS\"" : "null", package_magic,
                package_version, package_header_size, package_total_size, package_component_count,
                package_visual_count, package_line_count, package_motion_count,
                package_motion_point_count, package_metadata_offset,
                package_metadata_readable ? "true" : "false",
                stage_info_readable ? "true" : "false", package_camera_bounds_json,
                package_blast_zone_json, applied_camera_bounds_json, applied_blast_zone_json,
                binding_sample_count, component_bindings_json, line_binding_sample_count,
                non_techable_line_count, line_bindings_json, visual_sample_count,
                visual_bindings_json));
      }
      if (active != 0 && curr_scene_key != nullptr &&
          std::string_view(curr_scene_key) == "vs_match" && frame % 120 == 0 &&
          melee_offsets.gobj_entities != 0)
      {
        const u32 entities = mem.Read_U32(melee_offsets.gobj_entities);
        const s32 host_physical_stage_id =
            melee_offsets.custom_meta_host_physical_stage_id != 0 ?
                static_cast<s32>(mem.Read_U32(
                    melee_offsets.custom_meta_host_physical_stage_id)) :
                -1;
        std::string stage_gobjs_json = "[";
        u32 stage_gobj_count = 0;
        if (is_valid_range(entities, 0x18))
        {
          u32 gobj = mem.Read_U32(entities + 0x14);
          for (; is_valid_range(gobj, 0x38) && stage_gobj_count < 32;
               gobj = mem.Read_U32(gobj + 0x08), ++stage_gobj_count)
          {
            if (stage_gobj_count != 0)
              stage_gobjs_json += ",";

            const u32 jobj = mem.Read_U32(gobj + 0x28);
            const u32 user_data = mem.Read_U32(gobj + 0x2C);
            const bool ground_valid = is_valid_range(user_data, 0x1C);
            const u32 map_id = ground_valid ? mem.Read_U32(user_data + 0x14) : 0xFFFFFFFF;
            const u8 ground_flags_10 = ground_valid ? mem.Read_U8(user_data + 0x10) : 0;
            const u8 ground_flags_11 = ground_valid ? mem.Read_U8(user_data + 0x11) : 0;
            const u32 camera_gobj = ground_valid ? mem.Read_U32(user_data + 0x18) : 0;
            const StageVisualTreeSnapshot visual_tree =
                snapshot_stage_visual_tree(jobj, 128, 32, true);

            stage_gobjs_json += fmt::format(
                "{{\"address\":\"0x{:08x}\",\"classifier\":{},\"p_link\":{},"
                "\"gx_link\":{},\"render_priority\":{},\"render_cb\":{},"
                "\"next_gx\":{},\"prev_gx\":{},\"jobj\":{},\"user_data\":{},"
                "\"map_id\":{},\"ground_flags_10\":{},\"ground_flags_11\":{},"
                "\"camera_gobj\":{},\"node_count\":{},\"hidden_node_count\":{},"
                "\"dobj_node_count\":{},\"dobj_count\":{},\"pobj_count\":{},"
                "\"visible_pobj_count\":{},\"nonfinite_world_node_count\":{},"
                "\"nodes\":{}}}",
                gobj, mem.Read_U16(gobj + 0x00), mem.Read_U8(gobj + 0x02),
                mem.Read_U8(gobj + 0x03), mem.Read_U8(gobj + 0x05),
                json_pointer_or_null(mem.Read_U32(gobj + 0x1C)),
                json_pointer_or_null(mem.Read_U32(gobj + 0x10)),
                json_pointer_or_null(mem.Read_U32(gobj + 0x14)), json_pointer_or_null(jobj),
                json_pointer_or_null(user_data),
                map_id == 0xFFFFFFFF ? std::string("null") : fmt::format("{}", map_id),
                ground_flags_10, ground_flags_11, json_pointer_or_null(camera_gobj),
                visual_tree.node_count, visual_tree.hidden_node_count,
                visual_tree.dobj_node_count, visual_tree.dobj_count, visual_tree.pobj_count,
                visual_tree.visible_pobj_count, visual_tree.nonfinite_world_node_count,
                visual_tree.nodes_json);
          }
        }
        stage_gobjs_json += "]";
        EmitAgentTelemetry(
            "meta_stage.visual_state", frame,
            fmt::format(
                "{{\"schema\":\"melee.meta_stage.visual_state/v1\","
                "\"entities\":{},\"host_physical_stage_id\":{},"
                "\"stage_gobj_count\":{},\"stage_gobjs\":{}}}",
                json_pointer_or_null(entities), host_physical_stage_id,
                stage_gobj_count, stage_gobjs_json));
      }
      if (active != 0 && package_header_valid && package_motion_count > 0 &&
          active_package_address != 0 && frame % 15 == 0 &&
          melee_offsets.ground_coll_vtx != 0 && melee_offsets.ground_coll_line != 0)
      {
        const u32 ground_coll_vtx = mem.Read_U32(melee_offsets.ground_coll_vtx);
        const u32 ground_coll_line = mem.Read_U32(melee_offsets.ground_coll_line);
        if (is_valid_ptr(ground_coll_vtx) && is_valid_ptr(ground_coll_line))
        {
          const u16 platform_sample_count = std::min<u16>(package_motion_count, 8);
          for (u16 motion_index = 0; motion_index < platform_sample_count; motion_index++)
          {
            const u32 motion_address =
                active_package_address + package_motions_offset +
                static_cast<u32>(motion_index) * kMetaStageMotionRecordSize;
            if (!is_valid_range(motion_address, kMetaStageMotionRecordSize))
              continue;

            const u16 component_index = mem.Read_U16(motion_address + 0x00);
            if (component_index >= package_component_count)
              continue;
            const u16 motion_type = mem.Read_U16(motion_address + 0x02);
            const u16 period = mem.Read_U16(motion_address + 0x04);
            const u16 phase = mem.Read_U16(motion_address + 0x06);
            const float authored_start_x = read_f32(motion_address + 0x08);
            const float authored_start_y = read_f32(motion_address + 0x0C);
            const float authored_end_x = read_f32(motion_address + 0x10);
            const float authored_end_y = read_f32(motion_address + 0x14);
            const u16 point_start = mem.Read_U16(motion_address + 0x18);
            const u16 point_count = mem.Read_U16(motion_address + 0x1A);

            const u32 component_address =
                active_package_address + package_components_offset +
                static_cast<u32>(component_index) * kMetaStageComponentRecordSize;
            if (!is_valid_range(component_address, kMetaStageComponentRecordSize))
              continue;
            const u32 id_string_offset = mem.Read_U32(component_address + 0x04);
            const u16 component_flags = mem.Read_U16(component_address + 0x0E);
            const u16 collision_start = mem.Read_U16(component_address + 0x12);
            const u16 collision_count = mem.Read_U16(component_address + 0x14);
            const u16 component_motion_index = mem.Read_U16(component_address + 0x16);
            const u16 material = mem.Read_U16(component_address + 0x28);
            const u16 wrapper_map_id = mem.Read_U16(component_address + 0x3C);
            const u16 wrapper_child_index = mem.Read_U16(component_address + 0x3E);
            const std::string visual_wrapper_locator_json =
                (component_flags & kMetaStageComponentFlagEditorWrapper) != 0 &&
                        wrapper_map_id != kMetaStageNoIndex &&
                        wrapper_child_index != kMetaStageNoIndex ?
                    fmt::format("{{\"map_id\":{},\"child_index\":{}}}", wrapper_map_id,
                                wrapper_child_index) :
                    "null";
            if (collision_start == kMetaStageNoIndex || collision_count == 0 ||
                collision_start >= package_line_count)
            {
              continue;
            }

            const bool mapping_expected =
                symbol_offsets.custom_meta_runtime_line_package_index != 0;
            const u32 mapping_span = static_cast<u32>(collision_line_count) * sizeof(u16);
            const bool mapping_valid = collision_line_count > 0 &&
                collision_line_count <= kAgentMetaStageMaxCollisionLines &&
                is_valid_range(melee_offsets.custom_meta_runtime_line_package_index, mapping_span) &&
                is_valid_range(melee_offsets.custom_meta_runtime_line_component_index, mapping_span) &&
                is_valid_range(melee_offsets.custom_meta_runtime_line_clone_slot, mapping_span) &&
                is_valid_range(melee_offsets.custom_meta_runtime_line_joint_index, mapping_span) &&
                is_valid_range(melee_offsets.ground_coll_joint, sizeof(u32));
            if (mapping_expected && !mapping_valid)
              continue;  // A null/reallocated pool must never fall back to a stale package line.
            const u32 ground_coll_joint = mapping_valid ?
                mem.Read_U32(melee_offsets.ground_coll_joint) : 0;
            const auto read_platform_line = [&](u32 id) -> std::optional<AgentMetaPlatformLine> {
              AgentMetaPlatformLine line;
              line.id = id;
              line.package_line = collision_start;
              line.component = component_index;
              if (mapping_valid)
              {
                line.package_line = mem.Read_U16(
                    melee_offsets.custom_meta_runtime_line_package_index + id * sizeof(u16));
                line.component = mem.Read_U16(
                    melee_offsets.custom_meta_runtime_line_component_index + id * sizeof(u16));
                line.clone = mem.Read_U16(
                    melee_offsets.custom_meta_runtime_line_clone_slot + id * sizeof(u16));
                line.joint = mem.Read_U16(
                    melee_offsets.custom_meta_runtime_line_joint_index + id * sizeof(u16));
                if (line.package_line != collision_start || line.component != component_index ||
                    line.clone != kMetaStageNoIndex)
                  return line;
              }
              const u32 address = ground_coll_line + id * 8;
              if (!is_valid_range(address, 8))
                return std::nullopt;
              line.flags = mem.Read_U32(address + 4);
              if (mapping_valid && !(line.flags & (1u << 16)))
                return line;
              const u32 map = mem.Read_U32(address);
              if (!is_valid_range(map, 0x10))
                return std::nullopt;
              line.v0 = mem.Read_U16(map);
              line.v1 = mem.Read_U16(map + 2);
              const u32 vertex_limit = mapping_valid ? collision_vertex_count :
                  kAgentMetaStageMaxCollisionVertices;
              if (line.v0 >= vertex_limit || line.v1 >= vertex_limit)
                return std::nullopt;
              line.in_joint = !mapping_valid;
              if (mapping_valid)
              {
                if (line.joint >= collision_joint_count ||
                    !is_valid_range(ground_coll_joint,
                                    static_cast<u32>(collision_joint_count) * 0x34))
                  return std::nullopt;
                const u32 joint = mem.Read_U32(ground_coll_joint + line.joint * 0x34 + 4);
                if (!is_valid_range(joint, 0x28))
                  return std::nullopt;
                for (u32 group = 0; group < 5; ++group)
                {
                  const u16 start = mem.Read_U16(joint + group * 4);
                  const u16 count = mem.Read_U16(joint + group * 4 + 2);
                  if (start <= id && count <= collision_line_count &&
                      static_cast<u32>(start) + count <= collision_line_count && id - start < count)
                    line.in_joint = true;
                }
              }
              return line;
            };
            std::optional<AgentMetaPlatformSelection> selected_lines;
            if (mapping_valid)
            {
              selected_lines = SelectAgentMetaPlatformLines(
                  collision_line_count, component_index, collision_start, read_platform_line);
            }
            else if (const auto legacy = read_platform_line(collision_start))
            {
              selected_lines = AgentMetaPlatformSelection{{*legacy}, legacy->v0, legacy->v1, false};
            }
            if (!selected_lines)
              continue;
            const u32 line_id = selected_lines->lines.front().id;
            const u16 v0_index = selected_lines->v0;
            const u16 v1_index = selected_lines->v1;
            const u32 line_flags = selected_lines->lines.front().flags;
            const u32 map_line = mem.Read_U32(ground_coll_line + line_id * 8);
            const u16 map_hi_flags = mem.Read_U16(map_line + 0x0C);
            const u16 map_lo_flags = mem.Read_U16(map_line + 0x0E);
            std::string line_ids_json = "[";
            std::string segments_json = "[";
            bool segment_positions_valid = true;
            for (const auto& line : selected_lines->lines)
            {
              const u32 a = ground_coll_vtx + static_cast<u32>(line.v0) * 0x18;
              const u32 b = ground_coll_vtx + static_cast<u32>(line.v1) * 0x18;
              if (!is_valid_range(a, 0x18) || !is_valid_range(b, 0x18) ||
                  !std::isfinite(read_f32(a + 8)) || !std::isfinite(read_f32(a + 12)) ||
                  !std::isfinite(read_f32(b + 8)) || !std::isfinite(read_f32(b + 12)) ||
                  !std::isfinite(read_f32(a + 16)) || !std::isfinite(read_f32(a + 20)) ||
                  !std::isfinite(read_f32(b + 16)) || !std::isfinite(read_f32(b + 20)))
              {
                segment_positions_valid = false;
                break;
              }
              if (line_ids_json != "[")
              {
                line_ids_json += ",";
                segments_json += ",";
              }
              line_ids_json += fmt::format("{}", line.id);
              segments_json += fmt::format(
                  "{{\"line_id\":{},\"joint_index\":{},\"v0_index\":{},\"v1_index\":{},"
                  "\"v0\":{{\"x\":{:.4f},\"y\":{:.4f}}},"
                  "\"v1\":{{\"x\":{:.4f},\"y\":{:.4f}}}}}",
                  line.id, json_u16_index_or_null(line.joint), line.v0, line.v1,
                  read_f32(a + 8), read_f32(a + 12), read_f32(b + 8), read_f32(b + 12));
            }
            if (!segment_positions_valid)
              continue;
            line_ids_json += "]";
            segments_json += "]";

            const u32 v0_addr = ground_coll_vtx + static_cast<u32>(v0_index) * 0x18;
            const u32 v1_addr = ground_coll_vtx + static_cast<u32>(v1_index) * 0x18;
            if (!is_valid_range(v0_addr, 0x18) || !is_valid_range(v1_addr, 0x18))
              continue;
            const float v0_x = read_f32(v0_addr + 0x08);
            const float v0_y = read_f32(v0_addr + 0x0C);
            const float v1_x = read_f32(v1_addr + 0x08);
            const float v1_y = read_f32(v1_addr + 0x0C);
            const float prev_v0_x = read_f32(v0_addr + 0x10);
            const float prev_v0_y = read_f32(v0_addr + 0x14);
            const float prev_v1_x = read_f32(v1_addr + 0x10);
            const float prev_v1_y = read_f32(v1_addr + 0x14);
            const float center_x = (v0_x + v1_x) * 0.5f;
            const float center_y = (v0_y + v1_y) * 0.5f;
            const float prev_center_x = (prev_v0_x + prev_v1_x) * 0.5f;
            const float prev_center_y = (prev_v0_y + prev_v1_y) * 0.5f;
            const auto component_id = read_meta_stage_package_string(
                active_package_address, package_total_size, package_string_data_offset,
                id_string_offset);
            std::string motion_points_json = "[]";
            if (point_count > 0 && point_start <= package_motion_point_count &&
                static_cast<u32>(point_start) + static_cast<u32>(point_count) <=
                    package_motion_point_count)
            {
              motion_points_json = "[";
              for (u16 point_index = 0; point_index < point_count; point_index++)
              {
                const u32 point_address =
                    active_package_address + package_motion_points_offset +
                    static_cast<u32>(point_start + point_index) * 8;
                if (!is_valid_range(point_address, 8))
                {
                  motion_points_json = "[]";
                  break;
                }
                if (point_index != 0)
                  motion_points_json += ",";
                motion_points_json +=
                    fmt::format("{{\"x\":{:.2f},\"y\":{:.2f}}}",
                                read_f32(point_address + 0x00),
                                read_f32(point_address + 0x04));
              }
              if (motion_points_json != "[]")
                motion_points_json += "]";
            }

            bool local_collision_center_readable = false;
            float local_collision_center_x = 0.0f;
            float local_collision_center_y = 0.0f;
            const u32 package_line_address =
                active_package_address + package_lines_offset +
                static_cast<u32>(collision_start) * kMetaStageLineRecordSize;
            if (is_valid_range(package_line_address, kMetaStageLineRecordSize))
            {
              const u16 package_v0_index = mem.Read_U16(package_line_address + 0x00);
              const u16 package_v1_index = mem.Read_U16(package_line_address + 0x02);
              if (package_v0_index < package_vertex_count &&
                  package_v1_index < package_vertex_count)
              {
                const u32 package_v0_address =
                    active_package_address + package_vertices_offset +
                    static_cast<u32>(package_v0_index) * kMetaStageVertexRecordSize;
                const u32 package_v1_address =
                    active_package_address + package_vertices_offset +
                    static_cast<u32>(package_v1_index) * kMetaStageVertexRecordSize;
                if (is_valid_range(package_v0_address, kMetaStageVertexRecordSize) &&
                    is_valid_range(package_v1_address, kMetaStageVertexRecordSize))
                {
                  local_collision_center_x =
                      (read_f32(package_v0_address + 0x00) +
                       read_f32(package_v1_address + 0x00)) *
                      0.5f;
                  local_collision_center_y =
                      (read_f32(package_v0_address + 0x04) +
                       read_f32(package_v1_address + 0x04)) *
                      0.5f;
                  local_collision_center_readable = true;
                }
              }
            }

            std::string visual_transform_json = "null";
            if (motion_index < kMetaStageRuntimeVisualMotionLimit &&
                local_collision_center_readable &&
                melee_offsets.custom_meta_runtime_visual_motion_valid != 0 &&
                melee_offsets.custom_meta_runtime_visual_motion_jobj != 0 &&
                melee_offsets.custom_meta_runtime_visual_motion_frame != 0 &&
                melee_offsets.custom_meta_runtime_visual_motion_x != 0 &&
                melee_offsets.custom_meta_runtime_visual_motion_y != 0)
            {
              const u32 visual_valid_address =
                  melee_offsets.custom_meta_runtime_visual_motion_valid + motion_index;
              const u32 visual_jobj_address =
                  melee_offsets.custom_meta_runtime_visual_motion_jobj +
                  static_cast<u32>(motion_index) * sizeof(u32);
              const u32 visual_frame_address =
                  melee_offsets.custom_meta_runtime_visual_motion_frame +
                  static_cast<u32>(motion_index) * sizeof(u16);
              const u32 visual_x_address =
                  melee_offsets.custom_meta_runtime_visual_motion_x +
                  static_cast<u32>(motion_index) * sizeof(float);
              const u32 visual_y_address =
                  melee_offsets.custom_meta_runtime_visual_motion_y +
                  static_cast<u32>(motion_index) * sizeof(float);
              if (is_valid_range(visual_valid_address, sizeof(u8)) &&
                  is_valid_range(visual_jobj_address, sizeof(u32)) &&
                  is_valid_range(visual_frame_address, sizeof(u16)) &&
                  is_valid_range(visual_x_address, sizeof(float)) &&
                  is_valid_range(visual_y_address, sizeof(float)) &&
                  mem.Read_U8(visual_valid_address) != 0)
              {
                const u32 visual_jobj = mem.Read_U32(visual_jobj_address);
                if (is_valid_range(visual_jobj, 0x88))
                {
                  const u16 visual_motion_frame = mem.Read_U16(visual_frame_address);
                  const u32 jobj_flags = mem.Read_U32(visual_jobj + 0x14);
                  const float recorded_world_x = read_f32(visual_x_address);
                  const float recorded_world_y = read_f32(visual_y_address);
                  const float local_translation_x = read_f32(visual_jobj + 0x38);
                  const float local_translation_y = read_f32(visual_jobj + 0x3C);
                  const float world_m00 = read_f32(visual_jobj + 0x44);
                  const float world_m01 = read_f32(visual_jobj + 0x48);
                  const float world_origin_x = read_f32(visual_jobj + 0x50);
                  const float world_m10 = read_f32(visual_jobj + 0x54);
                  const float world_m11 = read_f32(visual_jobj + 0x58);
                  const float world_origin_y = read_f32(visual_jobj + 0x60);
                  u32 subtree_jobj_count = 0;
                  u32 subtree_dobj_count = 0;
                  u32 subtree_pobj_count = 0;
                  u32 subtree_visible_pobj_count = 0;
                  bool subtree_truncated = false;
                  struct VisualGeometryBounds
                  {
                    bool valid = false;
                    float left = 0.0f;
                    float right = 0.0f;
                    float bottom = 0.0f;
                    float top = 0.0f;
                    u32 vertex_count = 0;
                    u32 pobj_count = 0;
                    u32 decode_failures = 0;
                    bool truncated = false;
                  } geometry_bounds;
                  struct VisualVertexDescriptor
                  {
                    u32 attr = 0;
                    u32 type = 0;
                    u32 components = 0;
                    u32 format = 0;
                    u8 frac = 0;
                    u16 stride = 0;
                    u32 buffer = 0;
                  };
                  const auto component_scalar_size = [](u32 format) -> std::optional<u32> {
                    switch (format)
                    {
                    case 0:
                    case 1:
                      return 1;
                    case 2:
                    case 3:
                      return 2;
                    case 4:
                      return 4;
                    default:
                      return std::nullopt;
                    }
                  };
                  const auto direct_attribute_size =
                      [&](const VisualVertexDescriptor& desc) -> std::optional<u32> {
                    if (desc.type != 1)
                      return 0;
                    if (desc.attr <= 8)
                      return 1;
                    if (desc.attr == 9)
                    {
                      const auto scalar_size = component_scalar_size(desc.format);
                      if (!scalar_size)
                        return std::nullopt;
                      return (desc.components == 0 ? 2 : 3) * *scalar_size;
                    }
                    if (desc.attr == 10 || desc.attr == 25)
                    {
                      const auto scalar_size = component_scalar_size(desc.format);
                      if (!scalar_size)
                        return std::nullopt;
                      return (desc.components == 0 ? 3 : 9) * *scalar_size;
                    }
                    if (desc.attr == 11 || desc.attr == 12)
                    {
                      static constexpr std::array<u32, 6> color_sizes = {2, 3, 4, 2, 3, 4};
                      if (desc.format >= color_sizes.size())
                        return std::nullopt;
                      return color_sizes[desc.format];
                    }
                    if (desc.attr >= 13 && desc.attr <= 20)
                    {
                      const auto scalar_size = component_scalar_size(desc.format);
                      if (!scalar_size)
                        return std::nullopt;
                      return (desc.components == 0 ? 1 : 2) * *scalar_size;
                    }
                    return std::nullopt;
                  };
                  const auto decode_position_scalar =
                      [&](u32 address, u32 format, u8 frac) -> std::optional<float> {
                    const auto scalar_size = component_scalar_size(format);
                    if (!scalar_size || !is_valid_range(address, *scalar_size))
                      return std::nullopt;
                    float value = 0.0f;
                    switch (format)
                    {
                    case 0:
                      value = static_cast<float>(mem.Read_U8(address));
                      break;
                    case 1:
                      value = static_cast<float>(static_cast<s8>(mem.Read_U8(address)));
                      break;
                    case 2:
                      value = static_cast<float>(mem.Read_U16(address));
                      break;
                    case 3:
                      value = static_cast<float>(static_cast<s16>(mem.Read_U16(address)));
                      break;
                    case 4:
                      return read_f32(address);
                    default:
                      return std::nullopt;
                    }
                    return std::ldexp(value, -static_cast<int>(frac));
                  };
                  const auto include_world_position =
                      [&](u32 node, float x, float y, float z) {
                    if (!is_valid_range(node, 0x74))
                    {
                      ++geometry_bounds.decode_failures;
                      return;
                    }
                    const float world_x = read_f32(node + 0x44) * x +
                                          read_f32(node + 0x48) * y +
                                          read_f32(node + 0x4C) * z +
                                          read_f32(node + 0x50);
                    const float world_y = read_f32(node + 0x54) * x +
                                          read_f32(node + 0x58) * y +
                                          read_f32(node + 0x5C) * z +
                                          read_f32(node + 0x60);
                    if (!std::isfinite(world_x) || !std::isfinite(world_y))
                    {
                      ++geometry_bounds.decode_failures;
                      return;
                    }
                    if (!geometry_bounds.valid)
                    {
                      geometry_bounds.valid = true;
                      geometry_bounds.left = geometry_bounds.right = world_x;
                      geometry_bounds.bottom = geometry_bounds.top = world_y;
                    }
                    else
                    {
                      geometry_bounds.left = std::min(geometry_bounds.left, world_x);
                      geometry_bounds.right = std::max(geometry_bounds.right, world_x);
                      geometry_bounds.bottom = std::min(geometry_bounds.bottom, world_y);
                      geometry_bounds.top = std::max(geometry_bounds.top, world_y);
                    }
                    ++geometry_bounds.vertex_count;
                  };
                  const auto decode_pobj_geometry = [&](u32 node, u32 pobj) {
                    if (!is_valid_range(pobj, 0x1C))
                    {
                      ++geometry_bounds.decode_failures;
                      return;
                    }
                    const u32 descriptor_address = mem.Read_U32(pobj + 0x08);
                    const u16 display_blocks = mem.Read_U16(pobj + 0x0E);
                    const u32 display_address = mem.Read_U32(pobj + 0x10);
                    std::vector<VisualVertexDescriptor> descriptors;
                    bool descriptor_terminated = false;
                    for (u32 index = 0; index < 24; ++index)
                    {
                      const u32 address = descriptor_address + index * 0x18;
                      if (!is_valid_range(address, 0x18))
                      {
                        ++geometry_bounds.decode_failures;
                        return;
                      }
                      VisualVertexDescriptor desc{
                          mem.Read_U32(address + 0x00), mem.Read_U32(address + 0x04),
                          mem.Read_U32(address + 0x08), mem.Read_U32(address + 0x0C),
                          mem.Read_U8(address + 0x10), mem.Read_U16(address + 0x12),
                          mem.Read_U32(address + 0x14)};
                      if (desc.attr == 0xFF)
                      {
                        descriptor_terminated = true;
                        break;
                      }
                      descriptors.push_back(desc);
                    }
                    if (!descriptor_terminated || descriptors.empty() || display_blocks == 0)
                    {
                      ++geometry_bounds.decode_failures;
                      return;
                    }
                    const u32 display_size = static_cast<u32>(display_blocks) * 0x20;
                    if (!is_valid_range(display_address, display_size))
                    {
                      ++geometry_bounds.decode_failures;
                      return;
                    }
                    const u32 display_end = display_address + display_size;
                    u32 cursor = display_address;
                    u32 decoded_before = geometry_bounds.vertex_count;
                    for (u32 primitive_guard = 0;
                         cursor < display_end && primitive_guard < 256; ++primitive_guard)
                    {
                      const u8 command = mem.Read_U8(cursor++);
                      if (command == 0)
                        break;
                      if (cursor > display_end - 2)
                      {
                        ++geometry_bounds.decode_failures;
                        geometry_bounds.truncated = true;
                        break;
                      }
                      const u16 vertex_count = mem.Read_U16(cursor);
                      cursor += 2;
                      for (u16 vertex = 0; vertex < vertex_count; ++vertex)
                      {
                        std::optional<std::array<float, 3>> position;
                        for (const VisualVertexDescriptor& desc : descriptors)
                        {
                          u32 index = 0;
                          bool indexed = false;
                          if (desc.type == 2 || desc.type == 3)
                          {
                            const u32 index_size = desc.type == 2 ? 1 : 2;
                            if (index_size > display_end - cursor)
                            {
                              ++geometry_bounds.decode_failures;
                              geometry_bounds.truncated = true;
                              return;
                            }
                            index = desc.type == 2 ? mem.Read_U8(cursor) :
                                                    mem.Read_U16(cursor);
                            cursor += index_size;
                            indexed = true;
                          }
                          else if (desc.type == 1)
                          {
                            const auto direct_size = direct_attribute_size(desc);
                            if (!direct_size || *direct_size > display_end - cursor)
                            {
                              ++geometry_bounds.decode_failures;
                              geometry_bounds.truncated = true;
                              return;
                            }
                            if (desc.attr == 9)
                            {
                              const u32 scalar_size = *component_scalar_size(desc.format);
                              const auto x =
                                  decode_position_scalar(cursor, desc.format, desc.frac);
                              const auto y = decode_position_scalar(
                                  cursor + scalar_size, desc.format, desc.frac);
                              const auto z =
                                  desc.components == 0 ?
                                      std::optional<float>(0.0f) :
                                      decode_position_scalar(cursor + scalar_size * 2,
                                                             desc.format, desc.frac);
                              if (x && y && z)
                                position = std::array<float, 3>{*x, *y, *z};
                            }
                            cursor += *direct_size;
                          }
                          else if (desc.type != 0)
                          {
                            ++geometry_bounds.decode_failures;
                            geometry_bounds.truncated = true;
                            return;
                          }
                          if (desc.attr != 9 || !indexed)
                            continue;
                          const auto scalar_size = component_scalar_size(desc.format);
                          if (!scalar_size || desc.stride == 0)
                          {
                            ++geometry_bounds.decode_failures;
                            continue;
                          }
                          const u64 buffer_offset =
                              static_cast<u64>(index) * static_cast<u64>(desc.stride);
                          if (buffer_offset > std::numeric_limits<u32>::max())
                          {
                            ++geometry_bounds.decode_failures;
                            continue;
                          }
                          const u32 position_address =
                              desc.buffer + static_cast<u32>(buffer_offset);
                          const auto x =
                              decode_position_scalar(position_address, desc.format, desc.frac);
                          const auto y = decode_position_scalar(
                              position_address + *scalar_size, desc.format, desc.frac);
                          const auto z =
                              desc.components == 0 ?
                                  std::optional<float>(0.0f) :
                                  decode_position_scalar(position_address + *scalar_size * 2,
                                                         desc.format, desc.frac);
                          if (x && y && z)
                            position = std::array<float, 3>{*x, *y, *z};
                          else
                            ++geometry_bounds.decode_failures;
                        }
                        if (position)
                          include_world_position(node, (*position)[0], (*position)[1],
                                                 (*position)[2]);
                      }
                    }
                    if (geometry_bounds.vertex_count > decoded_before)
                      ++geometry_bounds.pobj_count;
                  };
                  std::function<void(u32, bool)> visit_visual_subtree;
                  visit_visual_subtree = [&](u32 node, bool parent_hidden) {
                    if (!is_valid_range(node, 0x88) || subtree_jobj_count >= 256)
                    {
                      subtree_truncated = true;
                      return;
                    }
                    ++subtree_jobj_count;
                    const u32 node_flags = mem.Read_U32(node + 0x14);
                    const bool node_hidden = parent_hidden || (node_flags & 0x10) != 0;
                    u32 dobj = mem.Read_U32(node + 0x18);
                    for (u32 dobj_guard = 0; is_valid_range(dobj, 0x18) && dobj_guard < 64;
                         ++dobj_guard)
                    {
                      ++subtree_dobj_count;
                      const bool dobj_hidden = node_hidden || (mem.Read_U32(dobj + 0x14) & 1) != 0;
                      u32 pobj = mem.Read_U32(dobj + 0x0C);
                      for (u32 pobj_guard = 0;
                           is_valid_range(pobj, 0x1C) && pobj_guard < 128; ++pobj_guard)
                      {
                        ++subtree_pobj_count;
                        if (!dobj_hidden)
                        {
                          ++subtree_visible_pobj_count;
                          decode_pobj_geometry(node, pobj);
                        }
                        pobj = mem.Read_U32(pobj + 0x04);
                      }
                      dobj = mem.Read_U32(dobj + 0x04);
                    }
                    u32 child = mem.Read_U32(node + 0x10);
                    for (u32 child_guard = 0;
                         is_valid_range(child, 0x88) && child_guard < 256; ++child_guard)
                    {
                      const u32 next = mem.Read_U32(child + 0x08);
                      visit_visual_subtree(child, node_hidden);
                      child = next;
                    }
                  };
                  visit_visual_subtree(visual_jobj, false);

                  std::string world_bounds_json = "null";
                  if (geometry_bounds.valid && !selected_lines->shaped)
                  {
                    world_bounds_json = fmt::format(
                        "{{\"left\":{:.4f},\"right\":{:.4f},"
                        "\"bottom\":{:.4f},\"top\":{:.4f}}}",
                        geometry_bounds.left, geometry_bounds.right,
                        geometry_bounds.bottom, geometry_bounds.top);
                  }
                  visual_transform_json = fmt::format(
                      "{{\"signal\":\"registered_jobj_world_bounds\","
                      "\"binding_source\":\"grcs_component_wrapper_locator\","
                      "\"coordinate_space\":\"stage_world\","
                      "\"wrapper_locator\":{},"
                      "\"motion_frame\":{},\"jobj\":\"0x{:08x}\","
                      "\"jobj_flags\":\"0x{:08x}\",\"matrix_dirty\":{},"
                      "\"user_defined_matrix\":{},\"matrix_independent_srt\":{},"
                      "\"local_translation\":{{\"x\":{:.4f},\"y\":{:.4f}}},"
                      "\"recorded_world_origin\":{{\"x\":{:.4f},\"y\":{:.4f}}},"
                      "\"world_origin\":{{\"x\":{:.4f},\"y\":{:.4f}}},"
                      "\"world_basis\":{{\"x\":{{\"x\":{:.4f},\"y\":{:.4f}}},"
                      "\"y\":{{\"x\":{:.4f},\"y\":{:.4f}}}}},"
                      "\"world_bounds\":{},\"world_bounds_source\":{},"
                      "\"world_bounds_geometry\":{{\"vertex_count\":{},"
                      "\"pobj_count\":{},\"decode_failures\":{},\"truncated\":{}}},"
                      "\"rendered_subtree\":{{\"jobj_count\":{},\"dobj_count\":{},"
                      "\"pobj_count\":{},\"visible_pobj_count\":{},\"truncated\":{}}},"
                      "\"local_collision_center\":{{\"x\":{:.4f},\"y\":{:.4f}}},"
                      "\"position\":{{\"x\":{:.4f},\"y\":{:.4f}}},"
                      "\"collision_error\":{{\"x\":{:.4f},\"y\":{:.4f}}}}}",
                      visual_wrapper_locator_json, visual_motion_frame, visual_jobj, jobj_flags,
                      (jobj_flags & kJObjMatrixDirty) != 0 ? "true" : "false",
                      (jobj_flags & kJObjUserDefinedMatrix) != 0 ? "true" : "false",
                      (jobj_flags & kJObjMatrixIndependentSrt) != 0 ? "true" : "false",
                      local_translation_x, local_translation_y, recorded_world_x, recorded_world_y,
                      world_origin_x, world_origin_y, world_m00, world_m10, world_m01, world_m11,
                      world_bounds_json,
                      geometry_bounds.valid && !selected_lines->shaped ?
                          "\"descendant_pobj_geometry\"" : "null",
                      geometry_bounds.vertex_count, geometry_bounds.pobj_count,
                      geometry_bounds.decode_failures,
                      geometry_bounds.truncated ? "true" : "false", subtree_jobj_count,
                      subtree_dobj_count,
                      subtree_pobj_count, subtree_visible_pobj_count,
                      subtree_truncated ? "true" : "false", local_collision_center_x,
                      local_collision_center_y, world_origin_x, world_origin_y,
                      world_origin_x - center_x, world_origin_y - center_y);
                }
              }
            }

            if (motion_index < s_agent_stage_platform_snapshots.size())
            {
              s_agent_stage_platform_snapshots[motion_index] = {
                  true, frame, 0xFF, static_cast<u8>(motion_index), center_x, center_y};
            }

            EmitAgentTelemetry(
                "meta_stage.platform", frame,
                fmt::format(
                    "{{\"schema\":\"melee.meta_stage.platform/v1\","
                    "\"selected_stage_index\":{},\"motion_index\":{},"
                    "\"component_index\":{},\"component_id\":{},"
                    "\"component_flags\":{},\"visual_wrapper_locator\":{},"
                    "\"component_motion_index\":{},\"motion_type\":{},"
                    "\"line_id\":{},\"collision_start\":{},\"collision_count\":{},"
                    "\"line_ids\":{},\"segments\":{},\"shape_active\":{},"
                    "\"center_source\":\"source_line_chain_endpoints\",\"line_mapping_source\":{},"
                    "\"line_flags\":{},\"map_hi_flags\":{},\"map_lo_flags\":{},"
                    "\"material\":{},\"period\":{},\"phase\":{},"
                    "\"motion_frame\":{},\"motion_applied_count\":{},"
                    "\"point_start\":{},\"point_count\":{},"
                    "\"path_points\":{},"
                    "\"authored_start\":{{\"x\":{:.2f},\"y\":{:.2f}}},"
                    "\"authored_end\":{{\"x\":{:.2f},\"y\":{:.2f}}},"
                    "\"v0\":{{\"x\":{:.2f},\"y\":{:.2f}}},"
                    "\"v1\":{{\"x\":{:.2f},\"y\":{:.2f}}},"
                    "\"center\":{{\"x\":{:.2f},\"y\":{:.2f}}},"
                    "\"prev_center\":{{\"x\":{:.2f},\"y\":{:.2f}}},"
                    "\"delta\":{{\"x\":{:.4f},\"y\":{:.4f}}},"
                    "\"visual_transform\":{}}}",
                    selected_stage_index, motion_index, component_index,
                    json_optional_string_or_null(component_id),
                    component_flags, visual_wrapper_locator_json,
                    json_u16_index_or_null(component_motion_index), motion_type, line_id,
                    collision_start, collision_count, line_ids_json, segments_json,
                    selected_lines->shaped ? "true" : "false",
                    mapping_valid ? "\"runtime_owner_joint\"" : "\"legacy_package_index\"",
                    line_flags, map_hi_flags, map_lo_flags,
                    material, period, phase, runtime_motion_frame,
                    runtime_motion_applied_count, point_start, point_count,
                    motion_points_json, authored_start_x, authored_start_y,
                    authored_end_x, authored_end_y, v0_x, v0_y, v1_x, v1_y,
                    center_x, center_y, prev_center_x, prev_center_y,
                    center_x - prev_center_x, center_y - prev_center_y,
                    visual_transform_json));
          }
        }
      }
    }
    static constexpr std::string_view kStartupRedirectStateSchema =
        "melee.startup_redirect.state/v2";
    const bool startup_redirect_offsets_present =
        melee_offsets.custom_stage_boot_to_vs_css != 0 &&
        melee_offsets.custom_stage_title_on_frame_count != 0 &&
        melee_offsets.custom_stage_title_on_enter_count != 0 &&
        melee_offsets.custom_stage_title_redirect_count != 0 &&
        melee_offsets.custom_stage_title_last_redirect_target != 0 &&
        melee_offsets.custom_stage_title_last_boot_flag != 0 &&
        melee_offsets.custom_stage_startup_decide_count != 0 &&
        melee_offsets.custom_stage_startup_dispatch_count != 0 &&
        melee_offsets.custom_stage_startup_last_boot_flag != 0 &&
        melee_offsets.custom_stage_startup_scene_before != 0 &&
        melee_offsets.custom_stage_startup_scene_selected != 0;
    if (startup_redirect_offsets_present)
    {
      const u8 boot_to_vs_css = mem.Read_U8(melee_offsets.custom_stage_boot_to_vs_css);
      const u32 title_on_frame_count =
          mem.Read_U32(melee_offsets.custom_stage_title_on_frame_count);
      const u32 title_on_enter_count =
          mem.Read_U32(melee_offsets.custom_stage_title_on_enter_count);
      const u32 redirect_count =
          mem.Read_U32(melee_offsets.custom_stage_title_redirect_count);
      const u8 last_redirect_target =
          mem.Read_U8(melee_offsets.custom_stage_title_last_redirect_target);
      const u8 last_boot_flag =
          mem.Read_U8(melee_offsets.custom_stage_title_last_boot_flag);
      const u32 startup_decide_count =
          mem.Read_U32(melee_offsets.custom_stage_startup_decide_count);
      const u32 startup_dispatch_count =
          mem.Read_U32(melee_offsets.custom_stage_startup_dispatch_count);
      const u8 startup_last_boot_flag =
          mem.Read_U8(melee_offsets.custom_stage_startup_last_boot_flag);
      const u8 startup_scene_before =
          mem.Read_U8(melee_offsets.custom_stage_startup_scene_before);
      const u8 startup_scene_selected =
          mem.Read_U8(melee_offsets.custom_stage_startup_scene_selected);

      u64 startup_redirect_state_hash = kAgentFNV1a64Offset;
      AgentFNV1a64UpdateString(&startup_redirect_state_hash, kStartupRedirectStateSchema);
      AgentFNV1a64UpdateU8(&startup_redirect_state_hash, boot_to_vs_css);
      AgentFNV1a64UpdateU32(&startup_redirect_state_hash, title_on_frame_count);
      AgentFNV1a64UpdateU32(&startup_redirect_state_hash, title_on_enter_count);
      AgentFNV1a64UpdateU32(&startup_redirect_state_hash, redirect_count);
      AgentFNV1a64UpdateU8(&startup_redirect_state_hash, last_redirect_target);
      AgentFNV1a64UpdateU8(&startup_redirect_state_hash, last_boot_flag);
      AgentFNV1a64UpdateU32(&startup_redirect_state_hash, startup_decide_count);
      AgentFNV1a64UpdateU32(&startup_redirect_state_hash, startup_dispatch_count);
      AgentFNV1a64UpdateU8(&startup_redirect_state_hash, startup_last_boot_flag);
      AgentFNV1a64UpdateU8(&startup_redirect_state_hash, startup_scene_before);
      AgentFNV1a64UpdateU8(&startup_redirect_state_hash, startup_scene_selected);
      if (startup_redirect_state_hash != prev_startup_redirect_state_hash)
      {
        prev_startup_redirect_state_hash = startup_redirect_state_hash;
        EmitAgentTelemetry(
            "startup_redirect.state", frame,
            fmt::format(
                "{{\"schema\":\"{}\",\"state_hash\":\"{:016x}\","
                "\"offsets_present\":true,\"boot_to_vs_css\":{},"
                "\"title_on_enter_count\":{},\"title_on_frame_count\":{},"
                "\"redirect_count\":{},\"last_redirect_target\":{},"
                "\"last_boot_flag\":{},\"startup_decide_count\":{},"
                "\"startup_dispatch_count\":{},\"startup_last_boot_flag\":{},"
                "\"startup_scene_before\":{},\"startup_scene_selected\":{}}}",
                kStartupRedirectStateSchema, startup_redirect_state_hash, boot_to_vs_css,
                title_on_enter_count, title_on_frame_count, redirect_count,
                last_redirect_target, last_boot_flag, startup_decide_count,
                startup_dispatch_count, startup_last_boot_flag, startup_scene_before,
                startup_scene_selected));
      }
    }
    static constexpr std::string_view kSssEditorEntryStateSchema =
        "melee.stage_select.editor_entry/v1";
    const bool sss_editor_entry_offsets_present =
        melee_offsets.custom_stage_sss_editor_entry_check_count != 0 &&
        melee_offsets.custom_stage_sss_editor_entry_y_seen_count != 0 &&
        melee_offsets.custom_stage_sss_editor_entry_last_y_trigger_word != 0 &&
        melee_offsets.custom_stage_sss_editor_entry_last_y_slot != 0 &&
        melee_offsets.custom_stage_sss_editor_entry_last_y_state != 0 &&
        melee_offsets.custom_stage_sss_editor_entry_last_y_editable != 0 &&
        melee_offsets.custom_stage_sss_editor_entry_last_y_active_controller != 0 &&
        melee_offsets.custom_stage_sss_editor_entry_attempt_count != 0 &&
        melee_offsets.custom_stage_sss_editor_entry_last_controller != 0 &&
        melee_offsets.custom_stage_sss_editor_entry_last_start_succeeded != 0 &&
        melee_offsets.custom_stage_sss_editor_entry_request_count != 0 &&
        melee_offsets.stage_select_active_controller != 0;
    if (sss_editor_entry_offsets_present)
    {
      const u32 check_count =
          mem.Read_U32(melee_offsets.custom_stage_sss_editor_entry_check_count);
      const u32 y_seen_count =
          mem.Read_U32(melee_offsets.custom_stage_sss_editor_entry_y_seen_count);
      const u32 last_y_trigger_word =
          mem.Read_U32(melee_offsets.custom_stage_sss_editor_entry_last_y_trigger_word);
      const s8 last_y_slot = static_cast<s8>(
          mem.Read_U8(melee_offsets.custom_stage_sss_editor_entry_last_y_slot));
      const u8 last_y_state =
          mem.Read_U8(melee_offsets.custom_stage_sss_editor_entry_last_y_state);
      const u8 last_y_editable =
          mem.Read_U8(melee_offsets.custom_stage_sss_editor_entry_last_y_editable);
      const s8 last_y_active_controller = static_cast<s8>(
          mem.Read_U8(melee_offsets.custom_stage_sss_editor_entry_last_y_active_controller));
      const u32 attempt_count =
          mem.Read_U32(melee_offsets.custom_stage_sss_editor_entry_attempt_count);
      const s8 last_controller = static_cast<s8>(
          mem.Read_U8(melee_offsets.custom_stage_sss_editor_entry_last_controller));
      const u8 last_start_succeeded =
          mem.Read_U8(melee_offsets.custom_stage_sss_editor_entry_last_start_succeeded);
      const u32 request_count =
          mem.Read_U32(melee_offsets.custom_stage_sss_editor_entry_request_count);
      const s8 active_controller =
          static_cast<s8>(mem.Read_U8(melee_offsets.stage_select_active_controller));

      u64 state_hash = kAgentFNV1a64Offset;
      AgentFNV1a64UpdateString(&state_hash, kSssEditorEntryStateSchema);
      AgentFNV1a64UpdateU32(&state_hash, y_seen_count);
      AgentFNV1a64UpdateU32(&state_hash, last_y_trigger_word);
      AgentFNV1a64UpdateU8(&state_hash, static_cast<u8>(last_y_slot));
      AgentFNV1a64UpdateU8(&state_hash, last_y_state);
      AgentFNV1a64UpdateU8(&state_hash, last_y_editable);
      AgentFNV1a64UpdateU8(&state_hash, static_cast<u8>(last_y_active_controller));
      AgentFNV1a64UpdateU32(&state_hash, attempt_count);
      AgentFNV1a64UpdateU8(&state_hash, static_cast<u8>(last_controller));
      AgentFNV1a64UpdateU8(&state_hash, last_start_succeeded);
      AgentFNV1a64UpdateU32(&state_hash, request_count);
      AgentFNV1a64UpdateU8(&state_hash, static_cast<u8>(active_controller));
      if (state_hash != prev_sss_editor_entry_state_hash)
      {
        prev_sss_editor_entry_state_hash = state_hash;
        EmitAgentTelemetry(
            "stage_select.editor_entry", frame,
            fmt::format(
                "{{\"schema\":\"{}\",\"state_hash\":\"{:016x}\","
                "\"offsets_present\":true,\"check_count\":{},\"y_seen_count\":{},"
                "\"last_y_trigger_word\":\"0x{:08x}\",\"last_y_slot\":{},"
                "\"last_y_state\":{},\"last_y_editable\":{},"
                "\"last_y_active_controller\":{},\"attempt_count\":{},"
                "\"last_controller\":{},\"last_start_succeeded\":{},"
                "\"request_count\":{},\"active_controller\":{}}}",
                kSssEditorEntryStateSchema, state_hash, check_count, y_seen_count,
                last_y_trigger_word, static_cast<int>(last_y_slot), last_y_state,
                last_y_editable != 0 ? "true" : "false",
                static_cast<int>(last_y_active_controller), attempt_count,
                static_cast<int>(last_controller),
                last_start_succeeded != 0 ? "true" : "false", request_count,
                static_cast<int>(active_controller)));
      }
    }
    static constexpr std::string_view kStageEditorStateSchema = "melee.stage_editor.state/v7";
    // Keep legacy editor diagnostics available when an older ISO lacks the prototype symbols.
    const auto stage_editor_prototype_offset_ranges = std::to_array<std::pair<u32, u32>>({
        {melee_offsets.custom_edit_ui_cursor_x, sizeof(u32)},
        {melee_offsets.custom_edit_ui_cursor_y, sizeof(u32)},
        {melee_offsets.custom_edit_ui_selection_count, sizeof(u16)},
        {melee_offsets.custom_edit_ui_prototype_mode, sizeof(u8)},
        {melee_offsets.custom_edit_ui_help_open, sizeof(u8)},
        {melee_offsets.custom_edit_ui_history_count, sizeof(u16)},
        {melee_offsets.custom_edit_ui_history_position, sizeof(u16)},
        {melee_offsets.custom_edit_ui_model_revision, sizeof(u32)},
        {melee_offsets.custom_edit_ui_model_error, sizeof(u16)},
        {melee_offsets.custom_edit_ui_active_base_id, sizeof(u32)},
    });
    const bool stage_editor_prototype_offsets_present =
        std::all_of(stage_editor_prototype_offset_ranges.begin(),
                    stage_editor_prototype_offset_ranges.end(),
                    [&](const auto& range) { return is_valid_range(range.first, range.second); });
    const auto stage_editor_offset_ranges = std::to_array<std::pair<u32, u32>>({
        {melee_offsets.custom_edit_ui_state, sizeof(u8)},
        {melee_offsets.custom_edit_ui_mode, sizeof(u8)},
        {melee_offsets.custom_edit_ui_surface_property, sizeof(u8)},
        {melee_offsets.custom_edit_ui_controller_port, sizeof(u8)},
        {melee_offsets.custom_edit_ui_requested_sss_slot, sizeof(u8)},
        {melee_offsets.custom_edit_ui_requested_stage_index, sizeof(u16)},
        {melee_offsets.custom_edit_ui_selected_item, sizeof(u16)},
        {melee_offsets.custom_edit_ui_item_count, sizeof(u16)},
        {melee_offsets.custom_edit_ui_active_stage_id_hash, sizeof(u32)},
        {melee_offsets.custom_edit_ui_selected_component_id_hash, sizeof(u32)},
        {melee_offsets.custom_edit_ui_last_action, sizeof(u8)},
        {melee_offsets.custom_edit_ui_last_card_result, sizeof(u32)},
        {melee_offsets.custom_edit_ui_entry_failure, sizeof(u8)},
        {melee_offsets.custom_edit_ui_normal_overrides_applied, sizeof(u8)},
        {melee_offsets.custom_edit_ui_loaded_record_count, sizeof(u16)},
        {melee_offsets.custom_edit_ui_selected_x, sizeof(u32)},
        {melee_offsets.custom_edit_ui_selected_y, sizeof(u32)},
        {melee_offsets.custom_edit_ui_selected_rotation, sizeof(u32)},
        {melee_offsets.custom_edit_ui_selected_scale_x, sizeof(u32)},
        {melee_offsets.custom_edit_ui_selected_scale_y, sizeof(u32)},
        {melee_offsets.custom_edit_ui_selected_material, sizeof(u16)},
        {melee_offsets.custom_edit_ui_selected_traction_code, sizeof(u16)},
        {melee_offsets.custom_edit_ui_selected_drop_through, sizeof(u8)},
        {melee_offsets.custom_edit_ui_selected_left_ledge, sizeof(u8)},
        {melee_offsets.custom_edit_ui_selected_right_ledge, sizeof(u8)},
        {melee_offsets.custom_edit_ui_selected_techable, sizeof(u8)},
        {melee_offsets.custom_edit_ui_selected_hidden, sizeof(u8)},
        {melee_offsets.custom_edit_ui_selected_deleted, sizeof(u8)},
        {melee_offsets.custom_edit_ui_selected_is_clone, sizeof(u8)},
        {melee_offsets.custom_edit_ui_workspace_active, sizeof(u8)},
        {melee_offsets.custom_edit_ui_hud_live, sizeof(u8)},
        {melee_offsets.custom_edit_ui_overlay_create_count, sizeof(u32)},
        {melee_offsets.custom_edit_ui_entry_dwell_ticks, sizeof(u16)},
        {melee_offsets.custom_edit_ui_entry_source, sizeof(u8)},
        {melee_offsets.custom_edit_ui_pause_owned, sizeof(u8)},
        {melee_offsets.custom_edit_ui_music_pause_owned, sizeof(u8)},
        {melee_offsets.custom_edit_ui_camera_owned, sizeof(u8)},
        {melee_offsets.custom_edit_ui_camera_control_active, sizeof(u8)},
        {melee_offsets.custom_edit_ui_camera_pan_x, sizeof(u32)},
        {melee_offsets.custom_edit_ui_camera_pan_y, sizeof(u32)},
        {melee_offsets.custom_edit_ui_camera_distance, sizeof(u32)},
        {melee_offsets.custom_edit_ui_camera_reset_count, sizeof(u32)},
        {melee_offsets.custom_edit_ui_session_retained, sizeof(u8)},
        {melee_offsets.custom_edit_ui_base_compatibility, sizeof(u8)},
        {melee_offsets.custom_edit_ui_active_package_version, sizeof(u16)},
        {melee_offsets.custom_edit_ui_active_package_sha1, 20},
        {melee_offsets.custom_edit_ui_frozen_motion_frame, sizeof(u16)},
        {melee_offsets.custom_edit_ui_freeze_acquire_count, sizeof(u32)},
        {melee_offsets.custom_edit_ui_resume_count, sizeof(u32)},
        {melee_offsets.custom_edit_ui_reentry_count, sizeof(u32)},
        {melee_offsets.custom_edit_ui_runtime_fingerprint, sizeof(u32)},
        {melee_offsets.custom_edit_ui_reentry_expected_fingerprint, sizeof(u32)},
        {melee_offsets.custom_edit_ui_reentry_preserved, sizeof(u8)},
        {melee_offsets.custom_edit_ui_clone_wrapper_create_count, sizeof(u32)},
        {melee_offsets.custom_edit_ui_clone_wrapper_destroy_count, sizeof(u32)},
        {melee_offsets.custom_edit_ui_clone_slot_release_count, sizeof(u32)},
        {melee_offsets.custom_edit_ui_clone_wrapper_live_count, sizeof(u16)},
        {melee_offsets.custom_edit_ui_reset_released_clone_count, sizeof(u16)},
        {melee_offsets.custom_edit_ui_clone_teardown_balanced, sizeof(u8)},
        {melee_offsets.custom_edit_ui_start_intercepted_this_frame, sizeof(u8)},
        {melee_offsets.custom_edit_ui_start_intercept_count, sizeof(u32)},
        {melee_offsets.custom_edit_ui_stock_start_pass_through_count, sizeof(u32)},
        {melee_offsets.custom_edit_ui_last_start_trigger_before_consume, sizeof(u32)},
        {melee_offsets.custom_edit_ui_last_start_trigger_after_consume, sizeof(u32)},
        {melee_offsets.custom_edit_ui_base_replace_confirm_pending, sizeof(u8)},
        {melee_offsets.custom_edit_ui_base_replacement_count, sizeof(u32)},
        {melee_offsets.custom_edit_ui_reset_confirm_pending, sizeof(u8)},
        {melee_offsets.custom_edit_ui_stage_reset_count, sizeof(u32)},
        {melee_offsets.custom_edit_card_state, sizeof(u8)},
        {melee_offsets.custom_edit_card_operation, sizeof(u8)},
        {melee_offsets.custom_edit_card_async_done, sizeof(u8)},
        {melee_offsets.custom_edit_card_mount_active, sizeof(u8)},
        {melee_offsets.custom_edit_card_shutdown_requested, sizeof(u8)},
        {melee_offsets.custom_edit_card_async_result, sizeof(u32)},
        {melee_offsets.custom_edit_card_raw_result, sizeof(u32)},
        {melee_offsets.custom_edit_card_watchdog_pump_count, sizeof(u32)},
    });
    const bool stage_editor_offsets_present =
        std::all_of(stage_editor_offset_ranges.begin(), stage_editor_offset_ranges.end(),
                    [&](const auto& range) { return is_valid_range(range.first, range.second); });
    if (stage_editor_offsets_present)
    {
      const u8 state = mem.Read_U8(melee_offsets.custom_edit_ui_state);
      const u8 edit_mode = mem.Read_U8(melee_offsets.custom_edit_ui_mode);
      const u8 surface_property =
          mem.Read_U8(melee_offsets.custom_edit_ui_surface_property);
      const s8 controller_port =
          static_cast<s8>(mem.Read_U8(melee_offsets.custom_edit_ui_controller_port));
      const s8 requested_sss_slot =
          static_cast<s8>(mem.Read_U8(melee_offsets.custom_edit_ui_requested_sss_slot));
      const u16 requested_stage_index =
          mem.Read_U16(melee_offsets.custom_edit_ui_requested_stage_index);
      const u16 selected_item = mem.Read_U16(melee_offsets.custom_edit_ui_selected_item);
      const u16 item_count = mem.Read_U16(melee_offsets.custom_edit_ui_item_count);
      const u32 active_stage_id_hash =
          mem.Read_U32(melee_offsets.custom_edit_ui_active_stage_id_hash);
      const u32 selected_component_id_hash =
          mem.Read_U32(melee_offsets.custom_edit_ui_selected_component_id_hash);
      const u8 last_action = mem.Read_U8(melee_offsets.custom_edit_ui_last_action);
      const s32 card_result =
          static_cast<s32>(mem.Read_U32(melee_offsets.custom_edit_ui_last_card_result));
      const u8 entry_failure = mem.Read_U8(melee_offsets.custom_edit_ui_entry_failure);
      const u8 normal_overrides_applied =
          mem.Read_U8(melee_offsets.custom_edit_ui_normal_overrides_applied);
      const u16 loaded_record_count =
          mem.Read_U16(melee_offsets.custom_edit_ui_loaded_record_count);
      const u32 selected_x_bits = mem.Read_U32(melee_offsets.custom_edit_ui_selected_x);
      const u32 selected_y_bits = mem.Read_U32(melee_offsets.custom_edit_ui_selected_y);
      const u32 selected_rotation_bits =
          mem.Read_U32(melee_offsets.custom_edit_ui_selected_rotation);
      const u32 selected_scale_x_bits =
          mem.Read_U32(melee_offsets.custom_edit_ui_selected_scale_x);
      const u32 selected_scale_y_bits =
          mem.Read_U32(melee_offsets.custom_edit_ui_selected_scale_y);
      const float selected_x = read_f32(melee_offsets.custom_edit_ui_selected_x);
      const float selected_y = read_f32(melee_offsets.custom_edit_ui_selected_y);
      const float selected_rotation =
          read_f32(melee_offsets.custom_edit_ui_selected_rotation);
      const float selected_scale_x =
          read_f32(melee_offsets.custom_edit_ui_selected_scale_x);
      const float selected_scale_y =
          read_f32(melee_offsets.custom_edit_ui_selected_scale_y);
      const u16 selected_material =
          mem.Read_U16(melee_offsets.custom_edit_ui_selected_material);
      const u16 selected_traction_code =
          mem.Read_U16(melee_offsets.custom_edit_ui_selected_traction_code);
      const u8 selected_drop_through =
          mem.Read_U8(melee_offsets.custom_edit_ui_selected_drop_through);
      const u8 selected_left_ledge =
          mem.Read_U8(melee_offsets.custom_edit_ui_selected_left_ledge);
      const u8 selected_right_ledge =
          mem.Read_U8(melee_offsets.custom_edit_ui_selected_right_ledge);
      const u8 selected_techable =
          mem.Read_U8(melee_offsets.custom_edit_ui_selected_techable);
      const u8 selected_hidden =
          mem.Read_U8(melee_offsets.custom_edit_ui_selected_hidden);
      const u8 selected_deleted =
          mem.Read_U8(melee_offsets.custom_edit_ui_selected_deleted);
      const u8 selected_is_clone =
          mem.Read_U8(melee_offsets.custom_edit_ui_selected_is_clone);
      const u8 workspace_active =
          mem.Read_U8(melee_offsets.custom_edit_ui_workspace_active);
      const u8 hud_live =
          mem.Read_U8(melee_offsets.custom_edit_ui_hud_live);
      const u32 overlay_create_count =
          mem.Read_U32(melee_offsets.custom_edit_ui_overlay_create_count);
      const u16 entry_dwell_ticks =
          mem.Read_U16(melee_offsets.custom_edit_ui_entry_dwell_ticks);
      const u8 entry_source =
          mem.Read_U8(melee_offsets.custom_edit_ui_entry_source);
      const u8 pause_owned =
          mem.Read_U8(melee_offsets.custom_edit_ui_pause_owned);
      const u8 music_pause_owned =
          mem.Read_U8(melee_offsets.custom_edit_ui_music_pause_owned);
      const u8 camera_owned =
          mem.Read_U8(melee_offsets.custom_edit_ui_camera_owned);
      const u8 camera_control_active =
          mem.Read_U8(melee_offsets.custom_edit_ui_camera_control_active);
      const u32 camera_pan_x_bits =
          mem.Read_U32(melee_offsets.custom_edit_ui_camera_pan_x);
      const u32 camera_pan_y_bits =
          mem.Read_U32(melee_offsets.custom_edit_ui_camera_pan_y);
      const u32 camera_distance_bits =
          mem.Read_U32(melee_offsets.custom_edit_ui_camera_distance);
      const float camera_pan_x =
          read_f32(melee_offsets.custom_edit_ui_camera_pan_x);
      const float camera_pan_y =
          read_f32(melee_offsets.custom_edit_ui_camera_pan_y);
      const float camera_distance =
          read_f32(melee_offsets.custom_edit_ui_camera_distance);
      const u32 camera_reset_count =
          mem.Read_U32(melee_offsets.custom_edit_ui_camera_reset_count);
      const u8 session_retained =
          mem.Read_U8(melee_offsets.custom_edit_ui_session_retained);
      const u8 base_compatibility =
          mem.Read_U8(melee_offsets.custom_edit_ui_base_compatibility);
      const u16 active_package_version =
          mem.Read_U16(melee_offsets.custom_edit_ui_active_package_version);
      std::string active_package_sha1;
      active_package_sha1.reserve(40);
      for (u32 i = 0; i < 20; ++i)
      {
        active_package_sha1 += fmt::format(
            "{:02x}", mem.Read_U8(
                          melee_offsets.custom_edit_ui_active_package_sha1 + i));
      }
      const u16 frozen_motion_frame =
          mem.Read_U16(melee_offsets.custom_edit_ui_frozen_motion_frame);
      const u32 freeze_acquire_count =
          mem.Read_U32(melee_offsets.custom_edit_ui_freeze_acquire_count);
      const u32 resume_count =
          mem.Read_U32(melee_offsets.custom_edit_ui_resume_count);
      const u32 reentry_count =
          mem.Read_U32(melee_offsets.custom_edit_ui_reentry_count);
      const u32 runtime_fingerprint =
          mem.Read_U32(melee_offsets.custom_edit_ui_runtime_fingerprint);
      const u32 reentry_expected_fingerprint = mem.Read_U32(
          melee_offsets.custom_edit_ui_reentry_expected_fingerprint);
      const u8 reentry_preserved =
          mem.Read_U8(melee_offsets.custom_edit_ui_reentry_preserved);
      const u32 clone_wrapper_create_count =
          mem.Read_U32(melee_offsets.custom_edit_ui_clone_wrapper_create_count);
      const u32 clone_wrapper_destroy_count =
          mem.Read_U32(melee_offsets.custom_edit_ui_clone_wrapper_destroy_count);
      const u32 clone_slot_release_count =
          mem.Read_U32(melee_offsets.custom_edit_ui_clone_slot_release_count);
      const u16 clone_wrapper_live_count =
          mem.Read_U16(melee_offsets.custom_edit_ui_clone_wrapper_live_count);
      const u16 reset_released_clone_count =
          mem.Read_U16(melee_offsets.custom_edit_ui_reset_released_clone_count);
      const u8 clone_teardown_balanced =
          mem.Read_U8(melee_offsets.custom_edit_ui_clone_teardown_balanced);
      const u8 start_intercepted_this_frame =
          mem.Read_U8(melee_offsets.custom_edit_ui_start_intercepted_this_frame);
      const u32 start_intercept_count =
          mem.Read_U32(melee_offsets.custom_edit_ui_start_intercept_count);
      const u32 stock_start_pass_through_count =
          mem.Read_U32(melee_offsets.custom_edit_ui_stock_start_pass_through_count);
      const u32 last_start_trigger_before_consume =
          mem.Read_U32(melee_offsets.custom_edit_ui_last_start_trigger_before_consume);
      const u32 last_start_trigger_after_consume =
          mem.Read_U32(melee_offsets.custom_edit_ui_last_start_trigger_after_consume);
      const u8 base_replace_confirm_pending =
          mem.Read_U8(melee_offsets.custom_edit_ui_base_replace_confirm_pending);
      const u32 base_replacement_count =
          mem.Read_U32(melee_offsets.custom_edit_ui_base_replacement_count);
      const u8 reset_confirm_pending =
          mem.Read_U8(melee_offsets.custom_edit_ui_reset_confirm_pending);
      const u32 stage_reset_count =
          mem.Read_U32(melee_offsets.custom_edit_ui_stage_reset_count);
      const u8 card_state = mem.Read_U8(melee_offsets.custom_edit_card_state);
      const u8 card_operation = mem.Read_U8(melee_offsets.custom_edit_card_operation);
      const u8 card_async_done = mem.Read_U8(melee_offsets.custom_edit_card_async_done);
      const u8 card_mount_active = mem.Read_U8(melee_offsets.custom_edit_card_mount_active);
      const u8 card_shutdown_requested =
          mem.Read_U8(melee_offsets.custom_edit_card_shutdown_requested);
      const s32 card_async_result =
          static_cast<s32>(mem.Read_U32(melee_offsets.custom_edit_card_async_result));
      const s32 card_raw_result =
          static_cast<s32>(mem.Read_U32(melee_offsets.custom_edit_card_raw_result));
      const u32 card_watchdog_pump_count =
          mem.Read_U32(melee_offsets.custom_edit_card_watchdog_pump_count);
      const bool stock_pause_probe_ready =
          is_valid_range(melee_offsets.match_state, 3);
      const s8 stock_pauser =
          stock_pause_probe_ready
              ? static_cast<s8>(mem.Read_U8(melee_offsets.match_state + 1))
              : -1;
      const u8 stock_pause_timer =
          stock_pause_probe_ready
              ? mem.Read_U8(melee_offsets.match_state + 2)
              : 0;

      const bool pending_y_freeze =
          pause_owned != 0 &&
          entry_source == 1;
      const bool timer_probe_ready =
          is_valid_range(melee_offsets.match_state + 0x28, 6);
      const bool motion_probe_ready =
          melee_offsets.custom_meta_runtime_motion_frame != 0 &&
          is_valid_range(
              melee_offsets.custom_meta_runtime_motion_frame, sizeof(u16));
      const u32 current_timer_seconds =
          timer_probe_ready
              ? mem.Read_U32(melee_offsets.match_state + 0x28)
              : 0;
      const u16 current_timer_frames =
          timer_probe_ready
              ? mem.Read_U16(melee_offsets.match_state + 0x2C)
              : 0;
      const u16 current_motion_frame =
          motion_probe_ready
              ? mem.Read_U16(
                    melee_offsets.custom_meta_runtime_motion_frame)
              : 0;
      std::array<u32, 4> current_fighter_ptrs{};
      std::array<u32, 4> current_fighter_x_bits{};
      std::array<u32, 4> current_fighter_y_bits{};
      std::array<u32, 4> current_fighter_velocity_x_bits{};
      std::array<u32, 4> current_fighter_velocity_y_bits{};
      std::array<u32, 4> current_fighter_action_states{};
      for (int player_index = 0; player_index < 4; ++player_index)
      {
        const u32 fighter_data = resolve_fighter_data(player_index);
        if (fighter_data == 0 || !is_valid_range(fighter_data + 0x10, 4) ||
            !is_valid_range(fighter_data + 0x80, 8) || !is_valid_range(fighter_data + 0xB0, 8))
        {
          continue;
        }
        current_fighter_ptrs[player_index] = fighter_data;
        current_fighter_action_states[player_index] = mem.Read_U32(fighter_data + 0x10);
        current_fighter_velocity_x_bits[player_index] = mem.Read_U32(fighter_data + 0x80);
        current_fighter_velocity_y_bits[player_index] = mem.Read_U32(fighter_data + 0x84);
        current_fighter_x_bits[player_index] =
            mem.Read_U32(fighter_data + 0xB0);
        current_fighter_y_bits[player_index] =
            mem.Read_U32(fighter_data + 0xB4);
      }
      // Initialization can span several VI ticks after acquiring the pause.
      // Those ticks belong to the same request, not new pending requests.
      const bool pending_y_request = state == 1 && entry_source == 1 && pause_owned == 0;
      if (pending_y_request && !stage_editor_pending_freeze_tracking)
      {
        stage_editor_pending_freeze_tracking = true;
        stage_editor_pending_freeze_timer_captured = false;
        stage_editor_pending_freeze_motion_captured = false;
        stage_editor_pending_freeze_timer_stable = true;
        stage_editor_pending_freeze_motion_stable = true;
        stage_editor_pending_freeze_fighters_stable = true;
        stage_editor_pending_freeze_request_frame = frame;
        stage_editor_pending_freeze_probe_start_frame = 0;
        stage_editor_pending_freeze_observed_frames = 0;
        stage_editor_pending_freeze_timer_seconds = 0;
        stage_editor_pending_freeze_timer_frames = 0;
        stage_editor_pending_freeze_motion_frame = 0;
        stage_editor_pending_freeze_fighter_count = 0;
        stage_editor_pending_freeze_fighter_ptrs.fill(0);
        stage_editor_pending_freeze_fighter_x_bits.fill(0);
        stage_editor_pending_freeze_fighter_y_bits.fill(0);
        stage_editor_pending_freeze_fighter_velocity_x_bits.fill(0);
        stage_editor_pending_freeze_fighter_velocity_y_bits.fill(0);
        stage_editor_pending_freeze_fighter_action_states.fill(0);
      }
      const bool pending_freeze_probe_window = stage_editor_pending_freeze_tracking &&
                                               (pending_y_request || pending_y_freeze) &&
                                               is_match_scene && scene_pending == 0;
      const bool pending_freeze_has_fighter =
          std::any_of(current_fighter_ptrs.begin(), current_fighter_ptrs.end(),
                      [](u32 pointer) { return pointer != 0; });
      if (pending_freeze_probe_window && timer_probe_ready && motion_probe_ready &&
          pending_freeze_has_fighter)
      {
        if (!stage_editor_pending_freeze_timer_captured)
        {
          stage_editor_pending_freeze_timer_captured = true;
          stage_editor_pending_freeze_motion_captured = true;
          stage_editor_pending_freeze_probe_start_frame = frame;
          stage_editor_pending_freeze_timer_seconds = current_timer_seconds;
          stage_editor_pending_freeze_timer_frames = current_timer_frames;
          stage_editor_pending_freeze_motion_frame = current_motion_frame;
        }
        else
        {
          stage_editor_pending_freeze_timer_stable =
              stage_editor_pending_freeze_timer_stable &&
              current_timer_seconds == stage_editor_pending_freeze_timer_seconds &&
              current_timer_frames == stage_editor_pending_freeze_timer_frames;
          stage_editor_pending_freeze_motion_stable =
              stage_editor_pending_freeze_motion_stable &&
              current_motion_frame == stage_editor_pending_freeze_motion_frame;
        }
        for (int player_index = 0; player_index < 4; ++player_index)
        {
          if (stage_editor_pending_freeze_fighter_ptrs[player_index] == 0 &&
              current_fighter_ptrs[player_index] != 0)
          {
            stage_editor_pending_freeze_fighter_ptrs[player_index] =
                current_fighter_ptrs[player_index];
            stage_editor_pending_freeze_fighter_x_bits[player_index] =
                current_fighter_x_bits[player_index];
            stage_editor_pending_freeze_fighter_y_bits[player_index] =
                current_fighter_y_bits[player_index];
            stage_editor_pending_freeze_fighter_velocity_x_bits[player_index] =
                current_fighter_velocity_x_bits[player_index];
            stage_editor_pending_freeze_fighter_velocity_y_bits[player_index] =
                current_fighter_velocity_y_bits[player_index];
            stage_editor_pending_freeze_fighter_action_states[player_index] =
                current_fighter_action_states[player_index];
            stage_editor_pending_freeze_fighter_count++;
            continue;
          }
          if (stage_editor_pending_freeze_fighter_ptrs[player_index] != 0 &&
              (current_fighter_ptrs[player_index] !=
                   stage_editor_pending_freeze_fighter_ptrs[player_index] ||
               current_fighter_x_bits[player_index] !=
                   stage_editor_pending_freeze_fighter_x_bits[player_index] ||
               current_fighter_y_bits[player_index] !=
                   stage_editor_pending_freeze_fighter_y_bits[player_index] ||
               current_fighter_velocity_x_bits[player_index] !=
                   stage_editor_pending_freeze_fighter_velocity_x_bits[player_index] ||
               current_fighter_velocity_y_bits[player_index] !=
                   stage_editor_pending_freeze_fighter_velocity_y_bits[player_index] ||
               current_fighter_action_states[player_index] !=
                   stage_editor_pending_freeze_fighter_action_states[player_index]))
          {
            stage_editor_pending_freeze_fighters_stable = false;
          }
        }
        stage_editor_pending_freeze_observed_frames++;
      }
      if (stage_editor_pending_freeze_tracking && pending_y_freeze)
      {
        const bool proof_ready = stage_editor_pending_freeze_timer_captured &&
                                 stage_editor_pending_freeze_motion_captured &&
                                 stage_editor_pending_freeze_fighter_count > 0 &&
                                 stage_editor_pending_freeze_observed_frames >= 2;
        const bool invariant_holds = stage_editor_pending_freeze_timer_stable &&
                                     stage_editor_pending_freeze_motion_stable &&
                                     stage_editor_pending_freeze_fighters_stable;
        EmitAgentTelemetry(
            "stage_editor.pending_freeze", frame,
            fmt::format(
                "{{\"schema\":\"melee.stage_editor.pending_freeze/v1\","
                "\"acquired\":true,\"entry_source\":\"stage_select_y\","
                "\"request_frame\":{},\"pause_frame\":{},"
                "\"request_to_pause_frames\":{},\"probe_start_frame\":{},"
                "\"observed_probe_frames\":{},\"proof_ready\":{},"
                "\"invariant_holds\":{},"
                "\"timer\":{{\"captured\":{},\"stable\":{},"
                "\"seconds\":{},\"subsecond_frames\":{}}},"
                "\"meta_motion\":{{\"captured\":{},\"stable\":{},"
                "\"frame\":{}}},"
                "\"fighters\":{{\"count\":{},\"stable\":{}}}}}",
                stage_editor_pending_freeze_request_frame, frame,
                frame - stage_editor_pending_freeze_request_frame,
                stage_editor_pending_freeze_probe_start_frame,
                stage_editor_pending_freeze_observed_frames, proof_ready ? "true" : "false",
                invariant_holds ? "true" : "false",
                stage_editor_pending_freeze_timer_captured ? "true" : "false",
                stage_editor_pending_freeze_timer_stable ? "true" : "false",
                stage_editor_pending_freeze_timer_seconds, stage_editor_pending_freeze_timer_frames,
                stage_editor_pending_freeze_motion_captured ? "true" : "false",
                stage_editor_pending_freeze_motion_stable ? "true" : "false",
                stage_editor_pending_freeze_motion_frame, stage_editor_pending_freeze_fighter_count,
                stage_editor_pending_freeze_fighters_stable ? "true" : "false"));
        stage_editor_pending_freeze_tracking = false;
      }
      else if (stage_editor_pending_freeze_tracking && !pending_y_request)
      {
        EmitAgentTelemetry("stage_editor.pending_freeze", frame,
                           fmt::format("{{\"schema\":\"melee.stage_editor.pending_freeze/v1\","
                                       "\"acquired\":false,\"entry_source\":\"stage_select_y\","
                                       "\"request_frame\":{},\"end_frame\":{},"
                                       "\"request_to_pause_frames\":{},\"proof_ready\":false,"
                                       "\"invariant_holds\":false}}",
                                       stage_editor_pending_freeze_request_frame, frame,
                                       frame - stage_editor_pending_freeze_request_frame));
        stage_editor_pending_freeze_tracking = false;
      }
      if (pending_y_freeze)
      {
        bool timer_stable = true;
        bool motion_stable = true;
        bool fighters_stable = true;
        const bool previous_proof_ready =
            stage_editor_freeze_proof_ready;
        if (!stage_editor_freeze_tracking)
        {
          stage_editor_freeze_tracking = true;
          stage_editor_freeze_invariant_holds = true;
          stage_editor_freeze_timer_captured = false;
          stage_editor_freeze_motion_captured = false;
          stage_editor_freeze_probes_ready_from_start =
              timer_probe_ready && motion_probe_ready &&
              std::any_of(current_fighter_ptrs.begin(), current_fighter_ptrs.end(),
                          [](u32 pointer) { return pointer != 0; });
          stage_editor_freeze_proof_ready = false;
          stage_editor_freeze_start_frame = frame;
          stage_editor_freeze_last_emit_frame = 0;
          stage_editor_freeze_verified_frames = 0;
          stage_editor_freeze_fighter_count = 0;
          stage_editor_freeze_fighter_ptrs.fill(0);
          stage_editor_freeze_fighter_x_bits.fill(0);
          stage_editor_freeze_fighter_y_bits.fill(0);
        }
        if (timer_probe_ready)
        {
          if (!stage_editor_freeze_timer_captured)
          {
            stage_editor_freeze_timer_captured = true;
            stage_editor_freeze_timer_seconds = current_timer_seconds;
            stage_editor_freeze_timer_frames = current_timer_frames;
          }
          else
          {
            timer_stable =
                current_timer_seconds ==
                    stage_editor_freeze_timer_seconds &&
                current_timer_frames ==
                    stage_editor_freeze_timer_frames;
          }
        }
        if (motion_probe_ready)
        {
          if (!stage_editor_freeze_motion_captured)
          {
            stage_editor_freeze_motion_captured = true;
            stage_editor_freeze_motion_frame = current_motion_frame;
          }
          else
          {
            motion_stable =
                current_motion_frame ==
                stage_editor_freeze_motion_frame;
          }
        }
        for (int player_index = 0; player_index < 4; ++player_index)
        {
          if (stage_editor_freeze_fighter_ptrs[player_index] == 0 &&
              current_fighter_ptrs[player_index] != 0)
          {
            stage_editor_freeze_fighter_ptrs[player_index] =
                current_fighter_ptrs[player_index];
            stage_editor_freeze_fighter_x_bits[player_index] =
                current_fighter_x_bits[player_index];
            stage_editor_freeze_fighter_y_bits[player_index] =
                current_fighter_y_bits[player_index];
            stage_editor_freeze_fighter_count++;
            continue;
          }
          if (stage_editor_freeze_fighter_ptrs[player_index] != 0 &&
              (current_fighter_ptrs[player_index] !=
                   stage_editor_freeze_fighter_ptrs[player_index] ||
               current_fighter_x_bits[player_index] !=
                   stage_editor_freeze_fighter_x_bits[player_index] ||
               current_fighter_y_bits[player_index] !=
                   stage_editor_freeze_fighter_y_bits[player_index]))
          {
            fighters_stable = false;
          }
        }
        stage_editor_freeze_invariant_holds =
            stage_editor_freeze_invariant_holds &&
            timer_stable && motion_stable && fighters_stable;
        const bool all_probes_captured =
            stage_editor_freeze_timer_captured &&
            stage_editor_freeze_motion_captured &&
            stage_editor_freeze_fighter_count > 0;
        if (all_probes_captured)
          stage_editor_freeze_verified_frames++;
        stage_editor_freeze_proof_ready =
            stage_editor_freeze_probes_ready_from_start && stage_editor_freeze_verified_frames >= 2;
        if (stage_editor_freeze_last_emit_frame == 0 ||
            frame - stage_editor_freeze_last_emit_frame >= 30 ||
            (stage_editor_freeze_proof_ready &&
             !previous_proof_ready) ||
            !stage_editor_freeze_invariant_holds)
        {
          stage_editor_freeze_last_emit_frame = frame;
          EmitAgentTelemetry(
              "stage_editor.freeze", frame,
              fmt::format("{{\"schema\":\"melee.stage_editor.freeze/v1\","
                          "\"active\":true,\"entry_source\":\"stage_select_y\","
                          "\"start_frame\":{},\"observed_frames\":{},"
                          "\"proof_ready\":{},\"probes_ready_from_start\":{},"
                          "\"invariant_holds\":{},"
                          "\"timer\":{{\"probe_ready\":{},\"stable\":{},"
                          "\"seconds\":{},\"subsecond_frames\":{}}},"
                          "\"meta_motion\":{{\"probe_ready\":{},\"stable\":{},"
                          "\"frame\":{}}},"
                          "\"fighters\":{{\"count\":{},\"stable\":{}}}}}",
                          stage_editor_freeze_start_frame,
                          frame - stage_editor_freeze_start_frame + 1,
                          stage_editor_freeze_proof_ready ? "true" : "false",
                          stage_editor_freeze_probes_ready_from_start ? "true" : "false",
                          stage_editor_freeze_invariant_holds ? "true" : "false",
                          timer_probe_ready ? "true" : "false", timer_stable ? "true" : "false",
                          current_timer_seconds, current_timer_frames,
                          motion_probe_ready ? "true" : "false", motion_stable ? "true" : "false",
                          current_motion_frame, stage_editor_freeze_fighter_count,
                          fighters_stable ? "true" : "false"));
        }
      }
      else if (stage_editor_freeze_tracking)
      {
        EmitAgentTelemetry(
            "stage_editor.freeze", frame,
            fmt::format("{{\"schema\":\"melee.stage_editor.freeze/v1\","
                        "\"active\":false,\"entry_source\":\"stage_select_y\","
                        "\"start_frame\":{},\"observed_frames\":{},"
                        "\"proof_ready\":{},\"probes_ready_from_start\":{},"
                        "\"invariant_holds\":{}}}",
                        stage_editor_freeze_start_frame, frame - stage_editor_freeze_start_frame,
                        stage_editor_freeze_proof_ready ? "true" : "false",
                        stage_editor_freeze_probes_ready_from_start ? "true" : "false",
                        stage_editor_freeze_invariant_holds ? "true" : "false"));
        stage_editor_freeze_tracking = false;
        stage_editor_freeze_probes_ready_from_start = false;
        stage_editor_freeze_proof_ready = false;
      }

      u64 stage_editor_state_hash = kAgentFNV1a64Offset;
      AgentFNV1a64UpdateString(&stage_editor_state_hash, kStageEditorStateSchema);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, stage_editor_prototype_offsets_present);
      std::string prototype_fields = ",\"prototype_offsets_present\":false";
      if (stage_editor_prototype_offsets_present)
      {
        const u32 cursor_x_bits = mem.Read_U32(melee_offsets.custom_edit_ui_cursor_x);
        const u32 cursor_y_bits = mem.Read_U32(melee_offsets.custom_edit_ui_cursor_y);
        const u16 selection_count = mem.Read_U16(melee_offsets.custom_edit_ui_selection_count);
        const u8 prototype_mode = mem.Read_U8(melee_offsets.custom_edit_ui_prototype_mode);
        const u8 help_open = mem.Read_U8(melee_offsets.custom_edit_ui_help_open);
        const u16 history_count = mem.Read_U16(melee_offsets.custom_edit_ui_history_count);
        const u16 history_position = mem.Read_U16(melee_offsets.custom_edit_ui_history_position);
        const u32 model_revision = mem.Read_U32(melee_offsets.custom_edit_ui_model_revision);
        const u16 model_error = mem.Read_U16(melee_offsets.custom_edit_ui_model_error);
        const u32 active_base_id = mem.Read_U32(melee_offsets.custom_edit_ui_active_base_id);
        AgentFNV1a64UpdateU32(&stage_editor_state_hash, cursor_x_bits);
        AgentFNV1a64UpdateU32(&stage_editor_state_hash, cursor_y_bits);
        AgentFNV1a64UpdateU16(&stage_editor_state_hash, selection_count);
        AgentFNV1a64UpdateU8(&stage_editor_state_hash, prototype_mode);
        AgentFNV1a64UpdateU8(&stage_editor_state_hash, help_open);
        AgentFNV1a64UpdateU16(&stage_editor_state_hash, history_count);
        AgentFNV1a64UpdateU16(&stage_editor_state_hash, history_position);
        AgentFNV1a64UpdateU32(&stage_editor_state_hash, model_revision);
        AgentFNV1a64UpdateU16(&stage_editor_state_hash, model_error);
        AgentFNV1a64UpdateU32(&stage_editor_state_hash, active_base_id);
        prototype_fields = fmt::format(
            ",\"prototype_offsets_present\":true,\"cursor_x\":{},\"cursor_y\":{},"
            "\"selection_count\":{},\"prototype_mode\":{},\"help_open\":{},"
            "\"history_count\":{},\"history_position\":{},\"model_revision\":{},"
            "\"model_error\":{},\"active_base_id\":{}",
            JSONFiniteFloat(std::bit_cast<float>(cursor_x_bits), 4),
            JSONFiniteFloat(std::bit_cast<float>(cursor_y_bits), 4), selection_count,
            prototype_mode, help_open, history_count, history_position, model_revision,
            model_error, active_base_id);
      }
      // Shape diagnostics are optional so old ISOs retain all legacy events.
      // Counters are cumulative: compare deltas over the exact proof interval.
      const auto shape_ranges = std::to_array<std::pair<u32, u32>>({
          {melee_offsets.custom_edit_ui_shape_point_count, sizeof(u16)},
          {melee_offsets.custom_edit_ui_shape_triangle_count, sizeof(u16)},
          {melee_offsets.custom_edit_ui_shape_selected_point, sizeof(u16)},
          {melee_offsets.custom_edit_ui_shape_hash, sizeof(u32)},
          {melee_offsets.custom_shape_render_failures, sizeof(u32)},
          {melee_offsets.custom_shape_render_draws, sizeof(u32)},
          {melee_offsets.custom_shape_render_triangles, sizeof(u32)},
      });
      const bool shape_offsets_present = std::all_of(
          shape_ranges.begin(), shape_ranges.end(),
          [&](const auto& range) { return is_valid_range(range.first, range.second); });
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, shape_offsets_present);
      if (shape_offsets_present)
      {
        const u16 shape_point_count = mem.Read_U16(melee_offsets.custom_edit_ui_shape_point_count);
        const u16 shape_triangle_count = mem.Read_U16(melee_offsets.custom_edit_ui_shape_triangle_count);
        const u16 shape_selected_point = mem.Read_U16(melee_offsets.custom_edit_ui_shape_selected_point);
        const u32 shape_hash = mem.Read_U32(melee_offsets.custom_edit_ui_shape_hash);
        const u32 shape_render_failures = mem.Read_U32(melee_offsets.custom_shape_render_failures);
        const u32 shape_render_draws = mem.Read_U32(melee_offsets.custom_shape_render_draws);
        const u32 shape_render_triangles = mem.Read_U32(melee_offsets.custom_shape_render_triangles);
        AgentFNV1a64UpdateU16(&stage_editor_state_hash, shape_point_count);
        AgentFNV1a64UpdateU16(&stage_editor_state_hash, shape_triangle_count);
        AgentFNV1a64UpdateU16(&stage_editor_state_hash, shape_selected_point);
        AgentFNV1a64UpdateU32(&stage_editor_state_hash, shape_hash);
        AgentFNV1a64UpdateU32(&stage_editor_state_hash, shape_render_failures);
        AgentFNV1a64UpdateU32(&stage_editor_state_hash, shape_render_draws);
        AgentFNV1a64UpdateU32(&stage_editor_state_hash, shape_render_triangles);
        prototype_fields += fmt::format(
            ",\"shape_offsets_present\":true,\"shape_point_count\":{},\"shape_triangle_count\":{},"
            "\"shape_selected_point\":{},\"shape_hash\":{},\"shape_render_failures\":{},"
            "\"shape_render_draws\":{},\"shape_render_triangles\":{}",
            shape_point_count, shape_triangle_count, shape_selected_point, shape_hash,
            shape_render_failures, shape_render_draws, shape_render_triangles);
      }
      else
      {
        prototype_fields += ",\"shape_offsets_present\":false";
      }
      const auto spawn_ranges = std::to_array<std::pair<u32, u32>>({
          {melee_offsets.custom_edit_ui_spawn_kind, sizeof(u8)},
          {melee_offsets.custom_edit_ui_spawn_index, sizeof(u8)},
          {melee_offsets.custom_edit_ui_spawn_count, sizeof(u8)},
          {melee_offsets.custom_edit_ui_spawn_x, sizeof(u32)},
          {melee_offsets.custom_edit_ui_spawn_y, sizeof(u32)},
      });
      const bool spawn_offsets_present = std::all_of(
          spawn_ranges.begin(), spawn_ranges.end(),
          [&](const auto& range) { return is_valid_range(range.first, range.second); });
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, spawn_offsets_present);
      if (spawn_offsets_present)
      {
        const u8 spawn_kind = mem.Read_U8(melee_offsets.custom_edit_ui_spawn_kind);
        const u8 spawn_index = mem.Read_U8(melee_offsets.custom_edit_ui_spawn_index);
        const u8 spawn_count = mem.Read_U8(melee_offsets.custom_edit_ui_spawn_count);
        const u32 spawn_x = mem.Read_U32(melee_offsets.custom_edit_ui_spawn_x);
        const u32 spawn_y = mem.Read_U32(melee_offsets.custom_edit_ui_spawn_y);
        AgentFNV1a64UpdateU8(&stage_editor_state_hash, spawn_kind);
        AgentFNV1a64UpdateU8(&stage_editor_state_hash, spawn_index);
        AgentFNV1a64UpdateU8(&stage_editor_state_hash, spawn_count);
        AgentFNV1a64UpdateU32(&stage_editor_state_hash, spawn_x);
        AgentFNV1a64UpdateU32(&stage_editor_state_hash, spawn_y);
        prototype_fields += fmt::format(
            ",\"spawn_offsets_present\":true,\"spawn_kind\":{},\"spawn_index\":{},"
            "\"spawn_count\":{},\"spawn_x\":{},\"spawn_y\":{}",
            spawn_kind, spawn_index, spawn_count,
            JSONFiniteFloat(std::bit_cast<float>(spawn_x), 4),
            JSONFiniteFloat(std::bit_cast<float>(spawn_y), 4));
      }
      const auto gesture_ranges = std::to_array<std::pair<u32, u32>>({
          {melee_offsets.custom_edit_ui_hold_kind, sizeof(u8)},
          {melee_offsets.custom_edit_ui_pin_x, sizeof(u32)},
          {melee_offsets.custom_edit_ui_pin_y, sizeof(u32)},
          {melee_offsets.custom_edit_ui_blast_left, sizeof(u32)},
          {melee_offsets.custom_edit_ui_blast_right, sizeof(u32)},
          {melee_offsets.custom_edit_ui_blast_top, sizeof(u32)},
          {melee_offsets.custom_edit_ui_blast_bottom, sizeof(u32)},
      });
      const bool gesture_offsets_present = std::all_of(
          gesture_ranges.begin(), gesture_ranges.end(),
          [&](const auto& range) { return is_valid_range(range.first, range.second); });
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, gesture_offsets_present);
      if (gesture_offsets_present)
      {
        const u8 hold_kind = mem.Read_U8(melee_offsets.custom_edit_ui_hold_kind);
        AgentFNV1a64UpdateU8(&stage_editor_state_hash, hold_kind);
        const u32 pin_x_bits = mem.Read_U32(melee_offsets.custom_edit_ui_pin_x);
        AgentFNV1a64UpdateU32(&stage_editor_state_hash, pin_x_bits);
        const u32 pin_y_bits = mem.Read_U32(melee_offsets.custom_edit_ui_pin_y);
        AgentFNV1a64UpdateU32(&stage_editor_state_hash, pin_y_bits);
        const u32 blast_left_bits = mem.Read_U32(melee_offsets.custom_edit_ui_blast_left);
        AgentFNV1a64UpdateU32(&stage_editor_state_hash, blast_left_bits);
        const u32 blast_right_bits = mem.Read_U32(melee_offsets.custom_edit_ui_blast_right);
        AgentFNV1a64UpdateU32(&stage_editor_state_hash, blast_right_bits);
        const u32 blast_top_bits = mem.Read_U32(melee_offsets.custom_edit_ui_blast_top);
        AgentFNV1a64UpdateU32(&stage_editor_state_hash, blast_top_bits);
        const u32 blast_bottom_bits = mem.Read_U32(melee_offsets.custom_edit_ui_blast_bottom);
        AgentFNV1a64UpdateU32(&stage_editor_state_hash, blast_bottom_bits);
        prototype_fields += fmt::format(
            ",\"gesture_offsets_present\":true,\"hold_kind\":{},\"pin_x\":{},\"pin_y\":{},\"blast_left\":{},\"blast_right\":{},\"blast_top\":{},\"blast_bottom\":{}",
            hold_kind, JSONFiniteFloat(std::bit_cast<float>(pin_x_bits), 4), JSONFiniteFloat(std::bit_cast<float>(pin_y_bits), 4), JSONFiniteFloat(std::bit_cast<float>(blast_left_bits), 4), JSONFiniteFloat(std::bit_cast<float>(blast_right_bits), 4), JSONFiniteFloat(std::bit_cast<float>(blast_top_bits), 4), JSONFiniteFloat(std::bit_cast<float>(blast_bottom_bits), 4));
      }
      const auto palette_fields = std::to_array<std::pair<u32, std::string_view>>({
          {melee_offsets.custom_meta_palette_load_count, "palette_load_count"},
          {melee_offsets.custom_meta_palette_load_failure_count, "palette_load_failure_count"},
          {melee_offsets.custom_meta_palette_resident_bytes, "palette_resident_bytes"},
          {melee_offsets.custom_meta_palette_peak_resident_bytes, "palette_peak_resident_bytes"},
          {melee_offsets.custom_meta_palette_last_prototype_hash, "palette_last_prototype_hash"},
      });
      const bool palette_offsets_present = std::all_of(
          palette_fields.begin(), palette_fields.end(),
          [&](const auto& field) { return is_valid_range(field.first, sizeof(u32)); });
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, palette_offsets_present);
      prototype_fields += fmt::format(",\"palette_offsets_present\":{}",
                                     palette_offsets_present ? "true" : "false");
      if (palette_offsets_present)
      {
        for (const auto& [address, name] : palette_fields)
        {
          const u32 value = mem.Read_U32(address);
          AgentFNV1a64UpdateU32(&stage_editor_state_hash, value);
          prototype_fields += fmt::format(",\"{}\":{}", name, value);
        }
      }
      for (const auto& [address, name] : std::to_array<std::pair<u32, const char*>>({
          {melee_offsets.custom_edit_ui_catalog_category, "catalog_category"},
          {melee_offsets.custom_edit_ui_catalog_all, "catalog_all"},
          {melee_offsets.custom_edit_ui_catalog_visible_count, "catalog_visible_count"},
          {melee_offsets.custom_edit_ui_favorite_count, "favorite_count"},
      }))
      {
        if (is_valid_range(address, sizeof(u16)))
        {
          const u16 value = mem.Read_U16(address);
          AgentFNV1a64UpdateU16(&stage_editor_state_hash, value);
          prototype_fields += fmt::format(",\"{}\":{}", name, value);
        }
      }
      const auto catalog_ranges = std::to_array<std::pair<u32, u32>>({
          {melee_offsets.custom_edit_ui_catalog_index, sizeof(u16)},
          {melee_offsets.custom_edit_ui_catalog_count, sizeof(u16)},
          {melee_offsets.custom_edit_ui_draft_prototype_hash, sizeof(u32)},
          {melee_offsets.custom_edit_ui_draft_visual_live, sizeof(u8)},
      });
      const bool catalog_offsets_present = std::all_of(
          catalog_ranges.begin(), catalog_ranges.end(),
          [&](const auto& range) { return is_valid_range(range.first, range.second); });
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, catalog_offsets_present);
      prototype_fields += fmt::format(",\"catalog_offsets_present\":{}",
                                     catalog_offsets_present ? "true" : "false");
      if (catalog_offsets_present)
      {
        const u16 catalog_index = mem.Read_U16(melee_offsets.custom_edit_ui_catalog_index);
        AgentFNV1a64UpdateU32(&stage_editor_state_hash, catalog_index);
        prototype_fields += fmt::format(",\"catalog_index\":{}", catalog_index);
        const u16 catalog_count = mem.Read_U16(melee_offsets.custom_edit_ui_catalog_count);
        AgentFNV1a64UpdateU32(&stage_editor_state_hash, catalog_count);
        prototype_fields += fmt::format(",\"catalog_count\":{}", catalog_count);
        const u32 draft_prototype_hash = mem.Read_U32(melee_offsets.custom_edit_ui_draft_prototype_hash);
        AgentFNV1a64UpdateU32(&stage_editor_state_hash, draft_prototype_hash);
        prototype_fields += fmt::format(",\"draft_prototype_hash\":{}", draft_prototype_hash);
        const u8 draft_visual_live = mem.Read_U8(melee_offsets.custom_edit_ui_draft_visual_live);
        AgentFNV1a64UpdateU32(&stage_editor_state_hash, draft_visual_live);
        prototype_fields += fmt::format(",\"draft_visual_live\":{}", draft_visual_live);
      }
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, state);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, edit_mode);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, surface_property);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, static_cast<u8>(controller_port));
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, static_cast<u8>(requested_sss_slot));
      AgentFNV1a64UpdateU16(&stage_editor_state_hash, requested_stage_index);
      AgentFNV1a64UpdateU16(&stage_editor_state_hash, selected_item);
      AgentFNV1a64UpdateU16(&stage_editor_state_hash, item_count);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash, active_stage_id_hash);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash, selected_component_id_hash);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, last_action);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash, static_cast<u32>(card_result));
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, entry_failure);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, normal_overrides_applied);
      AgentFNV1a64UpdateU16(&stage_editor_state_hash, loaded_record_count);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash, selected_x_bits);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash, selected_y_bits);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash, selected_rotation_bits);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash, selected_scale_x_bits);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash, selected_scale_y_bits);
      AgentFNV1a64UpdateU16(&stage_editor_state_hash, selected_material);
      AgentFNV1a64UpdateU16(&stage_editor_state_hash, selected_traction_code);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, selected_drop_through);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, selected_left_ledge);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, selected_right_ledge);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, selected_techable);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, selected_hidden);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, selected_deleted);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, selected_is_clone);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, workspace_active);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, hud_live);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash, overlay_create_count);
      AgentFNV1a64UpdateU16(&stage_editor_state_hash, entry_dwell_ticks);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, entry_source);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, pause_owned);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, music_pause_owned);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, camera_owned);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash,
                          camera_control_active);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash,
                           camera_pan_x_bits);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash,
                           camera_pan_y_bits);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash,
                           camera_distance_bits);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash,
                           camera_reset_count);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, session_retained);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, base_compatibility);
      AgentFNV1a64UpdateU16(&stage_editor_state_hash, active_package_version);
      AgentFNV1a64UpdateString(&stage_editor_state_hash, active_package_sha1);
      AgentFNV1a64UpdateU16(&stage_editor_state_hash, frozen_motion_frame);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash, freeze_acquire_count);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash, resume_count);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash, reentry_count);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash, runtime_fingerprint);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash,
                           reentry_expected_fingerprint);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, reentry_preserved);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash,
                           clone_wrapper_create_count);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash,
                           clone_wrapper_destroy_count);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash,
                           clone_slot_release_count);
      AgentFNV1a64UpdateU16(&stage_editor_state_hash,
                           clone_wrapper_live_count);
      AgentFNV1a64UpdateU16(&stage_editor_state_hash,
                           reset_released_clone_count);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash,
                          clone_teardown_balanced);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash,
                          start_intercepted_this_frame);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash,
                           start_intercept_count);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash,
                           stock_start_pass_through_count);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash,
                           last_start_trigger_before_consume);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash,
                           last_start_trigger_after_consume);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash,
                          base_replace_confirm_pending);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash,
                           base_replacement_count);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash,
                          reset_confirm_pending);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash,
                           stage_reset_count);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, card_state);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, card_operation);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, card_async_done);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, card_mount_active);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash, card_shutdown_requested);
      AgentFNV1a64UpdateU32(&stage_editor_state_hash, static_cast<u32>(card_async_result));
      AgentFNV1a64UpdateU32(&stage_editor_state_hash, static_cast<u32>(card_raw_result));
      AgentFNV1a64UpdateU32(&stage_editor_state_hash, card_watchdog_pump_count);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash,
                          stock_pause_probe_ready ? 1 : 0);
      AgentFNV1a64UpdateU8(&stage_editor_state_hash,
                          static_cast<u8>(stock_pauser));
      AgentFNV1a64UpdateU8(&stage_editor_state_hash,
                          stock_pause_timer);
      if (stage_editor_state_hash != prev_stage_editor_state_hash)
      {
        prev_stage_editor_state_hash = stage_editor_state_hash;
        EmitAgentTelemetry(
            "stage_editor.state", frame,
            fmt::format(
                "{{\"schema\":\"{}\",\"state_hash\":\"{:016x}\","
                "\"offsets_present\":true,\"state\":{},\"controller_port\":{},"
                "\"edit_mode\":{},\"surface_property\":{},"
                "\"requested_sss_slot\":{},\"requested_stage_index\":{},"
                "\"selected_item\":{},\"item_count\":{},"
                "\"active_stage_id_hash\":{},\"selected_component_id_hash\":{},"
                "\"last_action\":{},\"card_result\":{},\"entry_failure\":{},"
                "\"normal_overrides_applied\":{},\"loaded_record_count\":{},"
                "\"selected_x\":{:.4f},\"selected_y\":{:.4f},"
                "\"selected_rotation\":{:.4f},"
                "\"selected_scale_x\":{:.4f},\"selected_scale_y\":{:.4f},"
                "\"selected_material\":{},\"selected_traction_code\":{},"
                "\"selected_drop_through\":{},\"selected_left_ledge\":{},"
                "\"selected_right_ledge\":{},\"selected_techable\":{},"
                "\"selected_hidden\":{},\"selected_deleted\":{},"
                "\"selected_is_clone\":{},\"workspace_active\":{},"
                "\"hud_live\":{},\"overlay_create_count\":{},"
                "\"entry_dwell_ticks\":{},\"entry_source\":{},"
                "\"pause_owned\":{},\"music_pause_owned\":{},"
                "\"camera_owned\":{},\"camera_control_active\":{},"
                "\"camera_pan_x\":{:.4f},\"camera_pan_y\":{:.4f},"
                "\"camera_distance\":{:.4f},\"camera_reset_count\":{},"
                "\"session_retained\":{},"
                "\"base_compatibility\":{},\"active_package_version\":{},"
                "\"active_package_sha1\":\"{}\","
                "\"frozen_motion_frame\":{},\"freeze_acquire_count\":{},"
                "\"resume_count\":{},\"reentry_count\":{},"
                "\"runtime_fingerprint\":\"0x{:08x}\","
                "\"reentry_expected_fingerprint\":\"0x{:08x}\","
                "\"reentry_preserved\":{},"
                "\"clone_wrapper_create_count\":{},"
                "\"clone_wrapper_destroy_count\":{},"
                "\"clone_slot_release_count\":{},"
                "\"clone_wrapper_live_count\":{},"
                "\"reset_released_clone_count\":{},"
                "\"clone_teardown_balanced\":{},"
                "\"start_intercepted_this_frame\":{},"
                "\"start_intercept_count\":{},"
                "\"stock_start_pass_through_count\":{},"
                "\"last_start_trigger_before_consume\":\"0x{:08x}\","
                "\"last_start_trigger_after_consume\":\"0x{:08x}\","
                "\"base_replace_confirm_pending\":{},"
                "\"base_replacement_count\":{},"
                "\"reset_confirm_pending\":{},"
                "\"stage_reset_count\":{},"
                "\"card_state\":{},\"card_operation\":{},"
                "\"card_async_done\":{},\"card_mount_active\":{},"
                "\"card_shutdown_requested\":{},"
                "\"card_async_result\":{},\"card_raw_result\":{},"
                "\"card_watchdog_pump_count\":{},"
                "\"stock_pause_probe_ready\":{},"
                "\"stock_pauser\":{},\"stock_pause_timer\":{}{}}}",
                kStageEditorStateSchema, stage_editor_state_hash, state, controller_port, edit_mode,
                surface_property, requested_sss_slot, requested_stage_index, selected_item,
                item_count, active_stage_id_hash, selected_component_id_hash, last_action,
                card_result, entry_failure, normal_overrides_applied, loaded_record_count,
                selected_x, selected_y, selected_rotation, selected_scale_x, selected_scale_y,
                selected_material, selected_traction_code, selected_drop_through,
                selected_left_ledge, selected_right_ledge, selected_techable, selected_hidden,
                selected_deleted, selected_is_clone, workspace_active, hud_live,
                overlay_create_count, entry_dwell_ticks, entry_source, pause_owned,
                music_pause_owned, camera_owned, camera_control_active,
                camera_pan_x, camera_pan_y, camera_distance,
                camera_reset_count, session_retained, base_compatibility,
                active_package_version, active_package_sha1,
                frozen_motion_frame, freeze_acquire_count, resume_count, reentry_count,
                runtime_fingerprint, reentry_expected_fingerprint, reentry_preserved,
                clone_wrapper_create_count, clone_wrapper_destroy_count, clone_slot_release_count,
                clone_wrapper_live_count, reset_released_clone_count, clone_teardown_balanced,
                start_intercepted_this_frame, start_intercept_count, stock_start_pass_through_count,
                last_start_trigger_before_consume, last_start_trigger_after_consume,
                base_replace_confirm_pending, base_replacement_count, reset_confirm_pending,
                stage_reset_count, card_state, card_operation,
                card_async_done, card_mount_active, card_shutdown_requested, card_async_result,
                card_raw_result, card_watchdog_pump_count, stock_pause_probe_ready, stock_pauser,
                stock_pause_timer, prototype_fields));
      }
    }
    if (melee_offsets.gm_main_lib_state != 0 &&
        is_valid_range(melee_offsets.gm_main_lib_state, sizeof(u32)) &&
        (main_menu_ready || css_ready || sss_ready || curr_major == 0x02))
    {
      static constexpr u32 kRumbleSettingsOffset = 0x1CC0;
      static constexpr u32 kRandomStageMaskOffset = 0x1CC8;
      const u32 gm_main_lib_state_addr = mem.Read_U32(melee_offsets.gm_main_lib_state);
      const u32 rumble_settings_addr = gm_main_lib_state_addr + kRumbleSettingsOffset;
      if (is_valid_range(rumble_settings_addr, 4))
      {
        const u8 rumble_0 = mem.Read_U8(rumble_settings_addr + 0);
        const u8 rumble_1 = mem.Read_U8(rumble_settings_addr + 1);
        const u8 rumble_2 = mem.Read_U8(rumble_settings_addr + 2);
        const u8 rumble_3 = mem.Read_U8(rumble_settings_addr + 3);
        const u32 rumble_settings_word = (static_cast<u32>(rumble_0) << 24) |
                                         (static_cast<u32>(rumble_1) << 16) |
                                         (static_cast<u32>(rumble_2) << 8) |
                                         static_cast<u32>(rumble_3);
        const u32 disable_rumble_flag =
            melee_offsets.custom_stage_disable_rumble != 0 ?
                mem.Read_U8(melee_offsets.custom_stage_disable_rumble) :
                0xFFFFFFFF;
        if (!prev_rumble_settings_word || *prev_rumble_settings_word != rumble_settings_word)
        {
          EmitAgentTelemetry(
              "rumble.state", frame,
              fmt::format(
                  "{{\"major\":{},\"minor\":{},\"scene_key\":{},\"main_menu_ready\":{},"
                  "\"css_ready\":{},\"sss_ready\":{},\"pointer_address\":\"0x{:08x}\","
                  "\"state_address\":\"0x{:08x}\",\"address\":\"0x{:08x}\","
                  "\"disable_rumble_flag\":{},\"settings\":[{},{},{},{}]}}",
                  curr_major, curr_minor, json_string_or_null(curr_scene_key),
                  main_menu_ready ? "true" : "false", css_ready ? "true" : "false",
                  sss_ready ? "true" : "false", melee_offsets.gm_main_lib_state,
                  gm_main_lib_state_addr, rumble_settings_addr, disable_rumble_flag, rumble_0,
                  rumble_1, rumble_2, rumble_3));
          prev_rumble_settings_word = rumble_settings_word;
        }
      }

      const u32 random_stage_mask_addr = gm_main_lib_state_addr + kRandomStageMaskOffset;
      if (is_valid_range(random_stage_mask_addr, sizeof(u32)))
      {
        const u32 random_stage_mask = mem.Read_U32(random_stage_mask_addr);
        if (!prev_random_stage_mask || *prev_random_stage_mask != random_stage_mask)
        {
          std::string enabled_slots = "[";
          std::string disabled_slots = "[";
          bool first_enabled = true;
          bool first_disabled = true;
          constexpr u32 kRandomStageSlotCount = 29;
          if (melee_offsets.stage_select_table != 0 &&
              melee_offsets.custom_stage_sss_visible_by_slot != 0)
          {
            for (u32 slot = 0; slot < kRandomStageSlotCount; ++slot)
            {
              if (mem.Read_U8(melee_offsets.custom_stage_sss_visible_by_slot + slot) == 0)
                continue;
              const u8 random_bit =
                  mem.Read_U8(melee_offsets.stage_select_table + slot * 0x1C + 0x0A);
              if (random_bit >= 32)
                continue;
              std::string& slots = (random_stage_mask & (1U << random_bit)) != 0 ?
                                       enabled_slots :
                                       disabled_slots;
              bool& first = (random_stage_mask & (1U << random_bit)) != 0 ?
                                first_enabled :
                                first_disabled;
              if (!first)
                slots += ",";
              slots += fmt::format("{}", slot);
              first = false;
            }
          }
          enabled_slots += "]";
          disabled_slots += "]";
          EmitAgentTelemetry(
              "random_stage.mask", frame,
              fmt::format(
                  "{{\"major\":{},\"minor\":{},\"scene_key\":{},"
                  "\"state_address\":\"0x{:08x}\",\"mask\":{},"
                  "\"mask_hex\":\"0x{:08x}\",\"enabled_sss_slots\":{},"
                  "\"disabled_sss_slots\":{}}}",
                  curr_major, curr_minor, json_string_or_null(curr_scene_key),
                  random_stage_mask_addr, random_stage_mask, random_stage_mask,
                  enabled_slots, disabled_slots));
          prev_random_stage_mask = random_stage_mask;
        }
      }

      if (melee_offsets.custom_stage_random_selection_count != 0 &&
          melee_offsets.custom_stage_random_last_selected_slot != 0 &&
          melee_offsets.custom_stage_random_last_had_enabled_slot != 0 &&
          melee_offsets.custom_stage_random_last_mask != 0)
      {
        const u32 selection_count =
            mem.Read_U32(melee_offsets.custom_stage_random_selection_count);
        if (!prev_random_stage_selection_count ||
            *prev_random_stage_selection_count != selection_count)
        {
          const s8 selected_slot = static_cast<s8>(
              mem.Read_U8(melee_offsets.custom_stage_random_last_selected_slot));
          const u8 had_enabled_slot =
              mem.Read_U8(melee_offsets.custom_stage_random_last_had_enabled_slot);
          const u32 selection_mask =
              mem.Read_U32(melee_offsets.custom_stage_random_last_mask);
          EmitAgentTelemetry(
              "random_stage.selection", frame,
              fmt::format(
                  "{{\"major\":{},\"minor\":{},\"scene_key\":{},"
                  "\"selection_count\":{},\"selected_sss_slot\":{},"
                  "\"had_enabled_slot\":{},\"mask\":{},"
                  "\"mask_hex\":\"0x{:08x}\"}}",
                  curr_major, curr_minor, json_string_or_null(curr_scene_key),
                  selection_count, selected_slot, had_enabled_slot,
                  selection_mask, selection_mask));
          prev_random_stage_selection_count = selection_count;
        }
      }
    }
    static constexpr std::string_view kCustomStageMetadataSchema =
        "melee.stage_select.custom_metadata/v1";
    static constexpr std::string_view kCustomStageMetadataHashAlgorithm =
        "fnv1a64-custom-sss-metadata-v1";
    const u32 kCustomStageSlotCount = sss_catalog_grid ? sss_logical_slots_per_page : 30;
    const u32 kCustomStagePackageSlotCount = sss_logical_slots_per_page;
    static constexpr u32 kCustomStageDatPathBytes = 32;
    static constexpr u32 kCustomStageMenuNameBytes = 24;
    static constexpr u32 kCustomStageMenuIconBytes = 10;
    static constexpr u32 kCustomStageThumbnailBytes = 64 * 56 / 2;
    const bool custom_stage_metadata_offsets_present =
        melee_offsets.stage_select_table != 0 &&
        melee_offsets.custom_stage_sss_visible_by_slot != 0 &&
        melee_offsets.custom_stage_dat_path_by_sss_slot != 0 &&
        melee_offsets.custom_stage_sss_name_by_slot != 0 &&
        melee_offsets.custom_stage_sss_icon_by_slot != 0 &&
        melee_offsets.custom_stage_sss_icon_color_by_slot != 0 &&
        melee_offsets.custom_stage_sss_icon_style_by_slot != 0 &&
        melee_offsets.custom_stage_sss_thumbnail_present_by_slot != 0 &&
        melee_offsets.custom_stage_sss_thumbnail_cmpr_by_slot != 0;
    const bool custom_stage_slot_geometry_available =
        custom_stage_metadata_offsets_present &&
        (sss_catalog_grid ? melee_offsets.custom_stage_sss_grid_world_center != 0 :
         mem.Read_U32(melee_offsets.stage_select_table) != 0);
    const bool custom_stage_metadata_available =
        sss_ready && sss_menu_key != nullptr && custom_stage_visibility_sentinel != 0xFF &&
        custom_stage_slot_geometry_available;
    const auto custom_stage_display_index_for_slot = [&](u8 slot) -> u32 {
      return sss_display_for_slot(slot);
    };
    const auto custom_stage_package_entry_for_slot = [&](u8 slot) -> u32 {
      return sss_asset_for_slot(slot);
    };
    const auto sss_name_for_slot = [&](u8 slot) -> std::optional<std::string> {
      auto name = read_c_string(melee_offsets.custom_stage_sss_name_by_slot +
          sss_display_for_slot(slot) * kCustomStageMenuNameBytes, kCustomStageMenuNameBytes);
      if (!name || !sss_catalog_available || !sss_slot_has_asset(slot) ||
          melee_offsets.custom_stage_sss_asset_stage_id == 0) return name;
      const u32 base_id = mem.Read_U32(melee_offsets.custom_stage_sss_asset_stage_id + sss_asset_for_slot(slot) * 4);
      const u32 logical_id = mem.Read_U32(melee_offsets.custom_stage_sss_catalog_id + sss_logical_index(slot) * 4);
      if (base_id != 0 && logical_id != base_id)
        return fmt::format("{} Copy {}", name->substr(0, 23), logical_id);
      return name;
    };
    const auto read_stage_select_load_id_for_slot = [&](u8 slot) -> std::optional<u8> {
      if (slot >= kCustomStagePackageSlotCount)
        return std::nullopt;
      if (melee_offsets.custom_stage_load_id_by_package_entry != 0)
      {
        return mem.Read_U8(melee_offsets.custom_stage_load_id_by_package_entry +
                           custom_stage_package_entry_for_slot(slot));
      }
      if (sss_catalog_grid || slot >= kCustomStagePackageSlotsPerPage)
        return std::nullopt;
      return mem.Read_U8(melee_offsets.stage_select_table + static_cast<u32>(slot) * 0x1C + 0x0B);
    };
    const auto read_custom_runtime_stage_id_for_slot =
        [&](u8 slot, const std::optional<u8>& load_id) -> std::optional<u8> {
      if (slot < kCustomStagePackageSlotCount &&
          melee_offsets.custom_stage_base_override_by_sss_slot != 0)
      {
        const u8 runtime_override =
            mem.Read_U8(melee_offsets.custom_stage_base_override_by_sss_slot +
                        custom_stage_package_entry_for_slot(slot));
        if (runtime_override != 0)
          return runtime_override;
      }
      if (slot < kCustomStagePackageSlotCount &&
          melee_offsets.custom_stage_physical_override_by_sss_slot != 0)
      {
        const u8 physical_override =
            mem.Read_U8(melee_offsets.custom_stage_physical_override_by_sss_slot +
                        custom_stage_package_entry_for_slot(slot));
        if (physical_override != 0)
          return physical_override;
      }
      if (!load_id)
        return std::nullopt;
      constexpr u8 kCustomStageOverrideCount = 60;
      if (*load_id < kCustomStageOverrideCount &&
          melee_offsets.custom_stage_base_override_by_load_id != 0)
      {
        const u8 runtime_override =
            mem.Read_U8(melee_offsets.custom_stage_base_override_by_load_id + *load_id);
        if (runtime_override != 0)
          return runtime_override;
      }
      if (*load_id < kCustomStageOverrideCount &&
          melee_offsets.custom_stage_physical_override_by_load_id != 0)
      {
        const u8 physical_override =
            mem.Read_U8(melee_offsets.custom_stage_physical_override_by_load_id + *load_id);
        if (physical_override != 0)
          return physical_override;
      }
      return StageSelectLoadIDToInternalStageID(*load_id);
    };
    const auto read_custom_physical_stage_id_for_slot =
        [&](u8 slot, const std::optional<u8>& load_id) -> std::optional<u8> {
      if (slot < kCustomStagePackageSlotCount &&
          melee_offsets.custom_stage_physical_override_by_sss_slot != 0)
      {
        const u8 physical_override =
            mem.Read_U8(melee_offsets.custom_stage_physical_override_by_sss_slot +
                        custom_stage_package_entry_for_slot(slot));
        if (physical_override != 0)
          return physical_override;
      }
      if (load_id && *load_id < 60 && melee_offsets.custom_stage_physical_override_by_load_id != 0)
      {
        const u8 physical_override =
            mem.Read_U8(melee_offsets.custom_stage_physical_override_by_load_id + *load_id);
        if (physical_override != 0)
          return physical_override;
      }
      return load_id ? StageSelectLoadIDToInternalStageID(*load_id) : std::nullopt;
    };
    const auto read_custom_meta_stage_index_for_slot = [&](u8 slot) -> std::optional<u16> {
      if (slot >= kCustomStagePackageSlotCount ||
          melee_offsets.custom_stage_meta_stage_index_by_sss_slot == 0)
      {
        return std::nullopt;
      }
      const u16 meta_stage_index = mem.Read_U16(
          melee_offsets.custom_stage_meta_stage_index_by_sss_slot +
          custom_stage_package_entry_for_slot(slot) * 2);
      if (meta_stage_index == 0xFFFF)
        return std::nullopt;
      return meta_stage_index;
    };
    const auto read_thumbnail_sha1_for_slot = [&](u8 slot) -> std::optional<std::string> {
      const u32 address = melee_offsets.custom_stage_sss_thumbnail_cmpr_by_slot +
                          custom_stage_display_index_for_slot(slot) *
                              kCustomStageThumbnailBytes;
      if (!is_valid_range(address, kCustomStageThumbnailBytes))
        return std::nullopt;
      std::array<u8, kCustomStageThumbnailBytes> bytes{};
      for (u32 offset = 0; offset < kCustomStageThumbnailBytes; ++offset)
        bytes[offset] = mem.Read_U8(address + offset);
      std::string digest = Common::SHA1::DigestToString(Common::SHA1::CalculateDigest(bytes));
      std::transform(digest.begin(), digest.end(), digest.begin(), [](unsigned char ch) {
        return static_cast<char>(std::tolower(ch));
      });
      return digest;
    };
    u64 custom_stage_metadata_hash = 0;
    if (custom_stage_metadata_available)
    {
      custom_stage_metadata_hash = kAgentFNV1a64Offset;
      AgentFNV1a64UpdateString(&custom_stage_metadata_hash, kCustomStageMetadataSchema);
      AgentFNV1a64UpdateString(&custom_stage_metadata_hash, kCustomStageMetadataHashAlgorithm);
      AgentFNV1a64UpdateU8(&custom_stage_metadata_hash, custom_stage_sss_page_count);
      AgentFNV1a64UpdateU8(&custom_stage_metadata_hash, custom_stage_sss_current_page);
      AgentFNV1a64UpdateU8(&custom_stage_metadata_hash, custom_stage_visible_slot_count);
      for (u8 custom_slot_index = 0; custom_slot_index < kCustomStagePackageSlotCount;
           ++custom_slot_index)
      {
        if (sss_catalog_available && !sss_slot_has_asset(custom_slot_index))
          continue;
        const u32 display_index = custom_stage_display_index_for_slot(custom_slot_index);
        const u32 package_entry = custom_stage_package_entry_for_slot(custom_slot_index);
        const u8 visibility = sss_visibility_for_slot(custom_slot_index);
        const std::optional<u8> load_id = read_stage_select_load_id_for_slot(custom_slot_index);
        const std::optional<u8> runtime_stage_id =
            read_custom_runtime_stage_id_for_slot(custom_slot_index, load_id);
        const std::optional<u8> physical_stage_id =
            read_custom_physical_stage_id_for_slot(custom_slot_index, load_id);
        const std::optional<u16> meta_stage_index =
            read_custom_meta_stage_index_for_slot(custom_slot_index);
        const std::optional<std::string> dat_path = read_c_string(
            melee_offsets.custom_stage_dat_path_by_sss_slot +
                package_entry * kCustomStageDatPathBytes,
            kCustomStageDatPathBytes);
        const std::optional<std::string> menu_name = sss_name_for_slot(custom_slot_index);
        const std::optional<std::string> menu_icon = read_c_string(
            melee_offsets.custom_stage_sss_icon_by_slot +
                display_index * kCustomStageMenuIconBytes,
            kCustomStageMenuIconBytes);
        AgentFNV1a64UpdateU8(&custom_stage_metadata_hash, visibility);
        AgentFNV1a64UpdateU8(&custom_stage_metadata_hash, load_id.value_or(0xFF));
        AgentFNV1a64UpdateU8(&custom_stage_metadata_hash, runtime_stage_id.value_or(0xFF));
        AgentFNV1a64UpdateU8(&custom_stage_metadata_hash, physical_stage_id.value_or(0xFF));
        AgentFNV1a64UpdateU16(&custom_stage_metadata_hash, meta_stage_index.value_or(0xFFFF));
        AgentFNV1a64UpdateString(&custom_stage_metadata_hash, dat_path.value_or(""));
        AgentFNV1a64UpdateString(&custom_stage_metadata_hash, menu_name.value_or(""));
        AgentFNV1a64UpdateString(&custom_stage_metadata_hash, menu_icon.value_or(""));
        for (u32 color_offset = 0; color_offset < 4; ++color_offset)
        {
          AgentFNV1a64UpdateU8(
              &custom_stage_metadata_hash,
              mem.Read_U8(melee_offsets.custom_stage_sss_icon_color_by_slot +
                          display_index * 4 + color_offset));
        }
        AgentFNV1a64UpdateU8(
            &custom_stage_metadata_hash,
            mem.Read_U8(melee_offsets.custom_stage_sss_icon_style_by_slot + display_index));
        const u8 thumbnail_present_raw =
            mem.Read_U8(melee_offsets.custom_stage_sss_thumbnail_present_by_slot +
                        display_index);
        AgentFNV1a64UpdateU8(&custom_stage_metadata_hash, thumbnail_present_raw);
        if (thumbnail_present_raw != 0)
        {
          const std::optional<std::string> thumbnail_sha1 =
              read_thumbnail_sha1_for_slot(custom_slot_index);
          AgentFNV1a64UpdateString(&custom_stage_metadata_hash, thumbnail_sha1.value_or(""));
        }
      }
    }
    const auto sss_world_center_addresses = [&](u8 slot) -> std::array<u32, 2> {
      if (sss_catalog_available)
      {
        if (melee_offsets.custom_stage_sss_grid_world_center != 0 &&
            slot < sss_logical_slots_per_page)
        {
          const u32 address = melee_offsets.custom_stage_sss_grid_world_center + slot * 8;
          if (is_valid_range(address, 8)) return {address, address + 4};
        }
        // None of the hidden legacy JObjs describe catalog stage tiles.
        return {0, 0};
      }
      if (slot >= kCustomStageDisplaySlotsPerPage) return {0, 0};
      const u32 jobj = mem.Read_U32(melee_offsets.stage_select_table + slot * 0x1C);
      if (jobj != 0 && is_valid_range(jobj + 0x50, 0x14)) return {jobj + 0x50, jobj + 0x60};
      return {0, 0};
    };
    const auto build_custom_stage_metadata_slots_json = [&]() -> std::string {
      std::string slots = "[";
      bool first = true;
      for (u8 custom_slot_index = 0; custom_slot_index < kCustomStagePackageSlotCount;
           ++custom_slot_index)
      {
        const u32 display_index = custom_stage_display_index_for_slot(custom_slot_index);
        const u32 package_entry = custom_stage_package_entry_for_slot(custom_slot_index);
        const u8 visibility = sss_visibility_for_slot(custom_slot_index);
        if (visibility < 2)
          continue;
        const std::optional<u8> load_id = read_stage_select_load_id_for_slot(custom_slot_index);
        const std::optional<u8> runtime_stage_id =
            read_custom_runtime_stage_id_for_slot(custom_slot_index, load_id);
        const std::optional<u8> physical_stage_id =
            read_custom_physical_stage_id_for_slot(custom_slot_index, load_id);
        const std::optional<u16> meta_stage_index =
            read_custom_meta_stage_index_for_slot(custom_slot_index);
        const std::optional<std::string> dat_path = read_c_string(
            melee_offsets.custom_stage_dat_path_by_sss_slot +
                package_entry * kCustomStageDatPathBytes,
            kCustomStageDatPathBytes);
        const std::optional<std::string> menu_name = sss_name_for_slot(custom_slot_index);
        const std::optional<std::string> menu_icon = read_c_string(
            melee_offsets.custom_stage_sss_icon_by_slot +
                display_index * kCustomStageMenuIconBytes,
            kCustomStageMenuIconBytes);
        const u8 color_r = mem.Read_U8(melee_offsets.custom_stage_sss_icon_color_by_slot +
                                       display_index * 4 + 0);
        const u8 color_g = mem.Read_U8(melee_offsets.custom_stage_sss_icon_color_by_slot +
                                       display_index * 4 + 1);
        const u8 color_b = mem.Read_U8(melee_offsets.custom_stage_sss_icon_color_by_slot +
                                       display_index * 4 + 2);
        const u8 color_a = mem.Read_U8(melee_offsets.custom_stage_sss_icon_color_by_slot +
                                       display_index * 4 + 3);
        const u8 style =
            mem.Read_U8(melee_offsets.custom_stage_sss_icon_style_by_slot + display_index);
        const u8 thumbnail_present_raw =
            mem.Read_U8(melee_offsets.custom_stage_sss_thumbnail_present_by_slot +
                        display_index);
        const std::optional<std::string> thumbnail_sha1 =
            thumbnail_present_raw != 0 ? read_thumbnail_sha1_for_slot(custom_slot_index) :
                                         std::nullopt;
        const auto center = sss_world_center_addresses(custom_slot_index);
        const std::string slot_world_x =
            center[0] ? fmt::format("{:.4f}", read_f32(center[0])) : "null";
        const std::string slot_world_y =
            center[1] ? fmt::format("{:.4f}", read_f32(center[1])) : "null";
        if (!first)
          slots += ",";
        first = false;
        slots += fmt::format(
            "{{\"slot_index\":{},\"page_index\":{},\"package_entry\":{},"
            "\"logical_stage_id\":{},"
            "\"display_index\":{},\"visible_raw\":{},\"visible\":true,"
            "\"stage_select_load_id\":{},\"runtime_stage_id\":{},\"physical_stage_id\":{},"
            "\"meta_stage_index\":{},"
            "\"world_x\":{},\"world_y\":{},"
            "\"custom_stage_dat_path\":{},\"menu_name\":{},\"menu_icon\":{},"
            "\"menu_style\":{},\"menu_color\":[{},{},{},{}],"
            "\"thumbnail_present_raw\":{},\"thumbnail_present\":{},"
            "\"thumbnail_sha1\":{}}}",
            custom_slot_index, custom_stage_sss_current_page, package_entry,
            sss_catalog_available ? mem.Read_U32(melee_offsets.custom_stage_sss_catalog_id + sss_logical_index(custom_slot_index) * 4) : 0,
            display_index, visibility, json_u8_or_null(load_id),
            json_u8_or_null(runtime_stage_id), json_u8_or_null(physical_stage_id),
            meta_stage_index ? fmt::format("{}", *meta_stage_index) : std::string("null"),
            slot_world_x, slot_world_y,
            json_optional_string_or_null(dat_path), json_optional_string_or_null(menu_name),
            json_optional_string_or_null(menu_icon), style, color_r, color_g, color_b, color_a,
            thumbnail_present_raw, thumbnail_present_raw != 0 ? "true" : "false",
            json_optional_string_or_null(thumbnail_sha1));
      }
      slots += "]";
      return slots;
    };
    const auto build_custom_stage_layout_json = [&]() -> std::string {
      std::string layout = "[";
      for (u8 slot_index = 0; slot_index < kCustomStageSlotCount; ++slot_index)
      {
        if (slot_index != 0)
          layout += ",";
        const u32 stage_select_entry =
            melee_offsets.stage_select_table + static_cast<u32>(slot_index) * 0x1C;
        const u32 slot_jobj = sss_catalog_grid ? 0 : mem.Read_U32(stage_select_entry);
        const auto center = sss_world_center_addresses(slot_index);
        layout += fmt::format(
            "{{\"slot_index\":{},\"jobj\":{},\"world_x\":{},\"world_y\":{}}}",
            slot_index, !sss_catalog_grid && slot_jobj != 0 ? fmt::format("\"0x{:08x}\"", slot_jobj) : "null",
            center[0] ? fmt::format("{:.4f}", read_f32(center[0])) : "null",
            center[1] ? fmt::format("{:.4f}", read_f32(center[1])) : "null");
      }
      layout += "]";
      return layout;
    };
    const auto minor_scene_table_key = [&](u32 scene_ptr) -> const char* {
      const auto in_range = [](u32 ptr, const AgentSymbolRange& range) {
        return range.size != 0 && ptr >= range.address && ptr < range.address + range.size;
      };
      if (in_range(scene_ptr, melee_offsets.training_minor_scenes))
        return "training_minor_scenes";
      if (in_range(scene_ptr, melee_offsets.boot_minor_scenes))
        return "boot_minor_scenes";
      if (in_range(scene_ptr, melee_offsets.memcard_minor_scenes))
        return "memcard_minor_scenes";
      return nullptr;
    };
    struct MinorSceneInfoCandidate
    {
      u32 variable_address = 0;
      u32 info_ptr = 0;
      std::optional<u8> class_id;
      u32 load_data = 0;
      u32 leave_data = 0;
      u32 scene_ptr = 0;
      std::optional<u8> scene_idx;
      std::optional<u8> scene_preload;
      std::optional<u16> scene_flags;
      u32 prep_ptr = 0;
      u32 decide_ptr = 0;
    };
    const auto read_minor_scene_info_candidate = [&](u32 variable_address) {
      MinorSceneInfoCandidate candidate = {};
      candidate.variable_address = variable_address;
      if (!is_valid_range(variable_address, 4))
        return candidate;
      candidate.info_ptr = mem.Read_U32(variable_address);
      if (is_valid_ptr(candidate.info_ptr))
      {
        candidate.class_id = mem.Read_U8(candidate.info_ptr + 0x00);
        candidate.load_data = mem.Read_U32(candidate.info_ptr + 0x04);
        candidate.leave_data = mem.Read_U32(candidate.info_ptr + 0x08);
        if (candidate.info_ptr >= 0x8000000C)
        {
          candidate.scene_ptr = candidate.info_ptr - 0x0C;
          if (is_valid_ptr(candidate.scene_ptr))
          {
            candidate.scene_idx = mem.Read_U8(candidate.scene_ptr + 0x00);
            candidate.scene_preload = mem.Read_U8(candidate.scene_ptr + 0x01);
            candidate.scene_flags = mem.Read_U16(candidate.scene_ptr + 0x02);
            candidate.prep_ptr = mem.Read_U32(candidate.scene_ptr + 0x04);
            candidate.decide_ptr = mem.Read_U32(candidate.scene_ptr + 0x08);
          }
        }
      }
      return candidate;
    };
    const auto minor_scene_info_candidate_json = [&](const MinorSceneInfoCandidate& candidate) {
      const bool matches_css_data = is_valid_ptr(css_ptr) && candidate.load_data == css_ptr &&
                                    candidate.leave_data == css_ptr;
      const bool matches_sss_data = is_valid_ptr(sss_ptr) && candidate.load_data == sss_ptr &&
                                    candidate.leave_data == sss_ptr;
      const char* scene_table = minor_scene_table_key(candidate.scene_ptr);
      return fmt::format(
          "{{\"variable_address\":\"0x{:08x}\",\"info_ptr\":{},\"class_id\":{},"
          "\"load_data\":{},\"leave_data\":{},\"matches_css_data\":{},"
          "\"matches_sss_data\":{},\"scene_ptr\":{},\"scene_idx\":{},"
          "\"scene_table_key\":{},\"scene_preload\":{},\"scene_flags\":{},"
          "\"prep_ptr\":{},\"decide_ptr\":{}}}",
          candidate.variable_address, json_pointer_or_null(candidate.info_ptr),
          json_u8_or_null(candidate.class_id), json_pointer_or_null(candidate.load_data),
          json_pointer_or_null(candidate.leave_data), matches_css_data ? "true" : "false",
          matches_sss_data ? "true" : "false", json_pointer_or_null(candidate.scene_ptr),
          json_u8_or_null(candidate.scene_idx), json_string_or_null(scene_table),
          json_u8_or_null(candidate.scene_preload),
          candidate.scene_flags ? fmt::format("{}", *candidate.scene_flags) : std::string("null"),
          json_pointer_or_null(candidate.prep_ptr), json_pointer_or_null(candidate.decide_ptr));
    };
    const MinorSceneInfoCandidate legacy_minor_scene_info =
        read_minor_scene_info_candidate(kLegacyMinorSceneInfoPtrAddr);
    const MinorSceneInfoCandidate map_minor_scene_info =
        read_minor_scene_info_candidate(kMapMinorSceneInfoPtrAddr);
    const auto minor_scene_info_key = [&](const MinorSceneInfoCandidate& candidate) -> const char* {
      if (!candidate.scene_idx)
        return nullptr;
      const char* table = minor_scene_table_key(candidate.scene_ptr);
      if (table == nullptr)
        return nullptr;
      if (std::strcmp(table, "training_minor_scenes") == 0)
      {
        switch (*candidate.scene_idx)
        {
        case 0:
          return "training_css_minor";
        case 1:
          return "training_sss_minor";
        case 2:
          return "training_match_minor";
        default:
          return nullptr;
        }
      }
      if (std::strcmp(table, "memcard_minor_scenes") == 0)
        return *candidate.scene_idx == 0 ? "memcard_gate_minor" : nullptr;
      if (std::strcmp(table, "boot_minor_scenes") == 0)
        return *candidate.scene_idx == 0 ? "boot_minor" : nullptr;
      return nullptr;
    };
    const MinorSceneInfoCandidate* active_minor_scene_info =
        is_valid_ptr(legacy_minor_scene_info.info_ptr) ? &legacy_minor_scene_info :
        (is_valid_ptr(map_minor_scene_info.info_ptr) ? &map_minor_scene_info : nullptr);
    const char* active_minor_scene_table_key =
        active_minor_scene_info ? minor_scene_table_key(active_minor_scene_info->scene_ptr) : nullptr;
    const char* active_minor_scene_key =
        active_minor_scene_info ? minor_scene_info_key(*active_minor_scene_info) : nullptr;
    const u32 game_state_data_callback = mem.Read_U32(kGameStateDataCallbackAddr);
    const u32 lbcard_probe_raw = mem.Read_U32(kLbCardGameStateAddr + 0x00);
    const u32 lbcard_change_flag_raw = mem.Read_U32(kLbCardGameStateAddr + 0x04);
    const u32 lbcard_state_raw = mem.Read_U32(kLbCardGameStateAddr + 0x08);
    const u8 lbcard_request_pending_raw = mem.Read_U8(kLbCardGameStateAddr + 0x0C);
    const u32 lbcard_async_state_raw = mem.Read_U32(kLbCardGameStateAddr + 0x10);
    const u32 lbcard_error_latch_raw = mem.Read_U32(kLbCardGameStateAddr + 0x14);
    const bool lbcard_enabled = mem.Read_U8(kLbCardGameStateAddr + 0x18) != 0;
    const u8 lbcard_callback_major_raw =
        (lbcard_state_raw != 0 && lbcard_state_raw != 4) ? 0x29 : 0x2D;
    const char* lbcard_callback_major_key =
        lbcard_callback_major_raw == 0x29 ? "memcard" : "none";
    const char* game_state_data_callback_key =
        game_state_data_callback == melee_offsets.lbcardgame_poll_scene ? "lbcardgame.poll_scene" :
                                                                          nullptr;
    const auto json_float_bits_or_null = [](u32 bits, bool valid) {
      return valid ? JSONFiniteFloat(std::bit_cast<float>(bits), 2) : std::string("null");
    };
    std::string css_ports_json = "[";
    for (size_t port_index = 0; port_index < css_port_character_kind.size(); ++port_index)
    {
      if (port_index != 0)
        css_ports_json += ",";
      css_ports_json += fmt::format(
          "{{\"port\":{},\"slot_type\":{},\"slot_type_key\":{},\"character_kind\":{},"
          "\"character_key\":{},\"character_name\":{},\"color\":{},\"slot\":{},"
          "\"door_state_raw\":{}}}",
          port_index + 1, css_port_slot_type[port_index],
          json_string_or_null(PlayerSlotTypeKey(css_port_slot_type[port_index])),
          static_cast<int>(css_port_character_kind[port_index]),
          json_string_or_null(CharacterKindKey(css_port_character_kind[port_index])),
      json_string_or_null(CharacterKindName(css_port_character_kind[port_index])),
          css_port_color[port_index], css_port_slot[port_index],
          json_u8_or_null(css_door_state[port_index] == 0xFF ? std::nullopt :
                                                         std::optional<u8>(css_door_state[port_index])));
    }
    css_ports_json += "]";
    std::optional<u8> active_hand_port;
    size_t active_hand_count = 0;
    const char* hand_region_key = nullptr;
    bool hand_holding = false;
    const char* hand_target_kind = nullptr;
    std::optional<u8> hand_target_port;
    bool tag_menu_active = false;
    bool tag_menu_open = false;
    std::optional<u8> tag_menu_port;
    const char* tag_menu_state_key = nullptr;
    for (size_t port_index = 0; port_index < css_cursor_ptr.size(); ++port_index)
    {
      const bool cursor_live =
          is_valid_ptr(css_cursor_ptr[port_index]) && css_cursor_state[port_index] != 3;
      if (cursor_live)
      {
        active_hand_count++;
        if (!active_hand_port)
        {
          active_hand_port = static_cast<u8>(port_index + 1);
          hand_region_key = CSSCursorStateKey(css_cursor_state[port_index]);
          hand_holding = css_cursor_state[port_index] == 1;
          if (hand_holding)
          {
            hand_target_kind = CSSCursorGrabKind(css_cursor_grab[port_index]);
            hand_target_port = CSSCursorGrabPort(css_cursor_grab[port_index]);
          }
        }
      }

      const bool tag_active =
          is_valid_ptr(css_tag_data_ptr[port_index]) && css_tag_state[port_index] != 0;
      if (tag_active)
      {
        tag_menu_active = true;
        if (!tag_menu_port)
        {
          tag_menu_port = static_cast<u8>(port_index + 1);
          tag_menu_state_key = CSSTagStateKey(css_tag_state[port_index]);
        }
        if (css_tag_state[port_index] == 3)
          tag_menu_open = true;
      }
    }
    const char* focus_mode_key = nullptr;
    if (tag_menu_open)
      focus_mode_key = "tag_menu";
    else if (tag_menu_active)
      focus_mode_key = "tag_menu_transition";
    else if (active_hand_port)
    {
      if (hand_holding)
      {
        if (hand_target_kind == nullptr)
          focus_mode_key = "holding";
        else if (std::string_view(hand_target_kind) == "door")
          focus_mode_key = "holding_door";
        else if (std::string_view(hand_target_kind) == "cpu_slider")
          focus_mode_key = "holding_cpu_slider";
        else if (std::string_view(hand_target_kind) == "handicap_slider")
          focus_mode_key = "holding_handicap_slider";
        else
          focus_mode_key = "holding";
      }
      else if (hand_region_key)
      {
        focus_mode_key = hand_region_key;
      }
    }
    const bool start_actionable =
        css_ready && scene_pending == 0 && css_transition_request == 0 && css_start_enabled &&
        !tag_menu_active && !hand_holding;
    std::string css_cursors_json = "[";
    for (size_t port_index = 0; port_index < css_cursor_ptr.size(); ++port_index)
    {
      if (port_index != 0)
        css_cursors_json += ",";
      const bool cursor_valid = is_valid_ptr(css_cursor_ptr[port_index]);
      const bool cursor_holding = cursor_valid && css_cursor_state[port_index] == 1;
      const std::optional<u8> cursor_state_raw =
          cursor_valid ? std::optional<u8>(css_cursor_state[port_index]) : std::nullopt;
      const std::optional<u8> cursor_grab_raw =
          cursor_holding ? std::optional<u8>(css_cursor_grab[port_index]) : std::nullopt;
      css_cursors_json += fmt::format(
          "{{\"port\":{},\"cursor_ptr\":{},\"cursor_state_raw\":{},\"cursor_state_key\":{},"
          "\"grab_raw\":{},\"grab_kind\":{},\"grab_port\":{},\"position\":{{\"x\":{},\"y\":{}}}}}",
          port_index + 1, json_pointer_or_null(css_cursor_ptr[port_index]),
          json_u8_or_null(cursor_state_raw),
          json_string_or_null(cursor_valid ? CSSCursorStateKey(css_cursor_state[port_index]) :
                                             nullptr),
          json_u8_or_null(cursor_grab_raw),
          json_string_or_null(cursor_holding ? CSSCursorGrabKind(css_cursor_grab[port_index]) :
                                             nullptr),
          json_u8_or_null(cursor_holding ? CSSCursorGrabPort(css_cursor_grab[port_index]) :
                                         std::nullopt),
          json_float_bits_or_null(css_cursor_x_bits[port_index], cursor_valid),
          json_float_bits_or_null(css_cursor_y_bits[port_index], cursor_valid));
    }
    css_cursors_json += "]";
    std::string css_tag_focus_json = "[";
    for (size_t port_index = 0; port_index < css_tag_data_ptr.size(); ++port_index)
    {
      if (port_index != 0)
        css_tag_focus_json += ",";
      const bool tag_valid = is_valid_ptr(css_tag_data_ptr[port_index]);
      const std::optional<u8> tag_state_raw =
          tag_valid ? std::optional<u8>(css_tag_state[port_index]) : std::nullopt;
      css_tag_focus_json += fmt::format(
          "{{\"port\":{},\"tag_data_ptr\":{},\"tag_state_raw\":{},\"tag_state_key\":{}}}",
          port_index + 1, json_pointer_or_null(css_tag_data_ptr[port_index]),
          json_u8_or_null(tag_state_raw),
          json_string_or_null(tag_valid ? CSSTagStateKey(css_tag_state[port_index]) : nullptr));
    }
    css_tag_focus_json += "]";

    for (const std::string& batch_path : ListAgentControlJSONFiles("inputs.d"))
    {
      const std::optional<ScriptedInputBatch> batch = LoadScriptedInputBatch(batch_path);
      File::Delete(batch_path, File::IfAbsentBehavior::NoConsoleWarning);
      if (!batch)
        continue;
      if (batch->trigger.type == ScriptedInputTrigger::Type::Frame)
        ResolveScriptedInputBatch(*batch, frame, batch->trigger.frame);
      else
        pending_input_batches.push_back(*batch);
    }

    if (const auto inputs_path = FindAgentControlFile("/tmp/dolphin_inputs.json", "inputs.json"))
    {
      std::vector<Pad::FrameInputEntry> queue = ParseLegacyFrameInputEntries(*inputs_path);
      File::Delete(*inputs_path);
      if (!queue.empty())
      {
        std::array<size_t, 4> entries_per_pad{};
        for (const auto& entry : queue)
        {
          if (entry.pad < entries_per_pad.size())
            ++entries_per_pad[entry.pad];
        }
        for (Pad::FrameInputEntry& entry : queue)
          entry.sequence = s_agent_input_sequence.fetch_add(1, std::memory_order_relaxed) + 1;
        Pad::LoadFrameInputQueue(std::move(queue));
        EmitAgentTelemetry(
            "input.script.loaded", frame,
            fmt::format(
                "{{\"path\":\"{}\",\"entries\":{{\"p1\":{},\"p2\":{},\"p3\":{},\"p4\":{}}}}}",
                EscapeJSONString(*inputs_path), entries_per_pad[0], entries_per_pad[1],
                entries_per_pad[2], entries_per_pad[3]));
      }
    }

    std::vector<AgentRuntimeEvent> runtime_events;

    if (main_menu_changed)
    {
      WARN_LOG_FMT(BOOT,
                   "[F{:>5}] MAIN_MENU: src={} addr={:08x} menu={} prev={} hovered={}({}) "
                   "confirmed={}({}) entering={} pending={} buttons={:016x} "
                   "score={} legacy_score={} map_score={}",
                   frame,
                   active_main_menu_flow->source_key ? active_main_menu_flow->source_key : "--",
                   active_main_menu_flow->base_address,
                   main_menu_key ? main_menu_key : "--",
                   main_menu_prev_key ? main_menu_prev_key : "--",
                   active_main_menu_flow->hovered_selection,
                   main_menu_hovered_selection_key ? main_menu_hovered_selection_key : "--",
                   active_main_menu_flow->confirmed_selection,
                   main_menu_confirmed_selection_key ? main_menu_confirmed_selection_key : "--",
                   active_main_menu_flow->entering_menu, scene_pending,
                   active_main_menu_flow->buttons, active_main_menu_flow->score,
                   legacy_main_menu_flow.score, map_main_menu_flow.score);
      EmitAgentTelemetry(
          "main_menu.state", frame,
          fmt::format(
              "{{\"scene_key\":{},\"menu_key\":{},\"major\":{},\"minor\":{},"
              "\"source_candidate_key\":{},\"source_address\":\"0x{:08x}\","
              "\"candidate_score\":{},\"legacy_candidate_score\":{},"
              "\"map_candidate_score\":{},\"ready\":{},\"scene_pending\":{},"
              "\"transition_state\":\"{}\",\"menu_kind\":{},\"menu_kind_key\":{},"
              "\"prev_menu\":{},\"prev_menu_key\":{},\"hovered_selection\":{},"
              "\"hovered_selection_key\":{},\"confirmed_selection\":{},"
              "\"confirmed_selection_key\":{},\"buttons_raw\":\"0x{:016x}\","
              "\"x10_raw\":{},\"entering_menu\":{},\"light_lerp_frames\":{},"
              "\"light_color_ptr\":{},\"custom_settings_menu_open\":{},"
              "\"retro_melee_enabled\":{},\"randomized_stage_music_enabled\":{}}}",
              json_string_or_null(curr_scene_key), json_string_or_null(main_menu_key), curr_major,
              curr_minor, json_string_or_null(active_main_menu_flow->source_key),
              active_main_menu_flow->base_address, active_main_menu_flow->score,
              legacy_main_menu_flow.score, map_main_menu_flow.score,
              main_menu_ready ? "true" : "false", scene_pending,
              EscapeJSONString(main_menu_transition_state), active_main_menu_flow->cur_menu,
              json_string_or_null(main_menu_kind_key), active_main_menu_flow->prev_menu,
              json_string_or_null(main_menu_prev_key),
              active_main_menu_flow->hovered_selection,
              json_string_or_null(main_menu_hovered_selection_key),
              active_main_menu_flow->confirmed_selection,
              json_string_or_null(main_menu_confirmed_selection_key),
              active_main_menu_flow->buttons, active_main_menu_flow->x10,
              active_main_menu_flow->entering_menu,
              active_main_menu_flow->light_lerp_frames,
              json_pointer_or_null(active_main_menu_flow->light_color_ptr),
              custom_settings_menu_open != 0 ? "true" : "false",
              retro_melee_enabled != 0 ? "true" : "false",
              randomized_stage_music_enabled != 0 ? "true" : "false"));
      AgentRuntimeEvent event = {};
      event.kind = "main_menu.state";
      if (curr_scene_key)
        event.scene_key = curr_scene_key;
      if (main_menu_key)
        event.menu_key = main_menu_key;
      event.major = curr_major;
      event.minor = curr_minor;
      event.ready = main_menu_ready;
      runtime_events.push_back(event);
    }

    for (const std::string& screenshot_path : g_frame_dumper->TakeCompletedScreenshots())
    {
      EmitAgentTelemetry("screenshot.saved", frame,
                         fmt::format("{{\"path\":\"{}\"}}", EscapeJSONString(screenshot_path)));
    }

    const bool stage_identity_latched =
        latched_match_stage_select_load_id.has_value() && latched_match_internal_stage_id.has_value();
    const bool inferred_custom_training_match =
        custom_stage_visibility_sentinel != 0xFF && stage_identity_latched &&
        resolved_fighter_count > 0 && (resolver_in_training_match || (!css_ready && !sss_ready));
    const char* effective_match_scene_key =
        is_match_scene ? curr_scene_key : (inferred_custom_training_match ? "training_match" : nullptr);
    const u8 effective_match_major = is_match_scene ? curr_major : 0x1C;
    const u8 effective_match_minor = is_match_scene ? curr_minor : 0x02;
    if (effective_match_scene_key != nullptr && scene_pending == 0)
    {
      if (active_match_scene_key != effective_match_scene_key)
      {
        active_match_scene_key = effective_match_scene_key;
        match_start_frame = frame;
      }

      const u32 match_local_frame = frame - match_start_frame;
      const char* match_stage_key = latched_match_internal_stage_id ?
                                        InternalStageIDKey(*latched_match_internal_stage_id) :
                                        nullptr;
      const char* match_stage_name = latched_match_internal_stage_id ?
                                         InternalStageIDName(*latched_match_internal_stage_id) :
                                         nullptr;
      static constexpr u32 kPersistentItemFrequencyOffset = 0x1CB0;
      static constexpr u32 kPersistentItemMaskOffset = 0x1CB8;
      static constexpr u32 kActiveMatchItemFrequencyOffset = 0x24D3;
      static constexpr u32 kActiveMatchItemMaskOffset = 0x24E8;
      static constexpr u64 kActiveMatchItemBitsMask = 0x00000007FFFFFFF0ULL;
      static constexpr u64 kNormalAllOffMatchItemMask = ~kActiveMatchItemBitsMask;
      if (match_local_frame % 60 == 0 && melee_offsets.gm_main_lib_state != 0 &&
          is_valid_range(melee_offsets.gm_main_lib_state, sizeof(u32)))
      {
        const u32 gm_main_lib_state_addr = mem.Read_U32(melee_offsets.gm_main_lib_state);
        const u32 persistent_item_frequency_addr =
            gm_main_lib_state_addr + kPersistentItemFrequencyOffset;
        const u32 persistent_item_mask_addr = gm_main_lib_state_addr + kPersistentItemMaskOffset;
        const u32 active_match_item_frequency_addr =
            melee_offsets.match_state + kActiveMatchItemFrequencyOffset;
        const u32 active_match_item_mask_addr =
            melee_offsets.match_state + kActiveMatchItemMaskOffset;
        if (is_valid_range(persistent_item_frequency_addr, sizeof(u8)) &&
            is_valid_range(persistent_item_mask_addr, sizeof(u64)) &&
            is_valid_range(active_match_item_frequency_addr, sizeof(u8)) &&
            is_valid_range(active_match_item_mask_addr, sizeof(u64)))
        {
          const std::optional<u8> disable_items_patch_flag =
              melee_offsets.custom_stage_disable_items != 0 &&
                      is_valid_range(melee_offsets.custom_stage_disable_items, sizeof(u8)) ?
                  std::make_optional(mem.Read_U8(melee_offsets.custom_stage_disable_items)) :
                  std::nullopt;
          const u8 persistent_item_frequency = mem.Read_U8(persistent_item_frequency_addr);
          const u64 persistent_item_mask = mem.Read_U64(persistent_item_mask_addr);
          const u8 active_match_item_frequency = mem.Read_U8(active_match_item_frequency_addr);
          const u64 active_match_item_mask = mem.Read_U64(active_match_item_mask_addr);
          const bool patch_requested = disable_items_patch_flag == 1;
          const bool persistent_items_disabled =
              persistent_item_frequency == 0xFF && persistent_item_mask == 0;
          const bool active_match_mapped_bits_clear =
              (active_match_item_mask & kActiveMatchItemBitsMask) == 0;
          const bool active_match_mask_matches_all_off =
              active_match_item_mask == kNormalAllOffMatchItemMask;
          const bool active_match_items_disabled =
              active_match_item_frequency == 0xFF && active_match_mask_matches_all_off;
          const bool no_items_active =
              patch_requested && persistent_items_disabled && active_match_items_disabled;
          EmitAgentTelemetry(
              "item_settings.state", frame,
              fmt::format(
                  "{{\"schema\":\"melee.item_settings/v1\",\"scene_key\":\"{}\","
                  "\"major\":{},\"minor\":{},\"match_local_frame\":{},"
                  "\"patch_flag_address\":{},\"patch_flag\":{},\"patch_requested\":{},"
                  "\"persistent\":{{\"pointer_address\":\"0x{:08x}\","
                  "\"state_address\":\"0x{:08x}\",\"frequency_address\":\"0x{:08x}\","
                  "\"mask_address\":\"0x{:08x}\",\"frequency_raw\":{},"
                  "\"mask\":\"0x{:016x}\",\"items_disabled\":{}}},"
                  "\"active_match\":{{\"state_address\":\"0x{:08x}\","
                  "\"frequency_address\":\"0x{:08x}\",\"mask_address\":\"0x{:08x}\","
                  "\"frequency_raw\":{},\"mask\":\"0x{:016x}\","
                  "\"mapped_item_bits_mask\":\"0x{:016x}\","
                  "\"normal_all_off_mask\":\"0x{:016x}\","
                  "\"mapped_bits_clear\":{},\"normal_all_off_mask_matches\":{},"
                  "\"items_disabled\":{}}},"
                  "\"no_items_active\":{}}}",
                  effective_match_scene_key, effective_match_major, effective_match_minor,
                  match_local_frame, json_pointer_or_null(melee_offsets.custom_stage_disable_items),
                  json_u8_or_null(disable_items_patch_flag), patch_requested ? "true" : "false",
                  melee_offsets.gm_main_lib_state, gm_main_lib_state_addr,
                  persistent_item_frequency_addr, persistent_item_mask_addr,
                  persistent_item_frequency, persistent_item_mask,
                  persistent_items_disabled ? "true" : "false", melee_offsets.match_state,
                  active_match_item_frequency_addr, active_match_item_mask_addr,
                  active_match_item_frequency, active_match_item_mask, kActiveMatchItemBitsMask,
                  kNormalAllOffMatchItemMask,
                  active_match_mapped_bits_clear ? "true" : "false",
                  active_match_mask_matches_all_off ? "true" : "false",
                  active_match_items_disabled ? "true" : "false",
                  no_items_active ? "true" : "false"));
          AgentRuntimeEvent event = {};
          event.kind = "item_settings.state";
          event.scene_key = effective_match_scene_key;
          event.major = effective_match_major;
          event.minor = effective_match_minor;
          runtime_events.push_back(event);
        }
      }
      const auto read_optional_s8 = [&](u32 address) -> std::optional<int> {
        if (address == 0 || !is_valid_range(address, sizeof(u8)))
          return std::nullopt;
        return static_cast<int>(static_cast<s8>(mem.Read_U8(address)));
      };
      const auto read_optional_s16 = [&](u32 address) -> std::optional<int> {
        if (address == 0 || !is_valid_range(address, sizeof(u16)))
          return std::nullopt;
        return static_cast<int>(static_cast<s16>(mem.Read_U16(address)));
      };
      const std::optional<int> custom_stage_music_last_sss_slot =
          read_optional_s8(melee_offsets.custom_stage_music_last_sss_slot);
      const std::optional<int> custom_stage_music_last_id =
          read_optional_s16(melee_offsets.custom_stage_music_last_id);
      const std::optional<int> custom_stage_music_last_playlist_index =
          read_optional_s8(melee_offsets.custom_stage_music_last_playlist_index);
      EmitAgentTelemetry(
          "match.state", frame,
          fmt::format(
              "{{\"scene_key\":\"{}\",\"major\":{},\"minor\":{},\"scene_pending\":{},"
              "\"match_local_frame\":{},\"stage_select_load_id\":{},\"internal_stage_id\":{},"
              "\"stage_key\":{},\"stage_name\":{},\"custom_stage_sss_slot\":{},"
              "\"custom_stage_dat_path\":{},\"stage_identity_latched\":{},"
              "\"custom_stage_music_sss_slot\":{},\"custom_stage_music_id\":{},"
              "\"custom_stage_music_playlist_index\":{}}}",
              effective_match_scene_key, effective_match_major, effective_match_minor,
              scene_pending, match_local_frame, json_u8_or_null(latched_match_stage_select_load_id),
              json_u8_or_null(latched_match_internal_stage_id),
              json_string_or_null(match_stage_key), json_string_or_null(match_stage_name),
              json_u8_or_null(latched_match_custom_stage_sss_slot),
              json_optional_string_or_null(latched_match_custom_stage_dat_path),
              stage_identity_latched ? "true" : "false",
              json_int_or_null(custom_stage_music_last_sss_slot),
              json_int_or_null(custom_stage_music_last_id),
              json_int_or_null(custom_stage_music_last_playlist_index)));
      AgentRuntimeEvent event = {};
      event.kind = "match.state";
      event.scene_key = effective_match_scene_key;
      event.major = effective_match_major;
      event.minor = effective_match_minor;
      event.stage_identity_latched = stage_identity_latched;
      if (latched_match_custom_stage_dat_path)
        event.custom_stage_dat_path = *latched_match_custom_stage_dat_path;
      if (latched_match_stage_select_load_id)
        event.stage_select_load_id = *latched_match_stage_select_load_id;
      if (latched_match_internal_stage_id)
        event.internal_stage_id = *latched_match_internal_stage_id;
      if (match_stage_key)
        event.stage_key = match_stage_key;
      if (latched_match_custom_stage_sss_slot)
        event.custom_stage_sss_slot = static_cast<int>(*latched_match_custom_stage_sss_slot);
      runtime_events.push_back(event);

      const bool should_probe_stage_runtime =
          IsMatchSceneKey(effective_match_scene_key) && stage_identity_latched &&
          latched_match_custom_stage_sss_slot && latched_match_custom_stage_dat_path &&
          !latched_match_custom_stage_dat_path->empty() &&
          (*latched_match_custom_stage_dat_path)[0] == '/' && resolved_fighter_count > 0 &&
          melee_offsets.mp_lib_coll_data != 0 && melee_offsets.ground_coll_vtx != 0 &&
          melee_offsets.ground_coll_line != 0 && melee_offsets.ground_coll_joint != 0;
      if (should_probe_stage_runtime)
      {
        const auto valid_range = [&](u32 ptr, u32 bytes) {
          if (ptr == 0)
            return false;
          if (bytes == 0)
            return is_valid_ptr(ptr);
          const u32 last = ptr + bytes - 1;
          return last >= ptr && is_valid_ptr(ptr) && is_valid_ptr(last);
        };
        const u32 map_coll_data_ptr = mem.Read_U32(melee_offsets.mp_lib_coll_data);
        const u32 ground_coll_vtx_ptr = mem.Read_U32(melee_offsets.ground_coll_vtx);
        const u32 ground_coll_line_ptr = mem.Read_U32(melee_offsets.ground_coll_line);
        const u32 ground_coll_joint_ptr = mem.Read_U32(melee_offsets.ground_coll_joint);
        if (valid_range(map_coll_data_ptr, 0x30) && is_valid_ptr(ground_coll_vtx_ptr) &&
            is_valid_ptr(ground_coll_line_ptr) && is_valid_ptr(ground_coll_joint_ptr))
        {
          const u32 source_verts_ptr = mem.Read_U32(map_coll_data_ptr + 0x00);
          const s32 vert_count = static_cast<s32>(mem.Read_U32(map_coll_data_ptr + 0x04));
          const u32 source_lines_ptr = mem.Read_U32(map_coll_data_ptr + 0x08);
          const s32 line_count = static_cast<s32>(mem.Read_U32(map_coll_data_ptr + 0x0C));
          const s16 floor_start = read_s16(map_coll_data_ptr + 0x10);
          const s16 floor_count = read_s16(map_coll_data_ptr + 0x12);
          const s16 ceiling_start = read_s16(map_coll_data_ptr + 0x14);
          const s16 ceiling_count = read_s16(map_coll_data_ptr + 0x16);
          const s16 right_wall_start = read_s16(map_coll_data_ptr + 0x18);
          const s16 right_wall_count = read_s16(map_coll_data_ptr + 0x1A);
          const s16 left_wall_start = read_s16(map_coll_data_ptr + 0x1C);
          const s16 left_wall_count = read_s16(map_coll_data_ptr + 0x1E);
          const s16 dynamic_start = read_s16(map_coll_data_ptr + 0x20);
          const s16 dynamic_count = read_s16(map_coll_data_ptr + 0x22);
          const u32 source_joints_ptr = mem.Read_U32(map_coll_data_ptr + 0x24);
          const s32 joint_count = static_cast<s32>(mem.Read_U32(map_coll_data_ptr + 0x28));
          const auto count_ok = [](s32 count, s32 max) { return count >= 0 && count <= max; };
          const auto range_ok = [&](s16 start, s16 count) {
            return start >= 0 && count >= 0 && static_cast<s32>(start) + count <= line_count;
          };
          bool signature_ok = count_ok(vert_count, kAgentMetaStageMaxCollisionVertices) &&
                              count_ok(line_count, kAgentMetaStageMaxCollisionLines) &&
                              count_ok(joint_count, 0x100) &&
                              range_ok(floor_start, floor_count) &&
                              range_ok(ceiling_start, ceiling_count) &&
                              range_ok(right_wall_start, right_wall_count) &&
                              range_ok(left_wall_start, left_wall_count) &&
                              range_ok(dynamic_start, dynamic_count) &&
                              (vert_count == 0 ||
                               valid_range(source_verts_ptr, static_cast<u32>(vert_count) * 8)) &&
                              (line_count == 0 ||
                               valid_range(source_lines_ptr, static_cast<u32>(line_count) * 0x10)) &&
                              (joint_count == 0 ||
                               valid_range(source_joints_ptr, static_cast<u32>(joint_count) * 0x28));
          const bool live_state_ok =
              signature_ok &&
              (vert_count == 0 ||
               valid_range(ground_coll_vtx_ptr, static_cast<u32>(vert_count) * 0x18)) &&
              (line_count == 0 ||
               valid_range(ground_coll_line_ptr, static_cast<u32>(line_count) * 8)) &&
              (joint_count == 0 ||
               valid_range(ground_coll_joint_ptr, static_cast<u32>(joint_count) * 0x34));
          const bool runtime_line_metadata_ok =
              live_state_ok && line_count <= kAgentMetaStageMaxCollisionLines &&
              valid_range(melee_offsets.custom_meta_runtime_stage_active, sizeof(u8)) &&
              mem.Read_U8(melee_offsets.custom_meta_runtime_stage_active) != 0 &&
              valid_range(melee_offsets.custom_meta_runtime_line_package_index,
                          static_cast<u32>(line_count) * sizeof(u16)) &&
              valid_range(melee_offsets.custom_meta_runtime_line_component_index,
                          static_cast<u32>(line_count) * sizeof(u16)) &&
              valid_range(melee_offsets.custom_meta_runtime_line_clone_slot,
                          static_cast<u32>(line_count) * sizeof(u16)) &&
              valid_range(melee_offsets.custom_meta_runtime_line_joint_index,
                          static_cast<u32>(line_count) * sizeof(u16));
          const bool external_mxdt_runtime_active =
              melee_offsets.external_stage_runtime_kind != 0 &&
              valid_range(melee_offsets.external_stage_runtime_kind, sizeof(u8)) &&
              mem.Read_U8(melee_offsets.external_stage_runtime_kind) == 10;
          const bool external_stage_runtime_active =
              melee_offsets.external_stage_runtime_kind != 0 &&
              valid_range(melee_offsets.external_stage_runtime_kind, sizeof(u8)) &&
              mem.Read_U8(melee_offsets.external_stage_runtime_kind) != 0;
          const bool external_smashville_runtime_active =
              external_mxdt_runtime_active &&
              melee_offsets.external_stage_runtime_mex_internal_id != 0 &&
              valid_range(melee_offsets.external_stage_runtime_mex_internal_id, sizeof(u16)) &&
              mem.Read_U16(melee_offsets.external_stage_runtime_mex_internal_id) == 72;
          struct ExternalMovingVisual
          {
            u32 gobj = 0;
            u32 jobj = 0;
            u32 user_data = 0;
            u32 map_id = 0;
            u32 node = 0;
            u32 node_index = 0;
            u32 flags = 0;
            u32 dobj = 0;
            bool hidden = false;
            float x = 0.0f;
            float y = 0.0f;
            float z = 0.0f;
          };
          const auto find_smashville_platform_visual =
              [&](u16 line_id) -> std::optional<ExternalMovingVisual> {
            if (!external_smashville_runtime_active || line_id != 0 ||
                melee_offsets.gobj_entities == 0)
              return std::nullopt;
            const u32 entities = mem.Read_U32(melee_offsets.gobj_entities);
            if (!valid_range(entities, 0x18))
              return std::nullopt;
            u32 gobj = mem.Read_U32(entities + 0x14);
            for (u32 gobj_index = 0; valid_range(gobj, 0x38) && gobj_index < 64;
                 gobj = mem.Read_U32(gobj + 0x08), ++gobj_index)
            {
              const u32 jobj = mem.Read_U32(gobj + 0x28);
              const u32 user_data = mem.Read_U32(gobj + 0x2C);
              const u32 map_id =
                  valid_range(user_data, 0x18) ? mem.Read_U32(user_data + 0x14) : 0xFFFFFFFF;
              if (map_id != 2)
                continue;

              std::optional<ExternalMovingVisual> found;
              u32 node_count = 0;
              std::function<void(u32, bool)> visit_jobj;
              visit_jobj = [&](u32 node, bool parent_hidden) {
                if (!valid_range(node, 0x88) || node_count >= 96 || found)
                  return;
                const u32 node_index = node_count++;
                const u32 flags = mem.Read_U32(node + 0x14);
                const bool hidden = parent_hidden || (flags & 0x10) != 0;
                const u32 dobj = mem.Read_U32(node + 0x18);
                if (node_index == 7 && !hidden && valid_range(dobj, 0x18))
                {
                  ExternalMovingVisual visual;
                  visual.gobj = gobj;
                  visual.jobj = jobj;
                  visual.user_data = user_data;
                  visual.map_id = map_id;
                  visual.node = node;
                  visual.node_index = node_index;
                  visual.flags = flags;
                  visual.dobj = dobj;
                  visual.hidden = hidden;
                  visual.x = read_f32(node + 0x50);
                  visual.y = read_f32(node + 0x60);
                  visual.z = read_f32(node + 0x70);
                  if (std::isfinite(visual.x) && std::isfinite(visual.y) && std::isfinite(visual.z))
                    found = visual;
                }

                const u32 child = mem.Read_U32(node + 0x10);
                const u32 next = mem.Read_U32(node + 0x08);
                visit_jobj(child, hidden);
                visit_jobj(next, parent_hidden);
              };
              visit_jobj(jobj, false);
              if (found)
                return found;
            }
            return std::nullopt;
          };
          if (external_stage_runtime_active && frame % 120 == 0 &&
              melee_offsets.gobj_entities != 0)
          {
            const u32 entities = mem.Read_U32(melee_offsets.gobj_entities);
            std::string stage_gobjs_json = "[";
            u32 stage_gobj_count = 0;
            if (valid_range(entities, 0x18))
            {
              u32 gobj = mem.Read_U32(entities + 0x14);
              for (; valid_range(gobj, 0x38) && stage_gobj_count < 64;
                   gobj = mem.Read_U32(gobj + 0x08), ++stage_gobj_count)
              {
                if (stage_gobj_count != 0)
                  stage_gobjs_json += ",";

                const u32 jobj = mem.Read_U32(gobj + 0x28);
                const u32 user_data = mem.Read_U32(gobj + 0x2C);
                const bool ground_valid = valid_range(user_data, 0x1C);
                const u32 map_id =
                    ground_valid ? mem.Read_U32(user_data + 0x14) : 0xFFFFFFFF;
                const u8 ground_flags_10 = ground_valid ? mem.Read_U8(user_data + 0x10) : 0;
                const u8 ground_flags_11 = ground_valid ? mem.Read_U8(user_data + 0x11) : 0;
                const u32 camera_gobj = ground_valid ? mem.Read_U32(user_data + 0x18) : 0;
                const StageVisualTreeSnapshot visual_tree =
                    snapshot_stage_visual_tree(jobj, 96, 64, false);

                stage_gobjs_json += fmt::format(
                    "{{\"address\":\"0x{:08x}\",\"classifier\":{},"
                    "\"p_link\":{},\"gx_link\":{},\"render_priority\":{},"
                    "\"render_cb\":{},\"jobj\":{},\"user_data\":{},"
                    "\"map_id\":{},\"ground_flags_10\":{},\"ground_flags_11\":{},"
                    "\"camera_gobj\":{},\"node_count\":{},"
                    "\"hidden_node_count\":{},\"dobj_node_count\":{},"
                    "\"dobj_count\":{},\"pobj_count\":{},"
                    "\"visible_pobj_count\":{},\"nonfinite_world_node_count\":{},"
                    "\"nodes\":{}}}",
                    gobj, mem.Read_U16(gobj + 0x00), mem.Read_U8(gobj + 0x02),
                    mem.Read_U8(gobj + 0x03), mem.Read_U8(gobj + 0x05),
                    json_pointer_or_null(mem.Read_U32(gobj + 0x1C)), json_pointer_or_null(jobj),
                    json_pointer_or_null(user_data),
                    map_id == 0xFFFFFFFF ? std::string("null") : fmt::format("{}", map_id),
                    ground_flags_10, ground_flags_11, json_pointer_or_null(camera_gobj),
                    visual_tree.node_count, visual_tree.hidden_node_count,
                    visual_tree.dobj_node_count, visual_tree.dobj_count, visual_tree.pobj_count,
                    visual_tree.visible_pobj_count, visual_tree.nonfinite_world_node_count,
                    visual_tree.nodes_json);
              }
            }
            stage_gobjs_json += "]";

            std::string render_gobjs_json = "[";
            u32 render_gobj_count = 0;
            const u32 gx_heads = mem.Read_U32(melee_offsets.gobj_gx_link_high);
            if (valid_range(gx_heads, 64 * sizeof(u32)))
            {
              for (u32 gx_link = 0; gx_link < 64 && render_gobj_count < 256; ++gx_link)
              {
                u32 gobj = mem.Read_U32(gx_heads + gx_link * sizeof(u32));
                for (u32 guard = 0;
                     valid_range(gobj, 0x38) && guard < 64 && render_gobj_count < 256;
                     ++guard)
                {
                  const u8 actual_gx_link = mem.Read_U8(gobj + 0x03);
                  if (actual_gx_link != gx_link)
                    break;
                  if (render_gobj_count != 0)
                    render_gobjs_json += ",";

                  const u32 hsd_obj = mem.Read_U32(gobj + 0x28);
                  const bool root_readable = valid_range(hsd_obj, 0x88);
                  const float root_world_x = root_readable ? read_f32(hsd_obj + 0x50) : 0.0f;
                  const float root_world_y = root_readable ? read_f32(hsd_obj + 0x60) : 0.0f;
                  const float root_world_z = root_readable ? read_f32(hsd_obj + 0x70) : 0.0f;
                  const bool root_nonfinite =
                      root_readable && (!std::isfinite(root_world_x) ||
                                        !std::isfinite(root_world_y) ||
                                        !std::isfinite(root_world_z));
                  render_gobjs_json += fmt::format(
                      "{{\"address\":\"0x{:08x}\",\"classifier\":{},"
                      "\"p_link\":{},\"gx_link\":{},\"render_priority\":{},"
                      "\"obj_kind\":{},\"render_cb\":{},\"hsd_obj\":{},"
                      "\"user_data\":{},\"next_gx\":{},\"prev_gx\":{},"
                      "\"root_readable\":{},\"root_flags\":{},"
                      "\"root_world_origin\":{{\"x\":{},\"y\":{},\"z\":{}}},"
                      "\"root_nonfinite\":{}}}",
                      gobj, mem.Read_U16(gobj + 0x00), mem.Read_U8(gobj + 0x02),
                      actual_gx_link, mem.Read_U8(gobj + 0x05), mem.Read_U8(gobj + 0x06),
                      json_pointer_or_null(mem.Read_U32(gobj + 0x1C)),
                      json_pointer_or_null(hsd_obj),
                      json_pointer_or_null(mem.Read_U32(gobj + 0x2C)),
                      json_pointer_or_null(mem.Read_U32(gobj + 0x10)),
                      json_pointer_or_null(mem.Read_U32(gobj + 0x14)),
                      root_readable ? "true" : "false",
                      root_readable ? fmt::format("\"0x{:08x}\"", mem.Read_U32(hsd_obj + 0x14)) :
                                      std::string("null"),
                      root_readable ? JSONFiniteFloat(root_world_x, 4) : "null",
                      root_readable ? JSONFiniteFloat(root_world_y, 4) : "null",
                      root_readable ? JSONFiniteFloat(root_world_z, 4) : "null",
                      root_nonfinite ? "true" : "false");
                  ++render_gobj_count;
                  gobj = mem.Read_U32(gobj + 0x10);
                }
              }
            }
            render_gobjs_json += "]";
            EmitAgentTelemetry("external_stage.visual_state", frame,
                               fmt::format("{{\"schema\":\"melee.external_stage.visual_state/v1\","
                                           "\"scene_key\":\"{}\",\"custom_stage_sss_slot\":{},"
                                           "\"stage_gobj_count\":{},\"stage_gobjs\":{},"
                                           "\"render_gobj_count\":{},\"render_gobjs\":{}}}",
                                           effective_match_scene_key,
                                           json_u8_or_null(latched_match_custom_stage_sss_slot),
                                           stage_gobj_count, stage_gobjs_json,
                                           render_gobj_count, render_gobjs_json));
          }
          u64 collision_hash = kAgentFNV1a64Offset;
          u64 live_collision_hash = kAgentFNV1a64Offset;
          std::string floor_lines_json = "[]";
          std::string ledge_lines_json = "[]";
          std::string collision_joints_json = "[]";
          if (signature_ok)
          {
            AgentFNV1a64UpdateString(&collision_hash, kAgentCollisionSignatureSchema);
            AgentFNV1a64UpdateString(&collision_hash, kAgentCollisionSignatureAlgorithm);
            AgentFNV1a64UpdateU32(&collision_hash, static_cast<u32>(vert_count));
            AgentFNV1a64UpdateU32(&collision_hash, static_cast<u32>(line_count));
            AgentFNV1a64UpdateS16(&collision_hash, floor_start);
            AgentFNV1a64UpdateS16(&collision_hash, floor_count);
            AgentFNV1a64UpdateS16(&collision_hash, ceiling_start);
            AgentFNV1a64UpdateS16(&collision_hash, ceiling_count);
            AgentFNV1a64UpdateS16(&collision_hash, right_wall_start);
            AgentFNV1a64UpdateS16(&collision_hash, right_wall_count);
            AgentFNV1a64UpdateS16(&collision_hash, left_wall_start);
            AgentFNV1a64UpdateS16(&collision_hash, left_wall_count);
            AgentFNV1a64UpdateS16(&collision_hash, dynamic_start);
            AgentFNV1a64UpdateS16(&collision_hash, dynamic_count);
            AgentFNV1a64UpdateU32(&collision_hash, static_cast<u32>(joint_count));

            for (s32 index = 0; index < vert_count; ++index)
            {
              const u32 address = source_verts_ptr + static_cast<u32>(index) * 8;
              AgentFNV1a64UpdateU32(&collision_hash, mem.Read_U32(address + 0x00));
              AgentFNV1a64UpdateU32(&collision_hash, mem.Read_U32(address + 0x04));
            }
            for (s32 index = 0; index < line_count; ++index)
            {
              const u32 address = source_lines_ptr + static_cast<u32>(index) * 0x10;
              AgentFNV1a64UpdateU16(&collision_hash, mem.Read_U16(address + 0x00));
              AgentFNV1a64UpdateU16(&collision_hash, mem.Read_U16(address + 0x02));
              AgentFNV1a64UpdateS16(&collision_hash, read_s16(address + 0x04));
              AgentFNV1a64UpdateS16(&collision_hash, read_s16(address + 0x06));
              AgentFNV1a64UpdateS16(&collision_hash, read_s16(address + 0x08));
              AgentFNV1a64UpdateS16(&collision_hash, read_s16(address + 0x0A));
              AgentFNV1a64UpdateU16(&collision_hash, mem.Read_U16(address + 0x0C));
              AgentFNV1a64UpdateU16(&collision_hash, mem.Read_U16(address + 0x0E));
            }
            for (s32 index = 0; index < joint_count; ++index)
            {
              const u32 address = source_joints_ptr + static_cast<u32>(index) * 0x28;
              AgentFNV1a64UpdateS16(&collision_hash, read_s16(address + 0x00));
              AgentFNV1a64UpdateS16(&collision_hash, read_s16(address + 0x02));
              AgentFNV1a64UpdateS16(&collision_hash, read_s16(address + 0x04));
              AgentFNV1a64UpdateS16(&collision_hash, read_s16(address + 0x06));
              AgentFNV1a64UpdateS16(&collision_hash, read_s16(address + 0x08));
              AgentFNV1a64UpdateS16(&collision_hash, read_s16(address + 0x0A));
              AgentFNV1a64UpdateS16(&collision_hash, read_s16(address + 0x0C));
              AgentFNV1a64UpdateS16(&collision_hash, read_s16(address + 0x0E));
              AgentFNV1a64UpdateS16(&collision_hash, read_s16(address + 0x10));
              AgentFNV1a64UpdateS16(&collision_hash, read_s16(address + 0x12));
              AgentFNV1a64UpdateU32(&collision_hash, mem.Read_U32(address + 0x14));
              AgentFNV1a64UpdateU32(&collision_hash, mem.Read_U32(address + 0x18));
              AgentFNV1a64UpdateU32(&collision_hash, mem.Read_U32(address + 0x1C));
              AgentFNV1a64UpdateU32(&collision_hash, mem.Read_U32(address + 0x20));
              AgentFNV1a64UpdateS16(&collision_hash, read_s16(address + 0x24));
              AgentFNV1a64UpdateS16(&collision_hash, read_s16(address + 0x26));
            }
          }

          AgentFNV1a64UpdateString(&live_collision_hash,
                                   "melee.stage_runtime.live_collision/v1");
          AgentFNV1a64UpdateU8(&live_collision_hash, live_state_ok ? 1 : 0);
          if (live_state_ok)
          {
            AgentFNV1a64UpdateU32(&live_collision_hash,
                                  static_cast<u32>(vert_count));
            AgentFNV1a64UpdateU32(&live_collision_hash,
                                  static_cast<u32>(line_count));
            AgentFNV1a64UpdateU32(&live_collision_hash,
                                  static_cast<u32>(joint_count));
            for (s32 index = 0; index < vert_count; ++index)
            {
              const u32 address =
                  ground_coll_vtx_ptr + static_cast<u32>(index) * 0x18;
              AgentFNV1a64UpdateU32(&live_collision_hash,
                                    mem.Read_U32(address + 0x08));
              AgentFNV1a64UpdateU32(&live_collision_hash,
                                    mem.Read_U32(address + 0x0C));
            }
            for (s32 index = 0; index < line_count; ++index)
            {
              const u32 address =
                  ground_coll_line_ptr + static_cast<u32>(index) * 8;
              const u32 map_line_ptr = mem.Read_U32(address + 0x00);
              AgentFNV1a64UpdateU32(&live_collision_hash,
                                    map_line_ptr);
              AgentFNV1a64UpdateU32(&live_collision_hash,
                                    mem.Read_U32(address + 0x04));
              if (valid_range(map_line_ptr, 0x10))
              {
                AgentFNV1a64UpdateU32(&live_collision_hash,
                                      mem.Read_U32(map_line_ptr + 0x00));
                AgentFNV1a64UpdateU32(&live_collision_hash,
                                      mem.Read_U32(map_line_ptr + 0x04));
                AgentFNV1a64UpdateU32(&live_collision_hash,
                                      mem.Read_U32(map_line_ptr + 0x08));
                AgentFNV1a64UpdateU32(&live_collision_hash,
                                      mem.Read_U32(map_line_ptr + 0x0C));
              }
            }
            for (s32 index = 0; index < joint_count; ++index)
            {
              const u32 address =
                  ground_coll_joint_ptr + static_cast<u32>(index) * 0x34;
              AgentFNV1a64UpdateU32(&live_collision_hash,
                                    mem.Read_U32(address + 0x08));
              AgentFNV1a64UpdateU32(&live_collision_hash,
                                    mem.Read_U32(address + 0x10));
              AgentFNV1a64UpdateU32(&live_collision_hash,
                                    mem.Read_U32(address + 0x14));
              AgentFNV1a64UpdateU32(&live_collision_hash,
                                    mem.Read_U32(address + 0x18));
              AgentFNV1a64UpdateU32(&live_collision_hash,
                                    mem.Read_U32(address + 0x1C));
              AgentFNV1a64UpdateU32(&live_collision_hash,
                                    mem.Read_U32(address + 0x20));
            }

            floor_lines_json = "[";
            bool first_floor_line = true;
            for (s32 index = floor_start; index < floor_start + floor_count; ++index)
            {
              const u32 source_address = source_lines_ptr + static_cast<u32>(index) * 0x10;
              const u16 v0_index = mem.Read_U16(source_address + 0x00);
              const u16 v1_index = mem.Read_U16(source_address + 0x02);
              if (v0_index >= vert_count || v1_index >= vert_count)
                continue;

              const u32 live_address = ground_coll_line_ptr + static_cast<u32>(index) * 8;
              const u32 live_map_line_ptr = mem.Read_U32(live_address + 0x00);
              const u32 live_flags = mem.Read_U32(live_address + 0x04);
              const bool live_map_line_valid = valid_range(live_map_line_ptr, 0x10);
              const u16 line_hi_flags =
                  live_map_line_valid ? mem.Read_U16(live_map_line_ptr + 0x0C) :
                                        mem.Read_U16(source_address + 0x0C);
              const u16 line_lo_flags =
                  live_map_line_valid ? mem.Read_U16(live_map_line_ptr + 0x0E) :
                                        mem.Read_U16(source_address + 0x0E);
              const u32 v0_address = ground_coll_vtx_ptr + static_cast<u32>(v0_index) * 0x18;
              const u32 v1_address = ground_coll_vtx_ptr + static_cast<u32>(v1_index) * 0x18;
              const float v0_x = read_f32(v0_address + 0x08);
              const float v0_y = read_f32(v0_address + 0x0C);
              const float v1_x = read_f32(v1_address + 0x08);
              const float v1_y = read_f32(v1_address + 0x0C);
              const float center_x = (v0_x + v1_x) * 0.5f;
              const float center_y = (v0_y + v1_y) * 0.5f;
              const u16 package_line_index =
                  runtime_line_metadata_ok ?
                      mem.Read_U16(melee_offsets.custom_meta_runtime_line_package_index +
                                   static_cast<u32>(index) * sizeof(u16)) :
                      static_cast<u16>(index);
              const u16 component_index =
                  runtime_line_metadata_ok ?
                      mem.Read_U16(melee_offsets.custom_meta_runtime_line_component_index +
                                   static_cast<u32>(index) * sizeof(u16)) :
                      0xFFFF;
              const u16 clone_slot =
                  runtime_line_metadata_ok ?
                      mem.Read_U16(melee_offsets.custom_meta_runtime_line_clone_slot +
                                   static_cast<u32>(index) * sizeof(u16)) :
                      0xFFFF;
              const u16 joint_index =
                  runtime_line_metadata_ok ?
                      mem.Read_U16(melee_offsets.custom_meta_runtime_line_joint_index +
                                   static_cast<u32>(index) * sizeof(u16)) :
                      0xFFFF;
              std::string wrapper_json = "null";
              if (joint_index < joint_count)
              {
                const u32 joint_address =
                    ground_coll_joint_ptr + static_cast<u32>(joint_index) * 0x34;
                const u32 wrapper = mem.Read_U32(joint_address + 0x20);
                if (valid_range(wrapper, 0x74))
                {
                  std::string visual_child_json = "null";
                  const u32 visual_child = mem.Read_U32(wrapper + 0x10);
                  if (valid_range(visual_child, 0x74))
                  {
                    const u32 visual_target = mem.Read_U32(visual_child + 0x10);
                    visual_child_json = fmt::format(
                        "{{\"address\":\"0x{:08x}\",\"flags\":\"0x{:08x}\","
                        "\"is_instance\":{},\"target_address\":{},"
                        "\"translate\":[{},{},{}],"
                        "\"rotation_z\":{},"
                        "\"scale\":[{},{},{}],"
                        "\"world_matrix\":[[{},{},{},{}],"
                        "[{},{},{},{}],"
                        "[{},{},{},{}]]}}",
                        visual_child, mem.Read_U32(visual_child + 0x14),
                        (mem.Read_U32(visual_child + 0x14) & 0x1000) != 0 ? "true" : "false",
                        valid_range(visual_target, 0x74) ?
                            fmt::format("\"0x{:08x}\"", visual_target) :
                            std::string("null"),
                        JSONFiniteFloat(read_f32(visual_child + 0x38), 4),
                        JSONFiniteFloat(read_f32(visual_child + 0x3C), 4),
                        JSONFiniteFloat(read_f32(visual_child + 0x40), 4),
                        JSONFiniteFloat(read_f32(visual_child + 0x24), 6),
                        JSONFiniteFloat(read_f32(visual_child + 0x2C), 4),
                        JSONFiniteFloat(read_f32(visual_child + 0x30), 4),
                        JSONFiniteFloat(read_f32(visual_child + 0x34), 4),
                        JSONFiniteFloat(read_f32(visual_child + 0x44), 5),
                        JSONFiniteFloat(read_f32(visual_child + 0x48), 5),
                        JSONFiniteFloat(read_f32(visual_child + 0x4C), 5),
                        JSONFiniteFloat(read_f32(visual_child + 0x50), 5),
                        JSONFiniteFloat(read_f32(visual_child + 0x54), 5),
                        JSONFiniteFloat(read_f32(visual_child + 0x58), 5),
                        JSONFiniteFloat(read_f32(visual_child + 0x5C), 5),
                        JSONFiniteFloat(read_f32(visual_child + 0x60), 5),
                        JSONFiniteFloat(read_f32(visual_child + 0x64), 5),
                        JSONFiniteFloat(read_f32(visual_child + 0x68), 5),
                        JSONFiniteFloat(read_f32(visual_child + 0x6C), 5),
                        JSONFiniteFloat(read_f32(visual_child + 0x70), 5));
                  }
                  wrapper_json =
                      fmt::format("{{\"address\":\"0x{:08x}\","
                                  "\"flags\":\"0x{:08x}\",\"visual_child\":{},"
                                  "\"translate\":[{},{},{}],"
                                  "\"rotation_z\":{},"
                                  "\"scale\":[{},{},{}],"
                                  "\"world_matrix\":[[{},{},{},{}],"
                                  "[{},{},{},{}],"
                                  "[{},{},{},{}]]}}",
                                  wrapper, mem.Read_U32(wrapper + 0x14), visual_child_json,
                                  JSONFiniteFloat(read_f32(wrapper + 0x38), 4),
                                  JSONFiniteFloat(read_f32(wrapper + 0x3C), 4),
                                  JSONFiniteFloat(read_f32(wrapper + 0x40), 4),
                                  JSONFiniteFloat(read_f32(wrapper + 0x24), 6),
                                  JSONFiniteFloat(read_f32(wrapper + 0x2C), 4),
                                  JSONFiniteFloat(read_f32(wrapper + 0x30), 4),
                                  JSONFiniteFloat(read_f32(wrapper + 0x34), 4),
                                  JSONFiniteFloat(read_f32(wrapper + 0x44), 5),
                                  JSONFiniteFloat(read_f32(wrapper + 0x48), 5),
                                  JSONFiniteFloat(read_f32(wrapper + 0x4C), 5),
                                  JSONFiniteFloat(read_f32(wrapper + 0x50), 5),
                                  JSONFiniteFloat(read_f32(wrapper + 0x54), 5),
                                  JSONFiniteFloat(read_f32(wrapper + 0x58), 5),
                                  JSONFiniteFloat(read_f32(wrapper + 0x5C), 5),
                                  JSONFiniteFloat(read_f32(wrapper + 0x60), 5),
                                  JSONFiniteFloat(read_f32(wrapper + 0x64), 5),
                                  JSONFiniteFloat(read_f32(wrapper + 0x68), 5),
                                  JSONFiniteFloat(read_f32(wrapper + 0x6C), 5),
                                  JSONFiniteFloat(read_f32(wrapper + 0x70), 5));
                }
              }
              if (!first_floor_line)
                floor_lines_json += ",";
              first_floor_line = false;
              floor_lines_json += fmt::format(
                  "{{\"line_id\":{},\"enabled\":{},\"hidden\":{},"
                  "\"package_line_index\":{},\"component_index\":{},"
                  "\"clone_slot\":{},\"joint_index\":{},\"wrapper\":{},"
                  "\"v0_index\":{},\"v1_index\":{},\"hi_flags\":{},\"lo_flags\":{},"
                  "\"v0\":{{\"x\":{},\"y\":{}}},"
                  "\"v1\":{{\"x\":{},\"y\":{}}}}}",
                  index, (live_flags & 0x00010000) != 0 ? "true" : "false",
                  (live_flags & 0x00040000) != 0 ? "true" : "false", package_line_index,
                  component_index,
                  clone_slot == 0xFFFF ? std::string("null") : fmt::format("{}", clone_slot),
                  joint_index, wrapper_json, v0_index, v1_index, line_hi_flags, line_lo_flags,
                  JSONFiniteFloat(v0_x, 3), JSONFiniteFloat(v0_y, 3), JSONFiniteFloat(v1_x, 3),
                  JSONFiniteFloat(v1_y, 3));

              if (external_mxdt_runtime_active && latched_match_custom_stage_sss_slot &&
                  static_cast<size_t>(index) < s_agent_collision_line_snapshots.size() &&
                  std::isfinite(center_x) && std::isfinite(center_y))
              {
                AgentCollisionLineSnapshot& snapshot =
                    s_agent_collision_line_snapshots[static_cast<size_t>(index)];
                const u8 custom_slot = *latched_match_custom_stage_sss_slot;
                const bool same_line = snapshot.valid &&
                                       snapshot.custom_stage_sss_slot == custom_slot &&
                                       snapshot.line_id == static_cast<u16>(index);
                const float delta_x = same_line ? center_x - snapshot.center_x : 0.0f;
                const float delta_y = same_line ? center_y - snapshot.center_y : 0.0f;
                std::string visual_transform_json = "null";
                std::optional<ExternalMovingVisual> external_visual =
                    find_smashville_platform_visual(static_cast<u16>(index));
                AgentExternalVisualSnapshot& visual_snapshot =
                    s_agent_external_visual_snapshots[static_cast<size_t>(index)];
                const bool same_visual = external_visual && visual_snapshot.valid &&
                                         visual_snapshot.custom_stage_sss_slot == custom_slot &&
                                         visual_snapshot.line_id == static_cast<u16>(index) &&
                                         visual_snapshot.map_id == external_visual->map_id &&
                                         visual_snapshot.node_index == external_visual->node_index;
                if (external_visual && same_visual)
                {
                  const float visual_delta_x = external_visual->x - visual_snapshot.x;
                  const float visual_delta_y = external_visual->y - visual_snapshot.y;
                  visual_transform_json = fmt::format(
                      "{{\"signal\":\"external_mxdt_jobj_motion\","
                      "\"binding_source\":\"beyond_melee_smashville_surface_01_jobj_node_7\","
                      "\"source_stage_filename\":\"/GrSv.dat\","
                      "\"source_internal_stage_id\":72,"
                      "\"coordinate_space\":\"stage_world\","
                      "\"custom_stage_sss_slot\":{},\"line_id\":{},"
                      "\"map_id\":{},\"node_index\":{},"
                      "\"gobj\":\"0x{:08x}\",\"root_jobj\":\"0x{:08x}\","
                      "\"user_data\":\"0x{:08x}\",\"jobj\":\"0x{:08x}\","
                      "\"flags\":\"0x{:08x}\",\"dobj\":\"0x{:08x}\","
                      "\"effective_hidden\":{},"
                      "\"position\":{{\"x\":{},\"y\":{},\"z\":{}}},"
                      "\"prev_position\":{{\"x\":{},\"y\":{}}},"
                      "\"delta\":{{\"x\":{},\"y\":{}}},"
                      "\"collision_center\":{{\"x\":{},\"y\":{}}},"
                      "\"collision_delta\":{{\"x\":{},\"y\":{}}},"
                      "\"alignment_error\":{{\"x\":{},\"y\":{}}},"
                      "\"rendered_subtree\":{{\"visible_node_count\":1,"
                      "\"visible_dobj_count\":1,\"truncated\":false}}}}",
                      custom_slot, index, external_visual->map_id, external_visual->node_index,
                      external_visual->gobj, external_visual->jobj, external_visual->user_data,
                      external_visual->node, external_visual->flags, external_visual->dobj,
                      external_visual->hidden ? "true" : "false",
                      JSONFiniteFloat(external_visual->x, 4),
                      JSONFiniteFloat(external_visual->y, 4),
                      JSONFiniteFloat(external_visual->z, 4), JSONFiniteFloat(visual_snapshot.x, 4),
                      JSONFiniteFloat(visual_snapshot.y, 4), JSONFiniteFloat(visual_delta_x, 4),
                      JSONFiniteFloat(visual_delta_y, 4), JSONFiniteFloat(center_x, 4),
                      JSONFiniteFloat(center_y, 4), JSONFiniteFloat(delta_x, 4),
                      JSONFiniteFloat(delta_y, 4),
                      JSONFiniteFloat(external_visual->x - center_x, 4),
                      JSONFiniteFloat(external_visual->y - center_y, 4));
                }
                if (same_line && external_visual && same_visual && frame % 15 == 0 &&
                    (std::abs(delta_x) >= 0.01f || std::abs(delta_y) >= 0.01f))
                {
                  AgentRuntimeEvent platform_event = {};
                  platform_event.kind = "stage_platform.state";
                  platform_event.scene_key = effective_match_scene_key;
                  platform_event.major = effective_match_major;
                  platform_event.minor = effective_match_minor;
                  platform_event.stage_identity_latched = stage_identity_latched;
                  if (latched_match_stage_select_load_id)
                    platform_event.stage_select_load_id = *latched_match_stage_select_load_id;
                  if (latched_match_internal_stage_id)
                    platform_event.internal_stage_id = *latched_match_internal_stage_id;
                  if (latched_match_custom_stage_dat_path)
                    platform_event.custom_stage_dat_path = *latched_match_custom_stage_dat_path;
                  platform_event.custom_stage_sss_slot = static_cast<int>(custom_slot);
                  platform_event.motion_index = static_cast<int>(index);
                  platform_event.line_id = static_cast<int>(index);
                  runtime_events.push_back(platform_event);
                  EmitAgentTelemetry(
                      "stage_platform.state", frame,
                      fmt::format(
                          "{{\"signal\":\"live_external_collision_line\","
                          "\"scene_key\":\"{}\",\"stage_select_load_id\":{},"
                          "\"internal_stage_id\":{},\"custom_stage_dat_path\":{},"
                          "\"stage_identity_latched\":{},\"custom_stage_sss_slot\":{},"
                          "\"motion_index\":{},"
                          "\"joint_index\":{},\"line_id\":{},"
                          "\"floor_start\":{},\"floor_count\":{},"
                          "\"v0\":{{\"x\":{},\"y\":{}}},"
                          "\"v1\":{{\"x\":{},\"y\":{}}},"
                          "\"center\":{{\"x\":{},\"y\":{}}},"
                          "\"prev_center\":{{\"x\":{},\"y\":{}}},"
                          "\"delta\":{{\"x\":{},\"y\":{}}},"
                          "\"visual_transform\":{}}}",
                          effective_match_scene_key,
                          json_u8_or_null(latched_match_stage_select_load_id),
                          json_u8_or_null(latched_match_internal_stage_id),
                          json_optional_string_or_null(latched_match_custom_stage_dat_path),
                          stage_identity_latched ? "true" : "false", custom_slot, index,
                          joint_index, index, floor_start, floor_count, JSONFiniteFloat(v0_x, 3),
                          JSONFiniteFloat(v0_y, 3), JSONFiniteFloat(v1_x, 3),
                          JSONFiniteFloat(v1_y, 3), JSONFiniteFloat(center_x, 3),
                          JSONFiniteFloat(center_y, 3), JSONFiniteFloat(snapshot.center_x, 3),
                          JSONFiniteFloat(snapshot.center_y, 3), JSONFiniteFloat(delta_x, 4),
                          JSONFiniteFloat(delta_y, 4), visual_transform_json));
                }
                if (external_visual)
                {
                  visual_snapshot = {true,
                                     custom_slot,
                                     static_cast<u16>(index),
                                     external_visual->map_id,
                                     external_visual->node_index,
                                     frame,
                                     external_visual->x,
                                     external_visual->y};
                }
                else
                {
                  visual_snapshot.valid = false;
                }
                snapshot = {true, custom_slot, static_cast<u16>(index), frame, center_x, center_y};
              }
            }
            floor_lines_json += "]";

            ledge_lines_json = "[";
            bool first_ledge_line = true;
            for (s32 index = 0; index < line_count; ++index)
            {
              const u32 source_address = source_lines_ptr + static_cast<u32>(index) * 0x10;
              const u32 live_address = ground_coll_line_ptr + static_cast<u32>(index) * 8;
              const u32 live_map_line_ptr = mem.Read_U32(live_address + 0x00);
              const bool live_map_line_valid = valid_range(live_map_line_ptr, 0x10);
              const u16 line_hi_flags =
                  live_map_line_valid ? mem.Read_U16(live_map_line_ptr + 0x0C) :
                                        mem.Read_U16(source_address + 0x0C);
              const u16 line_lo_flags =
                  live_map_line_valid ? mem.Read_U16(live_map_line_ptr + 0x0E) :
                                        mem.Read_U16(source_address + 0x0E);
              if ((line_lo_flags & 0x0200) == 0)
                continue;

              const u16 v0_index = mem.Read_U16(source_address + 0x00);
              const u16 v1_index = mem.Read_U16(source_address + 0x02);
              if (v0_index >= vert_count || v1_index >= vert_count)
                continue;
              const u32 live_flags = mem.Read_U32(live_address + 0x04);
              const u32 v0_address = ground_coll_vtx_ptr + static_cast<u32>(v0_index) * 0x18;
              const u32 v1_address = ground_coll_vtx_ptr + static_cast<u32>(v1_index) * 0x18;
              if (!first_ledge_line)
                ledge_lines_json += ",";
              first_ledge_line = false;
              ledge_lines_json += fmt::format(
                  "{{\"line_id\":{},\"source_address\":\"0x{:08x}\","
                  "\"live_map_line_ptr\":\"0x{:08x}\",\"live_flags\":{},"
                  "\"enabled\":{},\"empty\":{},\"hidden\":{},"
                  "\"v0_index\":{},\"v1_index\":{},"
                  "\"prev_id0\":{},\"next_id0\":{},\"prev_id1\":{},\"next_id1\":{},"
                  "\"hi_flags\":{},\"lo_flags\":{},"
                  "\"v0\":{{\"x\":{},\"y\":{}}},"
                  "\"v1\":{{\"x\":{},\"y\":{}}}}}",
                  index, source_address, live_map_line_ptr, live_flags,
                  (live_flags & 0x00010000) != 0 ? "true" : "false",
                  (live_flags & 0x00000080) != 0 ? "true" : "false",
                  (live_flags & 0x00040000) != 0 ? "true" : "false", v0_index, v1_index,
                  read_s16(source_address + 0x04), read_s16(source_address + 0x06),
                  read_s16(source_address + 0x08), read_s16(source_address + 0x0A), line_hi_flags,
                  line_lo_flags, JSONFiniteFloat(read_f32(v0_address + 0x08), 3),
                  JSONFiniteFloat(read_f32(v0_address + 0x0C), 3),
                  JSONFiniteFloat(read_f32(v1_address + 0x08), 3),
                  JSONFiniteFloat(read_f32(v1_address + 0x0C), 3));
            }
            ledge_lines_json += "]";

            collision_joints_json = "[";
            for (s32 index = 0; index < joint_count; ++index)
            {
              const u32 source_address = source_joints_ptr + static_cast<u32>(index) * 0x28;
              const u32 live_address = ground_coll_joint_ptr + static_cast<u32>(index) * 0x34;
              const u32 live_inner_ptr = mem.Read_U32(live_address + 0x04);
              if (index != 0)
                collision_joints_json += ",";
              collision_joints_json += fmt::format(
                  "{{\"joint_id\":{},\"source_address\":\"0x{:08x}\","
                  "\"live_inner_ptr\":\"0x{:08x}\",\"live_flags\":{},"
                  "\"enabled\":{},\"too_far\":{},\"hidden\":{},"
                  "\"floor_start\":{},\"floor_count\":{},"
                  "\"dynamic_start\":{},\"dynamic_count\":{},"
                  "\"source_bounds\":{{\"left\":{},\"bottom\":{},"
                  "\"right\":{},\"top\":{}}},"
                  "\"live_bounds\":{{\"left\":{},\"bottom\":{},"
                  "\"right\":{},\"top\":{}}}}}",
                  index, source_address, live_inner_ptr, mem.Read_U32(live_address + 0x08),
                  (mem.Read_U32(live_address + 0x08) & 0x00010000) != 0 ? "true" : "false",
                  (mem.Read_U32(live_address + 0x08) & 0x00001000) != 0 ? "true" : "false",
                  (mem.Read_U32(live_address + 0x08) & 0x00040000) != 0 ? "true" : "false",
                  read_s16(source_address + 0x00), read_s16(source_address + 0x02),
                  read_s16(source_address + 0x10), read_s16(source_address + 0x12),
                  JSONFiniteFloat(read_f32(source_address + 0x14), 3),
                  JSONFiniteFloat(read_f32(source_address + 0x18), 3),
                  JSONFiniteFloat(read_f32(source_address + 0x1C), 3),
                  JSONFiniteFloat(read_f32(source_address + 0x20), 3),
                  JSONFiniteFloat(read_f32(live_address + 0x10), 3),
                  JSONFiniteFloat(read_f32(live_address + 0x14), 3),
                  JSONFiniteFloat(read_f32(live_address + 0x18), 3),
                  JSONFiniteFloat(read_f32(live_address + 0x1C), 3));
            }
            collision_joints_json += "]";
          }

          const bool editor_workspace_active =
              valid_range(melee_offsets.custom_edit_ui_workspace_active, sizeof(u8)) &&
              mem.Read_U8(melee_offsets.custom_edit_ui_workspace_active) != 0;
          const bool authored_collision_changed =
              !active_stage_runtime_signature ||
              *active_stage_runtime_signature != collision_hash;
          const bool live_state_changed =
              !active_stage_runtime_live_state_hash ||
              *active_stage_runtime_live_state_hash != live_collision_hash;
          const bool live_validity_changed =
              !active_stage_runtime_live_state_valid ||
              *active_stage_runtime_live_state_valid != live_state_ok;
          const bool editor_live_refresh_due =
              live_state_changed && editor_workspace_active &&
              frame - active_stage_runtime_emit_frame >= 15;
          const bool should_emit_stage_runtime =
              signature_ok &&
              (authored_collision_changed || live_validity_changed ||
               editor_live_refresh_due ||
               frame - active_stage_runtime_emit_frame >= 600);
          if (should_emit_stage_runtime)
          {
            active_stage_runtime_signature = collision_hash;
            active_stage_runtime_live_state_hash = live_collision_hash;
            active_stage_runtime_live_state_valid = live_state_ok;
            active_stage_runtime_emit_frame = frame;
            EmitAgentTelemetry(
                "stage_runtime.state", frame,
                fmt::format(
                    "{{\"scene_key\":\"{}\",\"match_local_frame\":{},"
                    "\"stage_select_load_id\":{},\"internal_stage_id\":{},"
                    "\"stage_key\":{},\"custom_stage_sss_slot\":{},"
                    "\"custom_stage_dat_path\":{},\"stage_identity_latched\":{},"
                    "\"map_coll_data_ptr\":\"0x{:08x}\","
                    "\"source_verts_ptr\":\"0x{:08x}\","
                    "\"source_lines_ptr\":\"0x{:08x}\","
                    "\"source_joints_ptr\":\"0x{:08x}\","
                    "\"ground_coll_vtx_ptr\":\"0x{:08x}\","
                    "\"ground_coll_line_ptr\":\"0x{:08x}\","
                    "\"ground_coll_joint_ptr\":\"0x{:08x}\","
                    "\"live_state_valid\":{},"
                    "\"collision_signature\":{{\"schema\":\"{}\","
                    "\"algorithm\":\"{}\",\"hash\":\"{:016x}\","
                    "\"vertex_count\":{},\"line_count\":{},\"joint_count\":{},"
                    "\"floor_start\":{},\"floor_count\":{},"
                    "\"ceiling_start\":{},\"ceiling_count\":{},"
                    "\"right_wall_start\":{},\"right_wall_count\":{},"
                    "\"left_wall_start\":{},\"left_wall_count\":{},"
                    "\"dynamic_start\":{},\"dynamic_count\":{}}},"
                    "\"floor_lines\":{},\"ledge_lines\":{},\"collision_joints\":{}}}",
                    effective_match_scene_key, match_local_frame,
                    json_u8_or_null(latched_match_stage_select_load_id),
                    json_u8_or_null(latched_match_internal_stage_id),
                    json_string_or_null(match_stage_key),
                    json_u8_or_null(latched_match_custom_stage_sss_slot),
                    json_optional_string_or_null(latched_match_custom_stage_dat_path),
                    stage_identity_latched ? "true" : "false", map_coll_data_ptr,
                    source_verts_ptr, source_lines_ptr, source_joints_ptr, ground_coll_vtx_ptr,
                    ground_coll_line_ptr, ground_coll_joint_ptr,
                    live_state_ok ? "true" : "false",
                    kAgentCollisionSignatureSchema, kAgentCollisionSignatureAlgorithm,
                    collision_hash, vert_count, line_count, joint_count, floor_start,
                    floor_count, ceiling_start, ceiling_count, right_wall_start,
                    right_wall_count, left_wall_start, left_wall_count, dynamic_start,
                    dynamic_count, floor_lines_json, ledge_lines_json, collision_joints_json));
            AgentRuntimeEvent stage_runtime_event = {};
            stage_runtime_event.kind = "stage_runtime.state";
            stage_runtime_event.scene_key = effective_match_scene_key;
            stage_runtime_event.major = effective_match_major;
            stage_runtime_event.minor = effective_match_minor;
            stage_runtime_event.stage_identity_latched = stage_identity_latched;
            stage_runtime_event.custom_stage_dat_path = *latched_match_custom_stage_dat_path;
            if (latched_match_stage_select_load_id)
              stage_runtime_event.stage_select_load_id = *latched_match_stage_select_load_id;
            if (latched_match_internal_stage_id)
              stage_runtime_event.internal_stage_id = *latched_match_internal_stage_id;
            if (match_stage_key)
              stage_runtime_event.stage_key = match_stage_key;
            stage_runtime_event.custom_stage_sss_slot =
                static_cast<int>(*latched_match_custom_stage_sss_slot);
            runtime_events.push_back(stage_runtime_event);
          }
        }
      }

      if (!latched_match_custom_stage_sss_slot)
      {
        for (AgentStagePlatformSnapshot& snapshot : s_agent_stage_platform_snapshots)
          snapshot.valid = false;
      }

      if (latched_match_custom_stage_sss_slot &&
          melee_offsets.custom_stage_motion_count_by_sss_slot != 0 &&
          melee_offsets.custom_stage_motion_joint_by_sss_slot != 0 &&
          melee_offsets.ground_coll_vtx != 0 && melee_offsets.ground_coll_line != 0 &&
          melee_offsets.ground_coll_joint != 0)
      {
        const u8 custom_slot = *latched_match_custom_stage_sss_slot;
        u8 motion_count =
            mem.Read_U8(melee_offsets.custom_stage_motion_count_by_sss_slot + custom_slot);
        if (motion_count > 4)
          motion_count = 4;
        if (motion_count == 0)
        {
          for (AgentStagePlatformSnapshot& snapshot : s_agent_stage_platform_snapshots)
            snapshot.valid = false;
        }

        const u32 ground_coll_vtx = mem.Read_U32(melee_offsets.ground_coll_vtx);
        const u32 ground_coll_line = mem.Read_U32(melee_offsets.ground_coll_line);
        const u32 ground_coll_joint = mem.Read_U32(melee_offsets.ground_coll_joint);

        if (is_valid_ptr(ground_coll_vtx) && is_valid_ptr(ground_coll_line) &&
            is_valid_ptr(ground_coll_joint))
        {
          for (u8 motion_index = 0; motion_index < motion_count; ++motion_index)
          {
            const u32 motion_offset = static_cast<u32>(custom_slot) * 4 + motion_index;
            const u8 joint_index =
                mem.Read_U8(melee_offsets.custom_stage_motion_joint_by_sss_slot + motion_offset);
            const u16 period = melee_offsets.custom_stage_motion_period_by_sss_slot != 0 ?
                                   mem.Read_U16(melee_offsets.custom_stage_motion_period_by_sss_slot +
                                                motion_offset * 2) :
                                   0;
            const u16 phase = melee_offsets.custom_stage_motion_phase_by_sss_slot != 0 ?
                                  mem.Read_U16(melee_offsets.custom_stage_motion_phase_by_sss_slot +
                                               motion_offset * 2) :
                                  0;
            const float authored_start_x =
                melee_offsets.custom_stage_motion_start_x_by_sss_slot != 0 ?
                    read_f32(melee_offsets.custom_stage_motion_start_x_by_sss_slot +
                             motion_offset * 4) :
                    0.0f;
            const float authored_start_y =
                melee_offsets.custom_stage_motion_start_y_by_sss_slot != 0 ?
                    read_f32(melee_offsets.custom_stage_motion_start_y_by_sss_slot +
                             motion_offset * 4) :
                    0.0f;
            const float authored_end_x =
                melee_offsets.custom_stage_motion_end_x_by_sss_slot != 0 ?
                    read_f32(melee_offsets.custom_stage_motion_end_x_by_sss_slot +
                             motion_offset * 4) :
                    0.0f;
            const float authored_end_y =
                melee_offsets.custom_stage_motion_end_y_by_sss_slot != 0 ?
                    read_f32(melee_offsets.custom_stage_motion_end_y_by_sss_slot +
                             motion_offset * 4) :
                    0.0f;
            u8 point_count = 0;
            std::string path_points_json = "[]";
            if (melee_offsets.custom_stage_motion_point_count_by_sss_slot != 0 &&
                melee_offsets.custom_stage_motion_point_x_by_sss_slot != 0 &&
                melee_offsets.custom_stage_motion_point_y_by_sss_slot != 0)
            {
              point_count =
                  mem.Read_U8(melee_offsets.custom_stage_motion_point_count_by_sss_slot +
                              motion_offset);
              if (point_count > 4)
                point_count = 4;
              path_points_json = "[";
              for (u8 point_index = 0; point_index < point_count; ++point_index)
              {
                const u32 point_offset = motion_offset * 4 + point_index;
                const float point_x =
                    read_f32(melee_offsets.custom_stage_motion_point_x_by_sss_slot +
                             point_offset * 4);
                const float point_y =
                    read_f32(melee_offsets.custom_stage_motion_point_y_by_sss_slot +
                             point_offset * 4);
                if (point_index != 0)
                  path_points_json += ",";
                path_points_json +=
                    fmt::format("{{\"x\":{:.2f},\"y\":{:.2f}}}", point_x, point_y);
              }
              path_points_json += "]";
            }

            const u32 joint_addr = ground_coll_joint + static_cast<u32>(joint_index) * 0x34;
            if (!is_valid_ptr(joint_addr))
              continue;
            const u32 joint_inner = mem.Read_U32(joint_addr + 0x04);
            if (!is_valid_ptr(joint_inner))
              continue;
            const s16 floor_start = read_s16(joint_inner + 0x00);
            const s16 floor_count = read_s16(joint_inner + 0x02);
            const s16 dynamic_start = read_s16(joint_inner + 0x10);
            const s16 dynamic_count = read_s16(joint_inner + 0x12);
            const s16 vtx_start = read_s16(joint_inner + 0x24);
            const s16 vtx_count = read_s16(joint_inner + 0x26);
            if (floor_count <= 0 || floor_start < 0)
              continue;

            const u32 line_id = static_cast<u32>(floor_start);
            const u32 line_addr = ground_coll_line + line_id * 8;
            if (!is_valid_ptr(line_addr))
              continue;
            const u32 map_line = mem.Read_U32(line_addr);
            if (!is_valid_ptr(map_line))
              continue;
            const u16 v0_index = mem.Read_U16(map_line + 0x00);
            const u16 v1_index = mem.Read_U16(map_line + 0x02);
            const u32 line_flags = mem.Read_U32(line_addr + 0x04);
            const u16 map_hi_flags = mem.Read_U16(map_line + 0x0C);
            const u16 map_lo_flags = mem.Read_U16(map_line + 0x0E);

            const u32 v0_addr = ground_coll_vtx + static_cast<u32>(v0_index) * 0x18;
            const u32 v1_addr = ground_coll_vtx + static_cast<u32>(v1_index) * 0x18;
            if (!is_valid_ptr(v0_addr) || !is_valid_ptr(v1_addr))
              continue;
            const float v0_x = read_f32(v0_addr + 0x08);
            const float v0_y = read_f32(v0_addr + 0x0C);
            const float v1_x = read_f32(v1_addr + 0x08);
            const float v1_y = read_f32(v1_addr + 0x0C);
            const float prev_v0_x = read_f32(v0_addr + 0x10);
            const float prev_v0_y = read_f32(v0_addr + 0x14);
            const float prev_v1_x = read_f32(v1_addr + 0x10);
            const float prev_v1_y = read_f32(v1_addr + 0x14);
            const float center_x = (v0_x + v1_x) * 0.5f;
            const float center_y = (v0_y + v1_y) * 0.5f;
            const float prev_center_x = (prev_v0_x + prev_v1_x) * 0.5f;
            const float prev_center_y = (prev_v0_y + prev_v1_y) * 0.5f;
            if (motion_index < s_agent_stage_platform_snapshots.size())
            {
              s_agent_stage_platform_snapshots[motion_index] = {
                  true, frame, custom_slot, motion_index, center_x, center_y};
            }

            if (frame % 15 == 0)
            {
              AgentRuntimeEvent platform_event = {};
              platform_event.kind = "stage_platform.state";
              platform_event.scene_key = effective_match_scene_key;
              platform_event.major = effective_match_major;
              platform_event.minor = effective_match_minor;
              platform_event.stage_identity_latched = stage_identity_latched;
              if (latched_match_stage_select_load_id)
                platform_event.stage_select_load_id = *latched_match_stage_select_load_id;
              if (latched_match_internal_stage_id)
                platform_event.internal_stage_id = *latched_match_internal_stage_id;
              if (latched_match_custom_stage_dat_path)
                platform_event.custom_stage_dat_path = *latched_match_custom_stage_dat_path;
              platform_event.custom_stage_sss_slot = static_cast<int>(custom_slot);
              platform_event.motion_index = static_cast<int>(motion_index);
              platform_event.line_id = static_cast<int>(line_id);
              runtime_events.push_back(platform_event);
              EmitAgentTelemetry(
                  "stage_platform.state", frame,
                  fmt::format("{{\"scene_key\":\"{}\",\"stage_select_load_id\":{},"
                              "\"internal_stage_id\":{},\"custom_stage_dat_path\":{},"
                              "\"stage_identity_latched\":{},\"custom_stage_sss_slot\":{},"
                              "\"motion_index\":{},\"joint_index\":{},"
                              "\"line_id\":{},\"floor_start\":{},\"floor_count\":{},"
                              "\"dynamic_start\":{},\"dynamic_count\":{},\"vtx_start\":{},"
                              "\"vtx_count\":{},\"line_flags\":{},\"map_hi_flags\":{},"
                              "\"map_lo_flags\":{},\"period\":{},\"phase\":{},\"point_count\":{},"
                              "\"path_points\":{},"
                              "\"authored_start\":{{\"x\":{:.2f},\"y\":{:.2f}}},"
                              "\"authored_end\":{{\"x\":{:.2f},\"y\":{:.2f}}},"
                              "\"v0\":{{\"x\":{:.2f},\"y\":{:.2f}}},"
                              "\"v1\":{{\"x\":{:.2f},\"y\":{:.2f}}},"
                              "\"center\":{{\"x\":{:.2f},\"y\":{:.2f}}},"
                              "\"prev_center\":{{\"x\":{:.2f},\"y\":{:.2f}}},"
                              "\"delta\":{{\"x\":{:.4f},\"y\":{:.4f}}}}}",
                              effective_match_scene_key,
                              json_u8_or_null(latched_match_stage_select_load_id),
                              json_u8_or_null(latched_match_internal_stage_id),
                              json_optional_string_or_null(latched_match_custom_stage_dat_path),
                              stage_identity_latched ? "true" : "false", custom_slot, motion_index,
                              joint_index, line_id, floor_start, floor_count, dynamic_start,
                              dynamic_count, vtx_start, vtx_count, line_flags, map_hi_flags,
                              map_lo_flags, period, phase, point_count, path_points_json,
                              authored_start_x, authored_start_y, authored_end_x, authored_end_y,
                              v0_x, v0_y, v1_x, v1_y, center_x, center_y, prev_center_x,
                              prev_center_y, center_x - prev_center_x, center_y - prev_center_y));
            }
          }
        }
      }
    }
    else
    {
      for (AgentStagePlatformSnapshot& snapshot : s_agent_stage_platform_snapshots)
        snapshot.valid = false;
      for (AgentCollisionLineSnapshot& snapshot : s_agent_collision_line_snapshots)
        snapshot.valid = false;
      for (AgentExternalVisualSnapshot& snapshot : s_agent_external_visual_snapshots)
        snapshot.valid = false;
      active_match_scene_key = nullptr;
      match_start_frame = 0;
      active_stage_runtime_signature.reset();
      active_stage_runtime_live_state_hash.reset();
      active_stage_runtime_live_state_valid.reset();
      active_stage_runtime_emit_frame = 0;
    }

	    const bool scene_changed = heart != prev_heart || heart2 != prev_heart2 ||
	                               css_state != prev_css || p1_entity != prev_p1 ||
	                               p2_entity != prev_p2;
    if (melee_offsets.stage_music_ui_state != 0 &&
        melee_offsets.stage_music_preview_stops != 0 && frame % 15 == 0)
    {
      const u8 count = std::min<u8>(16, mem.Read_U8(melee_offsets.stage_music_ui_count));
      std::string keys = "[";
      for (u8 i = 0; i < count; ++i)
      {
        if (i != 0) keys += ',';
        keys += fmt::format("{}", mem.Read_U32(melee_offsets.stage_music_ui_keys + i * 4));
      }
      keys += ']';
      EmitAgentTelemetry("stage_music.state", frame,
          fmt::format("{{\"ui_state\":{},\"mode\":{},\"count\":{},\"cursor\":{},"
                      "\"stage_id\":{},\"result\":{},\"track_keys\":{},"
                      "\"selected_stage_id\":{},\"selected_mode\":{},\"selected_count\":{},"
                      "\"preview_key\":{},\"preview_music_id\":{},\"preview_starts\":{},"
                      "\"preview_stops\":{},\"match_music_id\":{}}}",
              mem.Read_U8(melee_offsets.stage_music_ui_state),
              mem.Read_U8(melee_offsets.stage_music_ui_mode), count,
              mem.Read_U16(melee_offsets.stage_music_ui_cursor),
              mem.Read_U32(melee_offsets.stage_music_ui_stage_id),
              static_cast<s32>(mem.Read_U32(melee_offsets.stage_music_ui_result)), keys,
              mem.Read_U32(melee_offsets.stage_music_selected_stage_id),
              mem.Read_U8(melee_offsets.stage_music_selected_mode),
              mem.Read_U8(melee_offsets.stage_music_selected_count),
              mem.Read_U32(melee_offsets.stage_music_preview_key),
              static_cast<s16>(mem.Read_U16(melee_offsets.stage_music_preview_id)),
              mem.Read_U32(melee_offsets.stage_music_preview_starts),
              mem.Read_U32(melee_offsets.stage_music_preview_stops),
              static_cast<s16>(mem.Read_U16(melee_offsets.custom_stage_music_last_id))));
    }
    std::string sss_catalog_json = "null";
    if (sss_catalog_available)
    {
      std::string ids = "[";
      std::string assets = "[";
      std::string random_enabled = "[";
      std::string folders = "[";
      std::string pages = "[";
      std::string slots = "[";
      for (u16 index = 0; index < sss_catalog_count; ++index)
      {
        if (index != 0) { ids += ","; assets += ","; random_enabled += ",";
                          folders += ","; pages += ","; slots += ","; }
        folders += sss_folder_mapping_available ?
            fmt::format("{}", mem.Read_U8(melee_offsets.custom_stage_sss_catalog_folder + index)) : "null";
        pages += fmt::format("{}", sss_folder_mapping_available ?
            mem.Read_U8(melee_offsets.custom_stage_sss_catalog_page + index) : index / sss_logical_slots_per_page);
        slots += fmt::format("{}", sss_folder_mapping_available ?
            mem.Read_U8(melee_offsets.custom_stage_sss_catalog_slot + index) : index % sss_logical_slots_per_page);
        ids += fmt::format("{}", mem.Read_U32(melee_offsets.custom_stage_sss_catalog_id + index * 4));
        assets += fmt::format("{}", mem.Read_U16(melee_offsets.custom_stage_sss_catalog_asset + index * 2));
        random_enabled += melee_offsets.custom_stage_sss_catalog_random_enabled == 0 ||
            mem.Read_U8(melee_offsets.custom_stage_sss_catalog_random_enabled + index) != 0 ? "true" : "false";
      }
      ids += "]"; assets += "]"; random_enabled += "]";
      folders += "]"; pages += "]"; slots += "]";
      sss_catalog_json = fmt::format(
          "{{\"count\":{},\"status\":{},\"result\":{},\"revision\":{},"
          "\"manage_state\":{},\"manage_action\":{},\"controller\":{},"
          "\"selection_id\":{},\"selected_logical_id\":{},\"ids\":{},\"assets\":{},"
          "\"slots_per_page\":{},\"grid_columns\":{},\"grabbed_stage_id\":{},"
          "\"grab_index\":{},\"random_pool_count\":{},\"random_enabled\":{},"
          "\"folder_mapping\":{},\"folders\":{},\"pages\":{},\"slots\":{}}}",
          sss_catalog_count,
          mem.Read_U8(melee_offsets.custom_stage_sss_catalog_status),
          static_cast<s32>(mem.Read_U32(melee_offsets.custom_stage_sss_catalog_result)),
          mem.Read_U32(melee_offsets.custom_stage_sss_catalog_revision),
          mem.Read_U8(melee_offsets.custom_stage_sss_manage_state),
          mem.Read_U8(melee_offsets.custom_stage_sss_manage_action),
          static_cast<s8>(mem.Read_U8(melee_offsets.custom_stage_sss_manage_controller)),
          mem.Read_U32(melee_offsets.custom_stage_sss_manage_selection_id),
          mem.Read_U32(melee_offsets.custom_stage_sss_selected_logical_id), ids, assets,
          sss_logical_slots_per_page,
          melee_offsets.custom_stage_sss_grid_columns ? mem.Read_U8(melee_offsets.custom_stage_sss_grid_columns) : 0,
          melee_offsets.custom_stage_sss_grabbed_stage_id ? mem.Read_U32(melee_offsets.custom_stage_sss_grabbed_stage_id) : 0,
          melee_offsets.custom_stage_sss_grab_index ? mem.Read_U16(melee_offsets.custom_stage_sss_grab_index) : 0,
          melee_offsets.custom_stage_sss_random_pool_count ? mem.Read_U16(melee_offsets.custom_stage_sss_random_pool_count) : sss_catalog_count,
          random_enabled, sss_folder_mapping_available ? "true" : "false", folders, pages, slots);
    }
	    const bool stage_select_changed =
	        (sss_catalog_available && sss_ready && frame % 15 == 0) ||
          sss_ptr != prev_sss_ptr || sss_slot != prev_sss_slot ||
	        sss_confirm != prev_sss_confirm || sss_force != prev_sss_force ||
	        sss_start != prev_sss_start || sss_lockout != prev_sss_lockout ||
          custom_stage_sss_current_page != prev_sss_page ||
          custom_stage_random_menu_page != prev_sss_random_menu_page ||
          sss_stage_select_load_id != prev_sss_stage_select_load_id ||
          sss_cursor_x != prev_sss_cursor_x || sss_cursor_y != prev_sss_cursor_y ||
          sss_cursor_world_x_bits != prev_sss_cursor_world_x_bits ||
          sss_cursor_world_y_bits != prev_sss_cursor_world_y_bits ||
          sss_selected_slot_world_x_bits != prev_sss_selected_slot_world_x_bits ||
          sss_selected_slot_world_y_bits != prev_sss_selected_slot_world_y_bits ||
          sss_cursor_snap_delta_x_bits != prev_sss_cursor_snap_delta_x_bits ||
          sss_cursor_snap_delta_y_bits != prev_sss_cursor_snap_delta_y_bits ||
          sss_cursor_snap_applied != prev_sss_cursor_snap_applied ||
          sss_object_state_0 != prev_sss_object_state_0 ||
          sss_object_state_1 != prev_sss_object_state_1 ||
          sss_object_state_2 != prev_sss_object_state_2 ||
          sss_object_window_hex != prev_sss_object_window_hex ||
          sss_trigger_word != prev_sss_trigger_word ||
          sss_move_latch != prev_sss_move_latch ||
          sss_confirm_latch != prev_sss_confirm_latch ||
          sss_slot_visibility_raw != prev_sss_slot_visibility_raw ||
          sss_accept_gate_satisfied != (prev_sss_accept_gate != 0) ||
          scene_pending != prev_sss_scene_pending_raw ||
          pending_major != prev_sss_pending_major_raw ||
          pending_minor != prev_sss_pending_minor_raw ||
          minor_scene_leave_latch != prev_minor_scene_leave_latch;

	    if (scene_changed)
	    {
      // Also read bytes game_state+8..F for more context.
      const u32 h8 = mem.Read_U32(melee_offsets.game_state + 0x08);
      const u32 h12 = mem.Read_U32(melee_offsets.game_state + 0x0C);
      WARN_LOG_FMT(BOOT, "[F{:>5}] STATE: heart={:02x}.{:02x}.{:02x}.{:02x} "
                   "+4={:02x}.{:02x}.{:02x}.{:02x} +8={:08x} +C={:08x} css={:08x} "
                   "p1={:08x} p2={:08x} sss_slot={:02x}",
                   frame,
                   (heart >> 24) & 0xFF, (heart >> 16) & 0xFF,
                   (heart >> 8) & 0xFF, heart & 0xFF,
                   (heart2 >> 24) & 0xFF, (heart2 >> 16) & 0xFF,
                   (heart2 >> 8) & 0xFF, heart2 & 0xFF,
                   h8, h12, css_state, p1_entity, p2_entity, sss_slot);
      WARN_LOG_FMT(BOOT,
                   "[F{:>5}] SCENE: major={:02x}({}) pending_major={:02x} prev_major={:02x}({}) "
                   "minor={:02x}({}) prev_minor={:02x}({}) pending_minor={:02x} "
                   "decoded_pending_minor={} leave_latch={:08x}",
                   frame, curr_major, MajorSceneName(curr_major), pending_major, prev_major,
                   MajorSceneName(prev_major), curr_minor, MinorSceneName(curr_minor), prev_minor,
                   MinorSceneName(prev_minor), pending_minor,
                   decoded_pending_minor ? fmt::format("{:02x}", *decoded_pending_minor) : "--",
                   minor_scene_leave_latch);
	      EmitAgentTelemetry(
	          "scene.changed", frame,
          fmt::format(
              "{{\"current\":{{\"major\":{},\"major_name\":\"{}\",\"minor\":{},"
              "\"minor_name\":\"{}\",\"scene_key\":\"{}\"}},"
              "\"previous\":{{\"major\":{},\"major_name\":\"{}\",\"minor\":{},"
              "\"minor_name\":\"{}\",\"scene_key\":\"{}\"}},"
              "\"pending\":{{\"major\":{},\"minor_raw\":{},\"minor\":{},\"active\":{}}},"
              "\"custom_stage\":{{\"preview_flag\":{},\"auto_start_request_raw\":{},"
              "\"auto_start_reason_raw\":{},\"auto_start_enabled\":{},"
              "\"visibility_override_enabled\":{},\"visible_slot_count\":{},"
              "\"single_visible_slot\":{}}},"
              "\"active_minor_scene\":{{\"table_key\":{},\"scene_key\":{}}},"
              "\"game_state_data_callback\":{{\"ptr\":{},\"key\":{},"
              "\"lbcard_probe_raw\":{},\"lbcard_change_flag_raw\":{},"
              "\"lbcard_state_raw\":{},\"lbcard_request_pending_raw\":{},"
              "\"lbcard_async_state_raw\":{},\"lbcard_error_latch_raw\":{},"
              "\"lbcard_callback_major_raw\":{},\"lbcard_callback_major_key\":{},"
              "\"lbcard_enabled\":{}}},"
              "\"minor_scene_info_candidates\":{{\"legacy\":{},\"map\":{}}},"
              "\"current_major_previous_minor\":{{\"major\":{},\"major_name\":\"{}\","
              "\"minor\":{},\"minor_name\":\"{}\",\"scene_key\":{}}},"
              "\"scene_pending\":{},\"minor_scene_leave_latch_raw\":{},"
              "\"css_state_raw\":\"0x{:08x}\","
              "\"sss_slot_index\":{},\"sss_slot_kind\":\"{}\","
              "\"stage_select_load_id\":{},\"internal_stage_id\":{},"
              "\"sss_cursor_x\":{},\"sss_cursor_y\":{},\"raw_heart\":\"0x{:08x}\","
              "\"raw_heart2\":\"0x{:08x}\"}}",
              curr_major, MajorSceneName(curr_major), curr_minor, MinorSceneName(curr_minor),
	              curr_scene_key ? curr_scene_key : "", prev_major, MajorSceneName(prev_major),
	              prev_minor, MinorSceneName(prev_minor), prev_scene_key ? prev_scene_key : "",
	              pending_major, pending_minor, json_u8_or_null(decoded_pending_minor),
	              scene_pending != 0 ? "true" : "false", custom_stage_preview_flag_0,
                custom_stage_auto_start_request, custom_stage_auto_start_reason,
                custom_stage_auto_start_enabled ? "true" : "false",
                custom_stage_visibility_sentinel != 0xFF ? "true" : "false",
                custom_stage_visible_slot_count,
                json_u8_or_null(custom_stage_single_visible_slot),
                json_string_or_null(active_minor_scene_table_key),
                json_string_or_null(active_minor_scene_key),
                json_pointer_or_null(game_state_data_callback),
                json_string_or_null(game_state_data_callback_key), lbcard_probe_raw,
                lbcard_change_flag_raw, lbcard_state_raw, lbcard_request_pending_raw,
                lbcard_async_state_raw, lbcard_error_latch_raw, lbcard_callback_major_raw,
                json_string_or_null(lbcard_callback_major_key),
                lbcard_enabled ? "true" : "false",
                minor_scene_info_candidate_json(legacy_minor_scene_info),
                minor_scene_info_candidate_json(map_minor_scene_info), curr_major,
                MajorSceneName(curr_major), prev_minor, MinorSceneName(prev_minor),
                json_string_or_null(current_major_previous_minor_scene_key), scene_pending,
                minor_scene_leave_latch, css_state, sss_slot, EscapeJSONString(sss_slot_kind),
              json_u8_or_null(sss_stage_select_load_id), json_u8_or_null(sss_internal_stage_id),
              static_cast<int>(sss_cursor_x), static_cast<int>(sss_cursor_y), heart, heart2));
	      AgentRuntimeEvent event = {};
	      event.kind = "scene.changed";
	      if (curr_scene_key)
	        event.scene_key = curr_scene_key;
	      event.major = curr_major;
	      event.minor = curr_minor;
	      runtime_events.push_back(event);
	      prev_heart = heart; prev_heart2 = heart2; prev_css = css_state;
	      prev_p1 = p1_entity; prev_p2 = p2_entity;
	    }

    if (is_css_scene && character_select_changed)
    {
      const bool trophy_offsets_present = melee_offsets.custom_trophy_unlock_enabled != 0 &&
                                          melee_offsets.custom_trophy_owned_count != 0 &&
                                          melee_offsets.custom_trophy_pending_notice_count != 0;
      const std::string trophies_json = trophy_offsets_present ?
          fmt::format("{{\"offsets_present\":true,\"unlock_enabled\":{},\"owned_count\":{},"
                      "\"pending_notice_count\":{}}}",
                      mem.Read_U8(melee_offsets.custom_trophy_unlock_enabled) != 0 ? "true" : "false",
                      mem.Read_U16(melee_offsets.custom_trophy_owned_count),
                      mem.Read_U16(melee_offsets.custom_trophy_pending_notice_count)) :
          "{\"offsets_present\":false,\"unlock_enabled\":null,\"owned_count\":null,\"pending_notice_count\":null}";
      WARN_LOG_FMT(BOOT,
                   "[F{:>5}] CSS: menu={} ptr={:08x} doors={} state={:08x} ready={} pending={} "
                   "transition={} match_type={:02x} active_ports=({}, {})",
                   frame, css_menu_key ? css_menu_key : "", css_ptr, css_door_count, css_state,
                   css_ready ? "true" : "false", scene_pending, css_transition_state,
                   css_match_type, css_active_port_1, css_active_port_2);
      EmitAgentTelemetry(
          "character_select.state", frame,
          fmt::format(
              "{{\"menu_key\":\"{}\",\"scene_key\":\"{}\",\"major\":{},\"minor\":{},"
              "\"css_state_raw\":\"0x{:08x}\",\"css_ptr\":\"0x{:08x}\",\"door_count\":{},"
              "\"ready\":{},\"scene_pending\":{},\"transition_state\":\"{}\","
              "\"match_type\":{},\"match_type_key\":{},\"css_pending_scene_change\":{},"
              "\"css_transition_request_raw\":{},"
              "\"start_enabled\":{},\"start_actionable\":{},\"active_port_1\":{},"
              "\"active_port_2\":{},\"active_hand_count\":{},\"active_hand_port\":{},"
              "\"hand_region_key\":{},\"hand_holding\":{},\"hand_target_kind\":{},"
              "\"hand_target_port\":{},\"tag_menu_active\":{},\"tag_menu_open\":{},"
              "\"tag_menu_port\":{},\"tag_menu_state_key\":{},\"focus_mode_key\":{},"
              "\"ports\":{},\"cursors\":{},\"tag_focus\":{},\"trophies\":{}}}",
              css_menu_key ? css_menu_key : "", curr_scene_key ? curr_scene_key : "",
              curr_major, curr_minor, css_state, css_ptr, css_door_count,
              css_ready ? "true" : "false", scene_pending,
              EscapeJSONString(css_transition_state), css_match_type,
              json_string_or_null(CSSMatchTypeKey(css_match_type)), css_pending_scene_change,
              css_transition_request,
              css_start_enabled ? "true" : "false", start_actionable ? "true" : "false",
              static_cast<int>(css_active_port_1), static_cast<int>(css_active_port_2),
              active_hand_count, json_u8_or_null(active_hand_port),
              json_string_or_null(hand_region_key), hand_holding ? "true" : "false",
              json_string_or_null(hand_target_kind), json_u8_or_null(hand_target_port),
              tag_menu_active ? "true" : "false", tag_menu_open ? "true" : "false",
              json_u8_or_null(tag_menu_port), json_string_or_null(tag_menu_state_key),
              json_string_or_null(focus_mode_key),
              css_ports_json, css_cursors_json, css_tag_focus_json, trophies_json));
      AgentRuntimeEvent event = {};
      event.kind = "character_select.state";
      if (curr_scene_key)
        event.scene_key = curr_scene_key;
      if (css_menu_key)
        event.menu_key = css_menu_key;
      event.major = curr_major;
      event.minor = curr_minor;
      event.ready = css_ready;
      runtime_events.push_back(event);
    }

    if (is_css_scene)
    {
      prev_css_event_state = css_state;
      prev_css_event_ptr = css_ptr;
      prev_css_event_door_count = css_door_count;
      prev_css_match_type = css_match_type;
      prev_css_pending_scene_change = css_pending_scene_change;
      prev_css_transition_request = css_transition_request;
      prev_css_start_enabled = css_start_enabled ? 1 : 0;
      prev_css_active_port_1 = css_active_port_1;
      prev_css_active_port_2 = css_active_port_2;
      for (size_t port_index = 0; port_index < css_port_character_kind.size(); ++port_index)
      {
        prev_css_port_character_kind[port_index] = css_port_character_kind[port_index];
        prev_css_port_slot_type[port_index] = css_port_slot_type[port_index];
        prev_css_port_color[port_index] = css_port_color[port_index];
        prev_css_port_slot[port_index] = css_port_slot[port_index];
        prev_css_door_state[port_index] = css_door_state[port_index];
        prev_css_cursor_ptr[port_index] = css_cursor_ptr[port_index];
        prev_css_cursor_state[port_index] = css_cursor_state[port_index];
        prev_css_cursor_grab[port_index] = css_cursor_grab[port_index];
        prev_css_cursor_x_bits[port_index] = css_cursor_x_bits[port_index];
        prev_css_cursor_y_bits[port_index] = css_cursor_y_bits[port_index];
        prev_css_tag_data_ptr[port_index] = css_tag_data_ptr[port_index];
        prev_css_tag_state[port_index] = css_tag_state[port_index];
      }
    }
    else
    {
      prev_css_event_state = 0xFFFFFFFF;
      prev_css_event_ptr = 0xFFFFFFFF;
      prev_css_event_door_count = 0xFF;
      prev_css_match_type = 0xFF;
      prev_css_pending_scene_change = 0xFF;
      prev_css_transition_request = 0xFF;
      prev_css_start_enabled = 0xFF;
      prev_css_active_port_1 = -1;
      prev_css_active_port_2 = -1;
      std::fill(std::begin(prev_css_port_character_kind), std::end(prev_css_port_character_kind),
                static_cast<s8>(-1));
      std::fill(std::begin(prev_css_port_slot_type), std::end(prev_css_port_slot_type), 0xFF);
      std::fill(std::begin(prev_css_port_color), std::end(prev_css_port_color), 0xFF);
      std::fill(std::begin(prev_css_port_slot), std::end(prev_css_port_slot), 0xFF);
      std::fill(std::begin(prev_css_door_state), std::end(prev_css_door_state), 0xFF);
      std::fill(std::begin(prev_css_cursor_ptr), std::end(prev_css_cursor_ptr), 0U);
      std::fill(std::begin(prev_css_cursor_state), std::end(prev_css_cursor_state), 0xFF);
      std::fill(std::begin(prev_css_cursor_grab), std::end(prev_css_cursor_grab), 0xFF);
      std::fill(std::begin(prev_css_cursor_x_bits), std::end(prev_css_cursor_x_bits), 0U);
      std::fill(std::begin(prev_css_cursor_y_bits), std::end(prev_css_cursor_y_bits), 0U);
      std::fill(std::begin(prev_css_tag_data_ptr), std::end(prev_css_tag_data_ptr), 0U);
      std::fill(std::begin(prev_css_tag_state), std::end(prev_css_tag_state), 0xFF);
    }

    if (active_main_menu_flow)
    {
      prev_main_menu_source_address = active_main_menu_flow->base_address;
      prev_main_menu_kind = active_main_menu_flow->cur_menu;
      prev_main_menu_prev_kind = active_main_menu_flow->prev_menu;
      prev_main_menu_hovered_selection = active_main_menu_flow->hovered_selection;
      prev_main_menu_confirmed_selection = active_main_menu_flow->confirmed_selection;
      prev_main_menu_entering = active_main_menu_flow->entering_menu;
      prev_main_menu_scene_pending = scene_pending;
      prev_main_menu_buttons = active_main_menu_flow->buttons;
      prev_custom_settings_menu_open = custom_settings_menu_open;
      prev_retro_melee_enabled = retro_melee_enabled;
      prev_randomized_stage_music_enabled = randomized_stage_music_enabled;
    }
    else
    {
      prev_main_menu_source_address = 0;
      prev_main_menu_kind = 0xFF;
      prev_main_menu_prev_kind = 0xFF;
      prev_main_menu_hovered_selection = 0xFFFF;
      prev_main_menu_confirmed_selection = 0xFF;
      prev_main_menu_entering = 0xFF;
      prev_main_menu_scene_pending = 0xFF;
      prev_main_menu_buttons = 0;
      prev_custom_settings_menu_open = 0xFF;
      prev_retro_melee_enabled = 0xFF;
      prev_randomized_stage_music_enabled = 0xFF;
    }

    for (size_t ready_index = 0; ready_index < ready_states.size(); ++ready_index)
    {
      const auto& [ready_key, is_ready] = ready_states[ready_index];
	      if (is_ready && !ready_edge_seen[ready_index])
	      {
	        AgentRuntimeEvent event = {};
	        event.kind = "menu.ready";
	        event.menu_key = ready_key;
	        if (curr_scene_key)
	          event.scene_key = curr_scene_key;
	        event.major = curr_major;
	        event.minor = curr_minor;
	        runtime_events.push_back(event);
	        EmitAgentTelemetry(
	            "menu.ready", frame,
            fmt::format(
                "{{\"menu_key\":\"{}\",\"scene\":{{\"major\":{},\"major_name\":\"{}\","
                "\"minor\":{},\"minor_name\":\"{}\",\"scene_key\":\"{}\"}},"
                "\"detectors\":{{\"scene_pending\":{},\"css_ptr\":\"0x{:08x}\","
                "\"css_door_count\":{},\"sss_ptr\":\"0x{:08x}\",\"sss_lockout\":{}}}}}",
                ready_key, curr_major, MajorSceneName(curr_major), curr_minor,
                MinorSceneName(curr_minor), curr_scene_key ? curr_scene_key : "", scene_pending,
                css_ptr, css_door_count, sss_ptr, sss_lockout));
      }
	      ready_edge_seen[ready_index] = is_ready;
	    }

    if (custom_stage_metadata_available &&
        custom_stage_metadata_hash != prev_custom_stage_metadata_hash)
    {
      const std::string custom_stage_metadata_slots_json =
          build_custom_stage_metadata_slots_json();
      const std::string custom_stage_layout_json = build_custom_stage_layout_json();
      EmitAgentTelemetry(
          "stage_select.custom_metadata", frame,
          fmt::format(
              "{{\"schema\":\"{}\",\"menu_key\":\"{}\",\"scene_key\":\"{}\","
              "\"major\":{},\"minor\":{},\"ready\":true,"
              "\"custom_stage_visibility_override_enabled\":true,"
              "\"slot_count\":{},\"visible_slot_count\":{},"
              "\"page_count\":{},\"page_index\":{},\"random_menu_page\":{},"
              "\"metadata_signature\":{{\"algorithm\":\"{}\",\"hash\":\"{}\"}},"
              "\"thumbnail_texture\":{{\"format\":\"gx_cmpr_tiled_8x8\","
              "\"width\":64,\"height\":56,\"size\":{},\"hash_algorithm\":\"sha1\"}},"
              "\"slots\":{},\"slot_layout\":{}}}",
              kCustomStageMetadataSchema, sss_menu_key ? sss_menu_key : "",
              curr_scene_key ? curr_scene_key : "", curr_major, curr_minor,
              kCustomStageSlotCount, custom_stage_visible_slot_count,
              custom_stage_sss_page_count, custom_stage_sss_current_page,
              custom_stage_random_menu_page,
              kCustomStageMetadataHashAlgorithm, AgentHex64(custom_stage_metadata_hash),
              kCustomStageThumbnailBytes, custom_stage_metadata_slots_json,
              custom_stage_layout_json));
      prev_custom_stage_metadata_hash = custom_stage_metadata_hash;
    }
    else if (!custom_stage_metadata_available)
    {
      prev_custom_stage_metadata_hash = 0;
    }

	    if (stage_select_changed)
	    {
      WARN_LOG_FMT(BOOT,
                   "[F{:>5}] SSS: ptr={:08x} slot={:02x} kind={} load={} stage={} confirm={:02x} "
                   "force={:02x} start={:02x} local=({},{},{}) window={} trigger={:08x} "
                   "latches=({:02x},{:02x}) vis={} gate={} pending_minor={} leave_latch={:08x}",
                   frame, sss_ptr, sss_slot, sss_slot_kind,
                   sss_stage_select_load_id ? fmt::format("{:02x}", *sss_stage_select_load_id) :
                                              "--",
                   sss_internal_stage_id ? fmt::format("{:02x}", *sss_internal_stage_id) : "--",
                   sss_confirm, sss_force, sss_start,
                   sss_object_state_0 ? fmt::format("{:02x}", *sss_object_state_0) : "--",
                   sss_object_state_1 ? fmt::format("{:02x}", *sss_object_state_1) : "--",
                   sss_object_state_2 ? fmt::format("{:02x}", *sss_object_state_2) : "--",
                   sss_object_window_hex ? *sss_object_window_hex : "--", sss_trigger_word,
                   sss_move_latch, sss_confirm_latch,
                   sss_slot_visibility_raw ? fmt::format("{:02x}", *sss_slot_visibility_raw) : "--",
                   sss_accept_gate_satisfied ? "true" : "false",
                   decoded_pending_minor ? fmt::format("{:02x}", *decoded_pending_minor) : "--",
                   minor_scene_leave_latch);
      WARN_LOG_FMT(BOOT,
                   "[F{:>5}] SSS_MINOR_INFO: legacy={} load={} leave={} decide={} | map={} "
                   "load={} leave={} decide={}",
                   frame,
                   legacy_minor_scene_info.class_id ? fmt::format("{:02x}", *legacy_minor_scene_info.class_id) :
                                                      "--",
                   is_valid_ptr(legacy_minor_scene_info.load_data) ?
                       fmt::format("{:08x}", legacy_minor_scene_info.load_data) :
                       "--",
                   is_valid_ptr(legacy_minor_scene_info.leave_data) ?
                       fmt::format("{:08x}", legacy_minor_scene_info.leave_data) :
                       "--",
                   is_valid_ptr(legacy_minor_scene_info.decide_ptr) ?
                       fmt::format("{:08x}", legacy_minor_scene_info.decide_ptr) :
                       "--",
                   map_minor_scene_info.class_id ? fmt::format("{:02x}", *map_minor_scene_info.class_id) :
                                                   "--",
                   is_valid_ptr(map_minor_scene_info.load_data) ?
                       fmt::format("{:08x}", map_minor_scene_info.load_data) :
                       "--",
                   is_valid_ptr(map_minor_scene_info.leave_data) ?
                       fmt::format("{:08x}", map_minor_scene_info.leave_data) :
                       "--",
                   is_valid_ptr(map_minor_scene_info.decide_ptr) ?
                       fmt::format("{:08x}", map_minor_scene_info.decide_ptr) :
                       "--");
      WARN_LOG_FMT(BOOT,
                   "[F{:>5}] SCENE_DATA: callback={} probe={} change={} state={} request={} "
                   "async={} error={} callback_major={:02x} enabled={}",
                   frame,
                   is_valid_ptr(game_state_data_callback) ?
                       fmt::format("{:08x}", game_state_data_callback) :
                       "--",
                   lbcard_probe_raw, lbcard_change_flag_raw, lbcard_state_raw,
                   lbcard_request_pending_raw, lbcard_async_state_raw, lbcard_error_latch_raw,
                   lbcard_callback_major_raw, lbcard_enabled ? "true" : "false");
      EmitAgentTelemetry(
          "stage_select.state", frame,
          fmt::format(
              "{{\"menu_key\":\"{}\",\"sss_ptr\":\"0x{:08x}\",\"slot_index\":{},"
              "\"slot_kind\":\"{}\",\"stage_select_load_id\":{},\"internal_stage_id\":{},"
              "\"confirm\":{},\"force\":{},\"start\":{},\"cursor_x\":{},\"cursor_y\":{},"
              "\"cursor_world_x\":{},\"cursor_world_y\":{},"
              "\"selected_slot_world_x\":{},\"selected_slot_world_y\":{},"
              "\"cursor_snap_delta_x\":{},\"cursor_snap_delta_y\":{},"
              "\"cursor_snap_applied\":{},"
              "\"object_state_0\":{},\"object_state_1\":{},\"object_state_2\":{},"
              "\"object_window_hex\":{},\"trigger_word_raw\":\"0x{:08x}\","
              "\"trigger_has_a\":{},\"trigger_has_start\":{},"
              "\"move_latch_raw\":{},\"confirm_latch_raw\":{},"
              "\"slot_visibility_raw\":{},\"accept_gate_satisfied\":{},"
              "\"scene_pending_raw\":{},\"pending_major_raw\":{},\"pending_minor_raw\":{},"
              "\"pending_minor\":{},\"minor_scene_leave_latch_raw\":{},"
              "\"custom_stage_preview_flag\":{},\"custom_stage_auto_start_request_raw\":{},"
              "\"custom_stage_auto_start_reason_raw\":{},\"custom_stage_auto_start_enabled\":{},"
              "\"custom_stage_hover_sss_slot\":{},"
              "\"custom_stage_selected_sss_slot\":{},"
              "\"custom_stage_harness_force_sss_slot\":{},"
              "\"custom_stage_dat_path\":{},"
              "\"custom_stage_visibility_override_enabled\":{},"
              "\"catalog\":{},"
              "\"custom_stage_page_count\":{},\"custom_stage_page_index\":{},"
              "\"custom_stage_random_menu_page\":{},"
              "\"custom_stage_visible_slot_count\":{},"
              "\"custom_stage_single_visible_slot\":{},"
              "\"active_minor_scene\":{{\"table_key\":{},\"scene_key\":{}}},"
              "\"game_state_data_callback\":{{\"ptr\":{},\"key\":{},"
              "\"lbcard_probe_raw\":{},\"lbcard_change_flag_raw\":{},"
              "\"lbcard_state_raw\":{},\"lbcard_request_pending_raw\":{},"
              "\"lbcard_async_state_raw\":{},\"lbcard_error_latch_raw\":{},"
              "\"lbcard_callback_major_raw\":{},\"lbcard_callback_major_key\":{},"
              "\"lbcard_enabled\":{}}},"
              "\"minor_scene_info_candidates\":{{\"legacy\":{},\"map\":{}}},"
              "\"lockout\":{},\"ready\":{},\"transition_state\":\"{}\","
              "\"selection_state\":\"{}\",\"selection_committed\":{},"
              "\"stage_key\":{},\"stage_name\":{}}}",
              sss_menu_key ? sss_menu_key : (curr_scene_key ? curr_scene_key : ""),
              sss_ptr, sss_slot,
              EscapeJSONString(sss_slot_kind), json_u8_or_null(sss_stage_select_load_id),
              json_u8_or_null(sss_internal_stage_id), sss_confirm, sss_force, sss_start,
              static_cast<int>(sss_cursor_x), static_cast<int>(sss_cursor_y),
              json_float_bits_or_null(sss_cursor_world_x_bits.value_or(0),
                                      sss_cursor_world_x_bits.has_value()),
              json_float_bits_or_null(sss_cursor_world_y_bits.value_or(0),
                                      sss_cursor_world_y_bits.has_value()),
              json_float_bits_or_null(sss_selected_slot_world_x_bits.value_or(0),
                                      sss_selected_slot_world_x_bits.has_value()),
              json_float_bits_or_null(sss_selected_slot_world_y_bits.value_or(0),
                                      sss_selected_slot_world_y_bits.has_value()),
              json_float_bits_or_null(sss_cursor_snap_delta_x_bits.value_or(0),
                                      sss_cursor_snap_delta_x_bits.has_value()),
              json_float_bits_or_null(sss_cursor_snap_delta_y_bits.value_or(0),
                                      sss_cursor_snap_delta_y_bits.has_value()),
              json_u8_or_null(sss_cursor_snap_applied),
              json_u8_or_null(sss_object_state_0), json_u8_or_null(sss_object_state_1),
              json_u8_or_null(sss_object_state_2), json_optional_string_or_null(sss_object_window_hex),
              sss_trigger_word, sss_trigger_has_a ? "true" : "false",
              sss_trigger_has_start ? "true" : "false", sss_move_latch, sss_confirm_latch,
              json_u8_or_null(sss_slot_visibility_raw),
              sss_accept_gate_satisfied ? "true" : "false", scene_pending, pending_major,
              pending_minor, json_u8_or_null(decoded_pending_minor), minor_scene_leave_latch,
              custom_stage_preview_flag_0, custom_stage_auto_start_request,
              custom_stage_auto_start_reason,
              custom_stage_auto_start_enabled ? "true" : "false",
              json_u8_or_null(sss_custom_stage_hover_sss_slot),
              json_int_or_null(custom_stage_selected_sss_slot),
              json_int_or_null(custom_stage_harness_force_sss_slot),
              json_optional_string_or_null(sss_custom_stage_dat_path),
              custom_stage_visibility_sentinel != 0xFF ? "true" : "false",
              sss_catalog_json, custom_stage_sss_page_count, custom_stage_sss_current_page,
              custom_stage_random_menu_page,
              custom_stage_visible_slot_count,
              json_u8_or_null(custom_stage_single_visible_slot),
              json_string_or_null(active_minor_scene_table_key),
              json_string_or_null(active_minor_scene_key),
              json_pointer_or_null(game_state_data_callback),
              json_string_or_null(game_state_data_callback_key), lbcard_probe_raw,
              lbcard_change_flag_raw, lbcard_state_raw, lbcard_request_pending_raw,
              lbcard_async_state_raw, lbcard_error_latch_raw, lbcard_callback_major_raw,
              json_string_or_null(lbcard_callback_major_key),
              lbcard_enabled ? "true" : "false",
              minor_scene_info_candidate_json(legacy_minor_scene_info),
              minor_scene_info_candidate_json(map_minor_scene_info),
              sss_lockout, sss_ready ? "true" : "false",
              EscapeJSONString(sss_transition_state), EscapeJSONString(sss_selection_state),
              sss_selection_committed ? "true" : "false",
              json_string_or_null(stage_key), json_string_or_null(stage_name)));
	      AgentRuntimeEvent event = {};
	      event.kind = "stage_select.state";
	      if (sss_menu_key)
      {
	        event.menu_key = sss_menu_key;
        event.scene_key = sss_menu_key;
      }
      else if (curr_scene_key)
      {
	        event.menu_key = curr_scene_key;
        event.scene_key = curr_scene_key;
      }
	      event.slot_index = static_cast<int>(sss_slot);
	      if (sss_custom_stage_dat_path)
	        event.custom_stage_dat_path = *sss_custom_stage_dat_path;
	      if (sss_stage_select_load_id)
	        event.stage_select_load_id = *sss_stage_select_load_id;
	      if (sss_internal_stage_id)
	        event.internal_stage_id = *sss_internal_stage_id;
	      if (stage_key)
	        event.stage_key = stage_key;
	      if (sss_custom_stage_hover_sss_slot)
	        event.custom_stage_sss_slot = static_cast<int>(
              sss_asset_for_slot(*sss_custom_stage_hover_sss_slot));
	      event.ready = sss_ready;
	      event.confirm = static_cast<int>(sss_confirm);
	      event.force = static_cast<int>(sss_force);
	      event.start = static_cast<int>(sss_start);
	      event.lockout = static_cast<int>(sss_lockout);
	      runtime_events.push_back(event);
	      prev_sss_ptr = sss_ptr;
	      prev_sss_slot = sss_slot;
	      prev_sss_confirm = sss_confirm;
	      prev_sss_force = sss_force;
	      prev_sss_start = sss_start;
	      prev_sss_page = custom_stage_sss_current_page;
	      prev_sss_random_menu_page = custom_stage_random_menu_page;
	      prev_sss_lockout = sss_lockout;
        prev_sss_stage_select_load_id = sss_stage_select_load_id;
        prev_sss_cursor_x = sss_cursor_x;
	      prev_sss_cursor_y = sss_cursor_y;
        prev_sss_cursor_world_x_bits = sss_cursor_world_x_bits;
        prev_sss_cursor_world_y_bits = sss_cursor_world_y_bits;
        prev_sss_selected_slot_world_x_bits = sss_selected_slot_world_x_bits;
        prev_sss_selected_slot_world_y_bits = sss_selected_slot_world_y_bits;
        prev_sss_cursor_snap_delta_x_bits = sss_cursor_snap_delta_x_bits;
        prev_sss_cursor_snap_delta_y_bits = sss_cursor_snap_delta_y_bits;
        prev_sss_cursor_snap_applied = sss_cursor_snap_applied;
        prev_sss_object_state_0 = sss_object_state_0;
        prev_sss_object_state_1 = sss_object_state_1;
        prev_sss_object_state_2 = sss_object_state_2;
        prev_sss_object_window_hex = sss_object_window_hex;
        prev_sss_trigger_word = sss_trigger_word;
        prev_sss_move_latch = sss_move_latch;
        prev_sss_confirm_latch = sss_confirm_latch;
        prev_sss_slot_visibility_raw = sss_slot_visibility_raw;
        prev_sss_accept_gate = sss_accept_gate_satisfied ? 1 : 0;
        prev_sss_scene_pending_raw = scene_pending;
        prev_sss_pending_major_raw = pending_major;
        prev_sss_pending_minor_raw = pending_minor;
        prev_minor_scene_leave_latch = minor_scene_leave_latch;
	    }

    const auto observe_queue_events = [&](auto& queue) {
      for (const AgentRuntimeEvent& event : runtime_events)
      {
        for (AgentQueuedAction& action : queue)
          ObserveAgentQueuedTriggerEvent(action.trigger, event, frame);
      }
    };
    observe_queue_events(action_queues.fighter_teleports);
    observe_queue_events(action_queues.guest_writes);
    observe_queue_events(action_queues.screenshots);
    observe_queue_events(action_queues.savestates);
    observe_queue_events(action_queues.load_states);
    observe_queue_events(action_queues.video_starts);
    observe_queue_events(action_queues.video_stops);
    observe_queue_events(action_queues.stops);

    const auto action_due = [&](const AgentQueuedAction& action) {
      return AgentQueuedTriggerMatchesState(action.trigger, frame, curr_major, curr_minor,
                                            css_ready, sss_ready);
    };

    ConsumeDueQueuedActions(
        action_queues.fighter_teleports, action_due, [&](const AgentQueuedAction& action) {
          auto& mem = system.GetMemory();
          const AgentFighterTeleportOperation& teleport = action.fighter_teleport;
          float teleport_x = teleport.x;
          float teleport_y = teleport.y;
          bool platform_resolved = false;
          if (teleport.platform_motion_index)
          {
            const int motion_index = *teleport.platform_motion_index;
            if (motion_index >= 0 &&
                motion_index < static_cast<int>(s_agent_stage_platform_snapshots.size()))
            {
              const AgentStagePlatformSnapshot& snapshot =
                  s_agent_stage_platform_snapshots[motion_index];
              if (snapshot.valid)
              {
                teleport_x = snapshot.center_x + teleport.platform_x_offset;
                teleport_y = snapshot.center_y + teleport.platform_y_offset;
                platform_resolved = true;
              }
            }
          }
          else if (teleport.platform_line_id && melee_offsets.ground_coll_vtx != 0 &&
                   melee_offsets.ground_coll_line != 0)
          {
            const u32 ground_coll_vtx = mem.Read_U32(melee_offsets.ground_coll_vtx);
            const u32 ground_coll_line = mem.Read_U32(melee_offsets.ground_coll_line);
            const u32 line_address =
                ground_coll_line + static_cast<u32>(*teleport.platform_line_id) * 8;
            // Shaped collision lives beyond the retail 1536-line limit. Bound
            // those requests to the actual active meta allocation before reading.
            u32 live_line_count = 0x600;
            if (is_valid_range(melee_offsets.custom_meta_runtime_collision_installed, 1) &&
                mem.Read_U8(melee_offsets.custom_meta_runtime_collision_installed) != 0 &&
                is_valid_range(melee_offsets.custom_meta_runtime_collision_line_count, 2))
            {
              live_line_count = mem.Read_U16(melee_offsets.custom_meta_runtime_collision_line_count);
              if (live_line_count > kAgentMetaStageMaxCollisionLines)
                live_line_count = 0;
            }
            if (static_cast<u32>(*teleport.platform_line_id) < live_line_count &&
                is_valid_range(ground_coll_vtx, 0x18) && is_valid_range(line_address, 8))
            {
              const u32 map_line = mem.Read_U32(line_address);
              if (is_valid_range(map_line, 0x10))
              {
                const u16 v0_index = mem.Read_U16(map_line + 0x00);
                const u16 v1_index = mem.Read_U16(map_line + 0x02);
                const u32 v0_address = ground_coll_vtx + static_cast<u32>(v0_index) * 0x18;
                const u32 v1_address = ground_coll_vtx + static_cast<u32>(v1_index) * 0x18;
                if (is_valid_range(v0_address, 0x18) && is_valid_range(v1_address, 0x18))
                {
                  const float v0_x = read_f32(v0_address + 0x08);
                  const float v0_y = read_f32(v0_address + 0x0C);
                  const float v1_x = read_f32(v1_address + 0x08);
                  const float v1_y = read_f32(v1_address + 0x0C);
                  if (std::isfinite(v0_x) && std::isfinite(v0_y) && std::isfinite(v1_x) &&
                      std::isfinite(v1_y))
                  {
                    teleport_x = (v0_x + v1_x) * 0.5f + teleport.platform_x_offset;
                    teleport_y = (v0_y + v1_y) * 0.5f + teleport.platform_y_offset;
                    platform_resolved = true;
                  }
                }
              }
            }
          }
          if ((teleport.platform_motion_index || teleport.platform_line_id) && !platform_resolved)
          {
            const std::string platform_motion_index_json =
                teleport.platform_motion_index ?
                    fmt::format("{}", *teleport.platform_motion_index) :
                    "null";
            const std::string platform_line_id_json =
                teleport.platform_line_id ? fmt::format("{}", *teleport.platform_line_id) : "null";
            EmitAgentTelemetry("fighter.teleport_failed", frame,
                               fmt::format("{{{}\"port\":{},\"fighter_data_ptr\":null,"
                                           "\"reason\":\"platform_not_resolved\","
                                           "\"platform_motion_index\":{},\"platform_line_id\":{},"
                                           "\"trigger\":{}}}",
                                           MaybeActionIDJSONField(action.action_id), teleport.port,
                                           platform_motion_index_json, platform_line_id_json,
                                           AgentQueuedTriggerToJSON(action.trigger)));
            return;
          }
          const u32 fighter_data = resolve_fighter_data(static_cast<int>(teleport.port - 1));
          if (fighter_data == 0)
          {
            EmitAgentTelemetry(
                "fighter.teleport_failed", frame,
                fmt::format("{{{}\"port\":{},\"fighter_data_ptr\":null,\"reason\":\"no_fighter\","
                            "\"trigger\":{}}}",
                            MaybeActionIDJSONField(action.action_id), teleport.port,
                            AgentQueuedTriggerToJSON(action.trigger)));
            return;
          }

          const auto write_f32 = [&](u32 address, float value) {
            u32 raw = 0;
            std::memcpy(&raw, &value, sizeof(raw));
            mem.Write_U32(raw, address);
          };
          const auto write_vec3 = [&](u32 address, float x, float y, float z) {
            write_f32(address, x);
            write_f32(address + 0x04, y);
            write_f32(address + 0x08, z);
          };

          write_vec3(fighter_data + 0xB0, teleport_x, teleport_y, teleport.z);
          write_vec3(fighter_data + 0xBC, teleport_x, teleport_y, teleport.z);
          write_vec3(fighter_data + 0x6F4, teleport_x, teleport_y, teleport.z);
          write_vec3(fighter_data + 0x700, teleport_x, teleport_y, teleport.z);
          write_vec3(fighter_data + 0x70C, teleport_x, teleport_y, teleport.z);
          const u32 fighter_gobj = mem.Read_U32(fighter_data + 0x00);
          if (fighter_gobj >= 0x80000000 && fighter_gobj < 0x81800000)
          {
            const u32 fighter_jobj = mem.Read_U32(fighter_gobj + 0x28);
            if (fighter_jobj >= 0x80000000 && fighter_jobj < 0x81800000)
            {
              write_vec3(fighter_jobj + 0x38, teleport_x, teleport_y, teleport.z);
              mem.Write_U32(mem.Read_U32(fighter_jobj + 0x14) | 0x40, fighter_jobj + 0x14);
            }
          }
          if (teleport.clear_velocity)
          {
            write_vec3(fighter_data + 0x80, 0.0f, 0.0f, 0.0f);
            write_vec3(fighter_data + 0x8C, 0.0f, 0.0f, 0.0f);
            write_vec3(fighter_data + 0x98, 0.0f, 0.0f, 0.0f);
            write_vec3(fighter_data + 0xA4, 0.0f, 0.0f, 0.0f);
            write_vec3(fighter_data + 0xC8, 0.0f, 0.0f, 0.0f);
            write_vec3(fighter_data + 0xD4, 0.0f, 0.0f, 0.0f);
            write_vec3(fighter_data + 0x68C, 0.0f, 0.0f, 0.0f);
            write_vec3(fighter_data + 0x698, 0.0f, 0.0f, 0.0f);
            write_vec3(fighter_data + 0x6A4, 0.0f, 0.0f, 0.0f);
            write_vec3(fighter_data + 0x6B0, 0.0f, 0.0f, 0.0f);
            write_vec3(fighter_data + 0x6C0, 0.0f, 0.0f, 0.0f);
            write_vec3(fighter_data + 0x6CC, 0.0f, 0.0f, 0.0f);
            write_vec3(fighter_data + 0x6D8, 0.0f, 0.0f, 0.0f);
            write_vec3(fighter_data + 0x6E4, 0.0f, 0.0f, 0.0f);
            write_f32(fighter_data + 0xEC, 0.0f);
            write_f32(fighter_data + 0xF0, 0.0f);
            write_f32(fighter_data + 0xF4, 0.0f);
          }
          if (teleport.set_air)
          {
            constexpr u32 kAgentTeleportAirState = 29;
            mem.Write_U32(kAgentTeleportAirState, fighter_data + 0x10);
            mem.Write_U32(1, fighter_data + 0xE0);
            mem.Write_U32(0, fighter_data + 0x824);
            write_f32(fighter_data + 0x830, 0.0f);
            write_f32(fighter_data + 0x834, 0.0f);
            mem.Write_U32(0xFFFFFFFF, fighter_data + 0x83C);
            mem.Write_U32(0, fighter_data + 0x840);
            write_f32(fighter_data + 0x844, 0.0f);
            write_f32(fighter_data + 0x848, 1.0f);

            mem.Write_U32(0, fighter_data + 0x2064);
            mem.Write_U32(0xFFFFFFFF, fighter_data + 0x213C);
            mem.Write_U32(0xFFFFFFFF, fighter_data + 0x2340);
            mem.Write_U32(0, fighter_data + 0x2344);
            mem.Write_U32(0, fighter_data + 0x2348);

            const u32 common_state_count = mem.Read_U32(fighter_data + 0x18);
            const u32 common_state_list = mem.Read_U32(fighter_data + 0x1C);
            const u32 special_state_list = mem.Read_U32(fighter_data + 0x20);
            u32 motion_state = 0;
            if (kAgentTeleportAirState < common_state_count)
              motion_state = common_state_list + kAgentTeleportAirState * 0x20;
            else
              motion_state =
                  special_state_list + (kAgentTeleportAirState - common_state_count) * 0x20;
            if (motion_state >= 0x80000000 && motion_state + 0x20 <= 0x81800000)
            {
              mem.Write_U32(mem.Read_U32(motion_state + 0x00), fighter_data + 0x14);
              mem.Write_U32(mem.Read_U32(motion_state + 0x10), fighter_data + 0x219C);
              mem.Write_U32(mem.Read_U32(motion_state + 0x0C), fighter_data + 0x21A0);
              mem.Write_U32(mem.Read_U32(motion_state + 0x14), fighter_data + 0x21A4);
              mem.Write_U32(mem.Read_U32(motion_state + 0x18), fighter_data + 0x21A8);
              mem.Write_U32(mem.Read_U32(motion_state + 0x1C), fighter_data + 0x21AC);
            }
          }

          const std::string platform_motion_index_json =
              teleport.platform_motion_index ?
                  fmt::format("{}", *teleport.platform_motion_index) :
                  "null";
          const std::string platform_line_id_json =
              teleport.platform_line_id ? fmt::format("{}", *teleport.platform_line_id) : "null";
          EmitAgentTelemetry("fighter.teleported", frame,
                             fmt::format("{{{}\"port\":{},\"fighter_data_ptr\":\"0x{:08x}\","
                                         "\"position\":{{\"x\":{:.2f},\"y\":{:.2f},\"z\":{:.2f}}},"
                                         "\"clear_velocity\":{},\"set_air\":{},"
                                         "\"platform_motion_index\":{},\"platform_line_id\":{},"
                                         "\"platform_resolved\":{},"
                                         "\"trigger\":{}}}",
                                         MaybeActionIDJSONField(action.action_id), teleport.port,
                                         fighter_data, teleport_x, teleport_y, teleport.z,
                                         teleport.clear_velocity ? "true" : "false",
                                         teleport.set_air ? "true" : "false",
                                         platform_motion_index_json, platform_line_id_json,
                                         platform_resolved ? "true" : "false",
                                         AgentQueuedTriggerToJSON(action.trigger)));
        });

    ConsumeDueQueuedActions(
        action_queues.guest_writes, action_due, [&](const AgentQueuedAction& action) {
          auto& mem = system.GetMemory();
          std::string writes_json = "[";
          for (size_t index = 0; index < action.guest_writes.size(); ++index)
          {
            const AgentGuestWriteOperation& write = action.guest_writes[index];
            if (index != 0)
              writes_json += ",";
            if (write.size == 1)
              mem.Write_U8(static_cast<u8>(write.value), write.address);
            else
              mem.Write_U32(static_cast<u32>(write.value), write.address);
            writes_json += fmt::format(
                "{{\"address\":\"0x{:08x}\",\"size\":{},\"value_u64\":{},\"value_hex\":\"0x{:x}\"}}",
                write.address, write.size, write.value, write.value);
          }
          writes_json += "]";
          EmitAgentTelemetry(
              "guest_memory.poked", frame,
              fmt::format("{{{}\"trigger\":{},\"writes\":{}}}",
                          MaybeActionIDJSONField(action.action_id),
                          AgentQueuedTriggerToJSON(action.trigger), writes_json));
        });

    ConsumeDueQueuedActions(
        action_queues.screenshots, action_due, [&](const AgentQueuedAction& action) {
          WARN_LOG_FMT(BOOT, "FrameInput: requesting screenshot {} at frame {}", action.path, frame);
          File::CreateFullPath(action.path);
          // Agent scenarios may run headless and uncapped for thousands of
          // guest frames between captures. Drain queued graphics work before
          // arming the frame dumper so the screenshot observes the current
          // XFB instead of a stale presented texture.
          system.GetFifo().FlushGpu();
          g_frame_dumper->SaveScreenshot(action.path);
          EmitAgentTelemetry(
              "screenshot.requested", frame,
              fmt::format("{{{}\"path\":\"{}\",\"trigger\":{}}}",
                          MaybeActionIDJSONField(action.action_id),
                          EscapeJSONString(action.path),
                          AgentQueuedTriggerToJSON(action.trigger)));
        });

    ConsumeDueQueuedActions(
        action_queues.savestates, action_due, [&](const AgentQueuedAction& action) {
          WARN_LOG_FMT(BOOT, "FrameInput: requesting savestate {} at frame {}", action.path, frame);
          File::CreateFullPath(action.path);
          ::State::SaveAs(system, action.path);
          EmitAgentTelemetry(
              "savestate.saved", frame,
              fmt::format("{{{}\"path\":\"{}\",\"trigger\":{}}}",
                          MaybeActionIDJSONField(action.action_id),
                          EscapeJSONString(action.path),
                          AgentQueuedTriggerToJSON(action.trigger)));
        });

    bool load_transition_pending = false;
    if (!load_state_host_job_pending.load(std::memory_order_relaxed) &&
        !action_queues.load_states.empty() && action_due(action_queues.load_states.front()))
    {
      AgentQueuedAction action = std::move(action_queues.load_states.front());
      action_queues.load_states.erase(action_queues.load_states.begin());
      const std::string state_path = action.path;
      WARN_LOG_FMT(BOOT, "FrameInput: requesting load-state {} at frame {}", state_path, frame);
      EmitAgentTelemetry(
          "savestate.load_requested", frame,
          fmt::format("{{{}\"path\":\"{}\",\"trigger\":{}}}",
                      MaybeActionIDJSONField(action.action_id), EscapeJSONString(state_path),
                      AgentQueuedTriggerToJSON(action.trigger)));
      load_state_host_job_pending.store(true, std::memory_order_relaxed);
      QueueHostJob(
          [state_path, request_frame = frame, action_id = std::string(action.action_id)](
              Core::System& host_system) {
            const bool loaded = ::State::LoadAsPausedResult(host_system, state_path);
            if (loaded)
            {
              RequestAgentRuntimeObserverReset();
              Core::SetState(host_system, Core::State::Running, false, true);
              EmitSavestatePostLoadTelemetry(host_system, "savestate.loaded", request_frame,
                                             state_path, action_id);
            }
            else
            {
              EmitAgentTelemetry(
                  "savestate.load_failed", request_frame,
                  fmt::format("{{{}\"path\":\"{}\"}}", MaybeActionIDJSONField(action_id),
                              EscapeJSONString(state_path)));
            }
            load_state_host_job_pending.store(false, std::memory_order_relaxed);
          },
          false);
      load_transition_pending = true;
    }

    if (!load_transition_pending && !load_state_host_job_pending.load(std::memory_order_relaxed))
    {
      ConsumeDueQueuedActions(
          action_queues.video_starts, action_due, [&](const AgentQueuedAction& action) {
            const std::string& dump_path = action.path;
            const std::string& dump_format = action.format;
            const bool dump_as_images = action.dump_as_images;
            if (dump_as_images)
              File::CreateDirs(dump_path);
            else
              File::CreateFullPath(dump_path);
            Config::SetCurrent(Config::MAIN_MOVIE_DUMP_FRAMES, true);
            Config::SetCurrent(Config::MAIN_MOVIE_DUMP_FRAMES_SILENT, true);
            Config::SetCurrent(Config::GFX_DUMP_PATH, dump_path);
            Config::SetCurrent(Config::GFX_DUMP_FORMAT, dump_format);
            Config::SetCurrent(Config::GFX_DUMP_FRAMES_AS_IMAGES, dump_as_images);
            video_dump_active = true;
            EmitAgentTelemetry(
                "video.started", frame,
                fmt::format(
                    "{{{}\"path\":\"{}\",\"format\":\"{}\",\"frames_as_images\":{},"
                    "\"trigger\":{}}}",
                    MaybeActionIDJSONField(action.action_id), EscapeJSONString(dump_path),
                    EscapeJSONString(dump_format), dump_as_images ? "true" : "false",
                    AgentQueuedTriggerToJSON(action.trigger)));
          });

      ConsumeDueQueuedActions(
          action_queues.video_stops, action_due, [&](const AgentQueuedAction& action) {
            const bool was_active = video_dump_active || Config::Get(Config::MAIN_MOVIE_DUMP_FRAMES);
            if (was_active)
              Config::SetCurrent(Config::MAIN_MOVIE_DUMP_FRAMES, false);
            video_dump_active = false;
            EmitAgentTelemetry(
                "video.stopped", frame,
                fmt::format("{{{}\"was_active\":{},\"trigger\":{}}}",
                            MaybeActionIDJSONField(action.action_id),
                            was_active ? "true" : "false",
                            AgentQueuedTriggerToJSON(action.trigger)));
          });

      bool should_stop = false;
      ConsumeDueQueuedActions(
          action_queues.stops, action_due, [&](const AgentQueuedAction& action) {
            WARN_LOG_FMT(BOOT, "FrameInput: requesting stop at frame {}", frame);
            EmitAgentTelemetry(
                "emulation.stop_requested", frame,
                fmt::format("{{{}\"trigger\":{}}}", MaybeActionIDJSONField(action.action_id),
                            AgentQueuedTriggerToJSON(action.trigger)));
            should_stop = true;
          });
      if (should_stop)
        pending_agent_stop = true;
      if (pending_agent_stop && !g_frame_dumper->HasOutstandingScreenshots())
      {
        pending_agent_stop = false;
        Host_Message(HostMessageID::WMUserStop);
      }
    }


		    if (frame % 120 == 0)
	    {
	      const auto& ppc_state = system.GetPPCState();
	      const u32 os_context = mem.Read_U32(0x800000d4);
	      const u32 r16 = ppc_state.gpr[16];
	      const bool r16_points_to_mem1 = r16 >= 0x80000000 && r16 <= 0x817ffe00;
	      const u32 r16_context_srr0 =
	          r16_points_to_mem1 ? mem.Read_U32(r16 + 0x198) : 0;
	      const u32 r16_context_srr1 =
	          r16_points_to_mem1 ? mem.Read_U32(r16 + 0x19c) : 0;
	      const u32 r16_context_sp = r16_points_to_mem1 ? mem.Read_U32(r16 + 4) : 0;
	      const u32 r16_context_lr =
	          r16_points_to_mem1 ? mem.Read_U32(r16 + 0x84) : 0;
	      const u32 r16_context_r28 =
	          r16_points_to_mem1 ? mem.Read_U32(r16 + 28 * 4) : 0;
	      const u32 r16_context_r29 =
	          r16_points_to_mem1 ? mem.Read_U32(r16 + 29 * 4) : 0;
	      const u32 r16_context_r30 =
	          r16_points_to_mem1 ? mem.Read_U32(r16 + 30 * 4) : 0;
	      std::array<u32, 6> r16_context_backtrace{};
	      std::array<u32, 6> r16_context_stack_frames{};
	      u32 stack_frame = r16_context_sp;
	      for (size_t i = 0; i < r16_context_backtrace.size(); ++i)
	      {
	        if (stack_frame < 0x80000000 || stack_frame > 0x817ffff8)
	          break;
	        const u32 caller_frame = mem.Read_U32(stack_frame);
	        if (caller_frame <= stack_frame || caller_frame > 0x817ffff8)
	          break;
	        r16_context_stack_frames[i] = caller_frame;
	        r16_context_backtrace[i] = mem.Read_U32(caller_frame + 4);
	        stack_frame = caller_frame;
	      }
	      const u32 panic_assert_callee_frame = r16_context_stack_frames[1];
	      const u32 panic_assert_caller_r30 =
	          panic_assert_callee_frame != 0 ? mem.Read_U32(panic_assert_callee_frame + 32) : 0;
	      const u32 panic_assert_caller_r31 =
	          panic_assert_callee_frame != 0 ? mem.Read_U32(panic_assert_callee_frame + 36) : 0;
	      const u32 panic_caller_r29 =
	          r16_context_sp != 0 ? mem.Read_U32(r16_context_sp + 28) : 0;
	      const u32 panic_caller_r30 =
	          r16_context_sp != 0 ? mem.Read_U32(r16_context_sp + 32) : 0;
	      const u32 panic_caller_r31 =
	          r16_context_sp != 0 ? mem.Read_U32(r16_context_sp + 36) : 0;
	      const u32 panic_assert_gobj_kind =
	          panic_caller_r29 >= 0x80000000 && panic_caller_r29 <= 0x817ffff9 ?
	              mem.Read_U8(panic_caller_r29 + 6) :
	              0;
	      EmitAgentTelemetry(
	          "frame.progress", frame,
	          fmt::format(
	              "{{\"pc\":\"0x{:08x}\",\"lr\":\"0x{:08x}\",\"sp\":\"0x{:08x}\","
	              "\"r3\":\"0x{:08x}\",\"r4\":\"0x{:08x}\",\"r5\":\"0x{:08x}\","
	              "\"r16\":\"0x{:08x}\",\"r24\":\"0x{:08x}\",\"r25\":\"0x{:08x}\","
	              "\"r31\":\"0x{:08x}\",\"r16_context_srr0\":\"0x{:08x}\","
	              "\"r16_context_srr1\":\"0x{:08x}\","
	              "\"r16_context_sp\":\"0x{:08x}\",\"r16_context_lr\":\"0x{:08x}\","
	              "\"r16_context_r28\":\"0x{:08x}\",\"r16_context_r29\":\"0x{:08x}\","
	              "\"r16_context_r30\":\"0x{:08x}\","
	              "\"r16_context_backtrace\":[\"0x{:08x}\",\"0x{:08x}\","
	              "\"0x{:08x}\",\"0x{:08x}\",\"0x{:08x}\",\"0x{:08x}\"],"
	              "\"panic_assert_caller_r30\":\"0x{:08x}\","
	              "\"panic_assert_caller_r31\":\"0x{:08x}\","
	              "\"panic_caller_r29\":\"0x{:08x}\","
	              "\"panic_caller_r30\":\"0x{:08x}\","
	              "\"panic_caller_r31\":\"0x{:08x}\","
	              "\"panic_assert_gobj_kind\":{},"
	              "\"os_context\":\"0x{:08x}\",\"context_sp\":\"0x{:08x}\","
	              "\"context_lr\":\"0x{:08x}\",\"context_srr0\":\"0x{:08x}\","
	              "\"context_srr1\":\"0x{:08x}\","
	              "\"boot_arena_lo\":\"0x{:08x}\",\"boot_arena_hi\":\"0x{:08x}\"}}",
	              ppc_state.pc, LR(ppc_state), ppc_state.gpr[1], ppc_state.gpr[3],
	              ppc_state.gpr[4], ppc_state.gpr[5], r16, ppc_state.gpr[24],
	              ppc_state.gpr[25], ppc_state.gpr[31], r16_context_srr0,
	              r16_context_srr1, r16_context_sp, r16_context_lr,
	              r16_context_r28, r16_context_r29, r16_context_r30,
	              r16_context_backtrace[0], r16_context_backtrace[1],
	              r16_context_backtrace[2], r16_context_backtrace[3],
	              r16_context_backtrace[4], r16_context_backtrace[5],
	              panic_assert_caller_r30, panic_assert_caller_r31, panic_caller_r29,
	              panic_caller_r30, panic_caller_r31, panic_assert_gobj_kind, os_context,
	              mem.Read_U32(os_context + 4),
	              mem.Read_U32(os_context + 0x84), mem.Read_U32(os_context + 0x198),
	              mem.Read_U32(os_context + 0x19c), mem.Read_U32(0x80000030),
	              mem.Read_U32(0x80000034)));
	    }

	    for (auto it = pending_input_batches.begin(); it != pending_input_batches.end();)
	    {
	      bool resolved = false;
	      for (const AgentRuntimeEvent& event : runtime_events)
	      {
	        if (!TriggerMatchesEvent(it->trigger, event))
	          continue;
	        it->trigger.match_count++;
	        if (it->trigger.match_count < it->trigger.occurrence)
	          continue;
	        ResolveScriptedInputBatch(*it, frame, frame + it->trigger.after_frames);
	        it = pending_input_batches.erase(it);
	        resolved = true;
	        break;
	      }
	      if (!resolved)
	        ++it;
	    }
	  }
	}

void UpdateTitle(Core::System& system)
{
  // Settings are shown the same for both extended and summary info
  const std::string SSettings = fmt::format(
      "{} {} | {} | {}", system.GetPowerPC().GetCPUName(), system.IsDualCoreMode() ? "DC" : "SC",
      g_video_backend->GetDisplayName(), Config::Get(Config::MAIN_DSP_HLE) ? "HLE" : "LLE");

  std::string message = fmt::format("{} | {}", Common::GetScmRevStr(), SSettings);
  if (Config::Get(Config::MAIN_SHOW_ACTIVE_TITLE))
  {
    const std::string& title = SConfig::GetInstance().GetTitleDescription();
    if (!title.empty())
      message += " | " + title;
  }

  Host_UpdateTitle(message);
}

void Shutdown(Core::System& system)
{
  // During shutdown DXGI expects us to handle some messages on the UI thread.
  // Therefore we can't immediately block and wait for the emu thread to shut
  // down, so we join the emu thread as late as possible when the UI has already
  // shut down.
  // For more info read "DirectX Graphics Infrastructure (DXGI): Best Practices"
  // on MSDN.
  if (s_emu_thread.joinable())
    s_emu_thread.join();

  // Make sure there's nothing left over in case we're about to exit.
  HostDispatchJobs(system);
}

Common::EventHook AddOnStateChangedCallback(StateChangedCallbackFunc callback)
{
  return s_state_changed_event.Register(std::move(callback));
}

void NotifyStateChanged(Core::State state)
{
  s_state_changed_event.Trigger(state);
  g_perf_metrics.OnEmulationStateChanged(state);
}

void UpdateWantDeterminism(Core::System& system, bool initial)
{
  const Core::CPUThreadGuard guard(system);

  // For now, this value is not itself configurable.  Instead, individual
  // settings that depend on it, such as GPU determinism mode. should have
  // override options for testing,
  bool new_want_determinism = system.GetMovie().IsMovieActive() || NetPlay::IsNetPlayRunning();
  if (new_want_determinism != s_wants_determinism || initial)
  {
    NOTICE_LOG_FMT(COMMON, "Want determinism <- {}", new_want_determinism ? "true" : "false");

    s_wants_determinism = new_want_determinism;
    const auto ios = system.GetIOS();
    if (ios)
      ios->UpdateWantDeterminism(new_want_determinism);

    system.GetFifo().UpdateWantDeterminism(new_want_determinism);

    // We need to clear the cache because some parts of the JIT depend on want_determinism,
    // e.g. use of FMA.
    system.GetJitInterface().ClearCache(guard);
  }
}

void QueueHostJob(std::function<void(Core::System&)> job, bool run_during_stop)
{
  if (!job)
    return;

  bool send_message = false;
  {
    std::lock_guard guard(s_host_jobs_lock);
    send_message = s_host_jobs_queue.empty();
    s_host_jobs_queue.emplace(HostJob{std::move(job), run_during_stop});
  }
  // If the the queue was empty then kick the Host to come and get this job.
  if (send_message)
    Host_Message(HostMessageID::WMUserJobDispatch);
}

void HostDispatchJobs(Core::System& system)
{
  // WARNING: This should only run on the Host Thread.
  // NOTE: This function is potentially re-entrant. If a job calls
  //   Core::Stop for instance then we'll enter this a second time.
  std::unique_lock guard(s_host_jobs_lock);
  while (!s_host_jobs_queue.empty())
  {
    HostJob job = std::move(s_host_jobs_queue.front());
    s_host_jobs_queue.pop();

    if (!job.run_after_stop)
    {
      const State state = s_state.load();
      if (state == State::Stopping || state == State::Uninitialized)
        continue;
    }

    guard.unlock();
    job.job(system);
    guard.lock();
  }
}

// NOTE: Host Thread
void DoFrameStep(Core::System& system)
{
  if (AchievementManager::GetInstance().IsHardcoreModeActive())
  {
    OSD::AddMessage("Frame stepping is disabled in RetroAchievements hardcore mode");
    return;
  }

  std::lock_guard lock(s_core_mutex);

  if (GetState(system) == State::Paused)
  {
    // if already paused, frame advance for 1 frame
    s_stop_frame_step = false;
    s_frame_step = true;
    SetState(system, State::Running, false);
  }
  else if (!s_frame_step)
  {
    // if not paused yet, pause immediately instead
    SetState(system, State::Paused);
  }
}

void UpdateInputGate(bool require_focus, bool require_full_focus)
{
  // If the user accepts background input, controls should pass even if an on screen interface is on
  const bool focus_passes =
      !require_focus ||
      ((Host_RendererHasFocus() || Host_TASInputHasFocus()) && !Host_UIBlocksControllerState());
  // Ignore full focus if we don't require basic focus
  const bool full_focus_passes =
      !require_focus || !require_full_focus || (focus_passes && Host_RendererHasFullFocus());
  ControlReference::SetInputGate(focus_passes && full_focus_passes);
}

CPUThreadGuard::CPUThreadGuard(Core::System& system)
    : m_system(system), m_was_cpu_thread(IsCPUThread())
{
  if (!m_was_cpu_thread)
    m_was_unpaused = PauseAndLock(system);
}

CPUThreadGuard::~CPUThreadGuard()
{
  if (!m_was_cpu_thread)
    RestoreStateAndUnlock(m_system, m_was_unpaused);
}

}  // namespace Core
