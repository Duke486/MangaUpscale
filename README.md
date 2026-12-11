<div align="center">

# 漫画超分 · MangaUpscale

Windows 漫画批量超分工具，支持 ZIP、CBZ、图片型 EPUB 和图片文件夹，输出 CBZ。

[下载客户端](https://github.com/Duke486/MangaUpscale/releases/latest) · [使用说明](#开始使用) · [问题反馈](https://github.com/Duke486/MangaUpscale/issues)

</div>

## 任务设置

直接选择或拖入多个漫画文件和文件夹（支持子文件夹扫描与最近目录历史），设定输出目录、长边阈值和默认画风即可开始。进度自动保存，中断后重开可接着处理，成品校验通过后自动清理临时缓存；源文件始终保持不变。

支持浅色 / 深色 / 跟随系统主题切换，顶部「环境」按钮可一键检查本地 Python、依赖库、模型文件与显卡状态。

![任务设置](docs/images/01-settings.png)

## 逐本对比

支持压缩包和图片文件夹的逐本抽页预览，提供 **并排 / 卷帘** 两种对比方式，支持滚轮缩放、拖动、`100%` / `200%` 放大、按住 `Space` 看原图和 `←/→` 翻页。每本可单独指定画风，确认后直接批量处理。

![逐本对比](docs/images/02-comparison.png)

## 处理预览

处理过程中可实时查看已完成页面，同样支持 **并排 / 卷帘** 对比与快捷键操作，右侧控制栏可按需收起。队列支持按状态筛选、多选批量改画风，也可以中途切书、只重做黑白页（保留彩页缓存），或改用彩页模型重做整本。

![处理预览](docs/images/03-processing.png)

## 开始使用

**运行环境：Windows 10 / 11 x64、NVIDIA 显卡、兼容 CUDA 12.8 的驱动，约 11 GB 可用空间，另需预留漫画缓存与成品空间。**

从 [Releases](https://github.com/Duke486/MangaUpscale/releases/latest) 下载 Windows x64 客户端并双击运行。当前版本为 **6.0.1**，文件名为 `MangaUpscale-6.0.1-Windows-x64.exe`。

客户端携带应用代码、基础 Python、nunif 核心源码与 7-Zip。首次启动会从 PyTorch、PyPI、MangaJaNai 与 nunif 官方发布页安装依赖和下载模型，进度在窗口中显示；需下载数 GB 文件，失败后重新打开可断点续传。安装完成后可离线使用，彩页模型在首次使用时编译 TensorRT 加速引擎。

1. 在「任务与队列」选择或拖入漫画文件（ZIP / CBZ / 图片型 EPUB）或文件夹，并在「全局设置」设定成品输出目录（路径自动保存）。
2. 设置「图片长边低于」阈值与默认画风：传统日漫、平涂插画或全页彩色。达到阈值的页面自动保留原尺寸。
3. 点击「快速扫描」查看需要超分的漫画，或点击「逐本对比」抽页预览并确认各本画风。
4. 点击「开始处理」（或在逐本对比中点击「处理已确认的 N 本」），程序自动续跑已有进度并在右侧实时显示状态与日志。
5. 切到「实时预览」可随时看图、按状态筛队列、暂停、继续、停止或重做单本；成品校验通过后自动清理临时缓存。

<details>
<summary><strong>缓存与断点续跑</strong></summary>

程序在本地维护统一缓存目录，不再需要为每批漫画手动新建或切换任务缓存文件夹。同一本漫画在不同目录或不同次运行中再次加入时，会自动复用已完成的页面缓存；成书打包并校验通过后，自动清理不再需要的临时页面文件。

</details>

<details>
<summary><strong>对比视图与快捷键</strong></summary>

逐本对比与实时预览共用同一套看图操作：

- **切换模式**：`V` 切换并排 / 卷帘对比。
- **缩放查看**：滚轮缩放、鼠标拖动，`0` 适屏、`1` 100% 原寸、`2` 200% 放大，`+` / `-` 逐级缩放。
- **速览与翻页**：按住 `Space` 查看原图，`←` / `→` 切换上一页或下一页。

逐本对比的缩略图支持横向滚动并按可见范围加载。画面信息栏显示原图和结果分辨率与文件大小（试跑预览为 PNG 大小，正式成品使用 JPG 95 编码）。

</details>

<details>
<summary><strong>修改默认画风与单本重做</strong></summary>

修改当前批次的默认画风时，已手动指定画风、逐本确认或手动跳过的漫画默认保留；如需统一应用，可勾选覆盖选项并重做。运行中提交的修改会在当前漫画结束后生效，旧成品仅在新成品校验通过后替换。

</details>

## 模型

| 风格 | 黑白页 | 彩页 |
| --- | --- | --- |
| 传统日漫 | MangaJaNai V1 ESRGAN，按长边匹配 1200–2048p 模型，4× | IllustrationJaNai V3detail FDAT M，原生 2× |
| 平涂插画 | waifu2x art，降噪 2，4× | IllustrationJaNai V3detail FDAT M，原生 2× |
| 全页彩色 | IllustrationJaNai V3detail FDAT M，原生 2× | IllustrationJaNai V3detail FDAT M，原生 2× |

传统日漫与平涂会自动识别彩页；全页彩色让所有页统一使用彩页模型，黑白页仍保留黑白内容。长边阈值与「跳过超出模型建议尺寸的页面」设置在三种风格下均生效。彩页使用上游 BF16 ONNX 模型，通过 TensorRT 加速。

## 输出格式

ZIP / CBZ 保留包内阅读顺序与原始页名；图片型 EPUB 按 spine 页序读取，输出使用连续页码；图片文件夹按自然页序读取。输出保留原始包名或文件夹名，需要转为 JPEG 的页面使用 `.jpg` 扩展名。

处理只对低于所设长边阈值、且符合尺寸规则的页面进行超分，其余页面保留原尺寸。输出统一打包并校验为 CBZ，可直接交给阅读器使用。

## 开发与构建

Python 3.11+ 与 PySide6 桌面界面，PyTorch / Spandrel / nunif 处理黑白页，TensorRT 处理彩页。运行环境通过 `runtime.json` 的相对路径配置，可随安装目录移动。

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

测试使用合成数据，不调用 GPU、不读取真实漫画。也可将上述命令中的 `python` 替换为已安装开发依赖的 `./runtime/python/python.exe`。

相关代码入口：[桌面界面](gui.py) · [任务控制](controller.py) · [环境诊断](doctor.py) · [逐本对比](trial_dialog.py) · [处理预览](preview_panel.py) · [后端流程](backend/demand.py) · [缓存存储](backend/cache_store.py)。

</details>

<details>
<summary><strong>构建 Windows 客户端</strong></summary>

GPU 运行库与模型不提交到源码仓库。准备好 `runtime/python`、`runtime/nunif` 与 7-Zip 后，运行：

```powershell
./packaging/build.ps1
```

构建脚本从 `pyproject.toml` 读取版本号（当前 `6.0.1`），清空 `build/client/` 后重新打包；单文件客户端（`MangaUpscale-6.0.1-Windows-x64.exe`）与 SHA-256 校验文件输出到 `dist/client/`。

6.0.1 发布客户端安装到 `%LOCALAPPDATA%/MangaUpscale/6.0.1-client/`。仓库内的 `漫画超分.exe` 使用 `packaging/LocalLauncher.cs`，直接启动旁边已准备好的运行环境，更新源码后可继续使用。

</details>

## 协议与第三方组件

- 本项目源码采用 **[Apache License 2.0](LICENSE)**。
- 主要依赖：[MangaJaNai / IllustrationJaNai](https://github.com/the-database/MangaJaNai)、[nunif / waifu2x](https://github.com/nagadomi/nunif)、Spandrel、PyTorch、TensorRT、PySide6、7-Zip。
- MangaJaNai / IllustrationJaNai 模型采用 **[CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/)，仅限非商业使用**。各组件来源与许可证见 [第三方说明](THIRD_PARTY.md) 和 [许可证目录](licenses)。
- 本工具仅用于本地处理用户合法拥有的文件，不内置或提供任何第三方漫画；文档截图使用示例漫画页面渲染。
