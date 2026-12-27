package dev.simharbor.cutleaf;

import androidx.media3.common.C;
import androidx.media3.common.ColorInfo;
import androidx.media3.common.Format;

import org.junit.Test;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertSame;

public class VideoInputTest {
    @Test public void onlyFillsMissingHdColorInfo() {
        Format hd = new Format.Builder().setWidth(1280).setHeight(720).build();
        var tagged = VideoInput.withHdColor(hd);
        assertEquals(ColorInfo.SDR_BT709_LIMITED, tagged.colorInfo);
        assertSame(tagged, VideoInput.withHdColor(tagged));
        Format sd = hd.buildUpon().setHeight(480).build();
        assertSame(sd, VideoInput.withHdColor(sd));

        var full = new ColorInfo.Builder().setColorRange(C.COLOR_RANGE_FULL).build();
        var portrait = hd.buildUpon().setWidth(720).setHeight(1280).setColorInfo(full).build();
        assertEquals(C.COLOR_RANGE_FULL, VideoInput.withHdColor(portrait).colorInfo.colorRange);
        Format hdr = hd.buildUpon().setColorInfo(full.buildUpon().setColorTransfer(C.COLOR_TRANSFER_HLG).build()).build();
        assertSame(hdr, VideoInput.withHdColor(hdr));
        Format bt601 = hd.buildUpon().setColorInfo(full.buildUpon().setColorSpace(C.COLOR_SPACE_BT601).build()).build();
        assertSame(bt601, VideoInput.withHdColor(bt601));
    }
}
