"""Self-contained research reports, generated from the same summaries as the API."""
from html import escape


def report(summary):
    example = summary.get("source")=="synthetic"
    out = ['''<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>YINCE · Walk-forward results</title>
<style>body{font:16px/1.5 system-ui;color:#111;margin:5% auto;max-width:1100px;padding:0 4%}
h1{font:44px Georgia}h2{margin-top:45px;font-weight:500}small,code{overflow-wrap:anywhere}
table{min-width:100%;font-size:14px;font-variant-numeric:tabular-nums;border-collapse:collapse}
th,td{text-align:right;padding:9px 6px;white-space:nowrap;border-bottom:1px solid #bbb}td:first-child,th:first-child{text-align:left}
div{overflow:auto}summary{cursor:pointer}svg{width:100%} @media print{table{font-size:9px}section{break-before:page}}
</style><body><b>YINCE　 /　 RESEARCH</b><h1>Walk-forward comparison</h1>''']
    out.append("<p>"+("Simulated prices for software checks only." if example else
               "Frozen historical data. The selected universe and adjusted prices can introduce selection and revision bias. The last US window includes a flagged HON price jump. See the sensitivity analysis before interpreting the US results. No live evidence.")+"</p>")
    out.append("""<p>Models share decision dates, eligible assets and execution rules. A signal observed at the close takes effect at the next observed open. Each window starts and ends in cash. Returns average eligible stock returns each day. This diagnostic excludes portfolio rebalancing costs. Costs use absolute changes in target weights including both boundaries.</p>
<p>Intervals show the annualized mean paired daily difference from fixed half exposure using 1,000 circular 20-session block resamples. These exploratory intervals do not adjust for model selection. Zero cash yield, annualization 252.</p>""")
    for m in summary["markets"]:
        out.append(f'<section><h2>{escape(m["market"])} · {m["included"]} / {m["universe"]} symbols</h2>'
                 f'<p>{m["dates"][0]} – {m["dates"][-1]} · {m["sessions"]} sessions · {m["cost_rate"]*10000:.0f} bps one-way · {len(m["excluded"])} excluded symbol-windows</p>')
        curves = m["curves"]
        names = ["Buy & Hold","Half","Adaptive mix" if "Adaptive mix" in curves else "Momentum"]
        vals = [v for k in names for v in curves[k]] + [1.]
        lo,hi=min(vals),max(vals)
        out.append('<svg viewBox="0 0 1000 200" role="img" aria-label="Wealth index from one">')
        for i,name in enumerate(names):
            points = " ".join(f"{j*870/(len(curves[name])-1):.2f},{184-(v-lo)*170/max(hi-lo,.0001):.2f}" for j,v in enumerate(curves[name]))
            dash = ["none","8 4","2 2"][i]
            out.append(f'<g fill="none" stroke="black" stroke-width="1.7" stroke-dasharray="{dash}"><polyline points="{points}"/><path d="M887 {34+i*40}h60"/></g><text x="887" y="{52+i*40}" font-size="13">{escape(name)}</text>')
        out.append('</svg><div><table><thead><tr><th>Model</th><th>Net</th><th>Sharpe</th><th>Max DD</th><th>Mean weight</th><th>Turnover</th><th>Fees</th><th>2× net</th><th>4× net</th><th>95% Δ vs half</th></tr></thead><tbody>')
        for r in m["metrics"]:
            sr = "—" if r["sharpe"] is None else f'{r["sharpe"]:.2f}'
            out.append(f'<tr><td>{escape(r["model"])}</td><td>{r["total"]:.2%}</td><td>{sr}</td><td>{r["drawdown"]:.2%}</td><td>{r["exposure"]:.1%}</td><td>{r["turnover"]:.2f}</td><td>{r["cost"]:.2%}</td><td>{r["cost2x_total"]:.2%}</td><td>{r["cost4x_total"]:.2%}</td><td>{r["ci"][0]:.1%} … {r["ci"][1]:.1%}</td></tr>')
        out.append('</tbody></table></div><h3>Coverage and exclusions</h3>')
        for f in m["folds"]:
            out.append(f'<p>{f["fold"]}　{f["start"]} – {f["end"]}　{f["symbols"]} symbols</p>')
        out.append("<small>"+escape(" · ".join(f"{r['symbol']} / {r['fold']} {','.join(r['reason'])}" for r in m["excluded"]) or "No exclusions")+"</small></section>")
    return "".join(out)+"<hr><code>"+escape(summary.get("fingerprint",""))+"</code></body></html>"

