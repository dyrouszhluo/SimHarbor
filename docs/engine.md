# 选择和停用本机容器引擎

[独立工作区](standalone.md)的每套安装用 `SIMHARBOR_CLOUD_HOME` 保存私有配置，默认目录为 `~/.simharbor-cloud`。部署首次连通后，`engine.json` 记录引擎类型、Docker 守护进程 ID 和适用的 Lima 根目录。移动源码后仍使用同一配置目录。不要把配置文件复制到另一台机器来迁移数据，跨主机迁移请用[备份和恢复](cloud.md#7-换一套-docker-部署后继续开发)。

## 新建安装

Linux 默认使用本机 Docker。Mac 默认在当前安装的配置目录下创建专用 Lima 虚拟机。两类引擎都需要预先准备好镜像才能断网重启。首次使用 Lima 还需下载工具、虚拟机镜像和系统依赖。

若 Mac 上已安装 Docker，可在首次启动前执行以下命令。

```sh
export SIMHARBOR_CLOUD_ENGINE=docker
./scripts/sandbox up
```

系统 Docker 支持本机 Unix socket。选择顺序为 `DOCKER_CONTEXT`、`DOCKER_HOST`、Docker 当前上下文。SSH 和 TCP 端点会被拒绝。后续管理请使用相同的 Docker 守护进程，即使 socket 路径不变，重新创建的守护进程也可能有不同的 ID。

如需复用已有的 Lima 虚拟机，请在首次启动前显式指定包含 `lima/` 的短路径，例如已有的 TouchRig 实验室。

```sh
export SIMHARBOR_ENGINE_HOME="$HOME/.simharbor-touchrig"
./scripts/sandbox up
```

未指定共享目录的新安装不会自动借用其他实验室的虚拟机。升级旧安装时，如果已有 `owner.json`、尚未记录引擎且未指定根目录，程序会按旧顺序查找当前配置目录、`~/.simharbor-touchrig` 和 `~/.simharbor`。首次绑定前还要核对部署数据卷的归属。找不到卷时，请显式指定原来的 Lima 根目录或 Docker 上下文后再试。

## 关停和恢复

首次配置从 `engine.json` 中的 `pendingVolume` 过渡到已绑定的 `cluster`。中途下载或构建失败时，可以使用原配置重试。对于已有工作区，`DATA_VOLUME_MISSING` 表示原数据卷无法找到，`OWNER_MISMATCH` 表示本地所有者配置丢失或不匹配。请确认 Docker 引擎、数据卷和原 `owner.json`。找不到原数据时，用新的私有目录从备份恢复。不要删除引擎记录来绕过检查。若旧版首次启动在建立任何数据卷前就失败，可改用全新配置目录。

`./scripts/sandbox down` 只连接已运行的引擎，移除本次部署的容器和网络，保留数据卷。它不会创建或启动虚拟机，也不会下载工具。引擎不可用时，先恢复原来的引擎，再执行关停。如果遇到 `ENGINE_MISMATCH`，核对所选上下文、引擎目录及守护进程 ID。在新引擎上使用备份时请选择新的私有配置目录。

只有在确认没有其他实验室和任务使用同一虚拟机时，才单独停止 Lima。以下命令适用于默认的独立安装。使用共享虚拟机时，将第一行替换为原来的引擎根目录。

```sh
export SIMHARBOR_ENGINE_HOME="${SIMHARBOR_CLOUD_HOME:-$HOME/.simharbor-cloud}"
./scripts/isolated status
./scripts/isolated stop
```

新安装将下载的工具保存在引擎根目录的 `engine-tools/`。若原源码目录已有完整的 `.tools/engine/` 工具缓存，仍可复用。依赖旧缓存的安装要在移动源码前保留该缓存，或者在新目录中联网运行一次 `up`。同一台 Mac 上多套独立安装还需要不同的回环端口。
