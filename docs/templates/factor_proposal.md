# Factor Proposal

状态标记：每条信息标注 **已提供**（来自用户或仓库）/ **暂定假设**（为推进设计而采用）/ **已验证**（有实际检查或运行证据）/ **未验证**（尚无数据或运行证据）。

## Basic Info

- Name:
- Author:
- Date:
- Tags:
- Universe:
- Horizon:
- Conclusion level (see `docs/delivery/methodology.md` §6):

## Hypothesis

### 主假设

What market behavior should this factor capture? State it as a falsifiable, directional or conditional proposition.

### 反向假设或替代解释（必填）

At least one alternative explanation that would also fit the evidence, e.g.:

- the signal is only a volatility or liquidity exposure;
- returns come from one market regime or a few assets;
- the factor restates an existing baseline in new notation.

## Expression

```text
Paste the qlib expression here
```

## Rationale

- Why should this work?
- What market regime should it perform well in?
- What could invalidate it?

## Evaluation Setup

- Start date:
- End date:
- Rebalance / holding horizon:
- Command:
- **验收阈值预冻结**：通过/淘汰阈值必须在查看最终测试集之前写定并提交（commit 哈希）；查看结果后再改阈值视为未冻结，评审按未通过处理。

## Results

- IC mean:
- Rank IC mean:
- ICIR:
- Positive IC ratio:
- Long-short spread:

## Backtest Summary

- Total return:
- Annualized return:
- Sharpe:
- Max drawdown:

## Comparison

- Baseline or prior factor:
- What improved:
- What got worse:

## Artifact Paths

- Evaluation JSON:
- Backtest JSON:
- Factor frame CSV:

## Decision

- [ ] promote for deeper testing
- [ ] keep as watchlist candidate
- [ ] reject

## Notes

Anything a reviewer should know before reproducing this idea.
