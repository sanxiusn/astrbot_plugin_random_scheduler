# 更新日志

遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [1.1.0] - 2026-11-28

### 新增

- **可视化面板**：AstrBot WebUI → 插件 → 随机定时任务 → 任务面板
  - 总览：任务数、运行中数量、累计执行、下次触发倒计时
  - 列表：按下次触发时间排序，状态点区分运行 / 暂停 / 停用 / 上次失败
  - 详情：大字倒计时、完整计划描述、提示词、最近 20 次执行记录
  - 编辑：表单化修改间隔、时段、星期、起止、提示词、目标会话、执行方式
  - 新建：同一表单，保存即落库并立刻排期
  - 试算：保存前先看接下来几次的落点
  - 操作：暂停 / 继续 / 重新掷点 / 立刻执行 / 删除
  - 自动跟随 WebUI 亮暗主题，每 20 秒静默刷新
- 新增 7 个 Web API 接口：`overview`、`tasks`、`task`、`task/save`、`task/action`、`preview`、`meta`
- 新增 `/rt panel` 指令，提示面板入口并检查接口注册状态
- 新增 `.astrbot-plugin/i18n/` 中英文面板元数据（标题、描述）
- 新增三套测试：`test_dashboard.py`、`test_page_discovery.py`，以及 `test_package.py` 里的面板资源检查

### 变更

- `main.py` 新增面板所需的公开方法：`update_task`、`delete_task`、`set_paused`、`reroll`、`start_manual_run`、`is_running_manually`、`defaults_from_config`
- `_conf_schema.json` 增加一条面板引导提示（隐藏字段）
- 版本号同步到 `metadata.yaml`

### 修复

- 面板手动执行改为后台任务，避免长耗时请求把 Web API 拖到超时
- `terminate()` 现在会取消进行中的手动执行，避免插件卸载时残留协程

---

## [1.0.0] - 2026-11-28

### 新增

- 两种随机模式
  - **间隔随机（interval）**：每轮在最短 / 最长间隔之间随机取下一次时间
  - **每日次数随机（daily）**：每天在允许时段内随机撒 N 个互不重复的时刻，可设最小间隔
- 三重时间约束，可任意叠加
  - 绝对起止（`-start` / `-end`，可只写一头）
  - 每日允许时段（`-win`，支持跨午夜 `22:00-02:00`）
  - 星期过滤（`-days 1-5` / `6,7` / `周一,周三`）
- 区间内无可用时刻时自动顺延到下一个窗口，不挤越界时间
- 执行方式自动降级：主智能体 → 工具循环 → 单次生成
- 3 个 LLM 工具，让智能体自己创建 / 查询 / 管理任务
- 指令：`/rt list`、`add`、`show`、`run`、`test`、`pause`、`resume`、`next`、`del`
- WebUI 配置（`template_list` 双模板）+ 指令双通道
- 状态持久化到 `data/plugin_data/`，重启不丢
- 提示词随机池与占位符 `{time}` `{date}` `{datetime}` `{weekday}` `{task_name}`
- 六套测试，覆盖算法、包完整性、注册、集成、部署
- CI（GitHub Actions）、提交前安全检查脚本
