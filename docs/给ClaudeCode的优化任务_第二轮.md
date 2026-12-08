# 第二轮任务：视频模型切换 + Seedance 接入 + 第一轮遗留问题

接着 docs/给ClaudeCode的优化任务.md（第一轮，阶段 0–7 已完成）做。先读第一轮文档末尾的「进度记录」，了解现在的结构：scripts/compilers/（AgnesCompiler、SeedanceCompiler、units）、scripts/continuity.py、scripts/deps.py、web/storyboard_routes.py、public/board.html。

和第一轮一样：**从任务 1 开始一个接一个连续做完，中途不用停下来等我确认**。遇到要拿主意的地方选最合理的方案先做，把理由记进本文件末尾的「进度记录」。

## 任务 1：修第一轮的遗留问题

1. **Seedance 运镜裁剪的 bug**（scripts/compilers/seedance.py 的 `one_camera`）：去掉多余运镜时会留下残句（「镜头缓慢推近后转为摇镜」变成「镜头缓慢推近后为」），而且 `camera.replace("转", "")` 会删掉 camera 里所有的「转」字（「转身」也被删）。改成按分句处理：去掉包含多余运镜的整个分句或连接短语，保留其余文字。补几个测试用例（含「转身」「转为特写」「推近后摇向门口」等）。
2. **圣经裁剪把「主线」整节排除**（scripts/bible_context.py 的 EXCLUDE_WORDS）：暗线、分卷表照旧排除；「主线」里有主角的长期目标和动机，写稿 AI 需要知道。改成带主线的精简版：优先取到本卷为止的部分，取不到就取这一节的第一段或前 N 字，放常驻层；在网页条目列表里能看到、能勾掉。
3. **关键词分类的意外排除**：分类靠标题里含不含某些词（子串匹配），以后我新加的章节标题碰巧含「主线」「暗线」等字样会被悄悄排除。改成：标准模板里的章节标题照旧按规则分类；不是标准标题、却因关键词被排除的章节，在组装结果里给一条醒目的提醒，列出章节名。
4. **画风名按对象身份查**（seedance.py 里 `next(k for k, v in R.STYLE_PRESETS.items() if v is style_info)`）：改成显式传画风名，不靠 `is` 比较。
5. **路径参数没校验**：web/storyboard_routes.py 推演接口的 `src`、各接口的 `sid`、`file` 等拼进文件路径的参数，统一校验（镜号只允许 `S\d+` 这类格式，文件名用 `.name` 且必须在预期目录内）。README 里有部署到服务器监听 0.0.0.0 的写法，所以要补上。顺带检查 server.py、series_routes.py 里同类参数。

## 任务 2：视频模型切换（下拉框）

现在选模型的链路是：镜头稿 `model:` → script.json 的 `video_model` → 项目 meta.video_model（convert 时从圣经「视频模型」写入）→ 默认 agnes。只能改文件，网页上没有入口。要加：

1. **项目级下拉框**：项目页顶部加「视频模型」下拉（Agnes / Seedance 2.5 / Seedance 2.5 Flash），写进 meta.video_model，立刻生效。
2. **镜头级下拉框**：每镜一个小下拉（跟随项目 / Agnes / Seedance 2.5 / Seedance 2.5 Flash），写进 script.json 的 video_model。批量操作：选中几镜一起改。
3. **剧集页**：系列的默认视频模型也能在网页上改（写回圣经制作参数「视频模型」，改之前备份，和现有修改圣经的做法一致）。
4. **做成通用注册表**：模型列表从 compilers 注册表读，不在前端写死，以后加 MiniMax H3 之类只加一个 compiler。每个模型在注册表里声明：显示名、秒数范围、是否支持参考音、参考图上限、是否已接入、单价（用于估算）。
5. **显示**：「🔍 视频提示词」按当前选择的模型编译；镜头板每镜显示用的是哪个模型；还没接入或没配 Key 的模型在下拉里标出来，选了能预览提示词，出片时给明确提示。
6. **切换模型和过期的关系**：切模型后已出的视频不算硬过期（它本身没坏），在镜头板上标「模型已切换：现有视频是 Agnes 出的」，由我决定要不要重出。切换只影响之后出的视频。
7. 写稿时按模型取规则（第一轮阶段 3 已做）要跟着同一个设置走：项目或镜头切到 seedance，提示词谱和 lint 用 seedance 那套。

## 任务 3：接入 Seedance 2.5

参数依据 BytePlus（火山引擎国际版）文档：https://docs.byteplus.com/docs/en/modelark/seedance-2-5.md 。先完整读一遍（页面很长，分段读完）。我已知的要点：
- 接口：`POST https://ark.ap-southeast.bytepluses.com/api/v3/contents/generations/tasks`（国际版）。国内火山方舟地址不同，做成可配置，默认填国内方舟地址，具体以方舟文档为准；读不到的标 TODO。
- 模型 ID：`dreamina-seedance-2-5-260628`（2.5）、`dreamina-seedance-2-5-flash-261115`（Flash，只出 480p/720p，便宜，适合草稿）。
- content 数组里放 `text`、`image_url`、`video_url` 等，用 role 区分：`first_frame`、`last_frame`、`reference_image`、`reference_video`、`reference_audio`。参考音频的 content 类型文档示例里没看到，要核实。
- **用首帧出视频时 ratio 必须是 `adaptive`**。
- 时长 4–30 秒或 -1；2.5 最多 30 图、10 视频、10 音频，参考音频和视频合计 ≤30 秒；Flash 是 10/5/5。
- 还有 `generate_audio`、`omni_reference_task_type`（auto/reference/edit/extend）、`output_format`、`watermark`；没看到参考强度参数。
- **示例只用公网 URL 和 `asset://` 素材 ID，没看到 base64。** 而现在清晰化过的分镜图、参考音都是 base64 发给 Agnes 的。要解决上传：先查文档有没有素材上传接口（`asset://` 的来源）；没有的话用项目里已有的 scripts/supabase_storage.py 传到公网再给 URL。两种都做不了就停下来问我。

要做的：
1. 新建 Seedance 客户端（和 agnes_client.py 同级），提交任务、轮询、下载；失败重试和限流沿用现有视频队列的做法，按 provider 分开限速。
2. SeedanceCompiler 的 `video_request` 去掉 NotImplementedError，按上面的格式组装真实请求；参考图上限按注册表里的模型区分。
3. 设置页加 Seedance 的 API Key 和接口地址，和 Agnes Key 一样只存本地 config.json。
4. **花钱保护**：批量出片前弹窗显示要出几条、总秒数、按注册表单价估算的费用，我确认才开始；单镜出片也显示估算。
5. 秒数：单镜继续限 4–15 秒（我的镜头每镜 4–12 秒，超过 15 秒一般该拆镜）。生成单元（同场景正反打合成一个请求）的上限可以单独配置，先默认 15，留开关以后放到 30。
6. 出片记录里写清用的哪个模型、模型 ID、实际时长，过期指纹里带上模型 ID。
7. **不要自己调用真实接口测试**。用假客户端（模拟提交、轮询、返回一个本地视频文件）跑通全流程。第一次真实调用由我在网页上点，把「建议第一次试哪一镜、怎么判断成功」写进进度记录。

## 任务 4：让 Seedance A/B 测的是真正的 Seedance 写法

现在 SeedanceCompiler 的正文来自镜头稿的 motion，而现有镜头稿都是按 Agnes 规则写的（每秒 18–25 字），所以第一轮准备的「Agnes 写法 vs 精简写法」对比，其实是「Agnes 写法 vs 压缩过的 Agnes 写法」。要补：
1. 确认分层写和一步写在 model=seedance 时，提示词谱确实不带那 13 条 Agnes 专属规则，motion 的字数要求换成 Seedance 的写法（按阶段写、每段一两件事、一种运镜）。如果提示词谱里还没有 Seedance 版的 motion 写法说明，按第一轮 docs/外部参考解构.md 里 Seedance 的条目补上，标〔模型:seedance〕〔待验证〕。
2. 支持「同一集按另一个模型重写一份」：把某一集复制成一份 model=seedance 的变体镜头稿（另存，不覆盖原稿），用于 A/B。
3. 更新进度记录里的「待我出片验证」清单：区分三组——Agnes 原稿在 Agnes 上、Agnes 原稿编译后在 Seedance 上、Seedance 规则重写的稿在 Seedance 上。

## 工作约束（和第一轮相同）

- 连续做完，每个任务单独提交，提交前自查：跑 scripts/checks/selfcheck.py 和 scripts/checks/compare_agnes.py（Agnes 提示词必须仍然 3 822/3 822 逐字一致，项目默认模型还是 agnes 时什么都不能变）、所有剧集 parse/lint/convert 不变、过期报告和之前一致。
- 只有这几种情况停下来问我：要删除或覆盖我的数据；会让旧剧集不兼容；连续两次修不好同一个问题；必须花钱调 API 才能继续；素材上传方案定不下来。
- 会花钱的调用一律不自己跑，需要实测的写进「待我出片验证」，注明跑什么、几次、预计多少钱（Seedance 2.5 和 Flash 分开估）。
- 外部信息查不到或不确定的，按能确认的做，代码留 TODO，记进进度记录。
- 用中文写文档、注释和提交信息；改规则先改 docs/漫剧剧本规则.md 再同步提示词谱。
- 这个任务会跨多次对话：每个任务结束在本文件末尾「进度记录」写完成了什么、改了哪些文件、决定及理由、遗留问题、待我出片验证的项目。新对话先读记录再接着做。

## 进度记录

（每个任务结束后在这里追加）

### 任务 1：修第一轮的遗留问题（2026-12-09，完成）
- **完成**：
  1. `one_camera` 按分句处理：只讲多余运镜的分句整句去掉；和第一种运镜同在一个分句里的，连同前面的连接短语（后转为、然后、再、时……）、修饰词和后面的宾语一起去掉；不含运镜的分句一字不动（「转身」不再被删）。新增 scripts/checks/test_units.py，9 个用例（含「转身」「推近后转为特写」「推近后摇向门口」「转身时摇向门口」等）。
  2. 圣经裁剪不再整节排除「主线」：放常驻层，键「主线:<标题>」，网页条目列表里能看到、能勾掉，悬停看取法。精简办法：逐条按分句截到本集为止（第N集、第N卷、卷N、第65、71卷、第24—25卷都认，卷号按分卷表换算成集数）；条目里写「才揭」「真相」之类、又没到揭晓集数的整条只留加粗小标题；整节没写集数卷数的取第一段（前 300 字）；最多 800 字。破禁修仙第 5 集带 394 字（「表面」「时间快慢」整条，「为什么落进周拾的身子」只留标题，「首徒」截到化神篇之前），第 700 集多带出「真相（第675集）」一条；暗棋第 3 集五条主线都只留标题和开头。
  3. 关键词分类的意外排除：定义了「标准标题」（去掉编号、括号说明和冒号后的副标题后，以 全剧总纲/定妆描述/角色定妆描述/出图补充/道具出图补充/分镜短描述/风格参考/暗线/分卷表 开头）；不是标准标题却因关键词被排除的（例：「2.10 人物暗线速查」），照样不带，但组装结果的 warnings 里醒目提醒并列出章节名（剧集页圣经体检里显示）。现有三部圣经没有这种章节，不报。
  4. Seedance 画风名改成显式传：`video_request(..., style_name=)`；没传时按项目配置读（`run.project_style`，逻辑从 web/server.py 挪过来，server 转调），不再拿 style_info 对象去 STYLE_PRESETS 里按 `is` 反查。
  5. 路径参数校验（新增 web/safe_paths.py）：`before_request` 统一查 URL 里的 `<sid>`（S+数字）、`<project_id>/<pid>/<job_id>`（字母数字下划线连字符，不能有点和斜杠）、`<cid>/<xid>`（C/X+数字），不合格 400；推演接口的 `src`、`target`、`sid` 查镜号，`file` 只取文件名且必须在 storyboard/_derive/ 里；人物字幕位置接口的 `sid` 也查。server.py、series_routes.py 里 5 处 `str(target).startswith(str(dir))` 改成解析后 `relative_to` 判断（前缀判断会把「/a/proj2」当成「/a/proj」里面）。用测试客户端试了 `..`、`..%5C`、`S02x`、`../../meta.json` 等都被拦下，正常请求照常 200。
- **改了哪些文件**：scripts/compilers/seedance.py、scripts/compilers/agnes.py（video_request 多收一个不用的 style_name）、scripts/bible_context.py、scripts/prompt_builder.py（带上 Context 的提醒）、scripts/run.py（project_style、style_key、video_request 透传画风名）、web/server.py、web/series_routes.py、web/storyboard_routes.py、web/safe_paths.py（新）、public/series.html（条目悬停显示取法）、scripts/checks/test_units.py（新）、docs/设定圣经模板.md、docs/漫剧剧本规则.md（四·系列剧流水线那条改成主线带精简版）。
- **决定及理由**：
  - 主线截断用「分句 + 集数/卷号」而不是让模型摘要：不花钱、可复现、网页上看得到截了什么。代价是没标集数的剧透句截不掉，所以圣经模板里加了一句「主线每条后面的剧情标上集数或卷号」。「才揭/真相」类关键词是兜底，宁可多截。
  - 「篇一」「第2季」这类不换算（篇和季跟集数没有固定对应），不当作未来剧情的依据。
  - 非标准标题仍然排除（而不是改成默认带）：改成带会让含「暗线」字样的新章节把后面的剧情带进去，更危险；提醒 + 手动勾回足够。
  - 路径校验放在 `before_request` 一处，不在每个视图里各写一遍，以后新加的接口只要参数名用 sid/pid/project_id 就自动受保护。
- **自查**：test_units.py 全过；compare_agnes 3 822/3 822 逐字一致；selfcheck 所有剧集 parse/lint/convert 和之前一样（破禁修仙第 1 集那 6 镜是第一轮记录过的临时目录造成的假差异），提示词快照 24/24 一致（整本模式不受影响）；pojin_ep01–09 过期报告和第一轮基线一样。
- **遗留问题**：主线精简只在「裁剪模式」（梗概写了声明字段）下生效；你的梗概还没补字段，现在复制提示词仍带整本圣经（整本模式本来就带主线全文和暗线，第一轮就是这样，不动）。
- **待我出片验证**：无（不涉及生成）。

### 任务 2：视频模型切换（下拉框）（2026-12-09，完成）
- **完成**：
  1. **注册表** scripts/compilers/registry.py：每个模型声明显示名、规则族（agnes / seedance）、编译器、出片客户端、模型 ID、单镜秒数范围、生成单元秒数上限、支不支持参考音、参考图和参考音上限、接没接入、单价（估价用）。现在有 Agnes、Seedance 2.5、Seedance 2.5 Flash 三项；以后加 MiniMax H3 只加一项 + 一个 compiler。compilers.get / model_of、series.py 的秒数范围和 lint 规则集、prompt_builder 的写稿规则、units.py 的合并条件全部改成查注册表，不再写死 "seedance"。
  2. **项目页**：顶部「🎞️ 视频模型」下拉（写 meta.video_model + video_model_web，立刻生效；「↩ 跟随圣经」恢复）；每镜一个小下拉（跟随项目 / Agnes / Seedance 2.5 / Flash，写 script.json 的 video_model + video_model_web）；每镜一个勾选框，顶部「选中 N 镜改成 … 应用」批量改。没接入、没配 Key 的模型在下拉里标「（未配 Key）」「（未接入）」，标出约多少钱一秒；项目选了没配 Key 的模型，顶栏黄字提示「可以预览提示词，出片会被拦下」。
  3. **剧集页**：标题旁「🎞️」下拉改系列默认模型，写回圣经制作参数「视频模型」（先备份到 _history/；表里没有这一行就加在表末）。
  4. **显示**：「🔍 视频提示词」按这一镜当前选的模型编译，弹窗里显示视频模型、估算费用；模型不能出片时第一条警告写明原因。镜头板每镜显示模型名。
  5. **切模型和过期**：视频指纹记录新增 video_model、model_id、出片时间（旧记录没有 = Agnes 出的）。stale_report 新增 switched：现有视频的模型和现在选的不一样 → 不算硬过期也不算软过期，镜头板视频格标紫色「模型已切换：现有视频是 Agnes 出的，现在选的是 Seedance 2.5」，项目页该镜也标出来。「给旧记录补分项指纹」跳过这些镜头（补了就丢了「是哪个模型出的」）。
  6. **写稿规则跟着同一个设置走**：优先级 网页给这一镜选的 > 镜头稿 `model:` > 网页给这一集选的 > 圣经「视频模型」，出片（compilers.model_of）、lint（series.Episode）、写稿提示词（prompt_builder.video_model，带集号读项目设置）三处一致。重新转换时网页选的项目级、镜头级模型都保留（和已有的 video_mode 保留做法一样）。
  7. 新接口集中在 web/model_routes.py：GET /api/video-models、GET /api/projects/<pid>/video-models、PUT …/video-model、PUT …/scenes/video-model、PUT /api/series/<name>/video-model、POST …/video-estimate（任务 3 的花钱保护用）。
- **改了哪些文件**：新增 scripts/compilers/registry.py、web/model_routes.py；改 scripts/compilers/{__init__,seedance,units}.py、scripts/series.py（注册表、web_model_overrides、set_param_text、convert 保留网页选择）、scripts/prompt_builder.py、scripts/layered.py、scripts/run.py（record_video_sig 记模型、recorded_video_model、stale_report 的 switched、adopt_parts 跳过切换过的）、web/server.py（has_provider_key、seedance_settings、预览带模型信息、注册模型路由）、web/storyboard_routes.py、public/index.html、public/series.html、public/board.html、docs/设定圣经模板.md、docs/镜头展开格式.md、docs/漫剧剧本规则.md。
- **决定及理由**：
  - 网页上选的模型单独记一个 `video_model_web` 标记：convert 会用圣经重写 meta.video_model、用镜头稿重写 script.json，不打标记的话网页选择一转换就没了。
  - 镜头级网页选择优先于镜头稿 `model:`：网页是最后的操作，而且 convert 本来就保留网页选择，两处说法一致。要以镜头稿为准，在下拉里选「跟随项目」即可。
  - 有视频在出的项目不让改镜头级模型（409），避免批量出片正读 script.json 时被改写。
  - 「模型已切换」不进红色横幅、也不算软过期：视频本身没坏，只是换了模型；要不要重出由你在镜头板上点。
  - 估价公式和单价见任务 3 的记录（标待核实）；Agnes 不估价（按现有套餐）。
- **自查**：test_units 全过；compare_agnes 3 822/3 822 逐字一致；selfcheck 所有剧集 parse/lint/convert 不变、提示词快照 24/24；pojin_ep01–09 过期报告和基线一样。在 pojin_ep05 的临时副本上：项目切到 Seedance 2.5 → 有视频的 S02、S04 等标「模型已切换」、没变红；S02/S03 单镜改回 Agnes → S02 回到「最新」；写稿模型变 seedance、整本提示词不再含 Agnes 专属行（4.5–5.0 字/秒）；lint 每镜模型按优先级取；重新转换后网页选择都保留；「跟随圣经」恢复 agnes；非法镜号 400。
- **遗留问题**：项目页的下拉框和勾选是新加的界面，只用测试客户端测了接口，界面本身要你在浏览器里点一遍看顺不顺手。
- **待我出片验证**：无（不花钱）。
