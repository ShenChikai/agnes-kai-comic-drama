# 🎥 AgnesKai 漫剧生成器

> 基于 [vvlife/agnes-comic-drama](https://github.com/vvlife/agnes-comic-drama) 二次开发，使用 [Agnes AI](https://platform.agnes-ai.com) 全模态 API 生成 AI 漫剧。

**剧本 → 角色卡 → 分镜关键帧 → 图生视频 → 配音 / 原声 → 多轨剪辑 → 成片**，本地一站式完成，也支持按集制作系列剧。

---

## 🧬 为什么要 fork

原项目把「一句话生成 AI 漫剧」这条流程完整地搭了起来，是个很好的起点。在用它尝试做连续漫剧的过程中，我遇到了几个问题，于是在它的基础上继续改：

1. **模型下线。** 原项目使用的 `agnes-2.0-flash` 和 `agnes-video-v2.0` 已经下线，需要迁移到新模型才能继续使用。
2. **多集之间难以保持一致。** edge-tts 配音和画面里的口型对不上；每次出图角色的样子都会有差异，做到后面几集，同一个角色可能前后不像。
3. **画面细节不好控制。** 人物容易画成正面站立、道具在两只手之间来回换、中式器物被画成西式样式。这些问题需要一镜一镜试出写法，我把试出来的经验整理了下来。

这个 fork 的目标是：在原项目的基础上，让它更适合做一部多集的连续漫剧。

---

## 主要改动

### 🔄 迁移到新模型
文本改用 `agnes-3.0-flash`，视频改用 `agnes-video-2.5-flash`，剧本结构相应调整为 v2，让整条流程在新模型上可以正常运行。

### 📚 系列剧流水线
为多集制作加了一套流程（`scripts/series.py`），目的是让各集的角色、道具和设定保持一致：

- 以一份**设定圣经**作为唯一来源，角色定妆、性格、音色、道具形制与辨认标记、专有名词的最早出场集数，都由程序从圣经里读取，不在每集剧本里重复手抄；
- 全剧共用一套角色卡和道具卡，每集生成项目时复制进去；
- 按[镜头展开格式](docs/镜头展开格式.md)写好剧本后，用 `convert` 生成该集项目；
- `lint` 会在生成之前检查一些常见问题，比如内心独白归属、露脸、机位、禁用词、台词字数、专有名词是否提前出现，尽量在出视频之前发现错误。

### 📖 开源《漫剧剧本规则》
[docs/漫剧剧本规则.md](docs/漫剧剧本规则.md) 是制作过程中积累下来的写作规则，目前有 30 多条，覆盖台词、分镜画面、动作与视频、生产流程几个方面。例如：

- 台词每秒大约放多少字合适，内心独白什么时候适合改成自言自语；
- 第一帧是背影的镜头，为什么人物转身后容易变样；
- 怎样写清道具在哪只手上，侧身镜头的左右手怎么描述；
- 三人同框时，为什么衣服容易串到别人身上；
- 关键音效为什么要留出没有人声的时间。

多数规则附有实际出问题的镜头作为例子，文档会随着制作持续更新。希望对同样在做 AI 漫剧的人有一点参考价值。

### 👀 界面与预览
- **悬停放大预览**：在分镜图、分镜视频、角色定妆图上停留片刻，会放大到屏幕中央，移开后收回，方便快速查看。
- **剪辑器预览**：字幕按句显示，倍速、音量、静音调整后可以直接在预览中听到和看到，检查面板放进了预览区。
- **移动端布局**：镜头列表会根据可用宽度自动调整，窄屏下分镜图和视频并排在上、文字内容在下，在手机浏览器里也能正常查看和操作。目前主要适配了制作页，其他页面仍以桌面端为主。
- **导出格式**：视频统一为 yuv420p，音频为 48kHz / 256k，在手机和常见平台上兼容性更好。

### 🗣️ 原声模式
可以选择保留 Agnes 视频自带的人声和音效，口型与画面一致；各镜之间做交叉淡化和响度标准化，减轻不同镜头音量差异较大（实测相差近 30 dB）的问题。

### 🎯 分镜改进
分镜参考图优先使用角色三视图，提示词中把主体和机位放在前面，减少人物正面站立的情况；新增「国风厚涂」画风。

### 🎙️ 辅助工具
`voice_profile.py` 用于测量角色音色，`voice_normalize.py` 用于变调校正；`print_lines.py` 按镜头打印台词并计算每秒字数，便于检查台词密度。

---

## ✨ 特性

- 🎬 **全流程** — 一键从主题到成片，自动执行所有步骤
- 🎨 **多风格** — 三渲二国风、水墨、赛博朋克、日系动漫、古风权谋写实、国风厚涂
- 🎭 **多类型** — 仙侠、宫斗、江湖、都市
- 🔊 **两种声音方案** — 保留视频原声（口型同步），或 edge-tts 配音 + 合成环境音
- 📚 **系列剧** — 设定圣经驱动的分集流水线，角色、音色、道具、专有名词全剧统一
- 📊 **实时进度** — Web UI 可视化进度条 + 实时日志
- 🔧 **续跑支持** — Checkpoint 机制，失败后不重做已完成步骤
- 🎞️ **多轨剪辑器** — 时间轴拖拽排序、逐镜裁剪、音轨静音 / 独奏 / 音量、换配乐、字幕显隐、AI 剪辑助手、实时预览
- 🔍 **悬停预览** — 分镜与角色卡悬停放大到屏幕中央
- 📱 **移动端布局** — 窄屏下镜头列表自动改为上下排列
- 📖 **剧本规则** — 制作中积累的漫剧写作规则，持续更新
- 🔒 **本地配置** — API Key 仅保存在本地

---

## 🚀 快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
```

> 视频拼接需要本地安装 [FFmpeg](https://ffmpeg.org/)。

### 2. 获取 API Key

前往 [platform.agnes-ai.com](https://platform.agnes-ai.com) 注册，获取 API Key。

### 3. 启动 Web 服务

```bash
cd web
python server.py --port 7788
```

打开浏览器访问 **http://127.0.0.1:7788**，点击 ⚙️ 设置填入 API Key，即可开始生成。

> **Windows 用户**：请先设置 `PYTHONUTF8=1`（PowerShell：`$env:PYTHONUTF8=1`），否则中文路径和日志可能报编码错误。

### 4. 命令行方式（可选）

```bash
export AGNES_API_KEY="sk-your-key-here"
cd scripts
python run.py --theme "少年剑仙三年归来" --style "三渲二国风" --genre "仙侠" --duration 15
```

### 5. 系列剧流水线（可选）

格式说明见 [docs/镜头展开格式.md](docs/镜头展开格式.md)。

```bash
python scripts/series.py lint    output/<系列名> 1      # 检查第 1 集（all = 全部，含跨集统计）
python scripts/series.py convert output/<系列名> 1      # 生成 / 更新第 1 集项目
python scripts/series.py cards   output/<系列名>        # 出全剧角色卡和道具卡
```

---

## 📁 项目结构

```
.
├── SKILL.md                  # 技能定义
├── README.md                 # 本文件
├── requirements.txt          # Python 依赖
├── print_lines.py            # 按镜头打印台词与每秒字数（-l 列出项目）
├── docs/
│   ├── 漫剧剧本规则.md        # 剧本写作实测规则
│   └── 镜头展开格式.md        # 系列剧镜头展开稿格式
├── scripts/
│   ├── agnes_client.py       # Agnes API 封装（文本 / 图像 / 视频）
│   ├── run.py                # 命令行全流程入口
│   ├── series.py             # 系列剧流水线
│   ├── voice_profile.py      # 音色测量
│   ├── voice_normalize.py    # 变调校正
│   └── supabase_storage.py   # Supabase 持久化（Vercel 用）
├── web/
│   ├── server.py             # Flask Web 后端
│   └── config.json           # 本地配置（API Key，git 已忽略）
├── public/
│   ├── index.html            # 前端 SPA（生成器）
│   ├── editor.html           # 多轨剪辑器
│   └── result.html           # 成片展示页
├── api/                      # Vercel Serverless 版本（原项目，未同步本 fork 的改动）
└── vercel.json               # Vercel 路由配置
```

生成的项目默认保存在 `~/.qclaw/workspace/output/`。

---

## 🔧 配置

API Key 优先级（从高到低）：

1. **Web UI 设置页**（保存到 `web/config.json`）
2. **环境变量** `AGNES_API_KEY`
3. **OpenClaw 配置** `~/.qclaw/openclaw.json`

邮件配置（可选）：
- `RESEND_API_KEY` — Resend API Key
- `EMAIL_FROM` — 发件人地址

---

## 🎬 生成流程

| Step | 内容 | 模型 / 工具 |
|------|------|-------------|
| 1 | 📝 剧本生成 | agnes-3.0-flash |
| 2 | 🎨 角色三视图卡 | agnes-image-2.1-flash |
| 3 | 🖼️ 分镜关键帧 | agnes-image-2.1-flash |
| 4 | 📹 图生视频 | agnes-video-2.5-flash（720P） |
| 5 | 🎙️ 配音 / 原声 | 视频原声 或 edge-tts（本地） |
| 6 | 🎚️ 音频混音 | FFmpeg（本地） |
| 7 | 🎬 成片拼接 | FFmpeg（本地） |

> 各模型的免费额度以 Agnes 平台当前政策为准（`agnes-video-2.5-flash` 目前为限时免费）。

---

## 🎞️ 多轨剪辑器

生成完成后，可从生成器打开 **多轨剪辑器**（`/editor.html?project=<项目ID>`）对成片进行精细化剪辑。

- **时间轴编辑** — V1 视频轨拖拽排序，逐镜裁剪入点 / 出点
- **多音轨** — 配音 / 场景音 / 音乐各自独立裁剪、静音、独奏、调音量，可从曲库换配乐或上传自定义音乐
- **字幕轨** — 与视频逐镜对齐，按字数逐句显示，支持单段显隐与全局 CC 开关
- **实时预览** — 按当前顺序 / 裁剪 / 静音 / 倍速实时连放整片，时间轴播放头同步移动
- **AI 剪辑助手** — 右下角 🤖 浮窗，用自然语言指挥剪辑（如「把第 2 段视频缩短到 3 秒」）
- **导出** — 弹窗实时显示进度与日志，完成后跳转成片页，可下载或复制预览链接

---

## 🧩 API 说明

| 用途 | 模型 | 说明 |
|------|------|------|
| 文本生成 | `agnes-3.0-flash` | 剧本、音效描述、AI 剪辑助手 |
| 图像生成 | `agnes-image-2.1-flash` | 文生图 + 图生图（多图参考） |
| 视频生成 | `agnes-video-2.5-flash` | 首帧图生视频，异步任务，仅 720P |

Base URL: `https://apihub.agnes-ai.com/v1`

---

## 🌐 部署

### 本地 / 服务器

```bash
# 服务器需安装中文字体
apt-get install -y ffmpeg fonts-wqy-zenhei fonts-wqy-microhei
pip install -r requirements.txt

nohup python3 web/server.py --host 0.0.0.0 --port 8080 > /tmp/agneskai.log 2>&1 &
```

### Vercel

`api/` 下的 Serverless 版本沿用原项目代码，仍调用已下线的旧模型，暂不可用。

---

## ⚠️ 注意事项

- **RPM 限制**：免费账户 20 次 / 分钟，生成过程自动限流
- **视频生成**：异步任务，查询结果用 `video_id`（不是 `task_id`）；首帧图必须是公网可访问的 URL
- **视频时长**：每镜 4–12 秒，画幅跟随首帧图片
- **图生图**：`image` 参数必须放在 `extra_body` 中
- **角色一致性**：通过 Agnes Image 多图参考（最多 4 张角色卡）

---

## 📜 License

MIT

---

## 🙏 致谢

- [vvlife/agnes-comic-drama](https://github.com/vvlife/agnes-comic-drama) — 本项目的原始项目
- [Agnes AI](https://platform.agnes-ai.com) — 全模态 API
- [FFmpeg](https://ffmpeg.org/) — 视频处理
- [edge-tts](https://github.com/rany2/edge-tts) — 语音合成
