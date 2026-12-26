# 检查 iOS 应用文件

`./harbor files BOX` 默认只列出受管应用的 `Documents`。模拟器需已启动，应用需由 SimHarbor 安装。命令根据实例和已安装的 bundle ID 定位数据容器。没有选择其他应用、App Group、设备路径或钥匙串的参数。这些命令仅供本机 CLI 使用，不开放给 MCP、HTTP 或远程代理。

## 取出、写入和清理单个文件

示例中 `review` 是已有实例。先列目录，再把返回的 `entries[].path` 直接传给后续命令。输出的本地文件必须尚不存在。

```sh
./harbor files review
./harbor files review list tmp
./harbor files review list Library/Caches
./harbor files review get Documents/report.json ./report-copy.json
```

向应用提供测试输入时明确使用 `put`。应用需要自行读取该文件。写入不会触发系统导入流程。

```sh
./harbor files review put ./fixture.json Documents/fixture.json
./harbor files review list Documents
```

核对文件后，从之前的 `put` 或 `get` 结果中复制 `data.sha256`，将下方占位值替换为完整的 64 位十六进制摘要。删除仅作用于这一个文件。

```sh
./harbor files review remove Documents/fixture.json --sha256 '<SHA-256>'
```

- `get` 和 `put` 返回 `path`、`local`、`bundleId`、`bytes` 和 `sha256`。两者都用临时文件校验内容后排他发布。目标已存在时会报 `ALREADY_EXISTS`，请选新名称。
- 删除前先检查摘要，再把候选文件移到同目录的随机临时名称下，重新核对文件身份和摘要后才删除。若收到 `DIGEST_MISMATCH` 或 `FILE_CHANGED`，先检查应用是否仍在写入。若恢复原名时发生冲突，`FILE_REVIEW` 的 `error.recovery` 给出保留文件的同目录临时名称，请在本机检查容器，不要盲目重试。
- 应用和系统仍能修改缓存和临时目录。请等应用写完再操作。如需停写，可先正常停止应用并保持模拟器运行。

## 路径和限额

- 应用内仅允许 `Documents`、`tmp`、`Library/Caches` 及已有子目录。使用区分大小写的相对路径，不接受绝对路径、空组件、反斜杠、隐藏项、控制字符、`.`、`..` 或 TouchRig 调试信箱。路径最多 12 个组件、1,024 字节。
- 每次 `list` 只看一层，最多检查 256 项。超限时 `truncated` 为真。隐藏项、链接和特殊文件不会出现在列表中。不能创建、下载或递归删除目录。
- 传输和删除仅支持至多 32 MiB 的普通单链接文件。两端均拒绝符号链接，包括父目录。主机端请选择用户主目录或临时目录下的普通文件，避开隐藏项、主目录的 Library、CoreSimulator 和 SimHarbor 数据目录。在 macOS 上使用物理路径，例如 `/private/tmp/example.json`。
- 大型导出仍可使用原有的 `./harbor pull BOX --file NAME --output DEST`，仅限 Documents 顶层，受原命令的限制。

操作设计参考 Limrun 公开的 [ls](https://docs.limrun.com/reference/cli/ios/ls)、[pull-file](https://docs.limrun.com/reference/cli/ios/pull-file)、[push-file](https://docs.limrun.com/reference/cli/ios/push-file) 和 [delete-file](https://docs.limrun.com/reference/cli/ios/delete-file)。本地版本始终绑定指定的 SimHarbor 实例和单个应用。
