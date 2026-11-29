#pragma once
#include <cstdint>
#include <vector>
#include "runtime/gs/ps2_gif_arbiter.h"
constexpr uint32_t PS2_VU1_CODE_SIZE = 16u * 1024u;
constexpr uint32_t PS2_VU1_DATA_SIZE = 16u * 1024u;
class PS2Memory
{
public:
    uint64_t gen = 1;
    std::vector<std::vector<uint8_t>> packets;
    uint8_t *code = nullptr;
    uint8_t *getVU1Code() const { return code; }
    uint8_t *getVU0Code() const { return code; }
    uint64_t getVU1CodeGeneration() const { return gen; }
    uint64_t getVU0CodeGeneration() const { return gen; }
    void submitGifPacket(GifPathId, const uint8_t *data, uint32_t size) { packets.emplace_back(data, data + size); }
};
