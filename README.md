# ArkPatch · 方舟原地更新器

A Windows utility for applying eligible **ARK: Survival Ascended** updates in place. It reuses local game data and requests missing chunks through the signed-in Steam desktop client. The interface is in Simplified Chinese.

当《方舟：生存飞升》只下载一小部分补丁，却要求为巨大的资源文件留出整份临时空间时，ArkPatch 可以先算出哪些旧数据能复用，再按安全的读写顺序在原文件内完成更新。磁盘写入量仍可能远大于下载量。

> [!WARNING]
> **实验性预览版。** 程序会直接改写游戏文件和 Steam 安装记录。请先另存一份重要存档。恢复数据只覆盖本次更新需要的内容，断电、文件损坏或其他程序同时写入仍可能导致重新下载游戏。

![ArkPatch 中文界面，使用模拟版本号、备份计数和磁盘用量](v2/src/preview.png)

## 下载已发布的便携版

[下载方舟专版 v2.1.11 Windows x64 便携包](https://github.com/weq060601-coder/ArkPatch/releases/download/v2.1.11/ArkPatch-v2.1.11-win-x64.zip) · [发布说明与 SHA-256 校验文件](https://github.com/weq060601-coder/ArkPatch/releases/tag/v2.1.11) · [Steam 通用版 v3.0.0-preview.11](https://github.com/weq060601-coder/ArkPatch/releases/tag/v3.0.0-preview.11)

将整个 ZIP 解压到本地目录，双击 **ArkPatch.exe**。请保留同目录的 `runtime` 和 `v2` 文件夹。便携版内置 Python 3.13，使用 Windows 的 .NET Framework 4.8。GitHub 自动提供的 Source code 压缩包仅包含源码。

## v2.1.11 更新与恢复修复

- Steam 目标版本和公开版不一致时，保持更新暂停，等程序自动复查。每批下载前都会检查各盘余量，跨盘暂存会计入仍在等待的请求。
- 开始新写入前重新校验旧文件内容。恢复索引不可用时，接回原备份盘再检查。已开始写入或回滚的任务请先用原版本完成恢复。
- 回滚完成后可以更改工作目录。如果 Steam 已经完成同一更新，切换目录时会归档尚未开始写入的任务，保留恢复文件。

## v2.1.9 中断恢复与文件保护

- 同一 Windows 用户下，方舟版和通用版会互相检查未完成的写入和回滚。另一版的备份盘断开时会提示先恢复连接。
- 写入后的整文件校验失败时，继续任务会尝试用可信数据修复本次写坏的块，再校验整个文件。无法确认来源或修复期间出现额外改动时停止，保留恢复材料。
- 修复 Steam 临时文件重名导致提交失败的问题。回滚按本次记录恢复临时文件，避免取走旧任务的数据。
- 遇到旧文件和新版目录同名等不支持的布局，会在写入前停止。改进 Steam 暂存识别、下载重试和跨盘空间估算。
- 重试前核对已备份的存档，复用仍然有效的文件。缺失的备份会重新计入空间需求。

## v2.1.8 准备中断与下载重试

- 准备时中断再遇到清单变化，重新计算会另建任务，保留上一轮材料。已开始写入的任务仍须先恢复。
- 目标版本或任务目录改变后，可继续处理同一游戏、同一 Steam 目录中已记录文件标识的未完成块。兼容上一版按任务保存的请求记录。
- 单个块仍被 Steam 占用时，其他块继续下载。每轮重试都会重新检查空间，达到四轮上限后提示稍后继续。
- 替代块入库并校验后，核对隔离残片的文件标识、大小、时间和内容再回收。文件被替换、修改或缺少归属记录时会保留。仍被占用的残片会在后续下载时再尝试清理。
- Steam 和缓存分盘时，确认框会列出 Steam 盘临时预留量，并在跨盘复制校验成功后尝试回收本次产生的临时块。

## v2.1.7 中断恢复与按块重试

- 回滚中断时显示「继续回滚」，禁止清理缓存或开始其他更新。回滚结束后再次更新同一版本，会使用独立目录并保留原有备份。
- 文件写完、安装记录已提交但尚未保存完成标记时，重新核对任务、文件和 Steam 安装记录。允许 Steam 刷新最后游玩、最后更新和计划自动更新的时间。版本、分支、内容包或下载状态变化仍会拦截。
- Steam 退出后再次核对目标清单，版本号不变但清单号变化时，未写入的任务会要求重新计算方案，保留旧目录。中断后若同名文件被替换，停止写入。
- 记录本次下载请求。中断留下的坏块在确认未被占用后会另存为 .partial 文件，再重新请求。保留原有同名文件。旧版本没有记录的请求无法自动认领。
- 开始写入前核对恢复块。发现损坏时，先校验旧文件中的数据或已下载的修复块，再原子替换并回读验证。

## v2.1.6 同版本任务诊断

Steam 报空间不足，但 ArkPatch 显示同版本任务时，先保持游戏下载暂停。已安装、Steam 目标、公开版三者相同时，程序只核对已安装内容包的清单号和下载、暂存状态。清单号一致不能证明文件完整，也不能说明 Steam 的任务可以直接清除。

- 如果内容包清单号不同，请核对最近是否变更 DLC、语言或分支设置。
- 如果已有下载或暂存数据，请保留文件。请勿手改版本号、删除暂存目录或强制启动原地更新。
- 若已装清单号一致且没有未完成写入，可正常重启 Steam 后重新检查。仍未恢复时可导出诊断，报告附带预计和实际下载、暂存字节数及清单比对统计，不含账户或个人路径。

## v2.1.5 旧版按块修复和 Steam 退出

旧版文件大小正确但内容不符时，程序会先列出异常位置数量、缺少的块数、解压后的大小和额外备份空间。已停在「旧版文件有差异」的任务可以点「扫描修复」。扫描只读取本次更新涉及的游戏文件，不会请求 Steam 全盘验证。大文件仍需完整读取，扫描和回读期间请耐心等待。

确认「按块修复并继续更新」后，程序优先复用已校验的本地缓存和恢复块，再向已登录的 Steam 请求缺少的旧版块。正常更新的补丁仍需另行下载。修复前会备份待替换的原始字节，并核对替换后的旧版整文件摘要。退出 Steam 后，只在异常位置写入修复块，回读通过后继续原地更新。若提示「恢复写入」，请保持 Steam 关闭，用同一版本恢复。

汉化或手动修改也可能被识别为差异。确认会将这些位置还原为官方数据。请先独立保存重要修改。恢复目录的 pre-repair 子目录保存原字节和对应文件、偏移、长度及 SHA-256 对照表，不包含完整游戏。请勿将旧版字节直接覆盖到新版。

仅支持旧文件长度与清单一致且分块范围完整的情况。文件缺失、截断、已是目标版、版本变化或清单不可信时会停止。Steam 可能不再提供某些旧块，取不到时保留已校验缓存并在写入前停止。请勿删除大文件或手改安装记录。

进入「退出 Steam」后，请在 Steam 中确认退出并保持更新器开启。检测到客户端已关闭会自动继续。等待时可安全暂停，超过 15 分钟仍未关闭会在写入前暂停。上次已下载完整补丁且清单仍可用时，可保持 Steam 关闭点「继续更新」。若提示缺块，再登录 Steam 并保持游戏更新暂停。

点「导出诊断」可以保存故障类型、符合格式要求的文件名及已定位的异常块偏移。报告不含个人目录或完整日志。

## v2.1.2 路径和分支修复

支持可验证的本地目录联接和路径别名。游戏、Steam、缓存和备份按实际磁盘位置处理。游戏目录单独迁移后，安装记录仍从原 Steam 库读取。路径异常时，首页会指出需要检查的目录和原因。请勿在更新期间调整链接或移动目录。

Steam 安装记录中的空 BetaKey 和 public 现在按公开分支处理。检测到其他分支、记录冲突或目标版本与公开版不一致时会停止。诊断报告只记录分支类别和目录状态码，不包含实际路径或自定义分支名。

## v2.1.1 版本识别修复

支持 Steam 旧版单文件缓存（v41）和新版分片缓存（v42）。首页显示已安装、Steam 目标和本地缓存中的公开版。等待目标、版本缓存或内容清单同步时，每 15 秒自动复查一次。复查不会启动下载或写入游戏。

如果 Steam 目标和公开版持续不同，请确认使用公开分支，保持更新暂停，等 Steam 完成同步。若尚未进入写入阶段，可重启 Steam 后再检查。已开始下载或暂存的更新请交由 Steam 处理。反馈时可点 **导出诊断**，仅在本地生成包含版本、缓存类型和状态码的文本，不含个人路径、账号或日志。

## 适用范围

- Windows x64、Steam 桌面客户端、App ID `2399830` 的公开分支。需要已登录且具备游戏授权的账号。
- 游戏位于单个可识别的本地 Steam 库。工具会从注册表读取客户端目录，并检查 `libraryfolders.vdf`。不支持网络盘、失效链接或游戏内被重定向的待更新文件。
- Steam 已获取新旧内容清单，更新处于暂停状态，尚未下载或暂存此次更新的数据。
- v2.1.0 支持已安装内容包内的新增、修改和移除。多个内容包的变更路径冲突、清单缺失或旧文件校验失败时会停止。Steam 客户端命令和缓存格式变化也可能影响兼容性。

## 从源码运行

安装 Python 3.13 x64 到默认的用户目录或系统目录。构建需要 Windows 自带的 .NET Framework 4.x 编译器和 WPF。Python 端仅使用标准库。

在 PowerShell 中执行以下命令。

```powershell
git clone https://github.com/weq060601-coder/ArkPatch.git
Set-Location ArkPatch
.\v2\src\build.ps1
.\ArkPatch.exe
```

运行时保留仓库根目录中的 `v2` 文件夹和 [使用说明](使用说明.txt)。程序打开后只检查本机记录。首页的公开版版本号来自 Steam 本地缓存，可能落后于服务器。

## 更新流程

**v2.1.0** 在确认窗口分别列出新增、修改和移除的文件数。新增文件在同目录写入临时文件，校验通过后再改名，遇到同名文件会停止。移除前先备份数据块并核对旧文件。出现中断时请保留临时文件、缓存和恢复材料。空目录会保留。

**v2.0.1** 修复了分批下载和重试时 Steam 反复切到前台的问题。下载期间可以将 Steam 最小化到托盘，继续使用其他窗口。

1. 在 Steam 里等待版本信息更新，暂停《方舟》的下载。保存进度，退出所有游戏，让 Steam 保持登录。
2. 点击 **计算更新方案**。核对版本、下载量、写入量和分盘空间。若几项用途共用一盘，程序会合并计算空间需求。
3. 确认后，程序备份存档和配置，对比新旧清单，通过已登录的 Steam 请求缺少的数据块。程序不要求输入登录凭据。
4. 下载和旧版校验完成后，程序请求 Steam 正常退出。写入和回读期间保持电脑通电，勿打开 Steam 或游戏。需要暂停时，请等待 **安全暂停** 完成。
5. 所有新增和修改文件通过整文件 SHA-1 回读、并确认应移除的路径已不存在后，程序才会提交安装记录并尝试重启 Steam。

**中断后**，重新打开同一份 ArkPatch。若提示恢复写入，请保持 Steam 关闭，保留缓存和备份目录。提示缺少下载块时，请先启动并登录 Steam。遇到校验失败或路径变化时，先保留现场，避免反复尝试写入。

## 构建便携版

在仓库根目录运行 PowerShell 脚本 `.\package.ps1`。脚本校验 [Python 官方嵌入包](https://www.python.org/downloads/release/python-31317/) 的 SHA-256，编译界面，运行离线测试，再解压并检查成品。ZIP 和校验文件位于 `dist`。

## 数据保存在本机

| 用途 | 默认位置 |
| --- | --- |
| 下载缓存 | `%LOCALAPPDATA%\ArkPatch\<任务编号>\patch-cache` |
| 存档副本和恢复材料 | `%LOCALAPPDATA%\ArkPatch\Backups` |
| 运行日志 | `%LOCALAPPDATA%\ArkPatch\logs` |

如需使用单独的备份盘，在首次运行前把环境变量 `ARKPATCH_BACKUPS` 设为 Steam 游戏库之外的本地绝对路径。后续运行保持路径一致。清理下载缓存需单独确认，恢复材料会保留。提交问题时请移除日志中的个人路径，不要附上账号资料、游戏文件、Steam 清单或存档。

## 离线验证

测试使用临时目录和生成的数据，模拟下载、暂停、意外中断、恢复、回滚、异常块和缓存清理。以下命令不会运行 Steam 更新。

```powershell
python -B -E -s -X utf8 .\v2\test_v2.py
python -B -E -s -X utf8 .\v2\test_offline.py
python -B -E -s -X utf8 .\v2\test_version_index.py
python -B -E -s -X utf8 .\v2\test_compatibility.py
python -B -E -s -X utf8 .\v2\test_incidents.py
python -B -E -s -X utf8 .\v2\test_repair.py
python -B -E -s -X utf8 .\v2\test_same_build.py
python -B -E -s -X utf8 .\v2\test_resilience.py
python -B -E -s -X utf8 .\v2\test_retries.py
```

[数据块调度](v2/layout.py) · [本地清单解析](v2/steam_manifest.py) · [客户端传输](v2/steam_blocks.py) · [写入和恢复](v2/offline_engine.py) · [桌面界面](v2/src/Main.cs)

## 致谢与授权

感谢 **[Swintec](https://github.com/Swintec)** 的 [steam-inplace-patcher](https://github.com/Swintec/steam-inplace-patcher) 分享原地更新大型 Steam 游戏的思路。该项目启发了 ArkPatch 的数据块复用和写入顺序设计。ArkPatch 使用 Python 和 C# / WPF 实现，下载由本机 Steam 客户端完成。

Inspired by [Swintec/steam-inplace-patcher](https://github.com/Swintec/steam-inplace-patcher). Thank you for sharing the original approach to patching large game files in place.

原项目的 [package.json](https://github.com/Swintec/steam-inplace-patcher/blob/main/package.json) 标注了 [ISC](https://opensource.org/license/isc) 许可。ArkPatch 暂未为自己的代码授予额外许可。

ArkPatch is an independent community project. It is unaffiliated with Valve, Studio Wildcard, or Swintec.
