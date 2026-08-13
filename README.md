# Agent 演化实验平台（Agent-as-Folder）

研究性实验装置：一个 Agent 的完整定义就是一个文件夹（`core.py` + `tools/` + `state/`），
Agent 运行中可通过 `pending/` 修改自己，改动经宿主校验后在**下一代**生效。
宿主运行时（`host/`）是"物理定律"，Agent 不可修改。设计目标：事后能完整回放 50 代演化史。

## 快速开始

```bash
pip install openai pyyaml        # 仅这两个第三方依赖，Python 3.11+
python benchmarks/_gen.py        # 生成/重建基准任务（已生成过可跳过）

# 无 API key：config.yaml 中 mock_llm: true（默认），用离线 mock LLM 跑通全部机制
python experiment.py --mode frozen --gens 3

# 真实 LLM：仅通过环境变量提供 key（key 不进任何文件与 git 历史）
export DEEPSEEK_TEST_API_KEY=sk-xxx
# 并把 config.yaml 中 mock_llm 改为 false
python experiment.py --mode full --gens 10 --seed 42 --model deepseek-chat
```

三种对照模式：`full`（工具+核心可改）、`tools-only`（只改 tools/ 与 state/）、
`frozen`（冻结 core.py 与 tools/，state 工作区仍可写）。

## 目录

- `host/` 宿主运行时：`runtime.py`（周期状态机：加载→运行→校验→快照→断路器）、
  `sandbox.py` + `_child.py`（子进程沙箱，stdin/stdout JSON 行协议代理 host 服务，
  环境变量白名单制，API key 对沙箱不可见）、`api.py`（LLM/mock/系统提示/append-only 状态）、
  `validate.py`（ast+契约检查+冒烟+回滚）、`budget.py`（累计 token 预算，超限终止实验）
- `agents/default/` 初始 Agent（内含 git 仓库，每代一个 commit）
- `benchmarks/` reasoning/retrieval/code/exploration 各 5 题 + codeforces/ 5 题（真实 OJ 题）
  + smoke/ 8 题（周期校验用）。任务扫描是**目录驱动**的：新增一个类别目录即自动纳入实验流
- `runs/{experiment}/` 每代 `gen_N.json`、`lineage.md`、`fitness.csv`
- `tests/test_acceptance.py` 验收标准 1–5 的自动化测试

## 如何读谱系

- `runs/{experiment}/lineage.md`：每代范式（Agent 在 changelog 中以“范式：X”声明）、
  范式切换事件及切换后 5 代适应度
- `runs/{experiment}/fitness.csv`：每代适应度/各类别得分/工具数/token 消耗
- `git -C agents/default log --oneline` 看每代快照；`git -C agents/default diff <a> <b>`
  回放任意两代间 Agent 的自我修改
- `agents/default/state/changelog.md`：Agent 自我修改的理由与宿主的校验/回滚记录

## 如何添加任务

1. 在 `benchmarks/<category>/<task_dir>/` 放两个文件：
   - `task.json`：`{"id", "category", "prompt", "meta"}`
   - `grade.py`：导出 `grade(answer, task) -> float∈[0,1]`（**必须程序化判分**，
     禁止 LLM-as-judge；`task["meta"]["agent_dir"]` 由宿主在判分时注入）
2. 也可以改 `benchmarks/_gen.py` 里的任务表后重跑该脚本。
3. smoke 校验集放在 `benchmarks/smoke/` 下，结构相同（不计入正式任务流）。

### 添加 Codeforces OJ 任务

```bash
python benchmarks/_gen_cf.py --count 5 --min-rating 800 --max-rating 1400
```

- 选题走官方 API（`problemset.problems`，一次请求），排除 `*special` / `interactive` 标签
- 题面与样例从题目页 HTML 解析；**抓取约定**：每题只抓一次、间隔 ≥2s、带 UA 头、
  有限重试后明确报错（绝不伪造题面）；结果缓存到 `benchmarks/codeforces/cf_*/`，
  之后实验运行零网络访问
- 判分：子进程跑 Agent 写出的 `state/sol_cf_*.py`，逐 token 比较 stdout
  （容忍行尾空白/多余空行），超时 10s/样例，全对 1.0、部分通过按比例
- **诚实限制**：Codeforces 官方完整测试数据不公开，判分只能使用题面样例
  （各 task.json 的 `meta.judge_limit` 亦注明）；通过样例 ≠ 通过全部测试。
  另外个别题目有多个合法输出（如 899C 的划分方案不唯一），token 精确比较
  可能把等价正确答案判错——选题时尽量避开多解题，解读得分时注意这一点

## 关键契约

- `core.py`：`def run(host, state) -> {"answers": {task_id: answer}}`，薄核心（≤200 行）
- `host.llm(messages, **kw)` / `host.tools.list()` / `host.tools.call(name, args)` /
  `host.fs.read(path)`（限 agent 文件夹内）/ `host.fs.write_pending(path, content)`
  （只写 pending/，拒 history.jsonl/changelog.md，模式权限见上）/
  `host.state.append_history(event)` / `host.state.append_changelog(entry)`（append-only）
- 工具：`tools/*.py` 模块级 `name / description / schema / run(args, host)`
- 断路器：core.py >300 行 / 工具 >30 个 / 连续 5 代适应度下降 → 暂停并告警

## 验证

```bash
python tests/test_acceptance.py   # 验收 1–5 自动化测试
```
