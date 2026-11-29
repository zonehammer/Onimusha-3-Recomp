// Differential fuzz: runs every dumped VU1 program from each entry with randomised registers, data and cycle
// budgets, and prints one hash per run of the final state (cycles and flags included), data memory and GIF
// packets. Built once against the interpreter alone and once with the compiled programs: the outputs must match.
#include "runtime/ps2_vu1.h"
#include "runtime/ps2_memory.h"
#include "runtime/gs/gs_frontend.h"
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <random>
#include <string>
#include <vector>

static std::vector<uint8_t> readFile(const std::string &p)
{
    std::vector<uint8_t> v;
    if (FILE *f = std::fopen(p.c_str(), "rb")) { std::fseek(f, 0, SEEK_END); v.resize(std::ftell(f)); std::fseek(f, 0, SEEK_SET); if (std::fread(v.data(), 1, v.size(), f) != v.size()) v.clear(); std::fclose(f); }
    return v;
}
static uint64_t fnv(uint64_t h, const void *p, size_t n)
{
    const uint8_t *b = static_cast<const uint8_t *>(p);
    for (size_t i = 0; i < n; ++i) h = (h ^ b[i]) * 1099511628211ull;
    return h;
}

int main(int argc, char **argv)
{
    const int trials = argc > 1 ? std::atoi(argv[1]) : 200;
    // seed data and state from the capture: realistic packet layouts and VI pointers
    std::vector<uint8_t> cap = readFile("vu1_batches.bin");
    VU1State baseState{};
    std::vector<uint8_t> baseData(PS2_VU1_DATA_SIZE);
    std::memcpy(&baseState, cap.data() + 24 + 8, sizeof(VU1State));
    std::memcpy(baseData.data(), cap.data() + 24 + 8 + sizeof(VU1State), PS2_VU1_DATA_SIZE);
    std::vector<std::pair<std::string, std::vector<uint32_t>>> progs;
    {
        std::vector<uint8_t> list = readFile("gen/progs.txt");
        std::string s(list.begin(), list.end()), tok;
        for (size_t p = 0; p <= s.size(); ++p)
        {
            if (p == s.size() || s[p] == ' ' || s[p] == '\n')
            {
                if (!tok.empty())
                {
                    const size_t c = tok.find(':');
                    std::vector<uint32_t> e;
                    for (size_t q = c + 1; q < tok.size();) { size_t r = tok.find(',', q); if (r == std::string::npos) r = tok.size(); e.push_back(std::stoul(tok.substr(q, r - q), nullptr, 0)); q = r + 1; }
                    progs.push_back({tok.substr(0, c), e});
                }
                tok.clear();
            }
            else tok += s[p];
        }
    }
    GS gs;
    PS2Memory mem;
    uint64_t gen = 1;
    std::vector<uint8_t> data(PS2_VU1_DATA_SIZE);
    for (auto &pr : progs)
    {
        std::vector<uint8_t> code = readFile(pr.first);
        if (code.size() != PS2_VU1_CODE_SIZE) { std::printf("missing %s\n", pr.first.c_str()); continue; }
        for (uint32_t entry : pr.second)
        {
            VU1Interpreter vu; // fresh per program/entry, as after a reset
            mem.gen = ++gen;
            mem.code = code.data();
            std::mt19937_64 rng(fnv(1469598103934665603ull, pr.first.data(), pr.first.size()) ^ entry);
            uint64_t combined = 1469598103934665603ull;
            for (int t = 0; t < trials; ++t)
            {
                VU1State st = baseState;
                const int mode = static_cast<int>(rng() % 4u);
                auto rf = [&]() -> float {
                    switch (rng() % 8u) { case 0: return 0.0f; case 1: return -0.0f; case 2: return static_cast<float>(static_cast<int64_t>(rng() % 2000) - 1000);
                    case 3: { uint32_t b = static_cast<uint32_t>(rng()); float f; std::memcpy(&f, &b, 4); return f; } // any bits: inf/nan/denormal too
                    default: return static_cast<float>(static_cast<int64_t>(rng() % 200001) - 100000) / 100.0f; }
                };
                if (mode != 0)
                    for (int r = 1; r < 32; ++r) for (int c = 0; c < 4; ++c) st.vf[r][c] = rf();
                for (int c = 0; c < 4; ++c) st.acc[c] = rf();
                if (mode == 2)
                    for (int r = 1; r < 16; ++r) st.vi[r] = static_cast<int32_t>(rng() % 0x400u);
                st.q = rf(); st.p = rf(); st.i = rf();
                data = baseData;
                const uint32_t noise = mode == 3 ? 4096u : 64u;
                for (uint32_t k = 0; k < noise; ++k)
                {
                    const uint32_t off = static_cast<uint32_t>(rng() % (PS2_VU1_DATA_SIZE / 4u)) * 4u;
                    float f = rf();
                    if (rng() & 1u) { uint32_t w = static_cast<uint32_t>(rng() % 0x400u); std::memcpy(data.data() + off, &w, 4); }
                    else std::memcpy(data.data() + off, &f, 4);
                }
                vu.state() = st;
                mem.packets.clear();
                const uint32_t budget = (rng() & 1u) ? 65536u : static_cast<uint32_t>(20u + rng() % 3000u);
                const uint32_t top = static_cast<uint32_t>(rng() % 0x400u), itop = static_cast<uint32_t>(rng() % 0x400u);
                vu.execute(code.data(), PS2_VU1_CODE_SIZE, data.data(), PS2_VU1_DATA_SIZE, gs, &mem, entry, top, itop, budget);
                if (rng() % 3u == 0u) // continue the same program (MSCNT) on the state it left
                    vu.resume(code.data(), PS2_VU1_CODE_SIZE, data.data(), PS2_VU1_DATA_SIZE, gs, &mem, top, itop, static_cast<uint32_t>(50u + rng() % 5000u));
                uint64_t h = fnv(1469598103934665603ull, &vu.state(), sizeof(VU1State));
                h = fnv(h, data.data(), data.size());
                for (auto &p : mem.packets) h = fnv(h, p.data(), p.size());
                combined = fnv(combined, &h, 8);
                std::printf("%s %x %d %016llx\n", pr.first.c_str() + 14, entry, t, static_cast<unsigned long long>(h));
            }
            std::fprintf(stderr, "%s entry %x: %016llx\n", pr.first.c_str() + 14, entry, static_cast<unsigned long long>(combined));
        }
    }
}
