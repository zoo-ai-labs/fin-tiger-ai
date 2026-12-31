import { zh } from '../locale.js';
import { label, period, rankingTitle, walletName } from '../resultLabels.js';

const STATUS_LABELS = {
  ok: label('查询完成'), partial: label('部分结果'), no_data: label('暂无数据'),
  unknown: label('暂不支持的问题'), needs_clarification: label('请补充信息'), error: label('请求失败'),
};
const FOUR_METRIC_FIELDS = {
  pnl_sol: label('PnL（SOL）'), roi: 'ROI', win_rate: label('胜率'), trade_count: label('交易次数'),
};
const FIELDS = {
  pnl_sol: label('盈亏 (SOL)'), roi: 'ROI', win_rate: label('胜率'), trade_count: label('交易数'),
  closed_trades: label('已平仓交易'), token_count: label('代币数'), data_coverage: label('数据覆盖率'),
  similarity: label('余弦相似度'), cosine_distance: label('余弦距离'),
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
  return <table className="top-wallet-table" aria-label={winRate ? label('钱包胜率排名') : label('钱包盈亏排名')}>
    <thead><tr>
      <th scope="col">{label('排名')}</th><th scope="col">{label('钱包地址')}</th><th scope="col">{winRate ? label('胜率') : label('盈亏金额（SOL）')}</th>
    </tr></thead>
    <tbody>{items.map((item) => {
      return <tr key={item.wallet_address}>
        <td>{item.rank}</td>
        <td><span>{item.wallet_address}</span></td>
        <td>{winRate ? <>
          {item.win_rate_percent == null ? '—' : `${formatAmount(item.win_rate_percent)}%`}
          {item.risk_codes?.includes('SMALL_SAMPLE') && <small>{label('（样本较少）')}</small>}
        </> : formatAmount(item.pnl_sol)}</td>
      </tr>;
    })}</tbody>
  </table>;
}

function RepresentativeTable({ items }) {
  return <section className="representative-metrics">
    <h3>{label('各钱包指标')}</h3>
    <div className="representative-table-wrap">
      <table className="top-wallet-table representative-table" aria-label={label('代表钱包交易指标')}>
        <thead><tr><th scope="col">{label('钱包')}</th><th scope="col">{label('钱包地址')}</th>
          <th scope="col">{label('胜率')}</th><th scope="col">{label('PnL（SOL）')}</th>
          <th scope="col">ROI</th><th scope="col">{label('交易次数')}</th></tr></thead>
        <tbody>{items.map((item) => <tr key={item.wallet_address}>
          <td>{walletName(item.rank)}</td><td><span>{item.wallet_address}</span></td>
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
  return <table className="metric-definition-table" aria-label={label('交易指标名称及含义')}>
    <thead><tr><th scope="col">{label('指标名称')}</th><th scope="col">{label('含义')}</th></tr></thead>
    <tbody>{items.map((item) => <tr key={item.code}>
      <th scope="row">{item.name}</th><td>{item.meaning}</td>
    </tr>)}</tbody>
  </table>;
}

function WatchlistTable({ items }) {
  return <div className="representative-table-wrap"><table className="representative-table" aria-label={label('四项指标观察清单')}>
    <thead><tr><th scope="col">{label('排名')}</th><th scope="col">{label('钱包地址')}</th><th scope="col">{label('PnL（SOL）')}</th>
      <th scope="col">ROI</th><th scope="col">{label('胜率')}</th><th scope="col">{label('交易次数')}</th></tr></thead>
    <tbody>{items.map(item => <tr key={item.wallet_address}><td>{item.rank ?? '—'}</td><td><span>{item.wallet_address}</span></td>
      <td>{formatAmount(item.pnl_sol)}</td><td>{formatAmount(item.roi)}</td><td>{formatAmount(item.win_rate)}</td><td>{item.trade_count ?? '—'}</td>
    </tr>)}</tbody>
  </table></div>;
}

const MATCH_LABELS = {
  pnl_roi: label('PnL与ROI接近'), win_rate_trade_count: label('胜率与交易次数接近'),
  pnl_sol: label('PnL最接近'), roi: label('ROI最接近'), win_rate: label('胜率最接近'), trade_count: label('交易次数最接近'),
};

function ComparisonTable({ data }) {
  const rows = [...(data.target ? [{ ...data.target, isTarget: true }] : []), ...data.items];
  return <section className="representative-metrics"><h3>{label('各钱包四项指标')}</h3>
    <div className="representative-table-wrap"><table className="representative-table" aria-label={label('钱包四指标比较')}>
      <thead><tr><th>{label('钱包')}</th><th>{label('钱包地址')}</th><th>{label('PnL（SOL）')}</th><th>{label('ROI（比率）')}</th>
        <th>{label('胜率（比率）')}</th><th>{label('交易次数')}</th><th>{label('匹配说明')}</th></tr></thead>
      <tbody>{rows.map(item => <tr key={item.wallet_address}>
        <td>{item.isTarget ? label('目标钱包') : walletName(item.rank)}</td><td><span>{item.wallet_address}</span></td>
        <td>{formatAmount(item.pnl_sol)}</td><td>{formatAmount(item.roi)}</td>
        <td>{formatAmount(item.win_rate)}</td><td>{item.trade_count ?? '—'}</td>
        <td>{item.isTarget ? label('参照对象') : (item.matched_views || item.matched_metrics || []).map(key => MATCH_LABELS[key] || key).join(zh ? '、' : ', ') || label('四指标差异化代表')}</td>
      </tr>)}</tbody>
    </table></div>
  </section>;
}

function WalletCard({ item, metricsOnly = false }) {
  return <article className="wallet-card">
    <header>
      {item.rank != null && <strong>#{item.rank} </strong>}
      {item.window_days != null && <strong>{period(item.window_days)} </strong>}
      <span>{item.wallet_address}</span>
    </header>
    {item.available === false && <p className="result__notice">{label('该时间窗暂无数据')}</p>}
    <dl className="wallet-card__metrics">
      {Object.entries(metricsOnly ? FOUR_METRIC_FIELDS : FIELDS).filter(([key]) => metricsOnly || key in item).map(([key, label]) =>
        <div key={key}><dt>{label}</dt><dd>{item[key] ?? '—'}</dd></div>)}
    </dl>
    {!metricsOnly && <>
      <Points title={label('入选原因')} items={item.reasons} />
      <Points title={label('风险提示')} items={item.risk_codes} />
      <Points title={label('缺失原因')} items={item.missing_reasons} />
    </>}

  </article>;
}

export default function ChatResult({ result }) {
  const { status, code, message, data, analysis, meta = {}, disclaimer } = result;
  const showData = status === 'ok' || status === 'partial';
  const winRate = result.scenario === 'top_win_rate';
  const rankingName = winRate ? label('钱包胜率排名') : label('钱包盈亏排名');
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
      {meta.window_days != null ? rankingTitle(rankingName, meta.window_days) : rankingName}
    </p> : definitionResult && status === 'ok' ? <h3>{label('交易指标含义')}</h3> : !((diverseResult || profileResult || watchlistResult) && status === 'ok') && <>
      <div className={'result__status result__status--' + status}>{STATUS_LABELS[status]} · {code}</div>
      <p>{fourMetricResult && showData ? label('以下仅展示已有的四项交易指标。') : label(message)}</p>
    </>}
    {showData && profileSummary && <section className="result__conclusion">
      <h3>{label('钱包交易表现概括')}</h3><p>{profileSummary}</p>
    </section>}
    {showData && profileResult && !profileSummary && (analysis || data?.kind !== 'wallet_profile') &&
      <p className="result__notice">{label('该回答展示版本需更新，以下仅列出四项交易指标；请重新提问以获取三句话概括。')}</p>}
    {showData && watchlistResult && data?.items && <section>
      <h3>{label('钱包观察清单')}</h3><WatchlistTable items={data.items} />
    </section>}
    {showData && diverseResult && analysis && <section className="result__conclusion">
      <h3>{label('差异概括')}</h3><p>{analysis.summary}</p>
    </section>}
    {showData && diverseResult && <RepresentativeTable items={data.items} />}
    {showData && comparisonResult && analysis && <section className="result__conclusion">
      <h3>{label('比较结论')}</h3><p>{analysis.summary}</p>
    </section>}
    {showData && comparisonResult && <ComparisonTable data={data} />}
    {showData && data?.kind === 'similar_wallets' && data.target && <section>
      <h3>{label('目标钱包')}</h3><WalletCard item={data.target} metricsOnly />
    </section>}
    {showData && definitionResult && <MetricDefinitionTable items={data.items} />}
    {showData && !comparisonResult && !diverseResult && !definitionResult && !watchlistResult && !(profileResult && profileSummary) && (compactRanking ? <TopWalletTable items={data.items} winRate={winRate} />
      : data?.items?.map((item, i) => <WalletCard key={i} item={item} metricsOnly={profileResult} />))}
    {showData && !comparisonResult && !compactRanking && !diverseResult && !definitionResult && !fourMetricResult && analysis && <section className="result__analysis">
      <h3>{label('证据解读')}</h3>
      <p>{analysis.summary}</p>
      <Points title={label('要点')} items={analysis.summary_points} />
      <Points title={label('优势')} items={analysis.strengths} />
      <Points title={label('风险')} items={analysis.risks} />
      <Points title={label('局限')} items={analysis.limitations} />
    </section>}
    <footer className="result__meta">
      {!compactSuccess && !definitionResult && meta.window_days != null && <p>{zh ? '时间窗：' : 'Period · '}{period(meta.window_days)} · {meta.currency || 'SOL'}</p>}
      {meta.stale && <p className="result__notice">{label('数据已过期')}</p>}
      {showData && winRate && <p>{label('胜率按盈利和亏损平仓记录统计，零收益平仓不计入；历史胜率不代表未来表现。')}</p>}
      <p>{label(disclaimer || '内容不构成任何投资建议。')}</p>
    </footer>
  </div>;
}
