# cell_ppt

用于做pptx。

## 安装与配置

需要 Python 3.11 或更新版本。将本仓库克隆到 Codex 的 Skills 目录，文件夹名保持为 `cell_ppt`，例如：

```bash
git clone https://github.com/yrui-cmd/cell_ppt.git ~/.codex/skills/cell_ppt
cd ~/.codex/skills/cell_ppt
```

如设置了 `CODEX_HOME`，请改用其下的 `skills/cell_ppt`。在实际运行 Skill 的 Python 环境中执行：

```bash
python -m pip install -r requirements.txt
python -X utf8 scripts/ppt_credentials.py setup
python -X utf8 scripts/ppt_credentials.py check
```

`setup` 隐藏输入自己的 PPT 客户端密钥。Windows 用 DPAPI 加密，macOS 使用系统钥匙串；不要分发 `config/`。更新时在本仓库目录执行 `git pull --ff-only`。本机 `config/` 已加入忽略规则，不会上传到 GitHub。

## 使用

安装后重启 Codex 并新建聊天。本仓库可独立使用，无需安装 Cell 总入口。源码采用 [MIT 许可](LICENSE)。

在 Codex 中说“使用 cell_ppt”并提供主题、论文、图片或参考模板。流程先检查 API，并提醒尽量提供相关图片。选择「默认」会直接拟定逐页安排，选择「个性化」才逐项确认。发送前会在聊天中列出 PDF 对应的章节大纲、每页内容和页码，并询问是否按这一版制作；收到明确确认后才上传 PDF。完整规则见 [SKILL.md](SKILL.md)。

新接口只上传一份交接 PDF。PDF 第一行写 `PPT 总页数：N 页`，服务按这一声明识别最终 PPT 内容页数，每页 1 个 PPT 页额度；内嵌索引与首页保持一致。模板、问答、资料和正文续页不另计费。规划及模板 PPTX 留在本地审阅。进度面板每 5 秒更新排位、前方单数和等待总数。只有开始制作后才按每页 15 分钟倒计时，排队不消耗预计制作用时，重开面板不重置；时间与百分比为估算。重复查询及恢复沿用原订单。上传确认入队并打开进度面板后，聊天立即停止，只保留进度入口；后台接收并校验成品，Python 收到并校验后一次性唤醒原聊天，不创建定时任务，先询问是否录屏；按选择录制整个 PowerPoint 软件窗口或直接输出，全部完成后在原聊天提供文件并致谢。

元素预览需要桌面版 Microsoft PowerPoint，Windows 通过 PowerShell/COM、macOS 通过 AppleScript 控制独立预览副本。macOS 首次可能要求自动化授权。Linux 可用于部分离线工具，但不支持当前凭据配置及桌面预览流程。

代码依赖固定外部接口 `https://xiaomiao-ai.com/api/ppt/v1`，首次使用应持有该服务的 PPT 客户端密钥和足够页额度。开源不代表远端制作免费，也不包含 PowerPoint 软件许可。

## 在 PowerPoint 里看多鼠标绘制

把已有的 PPTX 交给 `cell_ppt`，说“用多鼠标重放这份 PPT”。本地重放使用独立副本，原文件保持不变，无需上传或消耗制作额度。

在 Windows 桌面版 PowerPoint 中，每页最多 12 个彩色指针并行工作。你可以看到图框逐步展开、直线延伸、文字逐字写入，以及指针经过真实功能区菜单时的拖尾。完成任务的指针会消失。缩略图栏收窄后，主画布向左扩展，绘制期间保持固定。

录屏可选。请先安装 [Python 依赖](requirements.txt)，录屏还需要 FFmpeg 和 `windows-capture>=2.0.1,<3`。菜单以当前 Office 能提供的控件为准。详见[本地重放说明](references/transfer.md#本地成品一条命令重放)。

## 逐页内容规划

规划稿明确标注首页、总目录、章节导航、正文和感谢页。每页分列实际内容、故事展开和资料定位，方便按问题、观察、结论和转场继续写讲稿。文献图标明参考编号、原PDF页码及图号/面板，全文已附时不重复堆放；自有资料尽量完整附相关原图、图注和逐页对应关系，可放对应内容页后或集中资料区，资料续页不增加PPT页数或额度。

默认模式沿用已给要求，其余参数按主题和资料拟定。个性化模式逐项确认风格、受众、页数、语言、比例、模板、时间、重点、范围和资料。两种模式都整理 `outline.json` 供审阅。每页包含实际正文、排版、素材依据和制作注释。交接 PDF 按“问答 → 模板 → 资料 → PPT内容”排列，开头标明 PPT 总页数和模板，每页内容以 `# 第 N 页：标题` 开头。聊天中逐页展示当前 PDF 的内容与排版要点，确认大纲、每页内容、文件版本及额度后，才进入上传和后台进度流程。

内容完整优先：已确认的正文、图表、图注和参考模板必须完整呈现。模板放不下时等比例缩小整体，保留完整画面并确保可读，不裁切、拉伸或用删减内容来套版；必要时在 PDF 附完整模板独立页和局部放大页。PDF 长内容可续页；正式 PPT 需要加页时先重新确认页数与额度。
