import {ErrorNotice} from './ErrorNotice'
import {useState} from 'react'
import type {ExecutionProfile,RepositorySuite} from './executionTypes'
import {JobProgress} from './JobProgress'
import {runJob,type Job} from './jobs'

export type Strength={caught:number;total:number;score:number;line_coverage?:string;suite_hash:string;measured_at:string;
  survivors:{path:string;line:number;code:string;change:string;explanation:string}[];missing_lines:Record<string,number[]>}

export function strengthOf(suite:RepositorySuite):Strength|undefined{
  const value=(suite as RepositorySuite&{strength?:Strength}).strength
  return value&&value.suite_hash===suite.suite_hash?value:undefined
}

/**
 * How well the approved tests protect the code: Tracefold plants one small bug at a
 * time in lines the tests execute and counts how many the tests notice.
 */
export function StrengthPanel({profile,suite,locked,onSuite}:{profile:ExecutionProfile;suite:RepositorySuite;locked:boolean;onSuite:(s:RepositorySuite,draft?:boolean)=>void}){
  const [job,setJob]=useState<Job>(),[error,setError]=useState('')
  const [measured,setMeasured]=useState<Strength>()
  const strength=measured&&measured.suite_hash===suite.suite_hash?measured:strengthOf(suite)
  const missing=strength?Object.values(strength.missing_lines||{}).reduce((n,l)=>n+l.length,0):0
  const busy=locked||!!job
  async function measure(){
    setError('')
    try{const result=await runJob<Strength>('executions/profiles/'+profile.id+'/suites/'+suite.id+'/strength',{},j=>setJob(j as Job));setMeasured(result);onSuite({...suite,strength:result} as RepositorySuite)}
    catch(e){setError(e instanceof Error?e.message:String(e))}finally{setJob(undefined)}
  }
  async function strengthen(){
    setError('')
    try{const draft=await runJob<RepositorySuite>('executions/profiles/'+profile.id+'/suites/'+suite.id+'/strengthen',{},j=>setJob(j as Job));onSuite(draft,true)}
    catch(e){setError(e instanceof Error?e.message:String(e))}finally{setJob(undefined)}
  }
  const color=!strength?undefined:strength.score>=80?'var(--success)':strength.score>=60?'var(--warning)':'var(--danger)'
  return <section className="surface strength-panel" style={{marginTop:'14px'}}>
    <div className="section-heading"><div><p className="eyebrow">Test strength</p><h3 style={{margin:0}}>Would these tests catch a new bug?</h3></div>
      {strength&&<strong style={{fontSize:'26px',color}}>{strength.score}%</strong>}</div>
    {!strength&&<p>Line coverage only says code ran. Tracefold plants small, realistic bugs one at a time (a <code>&lt;</code> that becomes <code>&lt;=</code>, a wrong number, a missing <code>not</code>) in the lines your tests run, and counts how many the tests notice.</p>}
    {strength&&<>
      <p><strong>The tests caught {strength.caught} of {strength.total} planted bugs.</strong> {strength.line_coverage?`They run ${strength.line_coverage}% of the lines. `:''}
        {strength.survivors.length?`${strength.survivors.length} changes went unnoticed${missing?`, and ${missing} line(s) never run`:''}.`:'Every planted bug was caught.'}</p>
      <div aria-hidden="true" style={{height:'8px',borderRadius:'4px',background:'var(--border,var(--border))',overflow:'hidden',margin:'6px 0 10px'}}><div style={{height:'100%',width:strength.score+'%',background:color}}/></div>
      {strength.survivors.length>0&&<details open={strength.survivors.length<=6}><summary>Changes no test noticed ({strength.survivors.length})</summary>
        <ul style={{margin:'8px 0',paddingLeft:'18px'}}>{strength.survivors.slice(0,25).map(s=><li key={s.path+s.line+s.change} style={{marginBottom:'4px'}}>{s.path.split('/').at(-1)} line {s.line}: {s.change} in <code>{s.code}</code></li>)}</ul></details>}
    </>}
    <JobProgress job={job}/>
    <ErrorNotice message={error}/>
    <div className="action-group">
      <button className={'button '+(strength?'secondary':'')} disabled={busy} onClick={()=>void measure()}>{strength?'Measure again':'Measure test strength'}</button>
      {strength&&(strength.survivors.length>0||missing>0)&&<button className="button" disabled={busy} onClick={()=>void strengthen()}>Write tests for these gaps</button>}
    </div>
    {strength&&(strength.survivors.length>0||missing>0)&&<p className="field-help">Creates a new draft: your approved tests stay unchanged, new tests are added and checked against your code, and you review them before they count.</p>}
  </section>
}
