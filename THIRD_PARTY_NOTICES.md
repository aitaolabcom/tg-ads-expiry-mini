# 第三方依赖与许可证说明

TG Ads Expiry Mini 自有源码使用 [MIT License](LICENSE)。第三方组件的版权与授权仍归各自权利人所有；本项目的 MIT 许可不替代其独立许可证。

以下是 `requirements.txt` 中**直接声明的 Python 依赖**（v1.0.8）。这不是完整的软件物料清单（SBOM），不包含全部传递依赖及 Docker 基础镜像中所有软件。

| 依赖 | 固定版本 | 许可证 | 上游及许可证信息 |
| --- | --- | --- | --- |
| aiogram | 3.34.0 | MIT | [PyPI 项目页面](https://pypi.org/project/aiogram/3.34.0/) · [上游仓库](https://github.com/aiogram/aiogram) |
| tzdata | 2026.6 | Apache-2.0 | [PyPI 项目页面](https://pypi.org/project/tzdata/2026.6/) · [上游 LICENSE](https://github.com/python/tzdata/blob/master/LICENSE) |

从本项目源码安装依赖时，第三方软件由包管理器分别取得。若你重分发包含依赖的 Docker 镜像、可执行安装包或其他合并制品，应进一步核对实际打包的所有直接与传递依赖、系统组件及其许可证要求，并保留适用的版权、许可证与 NOTICE 文件。

本文件是依赖来源和许可索引，不声称代替各组件完整的许可证文本。如需完整文本，请参阅上游发行包和仓库。