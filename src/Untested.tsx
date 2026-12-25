import type {RepositorySuite} from './executionTypes'

type Part={function:string;from:number;to:number;code:string}
type Module={module:string;lines:number;stopped:boolean;note:string;parts:Part[];changes:number|null;mistakes:{line:number;code:string;change:string}[]}
export type UntestedReport={rules:{id:string;text:string;reason:string}[];modules:Module[]}

const count=(n:number,one:string,many=one+'s')=>`${n} ${n===1?one:many}`

/** What no test checks, so that a finished draft is not mistaken for a complete one. */
export function Untested({suite}:{suite:RepositorySuite}){
  const found=suite.metadata.untested as UntestedReport|undefined
  if(!found)return null
  const open=found.modules.filter(m=>m.lines||m.changes||m.stopped||m.note),lines=open.reduce((n,m)=>n+m.lines,0),changes=open.reduce((n,m)=>n+(m.changes||0),0)
  if(!found.rules.length&&!open.length){
    // Said only when everything was really measured: a quick check does not plant mistakes, a skipped file was not looked at, and a note means something is missing.
    const measured=found.modules.length>0&&found.modules.every(m=>m.changes!==null)&&!(suite.metadata.skipped_modules as unknown[]|undefined)?.length
    const rules=((suite.metadata.system_file as {rules?:number}|undefined)?.rules||0)>0
    return measured?<p className="notice"><strong>Nothing was left out in these files.</strong> {rules?'Every rule has a test, every':'Every'} line was run, and every small planted mistake was noticed.</p>:null
  }
  const unsure=open.filter(m=>m.note||m.stopped).length
  const summary=[found.rules.length&&count(found.rules.length,'rule'),lines&&count(lines,'line')+' of code',changes&&count(changes,'small change')+' no test notices',unsure&&count(unsure,'file')+' not measured completely'].filter(Boolean).join(' · ')
  return <details className="surface untested" open={found.rules.length>0}>
    <summary><strong>What is still not tested</strong>{summary&&<span className="muted"> {summary}</span>}</summary>
    {found.rules.length>0&&<table className="clean-table"><thead><tr><th scope="col">Rule</th><th scope="col">What the device should do</th><th scope="col">Why there is no test</th></tr></thead><tbody>
      {found.rules.map(r=><tr key={r.id}><td><b>{r.id}</b></td><td dir="auto">{r.text}</td><td>{r.reason}</td></tr>)}</tbody></table>}
    {open.map(m=><details key={m.module}><summary><code>{m.module}</code> <span className="muted">{[m.lines&&count(m.lines,'line')+' never run',m.changes&&count(m.changes,'small change')+' not noticed',m.stopped&&'the AI server stopped before the end',m.note].filter(Boolean).join(' · ')}</span></summary>
      {m.parts.length>0&&<><p>Lines no test runs:</p><ul>{m.parts.map(p=><li key={p.from}>{p.function}, line {p.from}{p.to>p.from?'–'+p.to:''}: <code>{p.code}</code></li>)}</ul></>}
      {m.mistakes.length>0&&<><p>If the code changed like this, no test would notice. Some of these make no real difference:</p><ul>{m.mistakes.map((x,i)=><li key={i}>line {x.line}: {x.change.replaceAll('`','')} in <code>{x.code}</code></li>)}</ul></>}
    </details>)}
  </details>
}
