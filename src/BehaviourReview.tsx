import {useEffect,useMemo,useState} from 'react'
import type {RepositorySuite} from './executionTypes'
import {VerdictNote,type FailureVerdict} from './Verdict'

type Preview={status:string;summary:string;verdict?:FailureVerdict['verdict'];confidence?:FailureVerdict['confidence'];explanation?:string}
type SelfCheck={path:string;rounds:number;repaired:string[];dropped:{test:string;reason:string}[];preview:Record<string,Preview>;corrected_to_spec?:{test:string;rule:string;reason:string}[]}
type Decision={kind:'keep'|'reject'|'correct';text:string}

/** 'tests/test_tracefold_src_app_pricing_ab12cd_paths.py' -> 'app/pricing.py' (best effort, for headings only). */
function moduleOf(file:string){
  const base=file.split('/').at(-1)||file
  const m=base.match(/^test_tracefold_(.+?)_[0-9a-f]{6}(?:_paths|_extra_[0-9a-f]{6})?\.py$/)
  if(m)return m[1].replace(/^src_/,'')
  const c=base.match(/^test_(.+?)(?:_(?:edges|paths|extra|more\d+|rules\d+))?_[0-9a-f]{6}(?:_\w+)?\.(?:c|cc|cpp)$/)
  return c?c[1].replace(/^src_/,''):base
}

/** Test names in the order they are written: Python functions, Unity functions (C) and GoogleTest cases (C++, "Suite.Name"). */
export function testNames(code:string){
  return [...code.matchAll(/^(?:async\s+)?def\s+(test_\w+)\s*\(|^[ \t]*void[ \t]+(test_\w+)[ \t]*\([ \t]*(?:void)?[ \t]*\)\s*\{|^[ \t]*TEST(?:_F)?[ \t]*\([ \t]*(\w+)[ \t]*,[ \t]*(\w+)[ \t]*\)\s*\{/gm)]
    .map(m=>m[1]||m[2]||m[3]+'.'+m[4])
}

/**
 * Review generated tests as behaviour statements. Each draft was already run
 * against the current code, so the reviewer sees which expectations the code
 * meets today and, for the rest, an assessment of which side is likely wrong.
 */
export function BehaviourReview({suite,locked,onApply,onPending}:{suite:RepositorySuite;locked:boolean;onPending:(unsaved:number)=>void;onApply:(rejected:string[],corrections:Record<string,string>)=>Promise<void>}){
  const descriptions=useMemo(()=>Object.fromEntries(((suite.metadata.scenarios as {name:string;description:string}[]|undefined)||[]).map(s=>[s.name,s.description])),[suite])
  const checks=useMemo(()=>Object.fromEntries(((suite.metadata.self_check as SelfCheck[]|undefined)||[]).map(c=>[c.path,c])),[suite])
  const [decisions,setDecisions]=useState<Record<string,Decision>>({})
  const rows=suite.files.flatMap(file=>testNames(file.content).map(name=>({id:file.path+'::'+name,file:file.path,name,
    description:descriptions[name]||name.replace(/^test_/,'').replaceAll('_',' '),preview:checks[file.path]?.preview?.[name]})))
  const failing=rows.filter(r=>r.preview&&r.preview.status!=='passed')
  const passing=rows.filter(r=>r.preview?.status==='passed')
  const repaired=Object.values(checks).reduce((n,c)=>n+c.repaired.length,0)
  const dropped=Object.values(checks).flatMap(c=>c.dropped)
  const decided=Object.entries(decisions).filter(([,d])=>d.kind!=='keep')
  // Approving with unsaved decisions would lock tests the reviewer just rejected, so the page is told about them.
  useEffect(()=>{onPending(decided.length)},[decided.length])
  useEffect(()=>()=>onPending(0),[])
  const invalid=decided.some(([,d])=>d.kind==='correct'&&!d.text.trim())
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
    {(()=>{const aligned=Object.values(checks).flatMap(c=>c.corrected_to_spec||[]);return aligned.length>0&&<details><summary>Tracefold corrected {aligned.length} test{aligned.length>1?'s':''} to match rules written in your code’s documentation</summary><ul>{aligned.map(a=><li key={a.test}>{descriptions[a.test]||a.test} · rule: “{a.rule}”</li>)}</ul></details>})()}
    {(()=>{const prior=(suite.metadata.strengthened_from as {previously_approved?:string[];score?:number}|undefined);return prior?<p className="notice">This draft adds tests for gaps found by the strength check ({prior.score}% of planted bugs caught). Tests in {prior.previously_approved?.length} previously approved file(s) are unchanged; focus your review on the new ones.</p>:null})()}
    {dropped.length>0&&<details><summary>Removed tests ({dropped.length})</summary><ul>{dropped.map(d=><li key={d.test}><code>{d.test}</code> · {d.reason}</li>)}</ul></details>}
    {(()=>{
      const wrongByAi=failing.filter(r=>r.preview?.verdict==='wrong_expectation')
      const renderRow=(row:typeof rows[number])=>{
        const d=decisions[row.id]||{kind:'keep',text:''}
        const status=row.preview?.status
        return <li key={row.id} className="surface" style={{padding:'12px 14px',marginBottom:'8px',borderLeft:`4px solid ${status==='passed'?'var(--success)':status?'var(--danger)':'var(--border)'}`,opacity:d.kind==='reject'?0.6:1}}>
          <div style={{display:'flex',justifyContent:'space-between',gap:'12px',flexWrap:'wrap'}}>
            <p style={{margin:0,fontWeight:600,color:'var(--ink)',textDecoration:d.kind==='reject'?'line-through':undefined}}>{row.description}</p>
            {status&&<span className="badge" style={{color:status==='passed'?'var(--success)':'var(--danger)'}}>{status==='passed'?'Works today':'Does not work today'}</span>}
          </div>
          {status&&status!=='passed'&&row.preview?.summary&&<p className="short-reason">{row.preview.summary}</p>}
          {row.preview?.verdict&&<VerdictNote verdict={{verdict:row.preview.verdict,confidence:row.preview.confidence||'low',explanation:row.preview.explanation||''}}/>}
          <fieldset disabled={locked} style={{border:0,padding:0,margin:'6px 0 0',display:'flex',gap:'14px',flexWrap:'wrap'}}>
            <legend className="sr-only">Decision for {row.name}</legend>
            <label><input type="radio" name={'d-'+row.id} checked={d.kind==='keep'} onChange={()=>set(row.id,{kind:'keep'})}/> Yes, it should work like this</label>
            <label><input type="radio" name={'d-'+row.id} checked={d.kind==='reject'} onChange={()=>set(row.id,{kind:'reject'})}/> No, remove this test</label>
            <label><input type="radio" name={'d-'+row.id} checked={d.kind==='correct'} onChange={()=>set(row.id,{kind:'correct'})}/> It should work differently…</label>
          </fieldset>
          {d.kind==='correct'&&<textarea aria-label={'Correct behaviour for '+row.name} rows={2} maxLength={2000} style={{width:'100%',marginTop:'6px'}} placeholder="Describe the correct behaviour, e.g. “When the door opens, the heater must switch off.”" value={d.text} onChange={e=>set(row.id,{text:e.target.value})}/>}
        </li>}
      const byModule=(list:typeof rows)=>Object.entries(list.reduce((acc,r)=>{(acc[moduleOf(r.file)]??=[]).push(r);return acc},{} as Record<string,typeof rows>))
      return <>
        <div className="review-guide notice">
          <strong>{failing.length?`Look at the ${failing.length} behaviour${failing.length>1?'s that do':' that does'} not work today.`:'Everything Tracefold wrote already works with your code.'}</strong>
          {' '}{failing.length?'For each one decide: is that how your project should work (then your code has a bug), or is the test wrong (remove it)? The AI note helps you decide.':'Skim the list if you like, then approve.'}
          {' '}The {passing.length} behaviour{passing.length===1?'':'s'} that already work can usually be accepted as they are.
        </div>
        {wrongByAi.length>0&&<div className="action-group" style={{margin:'10px 0'}}>
          <button className="button secondary" disabled={locked} onClick={()=>setDecisions(v=>({...v,...Object.fromEntries(wrongByAi.map(r=>[r.id,{kind:'reject' as const,text:''}]))}))}>
            Remove the {wrongByAi.length} test{wrongByAi.length>1?'s':''} the AI thinks {wrongByAi.length>1?'are':'is'} wrong
          </button>
        </div>}
        {failing.length>0&&<>
          <h3 className="review-group-title">Needs your decision · {failing.length}</h3>
          <ol className="behaviour-list" style={{listStyle:'none',padding:0,margin:'8px 0'}}>{failing.map(renderRow)}</ol>
        </>}
        <details className="surface review-passing" open={!failing.length}>
          <summary><strong>Already works · {passing.length+rows.filter(r=>!r.preview).length}</strong> <span className="muted">usually fine to accept as is</span></summary>
          {byModule(rows.filter(r=>r.preview?.status!=='failed'&&r.preview?.status!=='error')).map(([module,list])=><div key={module}>
            {suite.files.length>1&&<p className="eyebrow" style={{marginTop:'14px'}}>Tests for {module}</p>}
            <ol className="behaviour-list" style={{listStyle:'none',padding:0,margin:'6px 0'}}>{list.map(renderRow)}</ol>
          </div>)}
        </details>
      </>
    })()}
    {decided.length>0&&<div className="action-group">
      <button className="button" disabled={locked||invalid} onClick={()=>void onApply(decided.filter(([,d])=>d.kind==='reject').map(([id])=>id),Object.fromEntries(decided.filter(([,d])=>d.kind==='correct').map(([id,d])=>[id,d.text.trim()]))).then(()=>setDecisions({}))}>
        Save my {decided.length} decision{decided.length>1?'s':''}
      </button>
      <button className="button secondary" disabled={locked} onClick={()=>setDecisions({})}>Clear decisions</button>
      {invalid&&<span className="error" style={{fontSize:'13px'}}>Describe each corrected behaviour first.</span>}
    </div>}
  </section>
}
