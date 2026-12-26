package dev.simharbor.shell;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.graphics.Insets;
import android.os.Build;
import android.os.Bundle;
import android.view.WindowInsets;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

public final class MainActivity extends Activity {
    private static final String PAGE = "file:///android_asset/web/index.html";
    private WebView web;

    @Override
    @SuppressLint("SetJavaScriptEnabled")
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        web = new WebView(this);
        web.setBackgroundColor(0xfff7f7f2);
        WebSettings settings = web.getSettings();
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setBlockNetworkLoads(true);
        settings.setDomStorageEnabled(true);
        settings.setJavaScriptEnabled(true);
        settings.setTextZoom(100);
        web.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageFinished(WebView view, String url) {
                if (PAGE.equals(url)) reportViewport(view);
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                return !request.isForMainFrame() || !PAGE.equals(request.getUrl().toString());
            }
        });
        if (Build.VERSION.SDK_INT >= 30) {
            getWindow().setDecorFitsSystemWindows(false);
            web.setOnApplyWindowInsetsListener((view, insets) -> {
                Insets safe = insets.getInsets(WindowInsets.Type.systemBars()
                        | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                // Put the WebView between the system bars without reducing its content viewport twice.
                android.view.ViewGroup.MarginLayoutParams layout =
                        (android.view.ViewGroup.MarginLayoutParams) view.getLayoutParams();
                if (layout.leftMargin != safe.left || layout.topMargin != safe.top
                        || layout.rightMargin != safe.right || layout.bottomMargin != safe.bottom) {
                    layout.setMargins(safe.left, safe.top, safe.right, safe.bottom);
                    view.setLayoutParams(layout);
                }
                return WindowInsets.CONSUMED;
            });
        }
        web.addOnLayoutChangeListener((v, l, t, r, b, oldL, oldT, oldR, oldB) -> reportViewport(web));
        setContentView(web);
        web.loadUrl(PAGE);
    }

    // Chromium can round fractional dp to whole CSS pixels, accumulating drift
    // down the screen. Send the measured size only, with no JS-to-native bridge.
    private static void reportViewport(WebView view) {
        if (view == null || !PAGE.equals(view.getUrl()) || view.getWidth() == 0 || view.getHeight() == 0) return;
        double density = view.getResources().getDisplayMetrics().density;
        double width = view.getWidth() / density;
        double height = view.getHeight() / density;
        view.evaluateJavascript("window.dispatchEvent(new CustomEvent('simharbor-viewport',"
                + "{detail:{width:" + width + ",height:" + height + "}}))", null);
    }

    @Override
    protected void onDestroy() {
        ((android.view.ViewGroup) web.getParent()).removeView(web);
        web.destroy();
        super.onDestroy();
    }
}
