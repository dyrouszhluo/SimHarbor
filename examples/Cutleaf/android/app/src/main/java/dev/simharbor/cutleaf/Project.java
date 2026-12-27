package dev.simharbor.cutleaf;

import java.io.Serializable;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Locale;

/** Immutable edit snapshots. Cursor and lengths use source milliseconds until presentation. */
record Project(List<Clip> clips, int selected, long cursor, Ratio ratio, Look look, float speed, boolean muted)
        implements Serializable {
    static final int MIN_CLIP = 250;
    static final int MAX_CLIPS = 32;
    static final Source SAMPLE = new Source("asset:///Coast.mp4", "Coast.mp4", 8000, true);

    record Source(String uri, String name, long duration, boolean audio) implements Serializable {}

    record Clip(Source source, long in, long out) implements Serializable {
        Clip(Source source) { this(source, 0, source.duration); }
        long length() { return out - in; }
    }

    enum Ratio {
        WIDE("16:9", 1280, 720), SQUARE("1:1", 720, 720),
        PORTRAIT("9:16", 720, 1280), CLASSIC("4:3", 960, 720),
        FEED("4:5", 576, 720);
        final String label;
        final int width, height;
        Ratio(String label, int width, int height) {
            this.label = label;
            this.width = width;
            this.height = height;
        }
    }

    enum Filter { Original, Mono, Vivid, Amber, Fade }

    record Look(Filter filter, int brightness, int contrast, int saturation) implements Serializable {
        static final Look DEFAULT = new Look(Filter.Original, 0, 0, 0);

        Look adjust(int channel, int value) {
            return new Look(filter, channel == 0 ? value : brightness,
                    channel == 1 ? value : contrast, channel == 2 ? value : saturation);
        }

        /** A column-major RGB transform shared by Media3 preview and export. */
        float[] matrix() {
            float s = filter == Filter.Mono ? 0 : (1 + saturation / 100f)
                    * switch (filter) {
                        case Vivid -> 1.55f;
                        case Amber -> .55f;
                        case Fade -> .7f;
                        default -> 1;
                    };
            float c = (1 + contrast / 125f) * switch (filter) {
                case Vivid -> 1.1f;
                case Mono -> 1.22f;
                case Fade -> .78f;
                default -> 1;
            };
            float tint = filter == Filter.Amber ? .3f : 0;
            float[] gains = {1 + tint, 1, 1 - tint};
            float[] weights = {.2126f, .7152f, .0722f};
            float[] m = new float[16];
            for (int row = 0; row < 3; row++) {
                for (int col = 0; col < 3; col++) {
                    m[col * 4 + row] = gains[row] * c *
                            (weights[col] * (1 - s) + (row == col ? s : 0));
                }
                m[12 + row] = brightness / 250f + .22f * (1 - c);
            }
            m[15] = 1;
            return m;
        }
    }

    static Project open(Source source) {
        return new Project(Collections.singletonList(new Clip(source)), 0, source.duration / 2,
                Ratio.WIDE, Look.DEFAULT, 1, false);
    }

    Clip current() { return clips.get(selected); }
    long duration() { return start(clips.size()); }
    long start(int index) {
        long offset = 0;
        for (int i = 0; i < index; i++) offset += clips.get(i).length();
        return offset;
    }

    String time(long ms) { return sourceTime(Math.round(ms / (double) speed)); }

    static String sourceTime(long ms) {
        long cs = Math.round(ms / 10.0);
        return String.format(Locale.ROOT, "%02d:%02d.%02d", cs / 6000, cs / 100 % 60, cs % 100);
    }

    Project seek(long ms) {
        long next = Math.max(0, Math.min(ms, duration()));
        int index = 0;
        long edge = clips.get(0).length();
        while (next >= edge && index < clips.size() - 1) edge += clips.get(++index).length();
        return new Project(clips, index, next, ratio, look, speed, muted);
    }

    Project append(Source source) {
        if (clips.size() >= MAX_CLIPS) return this;
        List<Clip> next = new ArrayList<>(clips);
        next.add(new Clip(source));
        return new Project(next, clips.size(), duration(), ratio, look, speed, muted);
    }

    boolean canSplit() {
        long at = cursor - start(selected);
        return clips.size() < MAX_CLIPS && at >= MIN_CLIP && current().length() - at >= MIN_CLIP;
    }

    Project split() {
        if (!canSplit()) return this;
        Clip clip = current();
        long cut = clip.in + cursor - start(selected);
        List<Clip> next = new ArrayList<>(clips);
        next.set(selected, new Clip(clip.source, clip.in, cut));
        next.add(selected + 1, new Clip(clip.source, cut, clip.out));
        return new Project(next, selected + 1, cursor, ratio, look, speed, muted);
    }

    Project delete() {
        if (clips.size() == 1) return this;
        List<Clip> next = new ArrayList<>(clips);
        next.remove(selected);
        int index = Math.min(selected, next.size() - 1);
        return new Project(next, index, start(index), ratio, look, speed, muted);
    }

    Project trim(boolean head, long delta) {
        Clip clip = current();
        long in = head ? Math.max(0, Math.min(clip.out - MIN_CLIP, clip.in + delta)) : clip.in;
        long out = head ? clip.out :
                Math.min(clip.source.duration, Math.max(clip.in + MIN_CLIP, clip.out + delta));
        if (clip.in == in && clip.out == out) return this;
        List<Clip> next = new ArrayList<>(clips);
        next.set(selected, new Clip(clip.source, in, out));
        long at = start(selected);
        // Preserve the visible frame unless the edit removed it.
        long position = Math.max(at, Math.min(at + out - in - 1, cursor - in + clip.in));
        return new Project(next, selected, position, ratio, look, speed, muted);
    }

    Project mute() { return new Project(clips, selected, cursor, ratio, look, speed, !muted); }
    Project crop(Ratio value) { return new Project(clips, selected, cursor, value, look, speed, muted); }
    Project speed(float value) { return new Project(clips, selected, cursor, ratio, look, value, muted); }
    Project look(Look value) { return new Project(clips, selected, cursor, ratio, value, speed, muted); }
    Project filter(Filter value) {
        return look(new Look(value, look.brightness, look.contrast, look.saturation));
    }
}
