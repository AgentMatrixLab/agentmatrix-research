# AgentMatrix Research — 接手审计记录（2026-12-17）

> 类型：只读接手审计 + 事实基线台账
> 仓库：`C:\QuantResearch\agentmatrix-research`
> 审计时 HEAD：`3d85eb5`（main，`fix(pages): re-sync Factor Lab dashboard with deployed server (2026-11-18)`）
> 审计范围：`README.md`、`docs/**`（delivery / superpowers/reports / integration / 架构文档）、`research_core/factor_lab`、`research_core/qlib_lab`、`research_core/strategy_engine`、`research_core/backtest_adapter`、`research_core/factor_library`、`registry/`、`contracts/`、`configs/`、`config/`、`notebooks/001_momentum_factor.ipynb`、`quant-factor-skills-modular/`、`.trae/skills/**`、`D:\yuque天倚道实习\agent-handoff.md`
> 本轮约束：**未修改任何源码/配置/数据/环境，未安装依赖，未启动耗时实验，未执行 `backfill_truth_status.py --apply`，未合并任何分支。**（唯一新增文件即本记录）

---

## 0. 阅读本记录的约定：三条证据等级

| 标记 | 含义 |
|---|---|
| **【事实】** | 本轮用源码/命令/`.venv` 实际运行验证过，可复现 |
| **【 docs 】** | 交接或交付文档中记录、但本机无法重新核实的结论（**不能当成本仓当前状态**） |
| **【规划】** | 设计文档中尚未实现的未来规划 |

铁律：**【docs】不得上抬为【事实】**。尤其分支内文档（见 §1.3）的数字，不代表 main 的完成状态。

---

## 1. 环境与仓库基线

### 1.1 环境验证证据【事实】

| 项 | 实测结果 | 命令/出处 |
|---|---|---|
| 解释器 | 仓库内 `.venv/Scripts/python.exe`（不要在系统环境装包） | — |
| qlib | `pyqlib 0.9.7` | `pip list` |
| pandas | `3.0.5` | `pip list` |
| lightgbm | `4.7.0` | `pip list` |
| pyarrow | `26.0.1` | `pip list` |
| Flask | `3.1.3` / `flask-cors 6.0.5` | `pip list` |
| **pytest** | **未安装**（`python -m pytest` → `No module named pytest`） | 实测 |
| statsmodels | 未在 pip list 输出中出现 → 行业中性 `except Exception: pass` 分支会静默生效 | 实测 + `evaluation.py:263-264` |
| `.env` | 不存在（仓库只有 `.env.example`） | `ls` |
| `data/qlib/cn_data` | 存在：`calendars/day.txt` 6525 行（2000-01-04 ~ 2026-12-07）、`features/` 6180 个标的、`instruments/{csi300,csi500,csi800,csi1000,csiall,all}.txt`、`csi300.txt` 1227 行 | `ls` / `wc` |
| `data/factor_lab` | **不存在** | `ls` |
| `runtime/` | 仅 `backtest_jobs/`、`document_normalizer/`、`qlib/`；`runtime/qlib/{factors,evaluations,backtests}` 为空 | `ls` |
| `runtime/factor_lab/` | **不存在** | `ls` |
| 仓库内 `*.parquet` / `candidate_list.csv` | **不存在** | `find` |
| `scripts/backfill_truth_status.py` | **存在**（未执行 `--apply`） | `ls` |
| `scripts/mining_bridge.py` | 不存在（仅剩 `docs/mining_bridge_design.md`；grep 全仓零命中模块实现） | `ls` / grep |
| `scripts/lit/intake_batch.py`、`scripts/add_dict_factors.py`、`scripts/build_factor_dictionary.py` | **不存在**（`agent-handoff.md` v2.5 指向这些路径） | `ls` |
| `~/Desktop/quant_research`、`~/Desktop/factor-lit` | 不存在 | `ls` |

### 1.2 Git 状态【事实】

- 当前分支 main，HEAD `3d85eb5`。
- `git status --short`（审计前即存在，未由本轮产生）：
  ```
  ?? .ipynb_checkpoints/
  ?? Untitled.ipynb
  ?? notebooks/
  ?? quant-factor-skills-modular/
  ```
- `origin/delivery/2026-10-07` 已是 main 的祖先，`main` 领先 7、落后 0（已合并）。
- **`origin/feat/factor-console-and-1007-plan` 未合并**，与 main 双向差异 `187 / 293` commits，tip `614f6a0`。

### 1.3 分支状态差异（关键，勿混淆）【事实】

| 分支 | 内容 | 是否在 main |
|---|---|---|
| `origin/delivery/2026-10-07` | D1–D5 / E1–E2 交付线（切分冻结、candidate_list 9 列、扰动 A+B、分片合并） | ✅ 已合并（PR #121 起） |
| `origin/feat/factor-console-and-1007-plan` | `docs/delivery/2026-10-07-{system-plan,open-questions,execution-runbook,execution-findings,scoring-card}.md`、`HANDOFF-PROMPT.md`、`2026-10-05-server-recon.md`；含"332 因子过闸 / 23 项验收"结论 | ❌ **未合并** |

> ⚠️ 因此：**main 上没有任何真实数据验证产物**；"332 通过"只存在于未合并分支的文档里，不得视为 main 当前完成状态。

---

## 2. 项目最终目标【 docs + 归纳】

来源：`docs/FACTOR_LAB_ARCHITECTURE_V2.md`（现行意图表述；`FACTOR_LAB_ARCHITECTURE_FRAMEWORK.md` 为更早版本，G 编号语义与 V2 不同，属历史蓝图）。

- V2 核心转向（V2:3）："流程顶端不再是人工审批，而是判据冻结。人不再默认给单个因子盖章，而是在例外情况下维护规则。"
- 8 条原则（V2:7-14）：判据先于执行；执行者只能读判据；Hermes 是生产者只产事实；AMR 只审核不改原始产物；**裁决不等于入库，入库不等于分发**；Pages 只读不跑流程；人的常规产出是规则不是放行意见；缺省一律 fail-safe。
- 三条同构链（V2:511-538）：
  - 因子：`G0 判据冻结 → G1 Hermes 复现 → G2 真值对照 → G3 AMR 审核 → G4 因子库对照 → G5 自动裁决 → G6 promotion → 正式因子库`
  - 策略：`S0 → S1 生成与回测 → S2 自动裁决 → 信号打包/模拟盘`
  - 监控：`M0 → M1 滚动监控 → M2 降级裁决 → needs_review / deprecated`
- 结构性边界（V2:134）：`hermes_out/` 只能由 Hermes 写，AMR 不能写；"Hermes 只产出事实，不评价事实"（V2:136）。
- 人 = 例外层（V2:460-487），7 类触发；"人的产出永远是规则，不是单个因子的放行"。

**与三类事物的本质区别（归纳，非文档原句）**：普通因子计算器只管"算得出"；LLM 因子生成器只管"生成得多"；单一多因子策略只看"组合收益"。AgentMatrix 的差异化是**可审计的裁决流程**——生成者无权定义"什么叫好"，因子/策略/监控是三条独立任务链。推论：LLM、GP、ML、人工假设都只能是"生产者"，接入点统一在 G1，而非各带一套评价标准。

---

## 3. 当前架构：职责与真实调用关系【事实】

### 3.1 模块职责（按代码实际，不按名字）

| 模块 | 实际职责 | 备注 |
|---|---|---|
| `research_core/factor_lab/` | 因子主干。`libraries/`：alpha101=101、alpha158=158、gtja191=**10**、barra=11、quant_api_33=33（**未接入 `factor_sets` 分发器**）；`service.py` 为 job 门面（默认 `data_source="demo"`）；`deterministic_validation.py` 是**真实验证主线**；另有 `batch_validation.py`、`factor_catalog.py`、`cross_check.py`、`similarity.py`、`inference.py`、`truth.py`、`panel_source.py`、`precomputed_factors.py`、`merge_batches.py`、`package_delivery`（脚本层） | 主干最完整，但默认为合成数据 |
| `research_core/qlib_lab/` | 第二条研究线。7 个 CLI 子命令：`init-data / mine-factor / reproduce-factor / auto-mine / backtest / alpha158-template / alpha158-starter`；表达式原样交给 qlib `D.features`；自算 IC/多空；`auto_factor_miner.py` 调 OpenAI（无 key 回退到 `DEFAULT_EXPRESSIONS`） | 默认路径已坏，见 §5-D1 |
| `research_core/strategy_engine/` | `build-alpha-strategy`：读 factor_lab job JSON 的 `artifacts.factor_frame` → winsorize+rank 打分 → `target_weights.csv` + `strategy_config.json`，硬编码 `lifecycle_state="strategy_candidate"`；**自身不跑回测**，交 `backtest_adapter` | demo job 子代理实测跑通 |
| `research_core/backtest_adapter/` | Qlib 适配器真算（走手工日度循环，非 qlib 回测）；**GM / RQAlpha 是 scaffold**（`status="planned"` + 全 0 指标）；`external_simulation.py`（GM/PTrade/QMT 信号打包）与 `custom_engine`（Chenxi）真跑 | 成熟度严重不均 |
| `factor_lab/formula_compiler.py` | 真 AST：tokenizer → 递归下降 Parser → CodeGenerator → `compile()+exec()`；支持截面算子 `RANK/SCALE/INDNEUTRALIZE`、时序 `DELTA/MEAN/STD/SUM/MAX/MIN/TS_RANK/DECAY_LINEAR`、双序列 `CORR/COV`、宽表 `SMA/WMA/REGBETA`、`IF`→`np.where`、`SEQUENCE`→占位 `SequenceSpec` | **业务代码零调用**（仅 `__init__.py` 导出 + notebook 001 一个 cell 试过） |
| `factor_lab/evaluation.py` | 逐日 Pearson/RankIC、ICIR、IC 衰减、top-20% 换手、行业中性（statsmodels 缺失静默 pass）、冗余相关 0.85；**无分层收益**（分层只在 `internal_validation` / `deterministic_validation`） | 有 bug，见 §5-D2 |
| 验证体系 | **两套并存且互不调用**：①`deterministic_validation.py`（YAML 驱动、8 门、hash manifest、`needs_human.json`、fail-closed）= `cli validate/validate-batch` 主线；②`validation_gate.py`（7 门、阈值**类常量硬编码**、不读 YAML）= 仅 `agent_pipeline` 与 `cli gate` 用，第 7 门 `excess_return` 是未引用形参 | 谁说了算未定义 |
| 注册管理 | **三层互不联动**：`factor_lab/registry.py`＝JSON 导出器（非状态机）；`registry/factor_registry/lifecycle.py`＝8 态 `ALLOWED_TRANSITIONS` + 晋升 JSONL，**只有 `scripts/ci_factor_validate.py` 冒烟在用**；`qlib_registry.py`＝qlib 因子 CRUD | 验证结果不推进状态机 |
| `contracts/` | 全仓公共契约层（39 个文件 import）：`FactorResearchSpec`、`FactorDefinition`、`FACTOR_LIFECYCLE_STATES`(8 态) 等 | 全项目最扎实的一层 |

### 3.2 已验证的调用链【事实】

```
factor_lab/cli.py ──> deterministic_validation.execute_validation      （主线，8 门）
                  ──> batch_validation.run_batch ──> deterministic_validation
                  ──> service.*（demo/amazingdata → libraries → evaluation → internal_validation → truth → validation.export）
factor_lab job JSON ──(文件，非 import)──> strategy_engine.alpha_strategy ──> target_weights.csv ──> backtest_adapter.external_simulation
qlib_lab 唯一代码引用方：backtest_adapter/qlib_adapter.py
batch_validation / deterministic_validation → panel_source + precomputed_factors（输入校验）
cross_check → deterministic_validation（事后独立重算哈希）
```

### 3.3 明确"未接通"【事实】

- `qlib_lab` ↔ `factor_lab` **零调用**；两套产物目录、两套阈值、两套注册表。
  - `runtime/qlib/{factors,evaluations,backtests}` + `factor_registry.json`（qlib_lab）
  - `runtime/factor_lab/{jobs,frames,reports}`（factor_lab，本机不存在）
  - 阈值不一致：qlib_lab h=5、成本 0.0015 单边、无 gate；`configs/validation_gates.yaml` h=10、往返 0.003、8 门。
- `strategy_dashboard` 只读 `runtime/custom_engine/backtests`，看不到 `runtime/qlib/backtests`。
- `research_core/{risk_rule_engine,dataset_builder}` 是 0 行空包。
- `research_core/factor_library/` 无人调用（仅自身 example/test；自述为旧 caller 兼容层，`operators.py` 与 `factor_lab/operators.py` 重复）。
- `quant_api_33` 未接 `factor_sets.compute_factor_set`。
- `docs/FACTOR_MINING_CLOSED_LOOP.md` 所需 `mining_bridge` 模块**已不在仓库**。

---

## 4. 当前进展【事实 / docs 分列】

### 4.1【事实】本机可验证

| 事项 | 证据 |
|---|---|
| Notebook 001：CSI300、2023-01-01~2024-12-31、20 日动量 → 5 日未来收益；**IC mean 0.00465、RankIC −0.00358、ICIR 0.021、Q5−Q1 日均 0.0011、日度单调性 10.4%**（基本无信号）；结论栏仍"待实验完成后填写" | `notebooks/001_momentum_factor.ipynb`（31 cells 全部检查） |
| notebook 内 `compile_formula("RANK(DELTA(CLOSE, 2))")` 可生成代码并在小面板跑出结果 | 同上 cell 27-28 |
| 环境：见 §1.1；**pytest 未安装** | `.venv` 实测 |
| 交付流水线 D1–D5 / E1–E2 在合成 fixture 上全链路彩排通过、`cross_check` findings=0 | `docs/superpowers/reports/2026-10-04-ds-E1E2.md`（已合并到 main） |
| 因子数量：alpha101=101、alpha158=158、gtja191=10、barra=11、quant_api_33=33 | `.venv` import 实测 |
| 私有因子入口 + turnover40 公开证据（PR #129, `22cf7d5`）已在 main，标注 `verification_stage: partial_proof`、`admission_status: pending_independent_review` | git / JSON |

### 4.2【docs】记录但本机无法核实（**不代表 main 当前状态**）

- **332 因子通过 8 门**、849 行清单（通过 332 / 拒绝 160 / 未评估 357）、50 簇/50 代表、FDR 479、**23 项验收全过**、`finding_count: 0`；样本外 `cluster_core` +84.12% / 超额 +41.70% / MDD 35.55%（等权基准 +42.42%）。→ **只在 `origin/feat/factor-console-and-1007-plan:docs/delivery/2026-10-07-execution-findings.md`**；本机 `runtime/factor_lab`、`data/factor_lab` 均空/不存在。
- WQ101 / GTJA191 前 10 因子在 SmartData ClickHouse 的复现（约 4993 只 / 641 万行，2020-2025；两份 Word 报告在库外）；"JoinQuant 全市场 IC 仍为 secondary validation 待办"。→ `docs/FACTOR_LIBRARY_REAL_DATA_EVIDENCE.md`
- Truth：Supabase `factor_truth_values` 只有 alpha101 的 alpha013 一条；alpha101 truth 模板是 `build_alpha101_demo_panel` 合成面板 + 自身实现生成（自证，非独立外部真值）。"101/101 零误差闭环尚未收口"。→ `FACTOR_LAB_ALPHA101_WORKFLOW.md:32-34`、`FACTOR_LAB_TRUTH_COMPARE.md`
- 0.9.7 之前版本的彩排/测试数字（如 140 passed / 3 failed）本轮未复跑（无 pytest）。

---

## 5. 已知问题（含复现证据与影响分析）

> D1/D2 为**阻断级**，本轮只记录证据，**未修改**（待批准）。

### D1【事实｜已复现】`qlib_lab` 默认取数在 pyqlib 0.9.7 直接失败

- 位置：`research_core/qlib_lab/factor_miner.py:109` 与 `:136`，`instruments` 传入字符串 `self.config.universe`（默认 `"csi300"`）。
- 复现命令（我实测，只读、未写仓库）：
  ```bash
  cd /c/QuantResearch/agentmatrix-research
  .venv/Scripts/python.exe -c "import qlib; from qlib.constant import REG_CN; \
    qlib.init(provider_uri=r'C:\QuantResearch\agentmatrix-research\data\qlib\cn_data', region=REG_CN); \
    from qlib.data import D; \
    print(D.features(instruments='csi300', fields=['\$close'], start_time='2024-01-02', end_time='2024-01-05', freq='day').shape)"
  ```
- 观察：`str FAIL ValueError: Unsupported input type for param 'instrument'`；`D.instruments('csi300')` 正常返回 `(1200, 1)`（2024-01-02~01-05 区间）。
- 影响面：`mine-factor` / `reproduce-factor` / `auto-mine` / `backtest` 四个子命令在取数第一步即失败（`qlib_lab` 无单元测试覆盖此路径）。修复方向（**未实施**）：传 `D.instruments(self.config.universe)`，或显式传 list。

### D2【事实｜读码确认】`evaluation.build_factor_evaluation_report` 前向收益行错配

- 位置：`research_core/factor_lab/evaluation.py:443-449`。
  - `merged = panel[[date,code,close]].merge(factor_frame[[date,code,fname]], on=["date","code"], how="left")` → 行序为 **date-major**（merge 保留左表顺序）。
  - `merged["forward_return_1d"] = compute_forward_returns(panel[[...]].sort_values(["code","date"]).reset_index(drop=True), ...)` → 右侧是 **code-major** 排序后的 Series，**按位置赋值**给 date-major 的 `merged`。
- 影响：所有走 `service.py` 的 IC 数值不可信。子代理在 demo 面板实测：错配下 `rank_ic_mean=0.063337`；按 `(date,code)` 对齐后 `0.01636`；手算基准 `-0.000399`；另在 `n_codes=4,n_dates=10` 的小面板上 coverage 变 0.0（指标全为 0）。
- 旁证/同源问题：`evaluation.py:461` 把 `rank_ic_mean` 直接复制为 `long_short_mean`（名实不符）；`evaluation.py:263-264` `except Exception: pass` 使 statsmodels 缺失时 `sector_r_squared=0.0`。
- 修复方向（**未实施**）：改为按 `(date, code)` merge 或在同一 DataFrame 上计算。

### D3【事实｜子代理 4 处签名/1 处 key 不匹配，本机未复跑】`agent_pipeline.explore()` 必然崩溃

- `agent_pipeline.py:137` `compute_forward_returns(panel, horizon=horizon)` → 形参实名 `periods`（`evaluation.py:420`）→ `TypeError: unexpected keyword argument 'horizon'`。
- `:152` `bootstrap_ic_confidence_multiple([ic_series], ...)` 传 list，但函数期望 dict。
- `:168` `out_of_sample_split(ic_series)` 期望带 `date` 列的 DataFrame → `KeyError 'date'`。
- `:180` `find_similar_factors(factor_frame, factors, threshold=0.7)` 缺 `existing_frames` → `TypeError`。
- `:150,166` `eval_report.get("factor_ic")` —— `build_*_evaluation_report` 返回 dict 只有 `library / dataset / summary`，无此 key。
- 影响：号称"一键 explore"的入口不可用，且无测试覆盖。

### D4【事实】两套验证体系、两套阈值

- `deterministic_validation`（读 `configs/validation_gates.yaml`，8 门按序）：`coverage ≥ 0.95`、`rank_ic |mean| ≥ 0.01 且 |t| ≥ 1.65`、`style_r2 ≤ 0.80`、`residual_ic 保留 ≥ 0.50`、`cost_adjusted_return 年化 ≥ 0.0`、`dd_vol_ratio ≤ 3.0`、`parameter_perturbation`（乘子 0.8/1.2）。
  - 面板/切分：`provider: rqdata`、`universe: all_a`、`warmup_start 2015-01-01`、`validation_end 2026-08-31`；train `2020-01-02~2022-12-31` / OOS `2023-01-01~2026-08-31`；forward horizons `[5,10,20]`、primary 10；组合 5 分位、`rebalance_stride 10`、成本 commission 0.00015 / stamp 0.001 / impact 0.00085 / `round_trip_total 0.003`。
- `validation_gate`（硬编码类常量 `:76-83`）：`OOS_RETENTION_MIN=0.70`、`IC_MEAN_MIN=0.02`、`IC_IR_MIN=0.30`、`DECAY_MAX_PCT=0.20`、`COST_RESILIENCE_BPS=50`、`MIN_GATE_PASS_RATIO=0.50`；`excess_return` 形参 `:108` 未被引用；豁免逻辑"跳过无数据门 + 通过率 ≥ 50% 即 pass"。
- 影响：同一因子两套结论可矛盾；`docs/FACTOR_LAB_ARCHITECTURE_FRAMEWORK.md` 与 `FACTOR_LAB_ARCHITECTURE_V2.md` 的 G 编号语义不同（repo-audit 已列为"需确认哪份现行"）。

### D5【事实】默认数据是合成的

- `service.py` 默认 `data_source="demo"`（`demo_data.py` 用 `np.random.default_rng` 生成随机游走，`vwap` 由代码合并）；真实数据需 amazingdata ClickHouse / Quant API / RQData，本机无 `.env`。
- 影响：demo 上一切指标无投资含义；"通过门槛"在 demo 上几乎不可能发生。

### D6【docs】门槛不使用基准、不做行业中性

- `deterministic_validation.py` 里 `benchmark|excess|industry` 零命中 → 现评的是**绝对多空收益**，非相对 `000985` 超额；成本门槛也是净值对 0 比较。风格回归只覆盖 size / momentum / volatility / liquidity。（来源 `docs/superpowers/reports/2026-10-04-repo-audit.md` P1-3/P1-4）

### D7【docs+事实】无窗口因子永远过不了扰动门

- 缺变体 → `measured:false` + `unmeasured_counts_as: not_passed`（`deterministic_validation.py:927-940`）。影响：一批因子被结构性排除，需人确认是否接受。

### D8【事实】注册状态机未接线

- `lifecycle.py:12-21` 有 8 态 `ALLOWED_TRANSITIONS` 与 `build_promotion_record`（进 `live_ready/live_approved` 强制 approvals）；但无"当前状态存储"、无迁移执行器；唯一使用者 `scripts/ci_factor_validate.py:233-247`（冒烟）；`strategy_engine/alpha_strategy.py:244` 的 `lifecycle_state` 是硬编码字符串。→ **G5 裁决 → G6 promotion 在代码里不存在**。

### D9【事实】名不副实 / 未接线

- `gtja191` 只有 10 个（`IMPLEMENTED_GTJA191_FACTORS`）；`quant_api_33` 未接 `factor_sets`；公式编译器零业务调用，算子表缺 `TS_DELAY/TS_ARGMAX/HIGHDAY/COUNT/TS_PRODUCT`（运行时报 `NameError`），`SEQUENCE+REGBETA` 组合必炸；`formula_compiler` 解析器对未知函数回退为通用调用 → 静默 `NameError`；`gtja191/specs.py` 的 formula 是人读描述，不可直接编译；`validation_gate.excess_return` 未引用；`factor_validate.py` 有明确占位 `param_sensitivity_dummy`(固定 10 分)/`neutralization_dummy`(固定 5 分)。

### D10【事实】文档过期 / 自相矛盾

- `changelog.md:8` 仍写"切分未裁定"（实际 `146c0d7` 已冻结）；`:11` 仍把 91 vs 134 列为"待查"；`methodology.md` / `acceptance_checklist.md` 仍自称"没有任何真实数据结果"。
- `runbook_hermes.md §9` 列 **5 条**冻结口径；`2026-10-04-ds-E1E2.md:61` 说"**六项**口径已裁定"；用户/上游口径里出现"**七条**"，全仓 grep 无命中。
- `FACTOR_LAB_ARCHITECTURE_FRAMEWORK.md`（G0-G4，G4=人工审核）与 V2（G0-G6 + S0-S2 + M0-M2）规则互相覆盖。

### D11【事实】文献→FactorLab 的下游链在本机断裂

- `agent-handoff.md`（v2.5）指向 `~/Desktop/agentmatrix-research/scripts/lit/intake_batch.py`、`scripts/add_dict_factors.py`、`scripts/build_factor_dictionary.py`（均不存在）；`~/Desktop/quant_research`、`~/Desktop/factor-lit` 不存在；仓内 `quant-factor-skills-modular/` 自称 v2.4 且是未跟踪文件；`factorlab_ready.json` 无消费者。

### D12【docs/事实混合】P2 级

- 曾泄露数据服务器地址（已脱敏 PR #125/#126），**admin token 待人工轮换**；前端门禁密码硬编码 `factorlab2026`；Windows 下 `tests/test_backtest_jobs.py` 固定 3 failed（无 pytest，本轮未复跑）；CI 覆盖不含 `scripts/` 与 `pages/**`；`config/strategy_registry.json` 10 条策略全为 `status: "review"`（不在 runnable 集合 `{approved,published}`）→ 按现有语义当前无可运行策略。

---

## 6. 长期发展方向【规划】

| 方法 | 现有抓手 | 缺什么 | 建议接入点 |
|---|---|---|---|
| 人工假设驱动 | `.trae/skills/feeder/SKILL.md`、`contracts.FactorResearchSpec`、`quant-factor-skills-modular` 四模块 | 下游 `scripts/lit/*`、`add_dict_factors.py` 不在本机；`factorlab_ready.json` 无消费者 | 产出 `FactorResearchSpec`（expression + required_fields）→ G1 |
| LLM 因子生成 | `qlib_lab/auto_factor_miner.py`（OpenAI，无 key 回退 3 条）、`.trae/skills/agentmatrix-alpha-pipeline` | 生成的是 qlib 表达式但两 lab 不通；默认路径坏（D1） | 生成 → 同一表达式契约 → `deterministic_validation` |
| GP 遗传编程 | **完全未实现**（仅研报提及） | 表达式树 + 适应度 + 种群/去重 | 复用 `formula_compiler` AST；适应度用 8 门指标 |
| ML（LightGBM/Alpha158） | `qlib_lab/workflow.py` 有 `LGBModel + Alpha158 + TopkDropoutStrategy + PortAnaRecord`（唯一真用 qlib 回测的路径） | 未验证可跑；无 gate；产物与 factor_lab 不互通 | 作为"模型型生产者"，输出走同一判据 |
| 事件驱动 | **完全未实现**（docs 无 event/news 代码） | 非量价字段契约（PIT 时间戳、覆盖率）、coverage 类门槛定义 | 在 `panel_source` sidecar 契约上加字段族；覆盖不足按 `not_compared` |

统一三板斧（依赖顺序）：① 统一契约（一个 spec + 一种表达式方言，`formula_compiler` 为候选，需先补算子表并接入）；② 统一判据（只留 `deterministic_validation` 8 门 + YAML，`validation_gate` 降级/删除）；③ 统一台账（`lifecycle.py` 8 态 + `similarity.py` + `exploration_memory`，形成"试过什么/为何被拒"的反馈闭环）。

---

## 7. 下一阶段优先级建议（**未执行**）

### P1 修两个"会骗人"的 bug + 拿到第一条本地真实证据
- 修 `factor_miner.py:109,136`（`D.instruments(...)`）；
- 修 `evaluation.py:443-449`（按 `(date,code)` merge）；
- 修 `agent_pipeline` 4 处签名/1 处 key；
- 装 pytest 并跑既有测试（当前 venv 无 pytest）；
- 用 `data/qlib/cn_data` 真实数据把 1 个因子从 qlib_lab evaluate 跑到 `deterministic_validation`（或至少跑一次 `evaluate_factor`）；补完 notebook 001 结论栏。
- 验收：同一因子修正前后 IC 差异可解释；测试通过；产出一条带 hash 的真实数据证据。

### P2 把"权威状态"收敛到 main（成本低，不做就持续误判）
- 决定 `origin/feat/factor-console-and-1007-plan`（332 通过 / 23 项验收）是否合并；不合则标沉归档并在 main 的 `changelog.md`/`methodology.md` 顶部加"已过期，见分支 X"。
- 修 `changelog.md:8/11`；统一"5 条 vs 六项 vs 七条"为一份台账（以 `runbook §9` 为准，补 `candidate_list` 9 列、分片合并硬校验两条）。
- 验收：main 文档不再称"没有任何真实数据结果"，不再出现两个切分/三个候选数。

### P3 打通"生成 → 验证"的唯一条路（所有 LLM/GP/ML 接入前置条件）
- 明确 `factor_lab` 为主线、`qlib_lab` 降级为表达式生成器；
- 新增薄桥：qlib 表达式 / `FactorDefinition` → `FactorResearchSpec` → `deterministic_validation`（可复用 `precomputed_factors` 通道，或补 `formula_compiler` 算子后直编）；
- 把 `lifecycle.py` 状态机接到验证结果（`validated → internal_validated`），去掉 `alpha_strategy` 硬编码。
- 验收：一条命令从"表达式/候选"走到"8 门裁决 + 状态推进"，且可被 `cross_check` 独立重算。

---

## 8. 六项待确认问题（**未决，需上游拍板**）

| # | 待确认 | 现状 | 需要谁 | 不确认的后果 |
|---|---|---|---|---|
| Q1 | `origin/feat/factor-console-and-1007-plan` 的"332 因子通过 / 23 项验收"是否视为权威已完成工作？分支是否合并？ | **未合并**，与 main 双向差异 187/293；本机无产物 | 你 / Sam | main 文档称"无真实结果"，与分支结论相反，任何排期都可能基于错误基线 |
| Q2 | 本机 `data/qlib/cn_data`（Qlib 社区数据）是正式验证数据，还是只能做 smoke/回归？与 RQData 全 A 面板的关系？ | 数据存在（6180 标的、2000-2026）；`validation_gates.yaml` 写 `provider: rqdata` | 你 / Patric | 修好 D1 后能否作为"第一条真实证据" |
| Q3 | 凭证与数据通道现状：amazingdata ClickHouse / Quant API / RQData / Supabase 现在是否可用？走哪条 SSH/隧道？ | 无 `.env`，仅 `.env.example`；`open-questions.md`（分支内）称 SSH 凭据是"当前唯一硬阻塞" | 你 | 真实数据验证无法开工 |
| Q4 | 除 alpha013 外，其余 alpha 与论文因子的外部真值来源？（当前 alpha101 truth 模板是自身实现生成，属自证） | Supabase 仅 alpha013 一条；`FACTOR_LAB_TRUTH_COMPARE.md` 待 service_role key | Sam / Patric | "真值对照"门实际可能无外部真值可用 |
| Q5 | "冻结口径"是 5 条、6 条还是 7 条？第 6/7 条是什么？ | `runbook §9` 5 条；`E1E2.md:61` 六项；"七条"全仓 grep 无命中 | Sam / Patric | 口径台账无法冻结，后续验收标准不确定 |
| Q6 | notebook 001 是否作为正式实验入库？是否按 `docs/templates/experiment_report.md` 补完结论？ | 结论栏空；IC 0.00465 / RankIC −0.00358 | 你 | 一条真实数据实验停在"未结题" |

附带未决（非阻塞，列出备查）：`quant-factor-skills` v2.5 vs 仓内 v2.4 差异与 GitHub 仓库是否为权威源（本轮未联网）；`mining_bridge` 闭环是否废弃（文档在、模块不在）；`backfill_truth_status.py --apply` 何时执行；`FACTOR_LAB_ARCHITECTURE_FRAMEWORK.md` 是否归档。

---

## 9. 本轮审计执行留痕

| 步骤 | 方法 | 结果 |
|---|---|---|
| 加载规则 | `skill_view(agent-rules)` | 已加载；按其要求附留痕、并对子代理 self-report 做独立复核 |
| 独立复核 | `.venv` 只读探测 3 次 | ① 复现 D1（`str FAIL` / `D.instruments OK (1200,1)`）；② 因子数量统计；③ `pip list` 依赖清单（发现无 pytest） |
| 目录/状态 | `ls/find/grep/git log/git show/wc` | §1 全部；未写入仓库 |
| 子代理 | 3 个只读子代理（factor_lab / 执行侧 / docs） | 全部 completed（47 / 50 / 50 api_calls；738s / 1280s / 385s）；其中一个临时写 `runtime/_audit_qlib_probe*.py` 并已删除，`git status` 确认无残留 |
| 未做 | 改代码/配置/数据、装依赖、跑全量 qlib、跑 pytest、启 Flask、连服务器/Supabase、`--apply`、合并分支 | — |

---

## 10. 后续维护约定

- 本文件为**唯一事实基线台账**，后续每次审计在文末新增 `## 变更记录`（日期 / 依据 / 变动的条目），不改写既有【事实】条目，只标注"已过时/被替代"。
- 证据等级标记（【事实】/【docs】/【规划】）必须保留；任何把【docs】升为【事实】的改动，需附可复现命令或产物路径。
- 本文不替代 `docs/delivery/changelog.md`（交付流水）与 `D:\yuque天倚道实习\agent-handoff.md`（跨会话交接）；三者职责：本文件＝审计基线，changelog＝交付时间线，handoff＝下一步操作入口。

## 变更记录

| 日期 | 依据 | 变动 |
|---|---|---|
| 2026-12-17 | 本轮只读审计（HEAD `3d85eb5`） | 初版建立：环境基线、目标与架构、进展分层、D1–D12 已知问题、规划、P1–P3 建议、Q1–Q6 待确认 |
| 2026-12-21 | 用户授权修 D1/D2、装 pytest；L1 首次真实数据跑通 | **口径澄清**：Q1 由用户裁定「未合并分支 332/23 不算完成」；Q2 授权修阻断级缺陷。**D1 已修**（`factor_miner.py` 新增 `_resolve_instruments`，`D.features` 传 `D.instruments(universe)`）；**D2 已修**（`evaluation.py` 前向收益改为按 `(date,code)` 键对齐）；**新增 D13**（见下，已修）。新增 `tests/test_d1_d2_regressions.py` 7 条；全量 pytest **168 passed / 3 failed**，失败项 `tests/test_backtest_jobs.py` 3 条经 stash 对比确认为**改动前既有失败**（与本轮无关）。**L1 首次真实产物**见下。本节以下不改写既有条目，仅追加。 |

### 2026-12-21 追加：D13【事实｜实测发现并修复】qlib 返回索引是 `(instrument, datetime)`，代码假定 `(datetime, instrument)`

- 触发：修完 D1 后首跑 `mine-factor` 得 `rank_ic_mean=0.1724`、`sample_days=328`、`future_return` 均值 2.36 最大 99.86 —— 明显不合理。
- 根因：`D.features()` 在 pyqlib 0.9.7 返回的 MultiIndex 顺序为 `['instrument','datetime']`，而 `_ensure_multiindex` 原实现「已是 MultiIndex 就原样返回」，导致 `groupby(level=0)` 变成「按股票」、`groupby(level=1).shift(-5)` 变成「按日期跨股票」，前向收益与 IC 全错。
- 修复：`_ensure_multiindex` 改为按名字把索引重排为 `(datetime, instrument)`；回归测试 `test_ensure_multiindex_reorders_qlib_level_order`（RED→GREEN 已验证）。
- 修复后同一表达式同一区间：`sample_days=242`（=交易日数）、`future_return` 均值 0.0047、最大 1.0368。
- 教训：D1 是硬报错、容易发现；D13 是**静默错位**，数值看着"能用"（0.17 的 IC 反而更"好看"），只有对着量纲/均值看才露馅。→ 后续任何来自 qlib 的产物都应先做「行数/样本天数/收益量纲」三项体检。

### 2026-12-21 追加：L1 首次真实数据产物（cn_data，可复现）

- 命令：`.venv/Scripts/python.exe -m research_core.qlib_lab.cli mine-factor --name mom_20d_close --expression "Mean($close, 20)/$close" --start 2024-01-02 --end 2024-12-31 --horizon 5 --author chenxinhao --tags l1_real_data`
- 产物：`runtime/qlib/factors/061e997ace84af8c_2024-01-02_2024-12-31.csv`（72,600 行，328 标的 × 242 交易日）、`runtime/qlib/evaluations/061e997ace84af8c_2024-01-02_2024-12-31.json`。
- 指标（coverage 72,514）：`ic_mean -0.0138`、`rank_ic_mean -0.00169`、`icir -0.0595`、`positive_ic_ratio 0.4346`、`long_short_spread -0.00168`。
- 独立复算（不经过 `factor_miner`，直接读 csv 逐日 spearman / 分组多空）：rank_ic `-0.001685`、多空 `-0.001683`，与工具输出**逐位一致**。
- 结论：该因子（20 日均价/当日价的短期反转）在 CSI300 2024 年基本无效（IC 接近 0），但**链路是通的**——这是本仓第一条带真实数据、可复算、可定位到文件的因子评估产物。`runtime/qlib/backtests` 仍为空（真回测未跑）。

### 2026-12-21 追加：L2 八道验证门首次在真实数据上跑通（上游 `64c063a` 基线）

- 基线：为接住上游 12-17 的新历史，另开 worktree `C:\QuantResearch\am-upstream`（`origin/main` = `64c063a`，与本地 main 无共同祖先）；本节的 D1/D2/D13 修复 + 回归测试已 3-way 干净打到该基线上。
- 新增脚本（均未改动既有 pipeline 代码）：
  - `scripts/build_l2_inputs.py`：从本机 `data/qlib/cn_data` 造两份契约输入 → `runtime/l2/validation_panel.parquet`（483,903 行，2020-01-02..2026-08-31）+ sidecar，`runtime/l2/factor_values.parquet` + sidecar。
  - `scripts/add_reversal_probe.py`：追加 `reversal_1m`（window 22，扰动变体 18/26）以同时验证"通过"路径。
- 代理字段（**必须声明，否则读数会被高估**）：cn_data 无 `circulation_a / listed_date / de_listed_date / is_st / limit_up / limit_down`，本次用 qlib instrument 元数据 + `3% 日均换手` 假设反推流通股本；`close` 取 `$adjclose`（post-adjusted 代理）；`is_st` 全 False。→ 本轮结论只证明**管道通了、判据生效**，**不是**因子有效性结论。
- 结果（`runtime/l2/batch_run_final/`，因子表 2,906,574 行 / 6 个 factor_name）：

| factor_id | status | 失败门 | rank_ic(10d) | t | style_r2 | retention | net_annualized | dd_vol_ratio |
|---|---|---|---:|---:|---:|---:|---:|---:|
| `mom_20d_close` | rejected | `rank_ic`, `cost_adjusted_return` | -0.00534 | -0.747 | 0.232 | 2.54 | -0.0389 | 1.62 |
| `reversal_1m` | rejected | `rank_ic`, `cost_adjusted_return` | +0.01194 | +1.641 | 0.282 | 0.580 | -0.0923 | — |

- 值得记的两点：①`reversal_1m` 的 |mean| 0.0119 已过 0.01 门槛，但 |t| 1.641 **差 0.009 未过 1.65** —— 说明这套门是"两个条件同时满足"的真门槛，不是摆设；②两条因子 `parameter_perturbation` 均 **passed**（有变体时按符号一致性判），与"缺变体记 unmeasured → not_passed"的裁定一致（本次已补全 window 16/24 与 18/26）。
- 新增可选门（`ic_ir`，可配置、**默认关**）：`configs/validation_gates.yaml` 增 `gates.ic_ir: {enabled: false, minimum_abs_ic_ir: 0.30}`；`deterministic_validation.py` 在 enabled 时才把 `ic_ir` 追加到门序末尾，默认 8 道门顺序/数量不变。回归测试 `tests/test_optional_ic_ir_gate.py` 3 条（默认关 8 门 / 开时 9 门且 `ic_ir` 在末位 / 阈值设 999 必判 rejected）。开关实测：enabled=true 时两条因子均新增 `ic_ir` 失败（`ic_ir` 0.0554 / -0.0252，均 < 0.30），已复原为 `false`。
- 测试：上游基线全量 `437 passed / 3 failed`（+3 相对本地 434），3 条失败仍是 `tests/test_backtest_jobs.py`，与改动前既有失败同一批。
- 未做（明确留白）：`needs_human` 分支本轮未触发（两条都是 rejected，非 needs_human）；真回测 / 组合优化 / 有效因子 dashboard 归集仍未接。
