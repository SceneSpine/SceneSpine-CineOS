# 安装 SceneSpine CineOS

[影脉 CineOS 下载页](https://scenespine.cn/skills/cineos/index.html)是下载和升级的默认入口。安装需要能访问本机目录的 WorkBuddy、Codex 或 Claude Code，以及 Python 3.10 或更新版本。导出 MP4 时还需要 `ffmpeg`（支持 libx264）和 `ffprobe`。

## 在 Agent 里安装

从 [平台版本清单](https://scenespine.cn/skills/cineos/version.json)选择版本，下载 `releases/<版本号>/` 下的对应 ZIP。Agent 应核对下载文件与清单里的 SHA-256 一致，再按宿主支持的方式安装。

| 宿主 | 安装方式 |
| --- | --- |
| WorkBuddy | 在技能管理中导入 `cineos-workbuddy.zip`。 |
| Codex | 解压 `cineos-plugins.zip`，从 Codex 的本地插件入口安装，或把包内 `skills/cineos` 放进项目的 `.agents/skills/`。 |
| Claude Code | 解压 `cineos-plugins.zip`，用 `claude --plugin-dir <解压目录>` 加载，或把包内 `skills/cineos` 放进 `~/.claude/skills/`。 |

宿主需要手动导入时，向用户提供下载到的文件路径。安装后运行 Skill 内的 `python scripts/cineos.py --help`，检查本机工具可用后再打开项目。安装时无需绑定影脉。

## 升级已安装的版本

在本机运行 Skill 内的 `python scripts/cineos.py release check` 查看平台版本，再用 `python scripts/cineos.py release download workbuddy` 或 `python scripts/cineos.py release download plugins` 下载并校验新包。用宿主原来的方式重新导入或加载新版本，项目继续使用原目录。

首次使用影脉生成服务前，另用 `generation capabilities` 检查媒体 Skill。媒体 Skill 的安装和更新也从 [影脉平台](https://scenespine.cn/skills/scenespine-media/install.md)获取。两套 Skill 独立发布，项目和 API Key 单独保存。
