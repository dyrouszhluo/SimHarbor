package dev.simharbor.cutleaf;

import android.graphics.RenderEffect;
import android.graphics.RuntimeShader;

import androidx.annotation.RequiresApi;
import androidx.media3.effect.GlEffect;
import androidx.media3.effect.RgbMatrix;
import androidx.media3.effect.SingleColorLut;

/** Core Image and the NV12 renderer both apply the look in linear light. */
final class SdrGrade {
    private SdrGrade() {}

    static GlEffect effect(float[] matrix, RgbMatrix hdrMatrix) {
        // Media3 1.8's default SDR working space passes encoded RGB to effects.
        // Each GL program owns its own LUT texture, including across clip changes.
        return (context, hdr) -> hdr ? hdrMatrix.toGlShaderProgram(context, true)
                : SingleColorLut.createFromCube(cube(matrix)).toGlShaderProgram(context, false);
    }

    private static int code(float[] m, int row, double r, double g, double b) {
        double x = r * m[row] + g * m[row + 4] + b * m[row + 8] + m[row + 12];
        x = Math.min(1, Math.max(0, x));
        double srgb = x <= .0031308 ? 12.92 * x : 1.055 * Math.pow(x, 1 / 2.4) - .055;
        return (int) Math.round(srgb * 255);
    }

    static float[] directMatrix(float[] rgba) {
        float[] colors = new float[20];
        for (int row = 0; row < 3; row++) {
            for (int col = 0; col < 3; col++) colors[row * 5 + col] = rgba[col * 4 + row];
            colors[row * 5 + 4] = rgba[12 + row] * 255;
        }
        colors[18] = 1;
        return colors;
    }

    // ColorMatrix has no transfer functions. Fit its three rows against the SDR
    // reference on a 5³ grid once per look, never per pixel or video frame.
    static float[] previewMatrix(Project.Look look) {
        float[] m = look.matrix();
        float[] colors = directMatrix(m);
        if (look.equals(Project.Look.DEFAULT)) return colors;
        double[] linear = new double[5];
        for (int i = 0; i < 5; i++) linear[i] = Math.pow(i / 4.0, 1 / .51);
        int[] target = new int[125];
        for (int row = 0; row < 3; row++) {
            int index = 0;
            for (double r : linear) for (double g : linear) for (double b : linear) {
                target[index++] = code(m, row, r, g, b);
            }
            int base = row * 5;
            double r = colors[base], g = colors[base + 1], b = colors[base + 2];
            // Anchor lifted blacks exactly. Negative bias may shift the clipping point.
            double bias = Math.min(0, colors[base + 4]) + target[0];
            for (int pass = 0; pass < 24; pass++) {
                double dr = 0, dg = 0, db = 0, offset = 0;
                for (int i = 0; i < target.length; i++) {
                    double x = i / 25 / 4.0, y = i / 5 % 5 / 4.0, z = i % 5 / 4.0;
                    double value = (x * r + y * g + z * b) * 255 + bias;
                    int goal = target[i];
                    if ((goal == 0 && value <= 0) || (goal == 255 && value >= 255)) continue;
                    double error = goal - value;
                    dr += x * error;
                    dg += y * error;
                    db += z * error;
                    offset += error;
                }
                // Gradient step for mean squared error. Keep independent channels independent.
                double step = .8 / target.length;
                if (colors[base] != 0) r += dr * step / 255;
                if (colors[base + 1] != 0) g += dg * step / 255;
                if (colors[base + 2] != 0) b += db * step / 255;
                if (colors[base + 4] < 0) bias = Math.min(0, bias + offset * step);
            }
            colors[base] = (float) r;
            colors[base + 1] = (float) g;
            colors[base + 2] = (float) b;
            colors[base + 4] = (float) bias;
        }
        return colors;
    }

    // 33 samples per channel include exact endpoints and the midpoint. Media3
    // interpolates between these samples on the GPU, with no per-frame CPU work.
    static int[][][] cube(float[] m) {
        int n = 33;
        double[] linear = new double[n];
        for (int i = 0; i < n; i++) linear[i] = Math.pow((double) i / (n - 1), 1 / .51);
        int[][][] rgb = new int[n][n][n];
        for (int r = 0; r < n; r++) {
            for (int g = 0; g < n; g++) {
                for (int b = 0; b < n; b++) {
                    rgb[r][g][b] = 0xff000000
                            | code(m, 0, linear[r], linear[g], linear[b]) << 16
                            | code(m, 1, linear[r], linear[g], linear[b]) << 8
                            | code(m, 2, linear[r], linear[g], linear[b]);
                }
            }
        }
        return rgb;
    }

    // TextureView must update while paused, without another decoded frame.
    @RequiresApi(33)
    static RenderEffect preview(float[] m) {
        RuntimeShader shader = new RuntimeShader("""
                uniform shader video;
                uniform float4 red;
                uniform float4 green;
                uniform float4 blue;
                float encodeChannel(float x) {
                    x = clamp(x, 0.0, 1.0);
                    return x <= 0.0031308 ? 12.92 * x : 1.055 * pow(x, 1.0 / 2.4) - 0.055;
                }
                half4 main(float2 p) {
                    half4 color = video.eval(p);
                    float3 rgb = pow(max(float3(color.rgb), float3(0)), float3(1.0 / 0.51));
                    float4 pixel = float4(rgb, 1.0);
                    return half4(encodeChannel(dot(red, pixel)), encodeChannel(dot(green, pixel)),
                                 encodeChannel(dot(blue, pixel)), color.a);
                }
                """);
        shader.setFloatUniform("red", m[0], m[4], m[8], m[12]);
        shader.setFloatUniform("green", m[1], m[5], m[9], m[13]);
        shader.setFloatUniform("blue", m[2], m[6], m[10], m[14]);
        return RenderEffect.createRuntimeShaderEffect(shader, "video");
    }
}
