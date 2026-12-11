# 第三方组件与许可声明

本项目的 Windows 轻量客户端随包携带应用源码、基础 Python 运行时、`nunif` 核心及 `waifu2x` 源码与 7-Zip 解包组件；GPU 推理依赖库与超分模型权重在首次安装时从各官方上游下载，仓库本身与安装包均不内嵌第三方模型权重。各组件的许可证与用途限制同样适用于安装后的本地文件。

## 随客户端分发的第三方组件

- **nunif / waifu2x**（作者：nagadomi）
  - 许可证：MIT License（完整文本见 [licenses/nunif-MIT.txt](licenses/nunif-MIT.txt) 及运行库目录中的 `LICENSE` 与 `NOTICE`）。
  - 来源：[https://github.com/nagadomi/nunif](https://github.com/nagadomi/nunif)。
  - 说明：客户端仅打包推理所需的 `nunif` 核心与 `waifu2x` 运行时源码（不含无关子项目与示例图片）；`waifu2x` 预训练权重在首次安装时从官方 Release 下载并经 SHA-256 校验。
- **7-Zip（`7z.exe`、`7z.dll`）**（作者：Igor Pavlov）
  - 许可证：GNU LGPL v2.1+（主协议），部分代码采用 BSD 3-clause、BSD 2-clause 及 unRAR 限制条款（不得将 unRAR 相关代码用于开发 RAR/WinRAR 兼容压缩器）。完整声明与协议文本见 [licenses/7-Zip.txt](licenses/7-Zip.txt) 和 [licenses/LGPL-2.1.txt](licenses/LGPL-2.1.txt)。
  - 来源与源码获取：官方主页 [https://www.7-zip.org/](https://www.7-zip.org/)，对应版本官方源码可在 [https://www.7-zip.org/download.html](https://www.7-zip.org/download.html) 获取。客户端随附的 `7z.exe` 与 `7z.dll` 为未修改的官方二进制文件。
- **Python（CPython 基础运行时）**
  - 许可证：Python Software Foundation License Version 2（PSF-2.0），随附许可证原文保留于 `runtime/python/LICENSE.txt`。
  - 来源：[https://www.python.org/](https://www.python.org/) · [https://docs.python.org/3/license.html](https://docs.python.org/3/license.html)。

## 首次启动由用户本地下载安装的第三方组件与模型

- **MangaJaNai / IllustrationJaNai 模型权重**（作者：the-database）
  - 许可证：**Creative Commons Attribution-NonCommercial 4.0 International（CC BY-NC 4.0），仅限非商业使用**。
  - 协议链接：[https://creativecommons.org/licenses/by-nc/4.0/](https://creativecommons.org/licenses/by-nc/4.0/)，完整协议文本见 [licenses/MangaJaNai-CC-BY-NC-4.0.txt](licenses/MangaJaNai-CC-BY-NC-4.0.txt)。
  - 来源：[https://github.com/the-database/MangaJaNai](https://github.com/the-database/MangaJaNai)。
  - 说明：传统日漫使用 V1 ESRGAN 权重，彩页及强制全局彩页风格使用 IllustrationJaNai V3detail FDAT M BF16 ONNX 模型（不把黑白页着色）。权重均从上游官方发布直接下载，未做修改，按 `runtime.json` 中记录的 SHA-256 校验完整性；本项目与原作者无从属或官方背书关系。
- **PySide6 / Qt for Python**
  - 许可证：GNU LGPL v3 / GPL v3 / Qt Commercial License（[Qt for Python 许可证说明](https://doc.qt.io/qtforpython-6/licenses.html) · [LGPL v3 原文](https://www.gnu.org/licenses/lgpl-3.0.html)）。
  - 说明：首次安装时通过官方包索引安装独立动态链接库，完整保留包内许可证文件，用户可按 LGPL 条款自行替换为兼容版本的库文件。
- **PyTorch / torchvision**
  - 许可证：BSD-3-Clause（[https://github.com/pytorch/pytorch](https://github.com/pytorch/pytorch)）。首次安装时从 PyTorch 官方 CUDA 索引下载安装，许可证保留于本地包元数据中。
- **NVIDIA TensorRT / CUDA / cuDNN 运行组件**
  - 许可证：遵循 NVIDIA Software License Agreement / EULA（[https://developer.nvidia.com/tensorrt](https://developer.nvidia.com/tensorrt)）。首次安装时从官方索引下载至本地，仓库与客户端安装包均不分发 NVIDIA 专有二进制文件。
- **其他 Python 运行时依赖**（`Pillow`、`NumPy`、`spandrel`、`timm`、`einops`、`packaging`、`PyYAML`、`requests`、`tqdm`、`pip` 等）
  - 各自遵循 MIT / Apache-2.0 / BSD / HPND / MPL-2.0 等开源协议，首次安装时从 PyPI 下载，完整许可证保留于对应包的安装元数据目录中。

---

本项目原创应用源码采用 [Apache License 2.0](LICENSE)，上述第三方组件分别遵循各自许可证。随附许可证原文保存在 [licenses/](licenses) 与本地运行库目录中。
