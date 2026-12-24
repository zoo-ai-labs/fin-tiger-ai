# 当前四指标相似检索基线与优化模式

现行政策为performance4-log-z-cosine-v1，详细实现见[设计第8章](design.md#section-8)。Q4/Q5只使用PnL、ROI、胜率、交易次数，分别按30/180天总体标准化后计算原始余弦。similarity=1-cosine_distance，范围[-1,1]。接口与页面移除final_score/common_features及行为特征展示。

false：全体合格四维向量精确余弦TopK。true：四指标标签双查询＋向量候选并集，按原始余弦阈值过滤，再按距离排序；不计算综合分、BM25/RRF或风格分。AGENT_RAG_MIN_COSINE_SIMILARITY默认-1；默认两模式可能相同，不能宣称优化质量提升。Q6差异化代表使用原独立MMR，不随相似查询改为四维。

不改现有数据库表或16维ETL数据，不需要重跑ETL。4维向量在固定批次、窗口的只读SQL中生成；缺失ROI/胜率或目标零向量明确返回错误。旧缓存或候选来源需重查，不能混用旧0到1相似度。新题集evaluation/rag_cases_v6.json；默认评测版本metrics4。

```bash
.venv/bin/python scripts/test_rag_modes.py -- -q tests/test_metrics4_similarity.py tests/test_rag_cases.py tests/test_rag_modes.py tests/test_rag_v3.py --tb=short
```

两模式仍按[重启与手动测试指南](design.md#section-8-7)分别启动，新建对话，核对meta.rag_mode及meta.similarity_version。旧16维方案仅存于[历史归档](archive/rag16-policy-20261116.md)。

Q6先用两句话概括（第一句胜率/PnL优先，第二句ROI/次数），再展示各钱包指标；explanation_policy=win-pnl-first-two-sentences-v1；选择算法仍为原MMR，详见[设计8.8](design.md#section-8-8)。
