#pragma once
#include <cstdint>
#include <vector>
// Harness stand-in: records every GIF packet the VU1 kicks.
class GS
{
public:
    std::vector<std::vector<uint8_t>> packets;
    void processGIFPacket(const uint8_t *data, uint32_t size) { packets.emplace_back(data, data + size); }
};
