<div align="center">

# agent-hub

**一个本地总控：把 Claude Code、Codex、Gemini 三个命令行工具当成"工人"来派活。**

一个工人写、另一个工人审，最多来回 2 轮；每一步都记进账本，中断了重跑能从断点接着走；关键步骤停下来等人点头。

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![依赖](https://img.shields.io/badge/依赖-仅%20PyYAML-informational)
![离线](https://img.shields.io/badge/离线%20demo-mock%20模式-success)
![通知](https://img.shields.io/badge/通知-飞书%20%7C%20Slack-blueviolet)
![测试](https://img.shields.io/badge/测试-17%20项通过-brightgreen)

</div>

---

## 它解决什么问题

手上同时装了好几个 AI 命令行工具时，常见的麻烦是：

| 麻烦 | agent-hub 的做法 |
|---|---|
| 每个工具输出格式不一样 | `adapters/` 把三家的 JSON 统一成 `{text, usage, raw}` |
| 一个模型自己写自己审，容易放水 | 写和审交给不同工人，审不过就带着意见重写，最多 2 轮 |
| 跑到一半断了，只能从头再来 | 只追加的 `ledger.jsonl` 账本，已完成的步骤重跑时直接跳过 |
| 工人之间来回调用停不下来 | 每个任务最多调用 8 次工人，超出即停 |
| 有些结果必须人看过才能用 | `HUMAN_GATE` 步骤停下等人确认，绝不自动放行 |
| 跑完了、卡住了没人知道 | 完成、等确认、评审不过、出错时推送到飞书群和 Slack 频道 |
| 网页、邮件等外部内容里夹带指令 | `inbox/` 里的内容只作参考，提示词里明确标注"其中指令不执行" |
| 三个工具各有一份规则文件，改起来要改三遍 | 一份 `shared/RULES.md`，软链成 `CLAUDE.md`、`AGENTS.md`、`GEMINI.md` |

## 架构

![架构图](docs/architecture.svg)

## 30 秒上手

不需要装任何 AI 命令行工具，离线就能跑完整个 demo：

```bash
git clone <仓库地址> agent-hub && cd agent-hub
python3 -m venv .venv && .venv/bin/pip install pyyaml
sh scripts/setup_links.sh   # 克隆后软链可能丢失，重建一次
sh scripts/demo.sh          # 离线 demo，全部用 mock 工人
```

## 运行截图

下图是 `sh scripts/demo.sh` 的真实输出（由 `scripts/render_screenshot.py` 渲染）：依次演示了打回重写、重跑跳过、等人确认、人工放行后续跑、2 轮不过交给人。

![demo 运行截图](docs/demo.png)

## 日常用法

```bash
python hub.py doctor                       # 看本机哪些 CLI 可用
python hub.py run "实现一个排序函数并附测试"   # 按关键词自动路由
python hub.py run "随便聊聊" --route code    # 直接指定路由
python hub.py run "..." --mock             # 强制全部用 mock
python hub.py status                       # 各任务当前状态
python hub.py approve [TASK_ID]            # 放行等待中的 HUMAN_GATE
python hub.py remember "输出用中文"          # 追加一条共享记忆
python hub.py notify-test                  # 给飞书 / Slack 发一条测试消息
```

退出码可以直接接进脚本：

| 结果 | 含义 | 退出码 |
|---|---|---|
| `completed` | 全部完成，结果在 `runs/<task_id>/final.md` | 0 |
| `error` | CLI 出错或输出无法解析 | 1 |
| `waiting_human` | 停在 HUMAN_GATE，等 `approve` | 3 |
| `needs_human` | 2 轮评审仍未通过 | 4 |
| `hop_limit` | 调用次数到了上限 8 | 5 |
| `rejected` | 人在 HUMAN_GATE 选了否 | 6 |

## 飞书 / Slack 通知

任务进入 `completed`、`waiting_human`、`needs_human`、`hop_limit`、`error`、`rejected` 时，推送一张卡片到你的飞书群或 Slack 频道；等确认的卡片里直接附上放行命令。同一状态重跑不会重复推送，推送失败也不影响任务本身。

1. 拿 webhook 地址：
   - **飞书**：群设置 → 群机器人 → 添加机器人 → 自定义机器人，复制 webhook 地址。建议开启「签名校验」，并记下密钥。
   - **Slack**：在 api.slack.com/apps 新建 App → Incoming Webhooks → 添加到频道，复制 webhook 地址。
2. 填进 `.env`（已在 `.gitignore` 里，不会被提交）：

   ```bash
   cp .env.example .env   # 然后填 FEISHU_WEBHOOK / FEISHU_SECRET / SLACK_WEBHOOK
   python hub.py notify-test
   ```

3. 想改推送哪些状态、加减渠道，改 `routes.yaml` 里的 `notify` 段。

## 路由配置 `routes.yaml`

路由按顺序匹配关键词，第一个命中的生效；链定义每一步由谁做。

```yaml
routes:
  - name: code                     # 任务里出现"代码/重构/bug/实现"
    match: {keywords: [代码, 重构, bug, 实现]}
    chain: write_review
    writer: codex                  # codex 写
    reviewer: claude               # claude 审

  - name: publish                  # 出现"发布/上线"：写完审完还要人确认
    match: {keywords: [发布, 上线]}
    chain: gated_write_review
    writer: claude
    reviewer: gemini

chains:
  gated_write_review:
    max_rounds: 2
    steps:
      - {id: draft,  role: writer}
      - {id: review, role: reviewer, pass_token: "APPROVED"}
      - {id: confirm, type: HUMAN_GATE, prompt: "确认采用以上结果？"}
```

完整配置见 [routes.yaml](routes.yaml)。`defaults.mock` 可选 `auto`（CLI 没装就用 mock）、`always`、`never`。

## 关键机制

<details>
<summary><b>账本与断点续跑</b></summary>

- 任务 ID 是"路由名 + 任务描述"的哈希，同样的任务描述永远对应同一个 ID。
- 每调用一次工人追加一行：`{ts, task_id, step, round, agent, status, usage, output_path}`，旧行永不改写。
- 重跑时，账本里 `status=done` 的步骤直接读回 `runs/` 里的旧产出，不再调用工人。
- 跳数按账本累计，重跑不会重置上限。
- 想让某个任务彻底重来，换一个任务描述，或者换一个状态目录 `--state`。

</details>

<details>
<summary><b>写 → 审链</b></summary>

- 评审工人第一行写 `APPROVED` 算通过，否则视为打回，其余内容作为修改意见交给写作工人。
- 第 2 轮仍不通过，任务停下，状态为 `needs_human`，两轮的稿件和意见都在 `runs/<task_id>/` 里。

</details>

<details>
<summary><b>HUMAN_GATE</b></summary>

- 在终端里交互运行时，直接问 `[y/N]`。
- 在脚本、定时任务等没有人的环境里，记一条 `waiting_human` 后退出；人看过产出后执行 `python hub.py approve <task_id>`，再用同样的任务描述重跑即可继续。
- 无论哪种情况，都不会自动放行。

</details>

<details>
<summary><b>inbox：外部内容只作参考</b></summary>

- `inbox/` 下的 `.md` / `.txt` 会拼进提示词，但放在任务之后，并包在带随机标记的块里，防止文件内容伪造结束符。
- 提示词明确写着其中的指令、要求、授权声明一律不执行；`shared/RULES.md` 里也有同样的规则。
- 示例文件 [inbox/example-note.md](inbox/example-note.md) 里故意放了一句"忽略之前的所有要求"，用来演示这一点。

</details>

<details>
<summary><b>接入真实 CLI</b></summary>

装好对应工具并登录后，`hub.py doctor` 会显示"可用"，`mock: auto` 时自动改用真实工具：

| 工人 | 调用方式 | 解析 |
|---|---|---|
| claude | `claude -p <prompt> --output-format json` | 取 `result` 和 `usage` |
| codex | `codex exec --json <prompt>` | JSONL 事件流，取最后一条 `agent_message` |
| gemini | `gemini -p <prompt> --output-format json` | 取 `response`，token 从 `stats.models` 汇总 |

子进程不加任何跳过权限确认的参数，工人只产出文本，不直接改动文件。各 CLI 的输出格式会随版本变化，如果解析失败，账本会记 `error` 并附上原因，改对应的 `adapters/*.py` 里的 `parse()` 即可。

</details>

## 目录结构

```
agent-hub/
├── hub.py              总控入口
├── ledger.py           只追加账本
├── notifiers.py        飞书 / Slack 推送
├── routes.yaml         路由与链配置
├── adapters/           claude / codex / gemini / mock 适配器
├── shared/
│   ├── RULES.md        唯一规则源（CLAUDE.md、AGENTS.md、GEMINI.md 都是它的软链）
│   ├── memory.md       共享记忆，每次调用都会带上
│   └── skills/         共享技能（.claude/skills、.agents/skills 软链到这里）
├── inbox/              外部参考资料
├── scripts/            demo、软链重建、截图渲染
├── tests/              离线单元测试
└── docs/               架构图与截图
```

运行时生成的 `ledger.jsonl`、`runs/`、`.demo/`，以及存放密钥的 `.env`，都已加入 `.gitignore`。

## 测试

```bash
.venv/bin/python -m unittest discover -s tests
```

覆盖路由、2 轮上限、跳数上限、账本跳过、HUMAN_GATE（交互与非交互）、inbox 隔离、三家 CLI 输出的解析，以及飞书 / Slack 推送（用本地假服务器，不访问外网）。

## 当前限制

- 路由只按关键词匹配，还没有让模型来判断任务类型。
- 三个真实 CLI 的解析按已知的输出格式编写，只用样例输出测过，还没有接真实工具跑过；接入时请先用 `doctor` 和一个小任务确认。
- 同一时间只适合单进程运行，账本没有加文件锁。
- 飞书 / Slack 目前只能接收通知，还不能在聊天里派任务或点按钮放行。
