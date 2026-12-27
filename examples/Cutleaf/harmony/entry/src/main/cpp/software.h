#pragma once

#include "edits.h"
#include "vendor/minih264/minih264e.h"

namespace cutleaf {
// The emulator can decode AVC but may not expose an AVC encoder. Keep the
// software path in the same pipeline, with identical timing and grading.
class SoftwareEncoder {
    Layout layout;
    std::vector<uint8_t> persistent, scratch, frame;

    static void checkStatus(int status)
    {
        if (status != H264E_STATUS_SUCCESS) {
            throw std::runtime_error("Software H.264 encoder (" + std::to_string(status) + ")");
        }
    }

public:
    explicit SoftwareEncoder(const Grade &grade)
        // Keep a full SIMD load of padding on each plane, including the final
        // chroma row. NEON reads a vector even for the last four valid pixels.
        : layout{((grade.width + 15) & ~15) + 32, grade.height}, frame(layout.stride * layout.rows * 2)
    {
        H264E_create_param_t settings{};
        settings.width = grade.width;
        settings.height = grade.height;
        settings.gop = FrameRate;
        settings.const_input_flag = 1;
        settings.num_layers = 1;
        settings.enableNEON = 1;
        int stateBytes, scratchBytes;
        checkStatus(H264E_sizeof(&settings, &stateBytes, &scratchBytes));
        persistent.resize(stateBytes);
        scratch.resize(scratchBytes);
        checkStatus(H264E_init(reinterpret_cast<H264E_persist_t *>(persistent.data()), &settings));
    }

    struct Packet {
        uint8_t *data = nullptr;
        int size = 0;
        int config = 0;
    };

    Packet encode(const uint8_t *source, Layout in, const Grade &grade)
    {
        grade.apply(source, in, frame.data(), layout);
        const int plane = layout.stride * layout.rows;
        const auto *uv = frame.data() + plane;
        auto *u = frame.data() + plane * 3 / 2;
        auto *v = u + plane / 4;
        for (int i = 0; i < plane / 4; ++i) {
            u[i] = uv[2 * i];
            v[i] = uv[2 * i + 1];
        }
        H264E_io_yuv_t image{{frame.data(), u, v}, {layout.stride, layout.stride / 2, layout.stride / 2}};
        H264E_run_param_t options{};
        options.encode_speed = H264E_SPEED_BALANCED;
        options.qp_min = 18;
        options.qp_max = 35;
        options.desired_frame_bytes = 4000000 / (8 * FrameRate);
        Packet packet;
        // minih264 writes SPS and PPS before every IDR, each with a four-byte Annex B prefix.
        options.nalu_callback_token = &packet;
        options.nalu_callback = [](const uint8_t *data, int size, void *context) {
            const int type = data[0] & 31;
            if (type == 7 || type == 8) static_cast<Packet *>(context)->config += size + 4;
        };
        checkStatus(H264E_encode(reinterpret_cast<H264E_persist_t *>(persistent.data()),
                                reinterpret_cast<H264E_scratch_t *>(scratch.data()),
                                &options, &image, &packet.data, &packet.size));
        if (packet.size <= packet.config) throw std::runtime_error("Empty software H.264 frame");
        return packet;
    }
};
} // namespace cutleaf
