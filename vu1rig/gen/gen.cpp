// Static VU1 recompiler, step 1 (generator). Built against the VU1 interpreter itself (friend access), it
// decodes each pair of a program image with the interpreter's own decoder and emits one VU1Interpreter member
// function per program that runs the program's ordinary pairs exactly as VU1Interpreter::run() would: same
// ready-cycle stall, same execUpper/execLower calls, same scoreboard latencies, same branch bookkeeping, same
// advanceOneCycle(). Pairs with an E-bit or a D/T bit, and anything it does not know, go back to run().
//   gen <out.inc> <image.bin>:<entry,entry,...> [...]
#include "runtime/ps2_vu1.h"
#include "runtime/ps2_memory.h"
#include "runtime/gs/gs_frontend.h"
#include <cstdio>
#include <cstring>
#include <set>
#include <string>
#include <vector>
#include <regex>

static std::string upperCall(uint32_t w)
{
    const uint32_t op = w & 0x3Fu;
    const uint32_t code = op < 0x3Cu ? op : ((w & 3u) | ((w >> 4) & 0x7Cu));
    const uint32_t dest = (w >> 21) & 0xFu;
    char buf[96];
    if (op >= 0x3Cu && (code == 0x2Fu || code == 0x30u))
    {
        std::snprintf(buf, sizeof(buf), "vu.m_currentUpperInstruction = 0x%08xu", w);
        return buf;
    }
    bool fmac = false;
    if (code <= 0x0Fu || (code >= 0x18u && code <= 0x1Bu)) fmac = true;
    switch (code) { case 0x1C: case 0x1E: case 0x2A: case 0x20: case 0x22: case 0x28: case 0x21: case 0x23: case 0x29:
                    case 0x24: case 0x26: case 0x2C: case 0x25: case 0x27: case 0x2D: fmac = true; break; default: break; }
    const bool simple = op < 0x3Cu ? ((op >= 0x10u && op <= 0x17u) || op == 0x1Du || op == 0x1Fu || op == 0x2Bu || op == 0x2Fu)
                                   : ((code >= 0x10u && code <= 0x17u) || code == 0x1Du);
    if (simple)
        std::snprintf(buf, sizeof(buf), "Vu1Compiled::upperSimple<0x%08xu>(vu)", w);
    else if (fmac && dest != 0u)
        std::snprintf(buf, sizeof(buf), "Vu1Compiled::upperFmacFast<0x%08xu>(vu)", w);
    else
        std::snprintf(buf, sizeof(buf), "vu.execUpper(0x%08xu)", w);
    return buf;
}

static uint32_t g_maxVfLatency = 0, g_maxViLatency = 0;

struct Vu1CompiledGen
{
    // Largest scoreboard latency any instruction can set, found by decoding every opcode (registers non-zero,
    // all lanes), so a slot written before a block is known to be ready once the block has run that long.
    static void sweepLatencies()
    {
        VU1Interpreter vu;
        std::vector<uint8_t> code(16, 0u);
        auto check = [&](uint32_t lower, uint32_t upper) {
            std::memcpy(code.data(), &lower, 4); std::memcpy(code.data() + 4, &upper, 4);
            const auto d = vu.decodeInstructionPair(code.data(), 0u);
            const auto &lu = d.lowerUsage, &uu = d.upperUsage;
            if (lu.vfWrite.reg != 0u && lu.vfWrite.lanes) g_maxVfLatency = std::max<uint32_t>(g_maxVfLatency, lu.vfLatency ? lu.vfLatency : lu.latency);
            if (uu.vfWrite.reg != 0u && uu.vfWrite.lanes) g_maxVfLatency = std::max<uint32_t>(g_maxVfLatency, uu.vfLatency ? uu.vfLatency : uu.latency);
            if (static_cast<uint32_t>(lu.viWrite) & 0xFFFEu) g_maxViLatency = std::max<uint32_t>(g_maxViLatency, lu.viLatency ? lu.viLatency : lu.latency);
        };
        const uint32_t fields = (0xFu << 21) | (5u << 16) | (6u << 11) | (7u << 6);
        for (uint32_t hi = 0; hi < 0x80u; ++hi)
            for (uint32_t lo = 0; lo < 0x800u; ++lo)
                check((hi << 25) | fields | lo, 0x000002FFu); // all low 11 bits: funct and funct2 variants
        for (uint32_t lo = 0; lo < 0x800u; ++lo)
            check(0x8000033Cu, fields | lo);
        std::fprintf(stderr, "max scoreboard latency: vf %u, vi %u\n", g_maxVfLatency, g_maxViLatency);
    }

    static void emitProgram(FILE *realOut, int index, const std::vector<uint8_t> &code, uint64_t hash, const std::vector<uint32_t> &entries)
    {
        char *membuf = nullptr;
        size_t memlen = 0;
        FILE *out = open_memstream(&membuf, &memlen);
        VU1Interpreter vu;
        const uint32_t pairs = static_cast<uint32_t>(code.size() / 8u);
        auto dec = [&](uint32_t idx) { return vu.decodeInstructionPair(code.data(), idx * 8u); };
        // reachable pairs: follow fall-through, branch targets and E-bit continuations (MSCNT resumes there)
        std::vector<uint8_t> seen(pairs, 0u);
        std::vector<std::pair<uint32_t, bool>> work; // (pair, single): a delay-slot pair that runs on its own
        for (uint32_t e : entries) work.push_back({e / 8u, false});
        while (!work.empty())
        {
            uint32_t idx = work.back().first;
            const bool single = work.back().second;
            work.pop_back();
            while (idx < pairs && !seen[idx])
            {
                seen[idx] = 1u;
                uint32_t lower = 0, upper = 0;
                std::memcpy(&lower, code.data() + idx * 8u, 4); std::memcpy(&upper, code.data() + idx * 8u + 4u, 4);
                if (single) break;
                const uint32_t op = (lower >> 25) & 0x7Fu;
                const bool iBit = (upper & 0x80000000u) != 0u;
                if (!iBit && (op == 0x20u || op == 0x21u || (op >= 0x28u && op <= 0x2Fu)))
                {
                    const int32_t imm = static_cast<int32_t>(lower << 21) >> 21;
                    work.push_back({static_cast<uint32_t>(static_cast<int32_t>(idx) + 1 + imm) % pairs, false});
                    if (op == 0x20u || op == 0x21u) { work.push_back({idx + 1u, true}); break; }
                }
                if (!iBit && (op == 0x24u || op == 0x25u)) { work.push_back({idx + 1u, true}); break; }
                if (upper & 0x40000000u) { work.push_back({idx + 1u, true}); break; }
                ++idx;
            }
        }
        char name[64];
        std::snprintf(name, sizeof(name), "compiled_%016llx", static_cast<unsigned long long>(hash));
        std::fprintf(out, "// program %016llx\ntemplate <>\nvoid Vu1Compiled::program<%d>(VU1Interpreter &vu, uint8_t *vuCode, uint32_t codeSize, uint8_t *vuData, uint32_t dataSize, GS &gs, PS2Memory *memory, uint64_t budgetEnd)\n{\n", static_cast<unsigned long long>(hash), index);
        std::fprintf(out, "    (void)vuCode; (void)codeSize;\n    const uint64_t *hints = vu1CommitHintsFor(&vu);\n    const bool commitFlags = tl_vu1CommitFlags;\n    if (m_state.ebit || m_state.haltAfterDelaySlot)\n        return;\ndispatch:\n    switch (m_state.pc)\n    {\n");
        auto compilable = [&](uint32_t idx) {
            if (idx >= pairs || !seen[idx]) return false;
            const auto d = dec(idx);
            return !d.eBit && !d.dBit && !d.tBit && !d.upperUsage.reserved && !d.lowerUsage.reserved;
        };
        // Block tops: the first pair, entries, branch targets, and any pair whose predecessor isn't compiled or
        // is a delay slot after an unconditional branch/jump or an E-bit (reached only through dispatch).
        std::vector<uint8_t> blockStart(pairs, 0u);
        for (uint32_t e : entries) blockStart[(e / 8u) % pairs] = 1u;
        for (uint32_t idx = 0; idx < pairs; ++idx)
        {
            uint32_t lower = 0, upper = 0;
            std::memcpy(&lower, code.data() + idx * 8u, 4); std::memcpy(&upper, code.data() + idx * 8u + 4u, 4);
            const uint32_t op = (lower >> 25) & 0x7Fu;
            const bool iBit = (upper & 0x80000000u) != 0u;
            if (!iBit && (op == 0x20u || op == 0x21u || (op >= 0x28u && op <= 0x2Fu)))
            {
                const int32_t imm = static_cast<int32_t>(lower << 21) >> 21;
                blockStart[static_cast<uint32_t>(static_cast<int32_t>(idx) + 1 + imm) % pairs] = 1u;
            }
            const bool uncond = !iBit && (op == 0x20u || op == 0x21u || op == 0x24u || op == 0x25u);
            if (idx + 2u < pairs && (uncond || (upper & 0x40000000u)))
                blockStart[idx + 2u] = 1u;
            if (idx == 0u || !compilable(idx - 1u))
                blockStart[idx] = 1u;
            if (idx >= 2u && !compilable(idx - 2u))
                blockStart[idx] = 1u;
        }
        int count = 0;
        for (uint32_t idx = 0; idx < pairs; ++idx)
            if (compilable(idx))
            {
                ++count;
                if (blockStart[idx])
                    std::fprintf(out, "    case 0x%xu: goto P%x;\n", idx * 8u, idx * 8u);
            }
        std::fprintf(out, "    default: return;\n    }\n");
        // Scoreboard reads that can never stall are left out. Within a straight run of pairs entered only at its
        // top (block), every pair advances at least one cycle, so pair i runs at least (i - j) cycles after pair j:
        // a slot last written in the block at j with latency L is ready by i when i - j >= L, and a slot not
        // written in the block was written before it (at most L_max - 1 cycles past the block's first cycle), so
        // it is ready when i + 1 >= L_max. Only block tops are dispatch targets; any other pc goes back to run().
        int lastVf[32][4], lastVi[16];
        uint32_t latVf[32][4], latVi[16];
        uint32_t pos = 0;
        uint32_t elided = 0, kept = 0;
        for (uint32_t idx = 0; idx < pairs; ++idx)
        {
            if (!compilable(idx)) continue;
            const auto d = dec(idx);
            const uint32_t pc = idx * 8u;
            if (blockStart[idx])
            {
                pos = 0;
                for (auto &r : lastVf) for (int &v : r) v = -1;
                for (int &v : lastVi) v = -1;
            }
            std::fprintf(out, "P%x: // %08x %08x\n    {\n", pc, d.upper, d.lower);
            std::fprintf(out, "        if (m_cycle >= budgetEnd || m_stopRequested)\n            return;\n");
            // ready cycle, the same reads run() makes through its plan
            std::string reads;
            const decltype(d.upperUsage) *usages[2] = {&d.upperUsage, &d.lowerUsage};
            for (auto *u : usages)
            {
                for (uint32_t i = 0; i < u->vfReadCount; ++i)
                    for (uint32_t c = 0; c < 4u; ++c)
                        if (u->vfRead[i].lanes & (8u >> c))
                        {
                            const uint32_t reg = u->vfRead[i].reg;
                            const bool safe = lastVf[reg][c] >= 0 ? pos - static_cast<uint32_t>(lastVf[reg][c]) >= latVf[reg][c] : pos + 1u >= g_maxVfLatency;
                            if (safe) { ++elided; continue; }
                            ++kept;
                            reads += "            r = std::max(r, m_vfReady[" + std::to_string(reg) + "][" + std::to_string(c) + "]);\n";
                        }
                for (uint32_t b = u->viRead & 0xFFFEu; b; b &= b - 1u)
                {
                    const int reg = __builtin_ctz(b);
                    const bool safe = lastVi[reg] >= 0 ? pos - static_cast<uint32_t>(lastVi[reg]) >= latVi[reg] : pos + 1u >= g_maxViLatency;
                    if (safe) { ++elided; continue; }
                    ++kept;
                    reads += "            r = std::max(r, m_viReady[" + std::to_string(reg) + "]);\n";
                }
                for (uint32_t c = 0; c < 4u; ++c)
                    if (u->accRead & (8u >> c))
                        ++elided; // written with latency kAccForwardLatency (1): always ready by the next pair
            }
            const auto &lu = d.lowerUsage;
            if (lu.pipeline == VU1Interpreter::PipelineFdiv) reads += "            if (m_fdiv.valid) r = std::max(r, m_fdiv.readyCycle);\n";
            if (lu.pipeline == VU1Interpreter::PipelineEfu) reads += "            r = std::max(r, m_efuResourceReady);\n";
            if (lu.waitQ) reads += "            if (m_fdiv.valid) r = std::max(r, m_fdiv.readyCycle);\n";
            if (lu.waitP) reads += "            for (const ScalarPipelineEntry &e : m_efu) if (e.valid) r = std::max(r, e.readyCycle);\n";
            if (lu.pipeline == VU1Interpreter::PipelineXgkick) reads += "            if (m_xgkick.active) r = std::max(r, m_cycle + 1u);\n";
            if (!reads.empty())
            {
                std::fprintf(out, "        auto ready = [&]() -> uint64_t\n        {\n            uint64_t r = m_cycle;\n%s            return r;\n        };\n", reads.c_str());
                std::fprintf(out, "        for (uint64_t rc = ready(); rc > m_cycle; rc = ready())\n        {\n            if (rc >= budgetEnd)\n                return;\n            while (m_cycle < rc)\n                Vu1Compiled::advance(vu, hints, commitFlags);\n        }\n");
            }
            const uint32_t viBits = static_cast<uint32_t>(lu.viWrite) & 0xFFFEu;
            const int writtenVi = viBits ? __builtin_ctz(viBits) : 0;
            if (writtenVi)
                std::fprintf(out, "        const int32_t oldVi = m_state.vi[%d];\n", writtenVi);
            if (d.iBit)
            {
                float imm; std::memcpy(&imm, &d.lower, 4);
                std::fprintf(out, "        %s;\n        {\n            uint32_t bits = 0x%08xu;\n            float immediate;\n            std::memcpy(&immediate, &bits, sizeof(immediate));\n            m_state.i = normalizeOperand(immediate);\n        }\n", upperCall(d.upper).c_str(), d.lower);
            }
            else if (d.upperVfShadowReg != 0u)
            {
                std::fprintf(out, "        {\n            float oldVf[4]; float upperVf[4];\n            std::memcpy(oldVf, m_state.vf[%u], sizeof(oldVf));\n            %s;\n            std::memcpy(upperVf, m_state.vf[%u], sizeof(upperVf));\n            std::memcpy(m_state.vf[%u], oldVf, sizeof(oldVf));\n            execLower(0x%08xu, vuData, dataSize, gs, memory, 0x%08xu);\n            std::memcpy(m_state.vf[%u], upperVf, sizeof(upperVf));\n        }\n",
                             d.upperVfShadowReg, upperCall(d.upper).c_str(), d.upperVfShadowReg, d.upperVfShadowReg, d.lower, d.upper, d.upperVfShadowReg);
            }
            else
                std::fprintf(out, "        %s;\n        Vu1Compiled::lowerFast<0x%08xu>(vu, vuData, dataSize, gs, memory, 0x%08xu);\n", upperCall(d.upper).c_str(), d.lower, d.upper);
            std::fprintf(out, "        m_viBranchBackupValid = false;\n");
            if (writtenVi)
                std::fprintf(out, "        m_state.vi[%d] = static_cast<int16_t>(m_state.vi[%d]);\n", writtenVi, writtenVi);
            // scoreboard writes, same order as run()'s plan
            const auto lw = lu.vfWrite;
            if (lw.reg != 0u && d.suppressedLowerVf != lw.reg)
            {
                const uint32_t lat = lu.vfLatency ? lu.vfLatency : lu.latency;
                for (uint32_t c = 0; c < 4u; ++c) if (lw.lanes & (8u >> c)) std::fprintf(out, "        m_vfReady[%u][%u] = m_cycle + %uu;\n", lw.reg, c, lat);
            }
            const auto uw = d.upperUsage.vfWrite;
            if (uw.reg != 0u)
            {
                const uint32_t lat = d.upperUsage.vfLatency ? d.upperUsage.vfLatency : d.upperUsage.latency;
                for (uint32_t c = 0; c < 4u; ++c) if (uw.lanes & (8u >> c)) std::fprintf(out, "        m_vfReady[%u][%u] = m_cycle + %uu;\n", uw.reg, c, lat);
            }
            for (uint32_t b = viBits; b; b &= b - 1u)
                std::fprintf(out, "        m_viReady[%d] = m_cycle + %uu;\n", __builtin_ctz(b), lu.viLatency ? lu.viLatency : lu.latency);
            for (uint32_t c = 0; c < 4u; ++c)
                if (d.upperUsage.accWrite & (8u >> c)) std::fprintf(out, "        m_accReady[%u] = m_cycle + kAccForwardLatency;\n", c);
            if (lw.reg != 0u && d.suppressedLowerVf != lw.reg)
                for (uint32_t c = 0; c < 4u; ++c) if (lw.lanes & (8u >> c)) { lastVf[lw.reg][c] = static_cast<int>(pos); latVf[lw.reg][c] = lu.vfLatency ? lu.vfLatency : lu.latency; }
            if (uw.reg != 0u)
                for (uint32_t c = 0; c < 4u; ++c) if (uw.lanes & (8u >> c)) { lastVf[uw.reg][c] = static_cast<int>(pos); latVf[uw.reg][c] = d.upperUsage.vfLatency ? d.upperUsage.vfLatency : d.upperUsage.latency; }
            for (uint32_t b = viBits; b; b &= b - 1u) { lastVi[__builtin_ctz(b)] = static_cast<int>(pos); latVi[__builtin_ctz(b)] = lu.viLatency ? lu.viLatency : lu.latency; }
            ++pos;
            if (writtenVi && lu.delaysNextBranchRead)
                std::fprintf(out, "        recordViWriteForBranch(%d, oldVi);\n", writtenVi);
            std::fprintf(out, "        m_state.vf[0][0] = 0.0f;\n        m_state.vf[0][1] = 0.0f;\n        m_state.vf[0][2] = 0.0f;\n        m_state.vf[0][3] = 1.0f;\n        m_state.vi[0] = 0;\n");
            std::fprintf(out, "        if (g_ps2xVu1StepHook)\n            g_ps2xVu1StepHook(vu, 0x%xu, 0x%08xu, 0x%08xu);\n", pc, d.lower, d.upper);
            const uint32_t next = (pc + 8u >= code.size()) ? 0u : pc + 8u;
            std::fprintf(out, "        m_state.pc = 0x%xu;\n        if (m_state.branchPending)\n        {\n            if (m_state.branchDelay == 0u)\n            {\n                m_state.pc = m_state.branchTarget & microAddressMask();\n                m_state.branchPending = false;\n            }\n            else\n                --m_state.branchDelay;\n        }\n        Vu1Compiled::advance(vu, hints, commitFlags);\n", next);
            if (compilable(next / 8u))
                std::fprintf(out, "        if (m_state.pc == 0x%xu)\n            goto P%x;\n        goto dispatch;\n    }\n", next, next);
            else
                std::fprintf(out, "        goto dispatch;\n    }\n");
        }
        std::fprintf(out, "}\n\n");
        std::fclose(out);
        std::string text(membuf, memlen);
        std::free(membuf);
        text = std::regex_replace(text, std::regex("([^\\w.:>])(m_\\w+)"), "$1vu.$2");
        text = std::regex_replace(text, std::regex("([^\\w.:>])(execUpper|execLower|advanceTo|advanceOneCycle|recordViWriteForBranch|normalizeOperand|microAddressMask)\\("), "$1vu.$2(");
        text = std::regex_replace(text, std::regex("([^\\w:])(kAccForwardLatency|ScalarPipelineEntry)"), "$1VU1Interpreter::$2");
        std::fputs(text.c_str(), realOut);
        (void)name;
        std::fprintf(stderr, "program %016llx: %d pairs compiled, %u scoreboard reads left out, %u kept\n", static_cast<unsigned long long>(hash), count, elided, kept);
    }
};

int main(int argc, char **argv)
{
    if (argc < 3) { std::fprintf(stderr, "usage: gen out.inc image.bin:e1,e2 ...\n"); return 1; }
    FILE *out = std::fopen(argv[1], "w");
    std::fprintf(out, "// Generated by vu1rig/gen (static VU1 recompiler, step 1). Do not edit.\n\n");
    Vu1CompiledGen::sweepLatencies();
    std::vector<std::pair<uint64_t, std::string>> table;
    for (int a = 2; a < argc; ++a)
    {
        std::string spec = argv[a];
        const size_t colon = spec.find(':');
        const std::string path = spec.substr(0, colon);
        std::vector<uint32_t> entries;
        for (size_t p = colon + 1; p < spec.size();) { size_t q = spec.find(',', p); if (q == std::string::npos) q = spec.size(); entries.push_back(static_cast<uint32_t>(std::stoul(spec.substr(p, q - p), nullptr, 0))); p = q + 1; }
        std::vector<uint8_t> code(PS2_VU1_CODE_SIZE);
        FILE *f = std::fopen(path.c_str(), "rb");
        if (!f || std::fread(code.data(), 1, code.size(), f) != code.size()) { std::fprintf(stderr, "cannot read %s\n", path.c_str()); return 1; }
        std::fclose(f);
        uint64_t h = 1469598103934665603ull;
        for (uint8_t b : code) h = (h ^ b) * 1099511628211ull;
        Vu1CompiledGen::emitProgram(out, static_cast<int>(table.size()), code, h, entries);
        table.push_back({h, path});
    }
    std::fprintf(out, "const Vu1Compiled::Entry Vu1Compiled::kPrograms[] = {\n");
    for (size_t i = 0; i < table.size(); ++i) std::fprintf(out, "    {0x%016llxull, &Vu1Compiled::program<%d>},\n", static_cast<unsigned long long>(table[i].first), static_cast<int>(i));
    std::fprintf(out, "    {0ull, nullptr},\n};\n");
    std::fclose(out);
}
