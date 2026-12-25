import {useEffect,useRef,useState} from 'react'
import {api} from './api'
import {ProjectNavigation} from './ProjectHome'
import {ErrorNotice} from './ErrorNotice'
import {timeLabel} from './executionUi'

type Rule={id:string;text:string;location:string;status:'proposed'|'accepted'|'rejected';origin:string}
type RequirementDocument={id:string;repo:string;token:string;name:string;kind:string;size:number;uploaded_at:string;reviewed_at:string|null;picture_count?:number;pictures_read?:boolean;notes?:string[];ai?:{added:number;refused:number}|null;found_by:string;rules:Rule[]}
type TraceRow={id:string;text:string;document:string;location:string;state:string;why?:string;tests:{suite_id:string;path:string;test:string;status:string;detail?:string}[]}
type Trace={rules:TraceRow[];counts:Record<string,number>;accepted:number;linking:string}

const STATE_TEXT:Record<string,string>={passing:'Holds (tests pass)',failing:'Broken (a test fails)','partly run':'Partly checked','not run':'Tests not run yet','no test':'No test yet'}

function readFile(file:File){
  return new Promise<string>((resolve,reject)=>{
    const reader=new FileReader()
    reader.onload=()=>resolve(String(reader.result).split(',',2)[1]||'')
    reader.onerror=()=>reject(new Error('The file could not be read from this computer.'))
    reader.readAsDataURL(file)
  })
}

export function Requirements({repo}:{repo:string}){
  const [documents,setDocuments]=useState<RequirementDocument[]>([])
  const [trace,setTrace]=useState<Trace>()
  const [error,setError]=useState('')
  const [busy,setBusy]=useState('')
  const [loading,setLoading]=useState(true)
  const [version,setVersion]=useState(0)
  const [open,setOpen]=useState('')
  const [drafts,setDrafts]=useState<Record<string,Rule[]>>({})
  const input=useRef<HTMLInputElement>(null)
  const encoded=encodeURIComponent(repo)
  useEffect(()=>{
    let active=true
    setLoading(true)
    Promise.all([api<RequirementDocument[]>('requirements?repo='+encoded),api<Trace>('requirements/trace?repo='+encoded)])
      .then(([docs,links])=>{if(!active)return;setDocuments(docs);setTrace(links);setOpen(current=>current||docs.find(d=>!d.reviewed_at)?.id||'')})
      .catch(f=>{if(active)setError(f instanceof Error?f.message:String(f))})
      .finally(()=>{if(active)setLoading(false)})
    return()=>{active=false}
  },[encoded,version])
  async function act(label:string,work:()=>Promise<unknown>){
    if(busy)return
    setBusy(label);setError('')
    try{await work();setVersion(v=>v+1)}catch(f){setError(f instanceof Error?f.message:String(f))}finally{setBusy('')}
  }
  async function upload(files:FileList|null){
    const file=files?.[0]
    if(!file)return
    if(file.size>15_000_000){setError('The file is larger than 15 MB.');return}
    await act('Reading '+file.name,async()=>{
      const created=await api<RequirementDocument>('requirements',{repo,name:file.name,content_base64:await readFile(file)})
      setOpen(created.id)
    })
    if(input.current)input.current.value=''
  }
  const rulesOf=(doc:RequirementDocument)=>drafts[doc.id]||doc.rules
  const edit=(doc:RequirementDocument,index:number,change:Partial<Rule>)=>setDrafts(d=>({...d,[doc.id]:rulesOf(doc).map((r,i)=>i===index?{...r,...change}:r)}))
  const counts=(rules:Rule[])=>({accepted:rules.filter(r=>r.status==='accepted').length,rejected:rules.filter(r=>r.status==='rejected').length,proposed:rules.filter(r=>r.status==='proposed').length})
  return <div className="requirements-page">
    <ProjectNavigation repo={repo} active="requirements"/>
    {error&&<div className="error" role="alert"><ErrorNotice message={error}/></div>}
    {busy&&<p className="progress" role="status">{busy}…</p>}
    <section className="surface">
      <div className="section-heading"><div><p className="eyebrow">System file</p><h2>What the product must do</h2></div>
        <div><input ref={input} id="requirements-file" type="file" className="visually-hidden" accept=".docx,.pdf,.xlsx,.txt,.md,.csv" disabled={!!busy} onChange={e=>void upload(e.target.files)}/>
          <label htmlFor="requirements-file" className={'button primary-cta'+(busy?' disabled':'')} aria-disabled={!!busy}>Upload a document</label></div></div>
      <p>Upload the system file of this product (Word, PDF, Excel or text). Tracefold reads it on this computer and lists the rules it finds. You decide which rules count; then each rule shows whether approved tests check it and whether they pass.</p>
      {loading&&!documents.length&&<p role="status">Loading…</p>}
      {!loading&&!documents.length&&<div className="empty-state"><p>No system file yet. Rules with identifiers such as REQ-12 or SRS-3.1 are found exactly; without identifiers, sentences with “shall”, “must” or “يجب” are suggested as rules.</p></div>}
      {documents.map(doc=>{const rules=rulesOf(doc),c=counts(rules),dirty=!!drafts[doc.id];return <article className="environment-row requirement-doc" key={doc.id}>
        <div><h3>{doc.name}</h3><p>{doc.kind} · {rules.length} rule{rules.length===1?'':'s'} found from {doc.found_by} · uploaded {timeLabel(doc.uploaded_at)}{doc.reviewed_at?' · reviewed '+timeLabel(doc.reviewed_at):' · not reviewed yet'}</p>
          {!!doc.picture_count&&!doc.pictures_read&&<p className="notice">{doc.picture_count} picture(s) or scanned page(s) are not read yet. “Find more rules with AI” reads them when the AI server is available.</p>}
          {doc.ai&&<p className="muted">The AI proposed {doc.ai.added} more rule(s){doc.ai.refused?'; '+doc.ai.refused+' were refused because their sentence is not in the document':''}.</p>}
          {!!doc.notes?.length&&<details><summary>Places that could not be read ({doc.notes.length})</summary><ul>{doc.notes.map(n=><li key={n}>{n}</li>)}</ul></details>}
          <p className="muted">{c.accepted} accepted · {c.rejected} rejected · {c.proposed} waiting for your decision</p></div>
        <div className="action-group">
          <button className="button secondary" onClick={()=>setOpen(open===doc.id?'':doc.id)} aria-expanded={open===doc.id}>{open===doc.id?'Hide rules':'Review rules'}</button>
          <button className="button secondary" disabled={!!busy||!!drafts[doc.id]} onClick={()=>void act('The AI is reading '+doc.name+'. A long file can take several minutes',()=>api('requirements/'+doc.id+'/read',{}))}>Find more rules with AI</button>
          <button className="button danger-outline" disabled={!!busy} onClick={()=>{if(window.confirm('Remove '+doc.name+' and its rules from Tracefold? The file on your computer is not changed.'))void act('Removing '+doc.name,()=>api('requirements/'+doc.id,{},'DELETE'))}}>Remove</button></div>
        {open===doc.id&&<div className="requirement-review" style={{flexBasis:'100%'}}>
          {!rules.length&&<p className="empty-state">No rules were found in this document. Add them by hand below.</p>}
          {rules.length>0&&<div className="action-group"><button className="button secondary small" onClick={()=>setDrafts(d=>({...d,[doc.id]:rules.map(r=>r.status==='proposed'?{...r,status:'accepted'}:r)}))}>Accept all waiting</button></div>}
          <table className="clean-table"><thead><tr><th scope="col">Rule</th><th scope="col">Text</th><th scope="col">Where</th><th scope="col">Decision</th></tr></thead><tbody>
            {rules.map((rule,index)=><tr key={index} className={'rule-'+rule.status}>
              <td><input aria-label={'Identifier of rule '+(index+1)} value={rule.id} maxLength={40} onChange={e=>edit(doc,index,{id:e.target.value})} style={{width:'9em'}}/></td>
              <td><textarea aria-label={'Text of rule '+rule.id} value={rule.text} maxLength={2000} rows={2} onChange={e=>edit(doc,index,{text:e.target.value})} style={{width:'100%'}} dir="auto"/></td>
              <td>{rule.location}</td>
              <td><select aria-label={'Decision for rule '+rule.id} value={rule.status} onChange={e=>edit(doc,index,{status:e.target.value as Rule['status']})}>
                <option value="proposed">Waiting</option><option value="accepted">Accept</option><option value="rejected">Not a rule</option></select></td>
            </tr>)}
          </tbody></table>
          <div className="action-group">
            <button className="button secondary small" onClick={()=>setDrafts(d=>({...d,[doc.id]:[...rules,{id:'REQ-'+(rules.length+1),text:'',location:'added by hand',status:'accepted',origin:'manual'}]}))}>Add a rule</button>
            <button className="button primary-cta" disabled={!dirty||!!busy||rules.some(r=>!r.text.trim()||!r.id.trim())} onClick={()=>void act('Saving decisions',async()=>{
              await api('requirements/'+doc.id,{token:doc.token,rules:rules.map(r=>({...r,id:r.id.trim(),text:r.text.trim()}))},'PUT')
              setDrafts(d=>{const next={...d};delete next[doc.id];return next})
            })}>Save decisions</button>
            {dirty&&<button className="button secondary small" onClick={()=>setDrafts(d=>{const next={...d};delete next[doc.id];return next})}>Discard changes</button>}
          </div>
        </div>}
      </article>})}
    </section>
    {trace&&documents.length>0&&<section className="surface">
      <div className="section-heading"><div><p className="eyebrow">Traceability</p><h2>Which rules are checked</h2></div></div>
      {trace.accepted===0?<p className="empty-state">Accept rules above to see which approved tests check them.</p>:<>
        <p>{Object.entries(trace.counts).filter(([,n])=>n>0).map(([state,n])=>n+' '+(STATE_TEXT[state]||state).toLowerCase()).join(' · ')}</p>
        <table className="clean-table"><thead><tr><th scope="col">Rule</th><th scope="col">Text</th><th scope="col">State</th><th scope="col">Tests</th></tr></thead><tbody>
          {trace.rules.map(row=><tr key={row.id+row.document}><td><b>{row.id}</b></td><td dir="auto">{row.text}<div className="muted">{row.document} · {row.location}</div></td>
            <td><span className={'status-badge trace-'+row.state.replace(' ','-')}>{STATE_TEXT[row.state]||row.state}</span></td>
            <td>{row.tests.length?<ul className="plain-list">{row.tests.map(t=><li key={t.suite_id+t.path+t.test}><code>{t.test}</code> · {t.status}{t.detail&&<div dir="auto"><b>What happened:</b> {t.detail.slice(0,240)}</div>}</li>)}</ul>:row.why||'—'}</td></tr>)}
        </tbody></table>
        <p className="muted">{trace.linking}</p></>}
    </section>}
  </div>
}
