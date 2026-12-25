import {useEffect,useState} from 'react'
import {api} from './api'

type Row={id:string;text:string;state:string;why?:string;tests:{test:string;status:string;detail?:string}[]}
const STATE:Record<string,string>={passing:'Holds',failing:'Broken','partly run':'Partly checked','not run':'Not run yet','no test':'No test yet'}

/** The latest run told rule by rule: what the system file expects and what the device did. */
export function RuleResults({repo}:{repo:string}){
  const [trace,setTrace]=useState<{accepted:number;rules:Row[]}>()
  useEffect(()=>{let active=true;api<{accepted:number;rules:Row[]}>('requirements/trace?repo='+encodeURIComponent(repo)).then(t=>{if(active)setTrace(t)}).catch(()=>null);return()=>{active=false}},[repo])
  if(!trace)return null
  const link='#requirements/'+encodeURIComponent(repo)
  if(!trace.accepted)return <section className="surface"><p className="notice"><b>These results are not compared with a system file.</b> They check the code against itself and its comments, so they do not show that the device does what it should. <a href={link}>Add the system file</a></p></section>
  const order=['failing','partly run','no test','not run','passing'],rows=[...trace.rules].sort((a,b)=>order.indexOf(a.state)-order.indexOf(b.state))
  return <section className="surface" aria-labelledby="rules-title"><p className="eyebrow">System file</p><h2 id="rules-title">What the device should do, and what it did</h2>
    <p>{order.map(s=>[s,rows.filter(r=>r.state===s).length] as const).filter(([,n])=>n).map(([s,n])=>n+' '+STATE[s].toLowerCase()).join(' · ')}</p>
    <table className="clean-table"><thead><tr><th scope="col">Rule</th><th scope="col">Expected (system file)</th><th scope="col">Actual (this code)</th><th scope="col">Result</th></tr></thead><tbody>
      {rows.slice(0,200).map(r=>{const bad=r.tests.find(t=>t.detail);return <tr key={r.id}><td><b>{r.id}</b></td><td dir="auto">{r.text}</td>
        <td dir="auto">{bad?.detail?.slice(0,240)||(r.state==='passing'?'As expected':r.why||'—')}</td><td><span className={'status-badge trace-'+r.state.replace(' ','-')}>{STATE[r.state]||r.state}</span></td></tr>})}
    </tbody></table>{rows.length>200&&<p>The first 200 rules are shown. <a href={link}>See all</a></p>}</section>
}
