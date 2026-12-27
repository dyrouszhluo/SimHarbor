package dev.simharbor.cutleaf;

import android.app.Activity;
import android.app.Dialog;
import android.content.Intent;
import android.content.res.ColorStateList;
import android.content.res.Configuration;
import android.graphics.Bitmap;
import android.graphics.SurfaceTexture;
import android.graphics.ColorMatrixColorFilter;
import android.graphics.Matrix;
import android.graphics.Paint;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.InsetDrawable;
import android.graphics.drawable.RippleDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.TextUtils;
import android.util.Log;
import android.util.LruCache;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.TextureView;
import android.view.WindowManager;
import android.view.View;
import android.view.Window;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ImageView;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.SeekBar;
import android.widget.TextView;
import android.widget.Toast;
import android.widget.VideoView;

import androidx.media3.common.ColorInfo;
import androidx.media3.common.MediaItem;
import androidx.media3.common.MimeTypes;
import androidx.media3.common.PlaybackException;
import androidx.media3.common.Player;
import androidx.media3.common.VideoSize;
import androidx.media3.exoplayer.ExoPlayer;
import androidx.media3.transformer.Composition;
import androidx.media3.transformer.ExportException;
import androidx.media3.transformer.ExportResult;
import androidx.media3.transformer.ProgressHolder;
import androidx.media3.transformer.Transformer;

import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.function.Consumer;

import static android.view.ViewGroup.LayoutParams.MATCH_PARENT;
import static android.view.ViewGroup.LayoutParams.WRAP_CONTENT;
import static dev.simharbor.cutleaf.Project.*;

public final class EditorActivity extends Activity {
    static final int LIME = 0xffd6fb62;
    private static final int INK = 0xff101214, PANEL = 0xff1b1e21, FILL = 0xff292d31,
            MUTED = 0xffa5abb4, WHITE = 0xfff6f8fa;
    private static final int OPEN = 10, APPEND = 11;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final ExecutorService saves = Executors.newSingleThreadExecutor();
    private final Set<Source> decoding = new HashSet<>();
    private int pendingImports;
    private final ArrayDeque<Project> undo = new ArrayDeque<>(), redo = new ArrayDeque<>();
    private Project project = Project.open(SAMPLE);
    private ExoPlayer player;
    private Transformer export;
    private Dialog dialog;
    private TextureView surface;
    private Timeline timeline;
    private LinearLayout tools, panel;
    private TextView undoButton, redoButton, play, clock, total, name, delete, split, mute;
    private int tool = R.id.tool_trim;

    interface Observer {
        void changed();
        void close(boolean recreating);
    }

    interface ObserverFactory {
        Observer attach(EditorActivity editor);
    }

    private Observer observer;

    Project currentProject() { return project; }
    String screen() { return dialog == null ? "editor" : export == null ? "preview" : "export"; }

    void updateProject(Project next) {
        if (dialog != null || player == null || pendingImports != 0) throw new IllegalStateException("Busy");
        edit(next);
    }

    private void changed() {
        if (observer != null) observer.changed();
    }

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        if (state != null) {
            project = (Project) state.getSerializable("project");
            tool = state.getInt("tool");
        }
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_FULLSCREEN);
        buildScreen();
        position();
        parameters();
        updatePlay();
        // Prepare only after the texture exists. Otherwise a paused decoder can
        // send its only frame to the placeholder surface during a cold launch.
        surface.setSurfaceTextureListener(new TextureView.SurfaceTextureListener() {
            public void onSurfaceTextureAvailable(SurfaceTexture texture, int w, int h) {
                surface.setSurfaceTextureListener(null);
                startPreview();
            }
            public void onSurfaceTextureSizeChanged(SurfaceTexture texture, int w, int h) {}
            public boolean onSurfaceTextureDestroyed(SurfaceTexture texture) { return true; }
            public void onSurfaceTextureUpdated(SurfaceTexture texture) {}
        });
        if (getApplication() instanceof ObserverFactory factory) observer = factory.attach(this);
        main.post(tick);
    }

    @Override protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        state.putSerializable("project", project);
        state.putInt("tool", tool);
    }

    @Override protected void onPause() {
        if (player != null) player.pause();
        super.onPause();
    }

    @Override protected void onDestroy() {
        if (observer != null) observer.close(isChangingConfigurations());
        observer = null;
        if (export != null) export.cancel();
        if (dialog != null) dialog.dismiss();
        if (player != null) player.release();
        worker.shutdownNow();
        saves.shutdown();
        main.removeCallbacksAndMessages(null);
        super.onDestroy();
    }

    private void startPreview() {
        player = new ExoPlayer.Builder(this, VideoInput.sources(this)).build();
        player.setVideoTextureView(surface);
        player.addListener(new Player.Listener() {
            @Override public void onRenderedFirstFrame() { frameVideo(); }
            @Override public void onVideoSizeChanged(VideoSize size) { frameVideo(); }
            @Override public void onPlayerError(PlaybackException error) {
                Log.e("Cutleaf", "Preview", error);
                toast("Cannot play this video. Try another file or undo.");
            }
            @Override public void onIsPlayingChanged(boolean playing) { updatePlay(); }
            @Override public void onPlaybackStateChanged(int state) {
                if (state == Player.STATE_ENDED) {
                    player.pause();
                    project = project.seek(project.duration());
                    position();
                }
                updatePlay();
            }
        });
        render(null);
    }

    private final Runnable tick = new Runnable() {
        @Override public void run() {
            if (player != null && player.isPlaying()) {
                int index = player.getCurrentMediaItemIndex();
                if (index < project.clips().size()) {
                    int old = project.selected();
                    project = project.seek(project.start(index) + player.getCurrentPosition());
                    position();
                    if (old != project.selected()) parameters();
                }
            }
            main.postDelayed(this, 40);
        }
    };

    private void updatePlay() {
        boolean playing = player != null && player.getPlayWhenReady();
        play.setContentDescription(playing ? "Pause" : "Play");
        play.setCompoundDrawables(null, icon(playing ? R.drawable.pause : R.drawable.play, 24, INK), null, null);
    }

    private void toggle() {
        if (player == null) return;
        if (player.getPlayWhenReady()) player.pause();
        else {
            if (project.cursor() >= project.duration() - 1) scrub(0);
            if (player.getPlaybackState() == Player.STATE_IDLE) player.prepare();
            player.play();
        }
        updatePlay();
    }

    private long localPosition() {
        return Math.min(project.current().length() - 1, project.cursor() - project.start(project.selected()));
    }

    private void scrub(long ms) {
        if (player == null) return;
        player.pause();
        int selected = project.selected();
        project = project.seek(ms);
        player.seekTo(project.selected(), localPosition());
        position();
        if (selected != project.selected()) parameters();
    }

    private void edit(Project next) {
        if (next.equals(project)) return;
        undo.push(project);
        if (undo.size() > 60) undo.removeLast();
        redo.clear();
        apply(next);
    }

    private void restore(ArrayDeque<Project> from, ArrayDeque<Project> to) {
        if (from.isEmpty()) return;
        to.push(project);
        apply(from.pop());
    }

    private void apply(Project next) {
        Project previous = project;
        project = next;
        render(previous);
        changed();
    }

    private void render(Project previous) {
        if (player == null) return;
        player.pause();
        boolean cuts = previous == null || !previous.clips().equals(project.clips());
        boolean effects = previous == null || !previous.look().equals(project.look())
                || previous.ratio() != project.ratio();
        if (effects) frameVideo();
        player.setPlaybackParameters(Media.playback(project));
        player.setVolume(project.muted() ? 0 : 1);
        enable(mute, project.clips().stream().anyMatch(c -> c.source().audio()));
        mute.setContentDescription(project.muted() ? "Unmute" : "Mute");
        mute.setCompoundDrawables(null, icon(project.muted() ? R.drawable.muted : R.drawable.speaker, 21,
                project.muted() ? LIME : WHITE), null, null);
        if (cuts) {
            List<MediaItem> items = new ArrayList<>();
            for (Clip clip : project.clips()) {
                items.add(Media.item(clip));
                loadFrames(clip.source());
            }
            player.setMediaItems(items, project.selected(), localPosition());
            player.prepare();
        } else {
            if (previous.cursor() != project.cursor()) player.seekTo(project.selected(), localPosition());
        }
        enable(undoButton, !undo.isEmpty());
        enable(redoButton, !redo.isEmpty());
        enable(delete, project.clips().size() > 1);
        surface.requestLayout();
        position();
        parameters();
        updatePlay();
    }

    // The texture can be re-framed and recolored even while the decoder is paused.
    private void frameVideo() {
        if (player == null || surface.getWidth() == 0 || surface.getHeight() == 0) return;
        VideoSize size = player.getVideoSize();
        if (size.width != 0 && size.height != 0) {
            float aspect = size.width * size.pixelWidthHeightRatio / size.height;
            float scale = aspect * surface.getHeight() / surface.getWidth();
            Matrix matrix = new Matrix();
            matrix.setScale(Math.max(1f, scale), Math.max(1f, 1f / scale),
                    surface.getWidth() / 2f, surface.getHeight() / 2f);
            surface.setTransform(matrix);
        }
        Paint paint = new Paint(Paint.FILTER_BITMAP_FLAG);
        Look look = project.look();
        var format = player.getVideoFormat();
        boolean hdr = format != null && ColorInfo.isTransferHdr(format.colorInfo);
        boolean linear = false;
        if (Build.VERSION.SDK_INT >= 33) {
            linear = !look.equals(Look.DEFAULT) && format != null && !hdr;
            surface.setRenderEffect(linear ? SdrGrade.preview(look.matrix()) : null);
        }
        if (!linear) paint.setColorFilter(hdr
                ? new ColorMatrixColorFilter(SdrGrade.directMatrix(look.matrix())) : previewFilter(look));
        surface.setLayerPaint(paint);
    }

    // Reuse the current five tiles and the previous set across panel rebuilds and undo.
    private static final LruCache<Look, ColorMatrixColorFilter> previewFilters = new LruCache<>(10) {
        @Override protected ColorMatrixColorFilter create(Look look) {
            return new ColorMatrixColorFilter(SdrGrade.previewMatrix(look));
        }
    };

    static ColorMatrixColorFilter previewFilter(Look look) {
        return previewFilters.get(look);
    }

    private void position() {
        clock.setText(project.time(project.cursor()));
        total.setText(project.time(project.duration()));
        name.setText("Clip " + (project.selected() + 1) + " of " + project.clips().size()
                + "   ·   " + project.current().source().name());
        timeline.update(project, tool == R.id.tool_trim);
        enable(split, project.canSplit());
    }

    private void loadFrames(Source source) {
        if (timeline.hasFrames(source) || !decoding.add(source)) return;
        worker.execute(() -> {
            try {
                Bitmap[] frames = Media.thumbnails(this, source);
                main.post(() -> {
                    if (isDestroyed()) return;
                    timeline.loaded(source, frames);
                    if (tool == R.id.tool_filter) parameters();
                });
            } catch (Exception e) {
                Log.w("Cutleaf", "Cannot read strip", e);
            } finally {
                main.post(() -> decoding.remove(source));
            }
        });
    }

    private void pick(int request) {
        if (request == APPEND && project.clips().size() >= MAX_CLIPS) {
            toast("This timeline already has " + MAX_CLIPS + " clips");
            return;
        }
        startActivityForResult(new Intent(Intent.ACTION_OPEN_DOCUMENT).setType("video/*")
                .addCategory(Intent.CATEGORY_OPENABLE)
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION),
                request);
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (result != RESULT_OK || data == null || data.getData() == null) return;
        Uri uri = data.getData();
        // Projects live only in this activity stack. Its temporary read grant is enough.
        pendingImports++;
        worker.execute(() -> {
            try {
                Source source = Media.inspect(this, uri);
                main.post(() -> {
                    if (isDestroyed()) return;
                    edit(request == APPEND ? project.append(source) : Project.open(source));
                });
            } catch (Exception e) {
                main.post(() -> toast("Choose a readable video at least 0.25s long"));
            } finally {
                main.post(() -> pendingImports--);
            }
        });
    }

    private int dp(float n) { return Math.round(n * getResources().getDisplayMetrics().density); }

    private void toast(String message) { Toast.makeText(this, message, Toast.LENGTH_SHORT).show(); }

    private LinearLayout row(boolean vertical) {
        LinearLayout view = new LinearLayout(this);
        view.setOrientation(vertical ? LinearLayout.VERTICAL : LinearLayout.HORIZONTAL);
        view.setGravity(Gravity.CENTER);
        return view;
    }

    private void add(LinearLayout parent, View child, int width, int height, float weight) {
        parent.addView(child, new LinearLayout.LayoutParams(width > 0 ? dp(width) : width,
                height > 0 ? dp(height) : height, weight));
    }

    private void space(LinearLayout parent, int width, int height) {
        add(parent, new View(this), width, height, width == 0 && height == 0 ? 1 : 0);
    }

    private GradientDrawable shape(int color, int radius) {
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(color);
        shape.setCornerRadius(dp(radius));
        return shape;
    }

    private Drawable icon(int id, int size, int color) {
        Drawable d = getDrawable(id).mutate();
        d.setBounds(0, 0, dp(size), dp(size));
        d.setTint(color);
        return d;
    }

    private TextView label(String text, int size, int color) {
        TextView view = new TextView(this);
        view.setText(text);
        view.setTextColor(color);
        view.setTextSize(size);
        view.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        view.setGravity(Gravity.CENTER);
        view.setSingleLine();
        view.setIncludeFontPadding(false);
        return view;
    }

    private void fill(TextView button, int color) {
        button.setBackground(new RippleDrawable(ColorStateList.valueOf(0x33555555),
                shape(color, 12), shape(WHITE, 12)));
    }

    private TextView button(int id, String text, int bg, Runnable click) {
        TextView button = label(text, 14, bg == LIME ? INK : WHITE);
        if (id != 0) button.setId(id);
        fill(button, bg);
        button.setFocusable(true);
        button.setOnClickListener(v -> click.run());
        return button;
    }

    private TextView glyph(int id, String description, int image, int color, Runnable click) {
        TextView v = button(id, "", Color.TRANSPARENT, click);
        v.setContentDescription(description);
        v.setTextSize(0);
        v.setPadding(0, dp(9), 0, 0);
        v.setCompoundDrawables(null, icon(image, 22, color), null, null);
        return v;
    }

    private void enable(View button, boolean enabled) {
        button.setEnabled(enabled);
        button.setAlpha(enabled ? 1 : .33f);
    }

    private void buildScreen() {
        boolean narrow = getResources().getConfiguration().screenWidthDp < 360;
        boolean shortScreen = getResources().getConfiguration().screenHeightDp < 765;
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.setOnApplyWindowInsetsListener((v, insets) -> {
            v.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                    insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            return insets.consumeSystemWindowInsets();
        });
        LinearLayout page = row(true);
        page.setGravity(Gravity.TOP);
        page.setPadding(dp(16), 0, dp(16), dp(12));
        scroll.addView(page, MATCH_PARENT, WRAP_CONTENT);
        setContentView(scroll);
        LinearLayout bar = row(false);
        add(page, bar, MATCH_PARENT, 66, 0);
        TextView brand = label("Cutleaf", narrow ? 19 : 23, WHITE);
        brand.setTypeface(Typeface.DEFAULT_BOLD);
        brand.setLetterSpacing(-.045f);
        brand.setCompoundDrawables(icon(R.drawable.leaf, 27, LIME), null, null, null);
        brand.setCompoundDrawablePadding(dp(7));
        add(bar, brand, WRAP_CONTENT, 48, 0);
        space(bar, 0, 0);
        undoButton = glyph(R.id.edit_undo, "Undo", R.drawable.undo, WHITE, () -> restore(undo, redo));
        redoButton = glyph(R.id.edit_redo, "Redo", R.drawable.redo, WHITE, () -> restore(redo, undo));
        add(bar, undoButton, 38, 42, 0);
        add(bar, redoButton, 38, 42, 0);
        space(bar, 9, 1);
        TextView send = button(R.id.edit_export, "Export", LIME, this::exportMovie);
        send.setCompoundDrawables(null, null, icon(R.drawable.upload, 16, INK), null);
        send.setCompoundDrawablePadding(dp(6));
        send.setPadding(dp(14), 0, dp(14), 0);
        add(bar, send, WRAP_CONTENT, 38, 0);

        FrameLayout screen = new FrameLayout(this) {
            @Override protected void onMeasure(int widthSpec, int heightSpec) {
                int w = MeasureSpec.getSize(widthSpec), h = w * 9 / 16;
                setMeasuredDimension(w, h);
                Ratio ratio = project.ratio();
                surface.measure(MeasureSpec.makeMeasureSpec(h * ratio.width / ratio.height, MeasureSpec.EXACTLY),
                        MeasureSpec.makeMeasureSpec(h, MeasureSpec.EXACTLY));
            }
        };
        screen.setBackground(shape(Color.BLACK, 12));
        screen.setClipToOutline(true);
        surface = new TextureView(this);
        surface.addOnLayoutChangeListener((v, l, t, r, b, oldL, oldT, oldR, oldB) -> frameVideo());
        screen.addView(surface, new FrameLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT, Gravity.CENTER));
        add(page, screen, MATCH_PARENT, WRAP_CONTENT, 0);

        LinearLayout playback = row(false);
        add(page, playback, MATCH_PARENT, 66, 0);
        LinearLayout timer = row(false);
        timer.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
        add(playback, timer, 0, 48, 1);
        clock = label("", narrow ? 10 : 12, LIME);
        total = label("", narrow ? 10 : 12, MUTED);
        clock.setId(R.id.player_time);
        total.setId(R.id.player_total);
        clock.setTypeface(Typeface.MONOSPACE);
        total.setTypeface(Typeface.MONOSPACE);
        timer.addView(clock);
        timer.addView(label(" / ", 12, MUTED));
        timer.addView(total);
        play = glyph(R.id.player_play, "Play", R.drawable.play, INK, this::toggle);
        play.setBackground(shape(WHITE, 25));
        play.setPadding(0, dp(10), 0, 0);
        add(playback, play, 44, 44, 0);
        LinearLayout imports = row(false);
        imports.setGravity(Gravity.END | Gravity.CENTER_VERTICAL);
        add(playback, imports, 0, 48, 1);
        mute = glyph(R.id.player_mute, "Mute", R.drawable.speaker, WHITE, () -> edit(project.mute()));
        add(imports, mute, 40, 40, 0);
        TextView open = button(R.id.media_import, narrow ? "" : "Import", FILL, () -> pick(OPEN));
        open.setContentDescription("Import");
        open.setPadding(dp(13), 0, dp(13), 0);
        open.setCompoundDrawables(icon(R.drawable.gallery, 17, WHITE), null, null, null);
        open.setCompoundDrawablePadding(dp(7));
        add(imports, open, WRAP_CONTENT, 36, 0);

        LinearLayout track = row(true);
        track.setBackground(shape(PANEL, 18));
        track.setPadding(dp(13), dp(3), dp(13), dp(9));
        add(page, track, MATCH_PARENT, WRAP_CONTENT, 0);
        LinearLayout title = row(false);
        add(track, title, MATCH_PARENT, 44, 0);
        name = label("", 14, WHITE);
        name.setEllipsize(TextUtils.TruncateAt.END);
        name.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
        name.setCompoundDrawables(icon(R.drawable.film, 17, MUTED), null, null, null);
        name.setCompoundDrawablePadding(dp(8));
        add(title, name, 0, 44, 1);
        delete = glyph(R.id.clip_delete, "Delete selected clip", R.drawable.delete, WHITE, () -> edit(project.delete()));
        add(title, delete, 40, 40, 0);
        TextView append = glyph(R.id.media_append, "Append video", R.drawable.add, LIME, () -> pick(APPEND));
        add(title, append, 36, 40, 0);
        timeline = new Timeline(this, new Timeline.Listener() {
            public void scrub(long ms) { EditorActivity.this.scrub(ms); }
            public void trim(boolean head, long delta) { edit(project.trim(head, delta)); }
        });
        add(track, timeline, MATCH_PARENT, shortScreen ? 100 : 127, 0);
        space(page, 1, 12);
        tools = row(false);
        add(page, tools, MATCH_PARENT, 68, 0);
        toolButton(R.id.tool_trim, "Trim", R.drawable.trim);
        split = toolButton(R.id.tool_split, "Split", R.drawable.split);
        toolButton(R.id.tool_crop, "Crop", R.drawable.crop);
        toolButton(R.id.tool_filter, "Filter", R.drawable.filter);
        toolButton(R.id.tool_adjust, "Adjust", R.drawable.adjust);
        toolButton(R.id.tool_speed, "Speed", R.drawable.speed);
        space(page, 1, 13);
        panel = row(true);
        panel.setBackground(shape(PANEL, 18));
        add(page, panel, MATCH_PARENT, WRAP_CONTENT, 0);
    }

    private TextView toolButton(int id, String title, int image) {
        TextView v = button(id, title, Color.TRANSPARENT, () -> {
            if (id == R.id.tool_split) edit(project.split());
            else {
                tool = id;
                parameters();
                position();
            }
        });
        v.setTextSize(12);
        v.setTag(image);
        v.setCompoundDrawablePadding(dp(6));
        add(tools, v, 0, 64, 1);
        return v;
    }

    private void parameters() {
        for (int i = 0; i < tools.getChildCount(); i++) {
            TextView v = (TextView) tools.getChildAt(i);
            boolean active = v.getId() == tool;
            int color = active ? LIME : WHITE;
            v.setTextColor(color);
            v.setCompoundDrawables(null, icon((int) v.getTag(), 23, color), null, null);
            fill(v, active ? 0xff2a3221 : Color.TRANSPARENT);
        }
        panel.removeAllViews();
        int inset = dp(tool == R.id.tool_speed || tool == R.id.tool_crop ? 8 : 14);
        panel.setPadding(inset, dp(10), inset, dp(12));
        if (tool == R.id.tool_trim) {
            LinearLayout controls = row(false);
            add(panel, controls, MATCH_PARENT, 96, 0);
            trimControls(controls, true);
            space(controls, 12, 1);
            trimControls(controls, false);
        } else if (tool == R.id.tool_crop) {
            Configuration config = getResources().getConfiguration();
            // Five 48dp targets, four 3dp gaps and 48dp of page and panel padding.
            boolean twoRows = config.screenWidthDp < 300 || config.fontScale > 1.25f;
            LinearLayout crops = buttons(twoRows ? 54 : 96);
            cropChoice(crops, R.id.crop_wide, Ratio.WIDE, twoRows);
            cropChoice(crops, R.id.crop_square, Ratio.SQUARE, twoRows);
            cropChoice(crops, R.id.crop_portrait, Ratio.PORTRAIT, twoRows);
            if (twoRows) crops = buttons(54);
            cropChoice(crops, R.id.crop_classic, Ratio.CLASSIC, twoRows);
            cropChoice(crops, R.id.crop_feed, Ratio.FEED, twoRows);
        } else if (tool == R.id.tool_filter) {
            LinearLayout buttons = row(false);
            add(panel, buttons, MATCH_PARENT, 96, 0);
            int[] ids = {R.id.filter_original, R.id.filter_mono, R.id.filter_vivid, R.id.filter_amber, R.id.filter_fade};
            Bitmap image = timeline.thumbnail();
            for (Filter f : Filter.values()) {
                boolean active = project.look().filter() == f;
                if (buttons.getChildCount() > 0) space(buttons, 6, 1);
                LinearLayout tile = row(true);
                tile.setId(ids[f.ordinal()]);
                tile.setSelected(active);
                tile.setContentDescription(f.name());
                tile.setOnClickListener(v -> edit(project.filter(f)));
                GradientDrawable border = shape(FILL, 10);
                if (active) border.setStroke(dp(1.5f), LIME);
                tile.setBackground(border);
                tile.setPadding(dp(4), dp(4), dp(4), dp(4));
                ImageView preview = new ImageView(this);
                preview.setImageBitmap(image);
                preview.setColorFilter(previewFilter(project.filter(f).look()));
                preview.setScaleType(ImageView.ScaleType.CENTER_CROP);
                preview.setBackground(shape(INK, 7));
                preview.setClipToOutline(true);
                add(tile, preview, MATCH_PARENT, 0, 1);
                TextView title = label(f.name(), 12, active ? LIME : WHITE);
                title.setAutoSizeTextTypeUniformWithConfiguration(8, 12, 1, 2);
                add(tile, title, MATCH_PARENT, 24, 0);
                add(buttons, tile, 0, 92, 1);
            }
        } else if (tool == R.id.tool_speed) {
            heading("Speed", project.time(project.duration()));
            Configuration config = getResources().getConfiguration();
            // Seven 48dp targets, six 3dp gaps and 48dp of page and panel padding.
            boolean twoRows = config.screenWidthDp < 402 || config.fontScale > 1.25f;
            LinearLayout speeds = buttons(twoRows ? 54 : 62);
            speedChoice(speeds, R.id.speed_half, "0.5×", 0.5f);
            speedChoice(speeds, R.id.speed_075x, "0.75×", 0.75f);
            speedChoice(speeds, R.id.speed_1x, "1×", 1f);
            if (twoRows) speeds = buttons(54);
            speedChoice(speeds, R.id.speed_125x, "1.25×", 1.25f);
            speedChoice(speeds, R.id.speed_15x, "1.5×", 1.5f);
            speedChoice(speeds, R.id.speed_175x, "1.75×", 1.75f);
            speedChoice(speeds, R.id.speed_2x, "2×", 2f);
        } else {
            adjust(0, "Brightness", project.look().brightness(), R.id.adjust_brightness_minus, R.id.adjust_brightness_plus);
            adjust(1, "Contrast", project.look().contrast(), R.id.adjust_contrast_minus, R.id.adjust_contrast_plus);
            adjust(2, "Saturation", project.look().saturation(), R.id.adjust_saturation_minus, R.id.adjust_saturation_plus);
        }
    }

    private void heading(String title, String detail) {
        LinearLayout bar = row(false);
        add(panel, bar, MATCH_PARENT, 30, 0);
        bar.addView(label(title, 15, WHITE));
        space(bar, 0, 0);
        bar.addView(label(detail, 13, MUTED));
    }

    private LinearLayout buttons(int height) {
        LinearLayout buttons = row(false);
        add(panel, buttons, MATCH_PARENT, height, 0);
        return buttons;
    }

    private void cropChoice(LinearLayout row, int id, Ratio ratio, boolean compact) {
        boolean active = project.ratio() == ratio;
        TextView card = choice(row, id, ratio.label, active, () -> edit(project.crop(ratio)));
        if (active) {
            GradientDrawable border = shape(FILL, 12);
            border.setStroke(dp(1.5f), LIME);
            card.setBackground(new RippleDrawable(ColorStateList.valueOf(0x33555555),
                    border, shape(WHITE, 12)));
            card.setTextColor(LIME);
        }

        // Fit each outline into the same 24 × 18dp box to align the labels.
        int w = dp(24), h = dp(18);
        float scale = Math.min((float) w / ratio.width, (float) h / ratio.height);
        int dx = w - Math.round(scale * ratio.width);
        int dy = h - Math.round(scale * ratio.height);
        GradientDrawable outline = shape(Color.TRANSPARENT, 3);
        outline.setStroke(dp(2), active ? LIME : WHITE);
        Drawable icon = new InsetDrawable(outline, dx / 2, dy / 2, dx - dx / 2, dy - dy / 2);
        icon.setBounds(0, 0, w, h);
        card.setCompoundDrawables(null, icon, null, null);
        if (!compact) card.getLayoutParams().height = dp(68);
        card.setPadding(0, dp(compact ? 4 : 11), 0, dp(compact ? 2 : 8));
        card.setCompoundDrawablePadding(dp(compact ? 3 : 6));
        card.setHorizontallyScrolling(false);
        card.setAutoSizeTextTypeUniformWithConfiguration(9, 13, 1, TypedValue.COMPLEX_UNIT_SP);
    }

    private void speedChoice(LinearLayout row, int id, String title, float speed) {
        choice(row, id, title, project.speed() == speed, () -> edit(project.speed(speed)));
    }

    private TextView choice(LinearLayout row, int id, String title, boolean active, Runnable click) {
        if (row.getChildCount() > 0) space(row, 3, 1);
        TextView v = button(id, title, active ? LIME : FILL, click);
        v.setTextSize(13);
        v.setSelected(active);
        add(row, v, 0, 48, 1);
        return v;
    }

    private void trimControls(LinearLayout controls, boolean head) {
        LinearLayout column = row(true);
        add(controls, column, 0, 92, 1);
        LinearLayout range = row(false);
        add(column, range, MATCH_PARENT, 34, 0);
        range.addView(label(head ? "In" : "Out", 14, MUTED));
        space(range, 0, 0);
        range.addView(label(sourceTime(head ? project.current().in() : project.current().out()), 14, WHITE));
        LinearLayout group = row(false);
        add(column, group, MATCH_PARENT, 46, 0);
        TextView minus = button(head ? R.id.trim_start_minus : R.id.trim_end_minus, "−0.5s",
                Color.TRANSPARENT, () -> edit(project.trim(head, -500)));
        TextView plus = button(head ? R.id.trim_start_plus : R.id.trim_end_plus, "+0.5s",
                Color.TRANSPARENT, () -> edit(project.trim(head, 500)));
        enable(minus, project.trim(head, -500) != project);
        enable(plus, project.trim(head, 500) != project);
        minus.setTextSize(12);
        plus.setTextSize(12);
        add(group, minus, 0, 44, 1);
        fill(minus, FILL);
        fill(plus, FILL);
        space(group, 5, 1);
        add(group, plus, 0, 44, 1);
    }

    private void adjust(int channel, String title, int value, int minus, int plus) {
        LinearLayout group = row(false);
        add(panel, group, MATCH_PARENT, 40, 0);
        TextView name = label(title, 13, WHITE);
        name.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
        add(group, name, 78, 40, 0);
        Consumer<Integer> update = v -> edit(project.look(project.look().adjust(channel, v)));
        add(group, glyph(minus, "Decrease " + title, R.drawable.minus, MUTED,
                () -> update.accept(Math.max(-100, value - 10))), 34, 40, 0);
        SeekBar slider = new SeekBar(this);
        slider.setMax(200);
        slider.setProgress(value + 100);
        slider.setContentDescription(title);
        add(group, slider, 0, 40, 1);
        add(group, glyph(plus, "Increase " + title, R.drawable.add, WHITE,
                () -> update.accept(Math.min(100, value + 10))), 34, 40, 0);
        TextView number = label(Integer.toString(value), 13, LIME);
        number.setId(switch (channel) {
            case 0 -> R.id.adjust_brightness_value;
            case 1 -> R.id.adjust_contrast_value;
            case 2 -> R.id.adjust_saturation_value;
            default -> View.NO_ID;
        });
        add(group, number, 35, 40, 0);
        slider.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            public void onProgressChanged(SeekBar view, int progress, boolean user) {
                number.setText(Integer.toString(progress - 100));
            }
            public void onStartTrackingTouch(SeekBar view) {}
            public void onStopTrackingTouch(SeekBar view) { update.accept(view.getProgress() - 100); }
        });
    }

    private LinearLayout sheet(String title) {
        dialog = new Dialog(this);
        dialog.requestWindowFeature(Window.FEATURE_NO_TITLE);
        dialog.setCancelable(false);
        LinearLayout body = row(true);
        body.setPadding(dp(22), dp(22), dp(22), dp(20));
        body.setBackground(shape(PANEL, 22));
        body.addView(label(title, 21, WHITE));
        space(body, 1, 16);
        dialog.setContentView(body);
        Window window = dialog.getWindow();
        window.setBackgroundDrawableResource(android.R.color.transparent);
        window.addFlags(WindowManager.LayoutParams.FLAG_FULLSCREEN);
        window.setDimAmount(.74f);
        dialog.show();
        window.setLayout(getResources().getDisplayMetrics().widthPixels - dp(40), WRAP_CONTENT);
        return body;
    }

    private void exportMovie() {
        if (export != null || player == null) return;
        if (pendingImports != 0) {
            toast("Please wait for the video to finish importing.");
            return;
        }
        player.release();
        player = null;
        File pending = new File(getFilesDir(), "render.mp4");
        File output = new File(getFilesDir(), "Cutleaf.mp4");
        pending.delete();
        LinearLayout body = sheet("Exporting video");
        TextView status = label("Preparing clips…", 14, MUTED);
        body.addView(status);
        ProgressBar progress = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        add(body, progress, MATCH_PARENT, 44, 0);
        add(body, button(R.id.export_cancel, "Cancel", FILL, () -> {
            if (export != null) export.cancel();
            pending.delete();
            closeExport();
        }), MATCH_PARENT, 44, 0);
        try {
            Media.Export render = Media.export(this, project);
            export = render.transformer().setVideoMimeType(MimeTypes.VIDEO_H264)
                    .setAudioMimeType(MimeTypes.AUDIO_AAC)
                    .addListener(new Transformer.Listener() {
                        @Override public void onCompleted(Composition composition, ExportResult result) {
                            export = null;
                            if (pending.length() == 0 || !pending.renameTo(output)) {
                                toast("Could not save the rendered file");
                                closeExport();
                                return;
                            }
                            dialog.dismiss();
                            exported(output);
                        }
                        @Override public void onError(Composition composition, ExportResult result, ExportException e) {
                            pending.delete();
                            failed(e);
                        }
                    }).build();
            export.start(render.composition(), pending.getAbsolutePath());
            changed();
            Transformer current = export;
            main.post(new Runnable() {
                @Override public void run() {
                    if (export != current) return;
                    ProgressHolder holder = new ProgressHolder();
                    if (export.getProgress(holder) == Transformer.PROGRESS_STATE_AVAILABLE
                            && progress.getProgress() != holder.progress) {
                        progress.setProgress(holder.progress);
                        status.setText(holder.progress + "%");
                    }
                    main.postDelayed(this, 1100);
                }
            });
        } catch (RuntimeException error) {
            pending.delete();
            failed(error);
        }
    }

    private void failed(Exception error) {
        Log.e("Cutleaf", "Export failed", error);
        toast("Export failed. Check available space and the source video.");
        closeExport();
    }

    private void closeExport() {
        export = null;
        dialog.dismiss();
        dialog = null;
        startPreview();
        changed();
    }

    private void exported(File file) {
        LinearLayout body = sheet("Export complete");
        changed();
        VideoView preview = new VideoView(this);
        add(body, preview, MATCH_PARENT, Math.min(210, getResources().getConfiguration().screenHeightDp / 3), 0);
        preview.setVideoPath(file.getAbsolutePath());
        preview.setOnPreparedListener(mp -> {
            mp.setLooping(true);
            preview.start();
        });
        String size = String.format(Locale.ROOT, "%.1f MB", file.length() / 1048576.0);
        add(body, label("MP4   ·   " + project.time(project.duration()) + "   ·   " + size, 14, MUTED),
                MATCH_PARENT, 48, 0);
        TextView save = button(R.id.export_save, "Save to Movies", LIME, () -> {});
        save.setOnClickListener(v -> {
            // A later export atomically replaces this path. Pin the selected file
            // before leaving the sheet and let an in-flight save finish on close.
            FileInputStream selected;
            try {
                selected = new FileInputStream(file);
            } catch (IOException e) {
                toast("Could not open the exported file");
                return;
            }
            enable(save, false);
            saves.execute(() -> {
                try (selected) {
                    Media.save(getApplicationContext(), selected);
                    main.post(() -> save.setText("Saved to Movies/Cutleaf"));
                } catch (Exception e) {
                    main.post(() -> { enable(save, true); toast("Could not save to Movies"); });
                }
            });
        });
        add(body, save, MATCH_PARENT, 46, 0);
        space(body, 1, 9);
        add(body, button(R.id.export_done, "Done", FILL, () -> {
            preview.stopPlayback();
            closeExport();
        }), MATCH_PARENT, 46, 0);
    }
}
