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
import androidx.media3.common.PlaybackParameters;
import androidx.media3.common.Timeline;
import androidx.media3.common.audio.AudioProcessor;
import androidx.media3.common.audio.SonicAudioProcessor;
import androidx.media3.common.util.Clock;
import androidx.media3.effect.FrameDropEffect;
import androidx.media3.effect.Presentation;
import androidx.media3.effect.RgbMatrix;
import androidx.media3.effect.SpeedChangeEffect;
import androidx.media3.exoplayer.MetadataRetriever;
import androidx.media3.transformer.Composition;
import androidx.media3.transformer.DefaultDecoderFactory;
import androidx.media3.transformer.DefaultEncoderFactory;
import androidx.media3.transformer.DefaultMuxer;
import androidx.media3.transformer.EditedMediaItem;
import androidx.media3.transformer.EditedMediaItemSequence;
import androidx.media3.transformer.Effects;
import androidx.media3.transformer.ExoPlayerAssetLoader;
import androidx.media3.transformer.InAppMp4Muxer;
import androidx.media3.transformer.Transformer;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.ArrayList;
import java.util.Collections;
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
        RgbMatrix grade = (timestamp, hdr) -> matrix;
        effects.add(project.look().equals(Project.Look.DEFAULT) ? grade : SdrGrade.effect(matrix, grade));
        return effects;
    }

    static PlaybackParameters playback(Project project) {
        // Equal speed and pitch give preview and export the same varispeed resampling.
        return new PlaybackParameters(project.speed(), project.speed());
    }

    private static boolean decimate(Project project) {
        // Media3's simple frame dropper rounds the ratio, which would undersample fractional speeds.
        return project.speed() > 1 && project.speed() == Math.rint(project.speed());
    }

    static long videoDurationUs(Project project) {
        // A partial last frame must end at the cut, not one full frame after its presentation time.
        return decimate(project) ? Math.round(project.duration() * 1000.0 / project.speed()) : C.TIME_UNSET;
    }

    static Effects effects(Project project, List<Effect> picture) {
        List<Effect> video = new ArrayList<>(picture);
        List<AudioProcessor> sound = new ArrayList<>();
        PlaybackParameters rate = playback(project);
        if (rate.speed != 1) {
            video.add(new SpeedChangeEffect(rate.speed));
            if (decimate(project)) {
                // Relative rates keep each clip's own cadence. At 2× retain frames 0, 2, 4, …
                video.add(FrameDropEffect.createSimpleFrameDropEffect(rate.speed, 1f));
            }
            SonicAudioProcessor sonic = new SonicAudioProcessor();
            sonic.setSpeed(rate.speed);
            sonic.setPitch(rate.pitch);
            sound.add(sonic);
        }
        return new Effects(sound, video);
    }

    static List<Project.Clip> renderClips(Project project) {
        // Look, crop, speed and mute are project-wide. A split without a gap should not
        // restart the audio decoder or round its media position to another AAC packet.
        List<Project.Clip> ranges = new ArrayList<>();
        for (Project.Clip clip : project.clips()) {
            int last = ranges.size() - 1;
            if (last >= 0) {
                Project.Clip previous = ranges.get(last);
                if (previous.source().equals(clip.source()) && previous.out() == clip.in()) {
                    ranges.set(last, new Project.Clip(clip.source(), previous.in(), clip.out()));
                    continue;
                }
            }
            ranges.add(clip);
        }
        return ranges;
    }

    record Export(Transformer.Builder transformer, Composition composition) {}

    static Export export(Context context, Project project) {
        List<EditedMediaItem> items = new ArrayList<>();
        boolean audio = false;
        for (Project.Clip clip : renderClips(project)) {
            audio |= clip.source().audio() && !project.muted();
            items.add(new EditedMediaItem.Builder(item(clip)).setRemoveAudio(project.muted())
                    .setEffects(effects(project, picture(project))).build());
        }
        EditedMediaItemSequence sequence = new EditedMediaItemSequence.Builder(items)
                .experimentalSetForceAudioTrack(audio).build();
        Composition.Builder composition = new Composition.Builder(sequence)
                .setHdrMode(Composition.HDR_MODE_TONE_MAP_HDR_TO_SDR_USING_OPEN_GL);
        Transformer.Builder transformer = new Transformer.Builder(context)
                .setAssetLoaderFactory(new ExoPlayerAssetLoader.Factory(context,
                        new DefaultDecoderFactory.Builder(context).build(), Clock.DEFAULT, VideoInput.sources(context)));
        if (audio && project.speed() != 1) {
            AacPriming priming = new AacPriming(new DefaultEncoderFactory.Builder(context).build(),
                    new InAppMp4Muxer.Factory().setVideoDurationUs(videoDurationUs(project)),
                    Math.round(project.duration() * 1000.0 / project.speed()));
            transformer.setEncoderFactory(priming).setMuxerFactory(priming);
            composition.setEffects(new Effects(Collections.singletonList(priming), Collections.emptyList()));
        } else {
            transformer.setMuxerFactory(new DefaultMuxer.Factory().setVideoDurationUs(videoDurationUs(project)));
        }
        return new Export(transformer, composition.build());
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
