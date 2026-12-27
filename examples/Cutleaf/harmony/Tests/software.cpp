#include "../entry/src/main/cpp/software.h"
#include <cassert>

using namespace cutleaf;

static void checkCrops(const Layout in, std::vector<uint8_t> &nv12, const char *filter)
{
    for (auto crop : {"16:9", "1:1", "4:3", "9:16", "4:5"}) {
        const Grade grade(crop, filter, 0.1, -0.25, 0.3);
        SoftwareEncoder encoder(grade);
        const auto key = encoder.encode(nv12.data(), in, grade);
        assert(key.config > 4 && key.size > key.config + 4);
        assert((key.data[4] & 31) == 7); // SPS
        assert((key.data[key.config + 4] & 31) == 5); // IDR
        nv12[SourceWidth * 100 + SourceWidth / 2] ^= 64;
        const auto delta = encoder.encode(nv12.data(), in, grade);
        assert(delta.config == 0 && delta.size > 4);
        assert((delta.data[4] & 31) == 1); // P slice
    }
}

int main()
{
    const Layout in{SourceWidth, SourceHeight};
    std::vector<uint8_t> nv12(in.size(), 128);
    checkCrops(in, nv12, "Vivid");

    // Exercise intra prediction on edges and residual masks at different contrasts.
    for (int i = 0; i < in.size(); ++i) nv12[i] = uint8_t(i / 9 + (i / SourceWidth) * 3);
    checkCrops(in, nv12, "Amber");
    for (uint32_t i = 0; i < nv12.size(); ++i) {
        nv12[i] = uint8_t(((i * 2654435761u) ^ (i * 17798391u)) >> 24);
    }
    checkCrops(in, nv12, "Fade");
}
