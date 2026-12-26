package dev.simharbor.cutleaf;

import androidx.media3.common.C;

import org.junit.Test;

import java.io.IOException;

import static org.junit.Assert.*;

public class MediaTest {
    @Test public void presentationWindowWinsOverPaddedTrackDuration() throws IOException {
        long duration = Media.durationMs(3750, "3900");
        Project joined = Project.open(Project.SAMPLE)
                .append(new Project.Source("content://movies/1", "Edited", duration, true));
        assertEquals(11750, joined.duration());
        assertEquals("00:11.75", joined.time(joined.duration()));
    }

    @Test public void presentationWindowIsNotJustTheShorterDuration() throws IOException {
        assertEquals(5241, Media.durationMs(5241, "5100"));
        assertEquals(8127, Media.durationMs(8127, null));
        assertEquals(249, Media.durationMs(249, "250"));
    }

    @Test public void unknownWindowFallsBackToSystemMetadata() throws IOException {
        assertEquals(9111, Media.durationMs(C.TIME_UNSET, "9111"));
        assertEquals(456, Media.durationMs(0, "456"));
        assertThrows(IOException.class, () -> Media.durationMs(C.TIME_UNSET, null));
        assertThrows(IOException.class, () -> Media.durationMs(C.TIME_UNSET, "invalid"));
    }
}
