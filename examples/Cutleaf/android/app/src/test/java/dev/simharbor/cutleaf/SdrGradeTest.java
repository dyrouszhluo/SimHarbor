package dev.simharbor.cutleaf;

import org.junit.Test;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;

public class SdrGradeTest {
    @Test public void gradesLinearLightBeforeEncodingGray() {
        int[][][] cube = SdrGrade.cube(new Project.Look(Project.Filter.Mono, 10, 0, 0).matrix());
        int n = cube.length - 1;
        int mid = n / 2;
        // Full-range sRGB, including non-neutral colors that distinguish the order of operations.
        assertEquals(0xff898989, cube[n][0][0]);
        assertEquals(0xffefefef, cube[0][n][0]);
        assertEquals(0xff505050, cube[0][0][n]);
        assertEquals(0xff969696, cube[mid][mid][mid]);
        assertEquals(0xffbdbdbd, cube[n / 4][3 * n / 4][n / 8]);
        assertEquals(0xff000000, cube[0][0][0]);
        assertEquals(0xffffffff, cube[n][n][n]);
    }

    @Test public void amberUsesTheThreeLinearRowsWithSeparateGainsAndBias() {
        int[][][] cube = SdrGrade.cube(new Project.Look(Project.Filter.Amber, 10, -10, 20).matrix());
        int n = cube.length - 1;
        // s=.66, c=.92, bias=.0576, gains=(1.3,1,.7) before the output transfer.
        assertEquals(0xfff7635b, cube[n][0][0]);
        assertEquals(0xff9ff280, cube[0][n][0]);
        assertEquals(0xff5350bb, cube[0][0][n]);
        assertEquals(0xff444444, cube[0][0][0]);
        assertEquals(0xffa39382, cube[n / 2][n / 2][n / 2]);
        assertEquals(0xff91c16e, cube[n / 4][3 * n / 4][n / 8]);
        assertEquals(0xfffffcda, cube[n][n][n]);
    }

    private static int channel(float[] matrix, int row, double r, double g, double b) {
        int i = row * 5;
        double value = 255 * (matrix[i] * r + matrix[i + 1] * g + matrix[i + 2] * b) + matrix[i + 4];
        return (int) Math.round(Math.max(0, Math.min(255, value)));
    }

    @Test public void previewPreservesOriginalAndClipsDarkenedBlacks() {
        float[] original = SdrGrade.previewMatrix(Project.Look.DEFAULT);
        assertEquals(51, channel(original, 0, .2, .4, .8));
        assertEquals(102, channel(original, 1, .2, .4, .8));
        assertEquals(204, channel(original, 2, .2, .4, .8));
        assertEquals(1f, original[18], 0f);
        float[] dark = SdrGrade.previewMatrix(Project.Look.DEFAULT.adjust(0, -100));
        float[] bright = SdrGrade.previewMatrix(Project.Look.DEFAULT.adjust(0, 100));
        for (int row = 0; row < 3; row++) {
            assertEquals(0, channel(dark, row, .25, .25, .25));
            assertEquals(170, channel(bright, row, 0, 0, 0));
            assertEquals(255, channel(bright, row, 1, 1, 1));
        }
    }

    @Test public void previewApproximatesReferenceColorsAndImprovesOnDirectMatrix() {
        Project.Look mono = new Project.Look(Project.Filter.Mono, 10, 0, 0);
        float[] gray = SdrGrade.previewMatrix(mono);
        int level = channel(gray, 0, .25, .75, .125);
        assertEquals(189, level, 16);
        assertEquals(level, channel(gray, 1, .25, .75, .125));
        assertEquals(level, channel(gray, 2, .25, .75, .125));

        Project.Look amber = new Project.Look(Project.Filter.Amber, 10, -10, 20);
        float[] warm = SdrGrade.previewMatrix(amber);
        assertEquals(145, channel(warm, 0, .25, .75, .125), 10);
        assertEquals(193, channel(warm, 1, .25, .75, .125), 10);
        assertEquals(110, channel(warm, 2, .25, .75, .125), 10);
        for (Project.Look look : new Project.Look[]{mono, amber, Project.Look.DEFAULT.adjust(0, 100),
                new Project.Look(Project.Filter.Vivid, 0, 0, 0), new Project.Look(Project.Filter.Fade, 0, 0, 0)}) {
            int[][][] reference = SdrGrade.cube(look.matrix());
            int before = error(SdrGrade.directMatrix(look.matrix()), reference);
            int after = error(SdrGrade.previewMatrix(look), reference);
            assertTrue(look.toString(), after < before);
        }
    }

    // Include colors between the calibration samples, not just grid points.
    private static int error(float[] matrix, int[][][] reference) {
        int total = 0;
        for (int r = 0; r <= 8; r++) for (int g = 0; g <= 8; g++) for (int b = 0; b <= 8; b++) {
            int rgb = reference[4 * r][4 * g][4 * b];
            for (int row = 0; row < 3; row++) {
                int goal = (rgb >>> (16 - 8 * row)) & 255;
                total += Math.abs(goal - channel(matrix, row, r / 8.0, g / 8.0, b / 8.0));
            }
        }
        return total;
    }
}
