import {ErrorNotice} from './ErrorNotice'
import {useEffect,useRef,useState} from 'react'
import {api} from './api'
import type {ExecutionProfile,GenerationCatalog,ProviderView,RepositorySuite} from './executionTypes'
import {clearDraft,draftKey,keepDraft,readDraft} from './draftStorage'
import {StatusBadge,statusText,timeLabel} from './executionUi'
import {downloadText} from './download'
import {BehaviourReview} from './BehaviourReview'
import {Untested} from './Untested'
import {StrengthPanel} from './StrengthPanel'
import {JobProgress} from './JobProgress'
import {runJob,type Job} from './jobs'

export function RepositorySuiteFlow({profile,view,onProfile,focusSuiteId,disabled=false,onBusyChange}:{profile:ExecutionProfile;view?:ProviderView;onProfile:(p:ExecutionProfile)=>void;focusSuiteId?:string;disabled?:boolean;onBusyChange:(value:string)=>void}){
  const [catalog,setCatalog]=useState<GenerationCatalog>(),[suites,setSuites]=useState<RepositorySuite[]>([])
  const [selected,setSelected]=useState<string[]>([]),[intent,setIntent]=useState(''),[search,setSearch]=useState('')
  const [options,setOptions]=useState<Record<string,unknown>>({}),[suite,setSuite]=useState<RepositorySuite>()
  // One editable buffer per generated file; a sharded suite has one file per module.
  const [codes,setCodes]=useState<string[]>([]),[fileIndex,setFileIndex]=useState(0),[busy,setBusy]=useState(''),[error,setError]=useState('')
  const code=codes[fileIndex]??''
  const [loadErrors,setLoadErrors]=useState<string[]>([]),[loading,setLoading]=useState(true),[fixedRef,setFixedRef]=useState('')
  const [storageFailed,setStorageFailed]=useState(false),[restored,setRestored]=useState(false)
  const [job,setJob]=useState<Job>()
  const [unsaved,setUnsaved]=useState(0)
  const mounted=useRef(true),loadVersion=useRef(0),operation=useRef(false),initialFocus=useRef(false)
  const Options=view?.GenerationOptions
  const changedFiles=suite?suite.files.map((f,i)=>codes[i]!==undefined&&codes[i]!==f.content):[]
  const edited=!!suite&&suite.state==='draft'&&changedFiles.some(Boolean)
  const locked=disabled||!!busy||['generating','running','preparing'].includes(profile.state)
  const max=catalog?.max_selection||3
  useEffect(()=>{mounted.current=true;return()=>{mounted.current=false}},[])
  async function load(){
    const version=++loadVersion.current;setLoading(true)
    const [history,context]=await Promise.allSettled([api<RepositorySuite[]>('executions/suites?repo='+encodeURIComponent(profile.repo)),api<GenerationCatalog>('executions/profiles/'+profile.id+'/generation-context')])
    if(!mounted.current||version!==loadVersion.current)return
    const errors=[]
    if(history.status==='fulfilled')setSuites(history.value.filter(s=>s.provider_id===profile.provider_id));else errors.push('Saved suites could not be loaded. Retry to reconnect to their records.')
    if(context.status==='fulfilled')setCatalog(context.value);else{setCatalog(undefined);errors.push(context.reason instanceof Error?context.reason.message:'Source modules could not be loaded.')}
    setLoadErrors(errors);setLoading(false)
  }
  useEffect(()=>{void load()},[profile.id,profile.environment?.id,profile.state])
  function adopt(item:RepositorySuite){
    const key=draftKey(item.repo,item.id,item.suite_hash)
    const saved=item.files.map(f=>f.content)
    const local=item.state==='draft'?readDraft(key,saved.length):undefined
    if(item.state!=='draft')clearDraft(key)
    setSuite(item);setFileIndex(0);setCodes(local??saved);setRestored(local!==undefined&&local.some((c,i)=>c!==saved[i]));setStorageFailed(false);setError('')
  }
  useEffect(()=>{if(!initialFocus.current&&!suite&&focusSuiteId){const item=suites.find(s=>s.id===focusSuiteId);if(item){initialFocus.current=true;adopt(item)}}},[suites,focusSuiteId,suite?.id])
  useEffect(()=>{
    if(!edited)return
    function unload(event:BeforeUnloadEvent){event.preventDefault();event.returnValue=''}
    function navigation(event:MouseEvent){
      const anchor=event.target instanceof Element?event.target.closest('a'):null
      if(!anchor||anchor.target==='_blank'||!anchor.hash||anchor.hash==='#main-content'||anchor.hash===location.hash)return
      if(!window.confirm(storageFailed?'Browser storage is unavailable. Leaving will discard unsaved edits. Leave anyway?':'Leave this view with unsaved test edits? A local copy is kept in this tab.')){event.preventDefault();event.stopPropagation()}
    }
    window.addEventListener('beforeunload',unload);document.addEventListener('click',navigation,true)
    return()=>{window.removeEventListener('beforeunload',unload);document.removeEventListener('click',navigation,true)}
  },[edited,storageFailed])
  function changeCode(next:string){
    const updated=codes.map((c,i)=>i===fileIndex?next:c)
    setCodes(updated);setRestored(false)
    if(suite){const key=draftKey(suite.repo,suite.id,suite.suite_hash);if(updated.every((c,i)=>c===suite.files[i]?.content))clearDraft(key);else setStorageFailed(!keepDraft(key,updated))}
  }
  function choose(id:string){
    if(edited&&!window.confirm(storageFailed?'Browser storage is unavailable. Switching will discard unsaved edits. Switch anyway?':'Switch suites? Your unsaved edits will stay in this tab.'))return
    initialFocus.current=true
    const item=suites.find(s=>s.id===id);if(item)adopt(item);else{setSuite(undefined);setCodes([])}
  }
  async function action(label:string,work:()=>Promise<void>){
    if(operation.current||disabled)return
    operation.current=true;setBusy(label);onBusyChange(label);setError('')
    try{await work()}catch(f){if(mounted.current)setError(f instanceof Error?f.message:String(f))}finally{operation.current=false;if(mounted.current){setBusy('');setJob(undefined)};onBusyChange('')}
  }
  const scenarios=Array.isArray(suite?.metadata.scenarios)?suite.metadata.scenarios as {name:string;description:string}[]:[]
  const targets=catalog?.targets.filter(t=>(t.id+' '+t.label+' '+t.description).toLowerCase().includes(search.toLowerCase()))||[]
  async function submitGeneration(){
    if(!selected.length||selected.length>max)return
    const effectiveIntent = intent.trim() || 'Verify expected functional behavior, edge cases, state transitions, inputs and boundary exceptions for all public symbols.'
    await action('Generating test suite',async()=>{
      const item=await runJob<RepositorySuite>('executions/profiles/'+profile.id+'/suites',{profile_hash:profile.profile_hash,request:{selection:selected,intent:effectiveIntent,options}},j=>{if(mounted.current)setJob(j as Job)})
      if(mounted.current)adopt(item)
      await load()
    })
  }
  const generationForm=<form onSubmit={e=>{e.preventDefault();if(!selected.length||selected.length>max)return;if(edited&&!window.confirm('Create another suite while these edits are unsaved? A local copy remains in this tab when storage is available.'))return;void submitGeneration()}}>
    <fieldset disabled={locked||loading||!catalog?.environment_ready}><legend>1. Choose the files to test</legend>
      <p>Choose up to {max} modules. Tests use the project's real code and run in a separate environment.</p>
      {catalog?.targets.length?<>
        <div style={{display:'flex',justifyContent:'space-between',alignItems:'center',gap:'8px',marginBottom:'6px'}}>
          <label htmlFor="module-search" style={{margin:0}}>Find a source module</label>
          <button type="button" className="button secondary" style={{padding:'4px 10px',fontSize:'12px'}} onClick={()=>setSelected(catalog?.targets.slice(0,max).map(t=>t.id)||[])}>Select all ({Math.min(catalog?.targets.length||0,max)})</button>
        </div>
        <input id="module-search" type="search" value={search} onChange={e=>setSearch(e.target.value)} placeholder="Search by path, module or symbol"/>
        <p className="selection-count" role="status">{selected.length} of {max} modules selected{selected.length===max?' · Selection limit reached':''}</p>
        <div className="module-options">{targets.map(t=><label className="module-choice" key={t.id}><input type="checkbox" aria-label={'Select '+t.id} checked={selected.includes(t.id)} disabled={!selected.includes(t.id)&&selected.length>=max} onChange={e=>setSelected(old=>e.target.checked?[...old,t.id]:old.filter(id=>id!==t.id))}/><span><strong>{t.id}</strong><small>{t.description||t.label}</small></span></label>)}{!targets.length&&<p>No modules match this search. Clear the search to see available source.</p>}</div>
        {!!selected.length&&<div className="selected-modules" aria-label="Selected modules">{selected.map(id=><button type="button" key={id} onClick={()=>setSelected(old=>old.filter(v=>v!==id))} aria-label={'Remove '+id}>{id}<span aria-hidden="true"> ×</span></button>)}</div>}
      </>:<div className="empty-state"><strong>No eligible source modules</strong><p>Check the component root and provider support. This generator needs supported source modules; it cannot generate tests from an empty or unsupported component.</p><a href={'#tests/'+encodeURIComponent(profile.repo)}>Inspect another revision or component →</a></div>}
      <div style={{display:'flex',justifyContent:'space-between',alignItems:'center',marginTop:'16px',marginBottom:'4px'}}>
        <label htmlFor="suite-intent" style={{margin:0}}>2. What should these files do? (optional)</label>
        <button type="button" className="button secondary" style={{padding:'4px 10px',fontSize:'12px'}} onClick={()=>setIntent('Thoroughly test all public methods, state machine transitions, normal outputs, invalid inputs, edge cases and boundary exceptions.')}>Infer expected behavior</button>
      </div>
      <textarea id="suite-intent" maxLength={5000} rows={5} value={intent} onChange={e=>setIntent(e.target.value)} placeholder="Leave blank to auto-infer behavior, or describe specific requirements (e.g. For price 10000 and discount 20%, return 8000)."/>
      <p className="field-help">Optional: Leave blank for automatic behavior inference, or specify functional requirements (up to 5,000 characters).</p>
      {catalog&&Options&&<Options catalog={catalog} value={options} onChange={setOptions} disabled={locked}/>}
      <button className="button" disabled={!selected.length||selected.length>max}>Generate test suite</button>
    </fieldset>
  </form>
  return <section className="surface suite-workspace" id="repository-generation" aria-busy={locked}>
    <div className="section-heading"><div><p className="eyebrow">Tests</p><h2>{suite?.state==='draft'?'Review your draft tests':suite?'Your approved tests':'Generate tests'}</h2></div>{suite&&<StatusBadge status={suite.state}/>}</div>
    <p>{suite?.state==='draft'?'Read each behaviour and decide if that is how your project should work. Then approve and run.':suite?'These tests are locked. Run them any time to check nothing broke.':'Choose files and Tracefold writes tests for them.'}</p>
    {loading&&<p role="status">Loading source modules and saved suites…</p>}
    <JobProgress job={job}/>
    {!!loadErrors.length&&<div>{loadErrors.map(t=><ErrorNotice key={t} message={t}/>)}<button className="button secondary" disabled={locked||loading} onClick={()=>void load()}>Retry loading tests</button></div>}
    {error&&<div><ErrorNotice message={error}/>
      <button type="button" className="button secondary" disabled={locked||loading||!selected.length||selected.length>max||intent.trim().length<10} onClick={()=>void submitGeneration()}>Retry generation</button>
    </div>}
    {busy&&<p className="progress" aria-live="polite">{busy}… The operation is saved on the server; returning to this environment reconnects to its state.</p>}
    {catalog&&!catalog.environment_ready&&<p className="notice">This environment needs a runner update before generation. Open Environment recovery to rebuild the approved environment; previous results remain saved.</p>}
    {focusSuiteId&&!initialFocus.current&&!loading&&!suite&&!loadErrors.length&&<p role="alert" className="error">The linked suite is not available for this project and provider. Choose a saved suite below.</p>}
    {suites.length>0&&<><label htmlFor="saved-suite-picker">Test sets for this project</label><select id="saved-suite-picker" value={suite?.id||''} disabled={locked} onChange={e=>choose(e.target.value)}><option value="">Make a new test set</option>{[...suites].reverse().map(s=><option key={s.id} value={s.id}>{statusText(s.state)} · {String(s.metadata.title||'Test suite')} · {timeLabel(s.created_at)}</option>)}</select></>}
    {suite?<details className="new-suite-options"><summary>Make a new test set</summary>{generationForm}</details>:generationForm}
    {suite&&<div className="suite-review"><div className="section-heading"><div><p className="eyebrow">{suite.state==='draft'?'Your review':'Approved'}</p><h3>{String(suite.metadata.title||'Repository test suite')}</h3></div><span>{scenarios.length} test functions</span></div>
      <p className="field-help">Written by the AI model {String(suite.metadata.model||'')} · {timeLabel(suite.created_at)}</p>
      {suite.state==='draft'&&<BehaviourReview suite={suite} locked={locked||edited} onPending={setUnsaved} onApply={(rejected,corrections)=>action('Applying your review',async()=>{
        const item=await runJob<RepositorySuite>('executions/suites/'+suite.id+'/review',{suite_hash:suite.suite_hash,rejected,corrections},j=>{if(mounted.current)setJob(j as Job)})
        clearDraft(draftKey(suite.repo,suite.id,suite.suite_hash));if(mounted.current)adopt(item);await load()})}/>}
      {suite.state==='draft'&&edited&&<p className="notice">Save or discard your code edits before applying behaviour decisions.</p>}
      <Untested suite={suite}/>
      {suite.state!=='draft'&&<ol className="suite-plan approved-behaviours">{scenarios.map(s=><li key={s.name}><strong>{s.description||s.name}</strong></li>)}</ol>}
      <details className="code-review" open={edited}><summary>{suite.state==='draft'?'Show or edit the test code (for programmers)':'Show the test code (for programmers)'}</summary>
      <details><summary>Test names and descriptions</summary><ol className="suite-plan">{scenarios.map(s=><li key={s.name}><strong>{s.name}</strong><p>{s.description}</p></li>)}</ol></details>
      {Array.isArray(suite.metadata.skipped_modules)&&suite.metadata.skipped_modules.length>0&&<div className="notice" role="status"><strong>{suite.metadata.skipped_modules.length} module(s) produced no valid tests and are not covered by this draft:</strong><ul>{(suite.metadata.skipped_modules as {module:string;reason:string}[]).map(m=><li key={m.module}><code>{m.module}</code> · {m.reason.slice(0,220)}</li>)}</ul><p className="field-help">Generate them again separately with “Create another suite”, or try a different generation model.</p></div>}
      {suite.files.length>1&&<div className="file-tabs" role="tablist" aria-label="Generated test files" style={{display:'flex',flexWrap:'wrap',gap:'6px',margin:'10px 0'}}>{suite.files.map((f,i)=><button key={f.path} role="tab" aria-selected={i===fileIndex} className={'button '+(i===fileIndex?'':'secondary')} style={{padding:'4px 10px',fontSize:'12px',fontFamily:'monospace'}} onClick={()=>setFileIndex(i)}>{f.path.split('/').at(-1)}{changedFiles[i]?' •':''}</button>)}</div>}
      <label htmlFor="repository-suite-code">Test source{suite.files.length>1?` · file ${fileIndex+1} of ${suite.files.length}`:''}</label><p className="field-help">Check every expected value against the intended behaviour, not against what the code currently does. {suite.files[fileIndex]?.path}</p><textarea id="repository-suite-code" className="test-code" rows={22} maxLength={150000} spellCheck={false} value={code} readOnly={suite.state!=='draft'} disabled={locked} onChange={e=>changeCode(e.target.value)}/>
      <div className="action-group"><button className="button secondary" disabled={locked} onClick={()=>downloadText(suite.files[fileIndex].path.split('/').at(-1)||'tests.py',suite.files[fileIndex].content)}>Download this file</button>{edited&&<button className="button secondary" disabled={locked} onClick={()=>{if(window.confirm('Discard your unsaved edits and restore the last saved draft?')){clearDraft(draftKey(suite.repo,suite.id,suite.suite_hash));setCodes(suite.files.map(f=>f.content));setRestored(false);setStorageFailed(false)}}}>Discard unsaved edits</button>}</div>
      {edited&&<p className="field-help">Download uses the saved version. Save your edits first to include them.</p>}
      </details>
      {edited&&<p className={storageFailed?'error':'draft-state'} role="status">{storageFailed?'Unsaved changes. Browser storage is unavailable: save the draft before leaving.':restored?'Local edits restored. Save this draft to update the server record.':'Unsaved changes · a local copy is kept in this tab. Save before approval.'}</p>}
      {suite.state==='draft'?<div className="review-actions"><div className="action-group"><button className="button secondary" disabled={locked||!edited} onClick={()=>void action('Saving reviewed draft',async()=>{const oldKey=draftKey(suite.repo,suite.id,suite.suite_hash);const item=await api<RepositorySuite>('executions/suites/'+suite.id+'/revise',{suite_hash:suite.suite_hash,files:suite.files.map((f,i)=>({path:f.path,content:codes[i]??f.content}))});clearDraft(oldKey);if(mounted.current)adopt(item);await load()})}>Save edited draft</button><button className="button" disabled={locked||edited||unsaved>0} onClick={()=>void action('Approving reviewed suite',async()=>{const item=await api<RepositorySuite>('executions/suites/'+suite.id+'/approve',{suite_hash:suite.suite_hash});clearDraft(draftKey(suite.repo,suite.id,suite.suite_hash));if(mounted.current)adopt(item);await load()})}>Approve {scenarios.length} confirmed behaviour{scenarios.length===1?'':'s'} and lock the tests</button></div>{unsaved>0&&<p className="notice" role="status">Press “Save my {unsaved} decision{unsaved>1?'s':''}” above first; then you can approve.</p>}<p className="field-help">Approval locks every file exactly as saved. Only approved tests run, and the same tests are reused to verify future fixes.</p></div>:<>
        <StrengthPanel profile={profile} suite={suite} locked={locked} onSuite={(item,draft)=>{if(draft){location.hash='#execution/'+profile.id+'/generate/'+item.id;void load().then(()=>{if(mounted.current)adopt(item)})}else setSuite(item)}}/>
        <div className="approved-action"><div><h3>Run these tests</h3><p>Runs your approved tests together with the project’s own tests. Your files are not changed.</p></div><button className="button" disabled={locked} onClick={()=>void action('Running existing and approved tests',async()=>{const updated=await api<ExecutionProfile>('executions/profiles/'+profile.id+'/runs',{profile_hash:profile.profile_hash,suite_id:suite.id,suite_hash:suite.suite_hash});if(mounted.current)onProfile(updated)})}>Run tests</button></div>
        <details className="repair-options"><summary>Verify this suite on a repaired revision</summary><form onSubmit={e=>{e.preventDefault();void action('Opening repaired revision',async()=>{const p=await api<ExecutionProfile>('executions/profiles/'+profile.id+'/revision',{profile_hash:profile.profile_hash,ref:fixedRef.trim()});if(mounted.current)location.hash='#execution/'+p.id+'/generate/'+suite.id})}}><label htmlFor="repair-ref">Repaired branch, tag or commit</label><input id="repair-ref" required value={fixedRef} disabled={locked} onChange={e=>setFixedRef(e.target.value)}/><p>Prepare the repaired revision and run these same approved tests unchanged.</p><button className="button secondary" disabled={locked||!fixedRef.trim()}>Open repaired revision</button></form></details>
      </>}
      <details className="suite-metadata"><summary>Suite identity and generation context</summary><p className="hash">Suite SHA256 {suite.suite_hash}</p><pre>{JSON.stringify(suite.metadata,null,2)}</pre></details>
    </div>}
    {catalog&&<details><summary>Generation scope and limitations</summary>{catalog.limits.map(t=><p key={t}>{t}</p>)}</details>}
  </section>
}
