# ArkPatch · Steam 通用原地更新器

**独立测试分支 test/universal-updater · v3.0.0-preview.3**

从 Steam 游戏库选择已安装游戏，计算差量，复用现有文件内的旧数据块，通过本机 Steam 下载缺少的块。确认后执行原地更新，回读校验完成后才提交该游戏的安装记录。

> 实验性测试版会直接修改游戏及安装记录。先在可恢复的测试环境验证。不要接手旧版进行中的任务。原地写入中断可能需要重新下载。请先独立备份重要数据。

![通用更新器界面，红色沙漠示例使用合成数据](v2/src/preview.png)

[下载通用版 Windows x64 便携包](https://github.com/weq060601-coder/ArkPatch/releases/download/v3.0.0-preview.3/ArkPatch-v3.0.0-preview.3-win-x64.zip) · [预发布说明及校验文件](https://github.com/weq060601-coder/ArkPatch/releases/tag/v3.0.0-preview.3)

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
~~~

## 致谢与授权

感谢 **[Swintec](https://github.com/Swintec)** 的 [steam-inplace-patcher](https://github.com/Swintec/steam-inplace-patcher) 分享原地更新大型 Steam 游戏的思路。该项目启发了 ArkPatch 的数据块复用和写入顺序设计。ArkPatch 使用 Python 和 C# / WPF 实现，下载由本机 Steam 客户端完成。

Inspired by [Swintec/steam-inplace-patcher](https://github.com/Swintec/steam-inplace-patcher). Thank you for sharing the original approach to patching large game files in place.

原项目的 [package.json](https://github.com/Swintec/steam-inplace-patcher/blob/main/package.json) 标注了 [ISC](https://opensource.org/license/isc) 许可。ArkPatch 暂未为自己的代码授予额外许可。

ArkPatch is an independent community project. It is unaffiliated with Valve, Studio Wildcard, or Swintec.
