package dev.simharbor.cutleaf;

import org.junit.Test;

import static org.junit.Assert.assertEquals;

public class MonoTest {
    @Test public void gradesLinearLightBeforeEncodingGray() {
        int[][][] cube = Mono.cube(new Project.Look(Project.Filter.Mono, 10, 0, 0).matrix());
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
}
