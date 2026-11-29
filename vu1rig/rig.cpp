// Offline VU1 rig: replays ps2_debug_dumps/vu1_batches.bin through the VU1 interpreter and compares with the capture.
#include "runtime/ps2_vu1.h"
#include "runtime/ps2_memory.h"
#include "runtime/gs/gs_frontend.h"
#include <chrono>
#include <cstdlib>
#include <cstdio>
#include <cstring>
#include <map>
#include <string>
#include <vector>

struct Batch
{
    uint32_t kind, startPc, top, itop;
    uint64_t hash;
    VU1State before, after;
    std::vector<uint8_t> dataBefore, dataAfter;
    std::vector<std::vector<uint8_t>> packets;
};

static std::vector<uint8_t> readFile(const char *p)
{
    std::vector<uint8_t> v;
    if (FILE *f = std::fopen(p, "rb")) { std::fseek(f, 0, SEEK_END); v.resize(std::ftell(f)); std::fseek(f, 0, SEEK_SET); if (std::fread(v.data(), 1, v.size(), f) != v.size()) v.clear(); std::fclose(f); }
    return v;
}

int main(int argc, char **argv)
{
    std::vector<uint8_t> f = readFile("vu1_batches.bin");
    size_t off = 0;
    auto take = [&](void *dst, size_t n) { std::memcpy(dst, f.data() + off, n); off += n; };
    std::vector<Batch> batches;
    while (off + 32 <= f.size())
    {
        uint32_t hdr[6]; take(hdr, sizeof(hdr));
        if (hdr[0] != 0x31425556u || hdr[5] != sizeof(VU1State)) { std::printf("bad header at %zu (state size %u vs %zu)\n", off, hdr[5], sizeof(VU1State)); return 1; }
        Batch b; b.kind = hdr[1]; b.startPc = hdr[2]; b.top = hdr[3]; b.itop = hdr[4];
        take(&b.hash, 8); take(&b.before, sizeof(VU1State));
        b.dataBefore.resize(PS2_VU1_DATA_SIZE); take(b.dataBefore.data(), PS2_VU1_DATA_SIZE);
        take(&b.after, sizeof(VU1State));
        b.dataAfter.resize(PS2_VU1_DATA_SIZE); take(b.dataAfter.data(), PS2_VU1_DATA_SIZE);
        uint32_t n; take(&n, 4);
        for (uint32_t i = 0; i < n; ++i) { uint32_t s; take(&s, 4); b.packets.emplace_back(f.data() + off, f.data() + off + s); off += s; }
        batches.push_back(std::move(b));
    }
    std::map<uint64_t, std::vector<uint8_t>> codes;
    std::map<uint64_t, int> perProg;
    for (auto &b : batches) perProg[b.hash]++;
    for (auto &kv : perProg)
    {
        char name[96]; std::snprintf(name, sizeof(name), "progs/vu1prog_%016llx.bin", (unsigned long long)kv.first);
        codes[kv.first] = readFile(name);
        std::printf("program %016llx: %d batches%s\n", (unsigned long long)kv.first, kv.second, codes[kv.first].size() == PS2_VU1_CODE_SIZE ? "" : "  (NO CODE IMAGE)");
    }
    const int reps = argc > 1 ? std::atoi(argv[1]) : 1;
    VU1Interpreter vu;
    GS gs; PS2Memory mem;
    std::vector<uint8_t> data(PS2_VU1_DATA_SIZE);
    int stateBad = 0, dataBad = 0, pktBad = 0, done = 0;
    uint64_t gen = 1, lastHash = 0;
    auto t0 = std::chrono::steady_clock::now();
    for (int r = 0; r < reps; ++r)
    for (auto &b : batches)
    {
        auto &code = codes[b.hash];
        if (code.size() != PS2_VU1_CODE_SIZE) continue;
        if (b.hash != lastHash) { mem.gen = ++gen; lastHash = b.hash; }
        mem.code = code.data();
        vu.state() = b.before;
        data = b.dataBefore;
        mem.packets.clear();
        if (b.kind == 0) vu.execute(code.data(), PS2_VU1_CODE_SIZE, data.data(), PS2_VU1_DATA_SIZE, gs, &mem, b.startPc, b.top, b.itop, 65536);
        else vu.resume(code.data(), PS2_VU1_CODE_SIZE, data.data(), PS2_VU1_DATA_SIZE, gs, &mem, b.top, b.itop, 65536);
        if (r == 0)
        {
            VU1State a = vu.state(), e = b.after; a.cycles = e.cycles = 0; if (std::getenv("IGNFLAGS")) { a.mac = e.mac = 0; a.status = e.status = 0; }
            if (std::memcmp(&a, &e, sizeof(a)) != 0) stateBad++;
            if (data != b.dataAfter) dataBad++;
            if (mem.packets != b.packets) pktBad++;
        }
        done++;
    }
    const double s = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    std::printf("%zu batches x %d: %d runs in %.3f s (%.1f us/run) | mismatches vs capture: state %d, data %d, packets %d\n",
                batches.size(), reps, done, s, 1e6 * s / done, stateBad, dataBad, pktBad);
}
