// c++ -std=c++17 Tests/edits.cpp -o /tmp/cutleaf-edits && /tmp/cutleaf-edits
#include "../entry/src/main/cpp/edits.h"
#include <cassert>
#include <limits>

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

// Reference codes from the double-precision linear RGB matrix, sRGB
// transfer and 2x2 chroma average. Allow one video code for LUT rounding.
static void checkBlock(const std::vector<uint8_t> &dst, Layout out, int a, int b, int c, int d, int u, int v)
{
    const int plane = out.rows * out.stride;
    assert(std::abs(dst[0] - a) <= 1 && std::abs(dst[1] - b) <= 1);
    assert(std::abs(dst[out.stride] - c) <= 1 && std::abs(dst[out.stride + 1] - d) <= 1);
    assert(std::abs(dst[plane] - u) <= 1 && std::abs(dst[plane + 1] - v) <= 1);
}

static void adjustments()
{
    const Layout in{1344, 736}, out{608, 728};
    std::vector<uint8_t> src(in.size(), 128), dst(out.size(), 255);
    const int x = 352, uv = in.stride * in.rows + x;
    src[x] = 72;
    src[x + 1] = 115;
    src[in.stride + x] = 148;
    src[in.stride + x + 1] = 202;
    src[uv] = 92;
    src[uv + 1] = 162;
    struct Sample {
        const char *filter;
        double brightness, contrast, saturation;
        int a, b, c, d, u, v;
    };
    constexpr Sample samples[] = {
        {"Original", 0, 0, 0, 72, 115, 148, 202, 92, 162},
        {"Amber", 0, 0, 0, 88, 131, 162, 204, 103, 154},
        {"Fade", 0, 0, 0, 97, 127, 152, 190, 113, 145},
        {"Vivid", 0, 0, 0, 59, 118, 152, 199, 73, 175},
        {"Mono", 0, 0, 0, 75, 130, 166, 216, 128, 128},
        {"Original", 1, 0, 0, 175, 194, 210, 233, 114, 141},
        {"Original", -1, 0, 0, 16, 31, 44, 139, 105, 162},
        {"Original", 0, 1, 0, 42, 120, 167, 230, 80, 169},
        {"Original", 0, -1, 0, 120, 127, 134, 147, 122, 135},
        {"Original", 0, 0, 1, 63, 116, 148, 189, 66, 181},
        {"Original", 0, 0, -1, 88, 129, 160, 204, 128, 128},
        {"Amber", 0, 0, -1, 89, 131, 162, 207, 116, 137},
        {"Amber", 0.15, -0.35, 0.25, 119, 143, 164, 197, 110, 150},
        {"Fade", -0.1, 0.2, -0.15, 72, 117, 149, 193, 111, 147},
        {"Mono", 0.15, -0.5, 1, 118, 141, 162, 195, 128, 128},
        {"Vivid", -0.2, -0.3, 0.8, 47, 81, 124, 171, 79, 196}
    };
    for (auto s : samples) {
        Grade("4:5", s.filter, s.brightness, s.contrast, s.saturation).apply(src.data(), in, dst.data(), out);
        checkBlock(dst, out, s.a, s.b, s.c, s.d, s.u, s.v);
        assert(dst[576] == 255 && dst[720 * out.stride] == 255);
        assert(dst[out.rows * out.stride + 576] == 255 && dst[(out.rows + 360) * out.stride] == 255);
    }

    auto rejects = [](const char *filter, double b, double c, double s) {
        try {
            Grade("16:9", filter, b, c, s);
            assert(false);
        } catch (const std::invalid_argument &) {}
    };
    rejects("amber", 0, 0, 0);
    for (double value : {-1.01, 1.01, std::numeric_limits<double>::infinity(),
                         std::numeric_limits<double>::quiet_NaN()}) {
        rejects("Original", value, 0, 0);
        rejects("Mono", 0, value, 0);
        rejects("Mono", 0, 0, value);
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
    checkBlock(dst, out, 67, 53, 53, 53, 154, 128);
    Grade("1:1", "Original", -1).apply(src.data(), in, dst.data(), out);
    checkBlock(dst, out, 16, 16, 16, 16, 128, 128);

    for (auto crop : {"16:9", "1:1", "4:3", "4:5"}) {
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

static void portrait()
{
    const Grade grade("9:16", "Original", 0);
    assert(grade.width == 720 && grade.height == 1280);
    const Layout in{1344, 736}, out{752, 1296};
    std::vector<uint8_t> src(in.size(), 0), dst(out.size(), 255);
    const int uv = in.rows * in.stride, chroma = out.rows * out.stride;

    // First and last rows clamp to the source. Corner sample centers land
    // at source x = 437 + 9/32 and 841 + 23/32.
    src[437] = 32;
    src[438] = 96;
    src[719 * in.stride + 841] = 96;
    src[719 * in.stride + 842] = 160;
    // The four center pixels straddle (639.5, 359.5) symmetrically.
    src[359 * in.stride + 639] = 32;
    src[359 * in.stride + 640] = 96;
    src[360 * in.stride + 639] = 160;
    src[360 * in.stride + 640] = 224;
    // First UV pair samples at 218 + 17/32 on the chroma grid.
    src[uv + 436] = 64;
    src[uv + 437] = 192;
    src[uv + 438] = src[uv + 439] = 128;
    const int last = uv + 359 * in.stride;
    src[last + 840] = src[last + 841] = 128;
    src[last + 842] = 192;
    src[last + 843] = 64;
    grade.apply(src.data(), in, dst.data(), out);
    assert(dst[0] == 50 && dst[1279 * out.stride + 719] == 142);
    assert(dst[639 * out.stride + 359] == 74 && dst[639 * out.stride + 360] == 110);
    assert(dst[640 * out.stride + 359] == 146 && dst[640 * out.stride + 360] == 182);
    assert(dst[chroma] == 98 && dst[chroma + 1] == 158);
    const int end = chroma + 639 * out.stride;
    assert(dst[end + 718] == 158 && dst[end + 719] == 98);
    assert(dst[720] == 255 && dst[1280 * out.stride] == 255);
    assert(dst[end + 720] == 255 && dst[end + out.stride] == 255);

    Grade("9:16", "Vivid", 0.1).apply(src.data(), in, dst.data(), out);
    checkBlock(dst, out, 63, 99, 52, 69, 100, 170);
    Grade("9:16", "Amber", 0.15, -0.35, 0.25).apply(src.data(), in, dst.data(), out);
    checkBlock(dst, out, 110, 126, 105, 112, 122, 140);
    Grade("9:16", "Fade", -0.1, 0.2, -0.15).apply(src.data(), in, dst.data(), out);
    checkBlock(dst, out, 37, 87, 26, 48, 115, 152);
    Grade("9:16", "Original", -1).apply(src.data(), in, dst.data(), out);
    checkBlock(dst, out, 16, 16, 16, 16, 128, 128);

    // Red in BT.709 verifies Mono consumes both UV channels before neutralizing them.
    std::fill(src.begin(), src.begin() + uv, 63);
    for (int i = uv; i < in.size(); i += 2) {
        src[i] = 102;
        src[i + 1] = 240;
    }
    Grade("9:16", "Mono", 0.1).apply(src.data(), in, dst.data(), out);
    assert(std::abs(dst[0] - 134) <= 1 && std::abs(dst[1279 * out.stride + 719] - 134) <= 1);
    assert(dst[chroma] == 128 && dst[end + 719] == 128 && dst[end + 720] == 255);
}

static void feedCrop()
{
    const Grade feed("4:5", "Original", 0);
    assert(feed.width == 576 && feed.height == 720);
    const Grade classic("4:3", "Original", 0);
    assert(classic.width == 960 && classic.height == 720);

    // Coast columns 352 through 927, with independent NV12 stride and plane padding.
    const Layout in{1344, 736}, out{608, 728};
    std::vector<uint8_t> src(in.size(), 33), dst(out.size(), 0);
    src[352] = 50;
    src[719 * in.stride + 927] = 60;
    src[in.rows * in.stride + 352] = 90;
    src[in.rows * in.stride + 353] = 170;
    src[(in.rows + 359) * in.stride + 927] = 180;
    feed.apply(src.data(), in, dst.data(), out);
    assert(dst[0] == 50 && dst[719 * out.stride + 575] == 60);
    assert(dst[out.rows * out.stride] == 90 && dst[out.rows * out.stride + 1] == 170);
    assert(dst[(out.rows + 359) * out.stride + 575] == 180);
    assert(dst[576] == 0 && dst[out.rows * out.stride + 576] == 0);

    try {
        Grade("5:4", "Original", 0);
        assert(false);
    } catch (const std::invalid_argument &) {}
}

static void previewFrames()
{
    using Bytes = std::vector<uint8_t>;
    Bytes rgba{20, 30, 40, 0, 255, 0, 0, 80};
    const Bytes bgra{40, 30, 20, 12, 0, 0, 255, 0}, rgb{20, 30, 40, 255, 0, 0};
    const Bytes expected{20, 30, 40, 255, 255, 0, 0, 255};
    PreviewFrame frame(rgba.data(), rgba.size(), 2, 1, "RGBA_8888", "Original", 0, 0, 0);
    rgba[0] = 0; // Caller can recycle the input before the worker runs.
    assert(frame.render() == expected);
    assert(PreviewFrame(bgra.data(), bgra.size(), 2, 1, "BGRA_8888", "Original", 0, 0, 0).render() == expected);
    assert(PreviewFrame(rgb.data(), rgb.size(), 2, 1, "RGB_888", "Original", 0, 0, 0).render() == expected);
    const Bytes packed{0, 248, 224, 7, 31, 0, 16, 132};
    const Bytes expanded{255, 0, 0, 255, 0, 255, 0, 255, 0, 0, 255, 255, 132, 130, 132, 255};
    assert(PreviewFrame(packed.data(), packed.size(), 2, 2, "RGB_565", "Original", 0, 0, 0).render() == expanded);

    const Bytes ramp{0, 0, 0, 80, 80, 80, 180, 180, 180};
    auto look = [&](const char *filter, double brightness) {
        return PreviewFrame(ramp.data(), ramp.size(), 3, 1, "RGB_888", filter, brightness, 0, 0).render();
    };
    const auto bright = look("Original", 1);
    assert(std::abs(bright[0] - 170) <= 1 && bright[0] == bright[1] && bright[1] == bright[2]);
    assert(look("Original", -0.2)[4] < look("Original", 0)[4] && look("Original", 0)[4] < bright[4]);
    const auto amber = look("Amber", 0);
    assert(amber[8] > amber[9] && amber[9] > amber[10] && amber[11] == 255);
    const auto mono = PreviewFrame(rgb.data(), rgb.size(), 2, 1, "RGB_888", "Mono", 0, 0, 1).render();
    assert(std::abs(mono[4] - 127) <= 1 && mono[4] == mono[5] && mono[5] == mono[6]);

    auto rejects = [&](size_t size, double width, double height, const char *format,
                       const char *filter = "Original", double contrast = 0) {
        try {
            PreviewFrame(rgb.data(), size, width, height, format, filter, 0, contrast, 0);
            assert(false);
        } catch (const std::invalid_argument &) {}
    };
    rejects(5, 2, 1, "RGB_888");
    rejects(6, 2, 1, "RGBA_8888");
    rejects(6, 1, 1, "RGB_888");
    rejects(6, 1, 2, "RGB_888");
    rejects(6, 1.5, 1, "RGB_888");
    rejects(0, 0, 0, "RGB_888");
    rejects(6, 1281, 1, "RGB_888");
    rejects(6, 1280, 721, "RGB_888");
    rejects(6, 2, 1, "BGR_888");
    rejects(6, 2, 1, "RGB_888", "Unknown");
    rejects(6, 2, 1, "RGB_888", "Fade", std::numeric_limits<double>::quiet_NaN());
}

int main()
{
    timing();
    mono();
    adjustments();
    pixels();
    feedCrop();
    portrait();
    previewFrames();
}
