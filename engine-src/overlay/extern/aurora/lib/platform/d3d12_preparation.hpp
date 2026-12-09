#pragma once

#include "aurora_metal_shader_identity.hpp"

namespace aurora::gfx::d3d12_preparation {
inline bool enabled() {
  return webgpu::g_backendType == wgpu::BackendType::D3D12;
}

inline std::optional<uint64_t> key(uint64_t layout, std::optional<HashType> inventory) {
  if (!enabled() || !inventory) return {};
  Hasher hash;
  hash.update(AuroraD3D12ShaderIdentity, sizeof(AuroraD3D12ShaderIdentity) - 1);
  hash.update(webgpu::g_adapterName.data(), webgpu::g_adapterName.size());
  hash.update(webgpu::g_adapterDriver.data(), webgpu::g_adapterDriver.size());
  hash.update(webgpu::g_adapterInfo.vendorID);
  hash.update(webgpu::g_adapterInfo.deviceID);
  hash.update(layout);
  hash.update(*inventory);
  return hash.digest();
}

template <typename Logger>
inline void complete(uint64_t key, bool failed, Logger& log) {
  if (!failed && webgpu::shader_preparation(key, true)) log.info("Saved D3D12 shader preparation for this GPU and layout");
  else log.warn("Could not save D3D12 shader preparation");
}
} // namespace aurora::gfx::d3d12_preparation
