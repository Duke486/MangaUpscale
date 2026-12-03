<div align="center">

# 漫画超分 · MangaUpscale

Windows 漫画批量超分工具，支持 ZIP、CBZ、图片型 EPUB 及图片文件夹，输出 CBZ。

[下载客户端](https://github.com/Duke486/MangaUpscale/releases/latest) · [使用说明](#开始使用) · [问题反馈](https://github.com/Duke486/MangaUpscale/issues)

</div>

## 任务设置

精简单来源入口，支持直接选择或拖放多个漫画文件与多个漫画文件夹（含子文件夹扫描与最近目录历史），设定输出位置、长边阈值与默认风格即可开始。内置全局 SQLite WAL 缓存池，无需手动新建或切换任务缓存目录，跨目录自动复用已完成页面进度，成品 CBZ 校验通过后自动回收临时缓存；源文件始终保持不变。

顶栏常驻进度胶囊可随时查看处理状态，并集成浅色 / 深色 / 跟随系统主题切换与内置环境及 GPU 诊断（一键检查 Python/Qt 运行时、依赖、模型与显卡显存）。

![任务设置](docs/images/01-settings.png)

## 逐本对比

支持压缩包与图片文件夹漫画的逐本预览与风格定标，采用常驻 GPU 试跑引擎免除重复冷启动。统一提供 **并排对比 / 卷帘对比** 两种视图，支持缩放、拖动、`100% 原寸` 一键切换、按住 `Space` 速览原图与 `←/→` 键盘翻页。每本可独立指定风格并确认，确认后即可批量处理。

![逐本对比](docs/images/02-comparison.png)

## 处理预览

实时查看已完成页面，同样支持 **并排 / 卷帘** 对比、`100% 原寸`、`Space` 按住看原图与 `←/→` 翻页；右侧控制栏支持自动折叠，释放更大预览视野。队列支持状态筛选标签与多选批量覆盖风格，可随时切换当前处理目标、重做黑白页并保留彩页缓存，或使用彩页模型重做整本。

![处理预览](docs/images/03-processing.png)

## 高性能引擎（v6）

- **常驻 GPU 管线与模型分组调度**：单进程常驻推理引擎并按目标模型分组执行页面，减少模型反复加载与显存抖动。
- **双后端深度优化**：Spandrel 切片批处理与单次同步；TensorRT 持久化 Timing Cache 与 GPU 端切片推理，大幅缩短二次编译与彩页处理耗时。
- **全链路并行 I/O**：并行轻量页面分析、三阶段解码 / 推理 / 编码流水线，以及单遍 SHA-256 校验与异步 CBZ 打包。

## 开始使用

**运行环境：Windows 10 / 11 x64、NVIDIA 显卡、兼容 CUDA 12.8 的驱动，约 11 GB 可用空间，另需预留缓存与成品空间。**

从 [Releases](https://github.com/Duke486/MangaUpscale/releases/latest) 下载 Windows x64 客户端并双击运行。当前版本为 **6.0.0**，文件名为 `MangaUpscale-6.0.0-Windows-x64.exe`。

客户端携带应用代码、基础 Python、nunif 源码与 7-Zip。首次启动会从 PyTorch、PyPI、MangaJaNai 与 nunif 上游安装依赖、下载模型，进度在安装窗口中显示；需下载数 GB 文件，失败后重新打开可重试。安装完成后可离线处理，彩页模型在首次使用时编译并持久化 TensorRT 加速引擎与 Timing Cache。

1. 在「任务设置」选择或直接拖放多个漫画文件（ZIP / CBZ / 图片型 EPUB）或文件夹，也可以从最近历史快速选取；同时设定输出目录（路径自动保存）。
2. 设置「图片长边低于」阈值与默认风格：传统日漫、平涂或全页彩色。达到阈值的页面自动保留原尺寸。
3. 点击「检测漫画」查看队列状态，或进入「逐本对比」在并排 / 卷帘视图下试跑页面并确认单本风格。
4. 点击「开始处理」（或在逐本对比中点击「处理已确认的 N 本」），程序自动接入全局 SQLite 缓存池并断点续做。
5. 在「处理预览」或顶栏进度胶囊中随时查看进度，按状态筛选队列、多选批量修改风格、暂停、继续或停止；成品校验通过后自动清理对应临时缓存。

<details>
<summary><strong>全局 SQLite 缓存池与自动回收</strong></summary>

v6 采用单一全局 SQLite WAL 缓存池记录页面级进度与校验状态，不再需要为每批漫画手动新建或管理独立任务缓存目录。

同一漫画在不同目录或不同会话中再次加入队列时，会依据文件身份与当前模型配置自动复用已完成页面缓存；成品 CBZ 通过完整性与 SHA-256 校验后，自动回收不再需要的临时页面缓存以节省磁盘空间。

</details>

<details>
<summary><strong>逐本对比、并排/卷帘与快捷键</strong></summary>

逐本对比与处理预览共享统一的对比画布，均支持以下交互：

- **视图模式**：一键切换 **并排对比（Side-by-Side）** 与 **卷帘对比（Split-Curtain）**。
- **缩放与原寸**：滚轮缩放、鼠标拖动，支持一键切换到 **`100% 原寸`** 查看笔触与网点细节。
- **键盘快捷键**：按住 `Space` 临时对比原图，按 `←` / `→` 快速切换上一页或下一页。
- **常驻试跑引擎**：逐本对比内置常驻 GPU 试跑会话，切换页面或风格时无需反复冷启动进程；同时支持压缩包与图片文件夹漫画。

逐本对比的缩略图支持横向滚动与按需懒加载。画面信息栏显示原图与结果分辨率及文件大小（试跑预览为 PNG 大小，正式成品使用 JPG 95 编码）。

</details>

<details>
<summary><strong>队列筛选、多选批量覆盖与任务默认风格</strong></summary>

在「处理预览」中，右侧控制栏会在专注看图时自动折叠，展开后可通过状态筛选标签快速过滤队列（如等待、处理中、已完成、跳过、失败等），并支持多选条目一键批量覆盖模型风格或重做策略。

修改任务默认风格时，已手动指定风格、逐本确认或手动跳过的漫画默认保留；如需统一应用，可勾选覆盖选项并重做。运行中提交的修改会在当前漫画结束后生效，旧成品仅在新成品校验通过后替换。

</details>

<details>
<summary><strong>主题切换与环境 / GPU 诊断</strong></summary>

- **外观主题**：支持浅色、深色与跟随系统三种模式，即时生效并自动记忆。
- **环境与 GPU 检测**：点击顶栏环境检测入口（或命令行运行 `python -B doctor.py`），可输出结构化诊断报告，涵盖 Python / Qt 运行时状态、Pillow / numpy / torch / spandrel / tensorrt_cu12 / PySide6 版本、全部模型文件完整性以及 CUDA 与 GPU 显存信息。

</details>

## 模型

| 风格 | 黑白页 | 彩页 |
| --- | --- | --- |
| 传统日漫 | MangaJaNai V1 ESRGAN，按长边匹配 1200–2048p 模型，4× | IllustrationJaNai V3detail FDAT M，原生 2× |
| 平涂 | waifu2x art，降噪 2，4× | IllustrationJaNai V3detail FDAT M，原生 2× |
| 全页彩色（强制全局彩页） | IllustrationJaNai V3detail FDAT M，原生 2× | IllustrationJaNai V3detail FDAT M，原生 2× |

传统日漫与平涂会自动识别彩页；全页彩色让所有页统一使用彩页模型，黑白页仍保留黑白内容。长边阈值与「跳过超出模型建议尺寸的页面」设置在三种风格下均生效。彩页使用上游 BF16 ONNX 模型，通过 TensorRT（配合持久化 Timing Cache 与 GPU 端切片）加速。

## 输出格式

ZIP / CBZ 保留包内阅读顺序与原始页名；图片型 EPUB 按 spine 页序读取，输出使用连续页码；图片文件夹按自然页序读取。输出保留原始包名或文件夹名，需要转为 JPEG 的页面使用 `.jpg` 扩展名。

处理只对低于所设长边阈值、且符合尺寸规则的页面进行超分，其余页面保留原尺寸。输出统一打包并校验为 CBZ，可直接交给支持该格式的阅读器阅读。

## 开发与构建

Python 3.11+ 与 PySide6 桌面界面，SQLite WAL 全局缓存池，PyTorch / Spandrel / nunif 处理黑白页，TensorRT 处理彩页。运行环境通过 `runtime.json` 的相对路径配置，可随安装目录移动。

<details>
<summary><strong>开发环境与检查命令</strong></summary>

在 Windows x64、Python 3.11 或更新版本下安装开发依赖，再运行以下检查：

```powershell
python -m pip install -r requirements-dev.txt
python -B doctor.py
python -m ruff check .
python -m ruff format --check .
python -B -m unittest discover -s tests -v
python -B backend/selftest.py
python -B packaging/selftest.py
```

检查覆盖环境与 GPU 诊断、Ruff（`E`/`F`/`I`/`UP`/`B`/`SIM` 规则集）、合成图片回归、真实 Qt 事件循环、CPU 替身推理的打包与恢复流程，以及合成载荷的 Windows 启动器解包。自动化测试使用合成数据，不调用 GPU、不读取真实漫画。也可将上述命令中的 `python` 替换为已安装开发依赖的 `./runtime/python/python.exe`。

相关代码入口：[桌面界面](gui.py) · [任务控制](controller.py) · [环境诊断](doctor.py) · [逐本对比](trial_dialog.py) · [处理预览](preview_panel.py) · [后端流程](backend/demand.py) · [缓存池](backend/cache_store.py)。

</details>

<details>
<summary><strong>构建 Windows 客户端</strong></summary>

GPU 运行库与模型不提交到源码仓库。准备好 `runtime/python`、`runtime/nunif` 与 7-Zip 后，运行：

```powershell
./packaging/build.ps1
```

构建脚本从 `pyproject.toml` 读取版本号（当前 `6.0.0`），清空 `build/client/` 后重新打包；轻量单文件客户端（`MangaUpscale-6.0.0-Windows-x64.exe`）与 SHA-256 校验文件输出到 `dist/client/`。

6.0.0 发布客户端安装到 `%LOCALAPPDATA%/MangaUpscale/6.0.0-client/`。仓库内的 `漫画超分.exe` 使用 `packaging/LocalLauncher.cs`，直接启动旁边已准备好的运行环境，更新源码后可继续使用。

</details>

## 第三方组件

主要依赖：[MangaJaNai / IllustrationJaNai](https://github.com/the-database/MangaJaNai)、[nunif / waifu2x](https://github.com/nagadomi/nunif)、Spandrel、PyTorch、TensorRT、PySide6、7-Zip。

MangaJaNai / IllustrationJaNai 模型采用 **CC BY-NC 4.0，仅限非商业使用**。各组件来源、许可证与随附声明见 [第三方说明](THIRD_PARTY.md) 和 [许可证目录](licenses)。
