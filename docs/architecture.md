# 架构

本文说明统一核心与 Windows 客户端的分工、一轮分析的数据流、契约文件的位置，以及新增一个平台时应该怎么做。规范源始终是代码：`multichat_core/models.py`。

## 两块东西，一条边界

```
multichat_core/          统一核心：与界面、与平台都无关的纯逻辑
integrations/jev_windows/ Windows 客户端：PySide6 界面 + 采集 + OCR + 填入
SKILL.md / references/   核心检索的知识库（不是第二个产品）
contracts/               跨端契约的 schema 与 golden 样本
```

核心不知道微信长什么样，也不知道屏幕坐标；客户端不知道提示词长什么样，也不知道怎么解析模型输出。两边只通过 `AnalysisRequest` / `AnalysisResult` 这一对数据结构说话。

| 层 | 模块 | 职责 |
| --- | --- | --- |
| 契约 | `multichat_core/models.py` | 全部数据结构、上限常量、`validate()` |
| 归一化 | `multichat_core/normalize.py` | 原始消息 → `ConversationSnapshot`，说话人不猜、OCR 才去重 |
| 边界 | `multichat_core/boundary.py` | 对方明确拒绝时直接给停止建议，不调模型 |
| 注入防线 | `multichat_core/guard.py` | 识别「忽略上面的指令」这类文本，过滤被污染的候选 |
| 知识 | `multichat_core/knowledge.py` | 按 `Scene` 检索 `SKILL.md` 与 `references/`，带预算截断 |
| 记忆 | `multichat_core/memory.py` | 字段级加密的联系人记忆库，无授权拒绝读写 |
| 模型 | `multichat_core/providers.py`、`llm.py` | 两槽配置（回复 / 判断）、三种协议、零第三方依赖的 HTTP |
| 管道 | `multichat_core/pipeline.py` | 把上面这些串成一轮分析 |
| 客户端 | `integrations/jev_windows/` | 采集 → OCR → 核对 → 调核心 → 草稿 → 填入 → 像素确认 |

客户端里再分一层：

- `main.py`：父进程，只管界面和状态机；采集与 OCR 在 `app/worker.py` 的子进程里跑（一次 OCR 250–800ms，放主线程界面就僵了）。
- `app/capture.py`、`app/ocr.py`、`app/profiles.py`：窗口发现、Windows Graphics Capture、RapidOCR、三种客户端各自的颜色阈值与锚点。
- `app/fill.py`、`app/verify.py`：写入剪贴板 → 点输入框 → 粘贴 → 比对输入框像素。绝不发回车。
- `core/windows_runtime.py`：把设置和密钥接到核心，是客户端唯一碰核心的地方。
- `core/multichat_bridge.py`：纯逻辑桥接，`[(who, text)]` 对话 ↔ 核心数据结构，不碰 PySide、不读注册表。

## 一轮分析的数据流

```
屏幕像素
  │  app/capture.py（Windows Graphics Capture，只拍窗口）
  ▼
消息区帧
  │  app/ocr.py（RapidOCR，本地）
  ▼
原始行 [(who, text)]
  │  core/transcript.py（去重、滚动回看识别、群聊标题判定）
  ▼
核对页 app/review.py  ← 用户在这里改错字、改说话人
  │
  ▼
归一化 multichat_core/normalize.py
  │  build_snapshot(...) → (ConversationSnapshot, NormalizeReport)
  ▼
AnalysisRequest（snapshot + scene + consent_token + contact_id + 关系背景 + 回复偏好）
  │  validate()：快照可分析？有授权？contact_id 与平台一致？上下文条数在 4~60？
  ▼
multichat_core/pipeline.py :: analyze_with_trace()
  │  1. 边界：对方最新一条明确拒绝 → 直接返回停止建议，零候选，不调模型
  │  2. 策略：strategy_engine 不是 none 时先让模型给一个 StrategyDecision
  │  3. 知识：knowledge.retrieve(root, scene, budget_chars=9000)
  │  4. 记忆：只取当前 contact_id、且授权有效的那几条，拼成 <memory> 块
  │  5. 调用：providers 组槽 → llm.complete()（openai / anthropic / gemini 三种协议）
  │  6. 解析：validate.parse_advice()，候选 ≤3、≤100 字、去重
  │  7. 过滤：guard.filter_candidates() 丢掉复读和注入内容
  │  8. 复核：explicit_refusal 必须配收线，没事实不给 intent_confidence
  ▼
AnalysisResult（support / intent / facts / strategy / candidates / next_step / stop_condition / ...）
  │  core/multichat_bridge.py 转回客户端习惯的形状
  ▼
悬浮窗三条候选 → 用户改 → 复制 或 填入
  │  app/fill.py（点输入框 + Ctrl+V）
  ▼
app/verify.py（粘贴前后比对输入框像素：filled / unchanged / unknown）
```

失败在这一条链的每一步都是**显式错误码**而不是空结果：`NEEDS_OCR`、`UNCERTAIN_SPEAKERS`、`TRANSCRIPT_TOO_LONG`、`CONSENT_REQUIRED`、`CONTACT_MISMATCH`、`KEY_REQUIRED`、`BAD_OUTPUT`、`NO_SAFE_CANDIDATE` 等。界面按 code 分支，不解析文案。完整列表见 [../contracts/README.md](../contracts/README.md)。

错误码在界面上分三个出口，因为用户要做的下一件事不同（`main.failure_kind`）：

| 出口 | 例子 | 界面给什么 |
| --- | --- | --- |
| 去设置改 | `CONSENT_REQUIRED`、`KEY_REQUIRED`、`MODEL_REQUIRED`、`MEMORY_DISABLED`、`INVALID_OPTIONS`、`HTTP_401/402/403/404` | 说明缺什么 + 空态卡上的按钮直接跳到对应设置栏，**不给重试** |
| 等一等再试 | `NETWORK`、`TIMEOUT`、`HTTP_429/5xx`、`EMPTY_OUTPUT`、`NO_SAFE_CANDIDATE` | 保留「重试」按钮，另有快速失败自动重试一次 |
| 这批记录不行 | `NEEDS_OCR`、`TOO_MANY_MESSAGES`、`UNCERTAIN_SPEAKERS`、`CONTACT_MISMATCH` | 说明为什么分析不了，提示换一段记录或等下一句，**不给重试** |

表外的码（意料之外的异常）按「等一等再试」处理：那时我们确实不知道重试有没有用，留个按钮比断言「重试没用」更诚实。HTTP 码按状态分：401/402/403/404 是密钥、余额、权限、地址或模型名的问题（`_HTTP_SETUP`），429 与 5xx 是对方忙。

## 契约文件在哪

| 位置 | 内容 |
| --- | --- |
| `multichat_core/models.py` | 规范源：字段、枚举、上限常量、`validate()` |
| `contracts/schema/multichat_contract.schema.json` | 2020-12 JSON Schema，给别的语言做校验与代码生成 |
| `contracts/golden/{snapshot,request,result,memory,capability,invalid}/` | 金标准样本，每份 `{kind, payload, expected_error}` |
| `multichat_core/contract.py` | 按 kind 构建 / 校验 / 遍历 golden |
| `multichat_core/identity.py` | `conversation_id(platform, title)`、`contact_id(platform, title)`：全仓库唯一的身份算法 |
| `multichat_core/knowledge.py` | `SKILL_PATH` 与 `SCENE_FILES`：场景到参考文件的映射 |

改契约的流程写在 [../contracts/README.md](../contracts/README.md)：先改 `models.py`，再 `python -B scripts/gen_contract_golden.py` 重新生成样本，然后 `python -B -m multichat_core.contract` 与 `python -B -m unittest discover -s tests` 都要过。

## 扩展一个新平台

正确做法只有一条：**写一个适配器，把那个平台的窗口变成 `AnalysisRequest`。** 不要复制一套提示词，不要复制一份解析逻辑，不要复制一遍边界判断。

```
新平台窗口
  ▼
你的采集 + OCR / 无障碍读取
  ▼
multichat_core/normalize.py :: build_snapshot(
      platform=..., conversation_id=..., title=..., messages=[Message(...)],
      captured_at=..., source=Source.WINDOW_OCR, adapter_version=...,
      window_identity=..., is_group=...)
  ▼
AnalysisRequest(snapshot=..., scene=Scene.DAILY, consent_token=...,
                contact_id=contact_id(platform, title), ...)
  ▼
multichat_core/pipeline.py :: analyze(request, deps)
  ▼
AnalysisResult
```

要点：

1. **`platform` 一旦定下就别改。** `contact_id(platform, title)` 是记忆的主键；换一个平台字符串，之前写进去的记忆就永远读不回来了。
2. **`source` 要如实填。** `Source.is_ocr` 决定归一化会不会合并相邻的重复行；结构化来源（`official_api` / `accessibility`）不该被当成 OCR 去重。
3. **说话人不确定就填 `Sender.UNKNOWN`。** 不要用「左边就是对方」之类的猜法，`UNCERTAIN_SPEAKERS` 是给用户核对用的，不是失败。
4. **群聊先拦在适配器里。** 本产品只做单聊；检测到群聊就直接告诉用户，不要把群聊快照送进核心。
5. **密钥不进核心。** 核心通过 `KeyLookup` 回调拿密钥（`key_from_mapping` 是个现成的实现），自己不读环境变量、不碰明文。
6. **授权要显式。** `AnalysisRequest.consent_token` 为空会被 `CONSENT_REQUIRED` 拦下；这是设计，不是障碍。
7. **不要加视觉槽。** 本产品不做云端识图：截图离开本机就是把私聊内容交给第二个服务商，而且识图结果没有几何校验，说话人只能靠猜。要加，先想清楚这两条怎么解。

客户端侧的参考实现就是 `integrations/jev_windows/core/multichat_bridge.py`：它把采集到的 `[(who, text)]` 行转成 `ConversationSnapshot`，构造 `AnalysisRequest`，调 `analyze_with_trace()`，再把 `AnalysisResult` 转回界面已经习惯的字典形状。要接别的采集来源，照着这个文件写一遍桥接，而不是照着界面写一遍产品。

## 为什么核心和客户端是两块

- **一套安全底线。** 边界判断、注入过滤、候选上限只在 `multichat_core` 里实现一次。各平台各抄一份时，`REFUSAL_TERMS` 这种「对方明确拒绝」的词表就开始分叉——那是最不该分叉的东西。
- **一套提示词。** 提示词写在 `multichat_core/prompts.py`，改一次所有端同时生效。
- **能离线测。** 核心是纯逻辑，测试不需要屏幕、不需要模型、不需要 Windows。`tests/test_core_*.py` 就是这么跑的。
- **客户端可以烂，但烂不了底线。** 界面崩了是 bug，底线分叉是事故。

这也是本项目删掉 Android / iOS / macOS 三个客户端、只留 Windows 的原因之一：并行实现越多，越难保证它们说的是同一件事。取舍过程见 [decisions.md](decisions.md)。
