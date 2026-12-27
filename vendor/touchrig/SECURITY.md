# 安全策略

## 报告漏洞

请使用本仓库 GitHub 页面 **Security → Report a vulnerability**（private vulnerability reporting）私下提交。不要在公开 Issue、PR 或讨论中披露细节。

报告请包含版本（`apploop --version`）、复现步骤和影响。请用演示数据复现，去掉凭据、配对链接、本机路径和私人画面。

## 范围

优先处理：本机 HTTP 服务的回环、来源和令牌校验绕过；读取或写出项目与状态目录之外的文件；屏幕、日志或评论内容被当作指令执行；RuntimeKit 标记进入发布构建；安装器或插件钩子执行非预期代码。

TouchRig 会执行项目的构建脚本和 App 代码，打开不可信项目本身带来的执行不在漏洞范围内。

## 支持版本

只修复最新发布版本。
