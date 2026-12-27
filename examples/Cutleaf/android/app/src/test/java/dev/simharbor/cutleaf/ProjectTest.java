package dev.simharbor.cutleaf;

import org.junit.Test;
import static org.junit.Assert.*;

public class ProjectTest {
    private final Project sample = Project.open(Project.SAMPLE);

    @Test public void splitTrimAndRetime() {
        assertEquals("00:08.00", sample.time(sample.duration()));
        Project cut = sample.split();
        assertEquals(1, cut.selected());
        assertEquals(4000, cut.current().in());
        assertEquals(4000, cut.clips().get(0).out());
        Project trimmed = cut.trim(false, -500);
        assertEquals("00:07.50", trimmed.time(trimmed.duration()));
        Project fast = trimmed.speed(2);
        assertEquals("00:03.75", fast.time(fast.duration()));
        assertEquals("00:02.00", fast.time(fast.cursor()));
        assertEquals(8000, sample.duration());
    }

    @Test public void fractionalSpeedsRetimeSampleWithoutMovingSourceCursor() {
        Project fast = sample.speed(1.25f);
        assertEquals(8000, fast.duration());
        assertEquals(4000, fast.cursor());
        assertEquals("00:06.40", fast.time(fast.duration()));
        assertEquals("00:03.20", fast.time(fast.cursor()));

        Project slow = fast.speed(0.75f);
        assertEquals(8000, slow.duration());
        assertEquals(4000, slow.cursor());
        assertEquals("00:10.67", slow.time(slow.duration()));
        assertEquals("00:05.33", slow.time(slow.cursor()));
    }

    @Test public void oneAndThreeQuarterSpeedPreservesSourcePositionOnRoundTrip() {
        Project original = sample.split().seek(5250);
        Project fast = original.speed(1.75f);
        assertEquals(1.75f, fast.speed(), 0f);
        assertEquals(8000, fast.duration());
        assertEquals("00:04.57", fast.time(fast.duration()));
        assertEquals("00:03.00", fast.time(fast.cursor()));
        assertEquals(5250, fast.current().in() + fast.cursor() - fast.start(fast.selected()));

        Project restored = fast.speed(1f);
        assertEquals(1f, restored.speed(), 0f);
        assertEquals("00:08.00", restored.time(restored.duration()));
        assertEquals("00:05.25", restored.time(restored.cursor()));
        assertEquals(original, restored);
    }

    @Test public void trimmingCannotCreateEmptyOrInvalidClips() {
        Project end = sample.seek(8000);
        assertSame(end, end.split());
        Project shortClip = end.trim(false, -9000);
        assertEquals(Project.MIN_CLIP, shortClip.duration());
        assertTrue(shortClip.cursor() < shortClip.duration());
        assertSame(shortClip, shortClip.trim(true, 2000));
        assertEquals(sample.duration(), shortClip.trim(false, 9000).duration());
    }

    @Test public void seeksRespectCutBoundariesAndDeletions() {
        Project cut = sample.split();
        assertEquals(0, cut.seek(3999).selected());
        assertEquals(1, cut.seek(4000).selected());
        Project second = cut.seek(0).delete();
        assertEquals(4000, second.current().in());
        assertEquals(0, second.selected());
        assertSame(second, second.delete());
        assertEquals(1, second.append(Project.SAMPLE).selected());
    }

    @Test public void monochromeKeepsChannelsEqualAfterAdjustments() {
        float[] m = sample.filter(Project.Filter.Mono).look().adjust(0, 10).matrix();
        for (int i = 0; i < 16; i += 4) {
            assertEquals(m[i], m[i + 1], 0);
            assertEquals(m[i], m[i + 2], 0);
        }
        float[] baseline = sample.filter(Project.Filter.Mono).look().matrix();
        assertEquals(10 / 250f, m[12] - baseline[12], .000001f);
    }

    @Test public void headTrimKeepsTheSameSourceFrameAtThePlayhead() {
        Project before = sample.split().seek(6500);
        Project after = before.trim(true, 500);
        assertEquals(4500, after.current().in());
        assertEquals(6000, after.cursor());
        assertEquals(7500, after.duration());
        assertEquals(6500, after.cursor() - after.start(after.selected()) + after.current().in());
        assertEquals(before, after.trim(true, -500));
    }

    @Test public void canvasSizesPreserveTrimmedSourceAndTiming() {
        Project trimmed = sample.trim(true, 500).trim(false, -1000).seek(2750).speed(1.25f);
        assertCanvas(trimmed, Project.Ratio.WIDE, 1280, 720);
        assertCanvas(trimmed, Project.Ratio.SQUARE, 720, 720);
        assertCanvas(trimmed, Project.Ratio.PORTRAIT, 720, 1280);
        assertCanvas(trimmed, Project.Ratio.CLASSIC, 960, 720);
        assertCanvas(trimmed, Project.Ratio.FEED, 576, 720);
    }

    private void assertCanvas(Project original, Project.Ratio ratio, int width, int height) {
        Project cropped = original.crop(ratio);
        assertEquals(ratio, cropped.ratio());
        assertEquals(width, cropped.ratio().width);
        assertEquals(height, cropped.ratio().height);
        assertEquals(original.clips(), cropped.clips());
        assertEquals(original.cursor(), cropped.cursor());
        assertEquals(original.speed(), cropped.speed(), 0f);
        assertEquals("00:05.20", cropped.time(cropped.duration()));
        assertEquals("00:02.20", cropped.time(cropped.cursor()));
    }

    @Test public void feedCropPreservesEditsAndRoundTripsToClassic() {
        Project classic = sample.split().seek(5250).speed(1.25f).mute()
                .filter(Project.Filter.Vivid).crop(Project.Ratio.CLASSIC);
        Project feed = classic.crop(Project.Ratio.FEED);
        assertEquals("4:5", feed.ratio().label);
        assertEquals(576, feed.ratio().width);
        assertEquals(720, feed.ratio().height);
        assertEquals("4:3", classic.ratio().label);
        assertEquals(960, classic.ratio().width);
        assertEquals(720, classic.ratio().height);
        assertEquals(classic, feed.crop(Project.Ratio.CLASSIC));
        assertEquals(Project.Ratio.FEED, feed.trim(false, -500).ratio());
    }

    @Test public void appendedClipsRetainGlobalEdits() {
        Project base = sample.crop(Project.Ratio.PORTRAIT).filter(Project.Filter.Fade).speed(.5f);
        Project.Source source = new Project.Source("content://media/video/5", "Portrait", 1100, false);
        Project joined = base.append(source);
        assertEquals(source, joined.current().source());
        assertEquals("00:18.20", joined.time(joined.duration()));
        assertEquals(base.ratio(), joined.ratio());
        assertEquals(base.look(), joined.look());
        assertEquals(Project.SAMPLE, joined.seek(7999).current().source());
        assertEquals(base.clips(), joined.delete().clips());
    }

    @Test public void clipLimitPreventsUnaddressableSegments() {
        Project full = sample;
        for (int i = 1; i < Project.MAX_CLIPS; i++) full = full.append(Project.SAMPLE);
        assertEquals(Project.MAX_CLIPS, full.clips().size());
        assertFalse(full.seek(4000).canSplit());
        assertSame(full, full.append(Project.SAMPLE));
    }

    @Test public void eachAdjustmentChangesOnlyItsOwnSetting() {
        Project.Look look = Project.Look.DEFAULT.adjust(0, 10).adjust(1, -30).adjust(2, 20);
        assertEquals(new Project.Look(Project.Filter.Original, 10, -30, 20), look);
        assertEquals(new Project.Look(Project.Filter.Vivid, 10, -30, 20),
                sample.look(look).filter(Project.Filter.Vivid).look());
    }

    @Test public void muteSurvivesSplittingAndCanBeReversed() {
        Project edited = sample.mute().split().speed(2);
        assertTrue(edited.muted());
        assertEquals(sample.split().speed(2), edited.mute());
    }
}
