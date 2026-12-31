# Qdrant Memory for Hermes

0.9.0 尚在验证中。升级前请阅读[候选版兼容性与回滚说明](docs/releases/0.9.0.md)。

**一份记忆，多个智能体，换平台也能带走。**

[![PyPI](https://img.shields.io/pypi/v/hermes-plugin-qdrant-memory)](https://pypi.org/project/hermes-plugin-qdrant-memory/) [![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/) [![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

[English](README.md) · [安装指南](INSTALL.md#中文) · [MCP 快速开始](https://github.com/cnkang/qdrant-memory-mcp/blob/main/docs/quickstart.zh-CN.md)

Hermes 一次对话中产生的有用决策和偏好，在下一次会话开始时很容易丢失。

## 为什么选择 Qdrant Memory

Hermes 原生插件会从对话中提取长期有效的事实，并在之后的会话中召回相关记忆。你可以选择存储位置、查看和导出记忆，并决定与其他 Agent 分享哪些内容。

![终端录屏：安装插件、存入偏好，并在新会话中召回](https://raw.githubusercontent.com/cnkang/hermes-plugin-qdrant-memory/v0.8.1/assets/demo.gif)

## 在 Hermes 中安装

Runtime 0.8.1 需要 Hermes 1.0.1 或更高版本，以及 Hermes 支持的 Python 版本。截至 2026-12-27，最新的 Hermes 稳定版是 1.1.1。

**已经在用记忆服务，或 Qdrant 里已有数据？** 请先做[只读检查](INSTALL.md#2-hermes-已有记忆数据或-provider)。安装插件不代表授权切换服务、清空数据或迁移。

**从空库开始**，先按[安装指南](INSTALL.md#安装前)确认当前配置（profile）和嵌入模型，再从 [Hermes 官方插件目录](https://hermesagent.com/marketplace/qdrant-memory)安装：

```sh
hermes plugins install qdrant-memory
hermes plugins enable qdrant-memory
hermes memory setup
```

选择 Qdrant 并按照提示完成设置。使用原生插件的 profile 不要再注册 Qdrant MCP。

## 确认安装成功

```sh
hermes memory status
hermes plugins doctor qdrant-memory
hermes qdrant-memory health
```

`hermes memory status` 应显示当前 provider 为 `qdrant-memory`。插件 doctor 检查宿主注册情况，`health` 在不连接服务的情况下报告本地配置（在未发布的 `main` 上，`health --details` 和 `health --text` 提供只读离线日志诊断，Hermes Dashboard 也提供带嵌入变更保护的配置面板）。然后运行 `hermes qdrant-memory status` [检查存储集合](INSTALL.md#1-hermes-新建记忆目的地)，只有确认是新的空目的地时才初始化。切换 provider 后，请启动新的 Hermes 会话。

## 试用跨会话记忆

1. 在正常对话中告诉 Hermes：「Canary 项目的发布说明用法语写」。
2. 结束当前会话，在同一 profile 中启动新会话。
3. 让 Hermes 为 Canary 项目起草发布说明。检查它是否使用了法语，再[核对保存的记录](INSTALL.md#跨会话示例)。

提取效果取决于所配置的模型。如果没有保存记忆，请参阅[问题排查](docs/troubleshooting.md)。

## 选择存储方式

| 存储方式 | 适用场景 | 注意事项 |
| --- | --- | --- |
| **Embedded（默认）** | 单个用户在一台机器上保存记忆 | 无需单独部署 Qdrant 服务器。使用维护命令打开同一存储前，请停止正在运行的 Agent。 |
| **Server** | 自行运行 Qdrant 服务器 | 由你负责可用性、访问控制和备份。 |
| **Cloud** | 希望使用托管的 Qdrant 存储 | 需要 HTTPS 和数据库 API 密钥。记忆和向量保存在服务提供商处，可能产生服务费用。 |

三种方式都要求每个目的地只有一个写入者。示例见[配置文档](docs/configuration.md)。

## 升级与迁移

升级前停止写入，将 profile（含本地私有 SQLite 日志）和 Qdrant 数据[一并备份](docs/operations.md#backup-and-restore)。只导出记忆无法恢复待处理任务。使用 `hermes plugins check-updates` 检查更新，然后按照[升级指南](docs/upgrade.zh-CN.md)操作。[从 0.7.1 升级](docs/upgrade-0.7.1.zh-CN.md)。

如需导入已有记忆，可[从 Mem0 迁移](docs/migration-from-mem0.md)到单独的集合。如需将数据移至其他位置，请使用[可移植导出](docs/portability.md)。

## 隐私、权限与数据边界

- 记忆默认是私有的。[选择模型和服务地址](docs/configuration.md)：提取默认使用 Hermes 配置的 LLM，可选的 [`llm.mode: runtime-local`](docs/configuration.md#opt-in-native-local-extraction) 使用本机回环地址。即使记忆保存在本地，远程提取模型也能看到对话，远程嵌入服务也能看到记忆和查询文本。
- 不要在记忆中保存凭据。召回的文本不能授予权限。可选的[共享记忆](docs/shared-memory/README.zh-CN.md)需要为每个客户端单独授予限定范围的权限。撤销授权会立即阻止插件的新检索和注入（A/B/C = 0）；如需清除 Hermes 已在当前会话中重放的历史内容（D/E），请启动新会话。
- 删除会移除记录并阻止待处理的写入，但备份和存储残留中仍可能保留副本。参见[安全说明](docs/security.md)。
- [HTTPX 安全说明](docs/design/httpx-snyk-23352778-decision.md)：Runtime 0.8.1 会在解压前拒绝受保护路径上的压缩响应，降低这些请求的风险。HTTPX 依赖本身仍受影响，插件也无法对交由 Hermes 处理的请求执行这些限制。

## 其他 Agent

Codex 和其他 MCP 客户端可以使用独立 profile [通过 stdio 接入](https://github.com/cnkang/qdrant-memory-mcp/blob/main/docs/quickstart.zh-CN.md)。MCP 提供搜索、新增、更新和删除记忆的四个显式工具，需要 Agent 自行调用。参见 [DSH 与共享记忆设置](docs/shared-memory/README.zh-CN.md)、[独立 CLI](docs/standalone.md#command-reference) 或 [Agent Skill](https://github.com/cnkang/skills/tree/main/qdrant-memory)。

## 版本与文档

> **Runtime 0.8.1** · [PyPI](https://pypi.org/project/hermes-plugin-qdrant-memory/0.8.1/) · [发布说明](docs/releases/0.8.1.md)
>
> Hermes 插件目录采用独立审核的固定版本，PyPI 发布不会自动升级目录中的版本。
> 截至 2026-12-27，插件目录安装的也是 0.8.1。
> 通用 MCP 发行包和托管启动器各自选择精确的 Runtime 依赖，分别发布。参见[各发行渠道版本](docs/distribution-versions.md)。
> 未发布的 `main` 变更（尚未发布 `0.9.0`）列在[未发布变更](CHANGELOG.md#unreleased)中；实验性的当轮召回和受控准入保持默认关闭（[Phase 7 汇总](docs/validation/phase7-validation-summary.md)）。

[配置](docs/configuration.md) · [CLI 参考](docs/standalone.md#command-reference) · [运维](docs/operations.md) · [问题排查](docs/troubleshooting.md) · [安全](docs/security.md) · [验证记录](docs/validation.md) · [参与开发](CONTRIBUTING.md) · [开发](docs/development.md) · [MIT 许可](LICENSE)
