// Copyright 2015 Dolphin Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include "InputCommon/ControllerInterface/Pipes/Pipes.h"

#include <algorithm>
#include <array>
#include <chrono>
#include <cstdlib>
#include <fcntl.h>
#include <iostream>
#include <locale>
#include <map>
#include <mutex>
#include <sstream>
#include <string>
#include <unistd.h>
#include <vector>

#include "Common/FileUtil.h"
#include "Common/IOFile.h"
#include "Common/Logging/Log.h"
#include "Common/StringUtil.h"
#include "InputCommon/ControllerInterface/ControllerInterface.h"

namespace ciface::Pipes
{
namespace
{
constexpr std::string_view AGENT_CONTROL_DIR_ENV = "MELEE_DOLPHIN_CONTROL_DIR";

const std::string& GetAgentControlDir()
{
  static const std::string path = [] {
    const char* env = std::getenv(AGENT_CONTROL_DIR_ENV.data());
    std::string dir = env && *env ? env : "/tmp/melee-dolphin";
    if (!dir.empty() && dir.back() != '/')
      dir += '/';
    File::CreateDirs(dir);
    return dir;
  }();
  return path;
}

std::string EscapeJSONString(std::string_view value)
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

void EmitPipeTelemetry(std::string_view kind, std::string_view pipe_name, std::string_view command)
{
  static std::mutex telemetry_mutex;
  static u64 seq = 0;

  const std::string path = GetAgentControlDir() + "events.jsonl";
  File::CreateFullPath(path);
  const auto host_time_ns =
      std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()
                                                               .time_since_epoch())
          .count();
  const std::string line = fmt::format(
      "{{\"schema\":\"melee.dolphin.telemetry/v1\",\"seq\":{},\"source\":\"dolphin.pipes\","
      "\"kind\":\"{}\",\"frame\":0,\"host_time_ns\":{},\"payload\":{{\"pipe\":\"{}\","
      "\"command\":\"{}\"}}}}\n",
      ++seq, kind, host_time_ns, EscapeJSONString(pipe_name), EscapeJSONString(command));

  std::lock_guard lock(telemetry_mutex);
  File::IOFile file(path, "a");
  if (!file)
    return;
  file.WriteBytes(line.data(), line.size());
}
}  // namespace

static const std::array<std::string, 12> s_button_tokens{
    {"A", "B", "X", "Y", "Z", "START", "L", "R", "D_UP", "D_DOWN", "D_LEFT", "D_RIGHT"}};

static const std::array<std::string, 2> s_shoulder_tokens{{"L", "R"}};

static const std::array<std::string, 2> s_axis_tokens{{"MAIN", "C"}};

static double StringToDouble(const std::string& text)
{
  std::istringstream is(text);
  // ignore current locale
  is.imbue(std::locale::classic());
  double result;
  is >> result;
  return result;
}

class InputBackend final : public ciface::InputBackend
{
public:
  using ciface::InputBackend::InputBackend;
  void PopulateDevices() override;
};

std::unique_ptr<ciface::InputBackend> CreateInputBackend(ControllerInterface* controller_interface)
{
  return std::make_unique<InputBackend>(controller_interface);
}

void InputBackend::PopulateDevices()
{
  // Search the Pipes directory for files that we can open in read-only,
  // non-blocking mode. The device name is the virtual name of the file.
  File::FSTEntry fst;
  std::string dir_path = File::GetUserPath(D_PIPES_IDX);
  WARN_LOG_FMT(BOOT, "Pipes: scanning directory: {}", dir_path);
  if (!File::Exists(dir_path))
  {
    WARN_LOG_FMT(BOOT, "Pipes: directory does not exist");
    return;
  }
  fst = File::ScanDirectoryTree(dir_path, false);
  if (!fst.isDirectory)
    return;
  WARN_LOG_FMT(BOOT, "Pipes: found {} entries", fst.size);
  for (unsigned int i = 0; i < fst.size; ++i)
  {
    const File::FSTEntry& child = fst.children[i];
    if (child.isDirectory)
      continue;
    WARN_LOG_FMT(BOOT, "Pipes: trying to open: {}", child.physicalName);
    int fd = open(child.physicalName.c_str(), O_RDONLY | O_NONBLOCK);
    if (fd < 0)
    {
      WARN_LOG_FMT(BOOT, "Pipes: failed to open (errno={})", errno);
      continue;
    }
    WARN_LOG_FMT(BOOT, "Pipes: opened '{}' as fd={}", child.virtualName, fd);
    g_controller_interface.AddDevice(std::make_shared<PipeDevice>(fd, child.virtualName));
  }
}

PipeDevice::PipeDevice(int fd, const std::string& name) : m_fd(fd), m_name(name)
{
  for (const auto& tok : s_button_tokens)
  {
    PipeInput* btn = new PipeInput("Button " + tok);
    AddInput(btn);
    m_buttons[tok] = btn;
  }
  for (const auto& tok : s_shoulder_tokens)
  {
    AddAxis(tok, 0.0);
  }
  for (const auto& tok : s_axis_tokens)
  {
    AddAxis(tok + " X", 0.5);
    AddAxis(tok + " Y", 0.5);
  }
}

PipeDevice::~PipeDevice()
{
  close(m_fd);
}

Core::DeviceRemoval PipeDevice::UpdateInput()
{
  // Read any pending characters off the pipe. If we hit a newline,
  // then dequeue a command off the front of m_buf and parse it.
  char buf[32];
  ssize_t bytes_read = read(m_fd, buf, sizeof buf);
  while (bytes_read > 0)
  {
    m_buf.append(buf, bytes_read);
    bytes_read = read(m_fd, buf, sizeof buf);
  }
  std::size_t newline = m_buf.find("\n");
  while (newline != std::string::npos)
  {
    std::string command = m_buf.substr(0, newline);
    ParseCommand(command);
    m_buf.erase(0, newline + 1);
    newline = m_buf.find("\n");
  }
  return Core::DeviceRemoval::Keep;
}

void PipeDevice::AddAxis(const std::string& name, double value)
{
  // Dolphin uses separate axes for left/right, which complicates things.
  PipeInput* ax_hi = new PipeInput("Axis " + name + " +");
  ax_hi->SetState(value);
  PipeInput* ax_lo = new PipeInput("Axis " + name + " -");
  ax_lo->SetState(value);
  m_axes[name + " +"] = ax_hi;
  m_axes[name + " -"] = ax_lo;
  AddFullAnalogSurfaceInputs(ax_lo, ax_hi);
}

void PipeDevice::SetAxis(const std::string& entry, double value)
{
  value = std::clamp(value, 0.0, 1.0);
  double hi = std::max(0.0, value - 0.5) * 2.0;
  double lo = (0.5 - std::min(0.5, value)) * 2.0;
  auto search_hi = m_axes.find(entry + " +");
  if (search_hi != m_axes.end())
    search_hi->second->SetState(hi);
  auto search_lo = m_axes.find(entry + " -");
  if (search_lo != m_axes.end())
    search_lo->second->SetState(lo);
}

void PipeDevice::ParseCommand(const std::string& command)
{
  WARN_LOG_FMT(BOOT, "Pipe[{}] cmd: '{}'", m_name, command);
  EmitPipeTelemetry("input.pipe.command", m_name, command);
  const std::vector<std::string> tokens = SplitString(command, ' ');
  if (tokens.size() < 2 || tokens.size() > 4)
    return;
  if (tokens[0] == "PRESS" || tokens[0] == "RELEASE")
  {
    auto search = m_buttons.find(tokens[1]);
    if (search != m_buttons.end())
    {
      double val = tokens[0] == "PRESS" ? 1.0 : 0.0;
      search->second->SetState(val);
      if (tokens[1] == "START")
        WARN_LOG_FMT(BOOT, "Pipe[{}] START btn@{} set to {} (this@{})",
                     m_name, (void*)search->second, val, (void*)this);
    }
  }
  else if (tokens[0] == "SET")
  {
    if (tokens.size() == 3)
    {
      double value = StringToDouble(tokens[2]);
      SetAxis(tokens[1], (value / 2.0) + 0.5);
    }
    else if (tokens.size() == 4)
    {
      double x = StringToDouble(tokens[2]);
      double y = StringToDouble(tokens[3]);
      SetAxis(tokens[1] + " X", x);
      SetAxis(tokens[1] + " Y", y);
    }
  }
}
}  // namespace ciface::Pipes
