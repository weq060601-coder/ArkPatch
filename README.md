# ArkPatch · Steam 通用原地更新器

**独立测试分支 test/universal-updater · v3.0.0-preview.9**

从 Steam 游戏库选择已安装游戏，计算差量，复用现有文件内的旧数据块，通过本机 Steam 下载缺少的块。确认后执行原地更新，回读校验完成后才提交该游戏的安装记录。

> 实验性测试版会直接修改游戏及安装记录。先在可恢复的测试环境验证。已开始写入时，保持 Steam 关闭，用原版本完成恢复。原地写入中断可能需要重新下载。请先独立备份重要数据。

![通用更新器界面，红色沙漠示例使用合成数据](v2/src/preview.png)

[下载通用版 Windows x64 便携包](https://github.com/weq060601-coder/ArkPatch/releases/download/v3.0.0-preview.9/ArkPatch-v3.0.0-preview.9-win-x64.zip) · [预发布说明及校验文件](https://github.com/weq060601-coder/ArkPatch/releases/tag/v3.0.0-preview.9)

## v3.0.0-preview.9 中断恢复与文件保护

- 同一 Windows 用户下，方舟版和通用版会互相检查未完成的写入和回滚。另一版的备份盘断开时会提示先恢复连接。
- 写入后的整文件校验失败时，继续任务会尝试用可信数据修复本次写坏的块，再校验整个文件。无法确认来源或修复期间出现额外改动时停止，保留恢复材料。
- 修复 Steam 临时文件重名导致提交失败的问题。回滚按本次记录恢复临时文件，避免取走旧任务的数据。
- 遇到旧文件和新版目录同名等不支持的布局，会在写入前停止。改进 Steam 暂存识别、下载重试和跨盘空间估算。

## v3.0.0-preview.8 准备中断与下载重试

- 准备时中断再遇到清单变化，重新计算会另建任务，保留上一轮材料。已开始写入的任务仍须先恢复。
- 目标版本或任务目录改变后，可继续处理同一游戏、同一 Steam 目录中已记录文件标识的未完成块。兼容上一版按任务保存的请求记录。
- 单个块仍被 Steam 占用时，其他块继续下载。每轮重试都会重新检查空间，达到四轮上限后提示稍后继续。
- 替代块入库并校验后，核对隔离残片的文件标识、大小、时间和内容再回收。文件被替换、修改或缺少归属记录时会保留。仍被占用的残片会在后续下载时再尝试清理。
- Steam 和缓存分盘时，确认框会列出 Steam 盘临时预留量，并在跨盘复制校验成功后尝试回收本次产生的临时块。

## v3.0.0-preview.7 中断恢复与按块重试

- 回滚中断时显示「继续回滚」，禁止清理缓存或开始其他更新。回滚结束后再次更新同一版本，会使用独立目录并保留原有备份。
- 文件写完、安装记录已提交但尚未保存完成标记时，重新核对任务、文件和 Steam 安装记录。允许 Steam 刷新最后游玩、最后更新和计划自动更新的时间。版本、分支、内容包或下载状态变化仍会拦截。
- Steam 退出后再次核对目标清单，版本号不变但清单号变化时，未写入的任务会要求重新计算方案，保留旧目录。中断后若同名文件被替换，停止写入。
- 记录本次下载请求。中断留下的坏块在确认未被占用后会另存为 .partial 文件，再重新请求。保留原有同名文件。旧版本没有记录的请求无法自动认领。
- 开始写入前核对恢复块。发现损坏时，先校验旧文件中的数据或已下载的修复块，再原子替换并回读验证。

通用版在回滚完成前还会锁定当前游戏。

## v3.0.0-preview.6 同版本任务诊断

Steam 报空间不足，但 ArkPatch 显示同版本任务时，先保持游戏下载暂停。已安装、Steam 目标、公开版三者相同时，程序只核对已安装内容包的清单号和下载、暂存状态。清单号一致不能证明文件完整，也不能说明 Steam 的任务可以直接清除。

- 如果内容包清单号不同，请核对最近是否变更 DLC、语言或分支设置。
- 如果已有下载或暂存数据，请保留文件。请勿手改版本号、删除暂存目录或强制启动原地更新。
- 若已装清单号一致且没有未完成写入，可正常重启 Steam 后重新检查。仍未恢复时可导出诊断，报告附带预计和实际下载、暂存字节数及清单比对统计，不含账户或个人路径。

## 预览 5 旧版按块修复和 Steam 退出

旧版文件大小正确但内容不符时，程序会先列出异常位置数量、缺少的块数、解压后的大小和额外备份空间。已停在「旧版文件有差异」的任务可以点「扫描修复」。扫描只读取本次更新涉及的游戏文件，不会请求 Steam 全盘验证。大文件仍需完整读取，扫描和回读期间请耐心等待。

确认「按块修复并继续更新」后，程序优先复用已校验的本地缓存和恢复块，再向已登录的 Steam 请求缺少的旧版块。正常更新的补丁仍需另行下载。修复前会备份待替换的原始字节，并核对替换后的旧版整文件摘要。退出 Steam 后，只在异常位置写入修复块，回读通过后继续原地更新。若提示「恢复写入」，请保持 Steam 关闭，用同一版本恢复。

汉化或手动修改也可能被识别为差异。确认会将这些位置还原为官方数据。请先独立保存重要修改。恢复目录的 pre-repair 子目录保存原字节和对应文件、偏移、长度及 SHA-256 对照表，不包含完整游戏。请勿将旧版字节直接覆盖到新版。

仅支持旧文件长度与清单一致且分块范围完整的情况。文件缺失、截断、已是目标版、版本变化或清单不可信时会停止。Steam 可能不再提供某些旧块，取不到时保留已校验缓存并在写入前停止。请勿删除大文件或手改安装记录。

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
python -B -X utf8 v2/test_repair.py
python -B -X utf8 v2/test_same_build.py
python -B -X utf8 v2/test_resilience.py
python -B -X utf8 v2/test_retries.py
~~~

## 致谢与授权

感谢 **[Swintec](https://github.com/Swintec)** 的 [steam-inplace-patcher](https://github.com/Swintec/steam-inplace-patcher) 分享原地更新大型 Steam 游戏的思路。该项目启发了 ArkPatch 的数据块复用和写入顺序设计。ArkPatch 使用 Python 和 C# / WPF 实现，下载由本机 Steam 客户端完成。

Inspired by [Swintec/steam-inplace-patcher](https://github.com/Swintec/steam-inplace-patcher). Thank you for sharing the original approach to patching large game files in place.

原项目的 [package.json](https://github.com/Swintec/steam-inplace-patcher/blob/main/package.json) 标注了 [ISC](https://opensource.org/license/isc) 许可。ArkPatch 暂未为自己的代码授予额外许可。

ArkPatch is an independent community project. It is unaffiliated with Valve, Studio Wildcard, or Swintec.
