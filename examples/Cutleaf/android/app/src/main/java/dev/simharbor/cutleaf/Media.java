package dev.simharbor.cutleaf;

import android.content.ContentValues;
import android.content.Context;
import android.content.res.AssetFileDescriptor;
import android.database.Cursor;
import android.graphics.Bitmap;
import android.media.MediaMetadataRetriever;
import android.net.Uri;
import android.provider.MediaStore;
import android.provider.OpenableColumns;

import androidx.media3.common.C;
import androidx.media3.common.Effect;
import androidx.media3.common.MediaItem;
import androidx.media3.common.Timeline;
import androidx.media3.common.audio.AudioProcessor;
import androidx.media3.common.audio.SonicAudioProcessor;
import androidx.media3.effect.Presentation;
import androidx.media3.effect.RgbMatrix;
import androidx.media3.effect.SpeedChangeEffect;
import androidx.media3.exoplayer.MetadataRetriever;
import androidx.media3.transformer.Composition;
import androidx.media3.transformer.EditedMediaItem;
import androidx.media3.transformer.EditedMediaItemSequence;
import androidx.media3.transformer.Effects;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

import static android.media.MediaMetadataRetriever.*;

final class Media {
    private Media() {}

    // The system duration can include AAC priming and padding outside the MP4 edit list.
    // Use the same presentation window as ExoPlayer, on the existing import worker.
    private static long presentationMs(Context context, Uri uri) throws IOException {
        try (MetadataRetriever reader = new MetadataRetriever.Builder(context, MediaItem.fromUri(uri)).build()) {
            var pending = reader.retrieveTimeline();
            try {
                Timeline timeline = pending.get(3, TimeUnit.SECONDS);
                if (timeline.isEmpty()) return C.TIME_UNSET;
                Timeline.Window window = timeline.getWindow(0, new Timeline.Window());
                return window.isPlaceholder ? C.TIME_UNSET : window.getDurationMs();
            } finally {
                // Media3 defers close until all returned futures finish.
                if (!pending.isDone()) pending.cancel(false);
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IOException("Video import interrupted", e);
        } catch (ExecutionException | TimeoutException | RuntimeException e) {
            return C.TIME_UNSET;
        }
    }

    static long durationMs(long presentationMs, String systemMs) throws IOException {
        if (presentationMs > 0) return presentationMs;
        try {
            return Long.parseLong(systemMs);
        } catch (NumberFormatException e) {
            throw new IOException("Video duration unavailable", e);
        }
    }

    static Project.Source inspect(Context context, Uri uri) throws IOException {
        String name = "Imported video";
        try (Cursor rows = context.getContentResolver().query(uri,
                new String[]{OpenableColumns.DISPLAY_NAME}, null, null, null)) {
            if (rows != null && rows.moveToFirst() && !rows.isNull(0)) name = rows.getString(0);
        }
        long presentation = presentationMs(context, uri);
        try (MediaMetadataRetriever retriever = new MediaMetadataRetriever()) {
            retriever.setDataSource(context, uri);
            long duration = durationMs(presentation, retriever.extractMetadata(METADATA_KEY_DURATION));
            if (retriever.extractMetadata(METADATA_KEY_HAS_VIDEO) == null || duration < Project.MIN_CLIP) {
                throw new IOException("No usable video track");
            }
            return new Project.Source(uri.toString(), name, duration,
                    retriever.extractMetadata(METADATA_KEY_HAS_AUDIO) != null);
        }
    }

    static Bitmap[] thumbnails(Context context, Project.Source source) throws IOException {
        try (MediaMetadataRetriever retriever = new MediaMetadataRetriever()) {
            if (source.equals(Project.SAMPLE)) {
                try (AssetFileDescriptor fd = context.getAssets().openFd("Coast.mp4")) {
                    retriever.setDataSource(fd.getFileDescriptor(), fd.getStartOffset(), fd.getLength());
                }
            } else {
                retriever.setDataSource(context, Uri.parse(source.uri()));
            }
            Bitmap[] strip = new Bitmap[12];
            for (int i = 0; i < strip.length && !Thread.currentThread().isInterrupted(); i++) {
                long us = source.duration() * (2L * i + 1) * 500 / strip.length;
                strip[i] = retriever.getScaledFrameAtTime(us, OPTION_CLOSEST, 196, 144);
            }
            return strip;
        }
    }

    static MediaItem item(Project.Clip clip) {
        MediaItem.ClippingConfiguration.Builder range = new MediaItem.ClippingConfiguration.Builder()
                .setStartPositionMs(clip.in());
        if (clip.out() != clip.source().duration()) range.setEndPositionMs(clip.out());
        return new MediaItem.Builder().setUri(clip.source().uri())
                .setClippingConfiguration(range.build()).build();
    }

    static List<Effect> picture(Project project) {
        List<Effect> effects = new ArrayList<>();
        effects.add(Presentation.createForWidthAndHeight(project.ratio().width, project.ratio().height,
                Presentation.LAYOUT_SCALE_TO_FIT_WITH_CROP));
        float[] matrix = project.look().matrix();
        effects.add((RgbMatrix) (timestamp, hdr) -> matrix);
        return effects;
    }

    static Composition composition(Project project) {
        List<EditedMediaItem> items = new ArrayList<>();
        boolean audio = false;
        for (Project.Clip clip : project.clips()) {
            audio |= clip.source().audio() && !project.muted();
            List<Effect> video = picture(project);
            List<AudioProcessor> sound = new ArrayList<>();
            if (project.speed() != 1) {
                video.add(new SpeedChangeEffect(project.speed()));
                SonicAudioProcessor sonic = new SonicAudioProcessor();
                sonic.setSpeed(project.speed());
                sound.add(sonic);
            }
            items.add(new EditedMediaItem.Builder(item(clip)).setRemoveAudio(project.muted())
                    .setEffects(new Effects(sound, video)).build());
        }
        EditedMediaItemSequence sequence = new EditedMediaItemSequence.Builder(items)
                .experimentalSetForceAudioTrack(audio).build();
        return new Composition.Builder(sequence)
                .setHdrMode(Composition.HDR_MODE_TONE_MAP_HDR_TO_SDR_USING_OPEN_GL).build();
    }

    static Uri save(Context context, InputStream input) throws IOException {
        var resolver = context.getContentResolver();
        var values = new ContentValues();
        values.put(MediaStore.Video.Media.DISPLAY_NAME, "Cutleaf-" + System.currentTimeMillis() + ".mp4");
        values.put(MediaStore.Video.Media.MIME_TYPE, "video/mp4");
        values.put(MediaStore.Video.Media.RELATIVE_PATH, "Movies/Cutleaf");
        values.put(MediaStore.Video.Media.IS_PENDING, 1);
        Uri uri = resolver.insert(MediaStore.Video.Media.EXTERNAL_CONTENT_URI, values);
        if (uri == null) throw new IOException("Could not create a video in Movies");
        try {
            try (OutputStream output = resolver.openOutputStream(uri)) {
                if (output == null) throw new IOException("Could not open output");
                byte[] buffer = new byte[65536];
                int size;
                while ((size = input.read(buffer)) != -1) output.write(buffer, 0, size);
            }
            values.clear();
            values.put(MediaStore.Video.Media.IS_PENDING, 0);
            if (resolver.update(uri, values, null, null) != 1) throw new IOException("Could not publish video");
            return uri;
        } catch (Exception e) {
            resolver.delete(uri, null, null);
            throw e;
        }
    }
}
