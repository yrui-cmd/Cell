# 固定 PPT 接口

上传前必须完成[客户确认](handoff.md#客户确认)：在原聊天列出当前 PDF 的分区、大纲和每页内容，收到对这一版内容及额度的明确确认，再核对 PDF SHA-256 与 approval.json 一致。没有实际答复时不得调用上传接口；不能先传 PDF 再询问是否按其内容制作。

固定地址 `https://xiaomiao-ai.com/api/ppt/v1`。由 Python 执行 `scripts/transfer.py submit 交接目录` 或 `status 交接目录`。客户端自动读取[已配置的 PPT 密钥](credentials.md)。

- `GET /health` 须返回 `ok: true`、`version: 2`、`job_modes` 含 `planned_deck`，且 `planned_upload` 声明 `files: ["material"]`、`format: "pdf"`、`billing: "declared_ppt_content_pages"`。不支持的契约先止步。
- `GET /balance` 查可用页额度。`POST /uploads` 只传 multipart `material`（交接 PDF），不传 `pptx` 或 `pptx2`。头为 `X-PPT-Job-Mode: planned_deck` 与已保存的 `Idempotency-Key`。客户端与接单程序读取 PDF 第一行 `PPT 总页数：N 页`；服务以该声明的目标 PPT 页数作为报价依据，每个目标 PPT 页 1 额度；PDF 的模板、问答、资料页及正文续页不增加计费页数。内嵌 `ppt-material-index.json` 用于兼容和定位，存在时其整数 `page_count` 须与首页一致；缺少索引的普通 PDF 由服务器按首页明确声明处理。网站沿用原报价、客户确认和扣费逻辑。
- 核对模式、PDF SHA-256、计费页数和金额。`GET /jobs/{job_id}` 查询同一单。只对当前 PDF 已获用户确认、报价完全相符的 `quoted` 调用 `POST /jobs/{job_id}/confirm`，传 `expected_page_credits`。确认即扣费入队。
- 采用绘图客户端的可恢复方式，在网络调用前落盘幂等键、原聊天、文件摘要及额度。重复运行复用原键或原 job_id。客户端不接受跳转至其他主机。没有订单号时重试原请求；已有订单号时使用同一订单。
- 入队后运行 `python -X utf8 scripts/transfer.py progress 交接目录`，将返回的 `progress_url` 用 Codex 的 `open_in_codex` 打开在聊天右侧。也可用同一命令重开原订单的面板。面板显示当前排位、前方单数、等待总单数（包含自己），不展示全站制作中单数。预计制作用时按已确认的目标 PPT 页数乘以 15 分钟计算，排队期间不倒计时；首次查询确认 `processing` 时记录开始时间并持久化到 `job-progress.json`，重开面板不重置。接口没有承诺制作开始时间字段，因此使用客户端首次观察时间，不以入队时间倒推。进度百分比是时间估算，不是真实页面完成率；超时继续显示等待，不能自动宣布完成。
- 面板由后台 Python 进程提供，每 5 秒串行查询原订单，沿用客户密钥。读取 `GET /jobs/{job_id}` 的 `queue.position/ahead/waiting/processing/as_of_unix`；`processing` 显示“制作中”，忽略排位；其他终态清空排队信息。查询失败保留上次结果并提示“状态更新中”，恢复后自动刷新；旧服务缺少 queue 时显示等待排位信息，不编造名次。制作完成后只接收、校验并保存成品，不启动 PowerPoint。绑定的 Python 接收进程在校验成品后一次性唤醒原聊天，询问是否录屏后再输出；感谢语只在原聊天完成输出时发送。暂时下载失败仍重试同一单。

## 上传后结束聊天

订单确认入队后，按[返回原对话](return-to-chat.md)启动绑定本订单和原对话的 `receive_and_wake.py start`，禁止创建或恢复定时任务。运行一次 `progress`，确认面板可访问并打开，随后结束本轮，只留「已上传，[查看进度](实际 progress_url)」。不在当前轮次循环等待。等待期间无变化不播报，成品返回或需要处理时才接续原对话。接收进程或桌面唤醒连接失败须如实说明，保留原单，不回退到定时任务。

## 成品回传与 PPT 输出

1. 后台仅接收和验证成品，Python 校验接收结果后一次性唤醒原对话。先问 **要录下 PPT 的输出过程吗？**，选项「需要录屏」「不需要」。问题单独展示并留白，必须等答复，不提前启动输出。按 [录屏及返回规则](return-to-chat.md)保存选择；需要录屏时先录制整个 PowerPoint 软件窗口并核验已开始。
2. 原对话运行 `python -X utf8 scripts/transfer.py play-elements 交接目录 --thread-id 原对话ID`。原订单号、结算状态、文件大小、SHA-256 和成品实际页数须与回执一致，单 PDF 不按报价页数拦截成品；旧单仍核对规划页数。保留回传原件，另建输出预览副本，不重复下载有效成品或再次收费。
3. 同一时间只运行一个输出工作进程，仅控制预览副本。Windows 使用 `swarm_playback.py` 在桌面版 PowerPoint 编辑窗口内展示。每页按阅读顺序连续分成最多 12 段，由彩色指针并行操作。当前页完成后自动换页。用户手动切换页面时，原页暂停并保留进度。离开窗口时暂停，切回继续。结束或失败都清理临时对象，保存后核对内容、几何和原件摘要。仅启动进程不能判定完成。macOS 沿用 AppleScript 逐元素展示。安装或升级时先运行 `python -m pip install -r requirements.txt`。
4. 匹配本订单和本次运行的 `element-output-result.json` 明确 completed 后，若选录屏，保留末页约两秒、停止录制并验证视频。确认接收进程已退出，在原聊天提供 PPT、可选视频链接，最后单独一行写「感谢抖音：Cell-skills」。失败则停止录制、保留文件并如实说明，不发完成感谢语。


## 预览失败恢复

客户回来查询时，若日志显示预览仍在等待前台，先把当前 PowerPoint 预览窗口切到前台，并核验元素已开始输出。

成品下载成功但 PowerPoint 预览失败时，先查看交接目录的 `element-playback.log`。手动打开 PowerPoint 本身不会重启失败的工作进程；用 `python -X utf8 scripts/transfer.py play-elements 交接目录` 重试原订单预览，无需再次上传或扣费。客户端保留旧预览，创建新的预览副本；正在运行或已经完成的预览不会重复启动。

生成预览时，仅移除指向缺失或错误关系类型的非可视 custom tags 引用，保留原始回传文件及其摘要。其他无法打开的文件仍如实报告失败，不声称完整修复。错误日志保存 PowerPoint 的实际启动错误。

## 版本与接单端兼容

本客户端新建交接包仍在 PDF 中同时写入 `ppt-material-index.json` 和 `cell-ppt-handoff.json`，用于兼容和定位；两者内容一致，且页数须与首页明确声明一致。提交前核对页数、分区和摘要。不要仅修改首页文字来修复页数错误，也不要在用户确认后自动改 PDF 索引。旧包缺新索引时，在新目录重新构建并确认新 PDF 摘要和额度，保留原订单记录。已存在 job_id 的旧多文件订单仍按原文件摘要和原计费规则查询、领取，不转成新订单或再次收费。

本地派单仅接收这一份 PDF，不要求独立规划 PPTX 或模板 PPTX；参考模板应放在 PDF 内。若远端仍报旧输入兼容错误，保留原单，不回退上传多个文件或擅自重复扣费。

## 本地成品一条命令重放

已有成品无需查询旧接口。收到录屏选择后，直接运行以下命令；不要手工准备状态、反复打开文件或另写演示脚本。`--record` 必须来自实际用户答复，不能代选。使用已经安装本 Skill 依赖的 Python。

```powershell
python -X utf8 scripts/replay.py --source "D:/文件/成品.pptx" --record yes --response-source "用户回答：需要录屏"
```

不录屏时改为 `--record no --response-source "用户回答：不需要"`。已绑定订单优先用 `--order-root "交接目录" --thread-id "原聊天ID"` 替代 `--source`；从本地接收回执校验原订单与文件摘要，不访问 API、不扣费。每次重放建立独立目录，保留原订单和原件，使用同一正式输出工作进程和匹配 job_id/run_id 的完成记录。

脚本在隐藏的独立副本中准备各页文本副本和位置，随后打开普通编辑视图。若缩略图栏宽于 8%，先收窄到 8%，再按适应窗口缩放值的 96% 固定主画布。换页和绘制期间不反复缩放。最多 3 个主指针带编号，所有指针都有彩色弧形拖尾和点击反馈，完成各自的任务后消失。

图框、图片、表格及组合对象使用临时原生副本展开，直线按端点延伸。无法调整大小的对象直接恢复原件。文字在底框就位后逐字写入。只允许操作本次预览的功能区菜单，且只对经过核对的临时对象应用完全匹配的选项。若 Office 未提供对应控件，则跳过这次菜单操作。禁止用仿制菜单、全局鼠标输入或独立动画替代。Office 忙碌或拒绝调用时最多重试 8 秒。最后恢复原对象，清理临时对象，保持原格式、组合及层叠关系。

结束核对 `element-output-result.json` 与当前运行一致，并验证 `recording-result.json`、视频可播放后再给出链接。内部录屏为 `PPT-output.mp4`，工作副本为 `PPT-replay-唯一标记.pptx`。验证完成后导出到本次重放目录的 `交付` 子目录：PPT 保留输入文件完整原名，录屏固定使用 `ppt.mp4`，不添加 demo 或其他后缀。最终回复使用 `delivery.json` 中的交付路径，不把内部随机名称发给用户，不覆盖原件。

录屏使用 Windows Graphics Capture，按窗口句柄绑定本次完整 PowerPoint 预览。启动时核对 `window-ready.json` 的任务、运行编号、文件标题、窗口句柄及进程。只合入本次播放程序在 `recording-layers.json` 登记并核验通过的真实 Office 下拉菜单和指针窗口。窗口归属、进程、类别或焦点不匹配时跳过对应图层。窗口尺寸变化时等比例适配，切到其他应用时保留预览窗口画面，不抓取桌面或其他应用，不反复抢占前台。

菜单和指针窗口分别在后台启动和停止采集，切页时主画面继续写入。窗口关闭或失去绑定时立即移除对应图层，重新核验通过后再接入。

录屏依赖 FFmpeg 和 `windows-capture>=2.0.1,<3`，按 requirements.txt 安装，缺失时在启动预览前明确报错。演示等待实际视频帧确认后才开始，启动等待上限与本地重放的 15 分钟总上限一致，取消标记仍立即生效。完成后检查指针和已打开菜单的录制帧数，并抽查开头、中间、结尾，拒绝纯色或全程不变的录制；`recording-result.json` 的 `pixels_verified=true` 及 `recording-pixel-check.json` 均通过后才能交付，不能仅凭 MP4 存在或编码信息判定成功。
