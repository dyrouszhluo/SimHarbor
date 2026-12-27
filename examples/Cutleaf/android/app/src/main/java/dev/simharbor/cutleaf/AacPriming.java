package dev.simharbor.cutleaf;

import android.media.metrics.LogSessionId;

import androidx.media3.common.C;
import androidx.media3.common.Format;
import androidx.media3.common.Metadata;
import androidx.media3.common.MimeTypes;
import androidx.media3.common.audio.BaseAudioProcessor;
import androidx.media3.muxer.BufferInfo;
import androidx.media3.muxer.Muxer;
import androidx.media3.muxer.MuxerException;
import androidx.media3.transformer.Codec;
import androidx.media3.transformer.ExportException;

import com.google.common.collect.ImmutableList;

import java.nio.ByteBuffer;

/** One instance per export. Flush the final AAC overlap and keep preroll in an MP4 edit list. */
final class AacPriming extends BaseAudioProcessor implements Codec.EncoderFactory, Muxer.Factory {
    private static final int AAC_LC_BLOCK = 1024;
    private final Codec.EncoderFactory codecs;
    private final Muxer.Factory files;
    private final long durationUs;
    private String encoder;
    private int delay;
    private ByteBuffer tail = EMPTY_BUFFER;

    AacPriming(Codec.EncoderFactory codecs, Muxer.Factory files, long durationUs) {
        this.codecs = codecs;
        this.files = files;
        this.durationUs = durationUs;
    }

    @Override public Codec createForAudioEncoding(Format format, LogSessionId id) throws ExportException {
        Codec codec = codecs.createForAudioEncoding(format, id);
        encoder = codec.getName();
        return codec;
    }

    @Override public Codec createForVideoEncoding(Format format, LogSessionId id) throws ExportException {
        return codecs.createForVideoEncoding(format, id);
    }

    static int delaySamples(String encoder, Format format) {
        if (!MimeTypes.AUDIO_AAC.equals(format.sampleMimeType) || format.sampleRate <= 0
                || format.initializationData.isEmpty()) return 0;
        byte[] config = format.initializationData.get(0);
        // The first five bits of AudioSpecificConfig identify AAC-LC (object type 2).
        if (config.length == 0 || (config[0] & 0xff) >>> 3 != 2) return 0;
        if (format.encoderDelay > 0) return format.encoderDelay;
        // Media3 1.8 doesn't propagate encoder-delay from MediaFormat. The AOSP C2 LC
        // encoder emits two priming blocks starting at PTS zero. Never infer delay from silence.
        return "c2.android.aac.encoder".equals(encoder) ? 2 * AAC_LC_BLOCK : 0;
    }

    @Override protected AudioFormat onConfigure(AudioFormat input) { return input; }

    @Override public void queueInput(ByteBuffer input) {
        if (!input.hasRemaining()) return;
        replaceOutputBuffer(input.remaining()).put(input).flip();
    }

    @Override protected void onQueueEndOfStream() {
        if (delay == 0) return;
        // The encoder may still be reading the last mixer buffer. Use distinct zeroed storage
        // for the codec overlap, plus a block to finish any partial packet.
        tail = ByteBuffer.allocateDirect((delay + AAC_LC_BLOCK) * inputAudioFormat.bytesPerFrame);
    }

    @Override public ByteBuffer getOutput() {
        if (hasPendingOutput()) return super.getOutput();
        ByteBuffer output = tail;
        tail = EMPTY_BUFFER;
        return output;
    }

    @Override public boolean isEnded() { return super.isEnded() && !tail.hasRemaining(); }

    @Override protected void onFlush() { tail = EMPTY_BUFFER; }

    @Override public ImmutableList<String> getSupportedSampleMimeTypes(int type) {
        return files.getSupportedSampleMimeTypes(type);
    }

    @Override public Muxer create(String path) throws MuxerException {
        Muxer file = files.create(path);
        return new Muxer() {
            private int audio = -1;
            private long delayUs;
            private long blockUs;
            private long lastUs = C.TIME_UNSET;

            @Override public int addTrack(Format format) throws MuxerException {
                int track = file.addTrack(format);
                int samples = delaySamples(encoder, format);
                if (samples > 0) {
                    audio = track;
                    delay = samples;
                    delayUs = Math.round(samples * 1_000_000d / format.sampleRate);
                    blockUs = Math.round(AAC_LC_BLOCK * 1_000_000d / format.sampleRate);
                }
                return track;
            }

            @Override public void writeSampleData(int track, ByteBuffer data, BufferInfo info)
                    throws MuxerException {
                if (track == audio) {
                    // A codec which already timestamps preroll before zero needs no extra shift.
                    if (lastUs == C.TIME_UNSET && info.presentationTimeUs < 0) delayUs = 0;
                    long timeUs = info.presentationTimeUs - delayUs;
                    if (timeUs >= durationUs) return;
                    lastUs = timeUs;
                    info = new BufferInfo(timeUs, info.size, info.flags);
                }
                file.writeSampleData(track, data, info);
            }

            @Override public void addMetadataEntry(Metadata.Entry entry) { file.addMetadataEntry(entry); }

            @Override public void close() throws MuxerException {
                try (file) {
                    if (lastUs >= 0 && durationUs - lastUs <= blockUs + 1) {
                        file.writeSampleData(audio, ByteBuffer.allocateDirect(0),
                                new BufferInfo(durationUs, 0, C.BUFFER_FLAG_END_OF_STREAM));
                    }
                }
            }
        };
    }
}
