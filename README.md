# SceneSpine CineOS｜影脉影视引擎

**给你的 Agent 装上一套短剧片厂。**

CineOS（当前版本 `v0.5.0`）是面向 **WorkBuddy**、**Codex** 和 **Claude Code** 的本地优先影视创作 Skill / Plugin。它将 SceneSpine Studio 的导演流程、分镜规范和制作工具带进你习惯的 Agent，让你通过对话从一句创意做到成片。

## 核心能力

- **对话制作短剧**：从立项风格、剧本、角色/场景/道具三表，到分镜、提示词、关键帧、角色参考音色、视频、粗剪与 MP4 导出。
- **场次空间调度与带人建立图共用**：支持按场次登记 `scene.staging`（空间布局、180° 轴线、座次与机位）并绑定带人建立图，多机位生视频时自动协同挂载，降低多人同场站位漂移。
- **本地项目，跨会话续做**：分镜、资产版本、生成任务与成片均保存在本地项目目录，切换对话即可续做。
- **本地只读导演板**：提供剧本阅读、分镜时间线、运镜提取、场次空间调度、关联参考素材、资产三栏固定布局、成片连播与账号密钥引导，支持无 API Key 本地只读预览。
- **按需接入生成渠道**：支持绑定影脉官方 API Key（`~/.config/scenespine/api_key`）或兼容自有生图 / 生视频渠道。
- **可选视频超分**：先低分辨率审片，再将选中镜头提交后台超分，控制制作成本。

## 安装与使用

### Claude Code / Codex 插件安装
本仓库已内置 `.claude-plugin/plugin.json` 与 `.codex-plugin/plugin.json`，可直接按对应宿主插件目录导入，或将 `skills/cineos` 放入你的 Skills 目录。

### WorkBuddy / 平台发布包安装
完整安装与升级指南见：[影脉 CineOS 安装说明](https://scenespine.cn/skills/cineos/install.md)。

## 仓库结构

- `.claude-plugin/plugin.json` — Claude Code 插件清单
- `.codex-plugin/plugin.json` — Codex 插件清单
- `skills/cineos/SKILL.md` — Skill 主说明与触发入口
- `skills/cineos/references/` — 短剧专业手册与参考规范
- `skills/cineos/scripts/` — 本地项目状态、渠道调度、导出及只读导演板服务

## 许可证

见 [LICENSE](LICENSE)。

[SceneSpine 影脉](https://scenespine.cn)
