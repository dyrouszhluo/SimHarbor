# 本地 StoreKit 2 验收

[Storefront](../examples/Storefront/) 使用 Xcode 的 [SKTestSession](https://developer.apple.com/documentation/storekittest/sktestsession) 和一份本地 [Products.storekit](../examples/Storefront/Products.storekit)。适合在开发中确认一次性购买能解锁权益、退款会撤销权益，以及被拒绝的交易不会解锁。无需 Apple 账户、沙盒测试员、开发团队或分发证书。

## 一条命令验证

在安装完整 Xcode、iOS 17+ Simulator 运行时和 rsync 的受信任 Mac 上，从仓库根目录运行。

```sh
./scripts/storekit-test
```

脚本会新建临时 `SIMHARBOR_HOME`，复制示例，启动专用模拟器，用 Xcode 在模拟器上运行串行 XCTest。可用 `--device` 和 `--runtime` 指定本机已有的型号与系统版本。初次启动与编译可能需要几分钟。模拟器构建仅使用本机 ad hoc 签名，工程明确指定模拟器平台和空开发团队。脚本不会使用现有实例、部署用户工程或访问 App Store Connect。

终端输出 `folder` 指向本地证据目录。成功时退出码为 0，`report.json` 中的 `passed` 和 `removed` 均为 true。脚本核对测试目标设备、六个用例的完整名称、通过数、失败数与跳过数，并从测试附件提取应用截图。报告保留商品 ID 和价格。截图会显示本地商品名、描述和价格，请用虚构的公开测试数据。

| XCTest 用例 | 必须观察到的结果 |
| --- | --- |
| testCatalog | StoreKit 查到指定的非消耗品，价格、编号符合配置，初始没有有效权益 |
| testPurchaseAndRestore | `Product.purchase()` 返回通过验证的 Xcode 交易。新的内存模型能从 `Transaction.currentEntitlements` 恢复同一权益，交易总数仍为 1 |
| testRefundRevokesAccess | 测试会话退款。最新已验证交易带有撤销日期，重新读取权益后锁定 |
| testPurchaseFailure | 模拟 `purchaseNotAllowed`，应用处理失败，重新读取时没有有效权益 |
| testAskToBuyApproval | 等待审批时保持锁定。测试批准后，`Transaction.updates` 收到已验证的交易并授予权益 |
| testAskToBuyDeclined | 拒绝待审批交易，待处理状态消失，应用不解锁 |

`purchase.png`、`refund.png`、`failure.png` 和 `pending.png` 来自测试宿主的实际应用窗口。脚本关闭了系统购买对话框，因此这些图片展示应用业务状态。每个用例都重置测试会话和交易记录。测试结束后删除临时模拟器，保留经过筛选的本地结果和独立工程。若进程被强行终止或报告有 `cleanupError`，确认 `folder` 是本次脚本输出的路径后执行以下命令。

```sh
SIMHARBOR_HOME="$folder/home" ./harbor status storefront
SIMHARBOR_HOME="$folder/home" ./harbor rm storefront
```

## 换一份本地商品配置

```sh
./scripts/storekit-test --config examples/Storefront/Products.storekit --validate-only
./scripts/storekit-test --config examples/Storefront/Products.storekit --product dev.simharbor.Storefront.atlas
```

`--validate-only` 只检查输入能否用于这个示例，不启动设备，也不表示交易已通过。可替换成自己的本地 `.storekit` 文件。脚本从中选择一件 `type: NonConsumable` 商品，导入商品 ID、正数价格字符串和一份 `en_US` 商品名与描述，使用示例的美国测试店面。含多件非消耗品时必须用 `--product` 明确选择。限制包括文件最大 1 MiB、商品 ID 最长 100 字符、美元价格最多两位小数。输入文件保持原样，不导入团队、联网同步、订阅、促销和其他账户设置。

[应用逻辑](../examples/Storefront/Sources/Storefront.swift) 只接受匹配商品的已验证 `.xcode` 交易。普通启动只展示待测界面，只有[宿主测试](../examples/Storefront/Tests/StorefrontTests.swift) 在成功创建本地会话后才会发起 StoreKit 操作。需要完整 Xcode 日志或 `.xcresult` 时，可以在独立数据根手动运行示例并在移除实例前查看 `resultBundle`。

```sh
export SIMHARBOR_HOME="$(mktemp -d)"
./harbor up store --project examples/Storefront
./harbor test store
./harbor rm store
```

[Limrun 内购文档](https://docs.limrun.com/ios/in-app-purchases) 另提供向云端实例的应用动态注册、发现或清除商品配置的 SDK 接口。本例只在随附测试宿主内启动本地会话，不对任意已安装应用注入配置，不发起真实支付，不访问账户，也不测试跨设备同步、生产验签、订阅续费或服务器通知。恢复用例重新读取本地有效权益，未调用可能触发登录的 `AppStore.sync()`。

## 本地 iOS 路线与应用信息

以下命令用于自己管理的开发实例。请将 `demo` 换为实例名，并使用虚构坐标。它们也可单独使用，无需启动 StoreKit 测试。

```sh
./harbor route demo --point 37.780 -122.410 --point 37.781 -122.409 --point 37.782 -122.408 --speed 5 --interval 1
./harbor route demo --stop
./harbor appinfo demo
```

- `device.route` 使用 `waypoints` 数组。每个点为 `{"latitude":37.780,"longitude":-122.410}`。支持 2–100 点，速度 `speed` 为 0.1–500 米/秒，默认 20。更新间隔 `interval` 为 0.2–60 秒，默认 1。坐标通过标准输入传给 simctl。回执不返回坐标。命令行历史、冻结场景输入和应用截图仍可能包含位置。
- `device.routeStop` 使用空参数，停止模拟路线并清除当前设备的位置覆盖。启动成功仅代表模拟器接受路线，应用自身仍需位置授权。验证行为时应检查应用展示的状态。
- `app.info` 从已安装应用读取标识、名称、应用类型和可获得的版本号。应用未公布的字段会省略。不能指定其他 bundle，不返回容器路径、组信息或签名权限。
