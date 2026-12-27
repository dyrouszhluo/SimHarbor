#pragma once

#include "edits.h"
#include <arpa/inet.h>
#include <unistd.h>

namespace cutleaf::mp4 {
// Harmony 6.1 can ignore OH_MD_KEY_BUFFER_DURATION on the last video and
// AAC packets. Only adapt our own flat MP4 with mdat before a trailing moov.
// Edit a private copy first. Unrecognized native output keeps its own timing.
struct Unsupported {};
inline void expect(bool ok)
{
    if (!ok) throw Unsupported{};
}

using Bytes = std::vector<uint8_t>;
struct Box {
    Bytes &bytes;
    size_t start, size;

    uint32_t get(size_t offset) const
    {
        expect(offset + 4 <= size);
        uint32_t value;
        std::memcpy(&value, bytes.data() + start + offset, 4);
        return ntohl(value);
    }

    void put(size_t offset, uint32_t value) const
    {
        expect(offset + 4 <= size);
        value = htonl(value);
        std::memcpy(bytes.data() + start + offset, &value, 4);
    }

    bool is(const char *type) const
    {
        return std::memcmp(bytes.data() + start + 4, type, 4) == 0;
    }

    std::vector<Box> children(const char *type) const
    {
        std::vector<Box> matches;
        for (size_t i = 8; i < size;) {
            const size_t n = get(i);
            expect(n >= 8 && n <= size - i);
            Box child{bytes, start + i, n};
            if (child.is(type)) matches.push_back(child);
            i += n;
        }
        return matches;
    }

    Box one(const char *type) const
    {
        auto matches = children(type);
        expect(matches.size() == 1);
        return matches.front();
    }
};

inline void adjust(Bytes &bytes, const Timeline &plan, bool muted)
{
    Box movie{bytes, 0, bytes.size()};
    auto header = movie.one("mvhd");
    expect(header.get(8) == 0 && header.get(20) == 1000 && movie.children("mvex").empty());
    auto tracks = movie.children("trak");
    expect(tracks.size() == (muted ? 1u : 2u));
    // Update fixed fields before resizing. Process tracks backwards so any
    // change to the number of time-to-sample runs preserves earlier offsets.
    const uint32_t ms = std::max(1, int(std::ceil(plan.duration * 1000 - 1e-8)));
    header.put(24, ms);
    for (size_t i = tracks.size(); i-- > 0;) {
        auto track = tracks[i];
        auto tkhd = track.one("tkhd");
        auto edit = track.one("edts").one("elst");
        auto media = track.one("mdia");
        auto mdhd = media.one("mdhd");
        auto info = media.one("minf");
        auto table = info.one("stbl");
        auto times = table.one("stts");
        const uint32_t scale = i ? SampleRate : VideoScale;
        const uint32_t step = i ? AacFrames : FrameTicks;
        const uint32_t ticks = i ? plan.audioFrames() : plan.videoTicks();
        const uint32_t count = (ticks + step - 1) / step;
        const uint32_t tail = ticks - (count - 1) * step;
        expect(media.one("hdlr").get(16) == (i ? 0x736f756e : 0x76696465)); // soun, vide
        expect(tkhd.get(8) >> 24 == 0 && mdhd.get(8) == 0 && mdhd.get(20) == scale);
        expect(edit.size == 28 && edit.get(8) == 0 && edit.get(12) == 1 &&
               edit.get(20) == 0 && edit.get(24) == 0x10000);
        expect(table.children("ctts").empty() && table.one("stsz").get(16) == count);
        expect(times.get(8) == 0 && times.size == 16 + 8ULL * times.get(12));
        uint64_t samples = 0;
        for (size_t j = 16; j < times.size; j += 8) samples += times.get(j);
        expect(samples == count);
        tkhd.put(28, ms);
        edit.put(16, ms);
        mdhd.put(24, ticks);

        const bool split = count > 1 && tail != step;
        const size_t length = split ? 32 : 24;
        for (auto parent : {track, media, info, table}) parent.put(0, parent.size - times.size + length);
        auto begin = bytes.begin() + times.start;
        bytes.erase(begin + 16, begin + times.size);
        bytes.insert(bytes.begin() + times.start + 16, length - 16, 0);
        times.size = length;
        times.put(0, length);
        times.put(12, split ? 2 : 1);
        times.put(16, split ? count - 1 : count);
        times.put(20, count == 1 ? tail : step);
        if (split) {
            times.put(24, 1);
            times.put(28, tail);
        }
    }
    movie.put(0, bytes.size());
}

inline void finishTiming(int fd, const Timeline &plan, bool muted)
{
    const off_t end = lseek(fd, 0, SEEK_END);
    bool media = false;
    Bytes head(8);
    for (off_t pos = 0; pos <= end - 8;) {
        if (pread(fd, head.data(), 8, pos) != 8) return;
        Box box{head, 0, 8};
        const off_t size = box.get(0);
        if (size < 8 || size > end - pos) return;
        if (box.is("moov")) {
            if (!media || size != end - pos || size > 1024 * 1024) return;
            Bytes bytes(size);
            if (pread(fd, bytes.data(), size, pos) != size) return;
            try {
                adjust(bytes, plan, muted);
            } catch (Unsupported &) {
                return;
            }
            // A failed write must abort the export before the temporary file is renamed.
            if (pwrite(fd, bytes.data(), bytes.size(), pos) != ssize_t(bytes.size()) ||
                ftruncate(fd, pos + bytes.size()) != 0) throw std::runtime_error("Finish MP4 timing");
            return;
        }
        if (box.is("mdat")) media = true;
        else if (!box.is("ftyp") && !box.is("free")) return;
        pos += size;
    }
}
} // namespace cutleaf::mp4
