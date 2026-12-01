---
name: cineos
display_name: 影脉影视引擎
display_name_en: SceneSpine CineOS
description: 在本地制作和续做短剧，整理剧本、角色、场景、分镜、参考音色与成片，按需调用生图生视频和超分。
description_zh: 用对话制作短剧，在本地导演板看分镜和审片。
description_en: Make short films in your Agent with a local project and director board.
version: 0.5.0
author: 影脉科技（南京）有限公司
---

# SceneSpine CineOS

使用本 Skill 在本地制作或续做短剧：编写大纲与剧本、规划角色/场景/道具资产、拆解分镜与提示词、按预算生成音色/图片/视频/超分、抽帧审片、在本机只读导演板预览并导出成片。打开项目后，先通过本机工具读状态，再安排后续动作。

安装和升级以[影脉平台](https://scenespine.cn/skills/cineos/install.md)为准。升级时执行 `release check` 和对应宿主的 `release download`，再按宿主方式重新导入已校验的安装包。

本地导演板只读，**不需要绑定 API Key 也能打开**；只有实际生成才需要影脉账号或自接渠道凭证。

## 短剧专业手册（按阶段按需读取）

不要一次全部塞进上下文，进入对应阶段或画面触发时再读取对应手册：

| 阶段 / 触发条件 | 读取文件 | 核心内容 |
|---|---|---|
| 开工立项、规划全局、确定下一步 | [短剧五步总控](references/directing.md) | 立项规格询问、五步产物与交接门禁、建卡判据、省钱静态分流 |
| 按题材定调性、节奏、光影与禁忌 | [十二类短剧题材](references/drama-genres.md) | 甜宠/悬疑/职场/仙侠/恐怖/史诗/心理/末世/喜剧/青春/家庭/热血 |
| 拆小说成大纲、撰写或修改单集剧本 | [大纲与剧本规范](references/drama-script.md) | 两阶段大纲、集数换算、节拍密度、30 字红线、动机→行为、外化符号 |
| 把剧本拆成分镜、排场次/实体/接点 | [分镜拆解与连贯](references/drama-storyboard.md) | 摄影单元、站位距离朝向、180° 轴线、场次空间登记与带人建立图、`storyboard patch` |
| 写角色/场景/道具图、视频、音色提示词 | [生图视频音色提示词](references/drama-prompts.md) | 外观事实与禁用词、正反打两面、时序四位置、负向通道、六格音色 |
| 写近景/特写表演与微表情 | [16 种情绪词典](references/drama-emotions.md) | 外放版 vs 内敛版标尺、16 情绪×动作位速查、倾听与反应规则 |
| 画面含打斗/施法/追逐/调度/光影 | [进阶导演技法](references/drama-craft.md) | 按画面内容选运镜、禁用运镜、光四件套、过肩/高低差、动作调度 |
| 剧本审稿、提示词复核、生成后审片 | [审查与审片清单](references/drama-review.md) | 第一集生死线、人设对照、爽感分流、集级体检、抽帧九维核对 |
| 废片定位修改、接收用户图/音/风格图 | [废片诊断与素材收口](references/drama-diagnosis-and-intake.md) | 四类归因与最小补丁、高危动作三选一、素材分类落位与 6 层风格反推 |

## 环境自检与工具自安装

开始制作或需要生成/抽帧/导出前，先用 Python 3.10+ 运行（macOS 若系统默认 `python3` 低于 3.10，优先选用本机 Homebrew/内置 Python 3.10+ 解释器）：

```bash
python scripts/cineos.py env check
```

若检测到缺少依赖工具，**由 Agent 主动协助用户安装**（先确认再执行，不要把命令甩给用户自己折腾）：
- 缺少 `ffmpeg` / `ffprobe`：向用户说明导出与抽帧审片需要它，确认后执行 `env check` 返回的 `install_command`（如 `brew install ffmpeg` / `winget install Gyan.FFmpeg` / `sudo apt-get install -y ffmpeg`）。
- 缺少或需升级 `scenespine-media`（仅当用户选择影脉官方渠道时）：读取 [影脉媒体 Skill 安装说明](https://scenespine.cn/skills/scenespine-media/install.md) 并按宿主目录（项目 `.agents/skills/` 或用户 `~/.agents/skills/` / `~/.claude/skills/` / `~/.codex/skills/` / `~/.workbuddy/skills/`）自动下载安装到本机。

## 项目实体、风格与常用命令

- **设置项目风格与默认约束**：用 `project style <project> --style-prefix "..." --image-style-prefix "..." --negative-prompt "..."`（也可在 `storyboard write` JSON 顶层直接传入）。
- **分镜写入与自动化质检**：
  - 全量写入用 `storyboard write`（支持 `characters`、`locations`、`props` 与 `scenes` 及场次级 `staging`）；单镜微调优先用 `storyboard patch <project> <shot_id> <patch.json>`；单独更新场次空间调度用 `storyboard staging <project> --scene <scene_id> <staging.json>`，绑定带人建立图用 `asset bind-staging <project> --scene <scene_id> --view <view_id> --asset <asset_id>`。
  - 写完分镜或提交付费生成前，运行 `storyboard audit <project>` 检查分段时序总和、台词覆盖、朝向词、否定句、实体缺图与多人场次空间建立图缺失。
- **登记与采用资产**：
  - 外部/本地文件先 `asset add <project> <path> --kind <kind>` 再引用。
  - 给角色/场景/道具生图：`generation quote <project> image <character_id|location_id|prop_id> --request ...`，确认后 `asset adopt-entity <project> <character|location|prop> <entity_id> <asset_id>`。
  - 角色音色：`asset voice <project> <character_id> <asset_id>`；镜头视频采用：`asset adopt <project> <shot_id> <asset_id>`。
- **自动注入护栏（`generation quote`）**：
  - `auto_inject` 默认开启：自动前置项目级 `style_prefix`（视频）或 `image_style_prefix`（图片）；视频自动附带防糊/防闪烁/防水印/防字幕/防 BGM 负向约束（含台词额外防烧入字幕，无台词防乱开口；若本镜确需画面文字或配乐，可在 request 中显式传 `"on_screen_text": true` 或 `"allow_bgm": true`；需关闭自动注入传 `"auto_inject": false`）。
  - 携带角色音色参考生视频时，工具自动注入防复述试听样本的正负向保护，并自动汇集镜头关联角色定妆/音色、场次空间建立图（可用 `shot.staging_view` 指定机位或设为 `false` 关闭）、场景与道具首图（最多 16 项）。
- **抽帧审片与只读导演板（严禁自造分镜 HTML）**：
  - 视频生成下载后先执行 `film frames <project> <asset_id>` 抽取代表帧（默认 4 帧），用读图能力逐帧核对后再决定采用或返修。
  - **展示剧本、分镜、资产或成片一律使用 CineOS 内置导演板，严禁自己手写简陋的 `分镜表.html` 替代**。
  - **分宿主启动导演板**：
    - **WorkBuddy 等会回收同步终端子进程的宿主**：使用宿主常驻后台任务运行 `python scripts/cineos.py preview serve <project>`，从输出 JSON 取 `url` 直接在宿主预览面板打开。
    - **Codex / Claude Code 等终端型宿主**：优先以后台任务运行 `preview serve <project>`（或在允许脱离进程的环境运行 `preview open <project>`；若沙箱限制本地监听则向用户申请权限），拿到 `url` 后在系统浏览器或宿主面板打开。

## 生成渠道

影脉账号留到首次需要使用影脉官方生成服务时授权。默认展示影脉官方服务和自接渠道两项，允许生图与生视频分别选择（`generation choose`）。注册/取 Key 引导至 [API 密钥页](https://scenespine.cn/account/api-keys)，余额不足引导至 [影脉钱包](https://scenespine.cn/account/wallet)。

### 音色与超分

官方媒体 Skill 与平台 API 均具备对应能力时才开放。角色音色设计先用 `generation quote ... voice <character_id>` 生成试听候选；有成本优势时展示 1080p 直出与 480p/720p 生成后超分到 1080p 的实时估价（`generation estimate-upscale`），按选中的镜头版本独立提交超分。
