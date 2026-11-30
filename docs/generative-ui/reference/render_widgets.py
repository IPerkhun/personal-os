"""Runnable reference, not a replacement for production agent code. Stdlib only.
Each widget is trusted HTML; data is escaped. Unknown/invalid input should fall
back to text at the caller. No LLM, persistence or Telegram network here.
"""
from html import escape
from datetime import date
import calendar
import math
import zlib

CSS = '''<style>
body{margin:0;color:var(--tg-theme-text-color,#19232f);font:15px system-ui,sans-serif} .w{padding:12px 14px 16px;overflow-wrap:anywhere}.h{font-weight:650;font-size:16px;margin:0 0 12px}.muted{color:var(--tg-theme-hint-color,#687789);font-size:12px}.big{font-size:30px;font-weight:650;line-height:1.25; font-variant-numeric:tabular-nums}.med{font-size:20px;font-weight:650}.row{display:flex;align-items:center;justify-content:space-between;gap:8px;margin:6px 0}.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.cell{background:var(--tg-theme-secondary-bg-color,#f1f4f7);padding:9px;border-radius:8px}.track{background:var(--tg-theme-secondary-bg-color,#e5e9ee);height:8px;border-radius:8px;overflow:hidden;margin:9px 0}.fill{height:100%;background:var(--tg-theme-button-color,#299bd8);border-radius:8px}.sep{border-top:1px solid var(--tg-theme-section-separator-color,#dce3e9);padding-top:8px;margin-top:10px}.accent{color:var(--tg-theme-link-color,#237db5)}.cal{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:3px;text-align:center}.day{padding:5px 0;border-radius:6px;font-size:13px}.marked{background:var(--tg-theme-button-color,#299bd8);color:var(--tg-theme-button-text-color,#fff)}.done{text-decoration:line-through;color:var(--tg-theme-hint-color,#687789)}.pill{border-radius:5px;padding:3px 6px;background:var(--tg-theme-secondary-bg-color,#f1f4f7);font-size:11px}.axis{fill:currentColor;font-size:11px}.rule{stroke:currentColor;stroke-opacity:.16}.trend{fill:none;stroke:var(--tg-theme-button-color,#299bd8);stroke-width:2.4;stroke-linejoin:round;stroke-linecap:round}.dot{fill:var(--tg-theme-button-color,#299bd8)}svg{width:100%;height:auto;display:block} table{border-collapse:collapse;width:100%;font-size:13px}th,td{padding:6px 4px;text-align:left;border-bottom:1px solid var(--tg-theme-section-separator-color,#e1e6ec)}th{font-weight:650}p{margin:6px 0} .segments{display:flex;height:10px;overflow:hidden;border-radius:5px;margin:10px 0}.key{display:inline-block;width:9px;height:9px;border-radius:2px;margin-right:6px}
</style>'''
PALETTE = ('#5689c5','#49a486','#d4a34b','#9681c5','#cf7967','#7799a0')

def s(x):
    if not isinstance(x, str) or len(x)>500: raise ValueError('expected bounded string')
    return escape(x, quote=True)

def n(x):
    if isinstance(x,bool) or not isinstance(x,(int,float)) or not math.isfinite(x) or abs(x)>1e15: raise ValueError('expected finite number')
    return x

def fmt(x): return f'{n(x):,.6f}'.rstrip('0').rstrip('.').replace(',',' ').replace('.',',')
def arr(x,lo=1,hi=12):
    if not isinstance(x,list) or not lo<=len(x)<=hi: raise ValueError('invalid list length')
    return x

def heading(d): return f'<div class="h">{s(d["title"])}</div>'
def muted(x): return f'<div class="muted">{s(x)}</div>'
def row(a,b): return f'<div class="row"><span>{a}</span><span>{b}</span></div>'
def bar(p): return f'<div class="track"><div class="fill" style="width:{max(0,min(100,p)):.2f}%"></div></div>'
def unit(d): return s(d.get('unit',''))
def metric(d):
    return heading(d)+f'<div class="big">{fmt(d["value"])} <span class="muted">{unit(d)}</span></div>'+ (muted(d['detail']) if d.get('detail') else '')
def progress(d):
    total,current=n(d['total']),n(d['current'])
    if total<=0 or current<0: raise ValueError('invalid progress')
    pct=current/total*100
    if not math.isfinite(pct): raise ValueError('invalid percentage')
    rest=max(0,total-current)
    return heading(d)+row(f'<span class="big">{fmt(current)} / {fmt(total)}</span>',f'<span class="muted">{pct:.0f}%</span>')+bar(pct)+f'<div class="muted">Осталось {fmt(rest)} {unit(d)}</div>'+(muted('Цель превышена') if current>total else '')
def metrics_grid(d):
    return heading(d)+'<div class="grid">'+''.join(f'<div class="cell">{muted(i["label"])}<div class="med">{fmt(i["value"])} <span class="muted">{unit(i)}</span></div></div>' for i in arr(d['items'],1,6))+'</div>'
def checklist(d):
    items=arr(d['items'],1,12)
    if any(type(i['done']) is not bool for i in items): raise ValueError('done must be boolean')
    done=sum(i['done'] for i in items)
    return heading(d)+muted(f'Выполнено {done} из {len(items)}')+bar(done/len(items)*100)+''.join(f'<div class="row"><span class="{"done" if i["done"] else ""}">{"✓" if i["done"] else "○"} {s(i["label"])}</span></div>' for i in items)
def timeline(d):
    statuses={'done':'Завершено','active':'В процессе','planned':'Запланировано','event':'Событие'}
    icons={'done':'✓','active':'◉','planned':'○','event':'•'}
    return heading(d)+''.join(f'<div class="sep"><b>{icons[i["status"]]} {s(i["label"])}</b>{muted(i.get("date", "")+ (" · " if i.get("date") else "")+statuses[i["status"]])}</div>' for i in arr(d['items'],1,10))
def calendar_widget(d):
    y,m=map(int,d['month'].split('-')); date(y,m,1)
    if d['month']!=f'{y:04d}-{m:02d}': raise ValueError('month format')
    first,last=calendar.monthrange(y,m)
    marks=arr(d['days'],0,31)
    if any(type(i) is not int or not 1<=i<=last for i in marks): raise ValueError('invalid day')
    days=''.join(f'<span class="muted">{x}</span>' for x in ['Пн','Вт','Ср','Чт','Пт','Сб','Вс'])+'<span></span>'*first
    days+=''.join(f'<span class="day {"marked" if i in marks else ""}">{i}</span>' for i in range(1,last+1))
    return heading(d)+f'<div class="cal">{days}</div>'+muted(d.get('legend','Отмеченные дни'))
def reminder(d):
    # Display only; creation/changes belong to actual scheduler tool.
    return heading(d)+f'<div class="big">{s(d["time"])}</div><p>{s(d["schedule"])}</p>'+muted(d.get('detail',''))
def breakdown(d):
    items=arr(d['items'],1,6); vals=[n(i['value']) for i in items]
    if any(v<0 for v in vals): raise ValueError('negative breakdown')
    total=sum(vals)
    if total<=0: raise ValueError('empty breakdown')
    seg=''.join(f'<div style="width:{v/total*100:.3f}%;background:{PALETTE[j]}"></div>' for j,v in enumerate(vals))
    rows=''.join(row(f'<span class="key" style="background:{PALETTE[j]}"></span>{s(i["label"])}',f'{fmt(v)} {unit(d)} · {v/total*100:.0f}%') for j,(i,v) in enumerate(zip(items,vals)))
    return heading(d)+f'<div class="big">{fmt(total)} <span class="muted">{unit(d)}</span></div><div class="segments">{seg}</div>'+rows
def comparison(d):
    cols=arr(d['columns'],2,3); rows=arr(d['rows'],1,8)
    if any(len(r['values'])!=len(cols) for r in rows): raise ValueError('column mismatch')
    return heading(d)+'<table><thead><tr><th></th>'+''.join(f'<th>{s(x)}</th>' for x in cols)+'</tr></thead><tbody>'+''.join(f'<tr><th>{s(r["label"])}</th>'+''.join(f'<td>{s(v)}</td>' for v in r['values'])+'</tr>' for r in rows)+'</tbody></table>'
def bar_chart(d):
    items=arr(d['items'],1,10); vals=[n(i['value']) for i in items]
    if min(vals)<0: raise ValueError('negative bar values unsupported; text fallback')
    peak=max(vals) or 1
    return heading(d)+''.join(row(s(i['label']),f'<b>{fmt(v)} {unit(d)}</b>')+bar(v/peak*100) for i,v in zip(items,vals))
def line_chart(d):
    points=arr(d['points'],2,24); vals=[n(i['value']) for i in points]; labels=[s(i['label']) for i in points]
    # Equal spacing = ordered samples, not elapsed time. Preserve dates in labels.
    low,high=min(vals),max(vals); pad=(high-low)*.12 or max(abs(high)*.05,1); low-=pad; high+=pad
    x=lambda j:48+j*248/(len(vals)-1); y=lambda v:14+104*(high-v)/(high-low)
    coords=' '.join(f'{x(j):.1f},{y(v):.1f}' for j,v in enumerate(vals))
    lines=''.join(f'<line class="rule" x1="48" x2="296" y1="{y(v):.1f}" y2="{y(v):.1f}"/><text class="axis" x="2" y="{y(v)+4:.1f}">{fmt(v)}</text>' for v in [high,(high+low)/2,low])
    dots=''.join(f'<circle class="dot" cx="{x(j):.1f}" cy="{y(v):.1f}" r="2.8"/>' for j,v in enumerate(vals))
    ticks=f'<text class="axis" x="48" y="139">{labels[0][:60]}</text><text class="axis" x="296" y="139" text-anchor="end">{labels[-1][:60]}</text>'
    return heading(d)+f'<div class="muted">{unit(d)} · последовательность наблюдений</div><svg viewBox="0 0 308 146">{lines}<polyline class="trend" points="{coords}"/>{dots}{ticks}</svg>'+muted('Последнее значение: '+fmt(vals[-1]))
def knowledge(d):
    return heading(d)+f'<p>{s(d["summary"])}</p>'+(' '.join(f'<span class="pill">{s(t)}</span>' for t in arr(d.get('tags',[]),0,6)))+ ('<div class="sep">'+muted(d['detail'])+'</div>' if d.get('detail') else '')

REGISTRY={'metric':metric,'progress':progress,'metrics_grid':metrics_grid,'line_chart':line_chart,'checklist':checklist,'timeline':timeline,'calendar':calendar_widget,'reminder':reminder,'breakdown':breakdown,'comparison':comparison,'bar_chart':bar_chart,'knowledge':knowledge}

def render(component):
    return REGISTRY[component['type']](component)

def widget(components):
    fragments=[render(c) for c in arr(components,1,3)]
    html=CSS+'<div class="w">'+ '<div class="sep"></div>'.join(fragments)+'</div>'
    raw=html.encode('utf-8')
    if len(raw)>32768 or len(zlib.compress(raw,9))>4096 or '\x00' in html: raise ValueError('Telegram widget size/profile limit')
    return html
