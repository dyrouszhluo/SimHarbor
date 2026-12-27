package dev.simharbor.cutleaf;

import android.content.Context;

import androidx.media3.common.C;
import androidx.media3.common.ColorInfo;
import androidx.media3.common.Format;
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory;
import androidx.media3.extractor.DefaultExtractorsFactory;
import androidx.media3.extractor.Extractor;
import androidx.media3.extractor.ExtractorOutput;
import androidx.media3.extractor.ForwardingExtractor;
import androidx.media3.extractor.ForwardingExtractorOutput;
import androidx.media3.extractor.ForwardingTrackOutput;
import androidx.media3.extractor.TrackOutput;

/** Resolve untagged HD before the decoder converts YUV to RGB for preview and export. */
final class VideoInput extends ForwardingExtractor {
    private VideoInput(Extractor extractor) { super(extractor); }

    static DefaultMediaSourceFactory sources(Context context) {
        var factory = new DefaultExtractorsFactory();
        return new DefaultMediaSourceFactory(context, () -> {
            Extractor[] extractors = factory.createExtractors();
            for (int i = 0; i < extractors.length; i++) extractors[i] = new VideoInput(extractors[i]);
            return extractors;
        });
    }

    @Override public void init(ExtractorOutput output) {
        super.init(new ForwardingExtractorOutput(output) {
            @Override public TrackOutput track(int id, int type) {
                TrackOutput track = super.track(id, type);
                if (type != C.TRACK_TYPE_VIDEO) return track;
                return new ForwardingTrackOutput(track) {
                    @Override public void format(Format format) {
                        super.format(withHdColor(format));
                    }
                };
            }
        });
    }

    // Some Android decoders assume BT.601 even for 720p. Never replace a
    // declared standard or change an HDR stream's color interpretation.
    static Format withHdColor(Format format) {
        ColorInfo color = format.colorInfo;
        if (Math.min(format.width, format.height) < 720 || ColorInfo.isTransferHdr(color)
                || (color != null && color.colorSpace != Format.NO_VALUE)) return format;
        var builder = color == null ? new ColorInfo.Builder() : color.buildUpon();
        builder.setColorSpace(C.COLOR_SPACE_BT709);
        if (color == null || color.colorRange == Format.NO_VALUE) builder.setColorRange(C.COLOR_RANGE_LIMITED);
        if (color == null || color.colorTransfer == Format.NO_VALUE) builder.setColorTransfer(C.COLOR_TRANSFER_SDR);
        return format.buildUpon().setColorInfo(builder.build()).build();
    }
}
