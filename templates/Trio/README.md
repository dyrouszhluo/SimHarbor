# __APP__

三端应用共用 `shared/` 下的页面、样式、逻辑和字体。可以直接在浏览器打开 `shared/index.html` 预览。浏览器的存储与各设备相互独立。

修改共享文件后，在 SimHarbor 根目录执行以下命令。将路径换成这个项目所在的目录。

```sh
./harbor trio sync ../__APP__
./harbor trio check ../__APP__
./harbor trio build ../__APP__
```

`sync` 将 CSS、JavaScript 和字体嵌入同一个离线 HTML，分发给三个原生外壳。保留入口中的样式链接、脚本标签以及字体引用形式，其他媒体请使用内联数据。不要直接修改生成的 HTML。若对原生外壳有修改，可以分别用 Xcode、Gradle、DevEco 编译。开启编译前请检查受信任的工程配置。

iOS 使用 WKWebView，Android 使用 WebView，HarmonyOS 使用 ArkWeb。Web 运行时禁止外部导航，没有通向任意原生命令的接口。工程只处理本机的示例数据，不提供跨设备云同步。清理应用数据会删除记录。演示金额不应作为财务数据使用。

工程模板遵循 [MIT](LICENSE)，Manrope 字体遵循 [SIL Open Font License](shared/Manrope-LICENSE.txt)。
