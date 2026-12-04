# MultiChat AI

**Windows 桌面 AI 回复助手：读取你屏幕上正在聊天的窗口，把对话变成可核对的结构化记录，生成 1–3 条可以直接发送的回复，由你改、由你复制、由你按发送。**

![license](https://img.shields.io/badge/license-MIT-blue)
![platform](https://img.shields.io/badge/platform-Windows-0078d4)
![python](https://img.shields.io/badge/python-3.11%2B-3776ab)
![tests](https://img.shields.io/badge/tests-passing-brightgreen)

只支持 Windows，只支持单聊。仓库里的 `multichat_core` 是统一核心（契约、分析管道、边界、注入防线、按场景检索知识、长期记忆），`integrations/jev_windows` 是 PySide6 客户端，`SKILL.md` 与 `references/` 是核心使用的知识库——它们不是另一套产品。

## 它不做什么

这几条是产品的硬边界，不是「暂时没做」：

- **不自动发送。** 任何一条回复都需要你自己按发送键。程序做的最后一件事是把草稿填进输入框，然后停手。
- **不读取微信 / QQ 的数据库，不注入进程，不破解协议。** 只读屏幕上那个窗口的像素，识别结果需要你核对。
- **不建服务端。** 没有中转服务器、没有账号体系、没有云端存档；对话只发给你自己配置的模型服务商。
- **不做心理诊断，不替你答应任何事。** 它给的是可修改的措辞建议，不是结论，也不代表对方的真实意图。

以下功能**没有，也不打算有**：

- **云端识图**（把聊天区截图发给第三方图片识别接口）。需要第三方密钥、从未真实跑通、并且会阻塞采集，已删除。
- **聊天走势 K 线**。原来只能手动导入 CSV，没有真实数据通路，已删除。
- **自动检查更新**。原来指向一个没有发布权限的旧仓库，永远不会触发，已删除。
- **Android / iOS / macOS 客户端**。三端已删除，原因见 [docs/decisions.md](docs/decisions.md)。

## 它做什么

| 能力 | 边界 |
| --- | --- |
| **采集** | 用 Windows Graphics Capture 截取微信 / QQ / TT语音的聊天面板并本地 OCR；只认单聊，QQ 的群聊会被拦下并提示；窗口最小化时会被无激活地还原再压到最底层继续读（不会自己恢复成前台）。 |
| **核对** | 分析前有「核对本轮对话」页，OCR 认错的字、认错的说话人都能在这里改；改完才算数。 |
| **分析** | 交给统一核心 `multichat_core` 的管道：校验 → 边界判断 → 策略 → 检索知识 → 调模型 → 解析 → 注入过滤。 |
| **草稿** | 一次给 1–3 条候选，单句字数上限可调（20–100 字）；可以就地改写，也可以只复制。 |
| **填入** | 按像素坐标点击聊天输入框再粘贴，粘贴后比对输入框像素确认真的填进去了；**绝不发回车**。 |
| **长期记忆** | 默认关闭；开启后按联系人存精简字段（关系阶段、目标、关键事件），字段级 DPAPI 加密，可逐条忘记或整体清空。 |
| **知识库** | `SKILL.md` + `references/` 按场景检索，每轮只读当前问题直接需要的 1–3 份，不整库塞进提示词。 |
| **热键** | `Ctrl+Alt+G` 呼出；`Ctrl+R` 重新分析、`Ctrl+D` 详细分析、`Ctrl+1~3` 填入、`Alt+1~3` 复制、`Esc` 收起、`F1` 看快捷键。 |
| **托盘** | 关窗口不退出，收进托盘后采集继续；托盘菜单可恢复分析、退出。 |
| **单实例** | 命名互斥体保护；第二次双击不会起第二个进程，而是把已有窗口叫到前面。 |

## 快速开始

### 直接下载（Windows）

不想自己装 Python：到 [Releases](https://github.com/xuezhilong0219-create/multichat-ai/releases/latest) 下载 `multichat-ai-windows-preview.zip`，解压后**保持整个目录完整**，从里面运行 `multichat-ai-windows.exe`。包里带 `SHA256SUMS.txt`，可以先核对再运行。

### 从源码运行（Windows）

需要 Windows 10 1903+ 或 Windows 11，以及 Python 3.11 或 3.12（`rapidocr-onnxruntime` 1.4.x 要求 Python < 3.13）。

```bat
python -m venv .venv
.venv\Scripts\python -m pip install -r integrations/jev_windows/requirements.txt
.venv\Scripts\python integrations/jev_windows/main.py
```

第一次启动后打开设置页，填模型来源和密钥，再打开微信 / QQ / TT语音的单聊窗口。

### 打包

```bat
cd integrations/jev_windows
pyinstaller multichat.spec
```

`multichat.spec` 打的是 onedir 包（不是 onefile：整包较大，onefile 每次启动都要先解压），产物在 `integrations/jev_windows/dist/`。仓库里还有一个 `integrations/jev_windows/build.bat`，把安装依赖、打包、复制 LICENSE / NOTICE、压 zip 串在一起。

## 配置

模型来源在设置页选，支持：

- **DeepSeek**（默认）
- **OpenAI**
- **Anthropic**
- **Gemini**
- **自定义 OpenAI 兼容网关**（自填 Base URL 与模型名，可指向本机 vLLM / Ollama）

此外还内置 OpenRouter、Moonshot、智谱、阿里百炼、硅基流动等 OpenAI 兼容预设，都只是「换一个 Base URL 和模型名」。

- **密钥只存本机。** 密钥写进当前用户的环境变量（`HKCU\Environment`），不落任何文件、不进日志；其余设置写在 `integrations/jev_windows/config.json`（已被 `.gitignore` 忽略）。
- **留空即不启用。** 不填密钥就不会发起任何模型调用，界面会提示缺少密钥而不是静默失败。
- 策略判断和回复起草可以各用一把密钥；策略密钥留空时，DeepSeek 与自定义 OpenAI 兼容来源会复用起草密钥（其它来源需要单独填）。设置页只有这两把，没有第三把（云端识图已删除）。

## 隐私与合规

- **本地优先。** 采集、OCR、会话缓冲、去重都在本机完成，聊天缓冲只在内存里，不写磁盘。落盘的只有三样：设置 `integrations/jev_windows/config.json`、日志 `integrations/jev_windows/data/app.log`（超过 1MB 滚成 `app.log.1`，写入前会先把密钥抹掉）、以及你主动开启长期记忆后的 `integrations/jev_windows/data/memory.db`。
- **不建服务端。** 仓库里没有服务器代码，也没有任何遥测或统计上报。
- **只发给你选的模型服务商。** 发起分析时，核对后的对话文字、关系背景和提示词会发给你配置的服务商；它怎么处理数据以它自己的条款为准。
- **长期记忆用 DPAPI 加密。** Windows DPAPI 字段级加密，密文换机器或换用户都解不开；记忆库本身是 SQLite，不做整库加密，这一点不夸大。
- **按 PIPL 的最小必要与可删除原则设计。** 记忆只存经你同意的精简字段，不存整段聊天、不存密钥、不存对方隐私；你随时可以逐条忘记或整体清空，删除永远允许。

完整说明见 [PRIVACY.md](PRIVACY.md)。

## 已知限制

- 仅 Windows。
- 仅单聊；QQ 群聊会被拦下并提示切到好友会话（微信、TT语音的群聊目前没有拦截，见 `docs/limits.md`）。
- 支持微信 4.0 / QQNT 9.x / TT语音 PC；其他版本可能识别不准。
- 屏幕缩放不是 100% 时，填入坐标可能漂移；程序会自动试常见倍率（100% / 125% / 150% / 175% / 200% / 225% / 250% / 300%），并在粘贴后做像素比对兜底。落点偏了就设置页 →「填入位置」→「用鼠标位置校准」。
- 填入是「像素坐标点击 + 截图比对确认」，不是控件级操作，目标窗口换布局就可能失手。
- OCR 会认错字，所以分析前有「核对本轮对话」页。
- 采集要求窗口处于非最小化状态；被最小化时程序会无激活地还原它再压到最底层，不抢焦点但窗口确实不再是最小化。

每条限制的表现、原因和验证方法见 [docs/limits.md](docs/limits.md)。

## 开发

```bat
python -B scripts/validate_skill.py
python -B -m unittest discover -s tests
```

架构与扩展方式见 [docs/architecture.md](docs/architecture.md)，契约与 golden 样本见 [contracts/README.md](contracts/README.md)，本轮收敛的取舍见 [docs/decisions.md](docs/decisions.md)。

## 许可

仓库自身代码以 MIT 协议开源，见 [LICENSE](LICENSE)。

发布包里没有任何 GPL 组件：界面全部是仓库内自绘的纯 PySide6 组件，PySide6 本身是 LGPL-3.0 且动态链接，所以打包产物整体只受 MIT 与 LGPL-3.0 约束，可以商用。第三方组件清单与各自的许可证见 [integrations/jev_windows/NOTICE](integrations/jev_windows/NOTICE)。
