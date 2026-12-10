# 第四轮任务：出图和出视频分开选模型 + 接入中国区 HappyWan

接着前三轮做。先读 docs/ 下前三轮任务文档末尾的「进度记录」，了解现在的结构：compilers 注册表（scripts/compilers/registry.py）、AgnesCompiler / SeedanceCompiler、seedance_client、视频版本（takes）、追溯视图、评价、验证手册。

和前几轮一样：**从任务 1 开始一个接一个连续做完，中途不用停下来等我确认**。要拿主意的地方选最合理的方案先做，理由记进本文件末尾的「进度记录」。

这一轮**不改提示词措辞和规则正文**（提示词头重脚轻的问题我会自己先试，之后单独一轮处理）。

## 任务 1：出图模型和视频模型分开选

现在只有视频模型能选（项目顶栏、每镜下拉、系列默认），出图写死在 agnes-image-2.1-flash（run.py 里 MAX_STORYBOARD_REFS = 4 等也是按它写的）。要改成两个独立的下拉框，以后接别的出图模型只加一个注册项。

1. **注册表加「出图模型」一类**：每个模型声明种类（image / video）、显示名、参考图上限、支持的画幅和分辨率、是否已接入、单价（如有）。现在出图只有 Agnes 一项，把 MAX_STORYBOARD_REFS、参考图顺序规则、`<Picture n>` 写法等 Agnes 出图专属的东西收进出图编译器（和第二轮收视频编译器的做法一样）。
2. **下拉框**：
   - 项目顶栏：「🖼️ 出图模型」和「🎞️ 视频模型」两个下拉并排，各自只列自己种类的模型。
   - 每镜：出图模型、视频模型各一个小下拉（跟随项目 / 具体模型），批量勾选一起改。
   - 系列默认：圣经制作参数里加「出图模型」，网页上能改（改前备份，和现在改「视频模型」的做法一致）。
3. **作用范围**：出图模型管分镜图、构图预览（宫格）、画面推演、顺推重出、分镜清晰化的重画。角色卡和道具卡出图用系列默认的出图模型（不跟每镜走）。宫格自动打分、认脸用的对话模型不在这次范围内，保持现状。
4. **过期**：分镜图的出片记录和分项指纹带上出图模型和模型 ID。切出图模型和切视频模型一样：已有的分镜图不算硬过期，镜头板标「出图模型已切换」，由我决定要不要重出。
5. **追溯视图、镜头板、评价**：显示每张分镜图用的是哪个出图模型；评价导出里带上出图模型。
6. 验收：项目默认还是 Agnes 时一切不变——compare_agnes 3 822/3 822、片段拼接一致、各集 parse/lint/convert 不变、过期报告和之前一致。

## 任务 2：接入中国区 HappyWan（阿里云百炼）

HappyWan 是阿里云百炼的视频模型（也被称作万相 4.0）。**只接官方百炼接口，不接第三方中转站。**

官方文档：
- 英文：https://help.aliyun.com/en/model-studio/happywan-video-generation-api-reference
- 中文版在 help.aliyun.com/zh/model-studio/ 下同名页面，以中文版为准；两版说法不同的地方记进进度记录。
- 价格以百炼官方价格页为准。第三方中转站文档里写的官方价（标准版 480P/720P/1080P 每秒 ¥0.30/0.60/1.20）只能作参考，要去官方页核实。

我已知的要点（请对照官方文档逐条核实）：
- **地址**：`https://{WorkspaceId}.{region}.maas.aliyuncs.com`，中国区 region 用 `cn-beijing`。**不支持 dashscope.aliyuncs.com 域名。** 模型、地址、API Key 必须同一个地域，跨地域会失败。
- **模型**：`happywan`（标准）、`happywan-prime`（更快、能力相同，价格更高）。
- **创建任务**：`POST /api/v1/services/aigc/video-generation/video-synthesis`，请求头 `Authorization: Bearer <Key>`、`X-DashScope-Async: enable`（必须带，只支持异步）。
- **请求体**：`model`、`input.prompt`（最多 25 000 字）、`input.media`（数组，每项 `type` + `url`）、`parameters`。
- **media 类型**：`first_frame`、`last_frame`、`reference_image`（最多 50）、`reference_video`（最多 10，总长 ≤45 秒）、`reference_audio`（最多 10，总长 ≤45 秒）。**首尾帧和 reference_* 不能混用**（和 Seedance 一样，所以也分首帧模式和全能参考模式）。
- **parameters**：`reference_task_type`（auto/reference/edit/extend）、`resolution`（1080P 默认 / 720P / 480P，注意是大写 P）、`ratio`（adaptive 默认等）、`duration`（2–45 或 -1）、`audio`（默认 true）、`watermark`（默认 false）、`output_format`、`return_last_frame`。
- **素材格式**：图片和音频支持公网 URL 或 Base64（`data:{MIME};base64,...`）；视频只能 URL。图片每边 240–8000 像素、宽高比 ≤8:1、≤30MB；音频 wav/mp3、每段 2–45 秒、≤15MB。
- **提示词里引用素材**：英文文档写 "Image 1"、"Audio 1"，按各类型在数组里的顺序编号。中文文档怎么写（图1？图片1？）要核实，按中文文档来。
- **查询任务**：`GET /api/v1/tasks/{task_id}`，状态 PENDING / RUNNING / SUCCEEDED / FAILED / CANCELED / UNKNOWN；建议 15 秒轮询一次；task_id 只能查 24 小时。
- **结果**：`video_url` 24 小时内有效，必须立刻下载到本地。

要做的：
1. **客户端** scripts/happywan_client.py：提交、轮询、下载（临时文件 + ffprobe 校验 + 原子替换），重试、断电续跑（videos/.pending/）、按 provider 单独限速，做法和 seedance_client 一致。能共用的部分抽成公共基类，但不能改变 Seedance 和 Agnes 的行为。
2. **编译器** HappyWanCompiler：结构和 Seedance 几乎一样（两种模式、Base64 素材），从 SeedanceCompiler 复用写法（精简写法、片段带来源、编译提醒），只替换差异：素材引用写法、media 结构、参数名、参考图和参考音上限、分辨率写法、秒数范围。HappyWan 参考图上限高（50），按注册表决定一镜最多挂几张，先沿用 Seedance 的 9 张防指令过载，注册表里可调。
3. **注册表**：`happywan`、`happywan-prime` 两项，种类 video，单价按官方核实后的人民币价，估价公式按官方计费方式（按秒还是按 token，以官方为准）。下拉框、模型对照、花钱确认弹窗、镜头稿 `model:`、圣经「视频模型」都自动认它们。单镜秒数先按 4–15 收，和 Seedance 一致。
4. **设置页**：加「HappyWan（阿里云百炼）」一栏：API Key（打码显示）、Workspace ID、地域（默认 cn-beijing，可选其他地域）、模型 ID（留空用默认）。只存本地 web/config.json，也认环境变量（如 DASHSCOPE_API_KEY）。Workspace ID 没填时，这两个模型在下拉框里标「未配置」，能预览提示词，出片时给明确提示。
5. **出片记录**：和 Seedance 一样记模型、模型 ID、模式、分辨率、实际时长、task_id、请求时的提示词片段；视频版本（takes）、追溯视图、评价导出都要认 HappyWan。
6. **假客户端全流程**：仿照 scripts/checks/fake_seedance.py 写 fake_happywan.py，按官方文档逐条校验请求体（首帧和参考不混用、resolution 大写、Base64 写法、图片边长和宽高比、音频时长、素材数量、必带的请求头），跑通单镜（首帧模式和全能参考各一次）、批量、断网续跑。**不要调用真实接口。**
7. **验证手册**：在 docs/验证手册.md 末尾加一节「HappyWan」：开通条件（百炼开通、创建 Workspace、Key 和地域对应）、第一次试哪一镜（建议第 5 集 S08，480P，首帧模式）、估价、怎么判断成功、常见报错怎么查；再加一个可选对比：S02、S06、S08 用 HappyWan 出一组，和 Seedance 的组 2、组 3 放在一起评。

## 工作约束（和前几轮相同）

- 连续做完，每个任务单独提交。提交前自查：compare_agnes 3 822/3 822；片段拼接一致；Seedance 预览和改动前一致；selfcheck 各集 parse/lint/convert 不变、快照一致；过期报告和之前一致；fake_seedance、fake_happywan、eval_check、drafts_check、test_units 全部通过。
- 只有这几种情况停下来问我：要删除或覆盖我的数据；会让旧剧集不兼容；连续两次修不好同一个问题；必须花钱调 API 才能继续；官方文档读不到、关键参数无法确认。
- 会花钱的调用一律不自己跑，需要实测的写进验证手册。
- 不改提示词措辞和规则正文；Agnes 和 Seedance 的提示词输出必须和改动前逐字一致。
- 用中文写文档、注释和提交信息。
- 任务会跨多次对话：每个任务结束在本文件末尾「进度记录」写完成了什么、改了哪些文件、决定及理由、遗留问题、待我出片验证的项目。新对话先读记录再接着做。

## 进度记录

（每个任务结束后在这里追加）

### 任务 1：出图模型和视频模型分开选（2026-12-11 完成）

**做了什么**
- 注册表（scripts/compilers/registry.py）加 `IMAGE_MODELS`，每项声明 kind（image）、显示名、compiler、provider、model_id、参考图上限 max_refs、支持的画幅 aspects 和对应出图尺寸 sizes、integrated、price。现在只有 `agnes-image`（Agnes Image 2.1 Flash，4 张参考图）。视频模型各项补上 kind = video。查询函数：`image_normalize / image_get / image_label / image_public_list`，默认 `DEFAULT_IMAGE = "agnes-image"`。
- 出图编译器 scripts/compilers/agnes_image.py（`AgnesImageCompiler`）：分镜提示词（`storyboard_segments / build_storyboard_prompt / _kf_split / REF_ROLE_HINTS` 从 compilers/agnes.py 原样搬来，agnes.py 再导回去给老代码用）、参考图名额（max_refs）、挂图顺序（`collect_refs`）、画幅 → 尺寸（`size_for`）、出图调用（`generate / generate_to_file`，带 model_id）。以后接别的出图模型：注册表加一项 + 写一个同接口的类，在 `compilers.image_get` 里认一下 compiler 名。
- `compilers.image_for_scene(项目, 镜头)`：镜头 `image_model` > 项目 `meta.image_model` > agnes-image；`compilers.card_image_model`：角色卡、道具卡、场景卡用系列圣经的「出图模型」（不跟每镜走），不是系列剧的项目用项目级。
- 作用范围全部改走出图编译器：批量分镜（run.generate_storyboard）、单镜和顺推重出（server.storyboard_one）、构图预览（宫格）、画面推演、分镜清晰化的重画（sb_refine._redraw）、角色卡（run.generate_characters）、道具卡和场景卡（series.cards）。宫格自动打分、认脸用的对话模型没动。没接入的出图模型出图前就拦下，只能预览提示词。
- 过期：分镜图出图记录（storyboard/manifest.json）写 `image_model`、`image_model_id`；分项指纹 parts 加 `image_model` 一项（不算内容项）。`run.stale_report` 新增 `image_switched`：现有分镜图是别的出图模型（或别的模型 ID）出的，只标「出图模型已切换」，不算硬过期，由人决定要不要重出；「给旧记录补分项指纹」不补这类镜头。旧记录没写出图模型的一律当 agnes-image。系列层依赖（series_deps.json）加 image_model，旧记录没有这一项按 agnes-image 比，不误报。
- 网页：
  - 项目页「制作片子」顶栏：「🖼️ 出图模型」「🎞️ 视频模型」两个下拉并排，各自只列自己那一类；下一行「选中 N 镜：🖼️ 出图改成 / 🎞️ 视频改成」各自应用；每镜一行两个小下拉（跟随项目 / 具体模型），分镜图是别的出图模型出的会标出来。
  - 系列页标题栏加「🖼️」下拉：写回圣经制作参数「出图模型」，改前备份到 _history/（和「视频模型」同一套）。
  - 镜头板：每镜显示出图模型和视频模型；分镜图列有紫色「出图模型已切换」状态，出图模型和现在不同时写「由 X 出」。
  - 追溯视图：分镜栏标题写现在用的出图模型，图旁写「X 出的」（悬停看模型 ID），切过就标「出图模型已切换」。
  - 提示词预览弹窗显示出图模型。
- 评价：分镜图评价快照记出图模型（不再写死 agnes-image），视频版本记录加 `frame_image_model`（首帧分镜图是哪个出图模型出的），评价导出 JSON 和 CSV 多一列「出图模型」。
- 接口：`GET /api/image-models`、`GET /api/projects/<pid>/image-models`、`PUT /api/projects/<pid>/image-model`、`PUT /api/projects/<pid>/scenes/image-model`、`PUT /api/series/<name>/image-model`（web/model_routes.py）。
- 圣经制作参数加「出图模型」（docs/设定圣经模板.md 补了说明），转换时写进项目 meta.image_model；网页上给项目或某镜单独选过的（`image_model_web`）重新转换时保留。
- 新检查 scripts/checks/image_model_check.py：临时副本 + 运行时加一个假出图模型（参考图上限 2、模型 ID fake-image-1）+ 假出图接口，走一遍切换、单镜出图、宫格、推演（含设为分镜）、清晰化重画、角色卡、项目级切换和恢复、评价导出、圣经参数读写、系列层不误报。不调真实接口。

**改了哪些文件**：scripts/compilers/{registry.py, __init__.py, agnes.py, agnes_image.py（新）}、scripts/{run.py, continuity.py, deps.py, sb_refine.py, series.py, evaluations.py, agnes_client.py}、web/{server.py, model_routes.py, storyboard_routes.py, trace_routes.py, eval_routes.py}、public/{index.html, series.html, board.html, trace.html}、scripts/checks/image_model_check.py（新）、docs/设定圣经模板.md。

**决定及理由**
- `<Picture n>` 不进出图编译器：任务里说它是 Agnes 出图专属，核对代码后它其实是 Agnes **视频** reference 模式的写法（compilers/agnes.py 的 reference_segments），agnes-image 的分镜提示词用的是「参考图依次是…」「第 n 张参考图」这样的序数写法，没有编号标记。所以出图编译器收的是序数写法所在的分镜提示词函数，`<Picture n>` 留在视频编译器。
- 分镜提示词函数原样搬家、函数源码一字不改：deps.template_version 按 build_storyboard_prompt 的源码算模板版本，改一个字所有分镜都会报「模板措辞改了」。已核对搬家前后模板版本哈希一致（40d483a99c85），13 个项目没有因模板报软过期的分镜。
- 出图模型不进总指纹（sig）：进了的话已有分镜图全部对不上；切换由单独的 image_switched 报，和切视频模型的处理一致。
- run.MAX_STORYBOARD_REFS 名字保留（= 4），给老代码和外部脚本用；实际名额都从出图编译器的 max_refs 取。
- 角色卡、道具卡、场景卡用系列默认出图模型：卡片是整部剧共用的，跟某一镜走没有意义。
- 项目页模型下拉改成按内容宽度：theme.css 的 `select{width:100%}` 让每个下拉各占一整行（以前的视频模型下拉也是这样），加了 `#model-bar select, .scene-vmodel select` 的覆盖。改完用无头 Edge 截图看过项目页、镜头板、追溯视图、系列页。

**遗留问题**
- 剧集转换时写进 keyframe 的「参考图依次是…」按**系列默认**出图模型的名额截（现在都是 4 张）。网页上给某一镜单独换成名额不同的出图模型时，这句话不会跟着变，挂上去的参考图张数和这句话可能对不上。现在只有 agnes-image，不影响；接第二个出图模型时再处理（比如这句改到编译时按名额生成）。
- 镜头稿 `model:` 字段只管视频模型，镜头稿里没有给单镜指定出图模型的写法（只能在网页上选）。

**待出片验证**：无（这次只改了选择和记录，默认仍是 agnes-image，出图请求和以前一样，只是多传了一个和默认值相同的 model 参数）。
