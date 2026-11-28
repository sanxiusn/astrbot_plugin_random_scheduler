# 随机定时任务（astrbot_plugin_random_scheduler）

[![Tests](https://github.com/sanxiusn/astrbot_plugin_random_scheduler/actions/workflows/tests.yml/badge.svg)](https://github.com/sanxiusn/astrbot_plugin_random_scheduler/actions/workflows/tests.yml)
[![AstrBot](https://img.shields.io/badge/AstrBot-%3E%3D4.5.7-blue)](https://github.com/AstrBotDevs/AstrBot)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Version](https://img.shields.io/badge/version-1.1.0-orange)](CHANGELOG.md)

> 让智能体在**任意频率、任意时段里随机时刻**被唤醒干活 —— 时间可随机的定时任务。
> 1.1.0 起带**可视化面板**，在 WebUI 里直接看和改。

普通的定时任务只能按固定 cron 触发（每天 9:00 整、每 30 分钟整）。
这个插件把「什么时候」交给随机数：**你划定范围，它自己掷点**，节奏不规律但始终不越界。

```
固定 cron：  09:00  10:00  11:00  12:00   ← 一眼看出是机器人
本插件：     09:37  11:12  11:58  14:41   ← 像人的作息
```

---

## 可视化面板（1.1.0 新增）

AstrBot WebUI → 插件 → 随机定时任务 → **任务面板**

面板能做的事：

| 能力 | 说明 |
|---|---|
| 总览 | 任务数、运行中数量、累计执行次数、下一次触发倒计时 |
| 列表 | 所有任务按「下次触发时间」排序，状态点一眼可见（运行/暂停/停用/上次失败） |
| 详情 | 大字显示下次触发时间与倒计时、完整计划描述、提示词、最近 20 次执行记录 |
| 编辑 | 表单化修改间隔、时段、星期、起止时间、提示词、目标会话、执行方式 |
| 新建 | 同一个表单，改完直接落库并立刻排期 |
| 试算 | 点一下「按当前参数算一下」，先看接下来 5 次的落点，再决定要不要保存 |
| 操作 | 暂停 / 继续 / 重新掷点 / 立刻执行 / 删除 |
| 主题 | 自动跟随 WebUI 亮暗主题 |

面板每 20 秒静默刷新一次，倒计时保持新鲜。

> 面板创建的任务存在插件数据目录；WebUI 插件配置页里的 `tasks` 是**静态任务**（随插件分发的那种）。两者合并显示，静态任务在面板里只读（会标「配置」角标），要改请到配置页。

---

## 为什么需要它

AstrBot 自带的 cron 是确定性的。但很多「像人一样」的行为不该固定：

- 每天在群里说几句话 —— 不能总是 09:00:00 整
- 每隔一阵检查一下某个信息 —— 间隔应该是 20~180 分钟随机浮动
- 晚上 11 点到凌晨 2 点之间随机说一句 —— 时段是跨午夜的
- 只在工作日做，周末闭嘴 —— 要带星期过滤
- 只在 12 月这个活动期间做 —— 要有绝对起止

---

## 功能

### 两种随机模式

| 模式 | 行为 | 适合 |
|---|---|---|
| `interval` 间隔随机 | 每次执行完后，在「最短间隔 ~ 最长间隔」之间随机取下一次时间 | 一天大概跑 10~30 次，但节奏不规律 |
| `daily` 每日次数随机 | 每天在允许时段里随机撒 N 个互不重复的时刻 | 每天 3 次，分别落在上午/下午/晚上，别挨太近 |

### 三重时间约束，可任意叠加

| 约束 | 写法 | 说明 |
|---|---|---|
| 绝对起止 | `-start 2026-12-01 -end 2027-01-01` | 可只写一头；只写日期时结束算到当天 23:59:59 |
| 每日时段 | `-win 08:00-12:00,14:00-23:30` | 多段逗号分隔；支持跨午夜 `22:00-02:00` |
| 星期过滤 | `-days 1-5` / `6,7` / `周一,周三` | 1=周一 … 7=周日 |

所有掷点都保证落在这三重约束的**交集**里。如果当前区间内没有可用时刻，会自动顺延到下一个窗口内部再掷点，而不是硬挤一个越界时间。

### 执行方式自动降级

每条任务触发时按顺序尝试，哪层能用走哪层：

1. **主智能体** — 人格、技能、工具、对话记忆全都在，和内置 cron 的主动任务效果一致
2. **工具循环** — 直接让模型跑工具循环，带全部已启用工具
3. **单次生成** — 纯文本生成，无工具，最稳最省 token

结果通过 `context.send_message` 主动推送到任务绑定的会话。
如果智能体执行中已经用 `send_message_to_user` 自己发过消息，就不再重复推送。

### 让智能体自己建任务

插件注册了 3 个 LLM 工具，直接跟机器人说话就行：

> 你：「每天随机三次提醒我喝水，中午 12 点前后两次至少隔 1 小时，晚上 10 点后别吵我」
>
> 机器人：（调用 `random_schedule_task`）已创建任务 `喝水提醒`，每天 3 次，仅在 08:00-22:00，下次触发 11-28 13:47

---

## 安装

### 方式一：插件市场 / 仓库地址（推荐）

在 AstrBot WebUI → 插件 → 安装插件，填入本仓库地址：

```
https://github.com/sanxiusn/astrbot_plugin_random_scheduler
```

### 方式二：手动

把仓库整个克隆或解压到 `AstrBot/data/plugins/astrbot_plugin_random_scheduler/`，然后在 WebUI 里重载插件。

仓库根目录必须能直接看到 `main.py` 和 `metadata.yaml`（AstrBot 从 GitHub 安装时会自动剥掉 `repo-branch/` 这一层，但**不能再多嵌一层**）。

### 依赖

无。插件只用 AstrBot 自带运行时。

---

## 使用

### 指令

```
/rt list                              任务列表 + 下次随机时间
/rt add 早安 | 现在是 {time}，说句早安   快速新建
/rt add -h                            查看全部参数
/rt show <ID>                         任务详情 + 最近执行记录
/rt run <ID> [提示词]                  立刻跑一次（不影响既定计划）
/rt test <ID>                         只算下一次落在什么时候，不执行
/rt pause <ID> / /rt resume <ID>      暂停 / 继续
/rt next <ID>                         重新掷一次下次时间
/rt del <ID>                          删除任务
/rt panel                             获取面板入口提示
```

指令别名 `/随机任务`。

### 参数

| 参数 | 说明 |
|---|---|
| `-n 名称` | 任务名 |
| `-p 提示词` | 提示词；多条用 `\|\|` 分隔，每次随机抽一条 |
| `-mode interval\|daily` | 模式，默认 `interval` |
| `-min` / `-max 分钟` | interval 模式的最短 / 最长间隔 |
| `-times 次数` | daily 模式每天几次 |
| `-gap 分钟` | 最小间隔（daily 下是同一天各次之间） |
| `-win 时段` | 每日允许时段，逗号分隔，可跨午夜 |
| `-days 星期` | `1-5` / `6,7` / `周一,周三` |
| `-start` / `-end` | 起止时间 |
| `-runs N` | 累计次数上限，0 = 不限 |
| `-umo ...` | 目标会话，默认当前会话 |
| `-prefix "..."` | 消息前缀 |
| `-agent 1` | 1 = 走主智能体（带工具/人格/记忆） |
| `-persona` / `-provider` / `-sys` | 指定人格 / 模型 / 附加系统提示词 |

### 例子

```bash
# 白天每 20~90 分钟随机一次，只在工作日，累计 40 次
/rt add 工作时段闲聊 -p "看看现在 {time}，随便聊两句" -min 20 -max 90 -win 09:00-18:00 -days 1-5 -runs 40

# 每天晚上 20:00-23:30 之间随机说 3 次话，两次至少隔 45 分钟
/rt add 晚安 -mode daily -times 3 -gap 45 -win 20:00-23:30 -p "现在 {time}，说点睡前的"

# 深夜时段（跨午夜），三条提示词随机抽
/rt add 深夜 -p "讲个冷知识 || 问我在干嘛 || 发句感慨" -min 90 -max 240 -win 23:00-02:00

# 只在 12 月这一个月里，每天随机两次，带主智能体（能查资料/调工具）
/rt add 活动提醒 -mode daily -times 2 -start 2026-12-01 -end 2026-12-31 -agent 1 -p "提醒我活动进度"
```

### 提示词占位符

| 占位符 | 替换为 |
|---|---|
| `{time}` | `14:37` |
| `{time_full}` | `14:37:22` |
| `{date}` | `2026-11-28` |
| `{datetime}` | `2026-11-28 14:37:22` |
| `{weekday}` | `五` |
| `{task_name}` | 任务名 |

### WebUI 配置

插件配置页有可视化任务列表，两个模板：

- **间隔随机任务** — 填最短/最长间隔
- **每日次数随机任务** — 填每天次数 + 最小间隔

会话字段支持 AstrBot 自带的会话选择器，点选即可。

WebUI 里配的是**静态任务**，聊天里 `/rt add` 建的是**动态任务**，两者合并显示，动态任务同 ID 会覆盖静态任务。

---

## 配置项

| 配置 | 默认 | 说明 |
|---|---|---|
| `tasks` | `[]` | 静态任务列表（template_list） |
| `default_umo` | `""` | 任务未指定会话时的默认目标 |
| `timezone` | `""` | IANA 时区，留空跟随 AstrBot 全局 |
| `default_mode` | `interval` | 新建任务的默认模式 |
| `default_interval_min_minutes` | `30` | 默认最短间隔 |
| `default_interval_max_minutes` | `90` | 默认最长间隔 |
| `default_times_per_day` | `2` | daily 默认每日次数 |
| `default_min_gap_minutes` | `30` | 默认最小间隔 |
| `default_active_windows` | `""` | 默认每日时段 |
| `default_days_of_week` | `""` | 默认星期过滤 |
| `default_send_message` | `true` | 默认主动推送 |
| `default_use_agent_loop` | `false` | 默认是否走主智能体 |
| `provider_id` / `system_prompt` | `""` | 默认模型 / 附加系统提示词 |

---

## 实现说明

**面板为什么用 `pages/` 而不是 `views/`？**
AstrBot 4.27.x 及之前只认 `pages/`；更新的版本引入 `views/` 并**兼容 `pages/`**。所以 `pages/` 是唯一两边都能用的选择。

**面板的 bridge 全局名有两个**
新版文档叫 `window.AstrBotPluginView`，4.27.x 实际是 `window.AstrBotPluginPage`。前端做了兼容：

```js
const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
```

**面板接口只用 GET / POST**
bridge 只提供 `apiGet` / `apiPost`，没有 PUT / DELETE。所以「改」「删」都走 `POST task/action` + `action` 字段；任务 ID 一律放在 query 或 body 里，不放路径片段（ID 可能含中文，放路径有编码风险）。

**改任务后为什么要清缓存**
任务的「当日掷点」是按参数算出来的。参数一变，旧缓存就失效了，所以保存后会清掉 `day_slots` 并强制重排。

**为什么自己写调度循环，不用 APScheduler？**
APScheduler 的 trigger 是确定性时间点；随机取点意味着每次执行完都要重新计算下一个 trigger。与其每轮 add/remove job，不如一个协程轮询「最近触发点」—— 每轮只做一次内存计算，算完 `asyncio.wait_for` 睡到那个时刻或等待被唤醒（增删任务时 `kick()`），开销几乎为零。

**为什么落盘存原始输入而不是归一化结果？**
归一化后的结构里有 `datetime.time` 对象和 `set`，不能 JSON 序列化；而且存原始输入意味着你改了默认配置（比如默认间隔），已有任务能立刻跟着变，不需要迁移。

**为什么手动执行不消耗次数上限？**
`max_runs` 是给「自动调度」设的配额。`/rt run` 和面板的「立刻执行」都是调试行为，不应该把配额吃掉。所以 `run_count` 只在调度触发时 +1，手动执行记在 `manual_count`。

**为什么用合成事件而不是直接调模型？**
只有走 `AstrMessageEvent` 这条路，主智能体的人格、技能、工具、对话记忆才全都生效，`send_message_to_user` 这类工具也才能正常工作。

**并发安全**
到点的任务会先把 `next_run_at` 清空再执行，多轮调度不会重入；每个任务最多一个在飞的执行，执行完立刻重排。面板的「立刻执行」也做单飞去重，连点只会跑一次。

---

## 项目结构

```
astrbot_plugin_random_scheduler/
├── main.py            Star 插件类、/rt 指令、3 个 LLM 工具
├── api.py             面板后端接口（7 个 Web API）
├── core.py            调度算法（纯标准库，可脱离 AstrBot 单测）
├── engine.py          合成事件唤醒智能体 + 单协程调度循环
├── store.py           JSON 持久化
├── _conf_schema.json  WebUI 可视化配置
├── metadata.yaml      插件元数据
├── pages/scheduler/   可视化面板
│   ├── index.html
│   ├── app.js
│   └── style.css
├── .astrbot-plugin/i18n/   面板标题的中英文元数据
└── tests/
    ├── check_before_commit.py  提交前安全检查（data/ 与密钥）
    ├── selftest.py             调度算法（不需要 AstrBot）
    ├── test_package.py         包完整性 + 面板资源 + 真 AstrBotConfig 解析
    ├── test_registration.py    装饰器注册、指令名、handler 签名
    ├── test_page_discovery.py  用真实 PluginPageService 扫描面板目录
    ├── test_dashboard.py       面板接口：增删改查、校验、试算、操作
    ├── test_integration.py     全链路：指令 → 调度 → 模型 → 推送
    └── test_deploy.py          真实部署到 AstrBot 插件目录
```

---

## 开发与测试

```bash
pip install -r requirements-dev.txt

# 0) 提交前安全检查（确认没有 data/ 和密钥会被推上去）
python tests/check_before_commit.py

# 1) 纯算法，不需要 AstrBot
python tests/selftest.py

# 2~7) 需要 AstrBot 源码目录
python tests/test_package.py        "path/to/AstrBot/backend/app"
python tests/test_registration.py   "path/to/AstrBot/backend/app"
python tests/test_page_discovery.py "path/to/AstrBot/backend/app"
python tests/test_dashboard.py      "path/to/AstrBot/backend/app"
python tests/test_integration.py    "path/to/AstrBot/backend/app"

# 8) 真部署（装进插件目录，跑完自动卸载）
python tests/test_deploy.py "~/.astrbot" "path/to/AstrBot/backend/app"
```

没装 AstrBot 时，后七个脚本会打印 `[skip]` 并以退出码 2 退出，不会报错。CI 里也是这样处理的。

在 AstrBot **4.27.5** 上全部通过，覆盖 200+ 条断言。

---

## 更新日志

### 1.1.0
- **新增可视化面板**：在 WebUI 里查看、编辑、创建任务
- 面板支持试算未来落点、暂停恢复、立刻执行、重新掷点、删除
- 面板自动跟随亮暗主题，每 20 秒静默刷新
- 新增 `/rt panel` 指令
- 新增 7 个 Web API 接口（`overview` / `tasks` / `task` / `task/save` / `task/action` / `preview` / `meta`）
- 新增中英文面板元数据
- 新增三套测试：面板接口、面板发现、面板资源

### 1.0.0
- 两种随机模式：间隔随机、每日次数随机
- 三重时间约束：绝对起止、每日时段（含跨午夜）、星期过滤
- 执行方式自动降级：主智能体 → 工具循环 → 单次生成
- 3 个 LLM 工具，让智能体自己建/查/管任务
- WebUI 可视化配置 + 指令双通道
- 状态持久化，重启不丢

---

## License

[MIT](LICENSE)
