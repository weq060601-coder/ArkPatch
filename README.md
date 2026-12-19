# ArkPatch · Steam 通用原地更新器

**独立测试分支 test/universal-updater · v3.0.0-preview.4**

从 Steam 游戏库选择已安装游戏，计算差量，复用现有文件内的旧数据块，通过本机 Steam 下载缺少的块。确认后执行原地更新，回读校验完成后才提交该游戏的安装记录。

> 实验性测试版会直接修改游戏及安装记录。先在可恢复的测试环境验证。已开始写入时，保持 Steam 关闭，用原版本完成恢复。原地写入中断可能需要重新下载。请先独立备份重要数据。

![通用更新器界面，红色沙漠示例使用合成数据](v2/src/preview.png)

[下载通用版 Windows x64 便携包](https://github.com/weq060601-coder/ArkPatch/releases/download/v3.0.0-preview.4/ArkPatch-v3.0.0-preview.4-win-x64.zip) · [预发布说明及校验文件](https://github.com/weq060601-coder/ArkPatch/releases/tag/v3.0.0-preview.4)

## 预览 4 旧版校验和 Steam 退出

旧版校验失败时，请先看提示中的文件名。保持游戏关闭和 Steam 更新暂停，核对或还原同一旧版本的原文件，再点「复查该文件」。复查只读取这一个游戏文件，发现异常数据块会显示起始字节。程序保留补丁缓存和恢复材料，单文件复查通过后，点「继续更新」仍会完整校验旧版。

没有同版原文件时，先独立备份存档和自定义文件。确认没有未完成写入后，可用 Steam 验证游戏文件完整性。Steam 可能直接启动更新并占用额外空间。请勿删除大型资源文件、篡改安装记录或跳过校验。

进入「退出 Steam」后，请在 Steam 中确认退出并保持更新器开启。检测到客户端已关闭会自动继续。等待时可安全暂停，超过 15 分钟仍未关闭会在写入前暂停。上次已下载完整补丁且清单仍可用时，可保持 Steam 关闭点「继续更新」。若提示缺块，再登录 Steam 并保持游戏更新暂停。

点「导出诊断」可以保存故障类型、符合格式要求的文件名及已定位的异常块偏移。报告不含个人目录或完整日志。

## 使用和限制

Preview 3 已同步方舟版 v2.1.2 的两项兼容性修复。Steam 公开分支允许缺少 BetaKey、空值或 public。支持可验证的本地目录联接和别名，保留原游戏库的安装记录位置。无法确认目录指向或检测到游戏内文件重定向时停止。

参见[使用说明](使用说明.txt)。仅适用于独立本地目录、公开分支、更新已暂停且尚未写入或下载、新旧内容清单完备的游戏。按 App ID 分离恢复记录和下载缓存。重叠目录、非通用运行库的跨游戏共享内容包、需要新增或移除整个内容包的更新不在支持范围内。测试版没有为每款游戏识别存档位置。

启动时及空闲时约每分钟扫描本地 Steam 库。按更新状态排序，优先显示 Steam 预计暂存量超过游戏盘可用空间的游戏。这个值只作筛选，实际所需空间请查看计算结果。刷新时保留仍在列表中的当前选择，有未完成的写入时优先恢复。程序不会从第三方网站获取补丁或代替 Steam 指定目标版本。

《红色沙漠》和《Squad》的模拟测试覆盖二进制清单解析、旧块复用、模拟 Steam 请求、三种文件变更、中断续写、版本提交和回滚。红色沙漠测试还核对了仅选择本机已安装的本体和语言包，跳过未安装的内容包。两款游戏都尚未通过真实在线更新验证。

## 开发与验证

在 Windows x64 和 .NET Framework 4.8 环境中运行 PowerShell 脚本 ./package.ps1。脚本编译 WPF 界面，校验 Python 嵌入包，解压 ZIP 后运行独立启动检查、旧版回归测试和多游戏离线测试。成品位于 dist。使用 Python 3.13 也可单独运行以下命令。

~~~powershell
python -B -X utf8 v2/test_universal.py
python -B -X utf8 v2/test_offline.py
python -B -X utf8 v2/test_v2.py
python -B -X utf8 v2/test_version_index.py
python -B -X utf8 v2/test_compatibility.py
python -B -X utf8 v2/test_incidents.py
~~~

## 致谢与授权

感谢 **[Swintec](https://github.com/Swintec)** 的 [steam-inplace-patcher](https://github.com/Swintec/steam-inplace-patcher) 分享原地更新大型 Steam 游戏的思路。该项目启发了 ArkPatch 的数据块复用和写入顺序设计。ArkPatch 使用 Python 和 C# / WPF 实现，下载由本机 Steam 客户端完成。

Inspired by [Swintec/steam-inplace-patcher](https://github.com/Swintec/steam-inplace-patcher). Thank you for sharing the original approach to patching large game files in place.

原项目的 [package.json](https://github.com/Swintec/steam-inplace-patcher/blob/main/package.json) 标注了 [ISC](https://opensource.org/license/isc) 许可。ArkPatch 暂未为自己的代码授予额外许可。

ArkPatch is an independent community project. It is unaffiliated with Valve, Studio Wildcard, or Swintec.
