package dev.simharbor.cutleaf;

import android.graphics.RenderEffect;
import android.graphics.RuntimeShader;

import androidx.annotation.RequiresApi;
import androidx.media3.effect.GlEffect;
import androidx.media3.effect.RgbMatrix;
import androidx.media3.effect.SingleColorLut;

/** Match the Core Image Mono grade: decode video RGB, grade in linear light, encode sRGB. */
final class Mono {
    private Mono() {}

    static GlEffect effect(float[] matrix, RgbMatrix hdrMatrix) {
        // Media3 1.8's default SDR working space passes encoded RGB to effects.
        // Each GL program owns its own LUT texture, including across clip changes.
        return (context, hdr) -> hdr ? hdrMatrix.toGlShaderProgram(context, true)
                : SingleColorLut.createFromCube(cube(matrix)).toGlShaderProgram(context, false);
    }

    // 33 samples per channel includes exact endpoints and midpoint. Media3
    // interpolates between these samples on the GPU, with no per-frame CPU work.
    static int[][][] cube(float[] m) {
        int n = 33;
        double[] linear = new double[n];
        for (int i = 0; i < n; i++) linear[i] = Math.pow((double) i / (n - 1), 1 / .51);
        int[][][] rgb = new int[n][n][n];
        for (int r = 0; r < n; r++) {
            for (int g = 0; g < n; g++) {
                for (int b = 0; b < n; b++) {
                    double y = linear[r] * m[0] + linear[g] * m[4] + linear[b] * m[8] + m[12];
                    y = Math.max(0, Math.min(1, y));
                    double gray = y <= .0031308 ? 12.92 * y : 1.055 * Math.pow(y, 1 / 2.4) - .055;
                    rgb[r][g][b] = 0xff000000 | (int) Math.round(gray * 255) * 0x010101;
                }
            }
        }
        return rgb;
    }

    // TextureView must also update while paused, without another decoded frame.
    @RequiresApi(33)
    static RenderEffect preview(float[] m) {
        RuntimeShader shader = new RuntimeShader("""
                uniform shader video;
                uniform float4 row;
                half4 main(float2 p) {
                    half4 color = video.eval(p);
                    float3 rgb = pow(max(float3(color.rgb), float3(0)), float3(1.0 / 0.51));
                    float y = clamp(dot(row.xyz, rgb) + row.w, 0.0, 1.0);
                    float gray = y <= 0.0031308 ? 12.92 * y : 1.055 * pow(y, 1.0 / 2.4) - 0.055;
                    return half4(half3(gray), color.a);
                }
                """);
        shader.setFloatUniform("row", m[0], m[4], m[8], m[12]);
        return RenderEffect.createRuntimeShaderEffect(shader, "video");
    }
}
