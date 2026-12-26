import { webview } from '@kit.ArkWeb';

@Entry
@Component
struct Index {
  private controller: webview.WebviewController = new webview.WebviewController();

  build() {
    // The default ArkUI content area excludes the system bars and display cutout.
    Column() {
      Web({ src: $rawfile('web/index.html'), controller: this.controller })
        .id('web')
        .javaScriptAccess(true)
        .domStorageAccess(true)
        .fileAccess(false)
        .blockNetwork(true)
        .onLoadIntercept((event) => {
          if (!event) {
            return true;
          }
          const url = event.data.getRequestUrl();
          return !url.startsWith('resource://rawfile/web/');
        })
        .width('100%')
        .height('100%')
    }
    .width('100%')
    .height('100%')
  }
}
