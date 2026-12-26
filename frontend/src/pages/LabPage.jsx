import { useState } from 'react'
import { useApp } from '../state/AppContext'
import { useAsync } from '../hooks/useAsync'
import { api } from '../api/client'
import { Status } from '../components/Primitives'
import './lab.css'

const num = (x,digits=2) => Number.isFinite(x) ? x.toFixed(digits) : '—'
const pct = x => Number.isFinite(x) ? num(x*100)+'%' : '—'
const count = x => Number.isFinite(x) ? x.toLocaleString('en-US') : '—'
const names = ['benchmark','audit','forward','agent']
const zhNames = ['双市场对照','回测审计','模拟前向','研究 Agent']
const enNames = ['Benchmarks','Audit','Forward test','Research agents']

function Table({heads, rows, selected, select}) {
  return <div className="lab-scroll" tabIndex={0}><table><thead><tr>{heads.map(h=><th key={h}>{h}</th>)}</tr></thead>
    <tbody>{rows.map((r,i)=><tr key={i} data-active={r[0]===selected}>{r.map((v,j)=><td key={j}>{!j && select ? <button aria-pressed={r[0]===selected} onClick={()=>select(r[0])}>{v}</button> : v ?? '—'}</td>)}</tr>)}</tbody></table></div>
}

function Stats({items}) {
  return <dl className="lab-stats">{items.map(([k,v])=><div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
}

function Plot({m,model,zh}) {
  const [index, setIndex] = useState(null)
  const series = [...new Set([model,'Half','Buy & Hold'])]
  const vals = series.flatMap(k=>m.curves[k])
  const low = Math.min(1,...vals), high = Math.max(1,...vals)
  const at = index ?? m.dates.length-1
  const x=i=>48+i*904/(m.dates.length-1)
  const y=n=>18+(high-n)*202/Math.max(.00001,high-low)
  return <figure className="lab-figure">
    <figcaption><b>{m.dates[at]}</b>{series.map((k,i)=><span key={k} className={'series s'+i}>{k}　{num(m.curves[k][at],3)}</span>)}</figcaption>
    <svg viewBox="0 0 972 245" role="img" aria-label={zh?'成本后净值曲线':'Net wealth from one'} onPointerLeave={()=>setIndex(null)}
      onPointerMove={e=>{const r=e.currentTarget.getBoundingClientRect();setIndex(Math.round(Math.min(1,Math.max(0,((e.clientX-r.left)/r.width*972-48)/904))*(m.dates.length-1)))}}>
      {[low,(low+high)/2,high].map((v,i)=><g key={i}><line x1="48" x2="952" y1={y(v)} y2={y(v)} stroke="var(--line)"/><text x="0" y={y(v)+5}>{num(v)}</text></g>)}
      {m.folds.map((f,i)=><g key={i}><line x1={x(i*m.sessions/m.folds.length)} x2={x(i*m.sessions/m.folds.length)} y1="14" y2="220" stroke="var(--line)" strokeDasharray="3 3"/><text x={x(i*m.sessions/m.folds.length)} y="242">{f.start}</text></g>)}
      {series.map((k,i)=><polyline key={k} points={m.curves[k].map((n,j)=>x(j)+','+y(n)).join(' ')} fill="none" className={'s'+i} stroke="currentColor" strokeWidth={i?1.65:2.8} strokeDasharray={i===1?'6 4':undefined}/>)}
      <line x1={x(at)} x2={x(at)} y1="14" y2="220" stroke="var(--line-strong)"/>
      {series.map((k,i)=><circle key={k} cx={x(at)} cy={y(m.curves[k][at])} r="4" className={'s'+i} fill="currentColor"/>)}
    </svg>
    <input aria-label={zh?'查看指定交易日':'Inspect session'} type="range" min="0" max={m.dates.length-1} value={at} onChange={e=>setIndex(Number(e.target.value))}/>
  </figure>
}

function Benchmark({d,t,zh,track}) {
  const [market,setMarket]=useState(0)
  const [model,setModel]=useState(null)
  const bundle=d.full||d.quick
  const m=bundle?.markets?.[market]
  if(!m?.metrics?.length || !m.curves) return <p>{t('先运行离线基准实验。','Run a benchmark first.')}</p>
  const r=m.metrics.find(row=>row.model===model)||m.metrics.at(-1)
  const synthetic=bundle.source==='synthetic'
  return <>
    <div className="lab-row"><h2>{t('成本后的策略表现','After-cost performance')}</h2>
      <div className="lab-switch">{bundle.markets.map((v,i)=><button key={v.market} aria-pressed={i===market} onClick={()=>{setMarket(i);track('market')}}>{synthetic?t('模拟样例','Simulated'):v.market==='US'?t('美股','US'):t('A 股','China A')}</button>)}</div></div>
    <p>{synthetic?t('随机生成的价格，仅用于软件验证。','Simulated paths for software checks only.'):t('冻结股票池，存在选样和复权偏差。各股策略日收益取等权平均，未模拟组合再平衡成本。','Frozen universe with selection and adjustment bias. Daily stock returns are averaged without portfolio rebalancing costs.')}　{m.sessions} {t('个交易日','sessions')} · {m.included}/{m.universe} {t('只标的','symbols')} · {num(m.cost_rate*10000,0)} bp {t('单边','one-way')}</p>
    {m.market==='US'&&!synthetic&&m.quality?.HON?.jumps>0&&<p className="lab-warning">{t('美股末窗保留 HON 的一次价格异常。展开下方排除记录可查看数据标记。','One HON price jump remains in the last US window. See the data flags below.')}</p>}
    <Stats items={[[r.model+' · '+t('累计净收益','Net return'),pct(r.total)],[t('夏普比率','Sharpe'),num(r.sharpe)],[t('最大回撤','Max drawdown'),pct(r.drawdown)],[t('平均仓位','Mean exposure'),pct(r.exposure)]]}/>
    <Plot key={m.market} m={m} model={r.model} zh={zh}/>
    <div className="lab-row"><h3>{t('模型对照','Paired models')}</h3><select aria-label={t('选择模型','Select model')} value={r.model} onChange={e=>{setModel(e.target.value);track('model')}}>{m.metrics.map(a=><option key={a.model}>{a.model}</option>)}</select></div>
    <Table selected={r.model} select={k=>{setModel(k);track('model')}} heads={zh?['模型','净收益','夏普','回撤','换手倍数','费用合计','双倍成本净收益','相对半仓 95% 区间']:['Model','Net','Sharpe','Drawdown','Turnover','Fees','Net at 2× fees','95% Δ vs half']} rows={m.metrics.map(a=>[a.model,pct(a.total),num(a.sharpe),pct(a.drawdown),num(a.turnover),pct(a.cost),pct(a.cost2x_total),a.ci.map(pct).join(' … ')])}/>
    <p>{t('区间按配对日收益差年化，使用 1,000 次、20 日分块重采样，未校正多重比较。各窗口从空仓开始，按下一可用开盘执行，结束时平仓。','Annualized paired mean differences use 1,000 time-block resamples of 20 sessions. No multiplicity correction. Each fold enters from cash at the next available open and liquidates at the end.')}</p>
    {bundle.adjustment && <p><strong>{t('多重比较复核','Multiple testing')}</strong>　{t('两市场共','Both markets · ')} {bundle.adjustment.total} {t('项双侧检验。未校正时有','two-sided comparisons. Before adjustment,')} {bundle.adjustment.unadjusted} {t('项达到 5% 阈值，Holm 校正后有','met the 5% threshold. After Holm adjustment,')} {bundle.adjustment.adjusted} {t('项。此处单独使用','did. This analysis uses')} {count(bundle.adjustment.repetitions)} {t('次分块重采样。','block resamples.')}</p>}
    <details><summary>{t('展开窗口、排除记录与版本','Windows, exclusions and version')}</summary>
    <Table heads={zh?['窗口','开始','结束','标的','选中模型收益']:['Fold','Start','End','Symbols','Selected net']} rows={m.folds.map((f,i)=>[f.fold,f.start,f.end,f.symbols,pct(r.fold_returns[i])])}/>
    <p>{m.excluded?.map(e=>e.symbol+' / '+e.fold+' '+e.reason.join(', ')).join(' · ')||t('没有排除项','No exclusions')}</p><p>{t('快照质量标记（含已排除标的）','Data flags, including exclusions')}　{Object.entries(m.quality||{}).flatMap(([s,v])=>Object.entries(v).filter(([,n])=>n).map(([k,n])=>s+' '+k+' ×'+n)).join(' · ')||'—'}</p><code>{bundle.fingerprint}</code></details>
  </>
}

function Audit({d,t,zh,track}) {
  const v=d.legacy,a=d.audit
  const [future,setFuture]=useState(10)
  return <>
    <h2>{t('模型得分改变了，仓位呢？','Did predictions change exposure?')}</h2>
    {v ? <><p>{t('原 A 股 Composite 的收益逐日等于固定半仓。旧版模型增益结论已撤回。','Fixed half exposure reproduced each archived CN_A return. The attribution has been withdrawn.')}</p>
      <Stats items={[[t('不同得分','Distinct scores'),count(v.unique_scores)],[t('固定半仓记录','Half-weight rows'),count(v.fixed_positions)],[t('逐日最大差异','Max daily error'),num(v.max_return_error)],[t('共同股票窗口','Shared windows'),v.matched_groups]]}/>
      <h3>{t('前缀测试','Prefix stability')}</h3>
      <p>{t('批量归一化曾使后续数据改写过去的仓位。训练期校准后重新测试，样本和执行协议也已更新。','Full-window scaling rewrote earlier decisions. The corrected replay uses training-only calibration, a new sample and execution protocol.')}</p>
      <Table heads={zh?['映射','历史变化数','检查次数']:['Mapping','Revisions','Comparisons']} rows={[[t('全区间缩放','Full-window'),count(v.changed_prefix),count(v.checked_prefix)],[t('同一历史得分重映射','Same scores, causal mapping'),count(v.replacement_changed_prefix),count(v.checked_prefix)],[t('独立复跑','Separate run'),count(v.corrected_changed_prefix),count(v.corrected_checked_prefix)]]}/>
      <label className="lab-demo">{t('示例 · 给得分 [0, 1, 2] 追加','Example · append to [0, 1, 2]')} <b>{future}</b>　{t('旧公式将第三天仓位从 100% 改为','Old mapping changes day 3 from 100% to')} <b>{pct(2/future)}</b><input type="range" min="2" max="20" value={future} onChange={e=>{setFuture(+e.target.value);track('probe')}}/></label>
      <h3>{t('独立复跑 · A 股','Separate replay · China A')}</h3><p>{v.source_window?.join(' — ')} · {v.corrected_groups} {t('组股票与时间窗口，以下按组取均值','symbol-windows, averaged by group')}</p>
      <Table heads={zh?['策略','平均夏普','平均最大回撤','平均仓位']:['Strategy','Mean Sharpe','Mean max DD','Exposure']} rows={Object.entries(v.comparison||{}).map(([k,x])=>[k,num(x.mean_sharpe,4),pct(x.mean_drawdown),pct(x.mean_exposure)])}/></> : <p>{t('尚无旧实验复核文件。','No archive replay available.')}</p>}
    {a && <><h3>{t('合成缺陷测试','Synthetic test cases')}</h3>
    <p>{t('命中','Detected')} {a.tp}/{a.tp+a.fn} · {t('误报','False positives')} {a.fp}/{a.tn+a.fp} · {num(a.seconds,3)} s　{t('仅限本组预设样例。','Applies only to these fixtures.')}</p>
    <details><summary>{t('逐例检查','Inspect cases')}</summary><Table heads={zh?['类别','样例','有缺陷','已检出']:['Type','Case','Defect','Detected']} rows={a.cases.map(c=>[c.category,c.name,String(c.expected),String(c.detected)])}/></details></>}
  </>
}


function Forward({f,t,zh}) {
  const live=f?.live
  if(!live) return <p>{t('等待本地模拟任务。','Waiting for a local paper run.')}</p>
  return <>
    <h2>{t('模拟记录','Paper ledger')}</h2>
    <p>{t('仅记录冻结后新产生的信号。模拟执行，不连接交易账户。','Only newly recorded signals after registration. No brokerage connection.')}　{f.generated_at?.slice(0,19).replace('T',' ')} UTC</p>
    <Stats items={[[t('跟踪组合','Watchlist'),live.watchlist],[t('已记录决策','Decisions'),live.decisions],[t('模拟执行','Executions'),live.executions],[t('数据警报','Alerts'),f.alert_count]]}/>
    {live.models?.length ? <Table heads={zh?['市场','标的','策略','截至','目标','仓位','累计净收益','回撤','漂移']:['Market','Symbol','Strategy','As of','Target','Held','Net','Drawdown','Drift']}
      rows={live.models.map(r=>[r.market,r.symbol,r.model,r.as_of,pct(r.target),pct(r.position),pct(r.net_return),pct(r.drawdown),r.drift?'!':'—'])}/> : live.decisions ? <p>{t('仅展示模拟汇总，未公开逐笔仓位。','Only paper totals are published.')}</p> : <p>{t('暂无新交易日记录。历史行情不会补入前向账本。','No new sessions recorded. Historical decisions are never backfilled.')}</p>}
    <h3>{t('冻结后行情的事后回放','Retrospective replay after the freeze')}</h3>
    <p>{t('复原 8 月版本的目标仓位，统一按下一开盘模拟。回放不等同于盲测。排除标的数','August targets, replayed at the next open. Retrospective comparison only. Excluded symbols')}　{f.excluded_count}</p>
    <p>{Object.entries(f.replay?.periods||{}).map(([key,r])=>key+'　'+r[0]+' — '+r[1]+' ('+r[2]+')').join('　·　')}</p>
    {f.replay?.aggregate?.length ? <Table heads={zh?['市场','模型','股票数','收益中位数','相对 Naive 超额中位数','胜出比例']:['Market','Model','Stocks','Median net','Median Δ vs Naive','Win share']} rows={f.replay.aggregate.map(r=>[r.market,r.model,r.symbols,pct(r.median_return),pct(r.median_excess),r.model==='naive'?'—':pct(r.beat_rate)])}/> : <p>—</p>}
  </>
}

function Agent({a,t,zh}) {
  if(!a?.conditions?.length) return <p>{t('暂无评测。','No evaluation available.')}</p>
  return <><h2>{t('多一个审核角色，有帮助吗？','Does an extra reviewer help?')}</h2>
    <p>{a.model||a.engine} · {a.task_count} {t('道设计题，只评最终答案标签。两角色使用相同模型，工具组额外收到程序计算的证据。','designed tasks graded on final labels only. Both roles use the same model. Tool conditions receive computed evidence.')}</p>
    <Table heads={zh?['实验条件','通过','准确率','错误肯定','重复一致率','首轮 Token','首轮耗时']:['Condition','Passed','Accuracy','False claims','Repeat agreement','First tokens','Time']} rows={a.conditions.map(r=>[({single:t('单角色','Single'),multi:t('双角色','Dual'),single_tools:t('单角色与工具','Single + tools'),multi_tools:t('双角色与工具','Dual + tools')})[r.id]||r.id,r.successes+'/'+r.tasks,pct(r.success_rate),r.false_claims,pct(r.replay_rate),count(r.tokens),num(r.seconds,1)+' s'])}/>
    <p>{t('样本较小，只对本批任务负责。重复一致率衡量两次答案是否相同，答错也可能一致。','This small task set cannot establish general superiority. Identical repeated answers can both be wrong.')}</p>
    {a.study && <><h3>{t('复核案例 · 高波动时调整动量仓位','Case study · Sizing momentum during high volatility')}</h3>
    <p>{t('四段测试受影响的股票日分别为','Affected stock-days per block')} {a.study.affected.join(' / ')}。{t('每段至少需要 12 个。审核角色的判断为','Each block requires at least 12. Reviewer verdict')} <b>{a.study.reviewer}</b>。{t('按预设规则得到','Rule-based decision')} <b>{a.study.verdict}</b>。</p></>}
    {a.loop && <><h3>{t('自主实验 · 独立历史样本','Agent-led trial · Separate historical sample')}</h3>
    <p>{a.loop.actions?.join(' → ')}</p>
    <Table heads={zh?['验证参数','高波动夏普差','受影响股票日']:['Validation variant','High-volatility Δ Sharpe','Affected stock-days']} rows={Object.entries(a.loop.trials||{}).map(([k,r])=>[k,num(r.delta,5),r.affected])}/>
    <p>{t('程序按验证结果锁定','Selected on validation')} {a.loop.choice} · {a.loop.calls} {t('次调用','calls')} · {a.loop.holdout_reads} {t('次读取历史留出集','holdout read')} · {a.loop.verdict}</p></>}
    <h3>{t('在本地复核','Verify locally')}</h3><code>python -m yince agent verify</code>
  </>
}

export function Lab({data,zh,offline=false}) {
  const initial = new URLSearchParams(location.search).get('tab')
  const [tab,setTab]=useState(names.includes(initial)?initial:names[0])
  const [events,setEvents]=useState({})
  const [start]=useState(Date.now)
  const [feedback,setFeedback]=useState('')
  const t=(a,b)=>zh?a:b
  function track(action) {setEvents(old=>action in old?old:{...old,[action]:Math.round((Date.now()-start)/1000)})}
  const props={d:data,zh,t,track}
  function choose(id) {
    setTab(id);track(id)
    if(!offline){const u=new URL(location.href);u.searchParams.set('tab',id);history.replaceState(history.state,'',u)}
  }
  function save() {
    const link=document.createElement('a')
    link.href=URL.createObjectURL(new Blob([JSON.stringify({schema:1,elapsed:Math.round((Date.now()-start)/1000),firstActions:events,feedback},null,2)],{type:'application/json'}))
    link.download='yince-feedback-'+Date.now()+'.json'
    link.click()
    setTimeout(()=>URL.revokeObjectURL(link.href),1000)
  }
  return <main className="lab" id="main">
    <div className="lab-row lab-kicker"><span>YINCE　 /　 RESEARCH LAB</span>
    {!offline && <a href={'/strategy/model-evaluation?lang='+(zh?'zh':'en')}>{t('研究档案 ↗','Research archive ↗')}</a>}</div>
    <h1>{t('策略验证实验室','Strategy validation')}</h1>
    {data.published_at && <p>{t('公开研究快照 · 更新于','Research snapshot · Published')} {data.published_at.slice(0,16).replace('T',' ')} UTC　{t('模拟账本仅显示发布时的汇总。','Paper ledger totals reflect the publication date.')}</p>}
    {offline && <details className="lab-trial" open><summary>{t('本地试用 · 完成四项操作并导出反馈','Offline trial · Four actions and feedback')}</summary>
    <p>{t('本地冻结快照，全程离线。勾选只记录首次操作时间。','Frozen local snapshot. First action times stay on this device.')}</p>
    {['market','model','probe','forward'].map((k,i)=><span key={k}>{k in events?'✓':'○'} {(zh?['切换市场','选择另一个模型','在回测审计中拖动得分','查看模拟前向']:['Switch market','Select another model','Adjust audit score','Inspect forward test'])[i]}　</span>)}
    <p><textarea aria-label={t('反馈','Feedback')} placeholder={t('哪个结果最难理解？请勿填写个人信息。','What was confusing? Omit personal details.')} value={feedback} onChange={e=>setFeedback(e.target.value)} maxLength={1500}/></p>
    <button onClick={save}>{t('下载反馈 JSON','Save feedback JSON')}</button></details>}
    <nav aria-label={t('实验类型','Study type')}>{names.map((id,i)=><button key={id} aria-pressed={id===tab} onClick={()=>choose(id)}>{(zh?zhNames:enNames)[i]}</button>)}</nav>
    {tab==='benchmark'&&<Benchmark {...props}/>}
    {tab==='audit'&&<Audit {...props}/>}
    {tab==='forward'&&<Forward f={data.forward} {...props}/>}
    {tab==='agent'&&<Agent a={data.agent} {...props}/>}
  </main>
}

export default function LabPage(){
  const {language}=useApp()
  const result=useAsync(api.lab,[],true)
  const zh=language==='zh'
  if(result.status!=='success')return <main className="page"><Status state={result.status} onRetry={result.run}>{result.status==='error'?(zh?'无法读取实验':'Unable to load'):(zh?'正在读取实验':'Loading studies')}</Status></main>
  return <Lab data={result.data} zh={zh}/>
}

