package dev.simharbor.cutleaf;

import androidx.media3.common.C;
import androidx.media3.common.Format;
import androidx.media3.common.Metadata;
import androidx.media3.common.MimeTypes;
import androidx.media3.common.audio.AudioProcessingPipeline;
import androidx.media3.common.audio.AudioProcessor;
import androidx.media3.muxer.BufferInfo;
import androidx.media3.muxer.Muxer;

import com.google.common.collect.ImmutableList;

import org.junit.Test;

import java.nio.ByteBuffer;
import java.util.ArrayList;
import java.util.List;

import static org.junit.Assert.*;

public class AacPrimingTest {
    private static final Format LC = new Format.Builder().setSampleMimeType(MimeTypes.AUDIO_AAC)
            .setSampleRate(48000).setChannelCount(2)
            .setInitializationData(List.of(new byte[]{0x11, (byte) 0x90})).build();

    @Test public void onlyAdjacentRangesOfTheSameSourceShareADecoder() {
        Project split = Project.open(Project.SAMPLE).split();
        Project trimmed = split.trim(false, -500).speed(2);
        assertEquals(List.of(new Project.Clip(Project.SAMPLE, 0, 7500)), Media.renderClips(trimmed));
        assertEquals(2, trimmed.clips().size());
        Project gap = split.trim(true, 500);
        assertEquals(gap.clips(), Media.renderClips(gap));
        Project repeat = split.append(Project.SAMPLE);
        assertEquals(2, Media.renderClips(repeat).size());
        Project different = split.delete().append(new Project.Source("content://second", "B", 8000, true))
                .trim(true, 4000);
        assertEquals(different.clips(), Media.renderClips(different));
    }

    @Test public void declaredPrimingTakesPrecedenceAndUnknownCodecsAreUntouched() {
        String c2 = "c2.android.aac.encoder";
        assertEquals(2048, AacPriming.delaySamples(c2, LC));
        assertEquals(0, AacPriming.delaySamples("vendor", LC));
        assertEquals(1024, AacPriming.delaySamples(c2, LC.buildUpon().setEncoderDelay(1024).build()));
        Format he = LC.buildUpon().setInitializationData(List.of(new byte[]{0x29, 0x00})).build();
        assertEquals(0, AacPriming.delaySamples(c2, he));
    }

    @Test public void preservesPcmAndPrerollAndEndsTheLastPacketAtTheCut() throws Exception {
        Capture capture = new Capture();
        AacPriming timing = new AacPriming(null, capture, 40_000);
        AudioProcessingPipeline pipeline = new AudioProcessingPipeline(ImmutableList.of(timing));
        pipeline.configure(new AudioProcessor.AudioFormat(48000, 2, C.ENCODING_PCM_16BIT));
        pipeline.flush();
        try (Muxer muxer = timing.create("unused")) {
            int audio = muxer.addTrack(LC.buildUpon().setEncoderDelay(1024).build());
            ByteBuffer pcm = ByteBuffer.allocateDirect(16384);
            pcm.putInt(16380, 1234);
            pipeline.queueInput(pcm);
            ByteBuffer original = pipeline.getOutput();
            pipeline.queueEndOfStream();
            assertEquals(0, original.get(0));
            assertEquals(1234, original.order(pcm.order()).getInt(16380));
            original.position(original.limit());
            ByteBuffer padding = pipeline.getOutput();
            assertEquals(2048 * 4, padding.remaining());
            while (padding.hasRemaining()) assertEquals(0, padding.get());
            assertTrue(pipeline.isEnded());
            for (long time : new long[]{0, 21333, 42667, 64000}) {
                muxer.writeSampleData(audio, ByteBuffer.allocate(1), new BufferInfo(time, 1, 0));
            }
        }
        assertEquals(List.of(-21333L, 0L, 21334L, 40000L), capture.timestamps);
        assertEquals(C.BUFFER_FLAG_END_OF_STREAM, capture.flags);
    }

    private static final class Capture implements Muxer, Muxer.Factory {
        final List<Long> timestamps = new ArrayList<>();
        int flags;
        @Override public Muxer create(String path) { return this; }
        @Override public ImmutableList<String> getSupportedSampleMimeTypes(int type) {
            return ImmutableList.of(MimeTypes.AUDIO_AAC);
        }
        @Override public int addTrack(Format format) { return 0; }
        @Override public void writeSampleData(int track, ByteBuffer data, BufferInfo info) {
            timestamps.add(info.presentationTimeUs);
            flags = info.flags;
        }
        @Override public void addMetadataEntry(Metadata.Entry entry) {}
        @Override public void close() {}
    }
}
