package dev.simharbor.cutleaf;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.Rect;
import android.graphics.RectF;
import android.graphics.Typeface;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;

import java.util.HashMap;
import java.util.Locale;
import java.util.Map;

final class Timeline extends ViewGroup {
    interface Listener {
        void scrub(long at);
        void trim(boolean head, long delta);
    }

    private final Listener listener;
    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG | Paint.FILTER_BITMAP_FLAG);
    private final Paint thumbnails = new Paint(Paint.ANTI_ALIAS_FLAG | Paint.FILTER_BITMAP_FLAG);
    private final float dp = getResources().getDisplayMetrics().density;
    private final Map<Project.Source, Bitmap[]> frames = new HashMap<>();
    private Project project;
    private boolean trimming;
    private int handle;
    private float down, offset;

    Timeline(Context context, Listener listener) {
        super(context);
        this.listener = listener;
        setId(R.id.timeline);
        setWillNotDraw(false);
        paint.setTypeface(Typeface.MONOSPACE);
        paint.setTextSize(10 * dp);
    }

    Bitmap thumbnail() {
        Bitmap[] images = frames.get(project.current().source());
        if (images == null) return null;
        long at = project.current().in() + project.cursor() - project.start(project.selected());
        int i = (int) (at * images.length / project.current().source().duration());
        return images[Math.min(i, images.length - 1)];
    }

    boolean hasFrames(Project.Source source) { return frames.containsKey(source); }

    private boolean inUse(Project.Source source) {
        for (Project.Clip clip : project.clips()) {
            if (clip.source().equals(source)) return true;
        }
        return false;
    }

    void loaded(Project.Source source, Bitmap[] images) {
        if (!inUse(source)) return;
        frames.put(source, images);
        for (int i = 0; i < getChildCount(); i++) getChildAt(i).invalidate();
    }

    void update(Project next, boolean trim) {
        boolean layout = project == null || project.clips() != next.clips();
        boolean gradeChanged = project == null || !project.look().equals(next.look());
        boolean selection = layout || project.selected() != next.selected() || trimming != trim;
        if (gradeChanged) thumbnails.setColorFilter(EditorActivity.previewFilter(next.look()));
        project = next;
        trimming = trim;
        if (layout) {
            // Undo keeps source ranges, not bitmaps from every previous import.
            frames.keySet().removeIf(source -> !inUse(source));
            removeAllViews();
            for (int i = 0; i < next.clips().size(); i++) addView(new Strip(i));
            requestLayout();
        } else if (selection || gradeChanged) {
            for (int i = 0; i < getChildCount(); i++) {
                View child = getChildAt(i);
                child.setSelected(i == next.selected());
                child.invalidate();
            }
        }
        invalidate();
    }

    private int x(long ms) { return Math.round(getWidth() * (float) ms / project.duration()); }
    private long ms(float px) { return Math.round(project.duration() * (double) px / getWidth()); }

    @Override protected void onLayout(boolean changed, int l, int t, int r, int b) {
        for (int i = 0; i < getChildCount(); i++) {
            getChildAt(i).layout(x(project.start(i)), Math.round(dp * 28),
                    x(project.start(i + 1)), getHeight() - Math.round(9 * dp));
        }
    }

    @Override protected void onDraw(Canvas canvas) {
        if (project == null) return;
        paint.setColor(0xff9fa4ad);
        paint.setStrokeWidth(dp);
        for (int i = 0; i <= 20; i++) {
            float x = i / 20f * getWidth();
            if (i % 5 == 0) {
                paint.setTextAlign(i == 0 ? Paint.Align.LEFT : i == 20 ? Paint.Align.RIGHT : Paint.Align.CENTER);
                double seconds = project.duration() * (double) i / (20000 * project.speed());
                String label = String.format(Locale.ROOT, "%.1fs", seconds).replace(".0s", "s");
                canvas.drawText(label, x, dp * 13, paint);
            } else {
                canvas.drawCircle(x, 10 * dp, .8f * dp, paint);
            }
        }
    }

    float playheadX() {
        float x = x(project.cursor());
        if (handle != 0) {
            x = x(project.start(project.selected() + (handle < 0 ? 0 : 1))) + offset;
        }
        return Math.max(dp, Math.min(getWidth() - dp, x));
    }

    @Override protected void dispatchDraw(Canvas canvas) {
        super.dispatchDraw(canvas);
        if (project == null) return;
        float x = playheadX();
        paint.setColor(0x55000000);
        canvas.drawRoundRect(x - 2 * dp, 22 * dp, x + 2 * dp, getHeight(), dp, dp, paint);
        paint.setColor(handle == 0 ? 0xffffffff : EditorActivity.LIME);
        canvas.drawRoundRect(x - dp, 20 * dp, x + dp, getHeight(), dp, dp, paint);
        canvas.drawRoundRect(x - 4 * dp, 20 * dp, x + 4 * dp, 25 * dp, 2 * dp, 2 * dp, paint);
    }

    @Override public boolean onInterceptTouchEvent(MotionEvent event) { return true; }

    @Override public boolean onTouchEvent(MotionEvent event) {
        if (project == null) return false;
        float x = event.getX();
        switch (event.getActionMasked()) {
            case MotionEvent.ACTION_DOWN -> {
                getParent().requestDisallowInterceptTouchEvent(true);
                down = x;
                if (trimming && event.getY() > dp * 26) {
                    View clip = getChildAt(project.selected());
                    if (Math.abs(x - clip.getLeft()) < 15 * dp) handle = -1;
                    else if (Math.abs(x - clip.getRight()) < 15 * dp) handle = 1;
                }
                if (handle == 0) listener.scrub(ms(x));
            }
            case MotionEvent.ACTION_MOVE -> {
                if (handle == 0) listener.scrub(ms(x));
                else offset = x - down;
            }
            case MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                if (event.getActionMasked() == MotionEvent.ACTION_UP) {
                    if (handle == 0) listener.scrub(ms(x));
                    else listener.trim(handle < 0, ms(x - down));
                    performClick();
                }
                handle = 0;
                offset = 0;
                getParent().requestDisallowInterceptTouchEvent(false);
            }
        }
        invalidate();
        return true;
    }

    @Override public boolean performClick() { super.performClick(); return true; }

    private final class Strip extends View {
        private final int index;

        Strip(int index) {
            super(Timeline.this.getContext());
            this.index = index;
            setId(getResources().getIdentifier("clip_" + index, "id", getContext().getPackageName()));
            setSelected(index == project.selected());
            setContentDescription("Clip " + (index + 1) + ", " + project.clips().get(index).source().name());
            setOnClickListener(v -> listener.scrub(project.start(index) + project.clips().get(index).length() / 2));
        }

        @Override protected void onDraw(Canvas canvas) {
            Project.Clip clip = project.clips().get(index);
            float w = getWidth(), h = getHeight(), radius = 7 * dp;
            float line = isSelected() ? 2 * dp : dp;
            RectF rect = new RectF(line / 2, line / 2, w - line / 2, h - line / 2);
            Path path = new Path();
            path.addRoundRect(rect, radius, radius, Path.Direction.CW);
            canvas.save();
            canvas.clipPath(path);
            canvas.drawColor(0xff30353c);
            Bitmap[] images = frames.get(clip.source());
            if (images != null) {
                thumbnails.setAlpha(isSelected() ? 255 : 153);
                int count = Math.max(1, Math.round(w / (55 * dp)));
                float width = w / count;
                for (int i = 0; i < count; i++) {
                    double at = clip.in() + clip.length() * (i + .5) / count;
                    Bitmap b = images[(int) (at * images.length / clip.source().duration())];
                    if (b == null) continue;
                    float scale = Math.min(b.getWidth() / width, b.getHeight() / h);
                    int dx = (int) ((b.getWidth() - width * scale) / 2);
                    int dy = (int) ((b.getHeight() - h * scale) / 2);
                    canvas.drawBitmap(b, new Rect(dx, dy, b.getWidth() - dx, b.getHeight() - dy),
                            new RectF(width * i, 0, width * (i + 1) + 1, h), thumbnails);
                }
            }
            if (trimming && isSelected()) {
                for (float edge : new float[]{0, w - 11 * dp}) {
                    paint.setColor(EditorActivity.LIME);
                    canvas.drawRect(edge, 0, edge + 11 * dp, h, paint);
                    paint.setColor(0xff262b1b);
                    canvas.drawRoundRect(edge + 4.5f * dp, h * .35f, edge + 6.5f * dp, h * .65f, dp, dp, paint);
                }
            }
            canvas.restore();
            paint.setColor(isSelected() ? EditorActivity.LIME : 0xff32373b);
            paint.setStyle(Paint.Style.STROKE);
            paint.setStrokeWidth(line);
            canvas.drawPath(path, paint);
            paint.setStyle(Paint.Style.FILL);
        }
    }
}
