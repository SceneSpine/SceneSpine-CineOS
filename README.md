# SceneSpine CineOS｜影脉影视引擎

**给你的 Agent 装上一套短剧片厂。**

CineOS 是面向 WorkBuddy、Codex 和 Claude Code 的本地优先影视创作工具。它将 SceneSpine Studio 的导演流程、分镜规范和制作工具带进你习惯的 Agent，让你通过对话从一句创意做到成片。

## 工作流

- **对话制作短剧**。从剧本、角色和场景设定，到分镜、关键帧、角色参考音色、视频、粗剪与 MP4 导出。
- **本地项目，跨会话续做**。把分镜、素材版本、生成任务和成片保存在项目目录。换一个对话后可以继续原项目。
- **本地只读导演板**。预览分镜，试听候选音色，比较镜头版本和审片。修改通过 Agent 对话完成。
- **按需接入生成渠道**。首次生成时选择影脉官方服务，或配置自有的生图和生视频 API。
- **可选视频超分**。先生成低分辨率视频审片，再把选定镜头交给后台超分，控制制作成本。

## 本机试用

项目处于早期开发阶段。安装与升级从 [影脉平台下载页](https://scenespine.cn/skills/cineos/index.html)获取，请看 [安装说明](install.md)。需要 Python 3.10 或更新版本。导出 MP4 需要系统安装 FFmpeg 和 ffprobe。

```sh
python skills/cineos/scripts/cineos.py project init ./film --title "我的短剧"
python skills/cineos/scripts/cineos.py project status ./film
python skills/cineos/scripts/cineos.py preview open ./film
```

一段时间后续做时，用 `project status` 打开原目录。导演板在本机浏览器中显示，项目修改由 Agent 调用 CLI 完成。

## 官方媒体渠道

影脉媒体 Skill 是独立发布的渠道工具。影脉音色和视频超分还需要开放平台部署相应接口。CineOS 先探测已安装版本及服务能力，只在需要时引导安装或升级。自接生图、生视频使用经过配置验证的 SceneSpine Open API 兼容接口。

## 许可证

见 [LICENSE](LICENSE)。

[SceneSpine 影脉](https://scenespine.cn)

开发者可运行 `python scripts/build_distribution.py --platform --output dist/platform` 生成平台展示页、带哈希的版本清单和分宿主安装包。发布时将目录内容放到 SceneSpine Web 的 `apps/web/public/skills/cineos/`。
