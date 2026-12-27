#include "../entry/src/main/cpp/mp4.h"
#include <cassert>
#include <cstdio>

using namespace cutleaf;
using namespace cutleaf::mp4;

static Bytes box(const char *name, size_t size, std::initializer_list<Bytes> children = {})
{
    Bytes b(size);
    for (const auto &child : children) b.insert(b.end(), child.begin(), child.end());
    Box{b, 0, b.size()}.put(0, b.size());
    std::memcpy(b.data() + 4, name, 4);
    return b;
}

static Bytes track(const Timeline &plan, bool audio)
{
    const int count = audio ? (plan.audioFrames() + AacFrames - 1) / AacFrames : plan.videoFrames();
    auto times = box("stts", 24);
    Box runs{times, 0, times.size()};
    runs.put(12, 1);
    runs.put(16, count);
    runs.put(20, audio ? AacFrames : FrameTicks);
    auto sizes = box("stsz", 20);
    Box{sizes, 0, sizes.size()}.put(16, count);
    auto table = box("stbl", 8, {times, sizes});
    auto header = box("mdhd", 32);
    Box{header, 0, header.size()}.put(20, audio ? SampleRate : VideoScale);
    auto handler = box("hdlr", 32);
    std::memcpy(handler.data() + 16, audio ? "soun" : "vide", 4);
    auto media = box("mdia", 8, {header, handler, box("minf", 8, {table})});
    auto edit = box("elst", 28);
    Box list{edit, 0, edit.size()};
    list.put(12, 1);
    list.put(24, 0x10000);
    return box("trak", 8, {box("tkhd", 92), box("edts", 8, {edit}), media});
}

static Bytes fixture(const Timeline &plan, bool muted)
{
    auto header = box("mvhd", 108);
    Box{header, 0, header.size()}.put(20, 1000);
    auto movie = box("moov", 8, {header, track(plan, false), muted ? Bytes{} : track(plan, true)});
    auto file = box("mdat", 12);
    file.insert(file.end(), movie.begin(), movie.end());
    return file;
}

static Bytes finish(const Timeline &plan, bool muted, const Bytes &input)
{
    auto file = std::tmpfile();
    assert(file);
    const int fd = fileno(file);
    assert(write(fd, input.data(), input.size()) == ssize_t(input.size()));
    finishTiming(fd, plan, muted);
    Bytes output(lseek(fd, 0, SEEK_END));
    assert(pread(fd, output.data(), output.size(), 0) == ssize_t(output.size()));
    std::fclose(file);
    return output;
}

static Box runs(Box track)
{
    return track.one("mdia").one("minf").one("stbl").one("stts");
}

int main()
{
    Timeline plan;
    plan.append({0, 7.5, 2});
    auto file = fixture(plan, false);
    auto result = finish(plan, false, file);
    assert(result.size() == file.size() + 16 && std::equal(file.begin(), file.begin() + 12, result.begin()));
    Box movie{result, 12, result.size() - 12};
    assert(movie.get(0) == movie.size && movie.one("mvhd").get(24) == 3750);
    auto tracks = movie.children("trak");
    assert(tracks.size() == 2);
    for (auto t : tracks) {
        assert(t.one("tkhd").get(28) == 3750 && t.one("edts").one("elst").get(16) == 3750);
        assert(runs(t).get(12) == 2 && runs(t).get(24) == 1);
    }
    auto video = runs(tracks[0]), audio = runs(tracks[1]);
    assert(video.get(16) == 112 && video.get(20) == 3000 && video.get(28) == 1500);
    assert(audio.get(16) == 175 && audio.get(20) == 1024 && audio.get(28) == 800);
    assert(tracks[0].one("mdia").one("mdhd").get(24) == 337500);
    assert(tracks[1].one("mdia").one("mdhd").get(24) == 180000);
    assert(finish(plan, false, result) == result);

    for (int ticks : {1, 1500, 3000, 3001, 90000}) {
        Timeline trim;
        trim.append({0, double(ticks) / VideoScale, 1});
        auto out = finish(trim, true, fixture(trim, true));
        auto times = runs(Box{out, 12, out.size() - 12}.one("trak"));
        assert(times.get(12) == (ticks == 3001 ? 2 : 1));
        assert(times.get(times.size - 4) == uint32_t(ticks % 3000 ? ticks % 3000 : 3000));
    }

    // Reject even a late mismatch without publishing changes to the audio track.
    auto first = Box{file, 12, file.size() - 12}.children("trak").front();
    runs(first).put(16, 99);
    assert(finish(plan, false, file) == file);
    runs(first).put(0, 0xffffffff);
    assert(finish(plan, false, file) == file);
    file.pop_back();
    assert(finish(plan, false, file) == file);
}
