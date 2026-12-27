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

// Coast uses limited-range BT.709. Match the video transfer calibrated for
// Mono, then apply the Render.swift matrix in linear light and encode sRGB.
struct Transfer {
    static constexpr int Scale = 4096;
    float linear[Scale + 1], srgb[Scale + 1];

    Transfer()
    {
        for (int i = 0; i <= Scale; ++i) {
            const double x = double(i) / Scale;
            linear[i] = float(std::pow(x, 1 / 0.51));
            srgb[i] = float(x <= 0.0031308 ? 12.92 * x : 1.055 * std::pow(x, 1 / 2.4) - 0.055);
        }
    }

    static int index(float channel)
    {
        return std::clamp(int(channel * Scale + 0.5f), 0, Scale);
    }
};

struct ColorMatrix {
    float saturation, redGain, greenGain, blueGain, bias;

    ColorMatrix(const std::string &filter, double brightness, double contrast, double adjustment)
    {
        double intensity = 1, strength = 1, tint = 0;
        if (filter == "Mono") { intensity = 0; strength = 1.22; }
        else if (filter == "Vivid") { intensity = 1.55; strength = 1.1; }
        else if (filter == "Amber") { intensity = 0.55; tint = 0.3; }
        else if (filter == "Fade") { intensity = 0.7; strength = 0.78; }
        else if (filter != "Original") throw std::invalid_argument("Unknown filter");

        const double c = strength * (1 + 0.8 * contrast);
        saturation = float(intensity * (1 + adjustment));
        redGain = float(c * (1 + tint));
        greenGain = float(c);
        blueGain = float(c * (1 - tint));
        bias = float(0.4 * brightness + 0.22 * (1 - c));
    }

    static constexpr float wr = 0.2126f, wg = 0.7152f, wb = 0.0722f;

    // Consume a complete 2x2 block before replacing its shared UV pair.
    // This also allows grading the portrait resampler's output in place.
    void apply(const uint8_t *src, Layout in, uint8_t *dst, Layout out, int width, int height) const
    {
        static const Transfer lut;
        const bool gray = saturation == 0 && redGain == blueGain;
        for (int row = 0; row < height; row += 2) {
            const auto *uv = src + (in.rows + row / 2) * in.stride;
            auto *chroma = dst + (out.rows + row / 2) * out.stride;
            for (int x = 0; x < width; x += 2) {
                const float red = (uv[x + 1] - 128) * (1.5748f / 224);
                const float blue = (uv[x] - 128) * (1.8556f / 224);
                const float green = -(wr * red + wb * blue) / wg;
                float u = 0, v = 0;
                for (int dy = 0; dy < 2; ++dy) {
                    const auto *from = src + (row + dy) * in.stride + x;
                    auto *to = dst + (row + dy) * out.stride + x;
                    for (int dx = 0; dx < 2; ++dx) {
                        const float y = (from[dx] - 16) / 219.f;
                        const float r = lut.linear[Transfer::index(y + red)];
                        const float g = lut.linear[Transfer::index(y + green)];
                        const float b = lut.linear[Transfer::index(y + blue)];
                        const float light = wr * r + wg * g + wb * b;
                        if (gray) {
                            to[dx] = uint8_t(16.5f + 219 * lut.srgb[Transfer::index(greenGain * light + bias)]);
                            continue;
                        }
                        const float base = (1 - saturation) * light;
                        const float rr = lut.srgb[Transfer::index(redGain * (base + saturation * r) + bias)];
                        const float gg = lut.srgb[Transfer::index(greenGain * (base + saturation * g) + bias)];
                        const float bb = lut.srgb[Transfer::index(blueGain * (base + saturation * b) + bias)];
                        const float level = wr * rr + wg * gg + wb * bb;
                        to[dx] = uint8_t(16.5f + 219 * level);
                        u += bb - level;
                        v += rr - level;
                    }
                }
                chroma[x] = uint8_t(128.5f + u * (224 / (4 * 1.8556f)));
                chroma[x + 1] = uint8_t(128.5f + v * (224 / (4 * 1.5748f)));
            }
        }
    }
};

struct Grade {
    int width = SourceWidth, height = SourceHeight;
    std::optional<ColorMatrix> color;

    Grade(const std::string &crop, const std::string &filter, double brightness,
          double contrast = 0, double saturation = 0)
    {
        if (crop == "1:1") width = 720;
        else if (crop == "4:3") width = 960;
        else if (crop == "4:5") width = 576;
        else if (crop == "9:16") {
            width = 720;
            height = 1280;
        } else if (crop != "16:9") throw std::invalid_argument("Unknown crop");

        for (double value : {brightness, contrast, saturation}) {
            if (!std::isfinite(value) || std::abs(value) > 1) throw std::invalid_argument("Invalid adjustment");
        }
        if (filter != "Original" || brightness != 0 || contrast != 0 || saturation != 0) {
            color.emplace(filter, brightness, contrast, saturation);
        }
    }

    // A centered 405x720 field of view scales by 16/9 on both axes.
    // Map sample centers in units of 1/32 of a source sample. NV12 chroma
    // uses the same transform on the half-resolution grid of UV pairs.
    template<int ChannelsPerSample>
    void portraitPlane(const uint8_t *src, int stride, uint8_t *dst, int pitch) const
    {
        constexpr int columns = SourceWidth / ChannelsPerSample;
        constexpr int rows = SourceHeight / ChannelsPerSample;
        const int targetCols = width / ChannelsPerSample;
        const int targetRows = height / ChannelsPerSample;
        for (int row = 0; row < targetRows; ++row) {
            const int y = std::clamp((rows - 1) * 16 + (2 * row + 1 - targetRows) * 9, 0, (rows - 1) * 32);
            const auto *top = src + (y / 32) * stride;
            const auto *bottom = src + std::min(y / 32 + 1, rows - 1) * stride;
            const int fy = y % 32;
            auto *to = dst + row * pitch;
            for (int col = 0; col < targetCols; ++col) {
                // The horizontal field lies strictly inside the source, including both taps.
                const int x = (columns - 1) * 16 + (2 * col + 1 - targetCols) * 9;
                const int fx = x % 32;
                for (int c = 0; c < ChannelsPerSample; ++c) {
                    const int left = (x / 32) * ChannelsPerSample + c;
                    const int right = left + ChannelsPerSample;
                    const int a = top[left] * (32 - fx) + top[right] * fx;
                    const int b = bottom[left] * (32 - fx) + bottom[right] * fx;
                    to[col * ChannelsPerSample + c] = uint8_t((a * (32 - fy) + b * fy + 512) / 1024);
                }
            }
        }
    }

    // Decoder and encoder can independently pad either NV12 plane. Keep crop offsets even
    // so the chroma pair stays aligned with its 2x2 luma block.
    void apply(const uint8_t *src, Layout in, uint8_t *dst, Layout out) const
    {
        const int x = (SourceWidth - width) / 2;
        if (height > SourceHeight) {
            portraitPlane<1>(src, in.stride, dst, out.stride);
            portraitPlane<2>(src + in.rows * in.stride, in.stride, dst + out.rows * out.stride, out.stride);
            if (color) color->apply(dst, out, dst, out, width, height);
            return;
        }
        if (color) {
            color->apply(src + x, in, dst, out, width, height);
            return;
        }
        for (int row = 0; row < height; ++row) {
            std::memcpy(dst + row * out.stride, src + row * in.stride + x, width);
        }
        for (int row = 0; row < height / 2; ++row) {
            std::memcpy(dst + (out.rows + row) * out.stride, src + (in.rows + row) * in.stride + x, width);
        }
    }
};

// A packed preview snapshot owns its bytes independently of ArkTS. Preview
// frames use full-range RGB and have already been decoded, so no YUV pass.
class PreviewFrame {
    Grade grade;
    int step;
    bool bgra;
    std::vector<uint8_t> pixels;

public:
    PreviewFrame(const uint8_t *src, size_t bytes, double width, double height,
                 const std::string &format, const std::string &filter,
                 double brightness, double contrast, double saturation)
        : grade("16:9", filter, brightness, contrast, saturation), bgra(format == "BGRA_8888")
    {
        if (!(height >= 1 && height <= SourceHeight && width >= height && width <= SourceWidth &&
              width == std::floor(width) && height == std::floor(height))) {
            throw std::invalid_argument("Invalid preview dimensions");
        }
        if (bgra || format == "RGBA_8888") step = 4;
        else if (format == "RGB_888") step = 3;
        else if (format == "RGB_565") step = 2;
        else throw std::invalid_argument("Unsupported preview format");
        if (!src || bytes != size_t(width * height) * step) throw std::invalid_argument("Invalid preview buffer");
        pixels.assign(src, src + bytes);
    }

    std::vector<uint8_t> render() const
    {
        static const Transfer lut;
        std::vector<uint8_t> rgba(pixels.size() / step * 4);
        auto *out = rgba.data();
        for (size_t i = 0; i < pixels.size(); i += step, out += 4) {
            const auto *p = pixels.data() + i;
            if (step == 2) {
                const int rgb = p[0] | (p[1] << 8);
                out[0] = uint8_t(((rgb >> 11) * 255 + 15) / 31);
                out[1] = uint8_t((((rgb >> 5) & 63) * 255 + 31) / 63);
                out[2] = uint8_t(((rgb & 31) * 255 + 15) / 31);
            } else {
                out[0] = p[bgra ? 2 : 0];
                out[1] = p[1];
                out[2] = p[bgra ? 0 : 2];
            }
            out[3] = 255;
            if (!grade.color) continue;
            const auto &m = *grade.color;
            const float r = lut.linear[Transfer::index(out[0] / 255.f)];
            const float g = lut.linear[Transfer::index(out[1] / 255.f)];
            const float b = lut.linear[Transfer::index(out[2] / 255.f)];
            const float base = (1 - m.saturation) * (m.wr * r + m.wg * g + m.wb * b);
            auto channel = [&](float gain, float value) {
                const int index = Transfer::index(gain * (base + m.saturation * value) + m.bias);
                return uint8_t(0.5f + 255 * lut.srgb[index]);
            };
            out[0] = channel(m.redGain, r);
            out[1] = channel(m.greenGain, g);
            out[2] = channel(m.blueGain, b);
        }
        return rgba;
    }
};

struct Request {
    int32_t fd;
    int64_t offset, length;
    std::string output, crop, filter;
    double brightness;
    bool muted;
    double contrast = 0, saturation = 0;
    Timeline timeline;
};

void render(const Request &request);
} // namespace cutleaf
