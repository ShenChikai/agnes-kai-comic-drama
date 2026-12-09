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

### 任务 3：接入 Seedance 2.5（2026-12-09，代码完成，用假客户端跑通；真实接口一次没调）
- **文档**：BytePlus「Seedance-2.5 series」教程全文（3 703 行，正文和 cURL 示例逐段读完；Python/Java/Go 示例是同一组参数的三种写法，抽查结构一致）+「Create / Retrieve a video generation task API」参考页。核实结果整理成表，放在 docs/外部参考解构.md「三 b」。和你给的要点比，有三处要特别说：
  1. **素材不用传公网**：图片和音频都支持 Base64（`data:image/png;base64,…`、`data:audio/mp3;base64,…`，格式名小写），只有参考视频必须 URL 或 asset://（我们不传视频）。所以没用 supabase，也没去查素材上传接口。
  2. **首帧模式和全能参考互斥**（API 参考页原文）：role=first_frame 和 reference_image / reference_audio 不能放在同一个请求里。所以和 Agnes 一样分两种：没人说话（或项目页「视频模式」选了首尾帧）→ 首帧模式，只发分镜图，ratio=adaptive；有说话的角色带参考音 → 全能参考，分镜图当 @图片1、提示词写「作为首帧」（文档说可以这样近似），再挂角色卡、场景卡、道具卡和参考音，ratio 按项目画幅，omni_reference_task_type=reference（提交时就校验，不等异步报错）。代价：全能参考模式的第一帧不保证和分镜图一模一样（和 Agnes reference 模式同样的取舍）。
  3. 参考音频的 content 类型核实了：`{type: "audio_url", audio_url: {url}, role: "reference_audio"}`。参考强度参数文档里确实没有。
- **完成**：
  1. scripts/seedance_client.py：提交 → 轮询（queued/running/succeeded/failed/expired/cancelled）→ 下载（临时文件 + ffprobe 校验 + 原子替换）。429/5xx/网络错误指数退避重试 3 次；401/403 报 Key 不对；4xx 参数错误和任务 failed 直接报（不重试，不花冤枉钱）。断电续跑和 Agnes 共用 videos/.pending/：提交后记任务号，重启后接着轮询，不重复提交；请求内容变了不认旧任务。限速按 provider 分开：Seedance 客户端自己管每分钟提交数（30）和同时在跑的任务数（2，个人账号上限 3），不占 Agnes 的每 Key 限流。
  2. SeedanceCompiler.video_request 组装真实请求体（model、content、duration、ratio、resolution、generate_audio=true、watermark=false）；参考图上限按注册表（2.5 是 30、Flash 10，一镜实际最多挂 9 张防指令过载），参考音上限 10/5；图片宽高比超 0.4–2.5（三视图拼图）自动补白、短边不到 300 放大、太大转 JPEG；参考音截到每段 ≤min(15, 30÷段数) 秒、不足 2 秒补静音。提示词超过官方建议的 500 字时编译提醒。
  3. 出片接入：run.generate_scene_video（单镜接口和批量共用）按这一镜的模型选客户端；Agnes 路径和改动前一样（3 822/3 822 一致）。批量时 Seedance 的镜头不消耗 Agnes 的限流；没配 Key、没接入的镜头直接跳过并写明原因（不重试）；Seedance Key 失效不会让 Agnes 线程退出。单镜接口出片前先查模型状态，不能出就立刻 400 说明原因。
  4. 设置页加「Seedance 2.5」一栏：API Key（只显示打码值）、接口地址（默认国内方舟 https://ark.cn-beijing.volces.com/api/v3，提示国际版地址）、2.5 和 Flash 的模型 ID（留空用默认）。只存本地 web/config.json；也认环境变量 SEEDANCE_API_KEY / ARK_API_KEY。改完立刻重建客户端。
  5. **花钱保护**：项目页「批量视频」「单镜视频」、镜头板「重出视频」、剧集页「批量视频 / 分镜+视频」出片前都先估价：按模型列出条数、总秒数、估算费用（人民币和美元），有不能出片的模型写明会被拦下；确认才开始。只有 Agnes 的情况不弹窗（和以前一样）。项目顶栏加 Seedance 分辨率下拉（默认 720p，可选 480p 先试）。
  6. 秒数：单镜继续按注册表 4–15；生成单元上限默认 15，项目 meta.unit_max_seconds 可以放到 30（接口上限）。生成单元仍只有数据结构，没接出片（第一轮就是这样）。
  7. 出片记录（videos/.sigs/<镜号>.json）新增：video_model、model_id、task_id、tokens（接口返回的计费 token）、duration（接口报的整秒）、actual_seconds（ffprobe 测的实际时长）、requested_seconds、resolution、ratio、出片时间。Agnes 出的也记模型和实际时长。过期指纹里的「视频模型或模式」一项带模型 ID（改了模型 ID 或分辨率算硬过期「视频模型或模式换了」）。
- **假客户端全流程**（scripts/checks/fake_seedance.py，可以随时重跑）：复制 pojin_ep05 到临时目录 → 切 Seedance 2.5 → 假接口按文档逐条校验请求体（首帧和参考不能混用、首帧模式 ratio=adaptive、Base64 格式名小写、图片宽高比和边长、秒数、素材数量、分辨率、请求体 ≤64MB）。结果：单镜 S02（全能参考：5 张图 + 1 段参考音，4 秒，720p）出片成功、记录齐全；S01 轮询时断网 → 任务失败但任务号留着 → 再点一次接着等旧任务、没有重复提交；批量出完剩下 12 镜（估价 12 条 63 秒约 ¥104.8，720p 2.5）；新出的视频不过期，没重出的 S04、S06 标「模型已切换」；14 次提交全部符合文档约束，两种模式都走到了。
- **改了哪些文件**：新增 scripts/seedance_client.py、scripts/checks/fake_seedance.py；改 scripts/compilers/seedance.py（真实请求、Base64 编码、两种模式）、scripts/compilers/units.py（单元秒数可配）、scripts/run.py（provider 客户端、generate_scene_video、批量 worker）、web/server.py（Seedance 设置、客户端注册、单镜出片前检查、预览估价按分辨率）、web/model_routes.py（分辨率、系列估价）、public/index.html（设置栏、花钱确认、分辨率）、public/series.html、public/board.html、docs/外部参考解构.md。
- **决定及理由**：
  - 素材一律 Base64（本地图优先，没有本地图才用 Agnes 的图片 URL）：清晰化过的分镜没有 URL，Agnes 的 URL 也可能过期；文档允许 Base64，请求体 64MB 足够（一镜 9 张图也就十几 MB）。
  - 有声（generate_audio=true）、无水印、mp4、720p：和现在 Agnes 成片一致；4K 不开（限流 1 并发、贵）。
  - 不用 duration=-1：剪辑按镜头秒数排，让模型自选时长会打乱节奏。
  - 不用 Draft 模式（480p 草稿 → 正片只能 1080p/4K），先用项目分辨率 480p 试效果更直接；以后要省钱可以再接。
  - 估价公式和单价来自第三方（文档没写），标「待核实」；出片记录里有接口返回的 token，跑过几条就能校准。
  - 国内方舟：默认地址填国内，但模型 ID 是国际版的；**国内控制台的模型 ID 可能不同，第一次用前请在设置页核对**（TODO）。
- **遗留问题 / TODO**：国内方舟 2.5 的模型 ID 和单价待核实；生成单元（多镜合成一个请求）还没接出片、也没做切回各镜；符号约定（{ } 台词、< > 音效）没用，待 A/B；不能传真人脸（我们是动漫画风，不受影响，但如果以后用真人照片做角色卡会被拒）。提示词快照在这一轮更新了一次基线：任务 2 改了《镜头展开格式》model 一行的说明，整本模式提示词只差这一行（24 份逐一核对过）。
- **建议第一次真实调用这样试**（在网页上点，按估价约 ¥2.4）：
  1. 设置页填 Seedance Key（国内方舟的话核对模型 ID）。
  2. 打开 pojin_ep05，顶栏「🎞️ 视频模型」选 **Seedance 2.5 Flash**、分辨率选 **480p**；然后在 **S08**（5 秒、没人说话 → 首帧模式，请求最简单：一段提示词 + 一张分镜图）先点「🔍 视频提示词」看一眼，再点出视频，确认弹窗里的估价（约 ¥2.4）。
  3. **怎么判断成功**：任务日志出现 queued → running → 「✅ 场景 S08 视频生成完成」；videos/S08.mp4 能播、约 5 秒、有声、无水印、第一帧和分镜图一致；videos/.sigs/S08.json 里有 task_id、tokens（按公式应约 48 000，差得多就说明估价公式不对，告诉我按实际数校准）、actual_seconds≈5；镜头板 S08 视频格是「最新」。
  4. 失败时看日志里的错误：HTTP 401/403 = Key 或模型没开通；InvalidParameter = 请求参数问题（把日志发我）；地址连不上 = 接口地址填错（国内 / 国际）。
  5. S08 成功后再试 **S02**（4 秒、有台词、有参考音 → 全能参考模式，Flash 480p 约 ¥1.9），看音色是否像参考音、口型、角色长相是否和角色卡一致、第一帧和分镜图差多少。
- **待我出片验证**（会花钱，等你点；估价按第三方单价，待核实）：
  1. 上面的首次实测：Flash 480p 的 S08 + S02，2 条，约 ¥4.3。
  2. 同两镜换 Seedance 2.5 720p 各 1 条，比画质和指令命中：约 ¥15（S08 ¥8.3 + S02 ¥6.7）。
  3. 其余 A/B 见任务 4 的三组清单。

### 任务 4：让 Seedance A/B 测的是真正的 Seedance 写法（2026-12-09，完成）
- **核实**：model=seedance 时，一步写和分层写（骨架、填充）的提示词谱都不带标〔模型:agnes〕的 13 行（连续剧）/ 4 行（单元剧）——第一轮阶段 3 就是这样，这次在第 5 集上再查了一遍（不含「4.5–5.0 字/秒」「每秒 18–25 字」等）。但之前确实**没有 Seedance 版的写法说明**：去掉 Agnes 那几行以后，写稿 AI 拿不到任何关于台词量和 motion 粒度的指导，等于还是按通用规则写出接近 Agnes 的稿子。
- **补上的规则**（先写进《漫剧剧本规则》，再同步两份提示词谱；全部标〔模型:seedance〕〔待验证〕，依据 docs/外部参考解构.md C2、C6、C8、C9 和 BytePlus 文档）：
  - 新规则 **2s**（骨架）：台词每镜一两句短句、每句十几个字以内，不铺满整镜；秒数按这一镜要发生的事定（4–15 秒）。替代第 2 条的 4.5–5.0 字/秒。
  - 新规则 **12s**（填充、视频）：motion 按阶段写，一镜 1–3 段、每段约 3–5 秒、每段一两件事、写清结束状态；每秒 10 字左右、全镜不超过 150 字；外观交给参考图；camera 只写一种运镜。替代第 12 条的 2 秒一拍、每秒 18–25 字。
  - 提示词谱：连续剧模板在【时长与镜头】、motion、camera 三处各加 Seedance 行；单元剧模板在【时长与镜头】、【motion】加。〔待验证〕只给人看，渲染提示词时去掉。Agnes 下这些行整行不出现（整本模式快照 24/24 逐字一致）。
  - lint：Seedance 镜头 motion 超过 150 字、台词超过两句时各报一条警告（标规则号和待验证）；Agnes 镜头不受影响（各集错误、警告数和之前一样）。
- **同一集按另一个模型另存变体**（scripts/variants.py；剧集页每集下面「🔀 换模型变体」卡片）：
  - 每个模型两种变体，分开存、分开转换，**原稿和原项目都不动**：
    · 对比组 2「原稿」：`episodes/ep05.v-seedance.md` = 原稿每镜加 `model: seedance`，转成项目 `pojin_ep05_v-seedance`；
    · 对比组 3「按规则重写」：`episodes/ep05.v-seedance-rw.md`，点「复制重写提示词」给网页 AI（提示词用 Seedance 规则，带原稿，要求剧情、镜号、出场、keyframe 不变，只改台词、motion、camera），粘贴回来保存（自动剥代码块、每镜补 model），转成项目 `pojin_ep05_v-seedance-rw`。
  - 转换时 keyframe、出场、道具、表情、机位、地点都和原项目一样的镜头，直接拷原项目的分镜图（第 5 集 16/16 镜都拷了、都不过期）：**三组用同一张首帧，A/B 只差视频写法**，也不用重新出图。临时人物的卡片一起拷。变体项目的视频模型固定为该模型，画幅、画面推演、分辨率跟原项目一致。
  - 变体稿不会混进分集列表（集号只认 epNN.md），镜头板的「待转换」按变体稿比。
  - 为什么不直接在原项目里切模型做第 2 组：在原项目里出 Seedance 会在成功后替换掉第 1 组要用的 Agnes 视频。
- **改了哪些文件**：新增 scripts/variants.py；改 docs/漫剧剧本规则.md（2s、12s 和索引两行）、docs/提示词谱模板.md、docs/提示词谱模板_单元剧.md、scripts/prompt_builder.py（去〔待验证〕、变体改写要求）、scripts/series.py（Seedance lint 两条、Episode 认变体稿、变体项目目录）、web/model_routes.py（变体接口）、web/storyboard_routes.py、public/series.html。
- **自查**：变体全流程在系列目录和项目的临时副本上跑通（复制、重复复制被拦、重写提示词 71 940 字且不含 Agnes 专属行、含 Seedance 规则和原稿、保存、两种变体各自转换、分镜复用不过期、原项目没动）；compare_agnes 3 822/3 822；selfcheck 各集 parse/lint/convert 不变、快照 24/24；过期报告和基线一样；fake_seedance 全部通过。
- **遗留问题**：第 5 集原稿 motion 本来就不长（Agnes 写法每秒 18–25 字，5 秒镜头 90–125 字），只有 S13、S16 超过 150 字——所以「Agnes 原稿 vs Seedance 重写」的差别主要会在台词量和 motion 分段方式上，不在字数上。生成单元（多镜合成一个请求）仍未接出片。
- **待我出片验证**（重新整理第一轮阶段 3、5 和本轮的 Seedance 项目；价格按注册表估，第三方单价、待核实；先用 Flash 480p 跑一轮便宜的，看出趋势再用 2.5 720p 复核）：
  - 选镜（都在第 5 集，首帧三组相同）：**S02**（4 秒，对话，有参考音 → 全能参考模式）、**S06**（4 秒，有台词、有动作）、**S08**（5 秒，没人说话 → 首帧模式）。
  - **组 1：Agnes 原稿在 Agnes 上**——S02、S06 已经有 Agnes 视频（不用再出）；S08 在原项目用 Agnes 出 1 条（Agnes 套餐，不单独花钱）。
  - **组 2：Agnes 原稿编译后在 Seedance 上**——剧集页第 5 集「对比组 2：复制原稿」→「转换成变体项目」→ 打开 `pojin_ep05_v-seedance` 出这 3 镜。Flash 480p 约 ¥6.3（1.9+1.9+2.4）；Seedance 2.5 720p 约 ¥21.6（6.7+6.7+8.3）。
  - **组 3：Seedance 规则重写的稿在 Seedance 上**——「复制重写提示词」给网页 AI 写 1 次（网页 AI，免费，但算长文本生成，按规定由你点），粘贴保存 →「转换成变体项目」→ 在 `pojin_ep05_v-seedance-rw` 出同 3 镜。Flash 480p 约 ¥6.3；2.5 720p 约 ¥21.6（秒数可能被重写稿改动，以确认弹窗为准）。
  - 看什么：口型和台词是否说完、是否吞字；动作是否做完、有没有空站；角色长相和角色卡是否一致；第一帧和分镜图差多少（全能参考模式不保证一致）；音色是否像参考音；画面里有没有字。每组 3 条，按镜对比。
  - 合计：Flash 480p 一轮约 ¥12.6（6 条）；趋势清楚后挑 1–2 镜用 2.5 720p 复核约 ¥13–15。全部用 2.5 720p 约 ¥43（6 条）。
  - 第一轮留下的另外两项（等上面有了结论再决定要不要跑）：① 7d 看不清脸的人中途转身露脸会不会换脸（背影起手、中途转身，2 条，Flash 480p 约 ¥4）；② 合并生成单元（S01+S02 正反打合成一条）——**代码还没接出片**，要先做完才能测。

### 补充：接入 Seedance 2.0 系列，改按国内火山方舟文档（2026-12-09，用户追加）
- **读了什么**：火山方舟中文文档「创建视频生成任务」「查询视频生成任务」「Doubao-Seedance-2.0 系列教程」「Doubao-Seedance-2.5 系列教程」「模型列表」「模型价格」（页面里内嵌的正文，以及 docs.volcengine.com/docs/zh/ark/<文档代号>.md 原文）。要点整理在 docs/外部参考解构.md「三 b · 国内火山方舟」表。
- **和之前的差别**：
  1. **模型 ID 国内不一样**：国内是 `doubao-seedance-…`，国际版是 `dreamina-…`。注册表默认用国内 ID；设置页接口地址填国际版（bytepluses）时自动换成国际版 ID；五个模型的 ID 都能在设置页单独改（只存和默认不同的）。旧的 SEEDANCE_MODEL_ID / SEEDANCE_FLASH_MODEL_ID 字段还认。
  2. **有官方人民币单价了**，估价不再用第三方美元价：2.5 70 元/百万 token（1080p 77）、2.5 Flash 46、2.0 46（1080p 51）、2.0 fast 37、2.0 mini 23；token =（输入视频时长+输出时长）×宽×高×24÷1024（官方公式，和之前反推的一致）。按 16:9 算每秒：2.5 720p 1.51 元、480p 0.67 元；2.5 Flash 720p 0.99 元、480p 0.44 元；2.0 720p 0.99 元；2.0 fast 0.80 元；2.0 mini 0.50 元（480p 0.23 元）。官方价格表 12 个示例全部算对（test_units）。2.0 的 480p 是 864×496，和 2.5 的 854×480 分开算。
  3. 接口字段、首帧和全模态参考互斥、Base64 写法、返回字段，国内国际完全一致，客户端不用改。
- **新加的模型**：`seedance2`（Seedance 2.0）、`seedance2-fast`、`seedance2-mini`。键名不带点（项目 ID 和变体文件名不允许点）；镜头稿和圣经里写「seedance 2.0」「seedance-2.0-fast」也认。2.0 系列走同一个编译器，按注册表区分：参考图 9 张、参考音 3 段合计 ≤15 秒（编译时每段截到 15÷段数）、单次 4–15 秒、分辨率 2.0 有 1080p、fast/mini 只有 480p/720p；**提示词里素材写「图片1」「音频1」（2.0 中文教程规定「素材类型+序号」），2.5 写「@图片1」**。首帧模式仍用 ratio=adaptive（2.0 允许指定比例，但官方说首帧和输出宽高不一致会画面跳变，建议 adaptive）。
- **改了哪些文件**：scripts/compilers/registry.py（五个 Seedance 模型、国内/国际 ID、官方单价和像素表、写法归一支持 2.0 和变体名）、scripts/compilers/seedance.py（素材引用前缀、参考音总时长按模型）、web/server.py（seedance_model_ids、设置读写）、public/index.html（设置页按模型逐个填 ID）、scripts/checks/fake_seedance.py（校验参考音时长、2.0 写法、国内 ID；加一轮 2.0 出片）、scripts/checks/test_units.py（写法归一、官方价格示例）、docs/外部参考解构.md、docs/设定圣经模板.md、docs/镜头展开格式.md。
- **自查**：test_units 3 组全过；fake_seedance 全部通过（2.5 和 2.0 各出片，15 次请求全部符合文档约束，2.0 请求是 `doubao-seedance-2-0-260128`、提示词以「图片1 作为首帧」开头）；compare_agnes 3 822/3 822；selfcheck 各集不变，快照只差《镜头展开格式》model 一行（24 份逐一核对过，已更新基线）；过期报告和基线一样。
- **待我出片验证的价格按官方价重算**：
  - 首次实测：第 5 集 S08（5 秒、首帧模式）用 **Seedance 2.5 Flash 480p 约 2.21 元**；想更便宜可以用 **2.0 mini 480p 约 1.16 元** 先验证接口通不通。然后 S02（4 秒、全模态参考）Flash 480p 约 1.77 元。
  - 三组 A/B（S02、S06、S08）：每组用 Flash 480p 约 5.75 元、2.5 720p 约 19.7 元；第 2、3 组合计 Flash 480p 约 11.5 元，全用 2.5 720p 约 39.3 元。
  - 新增可选：同 3 镜用 2.0 / 2.0 fast / 2.0 mini 各出一组（720p 分别约 12.9 / 10.4 / 6.5 元），看便宜的模型够不够用。
- **注意**：国内开通 Seedance 2.x 要账户余额 >200 元，或买 200 元以上节省计划，或有资源包余量（官方开通条件）。
