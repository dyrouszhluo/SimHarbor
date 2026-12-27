// c++ -std=c++17 Tests/edits.cpp -o /tmp/cutleaf-edits && /tmp/cutleaf-edits
#include "../entry/src/main/cpp/edits.h"
#include <cassert>

using namespace cutleaf;

static void timing()
{
    Timeline plan;
    plan.append({0, 4, 2});
    plan.append({4, 7.5, 2});
    assert(plan.duration == 3.75);
    assert(plan.audioFrames() == 180000);
    assert(plan.videoFrames() == 113);
    assert(plan.sourceFrame(0) == 0);
    assert(plan.sourceFrame(112) == 224);
    assert(plan.sourceTime(2) == 4);

    Timeline fast;
    fast.append({0, 8, 1.75});
    assert(std::round(fast.duration * 1000) == 4571);
    assert(fast.videoFrames() == 138);
    assert(fast.audioFrames() == 219429);
    assert(fast.sourceFrame(136) == 238);

    assert(fast.sourceFrame(137) == 239);

    Timeline fraction;
    fraction.append({0, 1 + 1.0 / VideoScale, 1});
    assert(fraction.videoFrames() == 31 && fraction.sourceFrame(30) == 30);
    assert(fraction.videoTicks() == VideoScale + 1);

    Timeline gap;
    gap.append({1, 2, 0.5});
    gap.append({4, 6, 2});
    assert(gap.duration == 3);
    assert(gap.sourceFrame(0) == 30);
    assert(gap.sourceFrame(1) == 30);
    assert(gap.sourceFrame(59) == 59);
    assert(gap.sourceFrame(60) == 120);
    assert(gap.sourceFrame(89) == 178);
    try {
        gap.append({5.9, 6.5, 1});
        assert(false);
    } catch (const std::invalid_argument &) {}

    std::vector<int16_t> input(SampleRate * 8 * Channels);
    input[SampleRate * Channels] = 42;
    input[SampleRate * Channels + 1] = -42;
    input[4 * SampleRate * Channels] = 127;
    input[4 * SampleRate * Channels + 5] = -255;
    int16_t stereo[4];
    gap.audio(input, 0, 2, stereo);
    assert(stereo[0] == 42 && stereo[1] == -42 && stereo[2] == 21 && stereo[3] == -21);
    gap.audio(input, 2 * SampleRate, 2, stereo);
    assert(stereo[0] == 127 && stereo[1] == 0 && stereo[2] == 0 && stereo[3] == -255);
}

static void mono()
{
    // Limited-range BT.709 primaries, mid-gray and endpoints. Expected
    // video codes come from the linear RGB matrix and sRGB output curve.
    struct Sample { uint8_t y, u, v, normal, lighter, darker; };
    constexpr Sample samples[] = {
        {63, 102, 240, 125, 134, 115}, // red
        {173, 42, 26, 217, 221, 213},  // green
        {32, 240, 118, 64, 84, 16},    // blue
        {126, 128, 128, 137, 145, 129},
        {16, 128, 128, 16, 16, 16},
        {235, 128, 128, 235, 235, 235},
    };
    const Layout size{SourceWidth, SourceHeight};
    std::vector<uint8_t> src(size.size(), 128), dst(size.size());
    const int plane = size.stride * size.rows;
    int x = 0;
    for (auto s : samples) {
        src[x] = src[x + 1] = src[x + size.stride] = src[x + size.stride + 1] = s.y;
        src[plane + x] = s.u;
        src[plane + x + 1] = s.v;
        x += 2;
    }
    Grade("16:9", "Original", 0).apply(src.data(), size, dst.data(), size);
    assert(dst == src);
    for (double brightness : {0., 0.1, -0.1}) {
        Grade("16:9", "Mono", brightness).apply(src.data(), size, dst.data(), size);
        x = 0;
        for (auto s : samples) {
            const int expected = brightness == 0 ? s.normal : brightness > 0 ? s.lighter : s.darker;
            for (int i : {x, x + 1, x + size.stride, x + size.stride + 1}) {
                assert(std::abs(dst[i] - expected) <= 1);
            }
            x += 2;
        }
        assert(std::all_of(dst.begin() + plane, dst.end(), [](uint8_t v) { return v == 128; }));
    }
}

static void pixels()
{
    const Layout in{1344, 736}, out{768, 736};
    std::vector<uint8_t> src(in.size(), 33);
    std::vector<uint8_t> dst(out.size(), 0);
    src[280] = 50;
    src[719 * in.stride + 999] = 60;
    const int uv = in.stride * in.rows;
    src[uv + 280] = src[uv + 281] = 128;
    src[uv + 359 * in.stride + 998] = src[uv + 359 * in.stride + 999] = 128;
    Grade("1:1", "Mono", 0).apply(src.data(), in, dst.data(), out);
    assert(dst[0] == 16 && dst[719 * out.stride + 719] == 27);
    assert(dst[720] == 0 && dst[out.stride * out.rows] == 128);
    assert(dst[(out.rows + 359) * out.stride + 719] == 128);
    assert(dst[(out.rows + 359) * out.stride + 720] == 0);
    src[uv + 280] = 148;
    Grade("1:1", "Vivid", 0.1).apply(src.data(), in, dst.data(), out);
    assert(dst[0] == 72 && dst[out.stride * out.rows] == 157);
    Grade("1:1", "Original", -1).apply(src.data(), in, dst.data(), out);
    assert(dst[0] == 16 && dst[out.stride * out.rows] == 148);

    for (auto crop : {"16:9", "1:1", "4:3", "9:16"}) {
        const Grade grade(crop, "Original", 0);
        const Layout exact{grade.width, grade.height};
        dst.resize(exact.size());
        grade.apply(src.data(), in, dst.data(), exact);
        const int x = (SourceWidth - grade.width) / 2;
        const int y = (SourceHeight - grade.height) / 2;
        assert(dst[0] == src[y * in.stride + x]);
        assert(dst[exact.rows * exact.stride] == src[(in.rows + y / 2) * in.stride + x]);
    }
}

int main()
{
    timing();
    mono();
    pixels();
}
