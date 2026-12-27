#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

namespace cutleaf {
// Coast is a constant-rate 30 fps MP4 with stereo 48 kHz audio.
constexpr int SourceSeconds = 8;
constexpr int FrameRate = 30;
constexpr int VideoScale = 90000;
constexpr int FrameTicks = VideoScale / FrameRate;
constexpr int AacFrames = 1024;
constexpr int SampleRate = 48000;
constexpr int Channels = 2;
constexpr int SourceWidth = 1280;
constexpr int SourceHeight = 720;

struct Segment {
    double start, end, speed;
};

struct Timeline {
    std::vector<Segment> clips;
    double duration = 0;

    void append(Segment clip)
    {
        const double previous = clips.empty() ? 0 : clips.back().end;
        if (!(clip.start >= previous && clip.end > clip.start && clip.end <= SourceSeconds &&
              clip.speed >= 0.5 && clip.speed <= 2)) {
            throw std::invalid_argument("Invalid Coast trim range or speed");
        }
        duration += (clip.end - clip.start) / clip.speed;
        clips.push_back(clip);
    }

    // Assign every output timestamp to the source, including jumps over deleted ranges.
    double sourceTime(double time) const
    {
        for (const auto &clip : clips) {
            const double length = (clip.end - clip.start) / clip.speed;
            if (time < length) return clip.start + time * clip.speed;
            time -= length;
        }
        return clips.back().end;
    }

    // Quantize once to MP4 ticks. A partial frame holds its image until the cut.
    int videoTicks() const { return std::max(1, int(std::round(duration * VideoScale))); }
    int videoFrames() const { return (videoTicks() + FrameTicks - 1) / FrameTicks; }
    int audioFrames() const { return std::max(1, int(std::round(duration * SampleRate))); }

    int sourceFrame(int outputFrame) const
    {
        return int(std::floor(sourceTime(double(outputFrame) / FrameRate) * FrameRate + 1e-8));
    }

    // Resample both channels at the same fractional position. Speed changes pitch.
    void audio(const std::vector<int16_t> &pcm, int first, int count, int16_t *out) const
    {
        const int last = int(pcm.size()) / Channels - 1;
        if (last < 0) throw std::runtime_error("Empty decoded audio");
        for (int i = first; i < first + count; ++i) {
            const double position = sourceTime(double(i) / SampleRate) * SampleRate;
            const int a = std::min(int(position), last);
            const int b = std::min(a + 1, last);
            const double fraction = position - std::floor(position);
            for (int ch = 0; ch < Channels; ++ch) {
                const double left = pcm[a * Channels + ch];
                *out++ = int16_t(std::round(left + fraction * (pcm[b * Channels + ch] - left)));
            }
        }
    }
};

struct Layout {
    int stride, rows;
    int size() const { return stride * rows * 3 / 2; }
};

// Match the Core Image grade in Render.swift. Coast is untagged HD video:
// use the Rec.709 matrix and Apple's video transfer into linear sRGB. Apply
// contrast and brightness in linear light, then encode sRGB for the output.
// Two 12-bit tables keep all transfer-function powers out of the pixel loop.
struct Mono {
    static constexpr int Scale = 4096;
    float linear[Scale + 1];
    uint8_t luma[Scale + 1];

    explicit Mono(double brightness)
    {
        constexpr double contrast = 1.22;
        const double bias = 0.22 * (1 - contrast) + brightness * 100 / 250;
        for (int i = 0; i <= Scale; ++i) {
            const double value = double(i) / Scale;
            linear[i] = float(std::pow(value, 1 / 0.51));
            const double light = std::clamp(value * contrast + bias, 0.0, 1.0);
            const double srgb = light <= 0.0031308 ? 12.92 * light : 1.055 * std::pow(light, 1 / 2.4) - 0.055;
            luma[i] = uint8_t(std::round(16 + 219 * srgb));
        }
    }

    static int index(float channel)
    {
        return std::clamp(int(channel * Scale + 0.5f), 0, Scale);
    }

    void apply(const uint8_t *y, const uint8_t *uv, uint8_t *dst, int width) const
    {
        for (int x = 0; x < width; x += 2) {
            const float u = (uv[x] - 128) / 224.f;
            const float v = (uv[x + 1] - 128) / 224.f;
            const float red = 1.5748f * v;
            const float blue = 1.8556f * u;
            const float green = -(0.2126f * red + 0.0722f * blue) / 0.7152f;
            for (int i = x; i < x + 2; ++i) {
                const float level = (y[i] - 16) / 219.f;
                const float light = 0.2126f * linear[index(level + red)] +
                                    0.7152f * linear[index(level + green)] +
                                    0.0722f * linear[index(level + blue)];
                dst[i] = luma[index(light)];
            }
        }
    }
};

struct Grade {
    int width = SourceWidth, height = SourceHeight;
    int offset = 0;
    double saturation = 1;
    std::optional<Mono> mono;

    Grade(const std::string &crop, const std::string &filter, double brightness)
    {
        if (crop == "1:1") width = 720;
        else if (crop == "4:3") width = 960;
        else if (crop == "9:16") {
            width = 396;
            height = 704;
        } else if (crop != "16:9") throw std::invalid_argument("Unknown crop");

        if (!(brightness >= -1 && brightness <= 1)) throw std::invalid_argument("Invalid brightness");
        if (filter == "Mono") mono.emplace(brightness);
        else if (filter == "Vivid") saturation = 1.45;
        else if (filter != "Original") throw std::invalid_argument("Unknown filter");
        offset = int(std::round(brightness * 219));
    }

    // Decoder and encoder can independently pad either NV12 plane. Keep crop offsets even
    // so the chroma pair stays aligned with its 2x2 luma block.
    void apply(const uint8_t *src, Layout in, uint8_t *dst, Layout out) const
    {
        const int x = (SourceWidth - width) / 2;
        const int y = (SourceHeight - height) / 2;
        for (int row = 0; row < height; ++row) {
            const auto *from = src + (row + y) * in.stride + x;
            auto *to = dst + row * out.stride;
            if (mono) {
                const auto *uv = src + (in.rows + (y + row) / 2) * in.stride + x;
                mono->apply(from, uv, to, width);
            } else if (!offset) std::memcpy(to, from, width);
            else for (int i = 0; i < width; ++i) to[i] = std::clamp(from[i] + offset, 16, 235);
        }
        for (int row = 0; row < height / 2; ++row) {
            const auto *from = src + (in.rows + row + y / 2) * in.stride + x;
            auto *to = dst + (out.rows + row) * out.stride;
            if (mono) std::memset(to, 128, width);
            else if (saturation == 1) std::memcpy(to, from, width);
            else for (int i = 0; i < width; ++i) {
                to[i] = std::clamp(128 + int(std::round((from[i] - 128) * saturation)), 16, 240);
            }
        }
    }
};

struct Request {
    int32_t fd;
    int64_t offset, length;
    std::string output, crop, filter;
    double brightness;
    bool muted;
    Timeline timeline;
};

void render(const Request &request);
} // namespace cutleaf
