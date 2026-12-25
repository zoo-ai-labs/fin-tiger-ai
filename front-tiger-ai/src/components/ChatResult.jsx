const STATUS_LABELS = {
  ok: '查询完成', partial: '部分结果', no_data: '暂无数据',
  unknown: '暂不支持的问题', needs_clarification: '请补充信息', error: '请求失败',
};
const FOUR_METRIC_FIELDS = {
  pnl_sol: 'PnL（SOL）', roi: 'ROI', win_rate: '胜率', trade_count: '交易次数',
};
const FIELDS = {
  pnl_sol: '盈亏 (SOL)', roi: 'ROI', win_rate: '胜率', trade_count: '交易数',
  closed_trades: '已平仓交易', token_count: '代币数', data_coverage: '数据覆盖率',
  similarity: '余弦相似度', cosine_distance: '余弦距离',
};

function Points({ title, items }) {
  if (!items?.length) return null;
  return <section className="result__section"><h3>{title}</h3><ul>
    {items.map((item, i) => <li key={i}>{typeof item === 'string' ? item : item.text}</li>)}
  </ul></section>;
}

// Display-only trimming: never parse financial decimals as JavaScript Number.
export function formatAmount(value) {
  if (value == null) return '—';
  const text = String(value);
  if (!/^-?\d+(?:\.\d+)?$/.test(text)) return text;
  const trimmed = text.includes('.') ? text.replace(/0+$/, '').replace(/\.$/, '') : text;
  return trimmed === '-0' ? '0' : trimmed;
}

function TopWalletTable({ items, winRate = false }) {
  return <table className="top-wallet-table" aria-label={winRate ? '钱包胜率排名' : '钱包盈亏排名'}>
    <thead><tr>
      <th scope="col">排名</th><th scope="col">钱包地址</th><th scope="col">{winRate ? '胜率' : '盈亏金额（SOL）'}</th>
    </tr></thead>
    <tbody>{items.map((item) => {
      return <tr key={item.wallet_address}>
        <td>{item.rank}</td>
        <td><span>{item.wallet_address}</span></td>
        <td>{winRate ? <>
          {item.win_rate_percent == null ? '—' : `${formatAmount(item.win_rate_percent)}%`}
          {item.risk_codes?.includes('SMALL_SAMPLE') && <small>（样本较少）</small>}
        </> : formatAmount(item.pnl_sol)}</td>
      </tr>;
    })}</tbody>
  </table>;
}

function RepresentativeTable({ items }) {
  return <section className="representative-metrics">
    <h3>各钱包指标</h3>
    <div className="representative-table-wrap">
      <table className="top-wallet-table representative-table" aria-label="代表钱包交易指标">
        <thead><tr><th scope="col">钱包</th><th scope="col">钱包地址</th>
          <th scope="col">胜率</th><th scope="col">PnL（SOL）</th>
          <th scope="col">ROI</th><th scope="col">交易次数</th></tr></thead>
        <tbody>{items.map((item) => <tr key={item.wallet_address}>
          <td>钱包{item.rank}</td><td><span>{item.wallet_address}</span></td>
          <td>{item.win_rate_percent == null ? '—' : `${formatAmount(item.win_rate_percent)}%`}</td>
          <td>{formatAmount(item.pnl_sol)}</td>
          <td>{item.roi_percent == null ? '—' : `${formatAmount(item.roi_percent)}%`}</td>
          <td>{item.trade_count ?? '—'}</td>
        </tr>)}</tbody>
      </table>
    </div>
  </section>;
}

function MetricDefinitionTable({ items }) {
  return <table className="metric-definition-table" aria-label="交易指标名称及含义">
    <thead><tr><th scope="col">指标名称</th><th scope="col">含义</th></tr></thead>
    <tbody>{items.map((item) => <tr key={item.code}>
      <th scope="row">{item.name}</th><td>{item.meaning}</td>
    </tr>)}</tbody>
  </table>;
}

function WatchlistTable({ items }) {
  return <div className="representative-table-wrap"><table className="representative-table" aria-label="四项指标观察清单">
    <thead><tr><th scope="col">排名</th><th scope="col">钱包地址</th><th scope="col">PnL（SOL）</th>
      <th scope="col">ROI</th><th scope="col">胜率</th><th scope="col">交易次数</th></tr></thead>
    <tbody>{items.map(item => <tr key={item.wallet_address}><td>{item.rank ?? '—'}</td><td><span>{item.wallet_address}</span></td>
      <td>{formatAmount(item.pnl_sol)}</td><td>{formatAmount(item.roi)}</td><td>{formatAmount(item.win_rate)}</td><td>{item.trade_count ?? '—'}</td>
    </tr>)}</tbody>
  </table></div>;
}

const MATCH_LABELS = {
  pnl_roi: 'PnL与ROI接近', win_rate_trade_count: '胜率与交易次数接近',
  pnl_sol: 'PnL最接近', roi: 'ROI最接近', win_rate: '胜率最接近', trade_count: '交易次数最接近',
};

function ComparisonTable({ data }) {
  const rows = [...(data.target ? [{ ...data.target, isTarget: true }] : []), ...data.items];
  return <section className="representative-metrics"><h3>各钱包四项指标</h3>
    <div className="representative-table-wrap"><table className="representative-table" aria-label="钱包四指标比较">
      <thead><tr><th>钱包</th><th>钱包地址</th><th>PnL（SOL）</th><th>ROI（比率）</th>
        <th>胜率（比率）</th><th>交易次数</th><th>匹配说明</th></tr></thead>
      <tbody>{rows.map(item => <tr key={item.wallet_address}>
        <td>{item.isTarget ? '目标钱包' : `钱包${item.rank}`}</td><td><span>{item.wallet_address}</span></td>
        <td>{formatAmount(item.pnl_sol)}</td><td>{formatAmount(item.roi)}</td>
        <td>{formatAmount(item.win_rate)}</td><td>{item.trade_count ?? '—'}</td>
        <td>{item.isTarget ? '参照对象' : (item.matched_views || item.matched_metrics || []).map(key => MATCH_LABELS[key] || key).join('、') || '四指标差异化代表'}</td>
      </tr>)}</tbody>
    </table></div>
  </section>;
}

function WalletCard({ item, metricsOnly = false }) {
  return <article className="wallet-card">
    <header>
      {item.rank != null && <strong>#{item.rank} </strong>}
      {item.window_days != null && <strong>{item.window_days} 天 </strong>}
      <span>{item.wallet_address}</span>
    </header>
    {item.available === false && <p className="result__notice">该时间窗暂无数据</p>}
    <dl className="wallet-card__metrics">
      {Object.entries(metricsOnly ? FOUR_METRIC_FIELDS : FIELDS).filter(([key]) => metricsOnly || key in item).map(([key, label]) =>
        <div key={key}><dt>{label}</dt><dd>{item[key] ?? '—'}</dd></div>)}
    </dl>
    {!metricsOnly && <>
      <Points title="入选原因" items={item.reasons} />
      <Points title="风险提示" items={item.risk_codes} />
      <Points title="缺失原因" items={item.missing_reasons} />
    </>}

  </article>;
}

export default function ChatResult({ result }) {
  const { status, code, message, data, analysis, meta = {}, disclaimer } = result;
  const showData = status === 'ok' || status === 'partial';
  const winRate = result.scenario === 'top_win_rate';
  const rankingName = winRate ? '钱包胜率排名' : '钱包盈亏排名';
  const compactRanking = (result.scenario === 'top_wallets' || winRate) && data?.kind === 'wallet_rank';
  const compactSuccess = compactRanking && status === 'ok';
  const diverseResult = result.scenario === 'diverse_wallets' && data?.kind === 'diverse_wallets';
  const comparisonResult = ['multi_view_wallets', 'metric_nearest_wallets', 'max_diverse_wallets'].includes(data?.kind);
  const profileResult = result.scenario === 'wallet_profile';
  const watchlistResult = ['filtered_watchlist', 'diverse_watchlist', 'watchlist'].includes(result.scenario);
  const fourMetricResult = profileResult || watchlistResult;
  // Only the versioned four-metric profile may contribute prose. Legacy payloads
  // still expose their core numbers, never their extra metrics or old analysis.
  const profileSummary = profileResult && data?.kind === 'wallet_profile'
    && meta.answer_policy === 'profile-four-metrics-three-sentences-v1'
    && typeof analysis?.summary === 'string' && analysis.summary.trim()
    ? analysis.summary : null;
  const definitionResult = result.scenario === 'metric_definitions' && data?.kind === 'metric_definitions';
  return <div className="result">
    {compactSuccess ? <p className="top-wallet-title">
      {meta.window_days != null ? `最近${meta.window_days}天${rankingName}` : rankingName}
    </p> : definitionResult && status === 'ok' ? <h3>交易指标含义</h3> : !((diverseResult || profileResult || watchlistResult) && status === 'ok') && <>
      <div className={'result__status result__status--' + status}>{STATUS_LABELS[status]} · {code}</div>
      <p>{fourMetricResult && showData ? '以下仅展示已有的四项交易指标。' : message}</p>
    </>}
    {showData && profileSummary && <section className="result__conclusion">
      <h3>钱包交易表现概括</h3><p>{profileSummary}</p>
    </section>}
    {showData && profileResult && !profileSummary && (analysis || data?.kind !== 'wallet_profile') &&
      <p className="result__notice">该回答展示版本需更新，以下仅列出四项交易指标；请重新提问以获取三句话概括。</p>}
    {showData && watchlistResult && data?.items && <section>
      <h3>钱包观察清单</h3><WatchlistTable items={data.items} />
    </section>}
    {showData && diverseResult && analysis && <section className="result__conclusion">
      <h3>差异概括</h3><p>{analysis.summary}</p>
    </section>}
    {showData && diverseResult && <RepresentativeTable items={data.items} />}
    {showData && comparisonResult && analysis && <section className="result__conclusion">
      <h3>比较结论</h3><p>{analysis.summary}</p>
    </section>}
    {showData && comparisonResult && <ComparisonTable data={data} />}
    {showData && data?.kind === 'similar_wallets' && data.target && <section>
      <h3>目标钱包</h3><WalletCard item={data.target} metricsOnly />
    </section>}
    {showData && definitionResult && <MetricDefinitionTable items={data.items} />}
    {showData && !comparisonResult && !diverseResult && !definitionResult && !watchlistResult && !(profileResult && profileSummary) && (compactRanking ? <TopWalletTable items={data.items} winRate={winRate} />
      : data?.items?.map((item, i) => <WalletCard key={i} item={item} metricsOnly={profileResult} />))}
    {showData && !comparisonResult && !compactRanking && !diverseResult && !definitionResult && !fourMetricResult && analysis && <section className="result__analysis">
      <h3>证据解读</h3>
      <p>{analysis.summary}</p>
      <Points title="要点" items={analysis.summary_points} />
      <Points title="优势" items={analysis.strengths} />
      <Points title="风险" items={analysis.risks} />
      <Points title="局限" items={analysis.limitations} />
    </section>}
    <footer className="result__meta">
      {!compactSuccess && !definitionResult && meta.window_days != null && <p>时间窗：{meta.window_days} 天 · {meta.currency || 'SOL'}</p>}
      {meta.stale && <p className="result__notice">数据已过期</p>}
      {showData && winRate && <p>胜率按盈利和亏损平仓记录统计，零收益平仓不计入；历史胜率不代表未来表现。</p>}
      <p>{disclaimer || '内容不构成任何投资建议。'}</p>
    </footer>
  </div>;
}
