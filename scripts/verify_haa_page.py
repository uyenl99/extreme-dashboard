"""Validate HAA data reconciliation and public/member presentation boundaries."""
from pathlib import Path
from html.parser import HTMLParser
import json, sys
import numpy as np
import pandas as pd
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from generate_haa_page import render, sharpe
class Tables(HTMLParser):
    def __init__(self): super().__init__(); self.tables=[]; self.active=None; self.row=None; self.cell=None
    def handle_starttag(self,tag,attrs):
        if tag=='table': self.active=[]
        elif tag=='tr' and self.active is not None: self.row=[]
        elif tag in ('td','th') and self.row is not None: self.cell=''
    def handle_data(self,data):
        if self.cell is not None: self.cell+=data
    def handle_endtag(self,tag):
        if tag in ('td','th') and self.cell is not None: self.row.append(self.cell); self.cell=None
        elif tag=='tr' and self.row is not None: self.active.append(self.row); self.row=None
        elif tag=='table' and self.active is not None: self.tables.append(self.active); self.active=None
source=ROOT/'data/haa'
public=(ROOT/'haa.html').read_text(encoding='utf-8'); member=(ROOT/'api/_member-content/haa.html').read_text(encoding='utf-8')
assert public==render(source,'public') and member==render(source,'member'),'Committed pages differ from generator'
for marker in ['id="current-month"','data-model-weights','<h2>Latest Alert</h2>','<h2>Latest 20 Historical Trades</h2>']:
    assert marker not in public and marker in member
for marker in ['haa-dbc-chart','Trading Costs and Execution Timing','After Publication','Longer History']:
    assert marker not in public and marker not in member
for marker in ['haa-equity-chart','Strategy FAQ','Portfolio Comparison','Monthly Returns']:
    assert marker in public and marker in member
p=Tables(); p.feed(public)
monthly=next(t for t in p.tables if t[0][:2]==['Year','Jan'])
r=pd.read_csv(source/'exact_etfs_monthly_returns.csv',index_col=0,parse_dates=True)
actual={int(row[0]):row for row in monthly[1:]}
for date,row in r.iterrows(): assert actual[date.year][date.month]==f'{row["HAA net 5bp"]*100:.1f}%'
assert sum(cell!='—' for row in monthly[1:] for cell in row[1:13])==len(r)
for year,g in r.groupby(r.index.year): assert actual[year][13]==f'{((1+g["HAA net 5bp"]).prod()-1)*100:.1f}%'
eq=pd.read_csv(source/'exact_etfs_daily_equity.csv',index_col=0)
assert np.allclose((1+r).prod(),eq.iloc[-1])
assert f'{sharpe(eq["HAA net 5bp"]):.2f} Sharpe Ratio' in (ROOT/'strategies.html').read_text()
for filename in ['strategies.html','members.html']:
    s=(ROOT/filename).read_text(encoding='utf-8'); assert s.count('<h2>Hybrid Asset Allocation (HAA)</h2>')==1
    expected_cagr=(float(eq['HAA net 5bp'].iloc[-1])**(12/len(r))-1)*100
    assert f'{expected_cagr:.1f}% Backtest CAGR' in s
m=Tables(); m.feed(member)
history=next(t for t in m.tables if t[0][:2]==['Month','Signal'])
targets=pd.read_csv(source/'exact_etfs_targets.csv',index_col=0,parse_dates=True)
trades=pd.read_csv(source/'exact_etfs_HAA_net_5bp_trades.csv',parse_dates=['signal_date','date'])
snapshot=json.loads((source/'current_snapshot.json').read_text())
for row in history[1:]:
    month=pd.Period(row[0],freq='M')
    if row[-1].startswith('Open through'):
        assert row[1]==snapshot['signal_date']
        assert row[2]==snapshot['execution_date']+' open'
    else:
        execution=trades.loc[trades['date'].dt.to_period('M')==month]
        assert len(execution)==1
        assert row[1]==str(execution.iloc[0].signal_date.date())
        assert row[2]==str(execution.iloc[0].date.date())+' open'
assert len(history)==21
assert snapshot['signal_date']==str(targets.index[-1].date())
assert pd.Timestamp(snapshot['as_of'])>=targets.index[-1]
assert snapshot['as_of'] in member
if (source/'refresh_info.json').exists():
    info=json.loads((source/'refresh_info.json').read_text())
    assert info['latest_session']==snapshot['as_of']
    assert pd.Timestamp(info['complete_month_end'])==pd.Timestamp(eq.index[-1])==targets.index[-1]
for filename in ['haa.html','api/_member-content/haa.html','position-calculator.js']:
    s=(ROOT/filename).read_text(encoding='utf-8'); assert '\u00e2\u20ac' not in s
print(f'PASS: card metrics, {len(r)} monthly returns, annual compounding, charts, allocation dates, snapshot, and public/member boundaries')

assert 'SGOV' in targets.columns and 'BIL' in targets.columns
assert info['cash_etf']=='SGOV' and info['execution']=='next-session open'
assert snapshot['execution']=='next-session open'
assert pd.Timestamp(snapshot['execution_date'])>targets.index[-1]
assert 'next trading session open' in public
assert 'December 2015' in public
assert (targets.loc[targets.index<'2020-06-01','SGOV']==0).all()
assert (targets.loc[targets.index>='2020-06-01','BIL']==0).all()
assert (targets.loc[targets.index<'2020-06-01','BIL']>0).any()
sessions=pd.to_datetime(eq.index)
for row in trades.itertuples():
    assert sessions.get_loc(pd.Timestamp(row.date))==sessions.get_loc(pd.Timestamp(row.signal_date))+1
fees=pd.Series(1-.0005*trades.traded_notional.values,index=pd.to_datetime(trades.date)).reindex(sessions,fill_value=1).cumprod()
assert np.allclose(eq['HAA net 5bp'].values/eq['HAA gross'].values,fees.values)
print('PASS: SGOV targets, MOO execution dates, and all transaction fees')
