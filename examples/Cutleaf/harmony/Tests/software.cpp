#include "../entry/src/main/cpp/software.h"
#include <cassert>

using namespace cutleaf;

int main()
{
    const Layout in{SourceWidth, SourceHeight};
    std::vector<uint8_t> nv12(in.size(), 128);
    for (auto crop : {"16:9", "1:1", "4:3", "9:16"}) {
        const Grade grade(crop, "Vivid", 0.1);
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
