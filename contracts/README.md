# contracts · 数据契约

**规范源是 `multichat_core/models.py`**，本目录只放两样东西：

- `schema/multichat_contract.schema.json`：JSON Schema（2020-12），给外部实现做校验与代码生成。它不是运行时的依赖——程序自己不读它，是留给「想按同一份契约写别的客户端」的人用的。
- `golden/{snapshot,request,result,memory,capability,invalid}/*.json`：金标准样本，共 17 份。每份是 `{kind, payload, expected_error}`；`expected_error=null` 表示必须通过，非空表示必须抛出同名错误码。

## 改契约的流程

```bash
python -B scripts/gen_contract_golden.py     # 改了 models.py 之后重新生成样本
python -B -m multichat_core.contract         # 逐份跑一遍：contracts: 17/17 fixtures passed
python -B -m unittest discover -s tests -q   # 全量测试
```

生成脚本里的时间戳是固定值、JSON 用 `sort_keys` 且以 `newline=""` 写盘，所以在任何平台上重跑都**不产生 diff**。CI 里有一条 `git diff --exit-code -- contracts/` 守着这件事：样本只能由脚本生成，不能手改。

`tests/test_core_contract.py` 会把 schema 的 `required` 键集合与 golden 的实际字段逐键比对，并把 `strategy_engine` 的 `enum` 与 `models.StrategyEngine` 的实际取值对齐。任何一端私自加字段、或者枚举漂移，测试立即失败。

## 稳定错误码

端上按 `code` 分支，不解析文案。下表每一行都在 `multichat_core/` 或 `integrations/jev_windows/core/` 里真实抛得出来，且有测试覆盖。

| code | 含义 | 端上动作 |
| --- | --- | --- |
| `NEEDS_OCR` | 在聊天界面但读不到文字，或没有对方的消息 | 引导手动粘贴/截图核对 |
| `UNCERTAIN_SPEAKERS` | 说话人全部待确认，或最近上下文全未知 | 弹出核对页 |
| `TRANSCRIPT_TOO_LONG` | 可见对话超过 12000 字 | 要求截取当前问题相关部分 |
| `INVALID_ORDER` | 消息序号重复/乱序 | 适配器 bug，丢弃本帧 |
| `TOO_MANY_MESSAGES` | 一次超过 200 条 | 分段分析 |
| `CONSENT_REQUIRED` | 缺少本次分析授权凭据 | 打开设置页的「同意把对话发给我配置的模型」 |
| `CONTACT_MISMATCH` | 联系人标识与当前平台不一致 | 阻断分析，提示切换会话 |
| `CONFIDENCE_WITHOUT_EVIDENCE` | 无可见事实却给了意图把握 | 重生成；降级为「暂无法判断」 |
| `BOUNDARY_VIOLATION` | 已识别明确拒绝却仍生成候选 | 清空候选，只留停止建议 |
| `UNVERIFIED_CLAIM` | 能力标记 verified 但没写设备/版本 | 构建失败，禁止发布 |
| `INVALID_FIELD` / `FIELD_TOO_LONG` | 字段类型/长度不符 | 校验器 bug |
| `BAD_OUTPUT` | 模型返回不是单个合法 JSON 对象 | 重试；连续失败提示换模型 |
| `INVALID_MODE` / `INVALID_SCENE` / `INVALID_OPTIONS` | 模式、场景或参数不在枚举内 | 重试；不改写模型原文 |
| `STRATEGY_MISMATCH` | 生成结果偏离已选策略 | 重试，不静默改策略 |
| `NO_SAFE_CANDIDATE` | 候选全被注入/复读过滤 | 重试；提示对话含可疑指令 |
| `STRATEGY_DISABLED` / `JUDGE_PROVIDER_MISSING` | 策略判断被关掉，或没配策略网关 | 打开设置页配置 |
| `KEY_REQUIRED` / `HTTP_401` / `HTTP_429` | 密钥缺失、无效、限流 | 打开密钥设置 / 稍后重试 |
| `TIMEOUT` / `NETWORK` / `EMPTY_OUTPUT` / `OUTPUT_TRUNCATED` | 超时、连不上、空回复、被长度截断 | 检查网络；提高 max_tokens 后重试 |
| `INVALID_PROVIDER` / `UNKNOWN_PRESET` / `MODEL_REQUIRED` / `INVALID_KEY_REF` | 供应商配置不完整 | 打开模型设置 |
| `INVALID_KNOWLEDGE_PATH` / `KNOWLEDGE_ROOT_MISSING` / `KNOWLEDGE_UNREADABLE` | 知识库路径越界或读不到 | 检查安装目录是否完整 |
| `CONSENT_PAUSED` / `CONSENT_REQUIRED` / `INVALID_CONSENT` | 记忆未授权、已暂停、授权记录损坏 | 打开设置页的「长期记忆」重新授权 |
| `MEMORY_DISABLED` | 记忆开关关着却要求读写 | 提示先打开「长期记忆」 |
| `MEMORY_LIMIT` / `MEMORY_TOO_LONG` / `INVALID_MEMORY` / `INVALID_CONTACT` | 单联系人记忆达上限、单条过长、记录损坏、联系人标识非法 | 清理旧条目 / 检查会话标题 |
| `ENCRYPTION_UNAVAILABLE` / `DPAPI_FAILED` / `MEMORY_CORRUPTED` | 无字段加密能力、DPAPI 调用失败、密文损坏 | 丢弃该条，提示导出/清理 |

## 给外部实现者的用法

1. 读取 `golden/**/*.json`，按 `kind` 反序列化成自己的 `Message / Snapshot / AnalysisResult`。
2. 对 `expected_error=null` 的样本，断言字段值逐项相等（浮点按 1e-6）。
3. 对 `expected_error!=null` 的样本，断言抛出映射后的同码错误。
4. 不要为了「跑通」放宽断言：样本是产品行为的定义，不是参考。

## 与 Windows 端的关系

Windows 端不直接调 `contract.py`。它在 `integrations/jev_windows/core/multichat_bridge.py` 里把屏幕采集到的 `(who, text)` 行转成 `ConversationSnapshot`，再走 `multichat_core.pipeline.analyze_with_trace`。golden 里的 snapshot 样本就是这条转换的参照：字段怎么填、什么情况该报 `NEEDS_OCR`，以样本为准。
