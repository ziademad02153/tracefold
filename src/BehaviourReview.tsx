import {useMemo,useState} from 'react'
import type {RepositorySuite} from './executionTypes'
import {VerdictNote,type FailureVerdict} from './Verdict'

type Preview={status:string;summary:string;verdict?:FailureVerdict['verdict'];confidence?:FailureVerdict['confidence'];explanation?:string}
type SelfCheck={path:string;rounds:number;repaired:string[];dropped:{test:string;reason:string}[];preview:Record<string,Preview>;corrected_to_spec?:{test:string;rule:string;reason:string}[]}
type Decision={kind:'keep'|'reject'|'correct';text:string}

export function testNames(code:string){return [...code.matchAll(/^(?:async\s+)?def\s+(test_\w+)\s*\(/gm)].map(m=>m[1])}

/**
 * Review generated tests as behaviour statements. Each draft was already run
 * against the current code, so the reviewer sees which expectations the code
 * meets today and, for the rest, an assessment of which side is likely wrong.
 */
export function BehaviourReview({suite,locked,onApply}:{suite:RepositorySuite;locked:boolean;onApply:(rejected:string[],corrections:Record<string,string>)=>Promise<void>}){
  const descriptions=useMemo(()=>Object.fromEntries(((suite.metadata.scenarios as {name:string;description:string}[]|undefined)||[]).map(s=>[s.name,s.description])),[suite])
  const checks=useMemo(()=>Object.fromEntries(((suite.metadata.self_check as SelfCheck[]|undefined)||[]).map(c=>[c.path,c])),[suite])
  const [decisions,setDecisions]=useState<Record<string,Decision>>({})
  const [filter,setFilter]=useState<'all'|'failing'>('all')
  const rows=suite.files.flatMap(file=>testNames(file.content).map(name=>({id:file.path+'::'+name,file:file.path,name,
    description:descriptions[name]||name.replace(/^test_/,'').replaceAll('_',' '),preview:checks[file.path]?.preview?.[name]})))
  const failing=rows.filter(r=>r.preview&&r.preview.status!=='passed')
  const passing=rows.filter(r=>r.preview?.status==='passed')
  const repaired=Object.values(checks).reduce((n,c)=>n+c.repaired.length,0)
  const dropped=Object.values(checks).flatMap(c=>c.dropped)
  const decided=Object.entries(decisions).filter(([,d])=>d.kind!=='keep')
  const invalid=decided.some(([,d])=>d.kind==='correct'&&!d.text.trim())
  const shown=filter==='failing'?failing:rows
  const set=(id:string,d:Partial<Decision>)=>setDecisions(v=>({...v,[id]:{...(v[id]??{kind:'keep',text:''}),...d}}))

  return <section className="behaviour-review">
    <div className="review-summary" style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(170px,1fr))',gap:'10px',margin:'10px 0'}}>
      <div className="surface" style={{padding:'10px 12px'}}><strong style={{fontSize:'20px'}}>{rows.length}</strong><p className="muted" style={{margin:0}}>behaviours to confirm</p></div>
      {Object.keys(checks).length>0&&<>
        <div className="surface" style={{padding:'10px 12px'}}><strong style={{fontSize:'20px',color:'var(--success)'}}>{passing.length}</strong><p className="muted" style={{margin:0}}>your code already meets</p></div>
        <div className="surface" style={{padding:'10px 12px'}}><strong style={{fontSize:'20px',color:failing.length?'var(--danger)':undefined}}>{failing.length}</strong><p className="muted" style={{margin:0}}>your code does not meet · look at these first</p></div>
      </>}
    </div>
    {(repaired>0||dropped.length>0)&&<p className="field-help">Before showing this draft, Tracefold ran it against your code{repaired?` and repaired ${repaired} test(s) that crashed in their own code`:''}{dropped.length?`; ${dropped.length} test(s) could not be repaired and were removed`:''}.</p>}
    {(()=>{const aligned=Object.values(checks).flatMap(c=>c.corrected_to_spec||[]);return aligned.length>0&&<details open><summary>{aligned.length} test(s) were adjusted to follow a documented rule. Check that these rules are right.</summary><ul>{aligned.map(a=><li key={a.test}><code>{a.test}</code> · rule: “{a.rule}”</li>)}</ul></details>})()}
    {(()=>{const prior=(suite.metadata.strengthened_from as {previously_approved?:string[];score?:number}|undefined);return prior?<p className="notice">This draft adds tests for gaps found by the strength check ({prior.score}% of planted bugs caught). Tests in {prior.previously_approved?.length} previously approved file(s) are unchanged; focus your review on the new ones.</p>:null})()}
    {dropped.length>0&&<details><summary>Removed tests ({dropped.length})</summary><ul>{dropped.map(d=><li key={d.test}><code>{d.test}</code> · {d.reason}</li>)}</ul></details>}
    <p>For each statement, decide whether it describes how your project <em>should</em> behave. A passing test is not automatically right: it may confirm a bug that already exists.</p>
    {failing.length>0&&<div className="action-group" role="group" aria-label="Filter behaviours"><button className={'button '+(filter==='all'?'':'secondary')} onClick={()=>setFilter('all')}>All ({rows.length})</button><button className={'button '+(filter==='failing'?'':'secondary')} onClick={()=>setFilter('failing')}>Not met by current code ({failing.length})</button></div>}
    <ol className="behaviour-list" style={{listStyle:'none',padding:0,margin:'12px 0'}}>
      {shown.map(row=>{
        const d=decisions[row.id]||{kind:'keep',text:''}
        const status=row.preview?.status
        return <li key={row.id} className="surface" style={{padding:'12px 14px',marginBottom:'8px',borderLeft:`4px solid ${status==='passed'?'var(--success)':status?'var(--danger)':'var(--border)'}`,opacity:d.kind==='reject'?0.6:1}}>
          <div style={{display:'flex',justifyContent:'space-between',gap:'12px',flexWrap:'wrap'}}>
            <p style={{margin:0,fontWeight:600,textDecoration:d.kind==='reject'?'line-through':undefined}}>{row.description}</p>
            {status&&<span className="badge" style={{color:status==='passed'?'var(--success)':'var(--danger)'}}>{status==='passed'?'Your code meets this':'Your code does not meet this'}</span>}
          </div>
          <p className="muted" style={{margin:'2px 0 6px',fontSize:'12px',fontFamily:'monospace'}}>{row.name} · {row.file.split('/').at(-1)}</p>
          {status&&status!=='passed'&&row.preview?.summary&&<p style={{margin:'4px 0',fontSize:'13px'}}><span className="muted">Observed:</span> <code>{row.preview.summary}</code></p>}
          {row.preview?.verdict&&<VerdictNote verdict={{verdict:row.preview.verdict,confidence:row.preview.confidence||'low',explanation:row.preview.explanation||''}}/>}
          <fieldset disabled={locked} style={{border:0,padding:0,margin:'6px 0 0',display:'flex',gap:'14px',flexWrap:'wrap'}}>
            <legend className="sr-only">Decision for {row.name}</legend>
            <label><input type="radio" name={'d-'+row.id} checked={d.kind==='keep'} onChange={()=>set(row.id,{kind:'keep'})}/> Correct behaviour</label>
            <label><input type="radio" name={'d-'+row.id} checked={d.kind==='reject'} onChange={()=>set(row.id,{kind:'reject'})}/> Not how it should work · remove</label>
            <label><input type="radio" name={'d-'+row.id} checked={d.kind==='correct'} onChange={()=>set(row.id,{kind:'correct'})}/> Should work differently…</label>
          </fieldset>
          {d.kind==='correct'&&<textarea aria-label={'Correct behaviour for '+row.name} rows={2} maxLength={2000} style={{width:'100%',marginTop:'6px'}} placeholder="Describe the correct behaviour, e.g. “When the door opens, the heater must switch off within one update.”" value={d.text} onChange={e=>set(row.id,{text:e.target.value})}/>}
        </li>})}
    </ol>
    {decided.length>0&&<div className="action-group">
      <button className="button" disabled={locked||invalid} onClick={()=>void onApply(decided.filter(([,d])=>d.kind==='reject').map(([id])=>id),Object.fromEntries(decided.filter(([,d])=>d.kind==='correct').map(([id,d])=>[id,d.text.trim()]))).then(()=>setDecisions({}))}>
        Apply {decided.length} change{decided.length>1?'s':''}
      </button>
      <button className="button secondary" disabled={locked} onClick={()=>setDecisions({})}>Clear decisions</button>
      {invalid&&<span className="error" style={{fontSize:'13px'}}>Describe each corrected behaviour first.</span>}
    </div>}
  </section>
}
