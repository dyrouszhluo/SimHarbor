package dev.simharbor.cutleaf;

import androidx.media3.common.C;
import androidx.media3.common.GlTextureInfo;
import androidx.media3.common.audio.AudioProcessor;
import androidx.media3.effect.GlEffect;
import androidx.media3.effect.GlShaderProgram;
import androidx.media3.transformer.Effects;

import org.junit.Test;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.ShortBuffer;
import java.util.ArrayList;
import java.util.List;

import static org.junit.Assert.*;

public class MediaTest {
    @Test public void doubleSpeedKeepsAlternateTimestampsAndEndsAtTheCut() throws Exception {
        Project project = Project.open(Project.SAMPLE).split().trim(false, -500).speed(2);
        assertEquals(3_750_000L, Media.videoDurationUs(project));
        int frame = 0;
        for (Project.Clip clip : project.clips()) {
            List<Long> times = new ArrayList<>();
            for (int n = 0; n < clip.length() * 30 / 1000; n++) times.add(n * 1_000_000L / 30);
            for (var effect : Media.effects(project, List.of()).videoEffects) {
                // These two effects only operate on timestamps, so no Android GL context is needed.
                GlShaderProgram program = ((GlEffect) effect).toGlShaderProgram(null, false);
                List<Long> output = new ArrayList<>();
                program.setOutputListener(new GlShaderProgram.OutputListener() {
                    @Override public void onOutputFrameAvailable(GlTextureInfo texture, long timeUs) {
                        output.add(timeUs);
                        program.releaseOutputFrame(texture);
                    }
                });
                for (long time : times) program.queueInputFrame(null, GlTextureInfo.UNSET, time);
                program.signalEndOfCurrentInputStream();
                program.release();
                times = output;
            }
            for (long time : times) {
                assertEquals(frame++ * 1_000_000L / 30, clip.in() * 500 + time, 1);
            }
        }
        assertEquals(113, frame);
    }

    @Test public void doubleSpeedAudioMatchesThePreviewAndResamplesTheSource() throws Exception {
        Project project = Project.open(Project.SAMPLE).speed(2);
        assertEquals(2f, Media.playback(project).speed, 0);
        assertEquals(2f, Media.playback(project).pitch, 0);
        AudioProcessor audio = Media.effects(project, List.of()).audioProcessors.get(0);
        audio.configure(new AudioProcessor.AudioFormat(48000, 1, C.ENCODING_PCM_16BIT));
        audio.flush();
        ByteBuffer pcm = ByteBuffer.allocateDirect(9600).order(ByteOrder.nativeOrder());
        for (int i = 0; i < 4800; i++) pcm.putShort((short) (i - 2400));
        pcm.flip();
        audio.queueInput(pcm);
        audio.queueEndOfStream();
        ShortBuffer output = audio.getOutput().asShortBuffer();
        assertEquals(2400, output.remaining(), 1);
        for (int i = 0; i < 2400; i++) assertEquals(2 * i - 2400, output.get(i));
    }

    @Test public void fractionalSpeedsDoNotDropFramesAndUnitSpeedIsUntouched() {
        for (float speed : new float[]{.5f, .75f, 1f, 1.25f, 1.5f, 1.75f}) {
            Project project = Project.open(Project.SAMPLE).speed(speed);
            Effects effects = Media.effects(project, List.of());
            assertEquals(speed == 1 ? 0 : 1, effects.videoEffects.size());
            assertEquals(speed == 1 ? 0 : 1, effects.audioProcessors.size());
            assertEquals(speed, Media.playback(project).pitch, 0);
            assertEquals(C.TIME_UNSET, Media.videoDurationUs(project));
        }
    }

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
