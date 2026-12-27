#include "edits.h"
#include "mp4.h"
#include "codec.h"
#include "software.h"

#include <multimedia/native_audio_channel_layout.h>
#include <multimedia/player_framework/native_avdemuxer.h>
#include <multimedia/player_framework/native_avmuxer.h>
#include <multimedia/player_framework/native_avsource.h>
#include <unistd.h>
#include <optional>

namespace cutleaf {
namespace {
template <auto destroy, class T>
auto own(T *value, const char *message)
{
    return std::unique_ptr<T, decltype(destroy)>(require(value, message), destroy);
}

auto format(OH_AVFormat *value)
{
    return own<OH_AVFormat_Destroy>(value, "Missing track format");
}

int integer(OH_AVFormat *format, const char *key, int fallback = 0)
{
    int value;
    return OH_AVFormat_GetIntValue(format, key, &value) ? value : fallback;
}

// Decode one track at a time. Separate demuxers keep playback and export positions independent.
template <class Consume>
void decode(const Request &req, Codec &decoder, int type, Consume consume)
{
    auto source = own<OH_AVSource_Destroy>(OH_AVSource_CreateWithFD(req.fd, req.offset, req.length),
                                           "Open Coast.mp4");
    auto demux = own<OH_AVDemuxer_Destroy>(OH_AVDemuxer_CreateWithSource(source.get()), "Open demuxer");
    auto metadata = format(OH_AVSource_GetSourceFormat(source.get()));
    const int count = integer(metadata.get(), OH_MD_KEY_TRACK_COUNT);
    for (int i = 0; i < count; ++i) {
        auto track = format(OH_AVSource_GetTrackFormat(source.get(), i));
        if (integer(track.get(), OH_MD_KEY_TRACK_TYPE, -1) != type) continue;
        check(OH_AVDemuxer_SelectTrackByID(demux.get(), i), "Select track");
        if (type == MEDIA_TYPE_AUD) {
            OH_AVFormat_SetIntValue(track.get(), OH_MD_KEY_AUDIO_SAMPLE_FORMAT, SAMPLE_S16LE);
        } else {
            OH_AVFormat_SetIntValue(track.get(), OH_MD_KEY_PIXEL_FORMAT, AV_PIXEL_FORMAT_NV12);
        }
        decoder.start(track.get());
        decoder.process([&](OH_AVBuffer *buffer) {
            check(OH_AVDemuxer_ReadSampleBuffer(demux.get(), i, buffer), "Read Coast sample");
        }, consume);
        return;
    }
    throw std::runtime_error("Missing Coast track");
}

constexpr int PcmBytes = Channels * sizeof(int16_t);
using Packets = std::vector<std::vector<uint8_t>>;

int64_t audioTime(int frame)
{
    return frame * 1000000LL / SampleRate;
}

Packets encodeAudio(const Request &req, OH_AVFormat *target)
{
    std::vector<int16_t> pcm;
    {
        Codec decoder("AAC decoder", OH_AudioCodec_CreateByMime(OH_AVCODEC_MIMETYPE_AUDIO_AAC, false), Audio);
        decode(req, decoder, MEDIA_TYPE_AUD, [&](OH_AVBuffer *buffer, OH_AVCodecBufferAttr attr) {
            if (attr.pts < 0 || (attr.flags & AVCODEC_BUFFER_FLAGS_DISCARD)) return;
            if (attr.size % PcmBytes) throw std::runtime_error("Invalid stereo PCM");
            const auto *data = bytes(buffer, attr.offset, attr.size);
            const size_t first = pcm.size();
            pcm.resize(first + attr.size / sizeof(int16_t));
            std::memcpy(pcm.data() + first, data, attr.size);
        });
    }

    // Coast contains exactly 375 audible AAC frames. Also handle implementations
    // that rebase the priming frame to zero instead of marking it for discard.
    constexpr size_t sourceSamples = SourceSeconds * SampleRate * Channels;
    if (pcm.size() >= sourceSamples + AacFrames * Channels) {
        pcm.erase(pcm.begin(), pcm.begin() + AacFrames * Channels);
    }
    if (pcm.size() + AacFrames * Channels < sourceSamples) throw std::runtime_error("Incomplete Coast PCM");
    pcm.resize(sourceSamples);

    Codec encoder("AAC encoder", OH_AudioCodec_CreateByMime(OH_AVCODEC_MIMETYPE_AUDIO_AAC, true), Audio);
    OH_AVFormat_SetIntValue(target, OH_MD_KEY_AUDIO_SAMPLE_FORMAT, SAMPLE_S16LE);
    OH_AVFormat_SetLongValue(target, OH_MD_KEY_CHANNEL_LAYOUT, CH_LAYOUT_STEREO);
    OH_AVFormat_SetIntValue(target, OH_MD_KEY_PROFILE, AAC_PROFILE_LC);
    OH_AVFormat_SetLongValue(target, OH_MD_KEY_BITRATE, 128000);
    encoder.start(target);
    Packets packets;
    const int samples = req.timeline.audioFrames();
    int position = 0;
    encoder.process([&](OH_AVBuffer *buffer) {
        if (position >= samples) return finish(buffer);
        const int count = std::min(AacFrames, samples - position);
        const int size = AacFrames * PcmBytes;
        auto *dst = bytes(buffer, 0, size);
        req.timeline.audio(pcm, position, count, reinterpret_cast<int16_t *>(dst));
        std::memset(dst + count * PcmBytes, 0, (AacFrames - count) * PcmBytes);
        const OH_AVCodecBufferAttr attr{audioTime(position), size, 0, AVCODEC_BUFFER_FLAGS_NONE};
        check(OH_AVBuffer_SetBufferAttr(buffer, &attr), "Set audio timestamp");
        position += count;
    }, [&](OH_AVBuffer *buffer, OH_AVCodecBufferAttr attr) {
        const auto *data = bytes(buffer, attr.offset, attr.size);
        if (attr.flags & AVCODEC_BUFFER_FLAGS_CODEC_DATA) {
            OH_AVFormat_SetBuffer(target, OH_MD_KEY_CODEC_CONFIG, data, attr.size);
        } else {
            packets.emplace_back(data, data + attr.size);
        }
    });
    // The AAC-LC encoder can return an extra priming packet and trailing flush
    // packets. Keep one packet per submitted PCM block, including the padded tail.
    const size_t blocks = (samples + AacFrames - 1) / AacFrames;
    if (packets.size() < blocks) throw std::runtime_error("Incomplete AAC output");
    if (packets.size() > blocks) packets.erase(packets.begin());
    packets.resize(blocks);
    return packets;
}

Layout layout(OH_AVFormat *description, int width, int height)
{
    auto fmt = format(description);
    const int stride = integer(fmt.get(), OH_MD_KEY_VIDEO_STRIDE, width);
    const int rows = integer(fmt.get(), OH_MD_KEY_VIDEO_SLICE_HEIGHT, height);
    if (stride < width || rows < height || stride > 8192 || rows > 8192 ||
        integer(fmt.get(), OH_MD_KEY_PIXEL_FORMAT, AV_PIXEL_FORMAT_NV12) != AV_PIXEL_FORMAT_NV12) {
        throw std::runtime_error("Unsupported NV12 layout");
    }
    return {stride, rows};
}

template <class Write>
void encodeVideo(const Request &req, const Grade &grade, OH_AVFormat *target, Write write)
{
    Codec decoder("H.264 decoder", OH_VideoDecoder_CreateByMime(OH_AVCODEC_MIMETYPE_VIDEO_AVC), VideoDecoder);
    std::optional<Codec> encoder;
    std::optional<SoftwareEncoder> software;
    if (auto *native = OH_VideoEncoder_CreateByMime(OH_AVCODEC_MIMETYPE_VIDEO_AVC)) {
        encoder.emplace("H.264 encoder", native, VideoEncoder);
        OH_AVFormat_SetIntValue(target, OH_MD_KEY_PIXEL_FORMAT, AV_PIXEL_FORMAT_NV12);
        OH_AVFormat_SetLongValue(target, OH_MD_KEY_BITRATE, 4000000);
        encoder->start(target);
    } else {
        software.emplace(grade);
    }

    const auto &timeline = req.timeline;
    const int total = timeline.videoFrames();
    Layout in{}, out{};
    int decoded = 0, sent = 0;
    decode(req, decoder, MEDIA_TYPE_VID, [&](OH_AVBuffer *buffer, OH_AVCodecBufferAttr attr) {
        if (!decoded) {
            in = layout(OH_VideoDecoder_GetOutputDescription(decoder.get()), SourceWidth, SourceHeight);
            if (encoder) out = layout(OH_VideoEncoder_GetInputDescription(encoder->get()), grade.width, grade.height);
        }
        // Consume this frame zero or more times before returning the decoder's buffer.
        while (sent < total && timeline.sourceFrame(sent) == decoded) {
            const int64_t pts = std::llround(sent * 1000000.0 / FrameRate);
            const auto *src = bytes(buffer, attr.offset, in.size());
            if (encoder) {
                encoder->process([&](OH_AVBuffer *input) {
                    grade.apply(src, in, bytes(input, 0, out.size()), out);
                    const OH_AVCodecBufferAttr next{pts, out.size(), 0, AVCODEC_BUFFER_FLAGS_NONE};
                    check(OH_AVBuffer_SetBufferAttr(input, &next), "Set video timestamp");
                }, write, true);
            } else {
                const auto packet = software->encode(src, in, grade);
                auto emit = [&](const uint8_t *data, int size, uint32_t flags) {
                    auto sample = own<OH_AVBuffer_Destroy>(OH_AVBuffer_Create(size), "Allocate H.264 sample");
                    std::memcpy(bytes(sample.get(), 0, size), data, size);
                    const OH_AVCodecBufferAttr next{pts, size, 0, flags};
                    check(OH_AVBuffer_SetBufferAttr(sample.get(), &next), "Set software video timestamp");
                    write(sample.get(), next);
                };
                if (!sent && packet.config) emit(packet.data, packet.config, AVCODEC_BUFFER_FLAGS_CODEC_DATA);
                emit(packet.data + packet.config, packet.size - packet.config,
                     packet.config ? AVCODEC_BUFFER_FLAGS_SYNC_FRAME : AVCODEC_BUFFER_FLAGS_NONE);
            }
            ++sent;
        }
        ++decoded;
    });
    if (sent != total) throw std::runtime_error("Incomplete Coast video");
    if (encoder) encoder->process(finish, write);
}

void setTailDuration(OH_AVBuffer *sample, int64_t microseconds)
{
    auto meta = format(OH_AVBuffer_GetParameter(sample));
    OH_AVFormat_SetLongValue(meta.get(), OH_MD_KEY_BUFFER_DURATION, microseconds);
    check(OH_AVBuffer_SetParameter(sample, meta.get()), "Set final sample duration");
}

void exportMp4(int fd, const Request &req)
{
    Grade grade(req.crop, req.filter, req.brightness, req.contrast, req.saturation);
    const int64_t end = std::llround(req.timeline.duration * 1000000);
    auto audio = format(OH_AVFormat_CreateAudioFormat(OH_AVCODEC_MIMETYPE_AUDIO_AAC, SampleRate, Channels));
    const Packets packets = req.muted ? Packets{} : encodeAudio(req, audio.get());
    auto video = format(OH_AVFormat_CreateVideoFormat(OH_AVCODEC_MIMETYPE_VIDEO_AVC, grade.width, grade.height));
    OH_AVFormat_SetDoubleValue(video.get(), OH_MD_KEY_FRAME_RATE, FrameRate);

    auto mux = own<OH_AVMuxer_Destroy>(OH_AVMuxer_Create(fd, AV_OUTPUT_FORMAT_MPEG_4), "Create MP4");
    int32_t videoTrack = -1, audioTrack = -1;
    check(OH_AVMuxer_AddTrack(mux.get(), &videoTrack, video.get()), "Add H.264 track");
    if (!req.muted) check(OH_AVMuxer_AddTrack(mux.get(), &audioTrack, audio.get()), "Add AAC track");
    check(OH_AVMuxer_Start(mux.get()), "Start MP4");

    // Keep only the small encoded audio track in memory. Interleave it with video
    // as the H.264 encoder returns packets, including its codec configuration.
    auto sample = own<OH_AVBuffer_Destroy>(OH_AVBuffer_Create(8192), "Allocate mux sample");
    size_t next = 0;
    auto writeAudioUntil = [&](int64_t until) {
        while (next < packets.size()) {
            const auto pts = audioTime(next * AacFrames);
            if (pts > until) break;
            const auto &packet = packets[next++];
            const int size = int(packet.size());
            std::memcpy(bytes(sample.get(), 0, size), packet.data(), size);
            const OH_AVCodecBufferAttr attr{pts, size, 0, AVCODEC_BUFFER_FLAGS_SYNC_FRAME};
            check(OH_AVBuffer_SetBufferAttr(sample.get(), &attr), "Set AAC timestamp");
            if (next == packets.size()) setTailDuration(sample.get(), end - pts);
            check(OH_AVMuxer_WriteSampleBuffer(mux.get(), audioTrack, sample.get()), "Write AAC");
        }
    };
    int frames = 0;
    encodeVideo(req, grade, video.get(), [&](OH_AVBuffer *buffer, OH_AVCodecBufferAttr attr) {
        if (frames + 1 == req.timeline.videoFrames() && !(attr.flags & AVCODEC_BUFFER_FLAGS_CODEC_DATA)) {
            setTailDuration(buffer, end - attr.pts);
        }
        check(OH_AVMuxer_WriteSampleBuffer(mux.get(), videoTrack, buffer), "Write H.264");
        if (!(attr.flags & AVCODEC_BUFFER_FLAGS_CODEC_DATA)) {
            ++frames;
            writeAudioUntil(attr.pts);
        }
    });
    if (!frames) throw std::runtime_error("No H.264 output");
    writeAudioUntil(INT64_MAX);
    check(OH_AVMuxer_Stop(mux.get()), "Finish MP4");
}
} // namespace

void render(const Request &request)
{
    std::string path = request.output + ".XXXXXX";
    const int fd = mkstemp(path.data());
    if (fd < 0) throw std::runtime_error("Create temporary export");
    try {
        exportMp4(fd, request);
        mp4::finishTiming(fd, request.timeline, request.muted);
    } catch (...) {
        close(fd);
        unlink(path.c_str());
        throw;
    }
    if (close(fd) != 0 || rename(path.c_str(), request.output.c_str()) != 0) {
        unlink(path.c_str());
        throw std::runtime_error("Save Cutleaf.mp4");
    }
}
} // namespace cutleaf
