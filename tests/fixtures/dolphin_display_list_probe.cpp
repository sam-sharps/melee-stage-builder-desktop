#include <cstdlib>
#include <fstream>
#include <iostream>
#include <iterator>
#include <vector>
#include "Common/Assert.h"
#undef ASSERT_MSG
#define ASSERT_MSG(type, cond, ...) do { if (!(cond)) std::abort(); } while (0)
#undef ASSERT
#define ASSERT(cond) do { if (!(cond)) std::abort(); } while (0)
#include "VideoCommon/OpcodeDecoding.h"

// Default virtual method is never used: this fixture sets the known PObj VAT
// stride after independently reading its source HSD vertex descriptors.
u32 VertexLoaderBase::GetVertexSize(const TVtxDesc&, const VAT&) { std::abort(); }
struct Probe final : OpcodeDecoder::Callback {
  CPState cp{};
  const std::vector<u8>& bytes;
  u32 stride;
  u32 draws = 0, vertices = 0, nops = 0, unknown = 0;
  u32 dl_address = 0, dl_size = 0, dl_consumed = 0;
  Probe(const std::vector<u8>& b, u32 s) : bytes(b), stride(s) {}
  void OnXF(u16, u8, const u8*) override { std::abort(); }
  void OnCP(u8, u32) override { std::abort(); }
  void OnBP(u8, u32) override { std::abort(); }
  void OnIndexedLoad(CPArray, u32, u16, u8) override { std::abort(); }
  void OnPrimitiveCommand(OpcodeDecoder::Primitive, u8, u32 vs, u16 count, const u8*) override {
    if (vs != stride) std::abort();
    ++draws; vertices += count;
  }
  void OnDisplayList(u32 address, u32 size) override {
    dl_address = address; dl_size = size;
    if (address + size > bytes.size()) std::abort();
    dl_consumed = OpcodeDecoder::Run(bytes.data() + address, size, *this);
  }
  void OnNop(u32 count) override { nops += count; }
  void OnUnknown(u8, const u8*) override { ++unknown; }
  void OnCommand(const u8*, u32) override {}
  CPState& GetCPState() override { return cp; }
  u32 GetVertexSize(u8) override { return stride; }
};
int main(int argc, char** argv) {
  if (argc != 6) return 2;
  std::ifstream file(argv[1], std::ios::binary);
  std::vector<u8> bytes{std::istreambuf_iterator<char>(file), {}};
  u32 address = std::stoul(argv[2], nullptr, 0);
  u32 size = std::stoul(argv[3], nullptr, 0);
  u32 stride = std::stoul(argv[4], nullptr, 0);
  bool call = std::stoul(argv[5]) != 0;
  Probe p(bytes, stride);
  u32 consumed;
  if (call) {
    const u8 command[] = {0x40, u8(address >> 24), u8(address >> 16), u8(address >> 8), u8(address),
                         u8(size >> 24), u8(size >> 16), u8(size >> 8), u8(size)};
    consumed = OpcodeDecoder::Run(command, 9, p);
  } else {
    p.dl_address=address; p.dl_size=size;
    consumed=p.dl_consumed=OpcodeDecoder::Run(bytes.data()+address,size,p);
  }
  std::cout << "{\"draws\":" << p.draws << ",\"vertices\":" << p.vertices
    << ",\"nops\":" << p.nops << ",\"unknown\":" << p.unknown
    << ",\"fifo_command_consumed\":" << consumed << ",\"dl_address\":" << p.dl_address
    << ",\"dl_size\":" << p.dl_size << ",\"dl_consumed\":" << p.dl_consumed
    << ",\"dl_discarded\":" << (p.dl_size-p.dl_consumed) << "}\n";
}
