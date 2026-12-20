# Qdrant Memory Runtime

**一份记忆，多个智能体，换平台也能带走。**

[![PyPI](https://img.shields.io/pypi/v/hermes-plugin-qdrant-memory)](https://pypi.org/project/hermes-plugin-qdrant-memory/) [![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/) [![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

[English](README.md) · [安装指南](INSTALL.md#中文) · [MCP 快速开始](https://github.com/cnkang/qdrant-memory-mcp/blob/main/docs/quickstart.md)

**让 Hermes 在新会话里记住你的偏好和项目决策。** 记忆可以保存在本机、自建的 Qdrant 服务器或 Qdrant Cloud。
你可以导出记录，也可以只把选定的记忆分享给获授权的其他 Agent。

![终端录屏：安装插件、存入偏好，并在新会话中召回](https://raw.githubusercontent.com/cnkang/hermes-plugin-qdrant-memory/main/assets/demo.gif)

## 在 Hermes 中开始使用

原生插件支持自动提取和召回。提取默认使用 Hermes 配置的 LLM。
启用 [`llm.mode: runtime-local`](docs/configuration.md#opt-in-native-local-extraction) 后，
插件会将提取请求发往本机回环 IP 地址上的 OpenAI 兼容服务。

0.8.1 候选版需要 Hermes 1.0.1 或以上，以及宿主支持的 Python 版本。
公开版 0.7.3 声明最低支持 Hermes 0.21.5。Hermes 0.21.5 若回退到内置目录，可能找不到此插件。

**已经在用记忆服务，或 Qdrant 里已有数据？** 请先做[只读检查](INSTALL.md#2-hermes-已有记忆数据或-provider)。
切换服务、清空数据和迁移都需要单独授权。

**从空库开始**，先按[安装指南](INSTALL.md#安装前)确认当前配置（profile）和嵌入模型，
再从 [Hermes 插件目录](https://hermesagent.com/marketplace/qdrant-memory)安装：

```sh
hermes plugins install qdrant-memory
hermes plugins enable qdrant-memory
hermes memory setup
```

选中 Qdrant 后，[检查插件是否生效、存储能否连接](INSTALL.md#1-hermes-新建记忆目的地)。
使用原生插件的 profile 不要再接入 Qdrant MCP。

**试一试：** 告诉 Hermes「Canary 项目的发布说明用法语写」。在同一 profile 中新开会话，
让它给 Canary 写一份发布说明。看它是否用了法语，再[核对保存的记录](INSTALL.md#跨会话示例)。

## 其他用法

- **Codex 和其他 MCP 客户端：** [通过 stdio 接入](https://github.com/cnkang/qdrant-memory-mcp/blob/main/docs/quickstart.md)。
  四个工具分别用于搜索、新增、更新和删除。单独使用 MCP 不会自动提取或预取记忆。
- **脚本和运维：** 用[独立 CLI](docs/standalone.md)盘点、[导出](docs/portability.md)或[从 Mem0 迁移](docs/migration-from-mem0.md)，无需安装 Hermes。
- **多个 Agent 或设备：** 通过 [Shared Owner](docs/shared-memory/README.zh-CN.md) 为每个客户端分别授权。
  即使跨设备使用，同一个库也只能由一个进程负责写入。

<details>
<summary>DSH 版本和接入方式</summary>

[Bundle `0.2.0-rc.7`](https://github.com/cnkang/qdrant-memory-mcp/releases/tag/dsh-bundle-v0.2.0-rc.7)
仅支持 DSH `0.3.0-rc.3`，不支持 DSH `0.3.0-rc.2` 或 0.2.x。
请勿安装缺少 `native/index.js` 的 Bundle `0.2.0-rc.6`。
只需显式调用工具时，可另行授权使用 [Python/uvx overlay](https://github.com/cnkang/qdrant-memory-mcp/blob/main/docs/dsh-integration.zh-CN.md#备选pythonuvx-overlay)，不自动捕获或召回。

</details>

## 隐私和恢复

- [选择模型和服务地址](docs/configuration.md)时，即使记忆保存在本地，也要考虑哪些内容会外发。
  远程提取模型能看到对话，远程嵌入服务能看到记忆和查询文本。不要保存凭据，也不要把记忆当作授权。
- [升级](docs/upgrade.zh-CN.md)前停止写入，将 profile（含本地 SQLite 日志）和 Qdrant 数据[一并备份](docs/operations.md#backup-and-restore)。
  只导出记忆无法恢复待处理任务。[从 0.7.1 升级](docs/upgrade-0.7.1.zh-CN.md)。
- [HTTPX 安全说明](docs/design/httpx-snyk-23352778-decision.md)：开发版会在解压前拒绝受保护路径上的压缩响应，
  降低这些请求的风险。依赖本身仍受影响，0.7.3 也不包含全部新防护。

## 版本和开发

> **Runtime 0.7.3** · [PyPI](https://pypi.org/project/hermes-plugin-qdrant-memory/0.7.3/) · [发布说明](docs/releases/0.7.3.zh-CN.md)
>
> Hermes 插件目录采用独立审核的固定版本，PyPI 发布不会自动升级目录中的版本。
> 通用 MCP 发行包和托管启动器各自选择精确的 Runtime 依赖，分别发布。

[排查问题](docs/troubleshooting.md) · [安全](docs/security.md) · [验证记录](docs/validation.md) · [参与开发](CONTRIBUTING.md) · [MIT 许可](LICENSE)

运行宿主测试时，用 Hermes PM 合并宿主依赖和 [pyproject.toml](pyproject.toml) 中的运行及测试依赖。
参见 [CI 构建步骤](.github/workflows/ci.yml)和[本地测试说明](docs/development.md)。
