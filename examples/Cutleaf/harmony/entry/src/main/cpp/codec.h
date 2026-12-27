#pragma once

#include <multimedia/player_framework/native_avcodec_audiocodec.h>
#include <multimedia/player_framework/native_avcodec_videodecoder.h>
#include <multimedia/player_framework/native_avcodec_videoencoder.h>
#include <chrono>
#include <condition_variable>
#include <deque>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>

namespace cutleaf {
inline void check(OH_AVErrCode code, const std::string &stage)
{
    if (code != AV_ERR_OK) throw std::runtime_error(stage + " (" + std::to_string(code) + ")");
}

template <class T> T *require(T *value, const char *message)
{
    if (!value) throw std::runtime_error(message);
    return value;
}

inline OH_AVCodecBufferAttr attributes(OH_AVBuffer *buffer)
{
    OH_AVCodecBufferAttr attr{};
    check(OH_AVBuffer_GetBufferAttr(buffer, &attr), "Get sample metadata");
    return attr;
}

inline uint8_t *bytes(OH_AVBuffer *buffer, int offset, int size)
{
    const int capacity = OH_AVBuffer_GetCapacity(buffer);
    if (offset < 0 || offset > capacity || size < 0 || size > capacity - offset) {
        throw std::runtime_error("Invalid AV buffer capacity");
    }
    return require(OH_AVBuffer_GetAddr(buffer), "AV buffer unavailable") + offset;
}

struct CodecApi {
    OH_AVErrCode (*callbacks)(OH_AVCodec *, OH_AVCodecCallback, void *);
    OH_AVErrCode (*configure)(OH_AVCodec *, OH_AVFormat *);
    OH_AVErrCode (*prepare)(OH_AVCodec *);
    OH_AVErrCode (*start)(OH_AVCodec *);
    OH_AVErrCode (*push)(OH_AVCodec *, uint32_t);
    OH_AVErrCode (*release)(OH_AVCodec *, uint32_t);
    OH_AVErrCode (*stop)(OH_AVCodec *);
    OH_AVErrCode (*destroy)(OH_AVCodec *);
};

constexpr CodecApi Audio = {
    OH_AudioCodec_RegisterCallback,
    [](OH_AVCodec *codec, OH_AVFormat *format) { return OH_AudioCodec_Configure(codec, format); },
    OH_AudioCodec_Prepare, OH_AudioCodec_Start, OH_AudioCodec_PushInputBuffer,
    OH_AudioCodec_FreeOutputBuffer, OH_AudioCodec_Stop, OH_AudioCodec_Destroy
};
constexpr CodecApi VideoDecoder = {
    OH_VideoDecoder_RegisterCallback, OH_VideoDecoder_Configure, OH_VideoDecoder_Prepare,
    OH_VideoDecoder_Start, OH_VideoDecoder_PushInputBuffer, OH_VideoDecoder_FreeOutputBuffer,
    OH_VideoDecoder_Stop, OH_VideoDecoder_Destroy
};
constexpr CodecApi VideoEncoder = {
    OH_VideoEncoder_RegisterCallback, OH_VideoEncoder_Configure, OH_VideoEncoder_Prepare,
    OH_VideoEncoder_Start, OH_VideoEncoder_PushInputBuffer, OH_VideoEncoder_FreeOutputBuffer,
    OH_VideoEncoder_Stop, OH_VideoEncoder_Destroy
};

// AVCodec callbacks only transfer buffer ownership. A single background worker consumes
// events, including encoder output while waiting for an available input buffer.
class Codec {
    struct Event {
        bool input;
        uint32_t index;
        OH_AVBuffer *buffer;
    };

    std::string name;
    OH_AVCodec *codec;
    CodecApi api;
    bool active = false;
    int32_t error = 0;
    std::deque<Event> events;
    std::mutex lock;
    std::condition_variable ready;

    void post(Event event)
    {
        std::lock_guard guard(lock);
        events.push_back(event);
        ready.notify_one();
    }

    Event next()
    {
        std::unique_lock guard(lock);
        if (!ready.wait_for(guard, std::chrono::seconds(10), [&] { return error || !events.empty(); })) {
            throw std::runtime_error(name + " timed out");
        }
        if (error) throw std::runtime_error(name + " callback error " + std::to_string(error));
        auto event = events.front();
        events.pop_front();
        require(event.buffer, "Missing codec buffer");
        return event;
    }

public:
    Codec(const char *name, OH_AVCodec *codec, CodecApi api)
        : name(name), codec(require(codec, name)), api(api) {}

    ~Codec()
    {
        if (active) api.stop(codec);
        api.destroy(codec);
    }

    OH_AVCodec *get() const { return codec; }

    void start(OH_AVFormat *format)
    {
        OH_AVCodecCallback callbacks = {
            [](OH_AVCodec *, int32_t code, void *data) {
                auto &self = *static_cast<Codec *>(data);
                std::lock_guard guard(self.lock);
                self.error = code;
                self.ready.notify_one();
            },
            [](OH_AVCodec *, OH_AVFormat *, void *) {},
            [](OH_AVCodec *, uint32_t index, OH_AVBuffer *buffer, void *data) {
                static_cast<Codec *>(data)->post({true, index, buffer});
            },
            [](OH_AVCodec *, uint32_t index, OH_AVBuffer *buffer, void *data) {
                static_cast<Codec *>(data)->post({false, index, buffer});
            }
        };
        check(api.callbacks(codec, callbacks, this), name + " callbacks");
        check(api.configure(codec, format), name + " configure");
        check(api.prepare(codec), name + " prepare");
        check(api.start(codec), name + " start");
        active = true;
    }

    // A producer can either run to EOS or pause after submitting one input.
    template <class Fill, class Consume>
    void process(Fill fill, Consume consume, bool singleInput = false)
    {
        bool draining = false;
        for (;;) {
            auto event = next();
            if (event.input) {
                if (draining) continue;
                fill(event.buffer);
                draining = attributes(event.buffer).flags & AVCODEC_BUFFER_FLAGS_EOS;
                check(api.push(codec, event.index), name + " input");
                if (singleInput && !draining) return;
            } else {
                const auto attr = attributes(event.buffer);
                // A pure EOS notification can reuse the previous buffer's size and bytes.
                if (attr.size > 0 && attr.flags != AVCODEC_BUFFER_FLAGS_EOS) consume(event.buffer, attr);
                check(api.release(codec, event.index), name + " release");
                if (attr.flags & AVCODEC_BUFFER_FLAGS_EOS) return;
            }
        }
    }
};

inline void finish(OH_AVBuffer *buffer)
{
    const OH_AVCodecBufferAttr end{0, 0, 0, AVCODEC_BUFFER_FLAGS_EOS};
    check(OH_AVBuffer_SetBufferAttr(buffer, &end), "Mark end of stream");
}
} // namespace cutleaf
